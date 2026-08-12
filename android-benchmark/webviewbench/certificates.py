from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import subprocess
from pathlib import Path

from .device import HostEmulatorBackend
from .models import DeviceRecord


class CertificateError(RuntimeError):
    pass


def normalize_domain(value: str) -> str:
    candidate = value.strip().rstrip(".")
    if not candidate or "/" in candidate or ":" in candidate or "*" in candidate:
        raise ValueError("a plain fully-qualified domain is required")
    try:
        domain = candidate.encode("idna").decode("ascii").lower()
        ipaddress.ip_address(domain)
    except ValueError:
        pass
    else:
        raise ValueError("IP addresses are not allowed")
    if len(domain) > 253 or "." not in domain:
        raise ValueError("a fully-qualified domain is required")
    labels = domain.split(".")
    label_re = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
    if any(not label_re.fullmatch(label) for label in labels):
        raise ValueError("invalid domain")
    if domain == "localhost" or domain.endswith((".localhost", ".local", ".internal")):
        raise ValueError("local and internal domains are not allowed")
    if domain in {"adb-gateway", "host.docker.internal", "docker.internal"}:
        raise ValueError("internal service names are not allowed")
    return domain


class CertificateManager:
    def __init__(self, state_root: Path, backend: HostEmulatorBackend, proxy_port_base: int):
        self.state_root = state_root
        self.backend = backend
        self.proxy_port_base = proxy_port_base

    def register_and_install(self, run_id: str, device: DeviceRecord, raw_domain: str) -> dict:
        domain = normalize_domain(raw_domain)
        cert_dir = self._cert_dir(run_id)
        cert_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        cert_dir.chmod(0o700)
        self._ensure_ca(run_id, cert_dir)
        self._ensure_leaf(domain, cert_dir)
        registry = self.registry(run_id)
        if registry.get("installed_generation") == device.generation:
            fingerprint = str(registry["ca_sha256"])
            remote_path = str(registry["remote_path"])
        else:
            fingerprint, remote_path = self._install_ca(device, cert_dir / "ca.cert.pem")
        domains = set(registry.get("domains", []))
        domains.add(domain)
        registry.update(
            {
                "domains": sorted(domains),
                "ca_sha256": fingerprint,
                "installed_generation": device.generation,
                "remote_path": remote_path,
            }
        )
        self._write_registry(run_id, registry)
        self.backend.configure_reverse_proxy(device)
        return {"domain": domain, **registry}

    def remove_private_keys(self, run_id: str) -> None:
        directory = self._cert_dir(run_id)
        if not directory.is_dir():
            return
        for path in directory.glob("*.key.pem"):
            path.unlink(missing_ok=True)
        (directory / "ca.cert.srl").unlink(missing_ok=True)

    def registry(self, run_id: str) -> dict:
        path = self._cert_dir(run_id) / "registry.json"
        if not path.is_file():
            return {"domains": [], "installed_generation": None}
        return json.loads(path.read_text(encoding="utf-8"))

    def tls_files(self, run_id: str, domain: str) -> tuple[Path, Path]:
        safe = normalize_domain(domain)
        directory = self._cert_dir(run_id)
        return directory / f"{safe}.cert.pem", directory / f"{safe}.key.pem"

    def _cert_dir(self, run_id: str) -> Path:
        return self.state_root / "runs" / run_id / "secrets" / "certificates"

    def _ensure_ca(self, run_id: str, directory: Path) -> None:
        key = directory / "ca.key.pem"
        cert = directory / "ca.cert.pem"
        if key.is_file() and cert.is_file():
            return
        self._run(
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(cert), "-days", "3650", "-sha256",
            "-subj", f"/O=WebViewBench/CN=WebViewBench Run {run_id[:12]} Root CA",
            "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        )
        key.chmod(0o600)
        cert.chmod(0o600)

    def _ensure_leaf(self, domain: str, directory: Path) -> None:
        key = directory / f"{domain}.key.pem"
        csr = directory / f"{domain}.csr.pem"
        cert = directory / f"{domain}.cert.pem"
        if key.is_file() and cert.is_file():
            return
        self._run(
            "openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(csr), "-subj", f"/CN={domain}",
            "-addext", f"subjectAltName=DNS:{domain}",
        )
        self._run(
            "openssl", "x509", "-req", "-in", str(csr),
            "-CA", str(directory / "ca.cert.pem"), "-CAkey", str(directory / "ca.key.pem"),
            "-CAcreateserial", "-out", str(cert), "-days", "365", "-sha256",
            "-copy_extensions", "copy",
        )
        key.chmod(0o600)
        cert.chmod(0o600)
        csr.unlink(missing_ok=True)

    def _install_ca(self, device: DeviceRecord, ca_path: Path) -> tuple[str, str]:
        local_pem = ca_path.read_text(encoding="ascii")
        subject_hash = self._run(
            "openssl", "x509", "-in", str(ca_path), "-subject_hash_old", "-noout"
        ).stdout.splitlines()[0]
        openssl_subject_hash = self._run(
            "openssl", "x509", "-in", str(ca_path), "-subject_hash", "-noout"
        ).stdout.splitlines()[0]
        local_fp = self._fingerprint(local_pem)
        self.backend.adb(device, "root", check=True)
        self.backend.wait_ready(device)
        remount = self.backend.adb(device, "remount")
        if remount.returncode or "remount succeeded" not in (remount.stdout + remount.stderr).lower():
            self.backend.adb(device, "remount", "-R")
            self.backend.wait_ready(device)
            self.backend.adb(device, "root", check=True)
            self.backend.wait_ready(device)
            remount = self.backend.adb(device, "remount")
        if remount.returncode or "remount succeeded" not in (remount.stdout + remount.stderr).lower():
            raise CertificateError(f"adb remount failed: {(remount.stdout + remount.stderr).strip()}")
        remote_paths: list[str] = []
        for filename_hash in dict.fromkeys((subject_hash, openssl_subject_hash)):
            remote = ""
            for index in range(10):
                candidate = f"/system/etc/security/cacerts/{filename_hash}.{index}"
                exists = self.backend.adb(device, "shell", "test", "-f", candidate).returncode == 0
                if not exists:
                    remote = candidate
                    break
                current = self.backend.adb(device, "exec-out", "cat", candidate)
                if current.returncode == 0 and self._fingerprint(current.stdout) == local_fp:
                    remote = candidate
                    break
            if not remote:
                raise CertificateError(f"no free Android system CA filename for {filename_hash}")
            remote_paths.append(remote)
        self.backend.adb(device, "push", str(ca_path), "/data/local/tmp/webviewbench-root-ca.pem", check=True)
        for remote in remote_paths:
            self.backend.adb(device, "shell", "cp", "/data/local/tmp/webviewbench-root-ca.pem", remote, check=True)
            self.backend.adb(device, "shell", "chown", "0:0", remote, check=True)
            self.backend.adb(device, "shell", "chmod", "0644", remote, check=True)
            self.backend.adb(device, "shell", "restorecon", remote)
        self.backend.adb(device, "shell", "sync", check=True)
        self.backend.adb(device, "reboot", check=True)
        self.backend.wait_ready(device)
        self.backend.adb(device, "root", check=True)
        self.backend.wait_ready(device)
        try:
            for remote in remote_paths:
                installed = self.backend.adb(device, "exec-out", "cat", remote, check=True)
                if self._fingerprint(installed.stdout) != local_fp:
                    raise CertificateError(f"installed CA fingerprint mismatch: {remote}")
        finally:
            unroot = self.backend.adb(device, "unroot")
            if unroot.returncode:
                detail = (unroot.stdout + unroot.stderr).strip()
                raise CertificateError(f"failed to restore non-root adbd: {detail}")
            self.backend.wait_ready(device)
        return local_fp, remote_paths[0]

    @staticmethod
    def _fingerprint(pem: str) -> str:
        result = subprocess.run(
            ["openssl", "x509", "-outform", "DER"], input=pem.encode("ascii"),
            capture_output=True, check=True,
        )
        return hashlib.sha256(result.stdout).hexdigest()

    @staticmethod
    def _run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(args, text=True, capture_output=True, check=True)

    def _write_registry(self, run_id: str, value: dict) -> None:
        path = self._cert_dir(run_id) / "registry.json"
        path.write_text(json.dumps(value, indent=2, sort_keys=True), encoding="utf-8")
        path.chmod(0o600)
