import threading
from types import SimpleNamespace
import pytest
import yaml
from webviewbench.config import BenchmarkConfig, MIXED_SAMPLE_COLUMNS
from webviewbench.run import _schedule_mixed, task_for_job, build_jobs
from test_config import fixture_config


def mixed_config(tmp_path):
    path = fixture_config(tmp_path)
    (path.parent/"metadata.json").write_text('{"package_name":"org.example.test","version":"1"}')
    (path.parent/"prompts").mkdir()
    (path.parent/"prompts/task-webview-smoke.md").write_text("Test the app")
    data = yaml.safe_load(path.read_text())
    data['runtime'].pop('parallel')
    data['runtime'].update(device_backend='mixed', avd_parallel=2,
        remote_devices=[dict(id='phone', expected_serial='SERIAL', endpoint='192.0.2.1:5555', ca_dir='ca')])
    ca = path.parent/'ca'
    ca.mkdir()
    for name in ('ca.cert.pem', 'ca.key.pem'):
        (ca/name).touch()
    path.write_text(yaml.safe_dump(data))
    (path.parent/'samples.csv').write_text(','.join(MIXED_SAMPLE_COLUMNS)+'\n'
        'avd,target.apk,metadata.json,sample.avd,direct,,avd\n'
        'phone,target.apk,metadata.json,,direct,phone,remote\n')
    return path


def test_mixed_configuration_and_tasks(tmp_path):
    path = mixed_config(tmp_path)
    config = BenchmarkConfig.load(path, project_root=path.parent)
    settings = config.settings()
    assert settings.max_concurrency == 3
    assert settings.avd_parallel == 2
    tasks = [task_for_job(config, job) for job in build_jobs(config.samples, config.test_agents, 1, task_kind="agent-judge-webview-smoke")]
    assert [(task.device_backend, task.device_identity) for task in tasks] == [('avd', None), ('remote', 'SERIAL')]
    assert tasks[0].preinstalled_avd and tasks[1].preinstalled_avd is None


@pytest.mark.parametrize('change', ['parallel', 'missing_avd_parallel', 'no_phone_id', 'wrong_selector'])
def test_mixed_rejects_ambiguous_configuration(tmp_path, change):
    path = mixed_config(tmp_path)
    data = yaml.safe_load(path.read_text())
    if change == 'parallel': data['runtime']['parallel'] = 3
    elif change == 'missing_avd_parallel': data['runtime'].pop('avd_parallel')
    elif change == 'no_phone_id': data['runtime']['remote_devices'][0].pop('id')
    else:
        csv = path.parent/'samples.csv'
        csv.write_text(csv.read_text().replace('direct,,avd', 'direct,phone,avd'))
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ValueError):
        BenchmarkConfig.load(path, project_root=path.parent)


def test_mixed_slots_overlap_without_round_barriers_or_phone_stealing():
    settings = SimpleNamespace(device_backend='mixed', avd_parallel=2, max_concurrency=4,
        remote_devices=(SimpleNamespace(expected_serial='P0'), SimpleNamespace(expected_serial='P1')))
    jobs = [SimpleNamespace(id=str(i), device_backend='avd', device_identity=None) for i in range(3)]
    jobs += [SimpleNamespace(id=name, device_backend='remote', device_identity=phone)
             for name, phone in [('fast1','P0'), ('slow','P1'), ('fast2','P0')]]
    barrier = threading.Barrier(4)
    fast_second = threading.Event()
    seen_slots = set()
    lock = threading.Lock()
    def execute(task, slot):
        with lock:
            first = slot not in seen_slots
            seen_slots.add(slot)
        if first: barrier.wait(timeout=5)
        if task.id == 'slow': assert fast_second.wait(timeout=5)
        if task.id == 'fast2': fast_second.set()
        return task.id, slot
    results = _schedule_mixed(settings, jobs, lambda task: task, execute)
    assert [name for name, _ in results] == [job.id for job in jobs]
    assert all(slot < 2 for _, slot in results[:3])
    assert dict(results)['fast1'] == dict(results)['fast2'] == 2
    assert dict(results)['slow'] == 3
    assert seen_slots == {0,1,2,3}


def test_mixed_test_then_judge_share_batch_and_preserve_phone_identity(tmp_path, monkeypatch):
    import csv
    from webviewbench import run
    from webviewbench.orchestrator import Orchestrator
    from webviewbench.models import RunPhase
    from webviewbench.state import StateStore
    path = mixed_config(tmp_path)
    config = BenchmarkConfig.load(path, project_root=path.parent)
    settings = config.settings()
    orch = Orchestrator.__new__(Orchestrator)
    orch.settings = settings
    orch.state = StateStore(settings.database)
    orch.prepare_decompile = lambda task: None
    monkeypatch.setattr(run, 'Orchestrator', lambda settings: orch)
    seen = []
    def test_one(orchestrator, config, job, batch, slot):
        task = task_for_job(config, job)
        identity, _ = orch.create_run(task, slot, job.snapshot(batch), batch_id=batch, run_kind='test')
        for phase in (RunPhase.PRACTICE, RunPhase.FINAL, RunPhase.SUBMITTED):
            orch.state.transition(identity, phase)
        seen.append(('test', task.device_backend, slot, task.device_identity))
        return run.TestRunResult(identity, batch, job.sample.sampleid, slot, 'test', 'claude', 'model', 1, 0, True)
    monkeypatch.setattr(run, '_run_test_one', test_one)
    def grade(identity, source, task, **kwargs):
        slot = orch.state.get_run(identity)['slot']
        seen.append(('judge', task.device_backend, slot, task.device_identity))
        for phase in (RunPhase.GRADING, RunPhase.COMPLETED):
            orch.state.transition(identity, phase)
        return {'progress': 'P0'}
    orch.grade_submission = grade
    report = run._run_test_batch(config, settings, smoke=False, network_smoke=False, webview_smoke=True)
    assert report['submitted'] == 2
    assert not any(stage == 'judge' for stage, *_ in seen)
    judged = run._run_judge_batch(config, report['batch_id'], settings)
    assert judged['completed'] == 2 and judged['failed'] == 0
    assert ('test', 'remote', 2, 'SERIAL') in seen
    assert ('judge', 'remote', 2, 'SERIAL') in seen
    for stage, backend, slot, _ in seen:
        if backend == 'avd': assert slot in (0, 1)
    rows = list(csv.DictReader(open(judged['judge_csv'])))
    assert {row['device_backend'] for row in rows} == {'avd', 'remote'}
    assert next(row for row in rows if row['device_backend'] == 'remote')['device_identity'] == 'SERIAL'
