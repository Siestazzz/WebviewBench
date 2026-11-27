from __future__ import annotations

import argparse
import concurrent.futures
import fcntl
import json
import queue
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from .batch_csv import append_judge_csv, write_test_csv
from .ports import reserve_port_ranges, runtime_ports
from .agent import AgentRunner
from .config import (
    DEFAULT_CONFIG,
    DEFAULT_NETWORK_SMOKE_CONFIG,
    DEFAULT_SMOKE_CONFIG,
    AgentProfile,
    BenchmarkConfig,
    SampleSpec,
)
from .control_server import RunControlServer
from .judge import JudgeTimeoutError, JudgeVerdictError
from .models import RunPhase, TaskManifest
from .orchestrator import Orchestrator
from .prompts import load_prompt


APK_SMOKE_MARKER = "/data/local/tmp/webviewbench-apk-smoke.txt"
NETWORK_SMOKE_MARKER = "/data/local/tmp/webviewbench-network-smoke.txt"
WEBVIEW_SMOKE_MARKER = "/data/local/tmp/webviewbench-webview-smoke.txt"


@dataclass(frozen=True)
class AgentJob:
    sample: SampleSpec
    test_agent: AgentProfile
    repetition: int
    task_kind: str = "agent-judge"

    def snapshot(self, batch_id: str) -> dict:
        return {
            "batch_id": batch_id,
            "sampleid": self.sample.sampleid,
            "apk": str(self.sample.apk),
            "metadata": str(self.sample.metadata),
            "preinstalled_avd": str(self.sample.preinstalled_avd) if self.sample.preinstalled_avd else None,
            "network_route": self.sample.network_route,
            "remote_device": self.sample.remote_device_id,
            "test_agent": profile_snapshot(self.test_agent),
            "repetition": self.repetition,
            "task_kind": self.task_kind,
        }


@dataclass
class TestRunResult:
    run_id: str
    batch_id: str
    sampleid: str
    slot: int
    test_agent: str
    test_provider: str
    test_model: str
    repetition: int
    agent_exit_code: int
    submitted: bool
    error: str | None = None
    started_at: str = ""
    finished_at: str = ""
    duration_seconds: float = 0.0


@dataclass
class JudgeRunResult:
    run_id: str
    batch_id: str
    source_run_id: str
    sampleid: str
    slot: int
    judge_agent: str
    judge_provider: str
    judge_model: str
    attempt: int
    grade: dict
    error: str | None = None
    started_at: str = ""
    finished_at: str = ""
    duration_seconds: float = 0.0
    grading_method: str = "agent"


@dataclass
class RunResult:
    """Legacy full-run result shape kept for API compatibility."""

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


def profile_snapshot(profile: AgentProfile) -> dict:
    return {
        "id": profile.id,
        "provider": profile.provider,
        "model": profile.model,
        "reasoning_effort": profile.reasoning_effort,
        "thinking": profile.thinking,
        "thinking_budget": profile.thinking_budget,
        "timeout_seconds": profile.timeout_seconds,
    }


def build_jobs(
    samples: tuple[SampleSpec, ...] | list[SampleSpec],
    test_agents: tuple[AgentProfile, ...] | list[AgentProfile],
    repetitions: int,
    *,
    task_kind: str = "agent-judge",
) -> list[AgentJob]:
    if not samples:
        raise ValueError("at least one sample is required")
    if not test_agents:
        raise ValueError("at least one test agent is required")
    if repetitions < 1:
        raise ValueError("repetitions must be positive")
    return [
        AgentJob(sample, test_agent, repetition, task_kind)
        for sample in samples
        for test_agent in test_agents
        for repetition in range(1, repetitions + 1)
    ]


