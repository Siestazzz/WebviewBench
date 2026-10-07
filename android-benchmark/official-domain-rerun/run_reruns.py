#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


HERE = Path(__file__).resolve().parent
AVD_BENCH = HERE.parent
REMOTE_BENCH = Path("/home/d3008/phy/workspace/WebViewGPT/WebViewBench-remote-phone-tools/android-benchmark")
WORKBOOK = Path("/HDD/d3008/WebViewBench/metadata/模型运行结果汇总.xlsx")
TARGETS = HERE / "targets.csv"
UPDATER = HERE / "update_workbook.py"

JOBS = [
    {
        "name": "deepseek-avd",
        "sheet": "deepseek-v4-pro",
        "bench": AVD_BENCH,
        "config": "benchmark.official-domain-rerun-deepseek-avd.yaml",
        "state_root": Path("/home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-runtime/final-state"),
        "remote": False,
    },
    {
        "name": "qwen38-avd",
        "sheet": "Qwen3.8-Max",
        "bench": AVD_BENCH,
        "config": "benchmark.official-domain-rerun-qwen38-avd.yaml",
        "state_root": Path("/home/d3008/phy/workspace/WebViewGPT/WebViewBench/android-runtime/final-state"),
        "remote": False,
    },
    {
        "name": "deepseek-phone",
        "sheet": "deepseek-v4-pro",
        "bench": REMOTE_BENCH,
        "config": "benchmark.official-domain-rerun-deepseek-phone.yaml",
        "state_root": Path("/home/d3008/phy/workspace/WebViewGPT/WebViewBench-remote-phone-tools/final-state"),
        "remote": True,
    },
    {
        "name": "qwen38-phone",
        "sheet": "Qwen3.8-Max",
        "bench": REMOTE_BENCH,
        "config": "benchmark.official-domain-rerun-qwen38-phone.yaml",
        "state_root": Path("/home/d3008/phy/workspace/WebViewGPT/WebViewBench-remote-phone-tools/final-state"),
        "remote": True,
    },
]

REMOTE_ENDPOINTS = [
    "10.162.180.51:5555",
    "10.162.215.87:5555",
    "10.162.178.9:5555",
    "10.162.129.216:5555",
]


def command_output(command: list[str], *, cwd: Path | None = None) -> str:
    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(
            f"command failed ({result.returncode}): {' '.join(command)}\n"
            f"{result.stdout}{result.stderr}"
        )
    return result.stdout


def stream_command(command: list[str], cwd: Path, log_path: Path) -> tuple[int, dict]:
    print(f"\n>>> {' '.join(command)}", flush=True)
    output: list[str] = []
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=1,
            start_new_session=True,
        )
        try:
            assert process.stdout is not None
            for line in process.stdout:
                print(line, end="", flush=True)
                log.write(line)
                log.flush()
                output.append(line)
            return_code = process.wait()
        except KeyboardInterrupt:
            os.killpg(process.pid, signal.SIGINT)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=15)
            raise
    text = "".join(output)
    report = None
    offsets = [index for index, line in enumerate(output) if line.startswith("{")]
    for index in reversed(offsets):
        try:
            report = json.loads("".join(output[index:]))
            break
        except json.JSONDecodeError:
            continue
    if not isinstance(report, dict) or not report.get("batch_id"):
        raise RuntimeError(f"command produced no batch report; see {log_path}")
    return return_code, report


def active_wvb_resources() -> list[str]:
    problems = []
    ps = command_output(["ps", "-eo", "pid=,cmd="])
    for line in ps.splitlines():
        if "python" in line and "-m webviewbench.run" in line:
            if str(Path(__file__).resolve()) not in line:
                problems.append("process: " + line.strip())
    docker = command_output(["docker", "ps", "--format", "{{.ID}} {{.Names}} {{.Labels}}"])
    for line in docker.splitlines():
        if "webviewbench.role=" in line or "wvb-" in line:
            problems.append("container: " + line.strip())
    return problems


def verify_phones() -> None:
    output = command_output(["adb", "-P", "15020", "devices"])
    states = {}
    for line in output.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 2:
            states[fields[0]] = fields[1]
    bad = [endpoint for endpoint in REMOTE_ENDPOINTS if states.get(endpoint) != "device"]
    if bad:
        raise RuntimeError(f"remote devices are not all online on ADB 15020: {bad}; states={states}")


def validate_configs() -> None:
    for job in JOBS:
        command_output(
            [str(job["bench"] / "scripts/wvb"), "validate", "--config", job["config"]],
            cwd=job["bench"],
        )


def verify_prompts() -> None:
    for bench in (AVD_BENCH, REMOTE_BENCH):
        agent = (bench / "prompts/agent-base.md").read_text(encoding="utf-8")
        judge = (bench / "prompts/judge.md").read_text(encoding="utf-8")
        for marker in ("a.qq.com", "aqq.com", "qq.com.attacker.test"):
            if marker not in agent or marker not in judge:
                raise RuntimeError(f"official-domain prompt marker missing in {bench}: {marker}")


