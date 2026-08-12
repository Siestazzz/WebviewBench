from pathlib import Path

import pytest

from webviewbench.models import RunPhase
from webviewbench.state import StateStore


def test_state_machine_and_replacement_quota(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.sqlite3")
    store.create_run("run1", "task", 0, "secret", 60, 1)
    store.transition("run1", RunPhase.PRACTICE)
    assert store.next_generation("run1", replacement=True) == 1
    with pytest.raises(ValueError, match="quota"):
        store.next_generation("run1", replacement=True)
    store.transition("run1", RunPhase.FINAL)
    with pytest.raises(ValueError, match="invalid transition"):
        store.transition("run1", RunPhase.PRACTICE)


def test_token_scope(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state.sqlite3")
    store.create_run("run1", "task", 0, "secret", 60, 1)
    assert store.get_run_by_token("secret")["id"] == "run1"
    with pytest.raises(KeyError):
        store.get_run_by_token("wrong")