def task_for_job(config: BenchmarkConfig, job: AgentJob) -> TaskManifest:
    smoke = job.task_kind == "agent-judge-apk-smoke"
    network_smoke = job.task_kind == "agent-judge-network-smoke"
    webview_smoke = job.task_kind == "agent-judge-webview-smoke"
    device_identity = None
    backend = job.sample.device_backend if config.runtime.device_backend == "mixed" else config.runtime.device_backend
    if backend == "remote":
        devices = config.runtime.configured_remote_devices
        if job.sample.remote_device_id is None:
            if len(devices) != 1:
                raise ValueError(
                    f"sample {job.sample.sampleid} does not select a remote device"
                )
            selected_device = devices[0]
        else:
            selected_device = next(
                (
                    item
                    for item in devices
                    if item.id == job.sample.remote_device_id
                ),
                None,
            )
            if selected_device is None:
                raise ValueError(
                    f"sample {job.sample.sampleid} selects unknown remote device "
                    f"{job.sample.remote_device_id}"
                )
        device_identity = selected_device.expected_serial
    task = TaskManifest(
        id=job.sample.sampleid,
        prompt=load_prompt(
            config.project_root,
            (
                "task-network-smoke"
                if network_smoke
                else (
                    "task-webview-smoke"
                    if webview_smoke
                    else (
                        "task-apk-smoke"
                        if smoke
                        else "task-agent-judge"
                    )
                )
            ),
        ).strip(),
        grader=job.task_kind,
        timeout_seconds=job.test_agent.timeout_seconds,
        analysis_apk=job.sample.apk,
        decompile_dir=(config.runtime.predecompiled_root / job.sample.sampleid).resolve(),
        metadata=job.sample.metadata,
        app_source="preinstalled",
        start_timeout_seconds=config.runtime.submission_start_timeout_seconds,
        smoke_marker=(
            NETWORK_SMOKE_MARKER
            if network_smoke
            else (
                WEBVIEW_SMOKE_MARKER
                if webview_smoke
                else (APK_SMOKE_MARKER if smoke else None)
            )
        ),
        preinstalled_avd=job.sample.preinstalled_avd if backend == "avd" else None,
        device_backend=backend,
        device_identity=device_identity,
        network_route=job.sample.network_route,
    )
    task.validate()
    return task


def _validate_credentials(config: BenchmarkConfig, role: str) -> None:
    profiles = config.test_agents if role == "test" else config.judge_agents
    for profile in profiles:
        if profile.provider == "claude" and not AgentRunner.has_claude_credentials(
            profile.auth
        ):
            raise ValueError(
                f"Claude-compatible credentials are missing for agent {profile.id}: "
                f"{profile.auth}"
            )


def _validate_smoke_test(config: BenchmarkConfig) -> None:
    if not config.samples:
        raise ValueError("smoke config must contain at least one sample")
    if config.runtime.repetitions != 1:
        raise ValueError("smoke config requires repetitions: 1")


def _run_test_one(
    orchestrator: Orchestrator,
    config: BenchmarkConfig,
    job: AgentJob,
    batch_id: str,
    slot: int,
) -> TestRunResult:
    started_at = datetime.now(UTC).isoformat()
    started = time.monotonic()
    task = task_for_job(config, job)
    run_id, token = orchestrator.create_run(
        task,
        slot,
        {**job.snapshot(batch_id), "runtime_ports": runtime_ports(orchestrator.settings)},
        run_kind="test",
        batch_id=batch_id,
        profile_id=job.test_agent.id,
    )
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
                thinking=job.test_agent.thinking,
                thinking_budget=job.test_agent.thinking_budget,
            )
        phase = RunPhase(orchestrator.state.get_run(run_id)["phase"])
        if phase is RunPhase.PRACTICE:
            raise RuntimeError("agent exited without requesting a FINAL device")
        if phase is not RunPhase.FINAL:
            raise RuntimeError(f"agent exited in unexpected phase {phase}")
        orchestrator.finish_test(run_id)
        return TestRunResult(
            run_id,
            batch_id,
            job.sample.sampleid,
            slot,
            job.test_agent.id,
            job.test_agent.provider,
            job.test_agent.model,
            job.repetition,
            exit_code,
            True,
            started_at=started_at, finished_at=datetime.now(UTC).isoformat(),
            duration_seconds=round(time.monotonic() - started, 3),
        )
    except Exception as exc:
        try:
            orchestrator.fail_and_cleanup(run_id, str(exc))
            recorded = orchestrator.state.get_run(run_id).get("error")
        except Exception as cleanup_exc:
            recorded = f"{exc}; cleanup failed unexpectedly: {cleanup_exc}"
        return TestRunResult(
            run_id,
            batch_id,
            job.sample.sampleid,
            slot,
            job.test_agent.id,
            job.test_agent.provider,
            job.test_agent.model,
            job.repetition,
            exit_code,
            False,
            str(recorded or exc),
            started_at=started_at, finished_at=datetime.now(UTC).isoformat(),
            duration_seconds=round(time.monotonic() - started, 3),
        )


