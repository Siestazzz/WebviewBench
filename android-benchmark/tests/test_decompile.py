import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.decompile import (
    APK_SMOKE_DECOMPILE_ARGUMENTS,
    DECOMPILE_ARGUMENTS,
    DECOMPILE_SCHEMA_VERSION,
    DecompileError,
    DecompileManager,
)


def make_jadx(path: Path) -> Path:
    path.write_text(
        """#!/usr/bin/env bash
set -eu
if [[ "${1:-}" == "--version" ]]; then
  echo 1.5.1
  exit 0
fi
out=""
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "--output-dir" ]]; then out="$2"; shift 2; else shift; fi
done
mkdir -p "$out/sources" "$out/resources"
printf 'class Example {}' > "$out/sources/Example.java"
printf '<manifest />' > "$out/resources/AndroidManifest.xml"
"""
    )
    path.chmod(0o755)
    return path


def make_manager(root: Path) -> DecompileManager:
    manager = object.__new__(DecompileManager)
    manager.settings = SimpleNamespace(
        predecompiled_root=root,
        jadx_path=make_jadx(root.parent / "jadx"),
    )
    return manager


def make_current_tree(root: Path, sample_id: str, apk: Path) -> Path:
    target = root / sample_id
    (target / "sources").mkdir(parents=True)
    (target / "resources").mkdir()
    (target / "sources" / "Example.java").write_text("class Example {}")
    (target / "resources" / "AndroidManifest.xml").write_text("<manifest />")
    (target / ".complete").write_text("complete\n")
    (target / "build.json").write_text(
        json.dumps(
            {
                "schema_version": DECOMPILE_SCHEMA_VERSION,
                "sample_id": sample_id,
                "apk_sha256": hashlib.sha256(apk.read_bytes()).hexdigest(),
                "backend": "host",
                "jadx_version": "1.5.1",
                "arguments": DECOMPILE_ARGUMENTS,
            }
        )
    )
    return target


def test_decompile_is_complete_and_uses_show_bad_code() -> None:
    assert "--show-bad-code" in DECOMPILE_ARGUMENTS
    assert "--no-res" not in DECOMPILE_ARGUMENTS
    assert "--threads-count" in DECOMPILE_ARGUMENTS


def test_apk_smoke_uses_real_jadx_resources_without_full_source_decompilation() -> None:
    task = SimpleNamespace(grader="agent-judge-apk-smoke")
    assert DecompileManager._arguments(task) == APK_SMOKE_DECOMPILE_ARGUMENTS
    assert "--no-src" in APK_SMOKE_DECOMPILE_ARGUMENTS
    assert "--no-src" not in DECOMPILE_ARGUMENTS


def test_build_runs_host_jadx_and_records_backend(tmp_path: Path) -> None:
    root = tmp_path / "WebViewBench-predecompiled"
    root.mkdir()
    apk = tmp_path / "target.apk"
    apk.write_bytes(b"apk")
    manager = make_manager(root)
    task = SimpleNamespace(id="sample-001", analysis_apk=apk)

    target = manager._build(task, root / "sample-001")

    manifest = json.loads((target / "build.json").read_text())
    assert manifest["backend"] == "host"
    assert manifest["jadx_version"] == "1.5.1"
    assert (target / "sources" / "Example.java").is_file()


def test_prepare_reuses_sample_named_complete_tree(tmp_path: Path) -> None:
    root = tmp_path / "WebViewBench-predecompiled"
    apk = tmp_path / "target.apk"
    apk.write_bytes(b"apk")
    target = make_current_tree(root, "sample-001", apk)
    manager = make_manager(root)
    task = SimpleNamespace(
        id="sample-001", analysis_apk=apk, decompile_dir=target
    )

    assert manager.prepare(task) == target


def test_prepare_rejects_directory_not_named_after_sample(tmp_path: Path) -> None:
    root = tmp_path / "WebViewBench-predecompiled"
    root.mkdir()
    apk = tmp_path / "target.apk"
    apk.write_bytes(b"apk")
    manager = make_manager(root)
    task = SimpleNamespace(
        id="sample-001", analysis_apk=apk, decompile_dir=root / "wrong-name"
    )

    with pytest.raises(DecompileError, match="sample id"):
        manager.prepare(task)


def test_stale_apk_hash_is_not_current(tmp_path: Path) -> None:
    root = tmp_path / "WebViewBench-predecompiled"
    apk = tmp_path / "target.apk"
    apk.write_bytes(b"old")
    target = make_current_tree(root, "sample-001", apk)
    apk.write_bytes(b"new")
    manager = make_manager(root)
    task = SimpleNamespace(id="sample-001", analysis_apk=apk)

    assert not manager._is_current(task, target)
