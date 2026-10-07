from datetime import UTC, datetime
from types import SimpleNamespace

from webviewbench.orchestrator import Orchestrator


def test_remaining_seconds_rounds_up_and_never_goes_negative() -> None:
    now = datetime(2026, 8, 18, 12, 0, 0, 500_000, tzinfo=UTC)
    assert Orchestrator._remaining_seconds(
        "2026-08-18T12:00:10+00:00", now
    ) == 10
    assert Orchestrator._remaining_seconds(
        "2026-08-18T11:59:59+00:00", now
    ) == 0


def test_remaining_seconds_accepts_legacy_naive_utc_deadline() -> None:
    now = datetime(2026, 8, 18, 12, 0, 0, tzinfo=UTC)
    assert Orchestrator._remaining_seconds("2026-08-18T12:01:00", now) == 60


def test_public_status_exposes_loopback_port_range() -> None:
    orchestrator = object.__new__(Orchestrator)
    orchestrator.settings = SimpleNamespace(
        device_loopback_port_min=20000, device_loopback_port_max=20999
    )
    orchestrator.state = SimpleNamespace(get_run=lambda run_id: {
        "id": run_id,
        "task_id": "task",
        "phase": "PRACTICE",
        "deadline": "2099-01-01T00:00:00+00:00",
        "device": {"ready": True, "generation": 1},
    })
    orchestrator.services = SimpleNamespace(loopback=lambda run_id: None)
    orchestrator.certificates = SimpleNamespace(
        registry=lambda run_id: {"domains": []}
    )

    status = orchestrator.public_status("run")

    assert status["capabilities"]["loopback"] == {
        "device_port_min": 20000,
        "device_port_max": 20999,
    }
