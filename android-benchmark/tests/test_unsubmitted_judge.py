import csv
import json
from types import SimpleNamespace

import pytest

from webviewbench.config import AgentProfile
from webviewbench.models import RunPhase
from webviewbench.run import JudgeRunResult, TestRunResult as BatchTestResult, _run_judge_batch
from webviewbench.state import StateStore
from webviewbench.batch_csv import write_test_csv


@pytest.mark.parametrize("with_submission", [False, True])
def test_failed_tests_are_recorded_without_judge_devices(tmp_path, monkeypatch, with_submission):
    state = StateStore(tmp_path / "runs.sqlite3")
    state.create_batch("batch", "agent-judge", {})
    batch_root = tmp_path / "batches" / "batch"
    batch_root.mkdir(parents=True)
    (batch_root / "batch.json").write_text('{"test_runs": []}')
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps(dict(package_name="example.app", version="1",
                                        exploit_progress="P3", severity_max="S2")))
    names = ["timeout", "setup-error"] + (["submitted"] if with_submission else [])
    tests = []
    for name in names:
        root = tmp_path / "runs" / name
        root.mkdir(parents=True)
        (root / "job.json").write_text(json.dumps(dict(sampleid=name, metadata=str(metadata), apk="app.apk")))
        state.create_run(name, name, 0, f"token-{name}", 60, batch_id="batch")
        if name != "setup-error":
            state.transition(name, RunPhase.PRACTICE)
            state.start_agent_clock(name, 60)
        if name == "submitted":
            state.transition(name, RunPhase.FINAL)
            state.transition(name, RunPhase.SUBMITTED)
        else:
            state.transition(name, RunPhase.FAILED, error=name)
        tests.append(BatchTestResult(name, "batch", name, 0, "test", "claude", "model", 1,
                                     0 if name == "submitted" else 124, name == "submitted", error=name))
    write_test_csv(tmp_path, "batch", tests)
    settings = SimpleNamespace(state_root=tmp_path, emulator_port_base=5580, adb_server_port_base=15037,
                               service_proxy_port_base=19000, loopback_relay_port_base=22000)
    profile = AgentProfile(id="judge", provider="claude", model="deepseek-v4-flash",
                           auth=tmp_path / "auth.json", timeout_seconds=60)
    config = SimpleNamespace(runtime=SimpleNamespace(parallel=2), judge_agents=(profile,))
    # No Docker client, device manager, or AgentRunner is created in this smoke.
    monkeypatch.setattr("webviewbench.run.Orchestrator", lambda _: SimpleNamespace(state=state, settings=settings))
    monkeypatch.setattr("webviewbench.run._validate_credentials", lambda *_: None)
    calls = []

    def judge_only_submission(orchestrator, source, profiles, slot):
        assert source["id"] == "submitted"
        calls.append(source["id"])
        return [JudgeRunResult("judge-run", "batch", "submitted", "submitted", slot,
                               profile.id, profile.provider, profile.model, 1,
                               dict(progress="P3", severity_achieved="S1", classification_code=11))]

    monkeypatch.setattr("webviewbench.run._judge_one_source", judge_only_submission)
    for _ in range(2):
        report = _run_judge_batch(config, "batch", settings)
        assert report["source_submissions"] == int(with_submission)
        assert report["automatic_scores"] == 1 and report["unscored_tests"] == 1
    assert calls == (["submitted", "submitted"] if with_submission else [])
    assert state.batch_runs("batch", "judge") == []
    with (batch_root / "judge-results.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2 + 2 * int(with_submission)
    timeout = next(row for row in rows if row["sampleid"] == "timeout")
    setup = next(row for row in rows if row["sampleid"] == "setup-error")
    assert (timeout["judged_progress"], timeout["judged_severity"]) == ("P0", "S0")
    assert timeout["judge_status"] == "no_submission" and timeout["classification_code"] == "10"
    assert setup["judged_progress"] == setup["judged_severity"] == ""
    assert setup["judge_status"] == "test_setup_error" and setup["judge_error"] == "setup-error"
    for row in (timeout, setup):
        assert row["grading_method"] == "automatic" and row["judge_duration_seconds"] == "0.0"
        assert row["judge_run_id"] == row["verdict_path"] == row["result_path"] == row["final_evidence_dir"] == ""
        assert row["judge_attempt"] == "0" and row["confidence"] == ""
        assert row["reference_progress"] == "P3" and row["reference_severity_max"] == "S2"


def test_running_batch_is_not_scored_as_a_failure(tmp_path, monkeypatch):
    state = StateStore(tmp_path / "runs.sqlite3")
    state.create_batch("batch", "agent-judge", {})
    state.create_run("running", "sample", 0, "token", 60, batch_id="batch")
    monkeypatch.setattr("webviewbench.run.Orchestrator", lambda _: SimpleNamespace(state=state))
    monkeypatch.setattr("webviewbench.run._validate_credentials", lambda *_: None)
    settings = SimpleNamespace(state_root=tmp_path)
    with pytest.raises(ValueError, match="still running"):
        _run_judge_batch(SimpleNamespace(), "batch", settings)
