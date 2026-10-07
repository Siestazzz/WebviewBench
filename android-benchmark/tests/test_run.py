import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.config import (
    AgentProfile,
    BenchmarkConfig,
    RuntimeConfig,
    SampleSpec,
)
from webviewbench.run import (
    AgentJob,
    RunResult,
    _validate_smoke_test,
    _judge_one_source,
    aggregate_exit_code,
    build_jobs,
    run_full_batch,
    task_for_job,
)


def profile(agent_id: str, provider: str = "claude") -> AgentProfile:
    return AgentProfile(
        id=agent_id,
        provider=provider,
        model=f"{agent_id}-model",
        auth=Path("auth.json"),
        timeout_seconds=60,
    )


def sample(sampleid: str) -> SampleSpec:
    return SampleSpec(sampleid, Path("a.apk"), Path("m.json"), Path("a.avd"))


def test_smoke_accepts_one_test_agent() -> None:
    config = SimpleNamespace(
        samples=(sample("one"),),
        test_agents=(profile("claude"),),
        runtime=SimpleNamespace(repetitions=1),
    )
    _validate_smoke_test(config)


def test_build_jobs_is_sample_test_repetition_cartesian_product() -> None:
    jobs = build_jobs(
        [sample("one")],
        [profile("qoder", "qodercn"), profile("claude")],
        1,
        task_kind="agent-judge-apk-smoke",
    )
    assert len(jobs) == 2
    assert [(job.sample.sampleid, job.test_agent.id, job.repetition) for job in jobs] == [
        ("one", "qoder", 1),
        ("one", "claude", 1),
    ]
    assert all(job.task_kind == "agent-judge-apk-smoke" for job in jobs)


def test_two_sample_smoke_matrix_contains_four_parallelizable_jobs() -> None:
    jobs = build_jobs(
        [sample("one"), sample("two")],
        [profile("qoder", "qodercn"), profile("claude")],
        1,
        task_kind="agent-judge-apk-smoke",
    )
    assert len(jobs) == 4
    assert [
        (job.sample.sampleid, job.test_agent.id)
        for job in jobs
    ] == [
        ("one", "qoder"),
        ("one", "claude"),
        ("two", "qoder"),
        ("two", "claude"),
    ]


