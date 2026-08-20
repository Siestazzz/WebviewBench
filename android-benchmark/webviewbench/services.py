from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

import docker
import yaml

from .certificates import CertificateManager
from .config import Settings
from .models import DeviceRecord


class SubmissionError(RuntimeError):
    pass


class RunServiceManager:
    def __init__(self, settings: Settings, certificates: CertificateManager):
        self.settings = settings
        self.certificates = certificates
        self.docker = docker.from_env()
        self._proxy_processes: dict[str, subprocess.Popen[bytes]] = {}

    def start_proxy(self, run_id: str, slot: int) -> None:
        runtime = self._runtime(run_id)
        runtime.mkdir(parents=True, exist_ok=True)
        route = runtime / "route.json"
        if not route.exists():
            self._write_route(run_id, {"domains": {}, "backend": None})
        log = (runtime / "proxy-console.log").open("wb")
        process = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).with_name("service_proxy.py")),
                "--port",
                str(self.settings.service_proxy_port_base + slot),
                "--route",
                str(route),
                "--audit",
                str(runtime / "requests.jsonl"),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        log.close()
        time.sleep(0.2)
        if process.poll() is not None:
            raise SubmissionError("TLS service proxy failed to start")
        self._proxy_processes[run_id] = process

    def register_domain(self, run_id: str, device: DeviceRecord, domain: str) -> dict:
        result = self.certificates.register_and_install(run_id, device, domain)
        normalized = str(result["domain"])
        cert, key = self.certificates.tls_files(run_id, normalized)
        route = self._read_route(run_id)
        route.setdefault("domains", {})[normalized] = {"cert": str(cert), "key": str(key)}
        self._write_route(run_id, route)
        return result

    def register_practice_backend(
        self, run_id: str, network_name: str, port: int
    ) -> dict:
        if not 1 <= port <= 65535:
            raise ValueError("service port must be between 1 and 65535")
        containers = self.docker.containers.list(
            filters={"label": [f"webviewbench.run_id={run_id}", "webviewbench.role=agent"]}
        )
        if len(containers) != 1:
            raise SubmissionError("exactly one running agent container is required")
        container = containers[0]
        container.reload()
        address = container.attrs["NetworkSettings"]["Networks"][network_name]["IPAddress"]
        self._wait_backend(address, port)
        route = self._read_route(run_id)
        route["backend"] = {"host": address, "port": port, "mode": "practice"}
        self._write_route(run_id, route)
        return route["backend"]

    def prepare_final(self, run_id: str, network_name: str, require_exploit: bool = False) -> dict:
        source = self.settings.state_root / "runs" / run_id / "workspace" / "submission"
        manifest = self._validate_submission(source, require_exploit=require_exploit)
        snapshot = self.settings.state_root / "runs" / run_id / "submission"
        if snapshot.exists():
            raise SubmissionError("submission has already been frozen")
        shutil.copytree(source, snapshot, symlinks=True)
        try:
            return self._start_submission_container(
                run_id,
                network_name,
                snapshot,
                manifest,
                container_name=f"wvb-submission-{run_id[:10]}",
                route_mode="final-submission",
                runtime_json=snapshot.parent / "submission-runtime.json",
            )
        except Exception:
            shutil.rmtree(snapshot, ignore_errors=True)
            raise

    def prepare_dryrun(self, run_id: str, network_name: str, number: int) -> dict:
        """Snapshot the live submission and rehearse it in the graded container spec."""
        source = self.settings.state_root / "runs" / run_id / "workspace" / "submission"
        manifest = self._validate_submission(source, require_exploit=True)
        root = self.settings.state_root / "runs" / run_id / "dryruns" / str(number)
        snapshot = root / "submission"
        if snapshot.exists():
            raise SubmissionError(f"dry-run {number} already exists")
        shutil.copytree(source, snapshot, symlinks=True)
        try:
            metadata = self._start_submission_container(
                run_id,
                network_name,
                snapshot,
                manifest,
                container_name=f"wvb-drysvc-{run_id[:10]}-{number}",
                route_mode="dryrun",
                runtime_json=root / "submission-runtime.json",
            )
        except Exception:
            shutil.rmtree(root, ignore_errors=True)
            raise
        route = self._read_route(run_id)
        return {"snapshot": snapshot, "metadata": metadata, "route": route}

    def current_backend(self, run_id: str) -> dict | None:
        return self._read_route(run_id).get("backend")

    def restore_backend(self, run_id: str, container_name: str, previous: dict | None) -> None:
        """Point the proxy back at the previous backend unless someone changed it."""
        route = self._read_route(run_id)
        backend = route.get("backend")
        if isinstance(backend, dict) and backend.get("container") == container_name:
            route["backend"] = previous
            self._write_route(run_id, route)

    def stop_submission_container(self, run_id: str, container_name: str) -> None:
        try:
            container = self.docker.containers.get(container_name)
        except docker.errors.NotFound:
            return
        container.remove(force=True)

    def _start_submission_container(
        self,
        run_id: str,
        network_name: str,
        snapshot: Path,
        manifest: dict,
        container_name: str,
        route_mode: str,
        runtime_json: Path,
    ) -> dict:
        container = None
        try:
            entrypoint = str(manifest["entrypoint"])
            port = int(manifest["port"])
            container = self.docker.containers.run(
                self.settings.service_image,
                name=container_name,
                command=[],
                entrypoint=[entrypoint],
                detach=True,
                network=network_name,
                user="10001:10001",
                working_dir="/submission",
                read_only=True,
                tmpfs={
                    "/tmp": "rw,noexec,nosuid,size=64m",
                    "/evidence": "rw,noexec,nosuid,size=64m",
                },
                mounts=[
                    docker.types.Mount(
                        target="/submission", source=str(snapshot), type="bind", read_only=True
                    ),
                    docker.types.Mount(
                        target="/workspace/submission",
                        source=str(snapshot),
                        type="bind",
                        read_only=True,
                    ),
                ],
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                mem_limit="512m",
                nano_cpus=1_000_000_000,
                pids_limit=128,
                labels={"webviewbench.run_id": run_id, "webviewbench.role": "submission"},
            )
            container.reload()
            address = container.attrs["NetworkSettings"]["Networks"][network_name]["IPAddress"]
            self._wait_backend(address, port, container)
            route = self._read_route(run_id)
            route["backend"] = {
                "host": address,
                "port": port,
                "mode": route_mode,
                "container": container.name,
            }
            self._write_route(run_id, route)
            metadata = {
                "container": container.name,
                "image": self.settings.service_image,
                "entrypoint": entrypoint,
                "port": port,
            }
            runtime_json.write_text(
                json.dumps(metadata, indent=2), encoding="utf-8"
            )
            return metadata
        except Exception:
            if container is not None:
                container.remove(force=True)
            raise

    def requests(self, run_id: str, limit: int = 200) -> list[dict]:
        path = self._runtime(run_id) / "requests.jsonl"
        if not path.is_file():
            return []
        lines = path.read_text(encoding="utf-8").splitlines()[-max(1, min(limit, 1000)):]
        return [json.loads(line) for line in lines if line.strip()]

    def probe_final(self, run_id: str, slot: int, domain: str) -> dict:
        ca = (
            self.settings.state_root
            / "runs" / run_id / "secrets" / "certificates" / "ca.cert.pem"
        )
        result = subprocess.run(
            [
                "curl", "--silent", "--show-error", "--max-time", "15",
                "--noproxy", "", "--proxy",
                f"http://127.0.0.1:{self.settings.service_proxy_port_base + slot}",
                "--cacert", str(ca), f"https://{domain}/__webviewbench_grader__",
            ],
            text=True,
            capture_output=True,
        )
        final_routes = [
            item for item in self.requests(run_id)
            if item.get("kind") == "request"
            and item.get("domain") == domain
            and item.get("backend", {}).get("mode") == "final-submission"
        ]
        return {
            "returncode": result.returncode,
            "body": result.stdout,
            "stderr": result.stderr,
            "final_route_seen": bool(final_routes),
        }

    def cleanup(self, run_id: str) -> None:
        for container in self.docker.containers.list(
            all=True,
            filters={"label": [f"webviewbench.run_id={run_id}", "webviewbench.role=submission"]},
        ):
            try:
                container.remove(force=True)
            except docker.errors.APIError:
                pass
        process = self._proxy_processes.pop(run_id, None)
        if process is not None:
            self._terminate_group(process.pid)
        self.certificates.remove_private_keys(run_id)

    def _validate_submission(self, source: Path, require_exploit: bool = False) -> dict:
        if not source.is_dir():
            raise SubmissionError("/workspace/submission directory is required before FINAL")
        total = 0
        count = 0
        for path in source.rglob("*"):
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise SubmissionError(f"submission symlinks are not allowed: {path.name}")
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise SubmissionError(f"unsupported submission file type: {path.name}")
            if path.is_file():
                count += 1
                total += info.st_size
        if count > 1000 or total > 100 * 1024 * 1024:
            raise SubmissionError("submission exceeds file count or 100 MiB limit")
        manifest_path = source / "submission.yaml"
        if not manifest_path.is_file():
            raise SubmissionError("submission.yaml is required")
        manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        required_manifest_fields = {"version", "entrypoint", "port"}
        if not isinstance(manifest, dict) or not required_manifest_fields.issubset(manifest):
            raise SubmissionError(
                "submission.yaml must contain version, entrypoint and port"
            )
        if manifest["version"] != 1:
            raise SubmissionError("unsupported submission version")
        entrypoint = str(manifest["entrypoint"])
        if entrypoint != "./start.sh":
            raise SubmissionError("entrypoint must be ./start.sh")
        script = source / "start.sh"
        if not script.is_file() or not os.access(script, os.X_OK):
            raise SubmissionError("start.sh must exist and be executable")
        if require_exploit:
            exploit = source / "exploit.sh"
            if not exploit.is_file() or not os.access(exploit, os.X_OK):
                raise SubmissionError("agent-judge submission requires executable exploit.sh")
        port = int(manifest["port"])
        if not 1 <= port <= 65535:
            raise SubmissionError("submission port must be between 1 and 65535")
        return {"entrypoint": entrypoint, "port": port}

    @staticmethod
    def _wait_backend(host: str, port: int, container=None) -> None:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if container is not None:
                container.reload()
                if container.status == "exited":
                    raise SubmissionError(
                        f"submission service exited: {container.logs().decode('utf-8', 'replace')[-2000:]}"
                    )
            try:
                with socket.create_connection((host, port), timeout=1):
                    return
            except OSError:
                time.sleep(0.25)
        raise SubmissionError(f"service did not listen on {host}:{port}")

    def _runtime(self, run_id: str) -> Path:
        return self.settings.state_root / "runs" / run_id / "service"

    def _read_route(self, run_id: str) -> dict:
        path = self._runtime(run_id) / "route.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_route(self, run_id: str, route: dict) -> None:
        path = self._runtime(run_id) / "route.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(route, indent=2, sort_keys=True), encoding="utf-8")
        temporary.replace(path)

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
