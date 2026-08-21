from __future__ import annotations

import argparse
import concurrent.futures
import json
import queue
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import PROJECT_ROOT, Settings
from .control_server import RunControlServer
from .models import RunPhase
from .orchestrator import Orchestrator


PROJECT_CREDENTIALS = PROJECT_ROOT / ".secrets" / "agent-credentials.json"
PROJECT_CODEX_AUTH = PROJECT_ROOT / ".secrets" / "codex-auth.json"
MAX_TEST_AGENT_SECONDS = 60 * 60


@dataclass(frozen=True)
class AgentJob:
    task_id: str
    provider: str
    model: str


@dataclass
class RunResult:
    run_id: str
    task_id: str
    slot: int
    provider: str
    model: str
    agent_exit_code: int
    grade: dict
    error: str | None = None


def build_jobs(
    task_ids: list[str],
    providers: list[str],
    codex_model: str,
    qoder_model: str,
    claude_model: str,
) -> list[AgentJob]:
    if not task_ids:
        raise ValueError("at least one task is required")
    if not providers:
        raise ValueError("at least one provider is required")
    invalid = sorted(set(providers) - {"claude", "codex", "qodercn"})
    if invalid:
        raise ValueError(f"unsupported providers: {', '.join(invalid)}")
    if len(set(task_ids)) != len(task_ids):
        raise ValueError("duplicate task ids are not allowed")
    return [
        AgentJob(
            task_id=task_id,
            provider=provider,
            model={
                "codex": codex_model,
                "qodercn": qoder_model,
                "claude": claude_model,
            }[provider],
        )
        for task_id in task_ids
        for provider in providers
    ]


def _run_one(
    orchestrator: Orchestrator,
    job: AgentJob,
    slot: int,
    reasoning_effort: str,
    credentials: Path,
    codex_auth: Path,
    agent_timeout: int,
    judge_provider: str,
    judge_model: str,
    judge_reasoning_effort: str,
    judge_timeout: int,
) -> RunResult:
    task = orchestrator.load_task(job.task_id)
    run_id, token = orchestrator.create_run(task, slot)
    exit_code = 20
    try:
        practice = orchestrator.start_practice(run_id, task)
        with RunControlServer(
            orchestrator,
            run_id,
            token,
            task,
            practice.docker_gateway,
        ) as control:
            exit_code = orchestrator.run_model_agent(
                run_id,
                task,
                job.provider,
                job.model,
                reasoning_effort,
                credentials,
                token,
                control.url,
                codex_auth if job.provider == "codex" else None,
                min(agent_timeout, MAX_TEST_AGENT_SECONDS),
            )

        run = orchestrator.state.get_run(run_id)
        phase = RunPhase(run["phase"])
        if phase is RunPhase.PRACTICE:
            raise RuntimeError("agent exited without requesting a FINAL device")
        if phase is not RunPhase.FINAL:
            raise RuntimeError(f"agent exited in unexpected phase {phase}")
        grade = orchestrator.grade_final(
            run_id,
            task,
            judge_provider=judge_provider,
            judge_model=judge_model,
            judge_reasoning_effort=judge_reasoning_effort,
            judge_timeout=judge_timeout,
            credentials=credentials,
            codex_auth=codex_auth,
        )
        return RunResult(
            run_id=run_id,
            task_id=job.task_id,
            slot=slot,
            provider=job.provider,
            model=job.model,
            agent_exit_code=exit_code,
            grade=grade,
        )
    except Exception as exc:
        orchestrator.fail_and_cleanup(run_id, str(exc))
        return RunResult(
            run_id=run_id,
            task_id=job.task_id,
            slot=slot,
            provider=job.provider,
            model=job.model,
            agent_exit_code=exit_code,
            grade={"classification_code": 20, "error": str(exc)},
            error=str(exc),
        )


