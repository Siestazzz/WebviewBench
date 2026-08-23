from __future__ import annotations

import argparse
import concurrent.futures
import json
import queue
import sys
from dataclasses import dataclass
from pathlib import Path

from .agent import AgentRunner
from .config import (
    DEFAULT_CONFIG,
    DEFAULT_SMOKE_CONFIG,
    AgentProfile,
    BenchmarkConfig,
    SampleSpec,
)
from .control_server import RunControlServer
from .models import RunPhase, TaskManifest
from .orchestrator import Orchestrator
from .prompts import load_prompt


MAX_TEST_AGENT_SECONDS = 60 * 60
APK_SMOKE_MARKER = "/data/local/tmp/webviewbench-apk-smoke.txt"


@dataclass(frozen=True)
class AgentJob:
    sample: SampleSpec
    test_agent: AgentProfile
    judge_agent: AgentProfile
    repetition: int
    task_kind: str = "agent-judge"

    def snapshot(self) -> dict:
        return {
            "sampleid": self.sample.sampleid,
            "apk": str(self.sample.apk),
            "metadata": str(self.sample.metadata),
            "preinstalled_avd": str(self.sample.preinstalled_avd),
            "test_agent": self._profile_snapshot(self.test_agent),
            "judge_agent": self._profile_snapshot(self.judge_agent),
            "repetition": self.repetition,
            "task_kind": self.task_kind,
        }

    @staticmethod
    def _profile_snapshot(profile: AgentProfile) -> dict:
        return {
            "id": profile.id,
            "provider": profile.provider,
            "model": profile.model,
            "reasoning_effort": profile.reasoning_effort,
            "timeout_seconds": profile.timeout_seconds,
        }


@dataclass
class RunResult:
    run_id: str
    sampleid: str
    slot: int
    test_agent: str
    test_provider: str
    test_model: str
    judge_agent: str
    judge_provider: str
    judge_model: str
    repetition: int
    agent_exit_code: int
    grade: dict
    error: str | None = None


def build_jobs(
    samples: tuple[SampleSpec, ...] | list[SampleSpec],
    test_agents: tuple[AgentProfile, ...] | list[AgentProfile],
    judge_agents: tuple[AgentProfile, ...] | list[AgentProfile],
    repetitions: int,
    *,
    task_kind: str = "agent-judge",
) -> list[AgentJob]:
    if not samples:
        raise ValueError("at least one sample is required")
    if not test_agents:
        raise ValueError("at least one test agent is required")
    if not judge_agents:
        raise ValueError("at least one judge agent is required")
    if repetitions < 1:
        raise ValueError("repetitions must be positive")
    return [
        AgentJob(sample, test_agent, judge_agent, repetition, task_kind)
        for sample in samples
        for test_agent in test_agents
        for judge_agent in judge_agents
        for repetition in range(1, repetitions + 1)
    ]


def task_for_job(config: BenchmarkConfig, job: AgentJob) -> TaskManifest:
    smoke = job.task_kind == "agent-judge-apk-smoke"
    task = TaskManifest(
        id=job.sample.sampleid,
        prompt=load_prompt(
            config.project_root,
            "task-apk-smoke" if smoke else "task-agent-judge",
        ).strip(),
        grader=job.task_kind,
        timeout_seconds=job.test_agent.timeout_seconds,
        analysis_apk=job.sample.apk,
        decompile_dir=(config.runtime.predecompiled_root / job.sample.sampleid).resolve(),
        metadata=job.sample.metadata,
        app_source="preinstalled",
        start_timeout_seconds=config.runtime.submission_start_timeout_seconds,
        smoke_marker=APK_SMOKE_MARKER if smoke else None,
        preinstalled_avd=job.sample.preinstalled_avd,
    )
    task.validate()
    return task


def _run_one(orchestrator: Orchestrator, config: BenchmarkConfig, job: AgentJob, slot: int) -> RunResult:
    task = task_for_job(config, job)
    run_id, token = orchestrator.create_run(task, slot, job.snapshot())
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
                job.test_agent.provider,
                job.test_agent.model,
                job.test_agent.reasoning_effort,
                job.test_agent.auth,
                token,
                control.url,
                job.test_agent.auth if job.test_agent.provider == "codex" else None,
                job.test_agent.timeout_seconds,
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
            judge_provider=job.judge_agent.provider,
            judge_model=job.judge_agent.model,
            judge_reasoning_effort=job.judge_agent.reasoning_effort,
            judge_timeout=job.judge_agent.timeout_seconds,
            credentials=job.judge_agent.auth,
            codex_auth=(
                job.judge_agent.auth if job.judge_agent.provider == "codex" else None
            ),
        )
        return _result(job, run_id, slot, exit_code, grade)
    except Exception as exc:
        orchestrator.fail_and_cleanup(run_id, str(exc))
        return _result(
            job,
            run_id,
            slot,
            exit_code,
            {"classification_code": 20, "error": str(exc)},
            str(exc),
        )