def verify_workbook_targets() -> None:
    from openpyxl import load_workbook

    with TARGETS.open(encoding="utf-8", newline="") as handle:
        targets = list(csv.DictReader(handle))
    workbook = load_workbook(WORKBOOK, read_only=True, data_only=True)
    indexed: dict[tuple[str, str], str] = {}
    for sheet in workbook.worksheets:
        headers = [cell.value for cell in next(sheet.iter_rows(min_row=1, max_row=1))]
        positions = {value: index for index, value in enumerate(headers)}
        for values in sheet.iter_rows(min_row=2, values_only=True):
            sampleid = str(values[positions["样本ID"]] or "")
            indexed[(sheet.title, sampleid)] = str(values[positions["Test Run ID"]] or "")
    errors = []
    for target in targets:
        key = (target["source_sheet"], target["sampleid"])
        actual = indexed.get(key)
        if actual != target["source_run_id"]:
            errors.append(f"{key}: expected {target['source_run_id']}, found {actual}")
    if errors:
        raise RuntimeError("workbook target rows changed:\n" + "\n".join(errors))


def remote_cleanup(job: dict, *, sleep: bool) -> None:
    sample_path = job["bench"] / job["config"]
    import yaml

    config = yaml.safe_load(sample_path.read_text(encoding="utf-8"))
    samples_file = job["bench"] / config["samples"]
    packages: dict[str, set[str]] = {}
    with samples_file.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            metadata = json.loads(Path(row["metadata"]).read_text(encoding="utf-8"))
            packages.setdefault(row["remote_device"], set()).add(metadata["package_name"])
    devices = {item["id"]: item["endpoint"] for item in config["runtime"]["remote_devices"]}
    for device_id, endpoint in devices.items():
        for package in packages.get(device_id, set()):
            subprocess.run(["adb", "-P", "15020", "-s", endpoint, "shell", "am", "force-stop", package], check=False)
        subprocess.run(["adb", "-P", "15020", "-s", endpoint, "logcat", "-c"], check=False)
        subprocess.run(["adb", "-P", "15020", "-s", endpoint, "reverse", "--remove-all"], check=False)
        subprocess.run(
            ["adb", "-P", "15020", "-s", endpoint, "shell", "settings", "put", "global", "http_proxy", ":0"],
            check=False,
        )
        if sleep:
            subprocess.run(["adb", "-P", "15020", "-s", endpoint, "shell", "input", "keyevent", "KEYCODE_SLEEP"], check=False)


def preflight() -> None:
    problems = active_wvb_resources()
    if problems:
        raise RuntimeError("existing WVB resources must be stopped first:\n" + "\n".join(problems))
    verify_prompts()
    validate_configs()
    verify_phones()
    verify_workbook_targets()


def main() -> int:
    parser = argparse.ArgumentParser(description="One-click official-domain Test/Judge rerun")
    parser.add_argument("--check-only", action="store_true", help="validate everything without starting Test or Judge")
    parser.add_argument("--no-workbook-update", action="store_true")
    args = parser.parse_args()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    report_dir = HERE / "reports" / stamp
    report_dir.mkdir(parents=True)
    lock_path = Path("/tmp/webviewbench-official-domain-rerun.lock")
    lock_handle = lock_path.open("w")
    try:
        import fcntl

        fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise RuntimeError("another official-domain rerun is active") from exc

    preflight()
    print("Preflight passed: 30 workbook targets, four valid configs, four phones online.")
    if args.check_only:
        print(f"check_only=true report_dir={report_dir}")
        return 0

    manifest = {"created_at": stamp, "batches": []}
    manifest_path = report_dir / "run-manifest.json"
    try:
        for job in JOBS:
            if job["remote"]:
                verify_phones()
            return_code, test_report = stream_command(
                [str(job["bench"] / "scripts/wvb"), "test", "--config", job["config"]],
                job["bench"],
                report_dir / f"{job['name']}-test.log",
            )
            batch_id = str(test_report["batch_id"])
            judge_code, _ = stream_command(
                [
                    str(job["bench"] / "scripts/wvb"),
                    "judge",
                    "--config",
                    job["config"],
                    "--batch",
                    batch_id,
                ],
                job["bench"],
                report_dir / f"{job['name']}-judge.log",
            )
            manifest["batches"].append(
                {
                    "name": job["name"],
                    "sheet": job["sheet"],
                    "state_root": str(job["state_root"]),
                    "batch_id": batch_id,
                    "test_exit_code": return_code,
                    "judge_exit_code": judge_code,
                }
            )
            manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
            if job["remote"]:
                remote_cleanup(job, sleep=False)
        remote_cleanup(JOBS[-1], sleep=True)
    except BaseException:
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
        for cleanup_job in (item for item in JOBS if item["remote"]):
            try:
                remote_cleanup(cleanup_job, sleep=True)
            except Exception as cleanup_error:
                print(f"WARNING: remote cleanup failed: {cleanup_error}", file=sys.stderr)
        raise

    if not args.no_workbook_update:
        print(
            command_output(
                [
                    sys.executable,
                    str(UPDATER),
                    "--workbook",
                    str(WORKBOOK),
                    "--targets",
                    str(TARGETS),
                    "--run-manifest",
                    str(manifest_path),
                ]
            ),
            end="",
        )
    print(f"completed=true report_dir={report_dir} manifest={manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
