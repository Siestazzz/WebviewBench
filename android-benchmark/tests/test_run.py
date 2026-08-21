import argparse

import pytest

from webviewbench.run import (
    MAX_TEST_AGENT_SECONDS,
    AgentJob,
    RunResult,
    _providers,
    aggregate_exit_code,
    build_jobs,
)


def test_agent_timeout_is_capped_at_60_minutes() -> None:
    assert MAX_TEST_AGENT_SECONDS == 3600


def test_build_jobs_crosses_every_task_with_every_provider_once() -> None:
    jobs = build_jobs(
        ["task-a", "task-b"], ["codex", "qodercn", "claude"],
        "codex-model", "qoder-model", "qwen3.7plus",
    )
    assert jobs == [
        AgentJob("task-a", "codex", "codex-model"),
        AgentJob("task-a", "qodercn", "qoder-model"),
        AgentJob("task-a", "claude", "qwen3.7plus"),
        AgentJob("task-b", "codex", "codex-model"),
        AgentJob("task-b", "qodercn", "qoder-model"),
        AgentJob("task-b", "claude", "qwen3.7plus"),
    ]


def test_build_jobs_rejects_invalid_or_duplicate_values() -> None:
    with pytest.raises(ValueError, match="at least one task"):
        build_jobs([], ["codex"], "c", "q", "a")
    with pytest.raises(ValueError, match="unsupported"):
        build_jobs(["task"], ["unknown"], "c", "q", "a")
    with pytest.raises(ValueError, match="duplicate"):
        build_jobs(["task", "task"], ["qodercn"], "c", "q", "a")


def test_providers_accept_claude_and_reject_unknown() -> None:
    assert _providers("claude,codex,qodercn") == ["claude", "codex", "qodercn"]
    with pytest.raises(argparse.ArgumentTypeError, match="unsupported"):
        _providers("claude,unknown")


def result(code: int) -> RunResult:
    return RunResult(
        "run", "task", 0, "claude", "qwen3.7plus", 0,
        {"classification_code": code},
    )


def test_aggregate_exit_codes() -> None:
    assert aggregate_exit_code([result(0)]) == 0
    assert aggregate_exit_code([result(11), result(11)]) == 11
    assert aggregate_exit_code([result(0), result(12)]) == 13
    assert aggregate_exit_code([result(0), result(20)]) == 20
