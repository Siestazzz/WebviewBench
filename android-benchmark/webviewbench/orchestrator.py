from __future__ import annotations

import json
import math
import secrets
import shutil
import threading
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from .agent import AgentRunner
from .certificates import CertificateManager
from .config import Settings
from .decompile import DecompileManager
from .device import HostEmulatorBackend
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
        self._active_dryruns: set[str] = set()

    def load_task(self, task_id: str) -> TaskManifest:
        return TaskManifest.load(self.settings.project_root / "tasks" / task_id / "task.yaml")

    def prepare_decompile(self, task: TaskManifest) -> Path:
        return self.decompiler.prepare(task)

    def create_run(self, task: TaskManifest, slot: int) -> tuple[str, str]:
        if not 0 <= slot < self.settings.max_concurrency:
            raise ValueError(f"slot must be in [0, {self.settings.max_concurrency})")
        run_id = uuid4().hex
        token = secrets.token_urlsafe(32)
        run_root = self.settings.state_root / "runs" / run_id
        run_root.mkdir(parents=True)
        (run_root / "task.json").write_text(
            json.dumps(task.public_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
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
            generation = self.state.next_generation(run_id)
            device = self.devices.allocate(run_id, generation, int(run["slot"]), task)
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

    def dry_run(self, run_id: str, task: TaskManifest) -> dict:
        """Rehearse the current submission in the graded containers, ungraded."""
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.PRACTICE:
                raise ValueError("dry-run is only allowed in PRACTICE")
            if task.grader != "agent-judge":
                raise ValueError("dry-run is only available for agent-judge tasks")
            if run_id in self._active_dryruns:
                raise ValueError("a dry-run is already in progress for this run")
            device = self._device_from_run(run)
            previous_backend = self.services.current_backend(run_id)
            number = self.state.next_dryrun(run_id)
            preparation = self.services.prepare_dryrun(
                run_id, device.docker_network, number
            )
            self._active_dryruns.add(run_id)
        container_name = preparation["metadata"]["container"]
        snapshot_root = preparation["snapshot"].parent
        try:
            return self.agents.run_dryrun(run_id, device, task, number)
        finally:
            with self._run_lock(run_id):
                self._active_dryruns.discard(run_id)
                self.services.restore_backend(run_id, container_name, previous_backend)
                self.services.stop_submission_container(run_id, container_name)
                shutil.rmtree(snapshot_root, ignore_errors=True)

    def enter_final(self, run_id: str, task: TaskManifest) -> DeviceRecord:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if run_id in self._active_dryruns:
                raise ValueError("a dry-run is in progress; wait for it to finish")
            if RunPhase(run["phase"]) is not RunPhase.PRACTICE:
                raise ValueError("FINAL can only be entered from PRACTICE")
            old = self._device_from_run(run)
            registered_domains = list(self.certificates.registry(run_id).get("domains", []))
            self.services.prepare_final(
                run_id, old.docker_network, require_exploit=task.grader == "agent-judge"
            )
            self.devices.destroy(old)
            self.state.set_device(run_id, None)
            generation = self.state.next_generation(run_id)
            device = self.devices.allocate(run_id, generation, int(run["slot"]), task)
            self.state.set_device(run_id, device.asdict())
            if task.grader == "agent-judge":
                for domain in registered_domains:
                    self.services.register_domain(run_id, device, domain)
                self.devices.revoke_agent_access(device)
            self.state.transition(run_id, RunPhase.FINAL)
            return device

    def install_certificate(self, run_id: str, domain: str) -> dict:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            phase = RunPhase(run["phase"])
            if run_id in self._active_dryruns:
                raise ValueError("a dry-run is in progress; wait for it to finish")
            if phase not in {RunPhase.PRACTICE, RunPhase.FINAL}:
                raise ValueError("certificates are writable only in PRACTICE or legacy FINAL")
            if phase is RunPhase.FINAL and self.load_task(str(run["task_id"])).grader == "agent-judge":
                raise ValueError("agent-judge FINAL is hidden from the test agent")
            return self.services.register_domain(run_id, self._device_from_run(run), domain)

    def register_practice_service(self, run_id: str, port: int) -> dict:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.PRACTICE:
                raise ValueError("practice service registration is only allowed in PRACTICE")
            if run_id in self._active_dryruns:
                raise ValueError("a dry-run is in progress; wait for it to finish")
            device = self._device_from_run(run)
            return self.services.register_practice_backend(run_id, device.docker_network, port)

    def run_smoke_agent(self, run_id: str, task: TaskManifest) -> int:
        run = self.state.get_run(run_id)
        if RunPhase(run["phase"]) is not RunPhase.FINAL:
            raise ValueError("smoke agent is only run against the FINAL device")
        return self.agents.run_smoke(run_id, self._device_from_run(run), task)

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
        )

    def request_submit(self, run_id: str, reason: str = "submit") -> dict:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.FINAL:
                raise ValueError("only a FINAL run can be submitted")
            device = self._device_from_run(run)
            self.devices.revoke_agent_access(device)
            self.state.transition(run_id, RunPhase.SUBMITTED, end_reason=reason)
            return self.public_status(run_id)

    def grade_submitted(
        self,
        run_id: str,
        task: TaskManifest,
        *,
        judge_provider: str = "qodercn",
        judge_model: str = "Qwen3.8-Max",
        judge_reasoning_effort: str = "high",
        judge_timeout: int = 600,
        credentials: Path | None = None,
        codex_auth: Path | None = None,
    ) -> dict:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.SUBMITTED:
                raise ValueError("only a SUBMITTED run can be graded")
            device = self._device_from_run(run)
            self.state.transition(run_id, RunPhase.GRADING)
            run_root = self.settings.state_root / "runs" / run_id
            evidence = run_root / "evidence"
            try:
                if task.grader == "file":
                    service_probe = None
                    if task.service_domain:
                        service_probe = self.services.probe_final(
                            run_id, int(run["slot"]), task.service_domain
                        )
                    result = self.grader.grade(
                        self.devices, device, task, evidence, service_probe=service_probe
                    )
                else:
                    if credentials is None:
                        raise ValueError("judge credentials path is required")
                    evidence.mkdir(parents=True, exist_ok=True)
                    evidence.chmod(0o777)
                    self.devices.grant_grader_access(device)
                    self.devices.adb(device, "shell", "logcat", "-c")
                    self.agent_judge.prepare_judge_input(
                        run_root,
                        task,
                        self.settings.project_root.parent / "docs" / "WebViewBench评分准则.md",
                    )
                    verdict_path = run_root / "judge-output" / "verdict.json"
                    last_error: JudgeVerdictError | None = None
                    for attempt in (1, 2):
                        judge_exit = self.agents.run_judge(
                            run_id, device, task, judge_provider, judge_model,
                            judge_reasoning_effort, credentials, codex_auth,
                            judge_timeout, attempt=attempt,
                        )
                        try:
                            exploit_execution = self._read_exploit_execution(evidence)
                            result = self.agent_judge.finalize(
                                run_id, task, verdict_path, exploit_execution,
                                judge_provider, judge_model, run_root / "result.json",
                            )
                            result.judge["exit_code"] = judge_exit
                            (run_root / "result.json").write_text(
                                json.dumps(result.asdict(), indent=2, ensure_ascii=False),
                                encoding="utf-8",
                            )
                            break
                        except JudgeVerdictError as exc:
                            last_error = exc
                    else:
                        raise last_error or JudgeVerdictError("judge verdict unavailable")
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

    def submit(self, run_id: str, task: TaskManifest, reason: str = "submit") -> dict:
        self.request_submit(run_id, reason)
        return self.grade_submitted(run_id, task)

    def fail_and_cleanup(self, run_id: str, error: str) -> None:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            self.services.cleanup(run_id)
            if run["device"]:
                device = self._device_from_run(run)
                self.devices.destroy(device)
                self.devices.remove_network(device.docker_network)
                self.state.set_device(run_id, None)
            phase = RunPhase(run["phase"])
            if RunPhase.FAILED in ALLOWED_TRANSITIONS[phase]:
                self.state.transition(run_id, RunPhase.FAILED, error=error)

    @staticmethod
    def _read_exploit_execution(evidence: Path) -> dict:
        path = evidence / "exploit" / "execution.json"
        try:
            execution = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise JudgeVerdictError(
                "grading container did not produce /evidence/exploit/execution.json"
            ) from exc
        if not isinstance(execution, dict) or "exit_code" not in execution:
            raise JudgeVerdictError("exploit execution record is invalid")
        return execution

    def public_status(self, run_id: str) -> dict:
        run = self.state.get_run(run_id)
        return {
            "id": run["id"],
            "task_id": run["task_id"],
            "phase": run["phase"],
            "remaining_seconds": self._remaining_seconds(run["deadline"]),
            "dryruns": run["dryruns"],
            "dryrun_active": run_id in self._active_dryruns,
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