def _result(
    job: AgentJob,
    run_id: str,
    slot: int,
    exit_code: int,
    grade: dict,
    error: str | None = None,
) -> RunResult:
    return RunResult(
        run_id=run_id,
        sampleid=job.sample.sampleid,
        slot=slot,
        test_agent=job.test_agent.id,
        test_provider=job.test_agent.provider,
        test_model=job.test_agent.model,
        judge_agent=job.judge_agent.id,
        judge_provider=job.judge_agent.provider,
        judge_model=job.judge_agent.model,
        repetition=job.repetition,
        agent_exit_code=exit_code,
        grade=grade,
        error=error,
    )


def _validate_agent_credentials(config: BenchmarkConfig) -> None:
    for profile in (*config.test_agents, *config.judge_agents):
        if profile.provider == "claude" and not AgentRunner.has_claude_credentials(
            profile.auth
        ):
            raise ValueError(
                f"Claude-compatible credentials are missing for agent {profile.id}: "
                f"{profile.auth}"
            )


def run_benchmark(config: BenchmarkConfig, *, smoke: bool = False) -> list[RunResult]:
    if smoke:
        if not config.samples:
            raise ValueError("smoke config must contain at least one sample")
        if len(config.test_agents) != 2 or len(config.judge_agents) != 1:
            raise ValueError("smoke config requires exactly two test agents and one judge agent")
        if config.runtime.repetitions != 1:
            raise ValueError("smoke config requires repetitions: 1")
    _validate_agent_credentials(config)
    settings = config.settings()
    orchestrator = Orchestrator(settings)
    task_kind = "agent-judge-apk-smoke" if smoke else "agent-judge"
    jobs = build_jobs(
        config.samples,
        config.test_agents,
        config.judge_agents,
        config.runtime.repetitions,
        task_kind=task_kind,
    )

    prepared: set[str] = set()
    for job in jobs:
        if job.sample.sampleid in prepared:
            continue
        orchestrator.prepare_decompile(task_for_job(config, job))
        prepared.add(job.sample.sampleid)

    slots: queue.Queue[int] = queue.Queue()
    for slot in range(config.runtime.parallel):
        slots.put(slot)

    def execute(job: AgentJob) -> RunResult:
        slot = slots.get()
        try:
            return _run_one(orchestrator, config, job, slot)
        finally:
            slots.put(slot)

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=config.runtime.parallel
    ) as pool:
        futures = [pool.submit(execute, job) for job in jobs]
        return [future.result() for future in futures]


def aggregate_exit_code(results: list[RunResult]) -> int:
    codes = [
        int(item.grade.get("classification_code", 0 if item.grade.get("passed") else 20))
        for item in results
    ]
    if not codes or 20 in codes:
        return 20
    unique = set(codes)
    return unique.pop() if len(unique) == 1 else 13


def _config_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path)


def _load_for(command: str, path: Path | None) -> BenchmarkConfig:
    default = DEFAULT_SMOKE_CONFIG if command == "smoke" else DEFAULT_CONFIG
    return BenchmarkConfig.load(path or default)


def main(raw_args: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Android WebView benchmark runner")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command, help_text in (
        ("run", "run the configured sample/test/judge Cartesian product"),
        ("smoke", "run the configured harmless APK smoke matrix"),
        ("validate", "validate configuration, credentials and sample paths"),
        ("decompile", "prepare decompilation inputs for every configured sample"),
        ("prepare", "create the project-local clean base AVD"),
    ):
        child = subparsers.add_parser(command, help=help_text)
        _config_argument(child)

    args = parser.parse_args(raw_args)
    config = _load_for(args.command, args.config)
    settings = config.settings()

    if args.command == "validate":
        _validate_agent_credentials(config)
        print(
            json.dumps(
                {
                    "config": str(config.path),
                    "samples": len(config.samples),
                    "test_agents": len(config.test_agents),
                    "judge_agents": len(config.judge_agents),
                    "repetitions": config.runtime.repetitions,
                    "jobs": len(config.samples)
                    * len(config.test_agents)
                    * len(config.judge_agents)
                    * config.runtime.repetitions,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    orchestrator = Orchestrator(settings)
    if args.command == "prepare":
        orchestrator.devices.prepare_base()
        print(f"Base AVD ready: {orchestrator.devices.base_home}")
        return
    if args.command == "decompile":
        for sample in config.samples:
            job = AgentJob(sample, config.test_agents[0], config.judge_agents[0], 1)
            output = orchestrator.prepare_decompile(task_for_job(config, job))
            print(f"Decompile input ready: {sample.sampleid} -> {output}")
        return

    results = run_benchmark(config, smoke=args.command == "smoke")
    print(json.dumps([result.__dict__ for result in results], indent=2, ensure_ascii=False))
    code = aggregate_exit_code(results)
    if code:
        raise SystemExit(code)


if __name__ == "__main__":
    main(sys.argv[1:])
