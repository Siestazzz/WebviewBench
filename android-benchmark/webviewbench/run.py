from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import PROJECT_ROOT, Settings
from .control_server import RunControlServer
from .models import RunPhase
from .orchestrator import Orchestrator


PROJECT_CREDENTIALS = PROJECT_ROOT / ".secrets" / "agent-credentials.json"
PROJECT_CODEX_AUTH = PROJECT_ROOT / ".secrets" / "codex-auth.json"


@dataclass(frozen=True)
class AgentJob:
    slot: int
    provider: str
    model: str


@dataclass
class RunResult:
    run_id: str
    slot: int
    provider: str
    model: str
    agent_exit_code: int
    grade: dict


def build_jobs(
    parallel: int,
    providers: list[str],
    codex_model: str,
    qoder_model: str,
    claude_model: str,
) -> list[AgentJob]:
    if parallel < 1:
        raise ValueError("parallel must be at least 1")
    if not providers:
        raise ValueError("at least one provider is required")
    invalid = sorted(set(providers) - {"claude", "codex", "qodercn"})
    if invalid:
        raise ValueError(f"unsupported providers: {', '.join(invalid)}")
    return [
        AgentJob(
            slot=slot,
            provider=providers[slot % len(providers)],
            model={
                "codex": codex_model,
                "qodercn": qoder_model,
                "claude": claude_model,
            }[providers[slot % len(providers)]],
        )
        for slot in range(parallel)
    ]


def _run_one(
    orchestrator: Orchestrator,
    task_id: str,
    job: AgentJob,
    reasoning_effort: str,
    credentials: Path,
    codex_auth: Path,
    agent_timeout: int,
) -> RunResult:
    task = orchestrator.load_task(task_id)
    run_id, token = orchestrator.create_run(task, job.slot)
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
                agent_timeout,
            )

        run = orchestrator.state.get_run(run_id)
        phase = RunPhase(run["phase"])
        if phase is RunPhase.PRACTICE:
            raise RuntimeError("agent exited without requesting a FINAL device")
        if phase is RunPhase.FINAL:
            orchestrator.request_submit(run_id, reason=f"{job.provider}-agent-exit")
        elif phase is not RunPhase.SUBMITTED:
            raise RuntimeError(f"agent exited in unexpected phase {phase}")
        grade = orchestrator.grade_submitted(run_id, task)
        return RunResult(
            run_id=run_id,
            slot=job.slot,
            provider=job.provider,
            model=job.model,
            agent_exit_code=exit_code,
            grade=grade,
        )
    except Exception as exc:
        orchestrator.fail_and_cleanup(run_id, str(exc))
        raise


def run_benchmark(
    settings: Settings,
    task_id: str,
    parallel: int,
    providers: list[str],
    credentials: Path,
    codex_auth: Path,
    codex_model: str,
    qoder_model: str,
    claude_model: str,
    reasoning_effort: str,
    agent_timeout: int,
) -> list[RunResult]:
    if parallel > settings.max_concurrency:
        raise ValueError(
            f"parallel={parallel} exceeds configured host capacity {settings.max_concurrency}"
        )
    jobs = build_jobs(parallel, providers, codex_model, qoder_model, claude_model)
    if any(job.provider == "codex" for job in jobs) and not codex_auth.is_file():
        raise FileNotFoundError(f"project-local Codex auth not found: {codex_auth}")
    if any(job.provider == "qodercn" for job in jobs) and not credentials.is_file():
        raise FileNotFoundError(f"project-local Qoder credentials not found: {credentials}")
    if any(job.provider == "claude" for job in jobs):
        if not credentials.is_file():
            raise FileNotFoundError(
                f"project-local DeepSeek credentials not found: {credentials}"
            )
        try:
            payload = json.loads(credentials.read_text(encoding="utf-8"))
            api_key = payload["deepseek"]["api_key"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise ValueError(
                f"DeepSeek API key missing from project credentials: {credentials}"
            ) from exc
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError(
                f"DeepSeek API key missing from project credentials: {credentials}"
            )

    orchestrator = Orchestrator(settings)
    with concurrent.futures.ThreadPoolExecutor(max_workers=parallel) as pool:
        futures = [
            pool.submit(
                _run_one,
                orchestrator,
                task_id,
                job,
                reasoning_effort,
                credentials,
                codex_auth,
                agent_timeout,
            )
            for job in jobs
        ]
        return [future.result() for future in futures]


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

    run = subparsers.add_parser(
        "run",
        help="run a configurable number of isolated agents with dynamic practice/final devices",
    )
    run.add_argument("--task", default="write-file")
    run.add_argument("--parallel", type=int, default=1)
    run.add_argument(
        "--providers",
        type=_providers,
        default=["codex"],
        help="comma-separated provider cycle, for example codex,qodercn,claude",
    )
    run.add_argument("--credentials", type=Path, default=PROJECT_CREDENTIALS)
    run.add_argument("--codex-auth", type=Path, default=PROJECT_CODEX_AUTH)
    run.add_argument("--codex-model", default="gpt-5.5")
    run.add_argument("--qoder-model", default="Qwen3.7-Max")
    run.add_argument("--claude-model", default="deepseek-v4-flash")
    run.add_argument("--reasoning-effort", default="high")
    run.add_argument("--agent-timeout", type=int, default=600)

    args = parser.parse_args(raw_args)
    settings = Settings.load()
    orchestrator = Orchestrator(settings)
    if args.command == "prepare":
        orchestrator.devices.prepare_base()
        print(f"Base AVD ready: {orchestrator.devices.base_home}")
        return

    results = run_benchmark(
        settings,
        args.task,
        args.parallel,
        args.providers,
        args.credentials.resolve(),
        args.codex_auth.resolve(),
        args.codex_model,
        args.qoder_model,
        args.claude_model,
        args.reasoning_effort,
        args.agent_timeout,
    )
    print(json.dumps([result.__dict__ for result in results], indent=2, ensure_ascii=False))
    if any(item.agent_exit_code or not item.grade.get("passed") for item in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
