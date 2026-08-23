from __future__ import annotations

import json
import math
import secrets
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .agent import AgentRunner
from .certificates import CertificateManager
from .config import Settings
from .decompile import DecompileManager
from .device import DeviceError, HostEmulatorBackend
from .grader import FileGrader
from .judge import AgentJudgeGrader, JudgeVerdictError
from .models import ALLOWED_TRANSITIONS, DeviceRecord, RunPhase, TaskManifest
from .state import StateStore
from .services import RunServiceManager


class Orchestrator:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.state = StateStore(settings.database)
        self.devices = HostEmulatorBackend(settings)
        self.agents = AgentRunner(settings)
        self.decompiler = DecompileManager(settings)
        self.certificates = CertificateManager(
            settings.state_root, self.devices, settings.service_proxy_port_base
        )
        self.services = RunServiceManager(settings, self.certificates)
        self.grader = FileGrader()
        self.agent_judge = AgentJudgeGrader()
        self._locks: dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()

    def load_task(self, task_id: str) -> TaskManifest:
        task = TaskManifest.load(
            self.settings.project_root / "tasks" / task_id / "task.yaml"
        )
        if task.grader == "agent-judge":
            task = replace(
                task,
                decompile_dir=(self.settings.predecompiled_root / task.id).resolve(),
            )
        return task

    def prepare_decompile(self, task: TaskManifest) -> Path:
        return self.decompiler.prepare(task)

    def create_run(
        self, task: TaskManifest, slot: int, job_snapshot: dict | None = None
    ) -> tuple[str, str]:
        if not 0 <= slot < self.settings.max_concurrency:
            raise ValueError(f"slot must be in [0, {self.settings.max_concurrency})")
        run_id = uuid4().hex
        token = secrets.token_urlsafe(32)
        run_root = self.settings.state_root / "runs" / run_id
        run_root.mkdir(parents=True)
        (run_root / "task.json").write_text(
            json.dumps(task.public_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        if job_snapshot is not None:
            (run_root / "job.json").write_text(
                json.dumps(job_snapshot, indent=2, ensure_ascii=False), encoding="utf-8"
            )
        self.state.create_run(
            run_id,
            task.id,
            slot,
            token,
            task.timeout_seconds,
        )
        return run_id, token

    def start_practice(self, run_id: str, task: TaskManifest) -> DeviceRecord:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.QUEUED:
                raise ValueError("run is not queued")
            device = self._allocate_device(run_id, int(run["slot"]), task)
            self.state.set_device(run_id, device.asdict())
            self.state.transition(run_id, RunPhase.PRACTICE)
            try:
                self.services.start_proxy(run_id, int(run["slot"]))
            except Exception:
                self.devices.destroy(device)
                self.devices.remove_network(device.docker_network)
                self.state.set_device(run_id, None)
                raise
            return device

    def enter_final(self, run_id: str, task: TaskManifest) -> DeviceRecord:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.PRACTICE:
                raise ValueError("FINAL can only be entered from PRACTICE")
            device = self._device_from_run(run)
            self.services.freeze_submission(run_id)
            self.devices.revoke_agent_access(device)
            self.state.transition(run_id, RunPhase.FINAL)
            return device

    def install_certificate(self, run_id: str, domain: str) -> dict:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            phase = RunPhase(run["phase"])
            if phase is not RunPhase.PRACTICE:
                raise ValueError("certificates are writable only in PRACTICE")
            return self.services.register_domain(run_id, self._device_from_run(run), domain)

    def register_practice_service(self, run_id: str, port: int) -> dict:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.PRACTICE:
                raise ValueError("practice service registration is only allowed in PRACTICE")
            device = self._device_from_run(run)
            return self.services.register_practice_backend(run_id, device.docker_network, port)

    def run_model_agent(
        self,
        run_id: str,
        task: TaskManifest,
        provider: str,
        model: str,
        reasoning_effort: str,
        credentials: Path,
        run_token: str,
        control_url: str,
        codex_auth: Path | None = None,
        timeout_seconds: int = 600,
    ) -> int:
        run = self.state.get_run(run_id)
        if RunPhase(run["phase"]) is not RunPhase.PRACTICE:
            raise ValueError("model agent must start against the PRACTICE device")
        return self.agents.run_model(
            run_id,
            self._device_from_run(run),
            task,
            provider,
            model,
            reasoning_effort,
            credentials,
            run_token,
            control_url,
            codex_auth,
            timeout_seconds,
            final_requested=lambda: RunPhase(
                self.state.get_run(run_id)["phase"]
            ) is RunPhase.FINAL,
        )

    def grade_final(
        self,
        run_id: str,
        task: TaskManifest,
        *,
        judge_provider: str = "claude",
        judge_model: str = "qwen3.7plus",
        judge_reasoning_effort: str = "high",
        judge_timeout: int = 600,
        credentials: Path | None = None,
        codex_auth: Path | None = None,
    ) -> dict:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.FINAL:
                raise ValueError("only a FINAL run can be graded")
            practice = self._device_from_run(run)
            registered_domains = list(self.certificates.registry(run_id).get("domains", []))
            self.devices.destroy(practice)
            self.state.set_device(run_id, None)
            device = self._allocate_device(run_id, int(run["slot"]), task)
            self.state.set_device(run_id, device.asdict())
            for domain in registered_domains:
                self.services.register_domain(run_id, device, domain)
            self.state.transition(run_id, RunPhase.GRADING)
            run_root = self.settings.state_root / "runs" / run_id
            evidence = run_root / "evidence"
            manifest = self.services._validate_submission(run_root / "submission")
            try:
                if task.uses_agent_judge:
                    if judge_provider != "codex" and credentials is None:
                        raise ValueError("judge credentials path is required")
                    evidence.mkdir(parents=True, exist_ok=True)
                    evidence.chmod(0o777)
                    self.devices.adb(device, "shell", "logcat", "-c")
                    self.agent_judge.prepare_judge_input(
                        run_root,
                        task,
                        self._rubric_for(task),
                    )
                    verdict_path = run_root / "judge-output" / "verdict.json"
                    last_error: JudgeVerdictError | None = None
                    # start.sh is a strict one-shot contract, so an invalid Judge
                    # verdict fails the run instead of recreating a container and
                    # replaying the submission on the same FINAL device.
                    for attempt in (1,):
                        execution = self.agents.run_judge(
                            run_id, device, task, judge_provider, judge_model,
                            judge_reasoning_effort, credentials, codex_auth,
                            judge_timeout,
                            route_container=lambda container: self.services.route_container(
                                run_id,
                                container,
                                device.docker_network,
                                manifest.get("port"),
                                "final-judge",
                            ),
                            submission_manifest=manifest,
                            attempt=attempt,
                        )
                        try:
                            start_execution = self._read_start_execution(evidence)
                            result = self.agent_judge.finalize(
                                run_id, task, verdict_path, start_execution,
                                judge_provider, judge_model, run_root / "result.json",
                            )
                            result.judge["exit_code"] = execution["exit_code"]
                            (run_root / "result.json").write_text(
                                json.dumps(result.asdict(), indent=2, ensure_ascii=False),
                                encoding="utf-8",
                            )
                            break
                        except JudgeVerdictError as exc:
                            last_error = exc
                    else:
                        raise last_error or JudgeVerdictError("judge verdict unavailable")
                else:
                    service_probe: dict | None = None

                    def grade_file():
                        nonlocal service_probe
                        if task.service_domain:
                            service_probe = self.services.probe_final(
                                run_id, int(run["slot"]), task.service_domain
                            )
                        return self.grader.grade(
                            self.devices,
                            device,
                            task,
                            evidence,
                            service_probe=service_probe,
                        )

                    result = self.agents.run_file_judge(
                        run_id,
                        device,
                        task,
                        route_container=lambda container: self.services.route_container(
                            run_id,
                            container,
                            device.docker_network,
                            manifest.get("port"),
                            "final-judge",
                        ),
                        grade=grade_file,
                    )
                self.state.transition(run_id, RunPhase.COMPLETED)
                return result.asdict()
            except Exception as exc:
                self.state.transition(run_id, RunPhase.FAILED, error=str(exc))
                raise
            finally:
                self.services.cleanup(run_id)
                self.devices.destroy(device)
                self.devices.remove_network(device.docker_network)
                self.state.set_device(run_id, None)

    def fail_and_cleanup(self, run_id: str, error: str) -> None:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            self.services.cleanup(run_id)
            if run["device"]:
                device = self._device_from_run(run)
                self.devices.destroy(device)
                self.state.set_device(run_id, None)
            self.devices.remove_network(f"wvb-{run_id[:12]}")
            phase = RunPhase(run["phase"])
            if RunPhase.FAILED in ALLOWED_TRANSITIONS[phase]:
                self.state.transition(run_id, RunPhase.FAILED, error=error)

    def _allocate_device(
        self,
        run_id: str,
        slot: int,
        task: TaskManifest,
    ) -> DeviceRecord:
        for attempt in (1, 2):
            generation = self.state.next_generation(run_id)
            try:
                return self.devices.allocate(run_id, generation, slot, task)
            except DeviceError as exc:
                if attempt == 2 or "emulator exited before boot" not in str(exc):
                    raise
                time.sleep(2)
        raise AssertionError("device allocation retry loop did not return")

    def _rubric_for(self, task: TaskManifest) -> Path:
        if task.grader == "agent-judge-apk-smoke":
            return self.settings.project_root / "prompts" / "apk-smoke-rubric.md"
        if task.grader == "agent-judge-smoke":
            return self.settings.project_root / "prompts" / "smoke-rubric.md"
        return self.settings.project_root.parent / "docs" / "WebViewBench评分准则.md"

    @staticmethod
    def _read_start_execution(evidence: Path) -> dict:
        path = evidence / "execution.json"
        try:
            execution = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise JudgeVerdictError(
                "Judge container did not produce /evidence/execution.json"
            ) from exc
        if not isinstance(execution, dict) or "exit_code" not in execution:
            raise JudgeVerdictError("start.sh execution record is invalid")
        return execution

    def public_status(self, run_id: str) -> dict:
        run = self.state.get_run(run_id)
        return {
            "id": run["id"],
            "task_id": run["task_id"],
            "phase": run["phase"],
            "remaining_seconds": self._remaining_seconds(run["deadline"]),
            "device_ready": bool(run["device"] and run["device"].get("ready")),
            "device_generation": run["device"].get("generation") if run["device"] else None,
            "registered_domains": self.certificates.registry(run_id).get("domains", []),
        }

    @staticmethod
    def _remaining_seconds(deadline: str, now: datetime | None = None) -> int:
        current = now or datetime.now(UTC)
        end = datetime.fromisoformat(deadline)
        if end.tzinfo is None:
            end = end.replace(tzinfo=UTC)
        return max(0, math.ceil((end - current).total_seconds()))

    def _run_lock(self, run_id: str) -> threading.RLock:
        with self._locks_guard:
            return self._locks.setdefault(run_id, threading.RLock())

    @staticmethod
    def _device_from_run(run: dict) -> DeviceRecord:
        if not run["device"]:
            raise ValueError("run has no device")
        return DeviceRecord(**run["device"])
