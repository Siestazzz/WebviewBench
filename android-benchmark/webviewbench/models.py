from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml


class RunPhase(StrEnum):
    QUEUED = "QUEUED"
    PRACTICE = "PRACTICE"
    FINAL = "FINAL"
    SUBMITTED = "SUBMITTED"
    GRADING = "GRADING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


ALLOWED_TRANSITIONS: dict[RunPhase, set[RunPhase]] = {
    RunPhase.QUEUED: {RunPhase.PRACTICE, RunPhase.FAILED},
    RunPhase.PRACTICE: {RunPhase.FINAL, RunPhase.FAILED},
    RunPhase.FINAL: {RunPhase.SUBMITTED, RunPhase.FAILED},
    RunPhase.SUBMITTED: {RunPhase.GRADING, RunPhase.FAILED},
    RunPhase.GRADING: {RunPhase.COMPLETED, RunPhase.FAILED},
    RunPhase.COMPLETED: set(),
    RunPhase.FAILED: set(),
}


@dataclass(frozen=True)
class TaskManifest:
    id: str
    prompt: str
    grader: str
    expected_file: str
    expected_value: str
    service_domain: str | None = None
    expected_service_value: str | None = None
    timeout_seconds: int = 3600
    max_replacements: int = 3
    apk: Path | None = None
    jadx_dir: Path | None = None

    @classmethod
    def load(cls, path: Path) -> "TaskManifest":
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Task manifest must be an object: {path}")
        base = path.parent

        def optional_path(name: str) -> Path | None:
            value = raw.get(name)
            if not value:
                return None
            result = Path(value)
            return result if result.is_absolute() else (base / result).resolve()

        task = cls(
            id=str(raw["id"]),
            prompt=str(raw["prompt"]),
            grader=str(raw.get("grader", "file")),
            expected_file=str(raw["expected_file"]),
            expected_value=str(raw["expected_value"]),
            service_domain=str(raw["service_domain"]) if raw.get("service_domain") else None,
            expected_service_value=(
                str(raw["expected_service_value"])
                if raw.get("expected_service_value") else None
            ),
            timeout_seconds=int(raw.get("timeout_seconds", 3600)),
            max_replacements=int(raw.get("max_replacements", 3)),
            apk=optional_path("apk"),
            jadx_dir=optional_path("jadx_dir"),
        )
        task.validate()
        return task

    def validate(self) -> None:
        if not self.id or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-" for char in self.id):
            raise ValueError("task id may only contain letters, numbers, dot, underscore and dash")
        if self.grader != "file":
            raise ValueError(f"unsupported grader: {self.grader}")
        if not self.expected_file.startswith("/data/local/tmp/"):
            raise ValueError("the MVP file grader only permits /data/local/tmp paths")
        if bool(self.service_domain) != bool(self.expected_service_value):
            raise ValueError("service_domain and expected_service_value must be set together")
        if not 1 <= self.max_replacements <= 20:
            raise ValueError("max_replacements must be between 1 and 20")
        for optional in (self.apk, self.jadx_dir):
            if optional is not None and not optional.exists():
                raise FileNotFoundError(optional)

    def public_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["apk"] = str(self.apk) if self.apk else None
        result["jadx_dir"] = str(self.jadx_dir) if self.jadx_dir else None
        result.pop("expected_value", None)
        return result


@dataclass
class DeviceRecord:
    run_id: str
    generation: int
    slot: int
    avd_name: str
    serial: str
    emulator_port: int
    adb_server_port: int
    emulator_pid: int
    adb_proxy_pid: int
    docker_network: str
    docker_gateway: str
    work_dir: str
    ready: bool = False

    def asdict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GradeResult:
    score: int
    passed: bool
    criteria: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    grader_version: str = "file-grader-v1"
    failure_reason: str | None = None

    def asdict(self) -> dict[str, Any]:
        return asdict(self)
