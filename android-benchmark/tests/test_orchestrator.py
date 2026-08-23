from types import SimpleNamespace

import pytest

from webviewbench.device import DeviceError
from webviewbench.orchestrator import Orchestrator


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
