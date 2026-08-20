import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.decompile import (
    DECOMPILE_ARGUMENTS,
    DECOMPILE_MEM_LIMIT,
    DECOMPILE_NANO_CPUS,
    DECOMPILE_SCHEMA_VERSION,
    DecompileError,
    DecompileManager,
)


def make_manager(root: Path) -> DecompileManager:
    manager = object.__new__(DecompileManager)
    manager.settings = SimpleNamespace(
        predecompiled_root=root,
        agent_image="webview-qoder-agent:dev",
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
                "image": "webview-qoder-agent:dev",
                "arguments": DECOMPILE_ARGUMENTS,
            }
        )
    )
    return target


def test_decompile_is_complete_and_uses_show_bad_code() -> None:
    assert "--show-bad-code" in DECOMPILE_ARGUMENTS
    assert "--no-res" not in DECOMPILE_ARGUMENTS
    assert "--threads-count" in DECOMPILE_ARGUMENTS
    assert DECOMPILE_MEM_LIMIT == "8g"
    assert DECOMPILE_NANO_CPUS == 4_000_000_000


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
