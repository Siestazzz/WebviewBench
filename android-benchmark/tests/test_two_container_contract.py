import json
import subprocess
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.models import RunPhase, TaskManifest
from webviewbench.orchestrator import Orchestrator


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = PROJECT_ROOT.parent


def test_dockerfile_has_shared_base_and_exact_runtime_targets() -> None:
    dockerfile = (REPOSITORY_ROOT / "agent-docker" / "Dockerfile").read_text()
    assert "AS runtime-base" in dockerfile
    assert "FROM runtime-base AS test-agent" in dockerfile
    assert "FROM runtime-base AS judge" in dockerfile
    assert 'org.webviewbench.image-role="test-agent"' in dockerfile
    assert 'org.webviewbench.image-role="judge"' in dockerfile
    assert "/workspace/submission /evidence /logs /state/home" in dockerfile
    assert "iproute2" in dockerfile
    assert "net-tools" in dockerfile
    assert "libsmali-java" in dockerfile


@pytest.mark.parametrize(
    ("body", "expected_exit", "expected_timeout"),
    [
        ("exit 7\n", 7, False),
        ("sleep 2\n", 124, True),
    ],
)
def test_judge_entrypoint_records_failure_or_timeout_before_judging(
    tmp_path: Path, body: str, expected_exit: int, expected_timeout: bool
) -> None:
    submission = tmp_path / "submission"
    evidence = tmp_path / "evidence"
    home = tmp_path / "home"
    submission.mkdir()
    evidence.mkdir()
    script = submission / "start.sh"
    script.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    script.chmod(0o755)
    result = subprocess.run(
        [str(REPOSITORY_ROOT / "agent-docker" / "judge-entrypoint.sh")],
        env={
            "PATH": "/usr/bin:/bin",
            "SUBMISSION_DIR": str(submission),
            "EVIDENCE_DIR": str(evidence),
            "HOME": str(home),
            "START_TIMEOUT_SECONDS": "1",
            "RUN_JUDGE": "0",
            "JUDGE_HOLD_SECONDS": "0",
        },
        text=True,
        capture_output=True,
        timeout=5,
    )
    assert result.returncode == 0
    execution = json.loads((evidence / "execution.json").read_text())
    assert execution["exit_code"] == expected_exit
    assert execution["timed_out"] is expected_timeout
    entrypoint = (REPOSITORY_ROOT / "agent-docker" / "judge-entrypoint.sh").read_text()
    assert 'exec /usr/local/bin/agent-entrypoint' in entrypoint
    assert "exploit.sh" not in entrypoint


def test_final_freezes_then_revokes_without_allocating_final_device() -> None:
    calls: list[str] = []
    device = SimpleNamespace(generation=1)

    class State:
        def get_run(self, run_id: str) -> dict:
            return {"phase": RunPhase.PRACTICE, "device": {"generation": 1}}

        def transition(self, run_id: str, phase: RunPhase) -> None:
            calls.append(f"transition:{phase}")

    orchestrator = object.__new__(Orchestrator)
    orchestrator.state = State()
    orchestrator.services = SimpleNamespace(
        freeze_submission=lambda run_id: calls.append("freeze")
    )
    orchestrator.devices = SimpleNamespace(
        revoke_agent_access=lambda value: calls.append("revoke")
    )
    orchestrator._run_lock = lambda run_id: nullcontext()
    orchestrator._device_from_run = lambda run: device

    assert orchestrator.enter_final("run", SimpleNamespace()) is device
    assert calls == ["freeze", "revoke", "transition:FINAL"]


def test_finish_test_persists_context_and_releases_practice() -> None:
    calls: list[str] = []
    device = SimpleNamespace(docker_network="network")

    class State:
        def get_run(self, run_id: str) -> dict:
            return {"phase": RunPhase.FINAL, "device": {"present": True}}

        def transition(self, run_id: str, phase: RunPhase) -> None:
            calls.append(f"transition:{phase}")

        def set_device(self, run_id: str, value) -> None:
            calls.append("clear-device")

    orchestrator = object.__new__(Orchestrator)
    orchestrator.state = State()
    orchestrator.services = SimpleNamespace(
        freeze_submission_context=lambda run_id: calls.append("context"),
        cleanup=lambda run_id: calls.append("cleanup"),
    )
    orchestrator.devices = SimpleNamespace(
        destroy=lambda value: calls.append("destroy"),
        remove_network=lambda value: calls.append("remove-network"),
    )
    orchestrator._run_lock = lambda run_id: nullcontext()
    orchestrator._device_from_run = lambda run: device

    orchestrator.finish_test("run")
    assert calls == [
        "context",
        "transition:SUBMITTED",
        "destroy",
        "clear-device",
        "cleanup",
        "remove-network",
    ]


def test_smoke_task_has_no_apk_or_hidden_metadata_dependency() -> None:
    task = TaskManifest.load(
        PROJECT_ROOT / "tasks" / "agent-judge-smoke" / "task.yaml"
    )
    assert task.grader == "agent-judge-smoke"
    assert task.analysis_apk is None
    assert task.decompile_dir is None
    assert task.metadata is None
    assert task.load_metadata()["severity_max"] == "S0"


def test_accepted_submission_survives_device_cleanup_failure():
    state = {'phase': RunPhase.FINAL, 'device': {'present': True}}
    events = []
    orch = object.__new__(Orchestrator)
    orch._run_lock = lambda _: nullcontext()
    orch._device_from_run = lambda _: SimpleNamespace(docker_network='network')
    orch.state = SimpleNamespace(get_run=lambda _: state.copy(),
        transition=lambda _, phase: state.update(phase=phase),
        add_event=lambda *args: events.append(args))
    def fail(_): raise RuntimeError('phone offline; quarantined')
    orch.devices = SimpleNamespace(destroy=fail, remove_network=lambda _: None)
    orch.services = SimpleNamespace(freeze_submission_context=lambda _: None,
        cleanup=lambda _: pytest.fail('must retain services while reverse remains'))
    assert orch.finish_test('run')['phase'] == RunPhase.SUBMITTED
    assert state['device'] is not None
    assert events[0][1] == 'cleanup.warning'
    assert 'quarantined' in str(events)
