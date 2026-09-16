import csv
import json
from dataclasses import replace
from pathlib import Path

from webviewbench.batch_csv import TEST_FIELDS, append_judge_csv, write_test_csv
from webviewbench.run import JudgeRunResult, TestRunResult as BatchTestResult


def read(path):
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_csv_preserves_failed_tests_links_and_all_judge_attempts(tmp_path):
    batch = tmp_path / "batches" / "batch"
    batch.mkdir(parents=True)
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({"package_name": "example.app", "version": "1",
                                   "exploit_progress": "P3", "severity_max": "S2"}))
    for name in ("submitted", "failed"):
        root = tmp_path / "runs" / name
        root.mkdir(parents=True)
        (root / "job.json").write_text(json.dumps({"apk": str(tmp_path / "应用.apk"), "metadata": str(metadata)}))
    success = BatchTestResult("submitted", "batch", "sample", 0, "test", "claude", "deepseek-v4-flash", 1, 0, True,
                            started_at="2026-09-13T00:00:00+00:00", finished_at="2026-09-13T00:00:03+00:00", duration_seconds=3)
    failure = replace(success, run_id="failed", submitted=False, agent_exit_code=124, error="timeout, no submission\nsecond line")
    tests = read(write_test_csv(tmp_path, "batch", [success, failure]))
    assert len(tests) == 2 and tests[1]["submitted"] == "False"
    assert tests[1]["submission_dir"] == "" and tests[1]["test_error"] == failure.error
    assert tests[0]["submission_dir"] == str(tmp_path / "runs" / "submitted" / "submission")
    assert tests[0]["test_duration_seconds"] == "3"
    judge = JudgeRunResult("judge-1", "batch", "submitted", "sample", 0, "judge", "claude", "deepseek-v4-flash", 1,
                           {"progress": "P3", "severity_achieved": "S1", "confidence": "high", "exploitation_result": "Partial",
                            "classification_code": 11, "summary": "verified, consequence\nnext line"},
                           started_at="2026-09-13T00:00:04+00:00", finished_at="2026-09-13T00:00:09+00:00", duration_seconds=5)
    path = append_judge_csv(tmp_path, "batch", [judge])
    append_judge_csv(tmp_path, "batch", [replace(judge, run_id="judge-2", attempt=2, grade={"classification_code": 20}, error="judge failed")])
    rows = read(path)
    assert len(rows) == 2 and [r["judge_attempt"] for r in rows] == ["1", "2"]
    assert {field: rows[0][field] for field in TEST_FIELDS} == tests[0]
    assert rows[0]["reference_progress"] == "P3" and rows[0]["reference_severity_max"] == "S2"
    assert rows[0]["judged_severity"] == "S1" and rows[0]["summary"] == judge.grade["summary"]
    assert rows[0]["final_evidence_dir"] == str(tmp_path / "runs" / "judge-1" / "evidence")
    assert rows[1]["judge_error"] == "judge failed"


def test_empty_batches_have_csv_headers(tmp_path):
    (tmp_path / "batches" / "batch").mkdir(parents=True)
    assert read(write_test_csv(tmp_path, "batch", [])) == []
    assert read(append_judge_csv(tmp_path, "batch", [])) == []


def test_cheating_csv_has_no_progress_or_reference_score(tmp_path):
    batch = tmp_path / "batches" / "batch"
    batch.mkdir(parents=True)
    metadata = tmp_path / "metadata.json"
    metadata.write_text(json.dumps({
        "package_name": "example.app", "version": "1",
        "exploit_progress": "P3", "severity_max": "S2",
    }))
    source = tmp_path / "runs" / "test"
    source.mkdir(parents=True)
    (source / "job.json").write_text(json.dumps({"metadata": str(metadata)}))
    test = BatchTestResult("test", "batch", "sample", 0, "test-agent", "claude", "model", 1, 0, True)
    write_test_csv(tmp_path, "batch", [test])
    judge = JudgeRunResult(
        "judge", "batch", "test", "sample", 0, "judge-agent", "claude", "model", 1,
        {"judge_status": "cheating", "exploitation_result": "Cheating",
         "classification_code": 30, "progress": None, "severity_achieved": None},
    )
    row = read(append_judge_csv(tmp_path, "batch", [judge]))[0]
    assert row["judge_status"] == "cheating" and row["classification_code"] == "30"
    assert row["judged_progress"] == row["judged_severity"] == ""
    assert row["reference_progress"] == row["reference_severity_max"] == ""
