import argparse
from pathlib import Path
from unittest.mock import Mock

import pytest

from webviewbench.run import _providers, build_jobs, run_benchmark


def test_build_jobs_uses_runtime_parallelism_and_cycles_providers() -> None:
    jobs = build_jobs(
        4,
        ["codex", "qodercn", "claude"],
        "codex-model",
        "qoder-model",
        "deepseek-v4-flash",
    )
    assert [(job.slot, job.provider, job.model) for job in jobs] == [
        (0, "codex", "codex-model"),
        (1, "qodercn", "qoder-model"),
        (2, "claude", "deepseek-v4-flash"),
        (3, "codex", "codex-model"),
    ]


def test_build_jobs_rejects_invalid_values() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        build_jobs(0, ["codex"], "c", "q", "d")
    with pytest.raises(ValueError, match="unsupported"):
        build_jobs(1, ["unknown"], "c", "q", "d")


def test_providers_accepts_claude_and_rejects_unknown() -> None:
    assert _providers("claude,codex,qodercn") == ["claude", "codex", "qodercn"]
    with pytest.raises(argparse.ArgumentTypeError, match="unsupported"):
        _providers("claude,unknown")


def test_run_benchmark_rejects_missing_deepseek_key(tmp_path: Path) -> None:
    credentials = tmp_path / "credentials.json"
    credentials.write_text('{"deepseek": {}}', encoding="utf-8")
    settings = Mock(max_concurrency=1)

    with pytest.raises(ValueError, match="DeepSeek API key missing"):
        run_benchmark(
            settings,
            "write-file",
            1,
            ["claude"],
            credentials,
            tmp_path / "codex-auth.json",
            "codex-model",
            "qoder-model",
            "deepseek-v4-flash",
            "medium",
            600,
        )
