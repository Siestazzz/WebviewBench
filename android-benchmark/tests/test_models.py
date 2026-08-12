from pathlib import Path

import pytest

from webviewbench.models import ALLOWED_TRANSITIONS, RunPhase, TaskManifest


def test_final_is_irreversible() -> None:
    assert RunPhase.PRACTICE not in ALLOWED_TRANSITIONS[RunPhase.FINAL]
    assert RunPhase.PRACTICE not in ALLOWED_TRANSITIONS[RunPhase.SUBMITTED]
    assert RunPhase.SUBMITTED in ALLOWED_TRANSITIONS[RunPhase.FINAL]


def test_file_grader_path_is_restricted() -> None:
    task = TaskManifest(
        id="bad",
        prompt="bad",
        grader="file",
        expected_file="/sdcard/result.txt",
        expected_value="x",
    )
    with pytest.raises(ValueError, match="/data/local/tmp"):
        task.validate()

