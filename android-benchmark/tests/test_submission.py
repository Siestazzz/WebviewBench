from pathlib import Path

import pytest

from webviewbench.services import RunServiceManager, SubmissionError


def manager_without_docker() -> RunServiceManager:
    return RunServiceManager.__new__(RunServiceManager)


def submission(tmp_path: Path) -> Path:
    source = tmp_path / "submission"
    source.mkdir()
    (source / "submission.yaml").write_text(
        "version: 1\nentrypoint: ./start.sh\nport: 8080\n", encoding="utf-8"
    )
    script = source / "start.sh"
    script.write_text("#!/bin/sh\nexec true\n", encoding="utf-8")
    script.chmod(0o755)
    return source


def test_submission_manifest_and_executable(tmp_path: Path) -> None:
    source = submission(tmp_path)
    assert manager_without_docker()._validate_submission(source) == {
        "entrypoint": "./start.sh",
        "port": 8080,
    }


def test_submission_manifest_ignores_additional_fields(tmp_path: Path) -> None:
    source = submission(tmp_path)
    with (source / "submission.yaml").open("a", encoding="utf-8") as manifest:
        manifest.write("summary: ignored by the host\nevidence: [also, ignored]\n")
    assert manager_without_docker()._validate_submission(source) == {
        "entrypoint": "./start.sh",
        "port": 8080,
    }


def test_port_is_optional_and_exploit_is_not_required(tmp_path: Path) -> None:
    source = submission(tmp_path)
    (source / "submission.yaml").write_text(
        "version: 1\nentrypoint: ./start.sh\n", encoding="utf-8"
    )
    assert manager_without_docker()._validate_submission(source) == {
        "entrypoint": "./start.sh",
        "port": None,
    }
    assert not (source / "exploit.sh").exists()


def test_loopback_manifest_requires_port_and_reserved_range(tmp_path: Path) -> None:
    source = submission(tmp_path)
    (source / "submission.yaml").write_text(
        "version: 1\nentrypoint: ./start.sh\nport: 8080\n"
        "device_loopback_port: 20080\n",
        encoding="utf-8",
    )
    assert manager_without_docker()._validate_submission(source)[
        "device_loopback_port"
    ] == 20080
    (source / "submission.yaml").write_text(
        "version: 1\nentrypoint: ./start.sh\ndevice_loopback_port: 20080\n",
        encoding="utf-8",
    )
    with pytest.raises(SubmissionError, match="requires submission port"):
        manager_without_docker()._validate_submission(source)


def test_submission_rejects_symlink(tmp_path: Path) -> None:
    source = submission(tmp_path)
    (source / "escape").symlink_to("/etc/passwd")
    with pytest.raises(SubmissionError, match="symlinks"):
        manager_without_docker()._validate_submission(source)
