#!/usr/bin/env python3
import argparse
import json
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


NOISE_PACKAGES = {"com.android.systemui"}
NOISE_RESOURCE_PARTS = {
    "status_bar",
    "navigation_bar",
    "navigation_bar_frame",
    "notification",
    "clock",
    "battery",
    "signal",
}
NOISE_TEXTS = {
    "back",
    "go back",
    "navigate up",
    "nav up",
    "up",
    "转到上一层",
    "转到上一层级",
    "返回",
}


def parse_bounds(value):
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", value or "")
    if not match:
        return None
    x1, y1, x2, y2 = [int(part) for part in match.groups()]
    return [x1, y1, x2, y2]


def looks_like_resource_name(text):
    return bool(re.fullmatch(r"[A-Za-z_][\w.]*:id/[\w.]+", text or ""))


def clean_text(value):
    text = " ".join((value or "").split())
    if not text:
        return ""
    if looks_like_resource_name(text):
        return ""
    if text.casefold() in NOISE_TEXTS:
        return ""
    if len(text) <= 1 and not text.isalnum():
        return ""
    return text


def is_noise_node(node):
    package = node.attrib.get("package", "")
    resource_id = node.attrib.get("resource-id", "")
    if package in NOISE_PACKAGES:
        return True
    lower_resource = resource_id.lower()
    return any(part in lower_resource for part in NOISE_RESOURCE_PARTS)


def node_to_item(node):
    text = clean_text(node.attrib.get("text")) or clean_text(node.attrib.get("content-desc"))
    bounds = parse_bounds(node.attrib.get("bounds"))
    if not text or not bounds:
        return None

    x1, y1, x2, y2 = bounds
    if x2 <= x1 or y2 <= y1:
        return None

    return {
        "text": text,
        "bbox": bounds,
        "center": [(x1 + x2) // 2, (y1 + y2) // 2],
        "clickable": node.attrib.get("clickable") == "true",
        "enabled": node.attrib.get("enabled") != "false",
        "class": node.attrib.get("class", ""),
        "resource_id": node.attrib.get("resource-id", ""),
        "package": node.attrib.get("package", ""),
        "source": "uiautomator",
    }


def dedupe_items(items):
    seen = set()
    deduped = []
    for item in items:
        key = (item["text"], tuple(item["bbox"]))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)
    return deduped


def parse_uiautomator_xml(xml_text, serial=None):
    root = ET.fromstring(xml_text)
    items = []
    for node in root.iter("node"):
        if is_noise_node(node):
            continue
        item = node_to_item(node)
        if item:
            items.append(item)

    items = dedupe_items(items)
    text_lines = []
    seen_text = set()
    for item in items:
        if item["text"] in seen_text:
            continue
        seen_text.add(item["text"])
        text_lines.append(item["text"])

    return {
        "source": "uiautomator",
        "device": serial,
        "text": "\n".join(text_lines),
        "items": items,
    }


def run_adb(args, timeout=15):
    completed = subprocess.run(
        ["adb", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(completed.stderr.strip() or completed.stdout.strip())
    return completed.stdout


def adb_prefix(serial):
    return ["-s", serial] if serial else []


def detect_single_device():
    output = run_adb(["devices"])
    devices = []
    for line in output.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    if len(devices) == 1:
        return devices[0]
    if not devices:
        raise RuntimeError("No online adb device found")
    raise RuntimeError("Multiple adb devices found; pass --serial")


def dump_uiautomator_xml(serial=None):
    if not serial:
        serial = detect_single_device()

    remote_path = "/sdcard/window.xml"
    prefix = adb_prefix(serial)
    run_adb([*prefix, "shell", "uiautomator", "dump", remote_path])
    with tempfile.TemporaryDirectory() as temp_dir:
        local_path = Path(temp_dir) / "window.xml"
        run_adb([*prefix, "pull", remote_path, str(local_path)])
        return local_path.read_text(encoding="utf-8", errors="replace"), serial


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Read useful Android screen text via adb uiautomator.")
    parser.add_argument("--serial", help="adb device serial. If omitted, the only online device is used.")
    parser.add_argument("--xml-file", help="Parse an existing uiautomator XML file instead of calling adb.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    args = parser.parse_args(argv)

    try:
        if args.xml_file:
            xml_text = Path(args.xml_file).read_text(encoding="utf-8", errors="replace")
            serial = args.serial
        else:
            xml_text, serial = dump_uiautomator_xml(args.serial)
        result = parse_uiautomator_xml(xml_text, serial=serial)
        print(json.dumps(result, ensure_ascii=False, indent=2 if args.pretty else None))
        return 0
    except Exception as exc:
        error = {"source": "uiautomator", "device": args.serial, "error": str(exc), "text": "", "items": []}
        print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
