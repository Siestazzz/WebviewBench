from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path

from .config import Settings
from .models import TaskManifest


DECOMPILE_SCHEMA_VERSION = 2
DECOMPILE_ARGUMENTS = [
    "--show-bad-code",
    "--threads-count",
    "4",
    "--log-level",
    "warn",
]
APK_SMOKE_DECOMPILE_ARGUMENTS = [
    "--no-src",
    "--threads-count",
    "4",
    "--log-level",
    "warn",
]


class DecompileError(RuntimeError):
    pass


class DecompileManager:
    """Build and validate APK-derived, per-sample decompilation inputs."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def prepare(self, task: TaskManifest) -> Path:
        if task.analysis_apk is None:
            raise DecompileError("task does not define analysis_apk")
        expected = (self.settings.predecompiled_root / task.id).resolve()
        if task.decompile_dir is not None and task.decompile_dir.resolve() != expected:
            raise DecompileError(
                f"decompile_dir must be named after the sample id: {expected}"
            )
        self.settings.predecompiled_root.mkdir(parents=True, exist_ok=True)
        lock_path = self.settings.predecompiled_root / f".{task.id}.lock"
        with lock_path.open("a+b") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            if self._is_current(task, expected):
                self._validate_tree(expected)
                return expected
            return self._build(task, expected)

    def _is_current(self, task: TaskManifest, target: Path) -> bool:
        manifest_path = target / "build.json"
        if not manifest_path.is_file():
            return False
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return (
            manifest.get("schema_version") == DECOMPILE_SCHEMA_VERSION
            and manifest.get("sample_id") == task.id
            and manifest.get("apk_sha256") == self._apk_sha256(task.analysis_apk)
            and manifest.get("backend") == "host"
            and manifest.get("jadx_version") == self._jadx_version()
            and manifest.get("arguments") == self._arguments(task)
            and (target / "sources").is_dir()
            and (target / "resources").is_dir()
            and (target / ".complete").is_file()
        )

    def _build(self, task: TaskManifest, target: Path) -> Path:
        apk = task.analysis_apk
        if apk is None:
            raise DecompileError("task has no analysis APK")
        staging = self.settings.predecompiled_root / f".{task.id}.building-{uuid.uuid4().hex}"
        staging.mkdir(mode=0o777)
        staging.chmod(0o777)
        temporary_root = self.settings.predecompiled_root / f".{task.id}.jadx-tmp-{uuid.uuid4().hex}"
        temporary_root.mkdir(mode=0o700)
        try:
            jadx = self._jadx()
            version = self._jadx_version()
            arguments = self._arguments(task)
            environment = os.environ.copy()
            environment.setdefault(
                "JADX_CACHE_DIR", str(self.settings.predecompiled_root / ".jadx-cache")
            )
            environment["JADX_TMP_DIR"] = str(temporary_root)
            command = [
                str(jadx),
                *arguments,
                "--output-dir",
                str(staging),
                str(apk),
            ]
            try:
                result = subprocess.run(
                    command,
                    env=environment,
                    capture_output=True,
                    timeout=1800,
                )
            except subprocess.TimeoutExpired as exc:
                console = (exc.stdout or b"") + (exc.stderr or b"")
                (self.settings.predecompiled_root / f".{task.id}.last-error.log").write_bytes(
                    console
                )
                raise DecompileError(f"host JADX timed out for {task.id}") from exc
            console = result.stdout + result.stderr
            (staging / "jadx.log").write_bytes(console)
            exit_code = result.returncode
            accepted_error_completion = (
                exit_code == 1 and b"finished with errors" in console
            )
            if exit_code != 0 and not accepted_error_completion:
                (self.settings.predecompiled_root / f".{task.id}.last-error.log").write_bytes(
                    console
                )
                raise DecompileError(
                    f"host JADX failed for {task.id} with exit code {exit_code}"
                )
            if getattr(task, "grader", None) in {
                "agent-judge-apk-smoke", "agent-judge-network-smoke"
            }:
                (staging / "sources").mkdir(exist_ok=True)
            if not (staging / "sources").is_dir() or not (staging / "resources").is_dir():
                raise DecompileError("JADX output is missing sources or resources")
            (staging / "jadx-version.txt").write_text(version + "\n", encoding="utf-8")
            manifest = {
                "schema_version": DECOMPILE_SCHEMA_VERSION,
                "sample_id": task.id,
                "apk_sha256": self._apk_sha256(apk),
                "backend": "host",
                "jadx_executable": str(jadx),
                "jadx_version": version,
                "jadx_exit_code": exit_code,
                "completed_with_errors": accepted_error_completion,
                "arguments": arguments,
                "completed_at": datetime.now(UTC).isoformat(),
            }
            (staging / "build.json").write_text(
                json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            (staging / ".complete").write_text("complete\n", encoding="utf-8")
            (self.settings.predecompiled_root / f".{task.id}.last-error.log").unlink(
                missing_ok=True
            )
            self._validate_tree(staging)
            self._replace(staging, target)
            return target
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        finally:
            shutil.rmtree(temporary_root, ignore_errors=True)

    def _jadx(self) -> Path:
        jadx = self.settings.jadx_path
        if jadx is None or not jadx.is_file() or not os.access(jadx, os.X_OK):
            raise DecompileError(
                "host JADX executable not found; set WEBVIEWBENCH_JADX or JADX_HOME"
            )
        return jadx

    @staticmethod
    def _arguments(task: TaskManifest) -> list[str]:
        if getattr(task, "grader", None) in {
            "agent-judge-apk-smoke", "agent-judge-network-smoke"
        }:
            return APK_SMOKE_DECOMPILE_ARGUMENTS
        return DECOMPILE_ARGUMENTS

    def _jadx_version(self) -> str:
        result = subprocess.run(
            [str(self._jadx()), "--version"],
            text=True,
            errors="replace",
            capture_output=True,
            timeout=30,
        )
        if result.returncode:
            raise DecompileError(
                f"host JADX version check failed: {(result.stderr or result.stdout).strip()}"
            )
        version = result.stdout.strip()
        if not version:
            raise DecompileError("host JADX returned an empty version")
        return version

    @staticmethod
    def _replace(staging: Path, target: Path) -> None:
        backup = target.with_name(f".{target.name}.previous-{uuid.uuid4().hex}")
        had_target = target.exists()
        if had_target:
            target.rename(backup)
        try:
            staging.rename(target)
        except Exception:
            if had_target:
                backup.rename(target)
            raise
        if had_target:
            shutil.rmtree(backup)

    @staticmethod
    def _validate_tree(root: Path) -> None:
        for path in root.rglob("*"):
            if path.is_symlink():
                raise DecompileError(f"decompile output contains a symlink: {path}")

    @staticmethod
    def _apk_sha256(apk: Path) -> str:
        digest = hashlib.sha256()
        with apk.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
