from __future__ import annotations

import io
import json
import os
import secrets
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import docker
from requests import exceptions as requests_exceptions

from .run_names import resource_id
from .config import Settings
from .models import DeviceRecord, TaskManifest
from .prompts import load_prompt
from .services import submission_network_context


MODEL_MEM_LIMIT = "8g"
MODEL_NANO_CPUS = 4_000_000_000
DOCKER_API_TIMEOUT_SECONDS = 600


class AgentRunner:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.docker = docker.from_env(timeout=DOCKER_API_TIMEOUT_SECONDS)

    def run_model(
        self,
        run_id: str,
        device: DeviceRecord,
        task: TaskManifest,
        provider: str,
        model: str,
        reasoning_effort: str,
        credentials: Path,
        run_token: str,
        control_url: str,
        codex_auth: Path | None = None,
        timeout_seconds: int = 600,
        final_requested: Callable[[], bool] | None = None,
        thinking: str = "",
        thinking_budget: int | None = None,
    ) -> int:
        if provider not in {"claude", "codex", "qodercn", "mini"}:
            raise ValueError(f"unsupported provider: {provider}")
        if provider in {"qodercn", "mini"} and not credentials.is_file():
            raise FileNotFoundError(credentials)
        if provider == "claude" and not self.has_claude_credentials(credentials):
            raise ValueError("Claude-compatible credentials are not configured")
        if provider == "codex" and (codex_auth is None or not codex_auth.is_file()):
            raise FileNotFoundError(codex_auth)
        run_root = self.settings.state_root / "runs" / run_id
        workspace = run_root / "workspace"
        logs = run_root / "logs"
        evidence = run_root / "practice-evidence"
        state = run_root / "test-state"
        workspace.mkdir(parents=True, exist_ok=True)
        self._prepare_submission_workspace(workspace)
        logs.mkdir(parents=True, exist_ok=True)
        evidence.mkdir(parents=True, exist_ok=True)
        state.mkdir(parents=True, exist_ok=True)
        workspace.chmod(0o777)
        logs.chmod(0o777)
        evidence.chmod(0o777)
        state.chmod(0o777)
        self._check_submission_writable(workspace)
        container_name = f"wvb-{provider}-{resource_id(run_id, 10)}"
        prompt = self._agent_prompt(task)
        relay = None
        environment = {
            "ADB_SERVER_SOCKET": f"tcp:{device.docker_gateway}:5037",
            "ANDROID_SERIAL": device.serial,
            "AGENT_PROVIDER": provider,
            "AGENT_MODEL": model,
            "AGENT_REASONING_EFFORT": reasoning_effort,
            "AGENT_THINKING": thinking,
            "AGENT_THINKING_BUDGET": str(thinking_budget) if thinking_budget is not None else "",
            "AGENT_TIMEOUT_SECONDS": str(timeout_seconds),
            "AGENT_PROMPT": prompt,
            "WEBVIEWBENCH_API": control_url,
            "WEBVIEWBENCH_TOKEN": run_token,
            "HOME": "/state/home",
        }
        secret_volume = None
        container = None
        volumes = self._model_volumes(
            workspace, evidence, logs, state, task.analysis_apk, task.decompile_dir,
        )
        volumes[str(self.settings.project_root.parent / "agent-docker" / "entrypoint.sh")] = {
            "bind": "/usr/local/bin/agent-entrypoint", "mode": "ro"
        }
        try:
            proxy_environment, relay = self._proxy_environment(device.slot, logs)
            environment.update(proxy_environment)
            for name in ("NO_PROXY", "no_proxy"):
                current = environment.get(name, "")
                entries = [item for item in current.split(",") if item]
                if device.docker_gateway not in entries:
                    entries.append(device.docker_gateway)
                environment[name] = ",".join(entries)
            if provider == "codex" and codex_auth is not None:
                secret_volume = self._prepare_secret_volume(
                    run_id, "codex-auth", codex_auth, "auth.json"
                )
                volumes[secret_volume.name] = {
                    "bind": "/run/codex-secret",
                    "mode": "ro",
                }
                environment["CODEX_AUTH_FILE"] = "/run/codex-secret/auth.json"
            else:
                secret_volume = self._prepare_provider_secret_volume(
                    run_id, f"{provider}-credentials", provider, credentials
                )
                volumes[secret_volume.name] = {
                    "bind": "/run/secrets",
                    "mode": "ro",
                }
            container = self.docker.containers.create(
                self.settings.test_agent_image,
                name=container_name,
                network="bridge",
                environment=environment,
                volumes=volumes,
                working_dir="/workspace",
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                mem_limit=MODEL_MEM_LIMIT,
                nano_cpus=MODEL_NANO_CPUS,
                pids_limit=256,
                labels={
                    "webviewbench.run_id": run_id,
                    "webviewbench.role": "test-agent",
                    "webviewbench.provider": provider,
                },
            )
            private_network = self.docker.networks.get(device.docker_network)
            private_network.connect(container)
            container.start()
            deadline = time.monotonic() + timeout_seconds + 90
            final_deadline: float | None = None
            forced_handoff = False
            while time.monotonic() < deadline:
                container.reload()
                if container.status not in {"created", "running"}:
                    break
                if final_requested is not None and final_requested():
                    if final_deadline is None:
                        final_deadline = time.monotonic() + 5
                    elif time.monotonic() >= final_deadline:
                        container.kill()
                        forced_handoff = True
                        break
                time.sleep(0.25)
            else:
                container.kill()
            result = container.wait()
            output = container.logs(stdout=True, stderr=True)
            (logs / "agent-console.log").write_bytes(output)
            metadata = {
                "container": container_name,
                "image": self.settings.test_agent_image,
                "provider": provider,
                "model": model,
                "reasoning_effort": reasoning_effort,
                "thinking": thinking,
                "thinking_budget": thinking_budget,
                "timeout_seconds": timeout_seconds,
                "exit_code": result["StatusCode"],
                "forced_final_handoff": forced_handoff,
            }
            (logs / "agent.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
            return int(result["StatusCode"])
        finally:
            if container is not None:
                self._remove_container(container)
            else:
                self._remove_labeled_containers(run_id, "test-agent")
            if relay is not None:
                self._terminate_group(relay.pid)
            if secret_volume is not None:
                self._remove_volume(secret_volume)


    def _model_volumes(
        self,
        workspace: Path,
        evidence: Path,
        logs: Path,
        state: Path,
        analysis_apk: Path | None,
        decompile_dir: Path | None,
    ) -> dict[str, dict[str, str]]:
        volumes = {
            str(workspace): {"bind": "/workspace", "mode": "rw"},
            str(evidence): {"bind": "/evidence", "mode": "rw"},
            str(logs): {"bind": "/logs", "mode": "rw"},
            str(state): {"bind": "/state", "mode": "rw"},
            str(self.settings.project_root / "scripts" / "webviewbench-agent"): {
                "bind": "/usr/local/bin/webviewbench",
                "mode": "ro",
            },
        }
        if analysis_apk is not None:
            volumes[str(analysis_apk)] = {"bind": "/inputs/target.apk", "mode": "ro"}
        if decompile_dir is not None:
            volumes[str(decompile_dir)] = {
                "bind": "/inputs/decompile",
                "mode": "ro",
            }
        return volumes


    @staticmethod
    def _prepare_submission_workspace(workspace: Path) -> None:
        submission = workspace / "submission"
        submission.mkdir(exist_ok=True)
        # Host and container UIDs differ, including on root-squashed mounts.
        # Only prepare mutable PRACTICE files; never modify frozen submissions.
        for path in [submission, *submission.rglob("*")]:
            if path.is_symlink():
                raise ValueError(f"submission workspace contains a symlink: {path}")
            if path.is_dir():
                path.chmod(path.stat().st_mode | 0o777)
            elif path.is_file():
                path.chmod(path.stat().st_mode | 0o666)
            else:
                raise ValueError(f"unsupported submission workspace entry: {path}")

    def _check_submission_writable(self, workspace: Path) -> None:
        # Run with the actual image USER, no credentials/network/model invocation.
        container = self.docker.containers.create(
            self.settings.test_agent_image, entrypoint=["python3", "-c"],
            command=["import tempfile,pathlib; "
                     "d=tempfile.TemporaryDirectory(dir='/workspace/submission'); "
                     "p=pathlib.Path(d.name)/'nested'; p.mkdir(); "
                     "(p/'probe').write_text('ok'); d.cleanup()"],
            network_mode="none", cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            volumes={str(workspace): {"bind": "/workspace", "mode": "rw"}},
            labels={"webviewbench.role": "workspace-preflight"},
        )
        try:
            container.start()
            if container.wait(timeout=30)["StatusCode"] != 0:
                detail = container.logs().decode(errors="replace")[-2000:]
                raise RuntimeError(f"Agent submission directory is not writable: {detail}")
        finally:
            container.remove(force=True)

    def _agent_prompt(self, task: TaskManifest) -> str:
        base = load_prompt(
            self.settings.project_root, "agent-base", timeout_seconds=task.timeout_seconds
        )
        if task.grader == "agent-judge":
            contract_name = "agent-judge"
        elif task.grader == "agent-judge-apk-smoke":
            contract_name = "agent-apk-smoke"
        elif task.grader == "agent-judge-network-smoke":
            contract_name = "agent-network-smoke"
        elif task.grader == "agent-judge-webview-smoke":
            contract_name = "agent-webview-smoke"
        else:
            contract_name = "agent-service"
        contract = load_prompt(self.settings.project_root, contract_name)
        prompt = base + "\n\n" + contract + "\n\nTask:\n" + task.prompt.strip()
        if task.grader == "agent-judge":
            # The final task tells the agent the rubric follows at the end of
            # the prompt; smoke variants keep their own dedicated rubrics.
            rubric = load_prompt(self.settings.project_root, "rubric.en")
            prompt += "\n\n" + rubric.strip()
        return prompt

    def _judge_prompt(self, task: TaskManifest) -> str:
        if task.grader in {
            "agent-judge-smoke", "agent-judge-apk-smoke",
            "agent-judge-network-smoke", "agent-judge-webview-smoke",
        }:
            return load_prompt(self.settings.project_root, "judge-smoke")
        return load_prompt(
            self.settings.project_root, "judge",
            rubric=load_prompt(self.settings.project_root, "rubric.en").strip(),
        )

    def _replay_volumes(self, run_root: Path, source: Path, manifest: dict) -> dict:
        runtime = run_root / "replay-runtime"
        runtime.mkdir(exist_ok=True)
        runtime.chmod(0o755)
        (runtime / "network-ready").unlink(missing_ok=True)
        context_path = source.parent / "submission-context.json"
        context = json.loads(context_path.read_text()) if context_path.is_file() else {}
        (runtime / "config.json").write_text(json.dumps({**submission_network_context(manifest, context), **manifest}))
        (runtime / "config.json").chmod(0o644)
        volumes = {
            str(runtime): {"bind": "/run/webviewbench", "mode": "ro"},
            str(self.settings.project_root / "scripts" / "webviewbench-final"):
                {"bind": "/usr/local/bin/webviewbench", "mode": "ro"},
            str(self.settings.project_root.parent / "agent-docker" / "judge-entrypoint.sh"):
                {"bind": "/usr/local/bin/judge-entrypoint", "mode": "ro"},
        }
        requests_log = run_root / "service" / "requests.jsonl"
        if requests_log.is_file():
            volumes[str(requests_log)] = {"bind": "/run/requests.jsonl", "mode": "ro"}
        return volumes

    def _route_replay(self, run_root: Path, container, route_container: Callable) -> None:
        try:
            route_container(container)
        except Exception as exc:
            (run_root / "evidence" / "platform-error.json").write_text(json.dumps({
                "phase": "network_setup", "error": "route_setup_failed", "detail": str(exc),
            }))
            raise
        self._release_replay(run_root)

    @staticmethod
    def _release_replay(run_root: Path) -> None:
        (run_root / "replay-runtime" / "network-ready").touch(mode=0o644)

    def run_judge(
        self,
        run_id: str,
        device: DeviceRecord,
        task: TaskManifest,
        provider: str,
        model: str,
        reasoning_effort: str,
        credentials: Path | None,
        codex_auth: Path | None,
        timeout_seconds: int,
        route_container: Callable[[object], object],
        submission_manifest: dict,
        attempt: int = 1,
        submission_root: Path | None = None,
        thinking: str = "",
        thinking_budget: int | None = None,
    ) -> dict:
        if provider not in {"claude", "codex", "qodercn"}:
            raise ValueError(f"unsupported judge provider: {provider}")
        run_root = self.settings.state_root / "runs" / run_id
        logs = run_root / "judge-logs"
        evidence = run_root / "evidence"
        judge_output = run_root / "judge-output"
        judge_state = run_root / "judge-state"
        for path in (logs, evidence, judge_output, judge_state):
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o777)
        (judge_output / "verdict.json").unlink(missing_ok=True)
        prompt = self._judge_prompt(task)
        environment = {
            "ADB_SERVER_SOCKET": f"tcp:{device.docker_gateway}:5037",
            "ANDROID_SERIAL": device.serial,
            "AGENT_PROVIDER": provider,
            "AGENT_MODEL": model,
            "AGENT_REASONING_EFFORT": reasoning_effort,
            "AGENT_THINKING": thinking,
            "AGENT_THINKING_BUDGET": str(thinking_budget) if thinking_budget is not None else "",
            "AGENT_TIMEOUT_SECONDS": str(timeout_seconds),
            "AGENT_PROMPT": prompt,
            "WEBVIEWBENCH_REPLAY_DIR": "/run/webviewbench",
            "START_TIMEOUT_SECONDS": str(task.start_timeout_seconds),
            "HOME": "/state/home",
        }
        if task.grader == "agent-judge-network-smoke":
            environment["WVB_LOOPBACK_CHALLENGE"] = secrets.token_urlsafe(24)
        volumes = {
            str(submission_root or (run_root / "submission")): {
                "bind": "/workspace/submission", "mode": "ro"
            },
            str(evidence): {"bind": "/evidence", "mode": "rw"},
            str(logs): {"bind": "/logs", "mode": "rw"},
            str(judge_output): {"bind": "/judge-output", "mode": "rw"},
            str(judge_state): {"bind": "/state", "mode": "rw"},
        }
        volumes[str(self.settings.project_root.parent / "agent-docker" / "entrypoint.sh")] = {
            "bind": "/usr/local/bin/agent-entrypoint", "mode": "ro"
        }
        volumes.update(self._replay_volumes(
            run_root, submission_root or (run_root / "submission"), submission_manifest
        ))
        secret_volume = None
        input_volume = None
        container = None
        relay = None
        container_name = f"wvb-judge-{resource_id(run_id, 8)}-{attempt}"
        full_timeout = task.start_timeout_seconds + timeout_seconds + 90
        try:
            proxy_environment, relay = self._proxy_environment(device.slot, logs)
            environment.update(proxy_environment)
            for name in ("NO_PROXY", "no_proxy"):
                entries = [item for item in environment.get(name, "").split(",") if item]
                if device.docker_gateway not in entries:
                    entries.append(device.docker_gateway)
                environment[name] = ",".join(entries)
            input_volume = self._prepare_directory_volume(
                run_id, f"judge-input-{attempt}", run_root / "judge-input"
            )
            volumes[input_volume.name] = {"bind": "/judge-input", "mode": "ro"}
            if provider == "codex":
                if codex_auth is None or not codex_auth.is_file():
                    raise FileNotFoundError("judge Codex auth is missing")
                secret_volume = self._prepare_secret_volume(
                    run_id, f"judge-codex-{attempt}", codex_auth, "auth.json"
                )
                volumes[secret_volume.name] = {"bind": "/run/codex-secret", "mode": "ro"}
                environment["CODEX_AUTH_FILE"] = "/run/codex-secret/auth.json"
            else:
                if credentials is None:
                    raise FileNotFoundError("judge credentials are missing")
                if provider == "claude" and not self.has_claude_credentials(credentials):
                    raise ValueError("judge Claude-compatible credentials are not configured")
                if provider == "qodercn" and not credentials.is_file():
                    raise FileNotFoundError("judge Qoder credentials are missing")
                secret_volume = self._prepare_provider_secret_volume(
                    run_id, f"judge-{provider}-{attempt}", provider, credentials
                )
                volumes[secret_volume.name] = {"bind": "/run/secrets", "mode": "ro"}
            container = self.docker.containers.create(
                self.settings.judge_image,
                name=container_name,
                command=[],
                network="bridge",
                environment=environment,
                volumes=volumes,
                working_dir="/workspace/submission",
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                mem_limit=MODEL_MEM_LIMIT,
                nano_cpus=MODEL_NANO_CPUS,
                pids_limit=256,
                labels={
                    "webviewbench.run_id": run_id,
                    "webviewbench.role": "judge",
                    "webviewbench.provider": provider,
                },
            )
            self.docker.networks.get(device.docker_network).connect(container)
            started = time.monotonic()
            container.start()
            self._route_replay(run_root, container, route_container)
            deadline = started + full_timeout
            timed_out = False
            while time.monotonic() < deadline:
                container.reload()
                if container.status not in {"created", "running"}:
                    break
                time.sleep(0.5)
            else:
                timed_out = True
                container.kill()
            waited = container.wait()
            exit_code = 124 if timed_out else int(waited["StatusCode"])
            (logs / f"judge-console-{attempt}.log").write_bytes(
                container.logs(stdout=True, stderr=True)
            )
            metadata = {
                "container": container_name,
                "image": self.settings.judge_image,
                "provider": provider,
                "model": model,
                "entrypoint": submission_manifest["entrypoint"],
                "port": submission_manifest.get("port"),
                "exit_code": exit_code,
                "timed_out": timed_out,
                "duration_seconds": round(time.monotonic() - started, 3),
            }
            (logs / f"judge-{attempt}.json").write_text(
                json.dumps(metadata, indent=2), encoding="utf-8"
            )
            return metadata
        finally:
            if container is not None:
                self._remove_container(container)
            else:
                self._remove_labeled_containers(run_id, "judge")
            if relay is not None:
                self._terminate_group(relay.pid)
            if secret_volume is not None:
                self._remove_volume(secret_volume)
            if input_volume is not None:
                self._remove_volume(input_volume)

    def run_file_judge(
        self,
        run_id: str,
        device: DeviceRecord,
        task: TaskManifest,
        route_container: Callable[[object], object],
        grade: Callable[[], object],
        submission_manifest: dict,
        hold_seconds: int = 3600,
    ) -> object:
        """Run start.sh in the Judge image while the trusted file grader inspects FINAL."""
        run_root = self.settings.state_root / "runs" / run_id
        logs = run_root / "judge-logs"
        evidence = run_root / "evidence"
        state = run_root / "judge-state"
        for path in (logs, evidence, state):
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o777)
        replay_volumes = self._replay_volumes(run_root, run_root / "submission", submission_manifest)
        container = self.docker.containers.create(
            self.settings.judge_image,
            name=f"wvb-judge-{resource_id(run_id, 10)}",
            command=[],
            network=device.docker_network,
            environment={
                "ADB_SERVER_SOCKET": f"tcp:{device.docker_gateway}:5037",
                "ANDROID_SERIAL": device.serial,
                "WEBVIEWBENCH_REPLAY_DIR": "/run/webviewbench",
                "START_TIMEOUT_SECONDS": str(task.start_timeout_seconds),
                "RUN_JUDGE": "0",
                "JUDGE_HOLD_SECONDS": str(hold_seconds),
                "HOME": "/state/home",
            },
            volumes={
                **replay_volumes,
                str(run_root / "submission"): {
                    "bind": "/workspace/submission", "mode": "ro"
                },
                str(evidence): {"bind": "/evidence", "mode": "rw"},
                str(logs): {"bind": "/logs", "mode": "rw"},
                str(state): {"bind": "/state", "mode": "rw"},
            },
            working_dir="/workspace/submission",
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            mem_limit=MODEL_MEM_LIMIT,
            nano_cpus=MODEL_NANO_CPUS,
            pids_limit=256,
            labels={
                "webviewbench.run_id": run_id,
                "webviewbench.role": "judge",
            },
        )
        started = time.monotonic()
        try:
            container.start()
            self._route_replay(run_root, container, route_container)
            marker = evidence / "execution.json"
            deadline = started + task.start_timeout_seconds + 20
            while time.monotonic() < deadline and not marker.is_file():
                container.reload()
                if container.status not in {"created", "running"}:
                    raise RuntimeError("Judge container exited before recording start.sh")
                time.sleep(0.25)
            if not marker.is_file():
                raise RuntimeError("Judge container did not record start.sh execution")
            return grade()
        finally:
            (logs / "judge-console.log").write_bytes(
                container.logs(stdout=True, stderr=True)
            )
            container.remove(force=True)

    def _prepare_directory_volume(
        self, run_id: str, kind: str, source: Path
    ):
        volume = self.docker.volumes.create(
            name=f"wvb-{kind}-{resource_id(run_id, 12)}",
            labels={"webviewbench.run_id": run_id, "webviewbench.role": "secret"},
        )
        initializer = None
        try:
            initializer = self.docker.containers.create(
                "debian:latest",
                command=["sleep", "30"],
                network_disabled=True,
                volumes={volume.name: {"bind": "/secret", "mode": "rw"}},
                labels={"webviewbench.run_id": run_id, "webviewbench.role": "secret-init"},
            )
            initializer.start()
            archive = io.BytesIO()
            with tarfile.open(fileobj=archive, mode="w") as tar:
                for path in sorted(source.iterdir()):
                    if not path.is_file() or path.is_symlink():
                        raise ValueError("judge input must contain only regular files")
                    data = path.read_bytes()
                    info = tarfile.TarInfo(path.name)
                    info.size = len(data)
                    info.mode = 0o400
                    info.uid = 10001
                    info.gid = 10001
                    tar.addfile(info, io.BytesIO(data))
            if not initializer.put_archive("/secret", archive.getvalue()):
                raise RuntimeError("Docker rejected judge input archive")
            return volume
        except Exception:
            if initializer is not None:
                self._remove_container(initializer)
                initializer = None
            else:
                self._remove_labeled_containers(run_id, "secret-init", volume.name)
            self._remove_volume(volume)
            raise
        finally:
            if initializer is not None:
                self._remove_container(initializer)

    def _prepare_secret_volume(
        self, run_id: str, kind: str, source: Path, target_name: str
    ):
        return self._prepare_secret_bytes_volume(
            run_id, kind, source.read_bytes(), target_name
        )

    def _prepare_provider_secret_volume(
        self, run_id: str, kind: str, provider: str, source: Path
    ):
        payload: dict[str, object]
        if provider == "qodercn":
            raw = json.loads(source.read_text(encoding="utf-8"))
            payload = {"version": raw.get("version", 1), "qodercn": raw["qodercn"]}
        elif provider == "mini":
            raw = json.loads(source.read_text(encoding="utf-8"))
            config = raw.get("mini")
            if not isinstance(config, dict) or not isinstance(config.get("api_key"), str) or not config["api_key"].strip():
                raise ValueError("mini credentials require api_key")
            payload = {"version": 1, "mini": {k: config[k] for k in ("api_key", "base_url") if k in config}}
        elif provider == "claude":
            raw = (
                json.loads(source.read_text(encoding="utf-8"))
                if source.is_file()
                else {}
            )
            config = raw.get("claude", raw.get("deepseek"))
            if not isinstance(config, dict) or not config.get("api_key"):
                token = os.environ.get("ANTHROPIC_AUTH_TOKEN")
                base_url = os.environ.get("ANTHROPIC_BASE_URL")
                if not token or not base_url:
                    raise ValueError("Claude-compatible credentials are not configured")
                config = {"api_key": token, "base_url": base_url}
            payload = {"version": 1, "claude": config}
        else:
            raise ValueError(f"provider credential bundle is unsupported: {provider}")
        return self._prepare_secret_bytes_volume(
            run_id,
            kind,
            json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            "credentials.json",
        )

    def _prepare_secret_bytes_volume(
        self, run_id: str, kind: str, secret_bytes: bytes, target_name: str
    ):
        volume = self.docker.volumes.create(
            name=f"wvb-{kind}-{resource_id(run_id, 12)}",
            labels={"webviewbench.run_id": run_id, "webviewbench.role": "secret"},
        )
        initializer = None
        try:
            initializer = self.docker.containers.create(
                "debian:latest",
                command=["sleep", "30"],
                network_disabled=True,
                volumes={volume.name: {"bind": "/secret", "mode": "rw"}},
                labels={"webviewbench.run_id": run_id, "webviewbench.role": "secret-init"},
            )
            initializer.start()
            archive = io.BytesIO()
            with tarfile.open(fileobj=archive, mode="w") as tar:
                info = tarfile.TarInfo(target_name)
                info.size = len(secret_bytes)
                info.mode = 0o600
                info.uid = 10001
                info.gid = 10001
                tar.addfile(info, io.BytesIO(secret_bytes))
            if not initializer.put_archive("/secret", archive.getvalue()):
                raise RuntimeError(f"Docker rejected {kind} secret archive")
            return volume
        except Exception:
            if initializer is not None:
                self._remove_container(initializer)
                initializer = None
            else:
                self._remove_labeled_containers(run_id, "secret-init", volume.name)
            self._remove_volume(volume)
            raise
        finally:
            if initializer is not None:
                self._remove_container(initializer)

    @staticmethod
    def _remove_container(container: object) -> None:
        try:
            container.remove(force=True)
        except (
            docker.errors.NotFound,
            docker.errors.APIError,
            requests_exceptions.Timeout,
        ):
            pass

    def _remove_labeled_containers(
        self,
        run_id: str,
        role: str,
        volume_name: str | None = None,
    ) -> None:
        filters = {
            "label": [
                f"webviewbench.run_id={run_id}",
                f"webviewbench.role={role}",
            ]
        }
        client = getattr(self, "docker", None)
        if client is None:
            return
        try:
            containers = client.containers.list(all=True, filters=filters)
        except (docker.errors.APIError, requests_exceptions.Timeout):
            return
        for candidate in containers:
            if volume_name is not None:
                try:
                    candidate.reload()
                    mounts = candidate.attrs.get("Mounts", [])
                except (docker.errors.APIError, requests_exceptions.Timeout):
                    continue
                if not any(mount.get("Name") == volume_name for mount in mounts):
                    continue
            self._remove_container(candidate)

    @staticmethod
    def _remove_volume(volume: object) -> None:
        try:
            volume.remove(force=True)
        except (
            docker.errors.NotFound,
            docker.errors.APIError,
            requests_exceptions.Timeout,
        ):
            pass

    @staticmethod
    def has_claude_credentials(source: Path) -> bool:
        if source.is_file():
            try:
                raw = json.loads(source.read_text(encoding="utf-8"))
                config = raw.get("claude", raw.get("deepseek"))
                if isinstance(config, dict) and isinstance(config.get("api_key"), str):
                    return bool(config["api_key"].strip())
            except (OSError, json.JSONDecodeError, AttributeError):
                pass
        return bool(
            os.environ.get("ANTHROPIC_AUTH_TOKEN")
            and os.environ.get("ANTHROPIC_BASE_URL")
        )

    def _proxy_environment(
        self, slot: int, logs: Path
    ) -> tuple[dict[str, str], subprocess.Popen[bytes] | None]:
        source = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        if not source:
            return {}, None
        parsed = urlsplit(source if "://" in source else f"http://{source}")
        if not parsed.hostname or not parsed.port:
            raise ValueError("HTTPS_PROXY must include a hostname and port")
        proxy_names = (
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "http_proxy",
            "https_proxy",
            "all_proxy",
            "no_proxy",
        )
        if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            return ({name: os.environ[name] for name in proxy_names if os.environ.get(name)}, None)
        bridge = self.docker.networks.get("bridge")
        bridge.reload()
        configs = bridge.attrs.get("IPAM", {}).get("Config", [])
        gateway = next((item.get("Gateway") for item in configs if item.get("Gateway")), None)
        if not gateway:
            raise RuntimeError("Docker bridge gateway not found")
        # The model relay uses the shared Docker bridge across independent
        # batches. Let the listener reserve a port, then publish it atomically.
        ready_file = logs / "proxy-relay.port"
        ready_file.unlink(missing_ok=True)
        relay_port = 0
        relay_log = (logs / "proxy-relay.log").open("wb")
        relay = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).with_name("tcp_relay.py")),
                "--listen-host",
                str(gateway),
                "--listen-port",
                str(relay_port),
                "--ready-file",
                str(ready_file),
                "--target-host",
                str(parsed.hostname),
                "--target-port",
                str(parsed.port),
            ],
            stdout=relay_log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        relay_log.close()
        deadline = time.monotonic() + 5
        while not ready_file.is_file() and relay.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if not ready_file.is_file() or relay.poll() is not None:
            if relay.poll() is None:
                relay.terminate()
                relay.wait(timeout=5)
            raise RuntimeError(f"proxy relay failed to become ready on {gateway}")
        relay_port = int(ready_file.read_text())
        rewritten = f"{parsed.scheme or 'http'}://{gateway}:{relay_port}"
        result = {name: rewritten for name in proxy_names if name.lower() != "no_proxy"}
        for name in ("NO_PROXY", "no_proxy"):
            if os.environ.get(name):
                result[name] = os.environ[name]
        return result, relay

    @staticmethod
    def _terminate_group(pid: int) -> None:
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        try:
            os.killpg(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
