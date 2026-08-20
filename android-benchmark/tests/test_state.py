import sqlite3
from pathlib import Path

import pytest

from webviewbench.models import RunPhase
from webviewbench.state import StateStore


def test_state_machine_generations_and_dryrun_counter(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.sqlite3")
    store.create_run("run1", "task", 0, "secret", 60)
    store.transition("run1", RunPhase.PRACTICE)
    assert store.next_generation("run1") == 1
    assert store.next_dryrun("run1") == 1
    assert store.next_dryrun("run1") == 2
    with pytest.raises(ValueError, match="dry-run attempt limit"):
        store.next_dryrun("run1", cap=2)
    store.transition("run1", RunPhase.FINAL)
    with pytest.raises(ValueError, match="invalid transition"):
        store.transition("run1", RunPhase.PRACTICE)


def test_token_scope(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.sqlite3")
    store.create_run("run1", "task", 0, "secret", 60)
    assert store.get_run_by_token("secret")["id"] == "run1"
    with pytest.raises(KeyError):
        store.get_run_by_token("wrong")


def test_legacy_database_gains_dryruns_column(tmp_path: Path) -> None:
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
    assert store.next_dryrun("run2") == 1
