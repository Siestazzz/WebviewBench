import sqlite3
from pathlib import Path

import pytest

from webviewbench.models import RunPhase
from webviewbench.state import StateStore


def test_state_machine_generations_without_dryrun_counter(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.sqlite3")
    store.create_run("run1", "task", 0, "secret", 60)
    store.transition("run1", RunPhase.PRACTICE)
    assert store.next_generation("run1") == 1
    assert not hasattr(store, "next_dryrun")
    store.transition("run1", RunPhase.FINAL)
    store.transition("run1", RunPhase.SUBMITTED)
    assert store.get_run("run1")["phase"] == RunPhase.SUBMITTED
    with pytest.raises(ValueError, match="invalid transition"):
        store.transition("run1", RunPhase.PRACTICE)


def test_token_scope(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.sqlite3")
    store.create_run("run1", "task", 0, "secret", 60)
    assert store.get_run_by_token("secret")["id"] == "run1"
    with pytest.raises(KeyError):
        store.get_run_by_token("wrong")


def test_legacy_database_remains_writable_without_using_old_columns(tmp_path: Path) -> None:
    database = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE runs (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL,
                phase TEXT NOT NULL,
                slot INTEGER NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                deadline TEXT NOT NULL,
                replacements INTEGER NOT NULL DEFAULT 0,
                max_replacements INTEGER NOT NULL,
                generation INTEGER NOT NULL DEFAULT 0,
                device_json TEXT,
                end_reason TEXT,
                error TEXT
            )
            """
        )
    store = StateStore(database)
    store.create_run("run2", "task", 0, "token", 60)
    assert store.get_run("run2")["phase"] == RunPhase.QUEUED
    assert store.get_run("run2")["run_kind"] == "test"


def test_batches_and_judge_attempts_are_persisted_without_overwriting(
    tmp_path: Path,
) -> None:
    store = StateStore(tmp_path / "state.sqlite3")
    store.create_batch("batch", "agent-judge", {"version": 1})
    store.create_run(
        "test-run",
        "sample",
        0,
        "test-token",
        60,
        run_kind="test",
        batch_id="batch",
        profile_id="test-agent",
    )
    store.transition("test-run", RunPhase.PRACTICE)
    store.transition("test-run", RunPhase.FINAL)
    store.transition("test-run", RunPhase.SUBMITTED)

    assert store.next_attempt("test-run", "judge") == 1
    store.create_run(
        "judge-run-1",
        "sample",
        0,
        "judge-token-1",
        60,
        run_kind="judge",
        batch_id="batch",
        source_run_id="test-run",
        profile_id="judge",
        attempt=1,
    )
    store.transition("judge-run-1", RunPhase.GRADING)
    store.transition("judge-run-1", RunPhase.COMPLETED)

    assert store.next_attempt("test-run", "judge") == 2
    assert store.get_batch("batch")["task_kind"] == "agent-judge"
    assert [item["id"] for item in store.batch_runs("batch", "test")] == [
        "test-run"
    ]


def test_agent_clock_starts_after_preparation_and_cannot_be_extended(tmp_path):
    from datetime import datetime, timedelta
    store = StateStore(tmp_path / "state.sqlite3")
    store.create_run("run", "sample", 0, "token", 2700)
    with store._connect() as db:
        db.execute("UPDATE runs SET deadline=? WHERE id='run'", ((datetime.now().astimezone()-timedelta(seconds=10)).isoformat(),))
    store.transition("run", RunPhase.PRACTICE)
    first = store.start_agent_clock("run", 2700)
    assert datetime.fromisoformat(first["deadline"])-datetime.fromisoformat(first["agent_started_at"]) == timedelta(seconds=2700)
    repeated = store.start_agent_clock("run", 9999)
    assert repeated["deadline"] == first["deadline"]
    assert repeated["agent_started_at"] == first["agent_started_at"]