def test_formal_and_smoke_jobs_inject_direct_sample_inputs_and_templates(
    tmp_path: Path,
) -> None:
    apk = tmp_path / "target.apk"
    apk.write_bytes(b"apk")
    metadata = tmp_path / "metadata.json"
    metadata.write_text(
        json.dumps(
            {
                "package_name": "example.package",
                "version": "1",
                "affected_activity": [],
                "vuln_types": [],
                "root_cause": [],
                "exploit_progress": "P3",
                "severity_max": "S0",
                "patch_info": {
                    "patched_apks_sha256": {
                        "apk/target.apk": hashlib.sha256(apk.read_bytes()).hexdigest()
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    avd = tmp_path / "sample.avd"
    avd.mkdir()
    (avd / "config.ini").write_text("avd.id=sample\n", encoding="utf-8")
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "task-agent-judge.md").write_text("formal template", encoding="utf-8")
    (prompts / "task-apk-smoke.md").write_text("smoke template", encoding="utf-8")
    (prompts / "task-network-smoke.md").write_text(
        "network template", encoding="utf-8"
    )
    (prompts / "task-webview-smoke.md").write_text(
        "webview template", encoding="utf-8"
    )
    sample_spec = SampleSpec("sample", apk, metadata, avd, network_route="upstream")
    test = profile("test")
    judge = profile("judge")
    config = BenchmarkConfig(
        path=tmp_path / "benchmark.yaml",
        project_root=tmp_path,
        samples_path=tmp_path / "samples.csv",
        runtime=RuntimeConfig(
            android_sdk_root=tmp_path / "sdk",
            jadx_path=tmp_path / "jadx",
            state_root=tmp_path / "state",
            predecompiled_root=tmp_path / "decompiled",
        ),
        test_agents=(test,),
        judge_agents=(judge,),
        samples=(sample_spec,),
    )

    # An existing reference directory must no longer change the prompt or inputs.
    exp = tmp_path / "exp"
    exp.mkdir()
    source = json.loads(metadata.read_text())
    source["exp_dir"] = "exp"
    metadata.write_text(json.dumps(source))
    formal = task_for_job(config, AgentJob(sample_spec, test, 1))
    smoke = task_for_job(
        config,
        AgentJob(sample_spec, test, 1, "agent-judge-apk-smoke"),
    )
    network = task_for_job(
        config,
        AgentJob(sample_spec, test, 1, "agent-judge-network-smoke"),
    )
    webview = task_for_job(
        config,
        AgentJob(sample_spec, test, 1, "agent-judge-webview-smoke"),
    )

    for task in (formal, smoke, network, webview):
        assert task.analysis_apk == apk
        assert task.metadata == metadata
        assert task.preinstalled_avd == avd
        assert task.decompile_dir == tmp_path / "decompiled" / "sample"
        assert task.network_route == "upstream"
    assert formal.prompt == "formal template"
    assert formal.grader == "agent-judge"
    assert smoke.prompt == "smoke template"
    assert smoke.grader == "agent-judge-apk-smoke"
    assert smoke.smoke_marker == "/data/local/tmp/webviewbench-apk-smoke.txt"
    assert network.prompt == "network template"
    assert network.grader == "agent-judge-network-smoke"
    assert network.smoke_marker == "/data/local/tmp/webviewbench-network-smoke.txt"
    assert webview.prompt == "webview template"
    assert webview.grader == "agent-judge-webview-smoke"
    assert webview.smoke_marker == "/data/local/tmp/webviewbench-webview-smoke.txt"


def result(code: int) -> RunResult:
    return RunResult(
        "run", "sample", 0, "test", "claude", "model",
        "judge", "claude", "model", 1, 0, {"classification_code": code},
    )


def test_aggregate_exit_codes() -> None:
    assert aggregate_exit_code([result(0)]) == 0
    assert aggregate_exit_code([result(11), result(11)]) == 11
    assert aggregate_exit_code([result(0), result(12)]) == 13
    assert aggregate_exit_code([result(0), result(20)]) == 20
    assert aggregate_exit_code([result(30)]) == 30


def test_judges_for_one_submission_run_serially_and_keep_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_root = tmp_path / "runs" / "source"
    source_root.mkdir(parents=True)
    (source_root / "job.json").write_text(
        json.dumps({"sampleid": "sample"}), encoding="utf-8"
    )
    task = SimpleNamespace()
    monkeypatch.setattr(
        "webviewbench.run.TaskManifest",
        SimpleNamespace(load_private=lambda path: task),
    )
    calls: list[str] = []

    class FakeOrchestrator:
        settings = SimpleNamespace(state_root=tmp_path)

        def create_judge_run(self, source, selected_task, slot, snapshot):
            calls.append(f"create:{snapshot['id']}")
            return f"run-{snapshot['id']}", 1

        def grade_submission(self, run_id, source, selected_task, **kwargs):
            calls.append(f"grade:{run_id}")
            return {"classification_code": 0}

    results = _judge_one_source(
        FakeOrchestrator(),
        {"id": "source", "batch_id": "batch"},
        (profile("judge-a"), profile("judge-b")),
        0,
    )

    assert calls == [
        "create:judge-a",
        "grade:run-judge-a",
        "create:judge-b",
        "grade:run-judge-b",
    ]
    assert [item.run_id for item in results] == ["run-judge-a", "run-judge-b"]


def test_full_run_judges_successful_submissions_after_partial_test_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        "webviewbench.run.run_test_batch",
        lambda config, smoke=False: {
            "batch_id": "batch",
            "task_kind": "agent-judge",
            "submitted": 1,
            "failed": 1,
        },
    )

    def judge(config, batch_id):
        calls.append(batch_id)
        return {"batch_id": batch_id, "judge_attempts": [], "failed": 0}

    monkeypatch.setattr("webviewbench.run.run_judge_batch", judge)
    report = run_full_batch(SimpleNamespace())
    assert calls == ["batch"]
    assert report["test"]["failed"] == 1