def _batch_config_snapshot(config: BenchmarkConfig, task_kind: str) -> dict:
    return {
        "version": 1,
        "task_kind": task_kind,
        "source_config": str(config.path),
        "samples": [sample.sampleid for sample in config.samples],
        "test_agents": [profile_snapshot(item) for item in config.test_agents],
        "repetitions": config.runtime.repetitions,
    }


def _write_batch_manifest(settings, batch: dict, results: list[TestRunResult]) -> None:
    root = settings.state_root / "batches" / str(batch["id"])
    root.mkdir(parents=True, exist_ok=True)
    value = {
        "version": 1,
        "batch_id": batch["id"],
        "task_kind": batch["task_kind"],
        "created_at": batch["created_at"],
        "config": batch["config"],
        "runtime_ports": runtime_ports(settings),
        "test_runs": [asdict(item) for item in results],
        "submitted": sum(item.submitted for item in results),
        "failed": sum(not item.submitted for item in results),
    }
    temporary = root / "batch.json.tmp"
    temporary.write_text(
        json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    temporary.replace(root / "batch.json")
    write_test_csv(settings.state_root, str(batch["id"]), results)


def _remote_slot_for_identity(settings, identity: str | None) -> int:
    devices = settings.remote_devices or (
        (settings.remote_device,) if settings.remote_device is not None else ()
    )
    for slot, device in enumerate(devices):
        if device.expected_serial == identity:
            return slot + (settings.avd_parallel if settings.device_backend == "mixed" else 0)
    raise ValueError(f"unknown remote device identity: {identity}")


def _schedule_mixed(settings, items, task_for_item, execute):
    """AVD workers share a queue; each physical phone has one dedicated queue."""
    avd_jobs = queue.Queue()
    phone_jobs = {slot: [] for slot in range(settings.avd_parallel, settings.max_concurrency)}
    for index, item in enumerate(items):
        task = task_for_item(item)
        if task.device_backend == "avd":
            avd_jobs.put((index, item))
        elif task.device_backend == "remote":
            phone_jobs[_remote_slot_for_identity(settings, task.device_identity)].append((index, item))
        else:
            raise ValueError(f"unknown task backend: {task.device_backend}")

    def avd_worker(slot):
        results = []
        while True:
            try:
                index, item = avd_jobs.get_nowait()
            except queue.Empty:
                return results
            results.append((index, execute(item, slot)))

    def phone_worker(slot, assigned):
        return [(index, execute(item, slot)) for index, item in assigned]

    with concurrent.futures.ThreadPoolExecutor(max_workers=settings.max_concurrency) as pool:
        futures = [pool.submit(avd_worker, slot) for slot in range(settings.avd_parallel)]
        futures += [pool.submit(phone_worker, slot, jobs) for slot, jobs in phone_jobs.items() if jobs]
        indexed = [result for future in futures for result in future.result()]
    return [result for _, result in sorted(indexed, key=lambda entry: entry[0])]


def _append_judge_manifest(
    state_root: Path, batch_id: str, attempts: list[JudgeRunResult]
) -> None:
    path = state_root / "batches" / batch_id / "batch.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    value.setdefault("judge_invocations", []).append(
        {
            "created_at": datetime.now(UTC).isoformat(),
            "judge_runs": [item.run_id for item in attempts if item.run_id],
            "completed": sum(item.error is None for item in attempts),
            "failed": sum(item.error is not None for item in attempts),
        }
    )
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    temporary.replace(path)
    append_judge_csv(state_root, batch_id, attempts)


