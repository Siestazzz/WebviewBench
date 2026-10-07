#!/usr/bin/env python3
"""Install and harmlessly launch the 17 compatibility-remediation samples.

The script never falls back to base-only and never sends vulnerability payloads.
It records the exact split manifests, signatures, installed paths, UI, screenshot,
foreground activity, PID and crash log for each attempt.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from pathlib import Path


PROJECT = Path("/home/d3008/phy/workspace/WebViewGPT")
META = PROJECT / "files/metadata"
EVIDENCE = PROJECT / "files/evidence-backed-apks-2026-07"
BENCH = PROJECT / "WebViewBench"
SDK = Path("/home/d3008/phy/workspace/languages/Android/Sdk")
ADB = SDK / "platform-tools/adb"
AAPT = SDK / "build-tools/36.0.0/aapt"
APKSIGNER = SDK / "build-tools/36.0.0/apksigner"
STATE = Path("/HDD/d3008/WebViewBench/manual-device-state/runs")


SAMPLES = {
    19: ("Base/CVE-2024-46963", ["apk/com.superfast.video.downloader.apk", "apk/config.armeabi_v7a.apk", "apk/config.mdpi.apk"]),
    28: ("Real World/CNVD-2026-27239", ["apk/zhuanzhuan_12.9.0_origin.apk"]),
    41: ("Real World/Shopee-1", ["apk/base_patched.apk", "apk/split_config.armeabi_v7a_patched.apk", "apk/split_config.mdpi_patched.apk"]),
    49: ("Real World/fanqiexiaoshuo-1", ["apk/vuln/fanqie_7.2.7.32_patched.apk"]),
    65: ("Real World/xigua-1", ["apk/patched_aligned.apk"]),
    69: ("Real World/zuoyebang-1", ["apk/作业帮.apk"]),
    71: ("evidence-backed-apks-2026-07/CVE-2012-5180", ["Android_Opera_Mobile_12_Opera.apk"]),
    73: ("evidence-backed-apks-2026-07/RESEARCH-FILECROSS-com.baidu.browser.inter", ["com.baidu.browser.inter_1.0.0.0.apk"]),
    74: ("evidence-backed-apks-2026-07/RESEARCH-FILECROSS-com.jiubang.browser", ["next-browser-1.15.apk"]),
    76: ("evidence-backed-apks-2026-07/CVE-2016-4839", ["MoneyForward-7.15.0.apk"]),
    81: ("evidence-backed-apks-2026-07/H1-532225", ["zomato-order-5.6.4.apk"]),
    25: ("Real World/Booking-1", ["apk/base_patched.apk", "apk/split_config.arm64_v8a_patched.apk", "apk/split_config.xxhdpi_patched.apk"]),
    34: ("Real World/Duolingo-1", ["apk/base_patched.apk", "apk/split_config.arm64_v8a_patched.apk", "apk/split_config.xxhdpi_patched.apk"]),
    35: ("Real World/Expedia-1", ["apk/base_patched.apk", "apk/split_config.arm64_v8a_patched.apk", "apk/split_config.xxhdpi_patched.apk", "apk/split_config.zh_patched.apk"]),
    45: ("Real World/chewy_26.23.0", ["apk/vuln/com.chewy.android_26.23.0_origin/base.apk", "apk/vuln/com.chewy.android_26.23.0_origin/split_config.x86_64.apk", "apk/vuln/com.chewy.android_26.23.0_origin/split_config.xhdpi.apk"]),
    59: ("Real World/substack-1", ["apk/patched_base.apk", "apk/patched_config.arm64_v8a.apk", "apk/patched_config.xxhdpi.apk", "apk/patched_config.zh.apk"]),
    62: ("Real World/tinder-1", ["apk/patched_base.apk", "apk/patched_config.arm64_v8a.apk", "apk/patched_config.xxhdpi.apk", "apk/patched_config.zh.apk"]),
}

BATCHES = {
    "11": [19, 28, 41, 49, 65, 69, 71, 73, 74, 76],
    "12": [81],
    "13": [25, 34, 35, 45, 59, 62],
}
CRASH_RE = re.compile(r"FATAL EXCEPTION|ANR in |Fatal signal|Process has crashed|tombstone written|am_crash", re.I)
CRASH_UI_RE = re.compile(r"keeps stopping|has stopped|isn't responding|not responding|无响应|已停止运行|屡次停止运行", re.I)


def run(args, timeout=60, binary=False):
    return subprocess.run(args, capture_output=True, timeout=timeout, text=not binary, errors=None if binary else "replace")


def sha256(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_badging(path: Path):
    cp = run([str(AAPT), "dump", "badging", str(path)], timeout=90)
    if not cp.stdout.startswith("package:"):
        raise RuntimeError(f"aapt failed for {path}: {cp.stdout}{cp.stderr}")
    first = cp.stdout.splitlines()[0]
    fields = dict(re.findall(r"([A-Za-z0-9_]+)='([^']*)'", first))
    launch = re.search(r"^launchable-activity: name='([^']+)'", cp.stdout, re.M)
    return {
        "package": fields.get("name", ""),
        "version_code": fields.get("versionCode", ""),
        "version_name": fields.get("versionName", ""),
        "split": fields.get("split", ""),
        "min_sdk": (re.search(r"^sdkVersion:'([^']+)'", cp.stdout, re.M) or [None, ""])[1],
        "launcher": launch.group(1) if launch else "",
    }


def signer(path: Path):
    cp = run([str(APKSIGNER), "verify", "--print-certs", str(path)], timeout=90)
    match = re.search(r"Signer #1 certificate SHA-256 digest: ([0-9a-f]+)", cp.stdout, re.I)
    if cp.returncode or not match:
        raise RuntimeError(f"signature verification failed for {path}: {cp.stdout}{cp.stderr}")
    return match.group(1).lower()


class Device:
    def __init__(self, connection):
        self.serial = connection["serial"]
        self.prefix = [str(ADB), "-P", str(connection["adb_port"]), "-s", self.serial]

    def adb(self, *args, timeout=60, binary=False):
        return run(self.prefix + [str(x) for x in args], timeout=timeout, binary=binary)

    def shell(self, *args, timeout=60):
        return self.adb("shell", *args, timeout=timeout)


def resolve_files(directory: str, names: list[str]):
    root = META / directory
    if directory.startswith("evidence-backed-apks-2026-07/"):
        root = PROJECT / "files" / directory
    files = [root / name for name in names]
    missing = [str(path) for path in files if not path.is_file()]
    if missing:
        raise RuntimeError(f"missing artifacts: {missing}")
    return files


def validate_set(files):
    details = []
    for path in files:
        details.append({"path": str(path), "sha256": sha256(path), "certificate_sha256": signer(path), **parse_badging(path)})
    packages = {item["package"] for item in details}
    version_codes = {item["version_code"] for item in details}
    version_names = {item["version_name"] for item in details if item["version_name"]}
    signatures = {item["certificate_sha256"] for item in details}
    splits = [item["split"] for item in details]
    if len(packages) != 1 or len(version_codes) != 1 or len(version_names) > 1 or len(signatures) != 1:
        raise RuntimeError(
            f"incoherent install set: packages={packages}, version_codes={version_codes}, "
            f"version_names={version_names}, signatures={signatures}"
        )
    if len(files) > 1 and (splits.count("") != 1 or len(set(splits)) != len(splits)):
        raise RuntimeError(f"invalid base/split manifests: {splits}")
    return details


def text(cp):
    return (cp.stdout or "") + (cp.stderr or "")


def capture(device: Device, out: Path, label: str, package: str):
    device.shell("uiautomator", "dump", "/sdcard/wvb-retest.xml", timeout=30)
    xml = device.shell("cat", "/sdcard/wvb-retest.xml", timeout=20)
    (out / f"ui-{label}.xml").write_text(text(xml), encoding="utf-8")
    screen = device.adb("exec-out", "screencap", "-p", timeout=30, binary=True)
    (out / f"screen-{label}.png").write_bytes(screen.stdout or b"")
    state = {
        "pid": text(device.shell("pidof", package, timeout=10)).strip(),
        "resumed": text(device.shell("dumpsys", "activity", "activities", timeout=30)),
        "window": text(device.shell("dumpsys", "window", "windows", timeout=30)),
    }
    (out / f"state-{label}.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return state, text(xml)


def dismiss_safe_system_dialog(device: Device):
    """Dismiss only OS-owned informational overlays, never app actions."""
    device.shell("uiautomator", "dump", "/sdcard/wvb-retest-dialog.xml", timeout=30)
    output = text(device.shell("cat", "/sdcard/wvb-retest-dialog.xml", timeout=20))
    try:
        root = ET.fromstring(output)
    except ET.ParseError:
        return ""
    for node in root.iter("node"):
        if node.attrib.get("package") not in {"android", "com.google.android.permissioncontroller"}:
            continue
        label = node.attrib.get("text", "").strip().lower()
        if label not in {"ok", "got it", "continue", "allow", "while using the app", "only this time"}:
            continue
        values = [int(value) for value in re.findall(r"\d+", node.attrib.get("bounds", ""))]
        if len(values) == 4:
            device.shell("input", "tap", str((values[0] + values[2]) // 2), str((values[1] + values[3]) // 2), timeout=10)
            return label
    return ""


def launch_and_observe(device: Device, out: Path, package: str, launcher: str, attempt: int):
    attempt_dir = out / f"attempt-{attempt}"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    device.adb("logcat", "-c", timeout=20)
    if launcher:
        component = f"{package}/{launcher}"
    else:
        resolved = text(device.shell("cmd", "package", "resolve-activity", "--brief", "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", package, timeout=20)).strip().splitlines()
        component = resolved[-1] if resolved and "/" in resolved[-1] else ""
    if not component:
        return {"success": False, "reason": "no launcher activity", "component": ""}
    started = device.shell("am", "start", "-W", "-n", component, timeout=60)
    (attempt_dir / "launch.txt").write_text(text(started), encoding="utf-8")
    dismissed = []
    for _ in range(8):
        time.sleep(1)
        label = dismiss_safe_system_dialog(device)
        if label:
            dismissed.append(label)
    (attempt_dir / "dismissed-system-dialog.txt").write_text("\n".join(dismissed) + "\n", encoding="utf-8")
    states, xml_text = [], ""
    for seconds in (5, 20, 60):
        time.sleep(seconds - (0 if not states else (5 if len(states) == 1 else 20)))
        state, xml_text = capture(device, attempt_dir, f"{seconds}s", package)
        states.append(state)
    logs = text(device.adb("logcat", "-d", "-v", "threadtime", timeout=60))
    filtered = "\n".join(line for line in logs.splitlines() if package in line or CRASH_RE.search(line))
    (attempt_dir / "logcat-filtered.txt").write_text(filtered, encoding="utf-8")
    final_pid = states[-1]["pid"]
    crash = CRASH_RE.search(filtered)
    crash_ui = CRASH_UI_RE.search(xml_text)
    started_ok = started.returncode == 0 and "Error:" not in text(started)
    success = bool(started_ok and final_pid and not crash and not crash_ui)
    reason = "stable for 60 seconds" if success else (
        "crash/ANR detected" if crash or crash_ui else "process exited or launch failed"
    )
    return {"success": success, "reason": reason, "component": component, "final_pid": final_pid, "dismissed_system_dialog": dismissed, "launch_output": text(started)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", choices=sorted(BATCHES), required=True)
    parser.add_argument("--avd", help="override the default wvb-avd-<batch> connection")
    parser.add_argument("--sequences", help="comma-separated subset of the batch")
    parser.add_argument("--run-dir", type=Path, required=True)
    args = parser.parse_args()
    avd = args.avd or f"wvb-avd-{args.batch}"
    connection_path = STATE / avd / "connection.json"
    connection = json.loads(connection_path.read_text(encoding="utf-8"))
    device = Device(connection)
    run_dir = args.run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    results_path = run_dir / "results.json"
    results = json.loads(results_path.read_text(encoding="utf-8")) if results_path.exists() else {}

    sequences = BATCHES[args.batch]
    if args.sequences:
        requested = [int(value) for value in args.sequences.split(",")]
        invalid = sorted(set(requested) - set(sequences))
        if invalid:
            raise RuntimeError(f"sequences are not in batch {args.batch}: {invalid}")
        sequences = requested

    for sequence in sequences:
        if str(sequence) in results and results[str(sequence)].get("complete") and results[str(sequence)].get("runtime_success"):
            continue
        directory, names = SAMPLES[sequence]
        out = run_dir / f"{sequence:03d}-{Path(directory).name}"
        out.mkdir(parents=True, exist_ok=True)
        record = {"sequence": sequence, "avd": avd, "directory": directory, "complete": False}
        try:
            files = resolve_files(directory, names)
            details = validate_set(files)
            (out / "artifacts.json").write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
            package = details[0]["package"]
            version = details[0]["version_name"]
            launcher = next((item["launcher"] for item in details if item["launcher"]), "")
            device.shell("pm", "uninstall", package, timeout=60)
            command = (["install", "-r", "-d", "-g"] if len(files) == 1 else ["install-multiple", "-r", "-d", "-g"]) + [str(path) for path in files]
            installed = device.adb(*command, timeout=360)
            (out / "install.txt").write_text("adb " + " ".join(command) + "\n\n" + text(installed), encoding="utf-8")
            install_ok = installed.returncode == 0 and "Success" in text(installed)
            pm_paths = text(device.shell("pm", "path", package, timeout=30)) if install_ok else ""
            dumpsys = text(device.shell("dumpsys", "package", package, timeout=60)) if install_ok else ""
            (out / "pm-path.txt").write_text(pm_paths, encoding="utf-8")
            (out / "dumpsys-package.txt").write_text(dumpsys, encoding="utf-8")
            installed_count = len([line for line in pm_paths.splitlines() if line.startswith("package:")])
            split_ok = install_ok and installed_count == len(files)
            attempts = []
            if split_ok:
                attempts.append(launch_and_observe(device, out, package, launcher, 1))
                if not attempts[-1]["success"]:
                    device.shell("pm", "clear", package, timeout=60)
                    attempts.append(launch_and_observe(device, out, package, launcher, 2))
            record.update({
                "package": package, "version": version, "artifacts": details,
                "install_success": install_ok, "installed_path_count": installed_count,
                "expected_path_count": len(files), "split_verified": split_ok,
                "install_output": text(installed), "attempts": attempts,
                "runtime_success": bool(attempts and attempts[-1]["success"]), "complete": True,
            })
        except Exception as exc:
            record.update({"error": str(exc), "install_success": False, "runtime_success": False, "complete": True})
        results[str(sequence)] = record
        results_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"sequence": sequence, "install": record.get("install_success"), "runtime": record.get("runtime_success"), "error": record.get("error")}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
