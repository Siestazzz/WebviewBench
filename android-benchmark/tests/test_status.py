from datetime import UTC, datetime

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