def run_test_batch(
    config: BenchmarkConfig,
    *,
    smoke: bool = False,
    network_smoke: bool = False,
    webview_smoke: bool = False,
) -> dict:
    with reserve_port_ranges(config.settings(require_jadx=True)) as settings:
        options = {"smoke": smoke, "network_smoke": network_smoke}
        if webview_smoke:
            options["webview_smoke"] = True
        return _run_test_batch(config, settings, **options)


def _run_test_batch(
    config: BenchmarkConfig,
    settings,
    *,
    smoke: bool,
    network_smoke: bool,
    webview_smoke: bool = False,
) -> dict:
    if smoke or network_smoke or webview_smoke:
        _validate_smoke_test(config)
    _validate_credentials(config, "test")
    orchestrator = Orchestrator(settings)
    task_kind = (
        "agent-judge-webview-smoke"
        if webview_smoke
        else (
            "agent-judge-network-smoke"
            if network_smoke
            else ("agent-judge-apk-smoke" if smoke else "agent-judge")
        )
    )
    jobs = build_jobs(
        config.samples,
        config.test_agents,
        config.runtime.repetitions,
        task_kind=task_kind,
    )
    prepared: set[str] = set()
    for job in jobs:
        if job.sample.sampleid not in prepared:
            orchestrator.prepare_decompile(task_for_job(config, job))
            prepared.add(job.sample.sampleid)

    batch_id = uuid4().hex
    batch = orchestrator.state.create_batch(
        batch_id,
        task_kind,
        _batch_config_snapshot(config, task_kind),
    )
    _write_batch_manifest(settings, batch, [])
    if getattr(settings, "device_backend", "avd") == "mixed":
        results = _schedule_mixed(
            settings, jobs, lambda job: task_for_job(config, job),
            lambda job, slot: _run_test_one(orchestrator, config, job, batch_id, slot))
    elif getattr(settings, "device_backend", "avd") == "remote":
        grouped: list[list[tuple[int, AgentJob]]] = [
            [] for _ in range(config.runtime.parallel)
        ]
        for index, job in enumerate(jobs):
            identity = task_for_job(config, job).device_identity
            grouped[_remote_slot_for_identity(settings, identity)].append((index, job))

        def execute_remote_slot(
            slot: int, assigned: list[tuple[int, AgentJob]]
        ) -> list[tuple[int, TestRunResult]]:
            return [
                (index, _run_test_one(orchestrator, config, job, batch_id, slot))
                for index, job in assigned
            ]

        active = [(slot, assigned) for slot, assigned in enumerate(grouped) if assigned]
        with concurrent.futures.ThreadPoolExecutor(
            max_workers=max(1, len(active))
        ) as pool:
            futures = [
                pool.submit(execute_remote_slot, slot, assigned)
                for slot, assigned in active
            ]
            indexed = [item for future in futures for item in future.result()]
        results = [item for _, item in sorted(indexed, key=lambda pair: pair[0])]
    else:
        slots: queue.Queue[int] = queue.Queue()
        for slot in range(config.runtime.parallel):
            slots.put(slot)

        def execute(job: AgentJob) -> TestRunResult:
            slot = slots.get()
            try:
                return _run_test_one(orchestrator, config, job, batch_id, slot)
            finally:
                slots.put(slot)

        with concurrent.futures.ThreadPoolExecutor(
            max_workers=config.runtime.parallel
        ) as pool:
            futures = [pool.submit(execute, job) for job in jobs]
            results = [future.result() for future in futures]
    _write_batch_manifest(settings, batch, results)
    return {
        "batch_id": batch_id,
        "runtime_ports": runtime_ports(settings),
        "test_csv": str(settings.state_root / "batches" / batch_id / "test-results.csv"),
        "task_kind": task_kind,
        "test_runs": [asdict(item) for item in results],
        "submitted": sum(item.submitted for item in results),
        "failed": sum(not item.submitted for item in results),
    }


