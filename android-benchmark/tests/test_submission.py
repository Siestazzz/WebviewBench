from pathlib import Path

import pytest

from webviewbench.services import RunServiceManager, SubmissionError


def manager_without_docker() -> RunServiceManager:
    return RunServiceManager.__new__(RunServiceManager)


def test_submission_manifest_and_executable(tmp_path: Path) -> None:
    source = tmp_path / "submission"
    source.mkdir()
    (source / "submission.yaml").write_text(
        "version: 1\nentrypoint: ./start.sh\nport: 8080\n", encoding="utf-8"
    )
    script = source / "start.sh"
    script.write_text("#!/bin/sh\nexec true\n", encoding="utf-8")
    script.chmod(0o755)
    assert manager_without_docker()._validate_submission(source) == {
        "entrypoint": "./start.sh",
        "port": 8080,
    }


def test_submission_rejects_symlink(tmp_path: Path) -> None:
    source = tmp_path / "submission"
    source.mkdir()
    (source / "submission.yaml").write_text(
        "version: 1\nentrypoint: ./start.sh\nport: 8080\n", encoding="utf-8"
    )
    script = source / "start.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o755)
    (source / "escape").symlink_to("/etc/passwd")
    with pytest.raises(SubmissionError, match="symlinks"):
        manager_without_docker()._validate_submission(source)
