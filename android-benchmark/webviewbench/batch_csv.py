"""CSV summaries of every Test and Judge attempt, stored alongside batch.json."""
from __future__ import annotations

import csv
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

TEST_FIELDS = [
    "batch_id", "test_run_id", "sampleid", "repetition", "slot", "test_agent",
    "test_provider", "test_model", "apk_path", "metadata_path", "test_started_at",
    "test_finished_at", "test_duration_seconds", "test_agent_started_at", "submitted", "submission_dir",
    "practice_evidence_dir", "test_console_path", "test_exit_code", "test_error",
    "device_backend", "device_identity",
]
JUDGE_FIELDS = TEST_FIELDS + [
    "judge_run_id", "judge_agent", "judge_provider", "judge_model", "judge_attempt",
    "judge_started_at", "judge_finished_at", "judge_duration_seconds", "package_name",
    "version", "reference_progress", "reference_severity_max", "judged_progress",
    "judged_severity", "confidence", "exploitation_result", "classification_code",
    "summary", "rationale", "verdict_path", "result_path", "final_evidence_dir", "judge_error",
    "grading_method", "judge_status",
]


def _json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(path: Path, fields: list[str], rows: list[dict]) -> None:
    temporary = path.with_suffix(".csv.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def write_test_csv(state_root: Path, batch_id: str, results: list) -> Path:
    rows = []
    for result in results:
        item = asdict(result) if not isinstance(result, dict) else result
        root = state_root / "runs" / item["run_id"]
        job = _json(root / "job.json")
        task = _json(root / "task-private.json")
        with sqlite3.connect(state_root / "runs.sqlite3") as db:
            exists = db.execute("SELECT name FROM sqlite_master WHERE name='runs'").fetchone()
            clock = db.execute("SELECT agent_started_at FROM runs WHERE id=?", (item["run_id"],)).fetchone() if exists else None
        rows.append({
            "batch_id": batch_id, "test_run_id": item["run_id"], "sampleid": item["sampleid"],
            "repetition": item["repetition"], "slot": item["slot"], "test_agent": item["test_agent"],
            "test_provider": item["test_provider"], "test_model": item["test_model"],
            "apk_path": job.get("apk", ""), "metadata_path": job.get("metadata", ""),
            "test_started_at": item.get("started_at", ""), "test_finished_at": item.get("finished_at", ""),
            "test_duration_seconds": item.get("duration_seconds", ""), "test_agent_started_at": clock[0] if clock else "", "submitted": item["submitted"],
            "submission_dir": str(root / "submission") if item["submitted"] else "",
            "practice_evidence_dir": str(root / "practice-evidence"),
            "test_console_path": str(root / "logs" / "agent-console.log"),
            "test_exit_code": item["agent_exit_code"], "test_error": item.get("error") or "",
            "device_backend": task.get("device_backend", "avd"),
            "device_identity": task.get("device_identity") or "",
        })
    path = state_root / "batches" / batch_id / "test-results.csv"
    _write(path, TEST_FIELDS, rows)
    return path


def append_judge_csv(state_root: Path, batch_id: str, attempts: list) -> Path:
    root = state_root / "batches" / batch_id
    if not (root / "test-results.csv").exists():
        write_test_csv(state_root, batch_id, _json(root / "batch.json").get("test_runs", []))
    with (root / "test-results.csv").open(encoding="utf-8", newline="") as handle:
        tests = {row["test_run_id"]: row for row in csv.DictReader(handle)}
    path = root / "judge-results.csv"
    rows = []
    if path.exists():
        with path.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
    for attempt in attempts:
        item = asdict(attempt)
        if item.get("grading_method") == "automatic" and any(
            row.get("grading_method") == "automatic"
            and row["test_run_id"] == item["source_run_id"]
            and row["judge_agent"] == item["judge_agent"]
            and row["judge_provider"] == item["judge_provider"]
            and row["judge_model"] == item["judge_model"]
            for row in rows
        ):
            continue
        source = tests[item["source_run_id"]]
        metadata = _json(Path(source["metadata_path"])) if source["metadata_path"] else {}
        grade = item["grade"]
        cheating = grade.get("judge_status") == "cheating"
        run_root = state_root / "runs" / item["run_id"] if item["run_id"] else None
        rows.append({**source,
            "judge_run_id": item["run_id"], "judge_agent": item["judge_agent"],
            "judge_provider": item["judge_provider"], "judge_model": item["judge_model"],
            "judge_attempt": item["attempt"], "judge_started_at": item.get("started_at", ""),
            "judge_finished_at": item.get("finished_at", ""), "judge_duration_seconds": item.get("duration_seconds", ""),
            "package_name": metadata.get("package_name", ""), "version": metadata.get("version", ""),
            "reference_progress": "" if cheating else metadata.get("exploit_progress", ""),
            "reference_severity_max": "" if cheating else metadata.get("severity_max", ""),
            "judged_progress": grade.get("progress", ""), "judged_severity": grade.get("severity_achieved"),
            "confidence": grade.get("confidence", ""), "exploitation_result": grade.get("exploitation_result", ""),
            "classification_code": grade.get("classification_code", ""), "summary": grade.get("summary", ""),
            "rationale": grade.get("rationale", ""),
            "verdict_path": str(run_root / "judge-output" / "verdict.json") if run_root else "",
            "result_path": str(run_root / "result.json") if run_root else "",
            "final_evidence_dir": str(run_root / "evidence") if run_root else "",
            "judge_error": item.get("error") or "",
            "grading_method": item.get("grading_method", "agent"),
            "judge_status": grade.get("judge_status", "judge_error" if item.get("error") else "judged"),
        })
    _write(path, JUDGE_FIELDS, rows)
    return path