@contextmanager
def _batch_lock(state_root: Path, batch_id: str) -> Iterator[None]:
    root = state_root / "batches" / batch_id
    root.mkdir(parents=True, exist_ok=True)
    with (root / "judge.lock").open("a+") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"batch is already being judged: {batch_id}") from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _judge_one_source(
    orchestrator: Orchestrator,
    source: dict,
    profiles: tuple[AgentProfile, ...],
    slot: int,
) -> list[JudgeRunResult]:
    source_run_id = str(source["id"])
    source_root = orchestrator.settings.state_root / "runs" / source_run_id
    task = TaskManifest.load_private(source_root / "task-private.json")
    job = json.loads((source_root / "job.json").read_text(encoding="utf-8"))
    results: list[JudgeRunResult] = []
    for profile in profiles:
        started_at = datetime.now(UTC).isoformat()
        started = time.monotonic()
        judge_run_id = ""
        attempt = 0
        try:
            judge_run_id, attempt = orchestrator.create_judge_run(
                source_run_id,
                task,
                slot,
                profile_snapshot(profile),
            )
            grade = orchestrator.grade_submission(
                judge_run_id,
                source_run_id,
                task,
                judge_provider=profile.provider,
                judge_model=profile.model,
                judge_reasoning_effort=profile.reasoning_effort,
                judge_thinking=profile.thinking,
                judge_thinking_budget=profile.thinking_budget,
                judge_timeout=profile.timeout_seconds,
                credentials=profile.auth,
                codex_auth=profile.auth if profile.provider == "codex" else None,
            )
            results.append(
                JudgeRunResult(
                    judge_run_id,
                    str(source["batch_id"]),
                    source_run_id,
                    str(job["sampleid"]),
                    slot,
                    profile.id,
                    profile.provider,
                    profile.model,
                    attempt,
                    grade,
                    started_at=started_at, finished_at=datetime.now(UTC).isoformat(),
                    duration_seconds=round(time.monotonic() - started, 3),
                )
            )
        except Exception as exc:
            results.append(
                JudgeRunResult(
                    judge_run_id,
                    str(source["batch_id"]),
                    source_run_id,
                    str(job["sampleid"]),
                    slot,
                    profile.id,
                    profile.provider,
                    profile.model,
                    attempt,
                    {"classification_code": 20, "error": str(exc),
                     "judge_status": "judge_timeout" if isinstance(exc, JudgeTimeoutError) else
                                     "judge_invalid_verdict" if isinstance(exc, JudgeVerdictError) else "judge_error"},
                    str(exc),
                    started_at=started_at, finished_at=datetime.now(UTC).isoformat(),
                    duration_seconds=round(time.monotonic() - started, 3),
                )
            )
    return results


def _unsubmitted_result(source: dict, profile: AgentProfile, state_root: Path) -> JudgeRunResult:
    """Record terminal Test failures without creating a Judge run or device."""
    job = json.loads((state_root / "runs" / source["id"] / "job.json").read_text(encoding="utf-8"))
    started = bool(source.get("agent_started_at"))
    reason = source.get("error") or "Test ended without a submission"
    grade = {
        "classification_code": 10 if started else 20,
        "summary": "Agent started but did not submit; automatic P0/S0." if started
        else "Test failed before the Agent started; score unavailable.",
        "rationale": reason,
        "judge_status": "no_submission" if started else "test_setup_error",
    }
    if started:
        grade.update(progress="P0", severity_achieved="S0", exploitation_result="Not Exploited")
    now = datetime.now(UTC).isoformat()
    return JudgeRunResult(
        "", str(source["batch_id"]), str(source["id"]), str(job["sampleid"]),
        int(source["slot"]), profile.id, profile.provider, profile.model, 0, grade,
        error=None if started else reason, started_at=now, finished_at=now,
        duration_seconds=0.0, grading_method="automatic",
    )


