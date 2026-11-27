from __future__ import annotations

import json
import math
import secrets
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from .run_names import new_run_id, resource_id
from .agent import AgentRunner
from .certificates import CertificateManager
from .config import Settings
from .decompile import DecompileManager
from .device import DeviceError, HostEmulatorBackend
from .remote_device import RemoteDevicePoolBackend
from .mixed_device import MixedDeviceBackend, MixedCertificateManager
from .remote_certificates import RemoteCertificateManager
from .grader import FileGrader
from .judge import AgentJudgeGrader, JudgeVerdictError, JudgeTimeoutError
from .models import ALLOWED_TRANSITIONS, DeviceRecord, RunPhase, TaskManifest
from .state import StateStore
from .services import RunServiceManager


class Orchestrator:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.state = StateStore(settings.database)
        self.devices = (MixedDeviceBackend(settings) if settings.device_backend == "mixed" else
                        RemoteDevicePoolBackend(settings) if settings.device_backend == "remote" else
                        HostEmulatorBackend(settings))
        self.agents = AgentRunner(settings)
        self.decompiler = DecompileManager(settings)
        self.certificates = CertificateManager(
            settings.state_root, self.devices, settings.service_proxy_port_base
        )
        if settings.device_backend == "remote":
            self.certificates = RemoteCertificateManager(
                settings.state_root, self.devices, settings.service_proxy_port_base,
                settings.remote_device.ca_dir)
        if settings.device_backend == "mixed":
            self.certificates = MixedCertificateManager(
                settings.state_root, self.devices, settings.service_proxy_port_base,
                settings.remote_device.ca_dir)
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
        self,
        task: TaskManifest,
        slot: int,
        job_snapshot: dict | None = None,
        *,
        run_kind: str = "test",
        batch_id: str | None = None,
        source_run_id: str | None = None,
        profile_id: str | None = None,
        attempt: int | None = None,
    ) -> tuple[str, str]:
        if not 0 <= slot < self.settings.max_concurrency:
            raise ValueError(f"slot must be in [0, {self.settings.max_concurrency})")
        snapshot = job_snapshot or {}
        profile = snapshot.get("judge_agent" if run_kind == "judge" else "test_agent")
        if profile is None and profile_id:
            profile = {"id": profile_id}
        run_id = new_run_id(run_kind, profile, task.id)
        token = secrets.token_urlsafe(32)
        run_root = self.settings.state_root / "runs" / run_id
        run_root.mkdir(parents=True)
        (run_root / "task.json").write_text(
            json.dumps(task.public_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
        )
        (run_root / "task-private.json").write_text(
            json.dumps(task.private_dict(), indent=2, ensure_ascii=False), encoding="utf-8"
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
            run_kind=run_kind,
            batch_id=batch_id,
            source_run_id=source_run_id,
            profile_id=profile_id,
            attempt=attempt,
        )
        return run_id, token

    def create_judge_run(
        self,
        source_run_id: str,
        task: TaskManifest,
        slot: int,
        profile_snapshot: dict,
    ) -> tuple[str, int]:
        source = self.state.get_run(source_run_id)
        if source.get("run_kind") != "test" or RunPhase(source["phase"]) is not RunPhase.SUBMITTED:
            raise ValueError("Judge source must be a SUBMITTED Test run")
        profile_id = str(profile_snapshot["id"])
        attempt = self.state.next_attempt(source_run_id, profile_id)
        snapshot = {
            "batch_id": source["batch_id"],
            "source_run_id": source_run_id,
            "judge_agent": profile_snapshot,
            "attempt": attempt,
            "task_kind": task.grader,
        }
        run_id, _ = self.create_run(
            task,
            slot,
            snapshot,
            run_kind="judge",
            batch_id=source["batch_id"],
            source_run_id=source_run_id,
            profile_id=profile_id,
            attempt=attempt,
        )
        return run_id, attempt

    def start_practice(self, run_id: str, task: TaskManifest) -> DeviceRecord:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.QUEUED:
                raise ValueError("run is not queued")
            slot = int(run["slot"])
            proxy_started = False
            if task.device_backend == "remote":
                # A physical phone must never point adb reverse at a port that
                # is not listening yet. This also makes proxy readiness
                # checkable during allocation.
                self.services.start_proxy(
                    run_id,
                    slot,
                    use_upstream=getattr(task, "network_route", "direct") == "upstream",
                )
                proxy_started = True
            try:
                device = self._allocate_device(run_id, slot, task)
            except Exception:
                if proxy_started:
                    self.services.cleanup(run_id)
                raise
            self.state.set_device(run_id, device.asdict())
            self.state.transition(run_id, RunPhase.PRACTICE)
            try:
                if not proxy_started:
                    self.services.start_proxy(
                        run_id,
                        slot,
                        use_upstream=getattr(task, "network_route", "direct") == "upstream",
                    )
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

    def finish_test(self, run_id: str) -> dict:
        """Turn transient FINAL into a durable submission and release PRACTICE."""
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.FINAL:
                raise ValueError("only a FINAL Test run can be submitted")
            self.services.freeze_submission_context(run_id)
            # Submission acceptance is durable independently of device cleanup.
            # A quarantined phone remains unavailable, but its frozen work must
            # not be reclassified as an Agent that never submitted.
            device = self._device_from_run(run) if run["device"] else None
            self.state.transition(run_id, RunPhase.SUBMITTED)
            self._cleanup_after_grade(run_id, device)
            return self.state.get_run(run_id)

    def validate_submission(self, run_id: str) -> dict:
        with self._run_lock(run_id):
            if RunPhase(self.state.get_run(run_id)["phase"]) is not RunPhase.PRACTICE:
                raise ValueError("validation is only allowed in PRACTICE")
            return self.services.validate_submission(run_id)

    def clear_practice_network(self, run_id: str, kind: str) -> dict:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.PRACTICE:
                raise ValueError("network changes are only allowed in PRACTICE")
            if kind == "service":
                return self.services.clear_practice_service(run_id, self._device_from_run(run))
            if kind == "loopback":
                return self.services.clear_practice_loopback(run_id, self._device_from_run(run))
            raise ValueError("unknown network registration")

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
            result = self.services.register_practice_backend(run_id, device.docker_network, port)
            self.services.route_direct_domains(run_id, device, port)
            return result

    def register_practice_loopback(
        self, run_id: str, device_port: int, service_port: int
    ) -> dict:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            if RunPhase(run["phase"]) is not RunPhase.PRACTICE:
                raise ValueError("practice loopback registration is only allowed in PRACTICE")
            device = self._device_from_run(run)
            return self.services.register_practice_loopback(
                run_id,
                device,
                device.docker_network,
                device_port,
                service_port,
            )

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
        thinking: str = "",
        thinking_budget: int | None = None,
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
            thinking=thinking,
            thinking_budget=thinking_budget,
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
        judge_thinking: str = "",
        judge_thinking_budget: int | None = None,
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
                if manifest.get("device_loopback_port") is not None:
                    self.certificates.register_loopback_and_install(run_id, device)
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
                            route_container=lambda container: self._route_submission_container(
                                run_id, device, container, manifest, "final-judge"
                            ),
                            submission_manifest=manifest,
                            attempt=attempt,
                            thinking=judge_thinking,
                            thinking_budget=judge_thinking_budget,
                        )
                        try:
                            start_execution = self._read_start_execution(evidence)
                            result = self._finalize_judge_result(execution,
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
                        route_container=lambda container: self._route_submission_container(
                            run_id, device, container, manifest, "final-judge"
                        ),
                        grade=grade_file,
                        submission_manifest=manifest,
                    )
                self.state.transition(run_id, RunPhase.COMPLETED)
                return result.asdict()
            except Exception as exc:
                self.state.transition(run_id, RunPhase.FAILED, error=str(exc))
                raise
            finally:
                self._cleanup_after_grade(run_id, device)

    def grade_submission(
        self,
        judge_run_id: str,
        source_run_id: str,
        task: TaskManifest,
        *,
        judge_provider: str,
        judge_model: str,
        judge_reasoning_effort: str,
        judge_thinking: str = "",
        judge_thinking_budget: int | None = None,
        judge_timeout: int,
        credentials: Path | None,
        codex_auth: Path | None,
    ) -> dict:
        """Grade one frozen Test submission in an independent Judge run."""
        with self._run_lock(judge_run_id):
            judge_run = self.state.get_run(judge_run_id)
            source = self.state.get_run(source_run_id)
            if judge_run.get("run_kind") != "judge" or RunPhase(judge_run["phase"]) is not RunPhase.QUEUED:
                raise ValueError("Judge run must be QUEUED")
            if RunPhase(source["phase"]) is not RunPhase.SUBMITTED:
                raise ValueError("source Test run is not SUBMITTED")
            judge_root = self.settings.state_root / "runs" / judge_run_id
            source_root = self.settings.state_root / "runs" / source_run_id
            device = None
            try:
                context_path = source_root / "submission-context.json"
                try:
                    context = json.loads(context_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise ValueError(
                        "source submission context is missing or invalid"
                    ) from exc
                manifest = self.services._validate_submission(
                    source_root / "submission"
                )
                self.services.validate_network_context(manifest, context)
                proxy_started = False
                if task.device_backend == "remote":
                    self.services.start_proxy(
                        judge_run_id,
                        int(judge_run["slot"]),
                        use_upstream=getattr(task, "network_route", "direct") == "upstream",
                    )
                    proxy_started = True
                device = self._allocate_device(
                    judge_run_id, int(judge_run["slot"]), task
                )
                self.state.set_device(judge_run_id, device.asdict())
                if not proxy_started:
                    self.services.start_proxy(
                        judge_run_id,
                        int(judge_run["slot"]),
                        use_upstream=getattr(task, "network_route", "direct") == "upstream",
                    )
                for domain in context.get("domains", []):
                    self.services.register_domain(judge_run_id, device, str(domain))
                if manifest.get("device_loopback_port") is not None:
                    # Installing the CA may reboot FINAL; do it before start.sh.
                    self.certificates.register_loopback_and_install(judge_run_id, device)
                self.state.transition(judge_run_id, RunPhase.GRADING)
                evidence = judge_root / "evidence"
                evidence.mkdir(parents=True, exist_ok=True)
                evidence.chmod(0o777)
                self.devices.adb(device, "shell", "logcat", "-c")
                self.agent_judge.prepare_judge_input(
                    judge_root,
                    task,
                    self._rubric_for(task),
                    source_run_root=source_root,
                )
                verdict_path = judge_root / "judge-output" / "verdict.json"
                execution = self.agents.run_judge(
                    judge_run_id,
                    device,
                    task,
                    judge_provider,
                    judge_model,
                    judge_reasoning_effort,
                    credentials,
                    codex_auth,
                    judge_timeout,
                    route_container=lambda container: self._route_submission_container(
                        judge_run_id, device, container, manifest, "final-judge"
                    ),
                    submission_manifest=manifest,
                    attempt=int(judge_run.get("attempt") or 1),
                    submission_root=source_root / "submission",
                    thinking=judge_thinking,
                    thinking_budget=judge_thinking_budget,
                )
                start_execution = self._read_start_execution(evidence)
                result = self._finalize_judge_result(execution,
                    judge_run_id,
                    task,
                    verdict_path,
                    start_execution,
                    judge_provider,
                    judge_model,
                    judge_root / "result.json",
                )
                result.judge.update(
                    {
                        "exit_code": execution["exit_code"],
                        "source_run_id": source_run_id,
                        "attempt": judge_run.get("attempt"),
                    }
                )
                (judge_root / "result.json").write_text(
                    json.dumps(result.asdict(), indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )
                self.state.transition(judge_run_id, RunPhase.COMPLETED)
                return result.asdict()
            except Exception as exc:
                current = RunPhase(self.state.get_run(judge_run_id)["phase"])
                if RunPhase.FAILED in ALLOWED_TRANSITIONS[current]:
                    self.state.transition(judge_run_id, RunPhase.FAILED, error=str(exc))
                raise
            finally:
                self._cleanup_after_grade(judge_run_id, device)

    def _finalize_judge_result(self, execution: dict, *args):
        try:
            return self.agent_judge.finalize(*args)
        except JudgeVerdictError as exc:
            if execution.get("timed_out") or execution.get("exit_code") == 124:
                raise JudgeTimeoutError("Judge timed out without a valid verdict; attack score unavailable") from exc
            raise

    def _cleanup_after_grade(
        self, run_id: str, device: DeviceRecord | None
    ) -> None:
        """Release grading resources without replacing the grading outcome."""
        errors: list[dict[str, str]] = []
        device_released = device is None
        if device is not None:
            try:
                self.devices.destroy(device)
                device_released = True
            except Exception as exc:
                errors.append({"stage": "device", "error": str(exc)})
            if device_released:
                try:
                    self.state.set_device(run_id, None)
                except Exception as exc:
                    errors.append({"stage": "state", "error": str(exc)})
        if device_released:
            try:
                self.services.cleanup(run_id)
            except Exception as exc:
                errors.append({"stage": "services", "error": str(exc)})
        else:
            errors.append({
                "stage": "services",
                "error": "cleanup skipped until device reverse mappings are removed",
            })
        if device is not None:
            try:
                self.devices.remove_network(device.docker_network)
            except Exception as exc:
                errors.append({"stage": "network", "error": str(exc)})
        if errors:
            try:
                self.state.add_event(run_id, "cleanup.warning", {"errors": errors})
            except Exception:
                # Cleanup reporting must not replace an already persisted verdict.
                pass

    def fail_and_cleanup(self, run_id: str, error: str) -> None:
        with self._run_lock(run_id):
            run = self.state.get_run(run_id)
            cleanup_errors = []
            device_released = not bool(run["device"])
            if run["device"]:
                device = self._device_from_run(run)
                try:
                    self.devices.destroy(device)
                except Exception as exc:
                    cleanup_errors.append(str(exc))
                else:
                    device_released = True
                    self.state.set_device(run_id, None)
            if device_released:
                try:
                    self.services.cleanup(run_id)
                except Exception as exc:
                    cleanup_errors.append(str(exc))
            else:
                cleanup_errors.append(
                    "service cleanup skipped until device reverse mappings are removed"
                )
            try:
                self.devices.remove_network(f"wvb-{resource_id(run_id, 12)}")
            except Exception as exc:
                cleanup_errors.append(str(exc))
            phase = RunPhase(run["phase"])
            if RunPhase.FAILED in ALLOWED_TRANSITIONS[phase]:
                detail = error
                if cleanup_errors:
                    detail += "; cleanup failed: " + "; ".join(cleanup_errors)
                self.state.transition(run_id, RunPhase.FAILED, error=detail)

    def _allocate_device(
        self,
        run_id: str,
        slot: int,
        task: TaskManifest,
    ) -> DeviceRecord:
        if getattr(getattr(self, "settings", None), "device_backend", "avd") not in {"mixed", getattr(task, "device_backend", "avd")}:
            raise DeviceError("task snapshot backend differs from configured device backend")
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
        if task.grader == "agent-judge-webview-smoke":
            return self.settings.project_root / "prompts" / "webview-smoke-rubric.md"
        if task.grader == "agent-judge-network-smoke":
            return self.settings.project_root / "prompts" / "network-smoke-rubric.md"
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
        loopback = self.services.loopback(run_id)
        return {
            "id": run["id"],
            "task_id": run["task_id"],
            "phase": run["phase"],
            "remaining_seconds": self._remaining_seconds(run["deadline"]),
            "device_ready": bool(run["device"] and run["device"].get("ready")),
            "device_generation": run["device"].get("generation") if run["device"] else None,
            "registered_domains": self.certificates.registry(run_id).get("domains", []),
            "capabilities": {
                "loopback": {
                    "device_port_min": self.settings.device_loopback_port_min,
                    "device_port_max": self.settings.device_loopback_port_max,
                }
            },
            "loopback": (
                {
                    "device_port": loopback["device_port"],
                    "service_port": loopback["service_port"],
                    "ready": True,
                }
                if loopback
                else None
            ),
        }

    def _route_submission_container(
        self,
        run_id: str,
        device: DeviceRecord,
        container,
        manifest: dict,
        mode: str,
    ) -> dict | None:
        backend = self.services.route_container(
            run_id,
            container,
            device.docker_network,
            manifest.get("port"),
            mode,
        )
        self.services.route_direct_domains(run_id, device, manifest.get("port"))
        device_port = manifest.get("device_loopback_port")
        service_port = manifest.get("port")
        if device_port is not None and service_port is not None:
            self.services.route_loopback_container(
                run_id,
                device,
                container,
                device.docker_network,
                int(device_port),
                int(service_port),
                mode,
            )
        return backend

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
