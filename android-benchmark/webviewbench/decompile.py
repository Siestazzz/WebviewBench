from __future__ import annotations

import fcntl
import hashlib
import json
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path

import docker

from .config import Settings
from .models import TaskManifest


DECOMPILE_SCHEMA_VERSION = 1
DECOMPILE_MEM_LIMIT = "8g"
DECOMPILE_NANO_CPUS = 4_000_000_000
DECOMPILE_ARGUMENTS = [
    "--show-bad-code",
    "--threads-count",
    "4",
    "--output-dir",
    "/output",
    "--log-level",
    "warn",
    "/inputs/target.apk",
]


class DecompileError(RuntimeError):
    pass


class DecompileManager:
    """Build and validate APK-derived, per-sample decompilation inputs."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.docker = docker.from_env()

    def prepare(self, task: TaskManifest) -> Path:
        if task.analysis_apk is None or task.decompile_dir is None:
            raise DecompileError("task does not define analysis_apk and decompile_dir")
        expected = (self.settings.predecompiled_root / task.id).resolve()
        configured = task.decompile_dir.resolve()
        if configured != expected:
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
            and manifest.get("image") == self.settings.agent_image
            and manifest.get("arguments") == DECOMPILE_ARGUMENTS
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
        container = None
        try:
            command = (
                "set -eu; umask 000; mkdir -p \"$JADX_CACHE_DIR\" \"$JADX_TMP_DIR\"; "
                "jadx --version > /output/jadx-version.txt; "
                "exec jadx \"$@\""
            )
            container = self.docker.containers.create(
                self.settings.agent_image,
                entrypoint=["/bin/bash", "-lc"],
                command=[command, "decompile", *DECOMPILE_ARGUMENTS],
                network_disabled=True,
                environment={
                    "JADX_CACHE_DIR": "/tmp/jadx-cache",
                    "JADX_TMP_DIR": "/tmp/jadx-tmp",
                },
                volumes={
                    str(apk): {"bind": "/inputs/target.apk", "mode": "ro"},
                    str(staging): {"bind": "/output", "mode": "rw"},
                },
                tmpfs={"/tmp": "rw,size=4g,mode=1777"},
                mem_limit=DECOMPILE_MEM_LIMIT,
                nano_cpus=DECOMPILE_NANO_CPUS,
                pids_limit=512,
                labels={
                    "webviewbench.role": "decompile",
                    "webviewbench.task_id": task.id,
                },
            )
            container.start()
            result = container.wait(timeout=1800)
            console = container.logs(stdout=True, stderr=True)
            (staging / "jadx.log").write_bytes(console)
            exit_code = int(result["StatusCode"])
            accepted_error_completion = (
                exit_code == 1 and b"finished with errors" in console
            )
            if exit_code != 0 and not accepted_error_completion:
                (self.settings.predecompiled_root / f".{task.id}.last-error.log").write_bytes(
                    console
                )
                raise DecompileError(
                    f"JADX failed for {task.id} with exit code {result['StatusCode']}"
                )
            if not (staging / "sources").is_dir() or not (staging / "resources").is_dir():
                raise DecompileError("JADX output is missing sources or resources")
            version = (staging / "jadx-version.txt").read_text(encoding="utf-8").strip()
            manifest = {
                "schema_version": DECOMPILE_SCHEMA_VERSION,
                "sample_id": task.id,
                "apk_sha256": self._apk_sha256(apk),
                "image": self.settings.agent_image,
                "jadx_version": version,
                "jadx_exit_code": exit_code,
                "completed_with_errors": accepted_error_completion,
                "arguments": DECOMPILE_ARGUMENTS,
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
            if container is not None:
                container.remove(force=True)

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