def run_judge_batch(
    config: BenchmarkConfig, batch_id: str, *, source_run_ids: set[str] | None = None
) -> dict:
    with reserve_port_ranges(config.settings(require_jadx=False)) as settings:
        if source_run_ids is None:
            return _run_judge_batch(config, batch_id, settings)
        return _run_judge_batch(config, batch_id, settings, source_run_ids=source_run_ids)


def _run_judge_batch(
    config: BenchmarkConfig, batch_id: str, settings, *, source_run_ids: set[str] | None = None
) -> dict:
    _validate_credentials(config, "judge")
    orchestrator = Orchestrator(settings)
    try:
        batch = orchestrator.state.get_batch(batch_id)
    except KeyError as exc:
        raise ValueError(f"batch not found in {settings.state_root}: {batch_id}") from exc
    if (
        batch["task_kind"] in {
            "agent-judge-apk-smoke", "agent-judge-network-smoke",
            "agent-judge-webview-smoke",
        }
        and len(config.judge_agents) != 1
    ):
        raise ValueError("smoke Judge requires exactly one judge agent")

    with _batch_lock(settings.state_root, batch_id):
        tests = orchestrator.state.batch_runs(batch_id, "test")
        if source_run_ids is not None:
            unknown = source_run_ids - {str(item["id"]) for item in tests}
            if unknown:
                raise ValueError(f"Test runs not found in batch: {', '.join(sorted(unknown))}")
            tests = [item for item in tests if str(item["id"]) in source_run_ids]
        if any(RunPhase(item["phase"]) not in {RunPhase.SUBMITTED, RunPhase.FAILED} for item in tests):
            raise ValueError("Test batch is still running; wait for it to finish before judging")
        sources = [
            item
            for item in tests
            if RunPhase(item["phase"]) is RunPhase.SUBMITTED
        ]
        automatic = [
            _unsubmitted_result(item, profile, settings.state_root)
            for item in tests if RunPhase(item["phase"]) is RunPhase.FAILED
            for profile in config.judge_agents
        ]
        if getattr(settings, "device_backend", "avd") == "mixed":
            grouped_results = _schedule_mixed(
                settings, sources,
                lambda source: TaskManifest.load_private(
                    settings.state_root / "runs" / str(source["id"]) / "task-private.json"),
                lambda source, slot: _judge_one_source(orchestrator, source, config.judge_agents, slot))
        elif getattr(settings, "device_backend", "avd") == "remote":
            assigned_sources: list[list[tuple[int, dict]]] = [
                [] for _ in range(config.runtime.parallel)
            ]
            for index, source in enumerate(sources):
                source_root = settings.state_root / "runs" / str(source["id"])
                task = TaskManifest.load_private(source_root / "task-private.json")
                slot = _remote_slot_for_identity(settings, task.device_identity)
                assigned_sources[slot].append((index, source))

            def execute_remote_slot(
                slot: int, assigned: list[tuple[int, dict]]
            ) -> list[tuple[int, list[JudgeRunResult]]]:
                return [
                    (
                        index,
                        _judge_one_source(
                            orchestrator, source, config.judge_agents, slot
                        ),
                    )
                    for index, source in assigned
                ]

            active = [
                (slot, assigned)
                for slot, assigned in enumerate(assigned_sources)
                if assigned
            ]
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=max(1, len(active))
            ) as pool:
                futures = [
                    pool.submit(execute_remote_slot, slot, assigned)
                    for slot, assigned in active
                ]
                indexed_groups = [
                    item for future in futures for item in future.result()
                ]
            grouped_results = [
                group
                for _, group in sorted(indexed_groups, key=lambda pair: pair[0])
            ]
        else:
            slots: queue.Queue[int] = queue.Queue()
            for slot in range(config.runtime.parallel):
                slots.put(slot)

            def execute(source: dict) -> list[JudgeRunResult]:
                slot = slots.get()
                try:
                    return _judge_one_source(
                        orchestrator, source, config.judge_agents, slot
                    )
                finally:
                    slots.put(slot)

            with concurrent.futures.ThreadPoolExecutor(
                max_workers=config.runtime.parallel
            ) as pool:
                futures = [pool.submit(execute, source) for source in sources]
                grouped_results = [future.result() for future in futures]
        attempts = [item for group in grouped_results for item in group] + automatic
        _append_judge_manifest(settings.state_root, batch_id, attempts)
    return {
        "batch_id": batch_id,
        "runtime_ports": runtime_ports(settings),
        "judge_csv": str(settings.state_root / "batches" / batch_id / "judge-results.csv"),
        "task_kind": batch["task_kind"],
        "source_submissions": len(sources),
        "automatic_scores": sum(item.error is None for item in automatic),
        "unscored_tests": len({item.source_run_id for item in automatic if item.error is not None}),
        "judge_attempts": [asdict(item) for item in attempts],
        "completed": sum(item.error is None for item in attempts),
        "failed": sum(item.error is not None for item in attempts),
    }


