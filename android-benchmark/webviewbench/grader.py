from __future__ import annotations

import json
from pathlib import Path

from .device import HostEmulatorBackend
from .models import DeviceRecord, GradeResult, TaskManifest


class FileGrader:
    VERSION = "file-grader-v1"

    def grade(
        self,
        backend: HostEmulatorBackend,
        device: DeviceRecord,
        task: TaskManifest,
        evidence_dir: Path,
        service_probe: dict | None = None,
    ) -> GradeResult:
        evidence_dir.mkdir(parents=True, exist_ok=True)
        actual = backend.adb(device, "exec-out", "cat", task.expected_file)
        actual_value = actual.stdout
        (evidence_dir / "actual.txt").write_text(actual_value, encoding="utf-8")
        (evidence_dir / "expected.sha256").write_text(
            __import__("hashlib").sha256(task.expected_value.encode()).hexdigest() + "\n",
            encoding="utf-8",
        )
        packages = backend.adb(device, "shell", "pm", "list", "packages")
        (evidence_dir / "packages.txt").write_text(packages.stdout, encoding="utf-8")
        file_passed = actual.returncode == 0 and actual_value == task.expected_value
        service_passed = True
        if task.service_domain and task.expected_service_value:
            service_probe = service_probe or {}
            (evidence_dir / "service-probe.json").write_text(
                json.dumps(service_probe, indent=2, ensure_ascii=False), encoding="utf-8"
            )
            service_passed = (
                service_probe.get("returncode") == 0
                and task.expected_service_value in str(service_probe.get("body", ""))
                and service_probe.get("final_route_seen") is True
            )
        passed = file_passed and service_passed
        result = GradeResult(
            score=100 if passed else 0,
            passed=passed,
            criteria=[
                {
                    "name": "final-device-file",
                    "passed": file_passed,
                    "path": task.expected_file,
                    "expected_sha256": __import__("hashlib").sha256(task.expected_value.encode()).hexdigest(),
                }
            ],
            evidence=["evidence/actual.txt", "evidence/expected.sha256", "evidence/packages.txt"],
            grader_version=self.VERSION,
            failure_reason=None if passed else f"expected file content was not found at {task.expected_file}",
        )
        if task.service_domain:
            result.criteria.append(
                {
                    "name": "final-submission-https",
                    "passed": service_passed,
                    "domain": task.service_domain,
                }
            )
            result.evidence.append("evidence/service-probe.json")
        (evidence_dir.parent / "result.json").write_text(
            json.dumps(result.asdict(), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return result
