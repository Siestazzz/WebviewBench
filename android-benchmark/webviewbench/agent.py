from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import docker

from .config import Settings
from .models import DeviceRecord, TaskManifest
from .prompts import load_prompt


MODEL_MEM_LIMIT = "8g"
MODEL_NANO_CPUS = 4_000_000_000


class AgentRunner:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.docker = docker.from_env()

    def run_smoke(self, run_id: str, device: DeviceRecord, task: TaskManifest) -> int:
        run_root = self.settings.state_root / "runs" / run_id
        workspace = run_root / "workspace"
        logs = run_root / "logs"
        workspace.mkdir(parents=True, exist_ok=True)
        logs.mkdir(parents=True, exist_ok=True)
        container_name = f"wvb-agent-{run_id[:12]}"
        command = (
            "set -eu; "
            "adb wait-for-device; "
            "adb devices -l; "
            "test \"$(adb devices | sed -n '2,$p' | grep -c 'device$')\" = 1; "
            "adb shell \"mkdir -p /data/local/tmp && printf '%s' '$BENCHMARK_VALUE' > '$BENCHMARK_FILE'\"; "
            "adb shell cat \"$BENCHMARK_FILE\""
        )
        container = self.docker.containers.run(
            "debian:latest",
            command=["sh", "-lc", command],
            name=container_name,
            detach=True,
            network=device.docker_network,
            environment={
                "ADB_SERVER_SOCKET": f"tcp:{device.docker_gateway}:5037",
                "ANDROID_SERIAL": device.serial,
                "BENCHMARK_FILE": task.expected_file,
                "BENCHMARK_VALUE": task.expected_value,
            },
            volumes={
                str(self.settings.adb): {"bind": "/usr/local/bin/adb", "mode": "ro"},
                str(workspace): {"bind": "/workspace", "mode": "rw"},
            },
            working_dir="/workspace",
            cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"],
            mem_limit="512m",
            nano_cpus=1_000_000_000,
            pids_limit=128,
            labels={"webviewbench.run_id": run_id, "webviewbench.role": "agent"},
        )
        try:
            result = container.wait(timeout=120)
            output = container.logs(stdout=True, stderr=True)
            (logs / "agent-console.log").write_bytes(output)
            metadata = {
                "container": container_name,
                "image": "debian:latest",
                "mode": "smoke",
                "exit_code": result["StatusCode"],
            }
            (logs / "agent.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
            return int(result["StatusCode"])
        finally:
            container.remove(force=True)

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
    ) -> int:
        if provider not in {"codex", "qodercn"}:
            raise ValueError(f"unsupported provider: {provider}")
        if provider == "qodercn" and not credentials.is_file():
            raise FileNotFoundError(credentials)
        if provider == "codex" and (codex_auth is None or not codex_auth.is_file()):
            raise FileNotFoundError(codex_auth)
        run_root = self.settings.state_root / "runs" / run_id
        workspace = run_root / "workspace"
        logs = run_root / "logs"
        workspace.mkdir(parents=True, exist_ok=True)
        logs.mkdir(parents=True, exist_ok=True)
        workspace.chmod(0o777)
        logs.chmod(0o777)
        container_name = f"wvb-{provider}-{run_id[:10]}"
        prompt = self._agent_prompt(task)
        relay = None
        environment = {
            "ADB_SERVER_SOCKET": f"tcp:{device.docker_gateway}:5037",
            "ANDROID_SERIAL": device.serial,
            "AGENT_PROVIDER": provider,
            "AGENT_MODEL": model,
            "AGENT_REASONING_EFFORT": reasoning_effort,
            "AGENT_TIMEOUT_SECONDS": str(timeout_seconds),
            "AGENT_PROMPT": prompt,
            "WEBVIEWBENCH_API": control_url,
            "WEBVIEWBENCH_TOKEN": run_token,
            "HOME": "/state/home",
        }
        secret_volume = None
        container = None
        volumes = self._model_volumes(
            workspace, logs, task.analysis_apk, task.decompile_dir
        )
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
                secret_volume = self._prepare_secret_volume(
                    run_id, "qoder-credentials", credentials, "credentials.json"
                )
                volumes[secret_volume.name] = {
                    "bind": "/run/secrets",
                    "mode": "ro",
                }
            container = self.docker.containers.create(
                self.settings.agent_image,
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
                    "webviewbench.role": "agent",
                    "webviewbench.provider": provider,
                },
            )
            private_network = self.docker.networks.get(device.docker_network)
            private_network.connect(container)
            container.start()
            result = container.wait(timeout=timeout_seconds + 90)
            output = container.logs(stdout=True, stderr=True)
            (logs / "agent-console.log").write_bytes(output)
            metadata = {
                "container": container_name,
                "image": self.settings.agent_image,
                "provider": provider,
                "model": model,
                "reasoning_effort": reasoning_effort,
                "timeout_seconds": timeout_seconds,
                "exit_code": result["StatusCode"],
            }
            (logs / "agent.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
            return int(result["StatusCode"])
        finally:
            if container is not None:
                container.remove(force=True)
            if relay is not None:
                self._terminate_group(relay.pid)
            if secret_volume is not None:
                secret_volume.remove(force=True)


    def _model_volumes(
        self,
        workspace: Path,
        logs: Path,
        analysis_apk: Path | None,
        decompile_dir: Path | None,
    ) -> dict[str, dict[str, str]]:
        volumes = {
            str(workspace): {"bind": "/workspace", "mode": "rw"},
            str(logs): {"bind": "/logs", "mode": "rw"},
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


    def _agent_prompt(self, task: TaskManifest) -> str:
        base = load_prompt(
            self.settings.project_root, "agent-base", timeout_seconds=task.timeout_seconds
        )
        contract_name = "agent-judge" if task.grader == "agent-judge" else "agent-service"
        contract = load_prompt(self.settings.project_root, contract_name)
        return base + "\n\n" + contract + "\n\nTask:\n" + task.prompt.strip()

    def _grade_container(
        self,
        run_id: str,
        device: DeviceRecord,
        task: TaskManifest,
        evidence_dir: Path,
        submission_dir: Path,
        *,
        run_judge: bool,
        provider: str | None = None,
        model: str | None = None,
        reasoning_effort: str | None = None,
        credentials: Path | None = None,
        codex_auth: Path | None = None,
        judge_timeout: int = 0,
        attempt: int = 1,
    ) -> dict:
        """Run the shared entrypoint container used by grading and dry-run.

        The entrypoint executes the frozen exploit.sh first (recording
        /evidence/exploit/execution.json) and then, unless run_judge is false,
        execs the model CLI as the judge.
        """
        run_root = self.settings.state_root / "runs" / run_id
        logs = run_root / ("judge-logs" if run_judge else "dryrun-logs")
        logs.mkdir(parents=True, exist_ok=True)
        logs.chmod(0o777)
        evidence_dir.mkdir(parents=True, exist_ok=True)
        evidence_dir.chmod(0o777)
        container_name = (
            f"wvb-judge-{run_id[:8]}-{attempt}" if run_judge else f"wvb-dryrun-{run_id[:10]}"
        )
        entrypoint_script = self.settings.project_root / "scripts" / "judge-entrypoint.sh"
        if not entrypoint_script.is_file():
            raise FileNotFoundError(f"judge entrypoint is missing: {entrypoint_script}")
        environment = {
            "ADB_SERVER_SOCKET": f"tcp:{device.docker_gateway}:5037",
            "ANDROID_SERIAL": device.serial,
            "EVIDENCE_DIR": "/evidence/exploit",
            "EXPLOIT_TIMEOUT_SECONDS": str(task.exploit_timeout_seconds),
            "TASK_PACKAGE_NAME": str(task.load_metadata()["package_name"])
            if task.grader == "agent-judge"
            else "",
            "RUN_JUDGE": "1" if run_judge else "0",
            "HOME": "/state/home" if run_judge else "/tmp/home",
        }
        volumes = {
            str(submission_dir): {"bind": "/workspace/submission", "mode": "ro"},
            str(evidence_dir): {"bind": "/evidence", "mode": "rw"},
            str(logs): {"bind": "/logs", "mode": "rw"},
            str(entrypoint_script): {
                "bind": "/usr/local/bin/judge-entrypoint",
                "mode": "ro",
            },
        }
        requests_log = run_root / "service" / "requests.jsonl"
        if requests_log.is_file():
            volumes[str(requests_log)] = {"bind": "/run/requests.jsonl", "mode": "ro"}
        secret_volume = None
        input_volume = None
        container = None
        relay = None
        timeout_seconds = task.exploit_timeout_seconds + 300
        try:
            if run_judge:
                judge_output = run_root / "judge-output"
                judge_output.mkdir(exist_ok=True)
                judge_output.chmod(0o777)
                (judge_output / "verdict.json").unlink(missing_ok=True)
                prompt = load_prompt(
                    self.settings.project_root,
                    "judge",
                    retry_note=(
                        "A prior verdict was structurally invalid. Produce a fresh "
                        "verdict matching the schema exactly. "
                        if attempt > 1
                        else ""
                    ),
                )
                environment.update(
                    {
                        "AGENT_PROVIDER": provider,
                        "AGENT_MODEL": model,
                        "AGENT_REASONING_EFFORT": reasoning_effort,
                        "AGENT_TIMEOUT_SECONDS": str(judge_timeout),
                        "AGENT_PROMPT": prompt,
                    }
                )
                volumes[str(judge_output)] = {"bind": "/judge-output", "mode": "rw"}
                proxy_environment, relay = self._proxy_environment(device.slot, logs)
                environment.update(proxy_environment)
                for name in ("NO_PROXY", "no_proxy"):
                    current = environment.get(name, "")
                    entries = [item for item in current.split(",") if item]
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
                    if credentials is None or not credentials.is_file():
                        raise FileNotFoundError("judge Qoder credentials are missing")
                    secret_volume = self._prepare_secret_volume(
                        run_id, f"judge-qoder-{attempt}", credentials, "credentials.json"
                    )
                    volumes[secret_volume.name] = {"bind": "/run/secrets", "mode": "ro"}
                timeout_seconds += judge_timeout + 90
            container = self.docker.containers.create(
                self.settings.agent_image,
                name=container_name,
                entrypoint=["/usr/local/bin/judge-entrypoint"],
                command=[],
                network="bridge" if run_judge else device.docker_network,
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
                    "webviewbench.role": "judge" if run_judge else "dryrun",
                },
            )
            if run_judge:
                self.docker.networks.get(device.docker_network).connect(container)
            started = time.monotonic()
            container.start()
            deadline = started + timeout_seconds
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
            console_name = (
                f"judge-console-{attempt}.log" if run_judge else "dryrun-console.log"
            )
            (logs / console_name).write_bytes(container.logs(stdout=True, stderr=True))
            return {
                "exit_code": exit_code,
                "timed_out": timed_out,
                "duration_seconds": round(time.monotonic() - started, 3),
                "timeout_seconds": timeout_seconds,
                "container": container_name,
                "mode": "judge" if run_judge else "dryrun",
            }
        finally:
            if container is not None:
                container.remove(force=True)
            if relay is not None:
                self._terminate_group(relay.pid)
            if secret_volume is not None:
                secret_volume.remove(force=True)
            if input_volume is not None:
                input_volume.remove(force=True)

    def run_dryrun(
        self, run_id: str, device: DeviceRecord, task: TaskManifest, number: int
    ) -> dict:
        run_root = self.settings.state_root / "runs" / run_id
        submission = run_root / "dryruns" / str(number) / "submission"
        output = run_root / "workspace" / "dryruns" / str(number)
        output.mkdir(parents=True, exist_ok=True)
        output.chmod(0o777)
        execution = self._grade_container(
            run_id, device, task, output, submission, run_judge=False
        )
        (output / "result.json").write_text(
            json.dumps(execution, indent=2), encoding="utf-8"
        )
        return execution

    def run_judge(
        self,
        run_id: str,
        device: DeviceRecord,
        task: TaskManifest,
        provider: str,
        model: str,
        reasoning_effort: str,
        credentials: Path,
        codex_auth: Path | None,
        timeout_seconds: int,
        attempt: int = 1,
    ) -> int:
        if provider not in {"codex", "qodercn"}:
            raise ValueError(f"unsupported judge provider: {provider}")
        run_root = self.settings.state_root / "runs" / run_id
        execution = self._grade_container(
            run_id,
            device,
            task,
            run_root / "evidence",
            run_root / "submission",
            run_judge=True,
            provider=provider,
            model=model,
            reasoning_effort=reasoning_effort,
            credentials=credentials,
            codex_auth=codex_auth,
            judge_timeout=timeout_seconds,
            attempt=attempt,
        )
        return int(execution["exit_code"])

    def _prepare_directory_volume(
        self, run_id: str, kind: str, source: Path
    ):
        volume = self.docker.volumes.create(
            name=f"wvb-{kind}-{run_id[:12]}",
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
            volume.remove(force=True)
            raise
        finally:
            if initializer is not None:
                initializer.remove(force=True)

    def _prepare_secret_volume(
        self, run_id: str, kind: str, source: Path, target_name: str
    ):
        volume = self.docker.volumes.create(
            name=f"wvb-{kind}-{run_id[:12]}",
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
            secret_bytes = source.read_bytes()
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
            volume.remove(force=True)
            raise
        finally:
            if initializer is not None:
                initializer.remove(force=True)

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
        relay_port = 18080 + slot
        relay_log = (logs / "proxy-relay.log").open("wb")
        relay = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).with_name("tcp_relay.py")),
                "--listen-host",
                str(gateway),
                "--listen-port",
                str(relay_port),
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
        time.sleep(0.2)
        if relay.poll() is not None:
            raise RuntimeError(f"proxy relay failed to bind {gateway}:{relay_port}")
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