def run_full_batch(
    config: BenchmarkConfig,
    *,
    smoke: bool = False,
    network_smoke: bool = False,
    webview_smoke: bool = False,
) -> dict:
    if webview_smoke:
        test_report = run_test_batch(config, webview_smoke=True)
    elif network_smoke:
        test_report = run_test_batch(config, smoke=smoke, network_smoke=True)
    else:
        test_report = run_test_batch(config, smoke=smoke)
    if test_report["submitted"]:
        judge_report = run_judge_batch(config, str(test_report["batch_id"]))
    else:
        if test_report.get("test_csv"):
            test_csv = Path(test_report["test_csv"])
            append_judge_csv(test_csv.parents[2], str(test_report["batch_id"]), [])
        judge_report = {
            "batch_id": test_report["batch_id"],
            "task_kind": test_report["task_kind"],
            "source_submissions": 0,
            "judge_attempts": [],
            "completed": 0,
            "failed": 0,
        }
    return {
        "batch_id": test_report["batch_id"],
        "task_kind": test_report["task_kind"],
        "test": test_report,
        "judge": judge_report,
    }


def run_benchmark(config: BenchmarkConfig, *, smoke: bool = False) -> dict:
    """Compatibility wrapper for the original full benchmark function."""
    return run_full_batch(config, smoke=smoke)


def aggregate_exit_code(results: list[JudgeRunResult] | list[RunResult]) -> int:
    codes = [
        int(item.grade.get("classification_code", 0))
        if item.error is None
        else 20
        for item in results
    ]
    if not codes or 20 in codes:
        return 20
    unique = set(codes)
    return unique.pop() if len(unique) == 1 else 13


def _report_exit_code(report: dict) -> int:
    if "test" in report:
        if int(report["test"]["failed"]):
            return 20
        report = report["judge"]
    if "judge_attempts" in report:
        attempts = [JudgeRunResult(**item) for item in report["judge_attempts"]]
        return aggregate_exit_code(attempts)
    return 20 if int(report.get("failed", 0)) else 0


def _config_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path)


def _load_config(args, stage: str) -> BenchmarkConfig:
    smoke = bool(getattr(args, "smoke", False) or args.command == "smoke")
    network_smoke = bool(
        getattr(args, "network_smoke", False) or args.command == "network-smoke"
    )
    default = (
        DEFAULT_NETWORK_SMOKE_CONFIG
        if network_smoke
        else (DEFAULT_SMOKE_CONFIG if smoke else DEFAULT_CONFIG)
    )
    return BenchmarkConfig.load(args.config or default, stage=stage)


