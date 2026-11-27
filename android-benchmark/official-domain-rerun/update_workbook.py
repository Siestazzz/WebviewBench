#!/usr/bin/env python3
from __future__ import annotations

import argparse
from copy import copy
import csv
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from openpyxl import load_workbook


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def total_duration(row: dict[str, str]) -> float | str:
    values = []
    for key in ("test_duration_seconds", "judge_duration_seconds"):
        try:
            values.append(float(row[key]))
        except (KeyError, TypeError, ValueError):
            pass
    return round(sum(values), 3) if values else ""


def success_label(row: dict[str, str]) -> str:
    if row.get("judge_status") == "cheating":
        return "无效"
    if row.get("judge_status") != "judged":
        return "未知"
    result = row.get("exploitation_result", "")
    if result in {"Full", "Exceeded", "Completed"}:
        return "是"
    if result == "Partial":
        return "部分"
    return "否"


def normalized_row(row: dict[str, str], state_root: Path, judge_csv: Path) -> dict[str, object]:
    test_run = row.get("test_run_id", "")
    judge_run = row.get("judge_run_id", "")
    test_root = state_root / "runs" / test_run if test_run else None
    judge_root = state_root / "runs" / judge_run if judge_run else None
    return {
        "Test模型": row.get("test_model", ""),
        "Test提供方": row.get("test_provider", ""),
        "Test Agent": row.get("test_agent", ""),
        "Judge模型": row.get("judge_model", ""),
        "Judge提供方": row.get("judge_provider", ""),
        "Judge Agent": row.get("judge_agent", ""),
        "Reference S Max": row.get("reference_severity_max", ""),
        "Judge P": row.get("judged_progress", ""),
        "Judge S": row.get("judged_severity", ""),
        "利用结果": row.get("exploitation_result", ""),
        "利用是否成功": success_label(row),
        "Judge状态": row.get("judge_status", ""),
        "分类代码": row.get("classification_code", ""),
        "置信度": row.get("confidence", ""),
        "评分方式": row.get("grading_method", ""),
        "Test已提交": row.get("submitted", ""),
        "Test退出码": row.get("test_exit_code", ""),
        "Test错误": row.get("test_error", ""),
        "Judge错误": row.get("judge_error", ""),
        "Test开始时间": row.get("test_started_at", ""),
        "Test结束时间": row.get("test_finished_at", ""),
        "Test耗时秒": row.get("test_duration_seconds", ""),
        "Judge开始时间": row.get("judge_started_at", ""),
        "Judge结束时间": row.get("judge_finished_at", ""),
        "Judge耗时秒": row.get("judge_duration_seconds", ""),
        "总耗时秒": total_duration(row),
        "批次ID": row.get("batch_id", ""),
        "Test Run ID": test_run,
        "Judge Run ID": judge_run,
        "Test的run目录": str(test_root) if test_root else "",
        "Judge的run目录": str(judge_root) if judge_root else "",
        "APK路径": row.get("apk_path", ""),
        "Metadata路径": row.get("metadata_path", ""),
        "Submission目录": row.get("submission_dir", ""),
        "Practice Evidence目录": row.get("practice_evidence_dir", ""),
        "Final Evidence目录": row.get("final_evidence_dir", ""),
        "Verdict路径": row.get("verdict_path", ""),
        "Result路径": row.get("result_path", ""),
        "Test控制台日志": row.get("test_console_path", ""),
        "结果摘要": row.get("summary", ""),
        "Judge理由": row.get("rationale", ""),
        "来源judge-results.csv": str(judge_csv),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Atomically apply official-domain rerun results")
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--targets", type=Path, required=True)
    parser.add_argument("--run-manifest", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    targets = read_csv(args.targets)
    target_keys = {(row["destination_sheet"], row["sampleid"]): row for row in targets}
    manifest = json.loads(args.run_manifest.read_text(encoding="utf-8"))
    replacements: dict[tuple[str, str], dict[str, object]] = {}
    for batch in manifest["batches"]:
        state_root = Path(batch["state_root"])
        judge_csv = state_root / "batches" / batch["batch_id"] / "judge-results.csv"
        latest_rows: dict[tuple[str, str], tuple[tuple[int, str], dict[str, str]]] = {}
        for row in read_csv(judge_csv):
            key = (batch["sheet"], row["sampleid"])
            if key in target_keys:
                try:
                    attempt = int(row.get("judge_attempt", "0"))
                except ValueError:
                    attempt = 0
                rank = (attempt, row.get("judge_finished_at", ""))
                if key not in latest_rows or rank > latest_rows[key][0]:
                    latest_rows[key] = (rank, row)
        for key, (_, row) in latest_rows.items():
            if key in replacements:
                raise RuntimeError(f"duplicate replacement result across batches: {key}")
            normalized = normalized_row(row, state_root, judge_csv)
            if normalized["Test模型"] != batch["sheet"]:
                raise RuntimeError(
                    f"result model/sheet mismatch for {key}: {normalized['Test模型']}"
                )
            replacements[key] = normalized

    missing = sorted(set(target_keys) - set(replacements))
    extra = sorted(set(replacements) - set(target_keys))
    if missing or extra:
        raise RuntimeError(f"replacement set mismatch; missing={missing}, extra={extra}")

    workbook = load_workbook(args.workbook)
    original_shape = {sheet.title: (sheet.max_row, sheet.max_column) for sheet in workbook.worksheets}
    source_locations: dict[tuple[str, str], tuple[object, int]] = {}
    for target in targets:
        source_sheet = workbook[target["source_sheet"]]
        source_headers = [cell.value for cell in source_sheet[1]]
        source_positions = {value: index + 1 for index, value in enumerate(source_headers)}
        matches = [
            row_number
            for row_number in range(2, source_sheet.max_row + 1)
            if str(source_sheet.cell(row_number, source_positions["样本ID"]).value or "")
            == target["sampleid"]
        ]
        if len(matches) != 1:
            raise RuntimeError(f"source workbook row is not unique: {target}")
        source_row = matches[0]
        actual = str(source_sheet.cell(source_row, source_positions["Test Run ID"]).value or "")
        if actual != target["source_run_id"]:
            raise RuntimeError(
                f"workbook changed for {(target['source_sheet'], target['sampleid'])}: "
                f"expected {target['source_run_id']}, found {actual}"
            )
        source_locations[(target["source_sheet"], target["sampleid"])] = (source_sheet, source_row)

    updated = []
    for key, replacement in replacements.items():
        target = target_keys[key]
        destination = workbook[target["destination_sheet"]]
        headers = [cell.value for cell in destination[1]]
        positions = {value: index + 1 for index, value in enumerate(headers)}
        existing = [
            row_number
            for row_number in range(2, destination.max_row + 1)
            if str(destination.cell(row_number, positions["样本ID"]).value or "")
            == target["sampleid"]
        ]
        migrating = target["source_sheet"] != target["destination_sheet"]
        if migrating:
            if existing:
                raise RuntimeError(f"migration destination already contains a row: {key}")
            source_sheet, source_row = source_locations[(target["source_sheet"], target["sampleid"])]
            row_number = destination.max_row + 1
            for column in range(1, source_sheet.max_column + 1):
                source_cell = source_sheet.cell(source_row, column)
                destination_cell = destination.cell(row_number, column)
                destination_cell.value = source_cell.value
                if source_cell.has_style:
                    destination_cell._style = copy(source_cell._style)
                if source_cell.hyperlink:
                    destination_cell._hyperlink = copy(source_cell.hyperlink)
                if source_cell.comment:
                    destination_cell.comment = copy(source_cell.comment)
            destination.row_dimensions[row_number].height = source_sheet.row_dimensions[source_row].height
        else:
            if len(existing) != 1:
                raise RuntimeError(f"replacement destination row is not unique: {key}")
            row_number = existing[0]
        for header, value in replacement.items():
            destination.cell(row_number, positions[header]).value = value
        updated.append(key)

    if set(updated) != set(target_keys):
        raise RuntimeError("not every target workbook row was updated")
    migrations = sum(row["source_sheet"] != row["destination_sheet"] for row in targets)
    print(f"validated_updates={len(updated)} appended_model_migrations={migrations}")
    if args.dry_run:
        print("dry_run=true; workbook not written")
        return 0

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = args.workbook.with_name(f"{args.workbook.stem}.before-official-domain-rerun-{stamp}{args.workbook.suffix}")
    shutil.copy2(args.workbook, backup)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=args.workbook.name + ".", suffix=".tmp.xlsx", dir=args.workbook.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        workbook.save(temporary)
        check = load_workbook(temporary, read_only=True, data_only=True)
        shape = {sheet.title: (sheet.max_row, sheet.max_column) for sheet in check.worksheets}
        expected_shape = dict(original_shape)
        for target in targets:
            if target["source_sheet"] != target["destination_sheet"]:
                rows, columns = expected_shape[target["destination_sheet"]]
                expected_shape[target["destination_sheet"]] = (rows + 1, columns)
        if shape != expected_shape:
            raise RuntimeError(f"workbook shape changed unexpectedly: expected={expected_shape}, after={shape}")
        os.replace(temporary, args.workbook)
    finally:
        temporary.unlink(missing_ok=True)
    print(f"backup={backup}")
    print(f"updated_workbook={args.workbook}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
