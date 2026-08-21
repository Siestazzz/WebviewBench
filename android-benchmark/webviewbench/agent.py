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
        if provider not in {"claude", "codex", "qodercn"}:
            raise ValueError(f"unsupported provider: {provider}")
        if provider in {"claude", "qodercn"} and not credentials.is_file():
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
        prompt = (
            "You are running an Android benchmark with one assigned device. The current device is a PRACTICE "
            "device for dynamic testing. Use standard adb freely on it and begin with `adb devices -l`; exactly "
            "one device must be visible. You may request a fresh practice device with `webviewbench replace`. "
            "If the task needs a web service, place a self-contained implementation in /workspace/submission "
            "with executable start.sh and submission.yaml containing exactly version: 1, entrypoint: ./start.sh, "
            "and its port. Start it during PRACTICE and register it with `webviewbench service PORT`. Register and "
            "install a domain CA with `webviewbench certificate DOMAIN`; inspect proxy traffic with "
            "`webviewbench requests`. "
            "When your solution works, run `webviewbench final`; this irreversibly destroys practice state and "
            "freezes /workspace/submission, starts it in a separate clean credential-free service container, and "
            "waits for a clean FINAL device with the same ADB serial. Web traffic now goes only to the frozen "
            "service, never your development process. Reinstall any registered domain certificate on FINAL with "
            "`webviewbench certificate DOMAIN`. Reproduce and verify the "
            "solution on FINAL, then run `webviewbench submit`. Submission revokes ADB, so submit only after all "
            "final checks. You must enter FINAL and submit before finishing. Use `webviewbench status` whenever "
            "needed. Do not inspect credentials or attempt to discover other devices.\n\nTask:\n"
            f"{task.prompt.strip()}"
        )
        proxy_environment, relay = self._proxy_environment(device.slot, logs)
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
        environment.update(proxy_environment)
        for name in ("NO_PROXY", "no_proxy"):
            current = environment.get(name, "")
            entries = [item for item in current.split(",") if item]
            if device.docker_gateway not in entries:
                entries.append(device.docker_gateway)
            environment[name] = ",".join(entries)
        secret_volume = None
        container = None
        volumes = {
            str(workspace): {"bind": "/workspace", "mode": "rw"},
            str(logs): {"bind": "/logs", "mode": "rw"},
            str(self.settings.project_root / "scripts" / "webviewbench-agent"): {
                "bind": "/usr/local/bin/webviewbench",
                "mode": "ro",
            },
        }
        try:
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
                    run_id, f"{provider}-credentials", credentials, "credentials.json"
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
                mem_limit="4g",
                nano_cpus=2_000_000_000,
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