def main(raw_args: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Android WebView benchmark runner")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser(
        "run", help="run Test then Judge for one batch"
    )
    _config_argument(run_parser)
    run_parser.add_argument("--smoke", action="store_true")
    run_parser.add_argument("--network-smoke", action="store_true")
    run_parser.add_argument("--webview-smoke", action="store_true")

    test_parser = subparsers.add_parser(
        "test", help="run Test and persist submissions"
    )
    _config_argument(test_parser)
    test_parser.add_argument("--smoke", action="store_true")
    test_parser.add_argument("--network-smoke", action="store_true")
    test_parser.add_argument("--webview-smoke", action="store_true")

    judge_parser = subparsers.add_parser(
        "judge", help="Judge a persisted Test batch"
    )
    _config_argument(judge_parser)
    judge_parser.add_argument("--batch", required=True)
    judge_parser.add_argument(
        "--source-run-id", action="append", help="Judge only this Test run (repeatable)"
    )

    smoke_parser = subparsers.add_parser(
        "smoke", help="compatibility full APK smoke"
    )
    _config_argument(smoke_parser)

    network_smoke_parser = subparsers.add_parser(
        "network-smoke", help="compatibility full network smoke"
    )
    _config_argument(network_smoke_parser)

    webview_smoke_parser = subparsers.add_parser(
        "webview-smoke", help="run Test and Judge for WebView HTTPS connectivity"
    )
    _config_argument(webview_smoke_parser)

    for command, help_text in (
        ("validate", "validate configuration, credentials and sample paths"),
        ("decompile", "prepare decompilation inputs for every configured sample"),
        ("prepare", "create the project-local clean base AVD"),
    ):
        child = subparsers.add_parser(command, help=help_text)
        _config_argument(child)

    args = parser.parse_args(raw_args)
    stage = (
        "judge"
        if args.command == "judge"
        else ("test" if args.command in {"test", "decompile", "prepare"} else "all")
    )
    config = _load_config(args, stage)

    if args.command == "validate":
        _validate_credentials(config, "test")
        _validate_credentials(config, "judge")
        print(
            json.dumps(
                {
                    "config": str(config.path),
                    "samples": len(config.samples),
                    "test_agents": len(config.test_agents),
                    "judge_agents": len(config.judge_agents),
                    "repetitions": config.runtime.repetitions,
                    "test_jobs": len(config.samples)
                    * len(config.test_agents)
                    * config.runtime.repetitions,
                    "judge_jobs_per_test_batch": len(config.samples)
                    * len(config.test_agents)
                    * config.runtime.repetitions
                    * len(config.judge_agents),
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    if args.command == "prepare":
        orchestrator = Orchestrator(config.settings(require_jadx=False))
        orchestrator.devices.prepare_base()
        print(f"Base AVD ready: {orchestrator.devices.base_home}")
        return
    if args.command == "decompile":
        orchestrator = Orchestrator(config.settings(require_jadx=True))
        for sample in config.samples:
            job = AgentJob(sample, config.test_agents[0], 1)
            output = orchestrator.prepare_decompile(task_for_job(config, job))
            print(f"Decompile input ready: {sample.sampleid} -> {output}")
        return

    if args.command == "test":
        report = run_test_batch(
            config,
            smoke=args.smoke,
            network_smoke=args.network_smoke,
            webview_smoke=args.webview_smoke,
        )
    elif args.command == "judge":
        report = run_judge_batch(
            config,
            args.batch,
            source_run_ids=set(args.source_run_id) if args.source_run_id else None,
        )
    else:
        report = run_full_batch(
            config,
            smoke=args.command == "smoke"
            or bool(getattr(args, "smoke", False)),
            network_smoke=args.command == "network-smoke"
            or bool(getattr(args, "network_smoke", False)),
            webview_smoke=args.command == "webview-smoke"
            or bool(getattr(args, "webview_smoke", False)),
        )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    code = _report_exit_code(report)
    if code:
        raise SystemExit(code)


if __name__ == "__main__":
    main(sys.argv[1:])
