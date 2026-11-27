from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from webviewbench.device import DeviceError
from webviewbench.orchestrator import Orchestrator
from webviewbench.services import RunServiceManager


def test_remote_practice_starts_proxy_before_phone_allocation() -> None:
    calls = []
    device = SimpleNamespace(
        docker_network="network", asdict=lambda: {"ready": True}
    )
    state = SimpleNamespace(
        get_run=lambda run_id: {"phase": "QUEUED", "slot": 2},
        set_device=lambda run_id, value: calls.append("set-device"),
        transition=lambda run_id, phase: calls.append(f"transition:{phase}"),
    )
    orchestrator = object.__new__(Orchestrator)
    orchestrator.settings = SimpleNamespace(device_backend="remote")
    orchestrator.state = state
    orchestrator.services = SimpleNamespace(
        start_proxy=lambda *args, **kwargs: calls.append("start-proxy"),
        cleanup=lambda run_id: calls.append("cleanup"),
    )
    orchestrator._allocate_device = lambda *args: (
        calls.append("allocate") or device
    )
    orchestrator._run_lock = lambda run_id: nullcontext()

    assert orchestrator.start_practice(
        "run", SimpleNamespace(network_route="direct", device_backend="remote")
    ) is device
    assert calls == [
        "start-proxy",
        "allocate",
        "set-device",
        "transition:PRACTICE",
    ]


def test_device_allocation_retries_only_early_emulator_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    orchestrator = object.__new__(Orchestrator)
    generations: list[int] = []

    def next_generation(run_id: str) -> int:
        return len(generations) + 1

    def allocate(run_id: str, generation: int, slot: int, task: object) -> object:
        generations.append(generation)
        if generation == 1:
            raise DeviceError("emulator exited before boot: emulator-5580")
        return SimpleNamespace(generation=generation)

    orchestrator.state = SimpleNamespace(next_generation=next_generation)
    orchestrator.devices = SimpleNamespace(allocate=allocate)
    monkeypatch.setattr("webviewbench.orchestrator.time.sleep", lambda seconds: None)

    device = orchestrator._allocate_device("run", 0, SimpleNamespace())
    assert device.generation == 2
    assert generations == [1, 2]


def test_device_allocation_does_not_retry_data_validation_error() -> None:
    orchestrator = object.__new__(Orchestrator)
    calls = 0

    def allocate(run_id: str, generation: int, slot: int, task: object) -> object:
        nonlocal calls
        calls += 1
        raise DeviceError("preinstalled benchmark APK hash does not match")

    orchestrator.state = SimpleNamespace(next_generation=lambda run_id: 1)
    orchestrator.devices = SimpleNamespace(allocate=allocate)

    with pytest.raises(DeviceError, match="hash does not match"):
        orchestrator._allocate_device("run", 0, SimpleNamespace())
    assert calls == 1


@pytest.mark.parametrize("install_fails", [False, True])
def test_loopback_only_final_installs_ca_before_submission_and_cleans_failures(tmp_path, install_fails):
    import json
    from contextlib import nullcontext
    from webviewbench.certificates import CertificateError
    from webviewbench.models import RunPhase

    calls = []
    source = tmp_path / "runs/source"
    judge = tmp_path / "runs/judge"
    source.mkdir(parents=True)
    judge.mkdir()
    (source / "submission-context.json").write_text(json.dumps({
        "domains": [], "loopback": {"device_port": 20000, "service_port": 18080}}))
    run = {"run_kind": "judge", "phase": RunPhase.QUEUED, "slot": 0, "attempt": 1}
    state = SimpleNamespace(
        get_run=lambda identity: run if identity == "judge" else {"phase": RunPhase.SUBMITTED},
        set_device=lambda identity, device: calls.append("clear-device" if device is None else "set-device"),
        transition=lambda identity, phase, **kwargs: run.update(phase=phase),
    )
    device = SimpleNamespace(docker_network="network", asdict=lambda: {})
    orchestrator = object.__new__(Orchestrator)
    orchestrator.settings = SimpleNamespace(state_root=tmp_path, device_backend="remote")
    orchestrator.state = state
    orchestrator._run_lock = lambda identity: nullcontext()
    orchestrator._allocate_device = lambda *args: calls.append("allocate") or device
    orchestrator.devices = SimpleNamespace(adb=lambda *args: calls.append("device-log"),
        destroy=lambda *args: calls.append("destroy"), remove_network=lambda *args: calls.append("remove-network"))
    validator = RunServiceManager.__new__(RunServiceManager)
    validator.settings = orchestrator.settings
    orchestrator.services = SimpleNamespace(
        validate_network_context=validator.validate_network_context,
        _validate_submission=lambda path: {"port": 8080, "device_loopback_port": 20080},
            start_proxy=lambda *args, **kwargs: calls.append("start-proxy"),
            cleanup=lambda *args: calls.append("cleanup"))

    def install(*args):
        calls.append("install-ca")
        if install_fails:
            raise CertificateError("CA install failed")

    orchestrator.certificates = SimpleNamespace(register_loopback_and_install=install)
    orchestrator._rubric_for = lambda task: tmp_path / "rubric.md"
    orchestrator._read_start_execution = lambda evidence: {"exit_code": 0}
    result = SimpleNamespace(judge={})
    result.asdict = lambda: {"judge": result.judge}
    orchestrator.agent_judge = SimpleNamespace(prepare_judge_input=lambda *args, **kwargs: None,
                                              finalize=lambda *args: result)

    def replay(*args, **kwargs):
        assert "install-ca" in calls
        calls.append("replay")
        return {"exit_code": 0}

    orchestrator.agents = SimpleNamespace(run_judge=replay)
    arguments = dict(judge_provider="claude", judge_model="unused", judge_reasoning_effort="",
                     judge_timeout=60, credentials=None, codex_auth=None)
    if install_fails:
        with pytest.raises(CertificateError):
            orchestrator.grade_submission("judge", "source", SimpleNamespace(device_backend="remote"), **arguments)
        assert "replay" not in calls
        assert run["phase"] == RunPhase.FAILED
    else:
        orchestrator.grade_submission("judge", "source", SimpleNamespace(device_backend="remote"), **arguments)
        assert calls.index("start-proxy") < calls.index("allocate")
        assert calls.index("install-ca") < calls.index("replay")
        assert run["phase"] == RunPhase.COMPLETED
    assert calls[-4:] == ["destroy", "clear-device", "cleanup", "remove-network"]


def test_grade_cleanup_failure_does_not_replace_result() -> None:
    calls = []
    device = SimpleNamespace(docker_network="network")
    orchestrator = object.__new__(Orchestrator)
    orchestrator.services = SimpleNamespace(
        cleanup=lambda run_id: calls.append("cleanup")
    )

    def destroy(_device):
        calls.append("destroy")
        raise DeviceError("wireless transport disconnected")

    orchestrator.devices = SimpleNamespace(
        destroy=destroy,
        remove_network=lambda network: calls.append("remove-network"),
    )
    events = []
    orchestrator.state = SimpleNamespace(
        set_device=lambda run_id, value: calls.append("clear-device"),
        add_event=lambda run_id, kind, payload: events.append((kind, payload)),
    )

    orchestrator._cleanup_after_grade("judge", device)

    assert calls == ["destroy", "remove-network"]
    assert events == [
        (
            "cleanup.warning",
            {
                "errors": [
                    {
                        "stage": "device",
                        "error": "wireless transport disconnected",
                    },
                    {
                        "stage": "services",
                        "error": "cleanup skipped until device reverse mappings are removed",
                    }
                ]
            },
        )
    ]
