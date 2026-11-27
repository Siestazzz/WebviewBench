from __future__ import annotations

import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import docker
import yaml

from .certificates import CertificateManager
from .config import Settings
from .models import DeviceRecord


class SubmissionError(RuntimeError):
    def __init__(self, detail: str, code: str = "SUBMISSION_INVALID"):
        super().__init__(detail)
        self.code = code



class SubmissionManifestLoader(yaml.SafeLoader):
    """Reject ambiguous keys instead of silently keeping the last value."""

    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise SubmissionError("submission.yaml keys must be strings")
            if key in mapping:
                raise SubmissionError(f"duplicate submission.yaml field: {key}")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def submission_network_context(manifest: dict, context: dict) -> dict:
    """Keep registered domains, but derive replay ports only from the submission."""
    port = manifest.get("port")
    device_port = manifest.get("device_loopback_port")
    return {
        **context,
        "service_port": port,
        "loopback": ({"device_port": device_port, "service_port": port}
                     if device_port is not None else None),
    }


class RunServiceManager:
    def __init__(self, settings: Settings, certificates: CertificateManager):
        self.settings = settings
        self.certificates = certificates
        self.docker = docker.from_env(timeout=300)
        self._proxy_processes: dict[str, subprocess.Popen[bytes]] = {}
        self._loopback_processes: dict[str, subprocess.Popen[bytes]] = {}

    def start_proxy(self, run_id: str, slot: int, *, use_upstream: bool = True) -> None:
        runtime = self._runtime(run_id)
        runtime.mkdir(parents=True, exist_ok=True)
        route = runtime / "route.json"
        audit = runtime / "requests.jsonl"
        audit.touch(exist_ok=True)
        self._write_route(run_id, {"domains": {}, "backend": None})
        log = (runtime / "proxy-console.log").open("wb")
        command = [
            sys.executable,
            str(Path(__file__).with_name("service_proxy.py")),
            "--port",
            str(self.settings.service_proxy_port_base + slot),
            "--route",
            str(route),
            "--audit",
            str(audit),
        ]
        upstream_proxy = (
            getattr(self.settings, "upstream_proxy", None) if use_upstream else None
        )
        if upstream_proxy:
            command.extend(["--upstream-proxy", upstream_proxy])
        command.extend(
            [
                "--allowed-ports",
                ",".join(
                    str(port)
                    for port in getattr(self.settings, "public_passthrough_ports", (80, 443))
                ),
            ]
        )
        process = subprocess.Popen(
            command,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=self._proxy_environment(),
        )
        log.close()
        time.sleep(0.2)
        if process.poll() is not None:
            raise SubmissionError("TLS service proxy failed to start")
        self._proxy_processes[run_id] = process

    def _validate_domain_port(self, domains, port):
        if not domains or port is None:
            return
        low = getattr(self.settings, 'device_loopback_port_min', 20000)
        high = getattr(self.settings, 'device_loopback_port_max', 20999)
        if not low <= int(port) <= high:
            raise SubmissionError(f"registered domains require an explicit URL/service port in {low}-{high}",
                                  "DOMAIN_PORT_OUT_OF_RANGE")

    def register_domain(self, run_id: str, device: DeviceRecord, domain: str) -> dict:
        current = self._read_route(run_id)
        self._validate_domain_port([domain], (current.get('backend') or {}).get('port'))
        result = self.certificates.register_and_install(run_id, device, domain)
        normalized = str(result["domain"])
        cert, key = self.certificates.tls_files(run_id, normalized)
        route = self._read_route(run_id)
        route.setdefault("domains", {})[normalized] = {"cert": str(cert), "key": str(key)}
        self._write_route(run_id, route)
        self.route_direct_domains(run_id, device, (route.get("backend") or {}).get("port"))
        return result

    def register_practice_backend(
        self, run_id: str, network_name: str, port: int
    ) -> dict:
        self._validate_domain_port(self.certificates.registry(run_id).get("domains", []), port)
        if not 1 <= port <= 65535:
            raise ValueError("service port must be between 1 and 65535")
        containers = self.docker.containers.list(
            filters={
                "label": [
                    f"webviewbench.run_id={run_id}",
                    "webviewbench.role=test-agent",
                ]
            }
        )
        if len(containers) != 1:
            raise SubmissionError("exactly one running agent container is required")
        container = containers[0]
        container.reload()
        address = container.attrs["NetworkSettings"]["Networks"][network_name]["IPAddress"]
        route = self._read_route(run_id)
        route["backend"] = {
            "host": address,
            "port": port,
            "mode": "practice-test-agent",
            "container": container.name,
        }
        self._write_route(run_id, route)
        return route["backend"]

    def register_practice_loopback(
        self,
        run_id: str,
        device: DeviceRecord,
        network_name: str,
        device_port: int,
        service_port: int,
    ) -> dict:
        existing = self.loopback(run_id)
        if existing and (existing["device_port"], existing["service_port"]) == (device_port, service_port):
            process = self._loopback_processes.get(run_id)
            if process is not None and process.poll() is None:
                return existing
        containers = self.docker.containers.list(
            filters={
                "label": [
                    f"webviewbench.run_id={run_id}",
                    "webviewbench.role=test-agent",
                ]
            }
        )
        if len(containers) != 1:
            raise SubmissionError("exactly one running agent container is required")
        return self.route_loopback_container(
            run_id,
            device,
            containers[0],
            network_name,
            device_port,
            service_port,
            "practice-test-agent",
        )

    def route_loopback_container(
        self,
        run_id: str,
        device: DeviceRecord,
        container,
        network_name: str,
        device_port: int,
        service_port: int,
        mode: str,
    ) -> dict:
        if not self.settings.device_loopback_port_min <= device_port <= self.settings.device_loopback_port_max:
            raise ValueError(
                "device loopback port must be inside the configured reserved range "
                f"{self.settings.device_loopback_port_min}-"
                f"{self.settings.device_loopback_port_max}"
            )
        if not 1 <= service_port <= 65535:
            raise ValueError("loopback service port must be between 1 and 65535")
        if run_id in self._loopback_processes:
            raise SubmissionError("this run already has a loopback relay")
        container.reload()
        address = (
            container.attrs.get("NetworkSettings", {})
            .get("Networks", {})
            .get(network_name, {})
            .get("IPAddress", "")
        )
        if not address:
            raise SubmissionError(f"container {container.name} has no run-private address")
        cert, key = self.certificates.register_loopback_and_install(run_id, device)
        host_port = self.settings.loopback_relay_port_base + device.slot
        runtime = self._runtime(run_id)
        runtime.mkdir(parents=True, exist_ok=True)
        (runtime / "requests.jsonl").touch(exist_ok=True)
        log = (runtime / "loopback-relay.log").open("wb")
        process = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).with_name("loopback_proxy.py")),
                "--listen-host", "127.0.0.1",
                "--listen-port", str(host_port),
                "--target-host", address,
                "--target-port", str(service_port),
                "--device-port", str(device_port),
                "--mode", mode,
                "--container", container.name,
                "--audit", str(runtime / "requests.jsonl"),
                "--cert", str(cert),
                "--key", str(key),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=self._proxy_environment(),
        )
        log.close()
        time.sleep(0.2)
        if process.poll() is not None:
            raise SubmissionError("device loopback relay failed to start")
        try:
            self.certificates.backend.adb(
                device,
                "reverse",
                f"tcp:{device_port}",
                f"tcp:{host_port}",
                check=True,
            )
        except Exception:
            self._terminate_group(process.pid)
            raise
        self._loopback_processes[run_id] = process
        result = {
            "device_port": device_port,
            "service_port": service_port,
            "host_relay_port": host_port,
            "mode": mode,
            "container": container.name,
        }
        (runtime / "loopback.json").write_text(
            json.dumps(result, indent=2, sort_keys=True), encoding="utf-8"
        )
        return result

    def validate_network_context(self, manifest: dict, context: dict) -> None:
        """Validate the final network, independent of exploratory registrations."""
        self._validate_domain_port(context.get('domains'), manifest.get('port'))
        if context.get('domains') and manifest.get('device_loopback_port') == manifest.get('port') and manifest.get('port') is not None:
            raise SubmissionError('domain and explicit loopback routes must use different device ports',
                                  'DOMAIN_LOOPBACK_PORT_CONFLICT')

    def submission_context(self, run_id: str) -> dict:
        loopback = self.loopback(run_id)
        route_path = self._runtime(run_id) / "route.json"
        route = self._read_route(run_id) if route_path.exists() else {}
        return {
            "domains": list(self.certificates.registry(run_id).get("domains", [])),
            "service_port": (route.get("backend") or {}).get("port"),
            "loopback": ({"device_port": loopback["device_port"],
                          "service_port": loopback["service_port"]} if loopback else None),
        }

    def validate_submission(self, run_id: str) -> dict:
        source = self.settings.state_root / "runs" / run_id / "workspace" / "submission"
        manifest = self._validate_submission(source, require_explicit_network=True)
        context = submission_network_context(manifest, self.submission_context(run_id))
        self.validate_network_context(manifest, context)
        return {"valid": True, "manifest": manifest, "context": context}

    def freeze_submission(self, run_id: str) -> dict:
        checked = self.validate_submission(run_id)
        root = self.settings.state_root / "runs" / run_id
        snapshot = root / "submission"
        if snapshot.exists():
            raise SubmissionError("submission has already been frozen")
        stage = Path(tempfile.mkdtemp(prefix=".submission-", dir=root))
        committed = []
        try:
            shutil.copytree(root / "workspace" / "submission", stage / "submission", symlinks=True)
            # Validate the copy as well: a live agent may edit files while we copy.
            manifest = self._validate_submission(stage / "submission", require_explicit_network=True)
            context = submission_network_context(manifest, checked["context"])
            self.validate_network_context(manifest, context)
            for name, value in (
                ("submission-context.json", context),
                ("submission-runtime.json", {"snapshot": str(snapshot), **manifest}),
            ):
                (stage / name).write_text(json.dumps(value, indent=2), encoding="utf-8")
            # The run lock keeps readers out until all three are published.
            for name in ("submission", "submission-context.json", "submission-runtime.json"):
                (stage / name).replace(root / name)
                committed.append(root / name)
        except Exception:
            for path in committed:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        return {"snapshot": snapshot, "manifest": manifest}

    def clear_practice_service(self, run_id: str, device: DeviceRecord | None = None) -> dict:
        if device is not None:
            self.certificates.backend.clear_domain_routing(device)
        route = self._read_route(run_id)
        route["backend"] = None
        self._write_route(run_id, route)
        return {"service_port": None}

    def clear_practice_loopback(self, run_id: str, device: DeviceRecord) -> dict:
        mapping = self.loopback(run_id)
        if mapping:
            self.certificates.backend.adb(
                device, "reverse", "--remove", f"tcp:{mapping['device_port']}", check=True
            )
        process = self._loopback_processes.pop(run_id, None)
        if process is not None:
            self._terminate_group(process.pid)
        (self._runtime(run_id) / "loopback.json").unlink(missing_ok=True)
        return {"loopback": None}

    def route_container(
        self, run_id: str, container, network_name: str, port: int | None, mode: str
    ) -> dict | None:
        """Route immediately to a started Test/Judge container; never health-wait.

        The caller must start the container first: a created-but-not-started
        container has no address on the network, and an empty ``host`` here
        would silently break every FINAL proxy connection.
        """
        route = self._read_route(run_id)
        if port is None:
            route["backend"] = None
            self._write_route(run_id, route)
            return None
        container.reload()
        address = (
            container.attrs.get("NetworkSettings", {})
            .get("Networks", {})
            .get(network_name, {})
            .get("IPAddress", "")
        )
        if not address:
            raise SubmissionError(
                f"container {container.name} has no address on {network_name}; "
                "route it only after container.start()"
            )
        route["backend"] = {
            "host": address,
            "port": port,
            "mode": mode,
            "container": container.name,
        }
        self._write_route(run_id, route)
        return route["backend"]

    def route_direct_domains(
        self, run_id: str, device: DeviceRecord, service_port: int | None
    ) -> None:
        """Route registered domains identically on AVDs and phones using an explicit high port."""
        if service_port is None:
            return
        domains = self.certificates.registry(run_id).get("domains", [])
        if not domains:
            return
        proxy_port = self.settings.service_proxy_port_base + device.slot
        self.certificates.backend.configure_domain_routing(
            device, domains, {int(service_port)}, proxy_port
        )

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
            and item.get("backend", {}).get("mode") == "final-judge"
        ]
        return {
            "returncode": result.returncode,
            "body": result.stdout,
            "stderr": result.stderr,
            "final_route_seen": bool(final_routes),
        }

    def cleanup(self, run_id: str) -> None:
        for container in self.docker.containers.list(
            all=True, filters={"label": f"webviewbench.run_id={run_id}"}
        ):
            if container.labels.get("webviewbench.role") not in {"test-agent", "judge"}:
                continue
            try:
                container.remove(force=True)
            except docker.errors.APIError:
                pass
        process = self._proxy_processes.pop(run_id, None)
        if process is not None:
            self._terminate_group(process.pid)
        loopback = self._loopback_processes.pop(run_id, None)
        if loopback is not None:
            self._terminate_group(loopback.pid)
        self.certificates.remove_private_keys(run_id)

    def freeze_submission_context(self, run_id: str) -> dict:
        """Persist the non-secret network context needed by delayed Judges."""
        path = self.settings.state_root / "runs" / run_id / "submission-context.json"
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
        # Compatibility for older callers; new submissions freeze this in final.
        context = self.submission_context(run_id)
        path.write_text(json.dumps(context, indent=2, sort_keys=True), encoding="utf-8")
        return context

    def _validate_submission(self, source: Path, *, require_explicit_network: bool = False) -> dict:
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
            raise SubmissionError("submission.yaml is required", "SUBMISSION_MANIFEST_MISSING")
        try:
            manifest = yaml.load(manifest_path.read_text(encoding="utf-8"),
                                 Loader=SubmissionManifestLoader if require_explicit_network else yaml.SafeLoader)
        except (yaml.YAMLError, UnicodeError) as exc:
            raise SubmissionError("submission.yaml must be valid YAML") from exc
        required_manifest_fields = {"version", "entrypoint"}
        if not isinstance(manifest, dict) or not required_manifest_fields.issubset(manifest):
            raise SubmissionError(
                "submission.yaml must contain version and entrypoint"
            )
        if require_explicit_network:
            required = required_manifest_fields | {"port", "device_loopback_port"}
            missing = required - manifest.keys()
            if missing:
                raise SubmissionError(
                    "submission.yaml missing required fields: " + ", ".join(sorted(missing)) +
                    "; explicitly set unused port/device_loopback_port to null",
                    "SUBMISSION_FIELDS_MISSING")
            unknown = manifest.keys() - required
            if unknown:
                raise SubmissionError(
                    "unknown submission.yaml fields: " + ", ".join(sorted(unknown)) +
                    "; allowed: version, entrypoint, port, device_loopback_port",
                    "SUBMISSION_FIELDS_UNKNOWN")
        if type(manifest["version"]) is not int or manifest["version"] != 1:
            raise SubmissionError("unsupported submission version")
        entrypoint = str(manifest["entrypoint"])
        if entrypoint != "./start.sh":
            raise SubmissionError("entrypoint must be ./start.sh")
        script = source / "start.sh"
        if not script.is_file() or not os.access(script, os.X_OK):
            raise SubmissionError("start.sh must exist and be executable")
        if require_explicit_network and not script.read_bytes().strip():
            raise SubmissionError("start.sh must not be empty")
        if require_explicit_network:
            for field in ("port", "device_loopback_port"):
                if manifest[field] is not None and type(manifest[field]) is not int:
                    raise SubmissionError(f"{field} must be a YAML integer or null")
        raw_port = manifest.get("port")
        port = self._port_value(raw_port, "port")
        if port is not None and not 1 <= port <= 65535:
            raise SubmissionError("submission port must be between 1 and 65535")
        raw_loopback = manifest.get("device_loopback_port")
        device_loopback_port = self._port_value(raw_loopback, "device_loopback_port")
        if device_loopback_port is not None:
            if port is None:
                raise SubmissionError("device_loopback_port requires submission port")
            settings = getattr(self, "settings", None)
            if not (
                getattr(settings, "device_loopback_port_min", 20000)
                <= device_loopback_port
                <= getattr(settings, "device_loopback_port_max", 20999)
            ):
                raise SubmissionError(
                    "device_loopback_port is outside the configured reserved range "
                    f"{getattr(settings, 'device_loopback_port_min', 20000)}-"
                    f"{getattr(settings, 'device_loopback_port_max', 20999)}"
                )
        result = {"entrypoint": entrypoint, "port": port}
        if device_loopback_port is not None:
            result["device_loopback_port"] = device_loopback_port
        return result

    @staticmethod
    def _port_value(value, field: str) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise SubmissionError(f"{field} must be an integer")
        try:
            return int(value)
        except ValueError as exc:
            raise SubmissionError(f"{field} must be an integer") from exc

    def loopback(self, run_id: str) -> dict | None:
        path = self._runtime(run_id) / "loopback.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _proxy_environment(self) -> dict[str, str]:
        # Integration/API entrypoints may modify sys.path without exporting it.
        root = getattr(self.settings, "project_root", Path(__file__).resolve().parents[1])
        return {**os.environ, "PYTHONPATH": os.pathsep.join(
            [str(root / ".deps"), str(root), os.environ.get("PYTHONPATH", "")]
        )}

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
