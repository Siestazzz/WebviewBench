from __future__ import annotations

import hashlib
import ipaddress
import json
import re
import subprocess
from pathlib import Path

from .run_names import resource_id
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

    def register_loopback_and_install(self, run_id: str, device: DeviceRecord) -> tuple[Path, Path]:
        """Install the run CA without registering localhost as a public domain."""
        directory = self._cert_dir(run_id)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        directory.chmod(0o700)
        self._ensure_ca(run_id, directory)
        self._ensure_leaf("loopback", directory, san="IP:127.0.0.1,IP:::1,DNS:localhost")
        registry = self.registry(run_id)
        if registry.get("installed_generation") != device.generation:
            fingerprint, remote_path = self._install_ca(device, directory / "ca.cert.pem")
            registry.update({"ca_sha256": fingerprint, "remote_path": remote_path,
                             "installed_generation": device.generation})
        registry["loopback_tls"] = True
        self._write_registry(run_id, registry)
        self.backend.configure_reverse_proxy(device)
        return directory / "loopback.cert.pem", directory / "loopback.key.pem"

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
            "-subj", f"/O=WebViewBench/CN=WebViewBench Run {resource_id(run_id, 12)} Root CA",
            "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        )
        key.chmod(0o600)
        cert.chmod(0o600)

    def _ensure_leaf(self, domain: str, directory: Path, *, san: str | None = None) -> None:
        key = directory / f"{domain}.key.pem"
        csr = directory / f"{domain}.csr.pem"
        cert = directory / f"{domain}.cert.pem"
        if key.is_file() and cert.is_file():
            return
        self._run(
            "openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(csr), "-subj", f"/CN={domain}",
            "-addext", f"subjectAltName={san or ('DNS:' + domain)}",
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
        local_fp = self._fingerprint(local_pem)
        certificate_der = ca_path.with_suffix(".der")
        installed_der = ca_path.with_name("ca.installed.der")
        self._run(
            "openssl", "x509", "-in", str(ca_path), "-outform", "DER",
            "-out", str(certificate_der),
        )

        filename = f"{subject_hash}.0"
        staging_path = f"/data/local/tmp/cert/{filename}"
        remote_path = f"/system/etc/security/cacerts/{filename}"
        self._verify_move_certificate(device)
        self.backend.adb(
            device,
            "push",
            str(ca_path),
            "/data/local/tmp/webviewbench-root-ca.pem",
            check=True,
        )
        self.backend.adb(device, "push", str(certificate_der), staging_path, check=True)
        self.backend.adb(
            device,
            "shell",
            "su",
            "-c",
            f"chmod 0666 {staging_path} && sync",
            check=True,
        )
        self.backend.adb(device, "reboot", check=True)
        self.backend.wait_ready(device)
        self._verify_move_certificate(device)
        self.backend.adb(
            device, "shell", "su", "-c", f"test -f {remote_path}", check=True
        )
        self.backend.adb(device, "pull", remote_path, str(installed_der), check=True)
        if installed_der.read_bytes() != certificate_der.read_bytes():
            raise CertificateError(f"installed CA differs from source DER: {remote_path}")
        identity = self.backend.adb(device, "shell", "id", check=True).stdout
        if "uid=2000(shell)" not in identity:
            raise CertificateError(
                f"certificate install left adbd with unexpected identity: {identity.strip()}"
            )
        return local_fp, remote_path

    def _verify_move_certificate(self, device: DeviceRecord) -> None:
        version = self.backend.adb(device, "shell", "magisk", "-v", check=True).stdout.strip()
        if not version.startswith("30.7:"):
            raise CertificateError(f"unexpected Magisk version: {version}")
        self.backend.adb(
            device,
            "shell",
            "su",
            "-c",
            "test -f /data/adb/modules/MoveCertificate/module.prop",
            check=True,
        )
        module_version = self.backend.adb(
            device,
            "shell",
            "su",
            "-c",
            "grep '^version=' /data/adb/modules/MoveCertificate/module.prop",
            check=True,
        ).stdout.strip()
        if module_version != "version=v1.5.8":
            raise CertificateError(f"unexpected MoveCertificate version: {module_version}")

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
