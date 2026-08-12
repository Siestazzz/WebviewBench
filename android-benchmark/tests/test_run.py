import pytest

from webviewbench.run import build_jobs


def test_build_jobs_uses_runtime_parallelism_and_cycles_providers() -> None:
    jobs = build_jobs(3, ["codex", "qodercn"], "codex-model", "qoder-model")
    assert [(job.slot, job.provider, job.model) for job in jobs] == [
        (0, "codex", "codex-model"),
        (1, "qodercn", "qoder-model"),
        (2, "codex", "codex-model"),
    ]


def test_build_jobs_rejects_invalid_values() -> None:
    with pytest.raises(ValueError, match="at least 1"):
        build_jobs(0, ["codex"], "c", "q")
    with pytest.raises(ValueError, match="unsupported"):
        build_jobs(1, ["unknown"], "c", "q")