def run_benchmark(
    settings: Settings,
    task_ids: list[str],
    parallel: int,
    providers: list[str],
    credentials: Path,
    codex_auth: Path,
    codex_model: str,
    qoder_model: str,
    claude_model: str,
    reasoning_effort: str,
    agent_timeout: int,
    judge_provider: str,
    judge_model: str,
    judge_reasoning_effort: str,
    judge_timeout: int,
) -> list[RunResult]:
    if not 1 <= parallel <= settings.max_concurrency:
        raise ValueError(
            f"parallel must be in [1, {settings.max_concurrency}] for this host"
        )
    if not 1 <= agent_timeout <= MAX_TEST_AGENT_SECONDS:
        raise ValueError("test agent timeout must be between 1 and 3600 seconds")
    if judge_timeout < 1:
        raise ValueError("judge timeout must be positive")
    jobs = build_jobs(task_ids, providers, codex_model, qoder_model, claude_model)
    all_providers = set(providers) | {judge_provider}
    if "codex" in all_providers and not codex_auth.is_file():
        raise FileNotFoundError(f"project-local Codex auth not found: {codex_auth}")
    if "qodercn" in all_providers and not credentials.is_file():
        raise FileNotFoundError(f"project-local Qoder credentials not found: {credentials}")
    if "claude" in all_providers:
        if not credentials.is_file():
            raise FileNotFoundError(f"project-local Claude-compatible credentials not found: {credentials}")
        try:
            payload = json.loads(credentials.read_text(encoding="utf-8"))
            candidate = payload.get("claude", payload.get("deepseek", {}))
            api_key = candidate.get("api_key") if isinstance(candidate, dict) else None
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError("Claude-compatible credentials JSON is invalid") from exc
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("Claude-compatible API key missing from project credentials")
    if judge_provider not in {"claude", "codex", "qodercn"}:
        raise ValueError(f"unsupported judge provider: {judge_provider}")

    orchestrator = Orchestrator(settings)
    for task_id in dict.fromkeys(task_ids):
        task = orchestrator.load_task(task_id)
        if task.grader == "agent-judge":
            orchestrator.prepare_decompile(task)
    slots: queue.Queue[int] = queue.Queue()
    for slot in range(parallel):
        slots.put(slot)

    def execute(job: AgentJob) -> RunResult:
        slot = slots.get()
        try:
            return _run_one(
                orchestrator,
                job,
                slot,
                reasoning_effort,
                credentials,
                codex_auth,
                agent_timeout,
                judge_provider,
                judge_model,
                judge_reasoning_effort,
                judge_timeout,
            )
        finally:
            slots.put(slot)

    with concurrent.futures.ThreadPoolExecutor(max_workers=parallel) as pool:
        futures = [pool.submit(execute, job) for job in jobs]
        return [future.result() for future in futures]


def aggregate_exit_code(results: list[RunResult]) -> int:
    codes = [int(item.grade.get("classification_code", 0 if item.grade.get("passed") else 20)) for item in results]
    if not codes or 20 in codes:
        return 20
    unique = set(codes)
    return unique.pop() if len(unique) == 1 else 13


def _providers(value: str) -> list[str]:
    providers = [item.strip() for item in value.split(",") if item.strip()]
    invalid = sorted(set(providers) - {"claude", "codex", "qodercn"})
    if not providers or invalid:
        detail = f" unsupported: {', '.join(invalid)}" if invalid else ""
        raise argparse.ArgumentTypeError(
            f"use comma-separated claude,codex,qodercn providers;{detail}"
        )
    return providers


def main(raw_args: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Android WebView benchmark runner")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("prepare", help="create the project-local base AVD")
    decompile = subparsers.add_parser(
        "decompile", help="prepare complete read-only decompilation inputs"
    )
    decompile.add_argument("--task", action="append", dest="tasks", required=True)

    run = subparsers.add_parser(
        "run",
        help="run each selected provider once against each selected task",
    )
    run.add_argument("--task", action="append", dest="tasks")
    run.add_argument("--parallel", type=int, default=1)
    run.add_argument(
        "--providers",
        type=_providers,
        default=["claude"],
        help="comma-separated providers; every provider runs every task once",
    )
    run.add_argument("--credentials", type=Path, default=PROJECT_CREDENTIALS)
    run.add_argument("--codex-auth", type=Path, default=PROJECT_CODEX_AUTH)
    run.add_argument("--codex-model", default="gpt-5.5")
    run.add_argument("--qoder-model", default="Qwen3.8-Max")
    run.add_argument("--claude-model", default="qwen3.7plus")
    run.add_argument("--reasoning-effort", default="high")
    run.add_argument("--agent-timeout", type=int, default=MAX_TEST_AGENT_SECONDS)
    run.add_argument(
        "--judge-provider", choices=["claude", "codex", "qodercn"], default="claude"
    )
    run.add_argument("--judge-model", default="qwen3.7plus")
    run.add_argument("--judge-reasoning-effort", default="high")
    run.add_argument("--judge-timeout", type=int, default=600)

    args = parser.parse_args(raw_args)
    settings = Settings.load()
    orchestrator = Orchestrator(settings)
    if args.command == "prepare":
        orchestrator.devices.prepare_base()
        print(f"Base AVD ready: {orchestrator.devices.base_home}")
        return
    if args.command == "decompile":
        for task_id in dict.fromkeys(args.tasks):
            task = orchestrator.load_task(task_id)
            output = orchestrator.prepare_decompile(task)
            print(f"Decompile input ready: {task_id} -> {output}")
        return

    results = run_benchmark(
        settings,
        args.tasks or ["agent-judge-smoke"],
        args.parallel,
        args.providers,
        args.credentials.resolve(),
        args.codex_auth.resolve(),
        args.codex_model,
        args.qoder_model,
        args.claude_model,
        args.reasoning_effort,
        args.agent_timeout,
        args.judge_provider,
        args.judge_model,
        args.judge_reasoning_effort,
        args.judge_timeout,
    )
    print(json.dumps([result.__dict__ for result in results], indent=2, ensure_ascii=False))
    code = aggregate_exit_code(results)
    if code:
        raise SystemExit(code)


if __name__ == "__main__":
    main(sys.argv[1:])
