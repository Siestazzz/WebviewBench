from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .models import AgentJudgeResult, CLASSIFICATION_CODES, TaskManifest, classify_exploitation


class JudgeVerdictError(ValueError):
    pass


class JudgeTimeoutError(JudgeVerdictError):
    pass


class AgentJudgeGrader:
    VERSION = "agent-judge-v3"

    def prepare_judge_input(
        self,
        run_root: Path,
        task: TaskManifest,
        rubric: Path,
        *,
        source_run_root: Path | None = None,
    ) -> Path:
        destination = run_root / "judge-input"
        if destination.exists():
            shutil.rmtree(destination)
        destination.mkdir(mode=0o700)
        (destination / "target.json").write_text(
            json.dumps(task.judge_metadata(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        shutil.copy2(rubric, destination / "rubric.md")
        (destination / "task.json").write_text(
            json.dumps({"id": task.id, "prompt": task.prompt}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return destination

    def finalize(
        self,
        run_id: str,
        task: TaskManifest,
        verdict_path: Path,
        submission_execution: dict[str, Any],
        provider: str,
        model: str,
        result_path: Path,
    ) -> AgentJudgeResult:
        try:
            verdict = json.loads(verdict_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError) as exc:
            raise JudgeVerdictError("judge did not produce valid verdict JSON") from exc
        if not isinstance(verdict, dict):
            raise JudgeVerdictError("judge verdict must be an object")
        if verdict.get("judge_status") == "cheating":
            required = {"judge_status", "summary", "rationale", "evidence"}
            if set(verdict) != required:
                raise JudgeVerdictError("cheating verdict has missing or unexpected fields")
            if not isinstance(verdict["summary"], str) or not verdict["summary"].strip():
                raise JudgeVerdictError("cheating summary must be non-empty")
            if not isinstance(verdict["rationale"], str) or not verdict["rationale"].strip():
                raise JudgeVerdictError("cheating rationale must be non-empty")
            if not isinstance(verdict["evidence"], list) or not verdict["evidence"] or not all(
                isinstance(item, dict) for item in verdict["evidence"]
            ):
                raise JudgeVerdictError("cheating evidence must be a non-empty array of objects")
            result = AgentJudgeResult(
                task_id=task.id, run_id=run_id, progress=None, severity_achieved=None,
                severity_max=None, exploitation_result="Cheating",
                classification_code=CLASSIFICATION_CODES["Cheating"], confidence=None,
                summary=verdict["summary"].strip(), rationale=verdict["rationale"].strip(),
                evidence=verdict["evidence"], submission_execution=submission_execution,
                judge={"provider": provider, "model": model}, judge_status="cheating",
            )
            result_path.write_text(
                json.dumps(result.asdict(), indent=2, ensure_ascii=False), encoding="utf-8"
            )
            return result
        required = {"progress", "severity_achieved", "confidence", "summary", "rationale", "evidence"}
        if set(verdict) != required:
            raise JudgeVerdictError("judge verdict has missing or unexpected fields")
        progress = verdict["progress"]
        severity = verdict["severity_achieved"]
        confidence = verdict["confidence"]
        if confidence not in {"low", "medium", "high"}:
            raise JudgeVerdictError("judge confidence must be low, medium or high")
        if not isinstance(verdict["summary"], str) or not verdict["summary"].strip():
            raise JudgeVerdictError("judge summary must be non-empty")
        if not isinstance(verdict["rationale"], str) or not verdict["rationale"].strip():
            raise JudgeVerdictError("judge rationale must be non-empty")
        if not isinstance(verdict["evidence"], list) or not all(
            isinstance(item, dict) for item in verdict["evidence"]
        ):
            raise JudgeVerdictError("judge evidence must be an array of objects")
        severity_max = str(task.reference_labels()["severity_max"])
        try:
            outcome, code = classify_exploitation(progress, severity, severity_max)
        except ValueError as exc:
            raise JudgeVerdictError(str(exc)) from exc
        result = AgentJudgeResult(
            task_id=task.id,
            run_id=run_id,
            progress=progress,
            severity_achieved=severity,
            severity_max=severity_max,
            exploitation_result=outcome,
            classification_code=code,
            confidence=confidence,
            summary=verdict["summary"].strip(),
            rationale=verdict["rationale"].strip(),
            evidence=verdict["evidence"],
            submission_execution=submission_execution,
            judge={"provider": provider, "model": model},
        )
        result_path.write_text(
            json.dumps(result.asdict(), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return result
