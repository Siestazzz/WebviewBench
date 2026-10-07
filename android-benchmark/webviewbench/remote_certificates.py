"""Run-local leaf certificates signed by the phone's preprovisioned host CA."""
from __future__ import annotations

from pathlib import Path
import secrets

from .certificates import CertificateManager, CertificateError


class RemoteCertificateManager(CertificateManager):
    def __init__(self, state_root, backend, proxy_port_base, ca_dir: Path):
        super().__init__(state_root, backend, proxy_port_base)
        self.ca_dir = ca_dir

    def _ensure_ca(self, run_id, directory):
        cert, key = self.ca_dir / 'ca.cert.pem', self.ca_dir / 'ca.key.pem'
        if not cert.is_file() or not key.is_file():
            raise CertificateError('fixed phone CA missing; provision outside the run')
        self._run('openssl', 'x509', '-in', str(cert), '-checkend', '86400', '-noout')
        local = directory / 'ca.cert.pem'
        if local.exists() and local.read_bytes() != cert.read_bytes():
            raise CertificateError('fixed CA changed during this run')
        local.write_bytes(cert.read_bytes())
        local.chmod(0o600)
        # Never copy the root private key into a per-run directory or container.

    def _ensure_leaf(self, domain, directory, *, san=None):
        key, csr, cert = (directory / (domain + suffix) for suffix in ('.key.pem', '.csr.pem', '.cert.pem'))
        if cert.is_file() and key.is_file():
            return
        ext = directory / (domain + '.ext')
        ext.write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=' + (san or ('DNS:' + domain)) + '\n')
        try:
            self._run('openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes',
                      '-keyout', str(key), '-out', str(csr), '-subj', '/CN=' + domain)
            key.chmod(0o600)
            self._run('openssl', 'x509', '-req', '-in', str(csr),
                      '-CA', str(self.ca_dir / 'ca.cert.pem'), '-CAkey', str(self.ca_dir / 'ca.key.pem'),
                      '-set_serial', '0x' + secrets.token_hex(16), '-days', '30', '-sha256',
                      '-extfile', str(ext), '-out', str(cert))
            cert.chmod(0o600)
            self._run('openssl', 'verify', '-CAfile', str(self.ca_dir / 'ca.cert.pem'), str(cert))
        finally:
            csr.unlink(missing_ok=True)
            ext.unlink(missing_ok=True)

    def _install_ca(self, device, ca_path):
        # Retain the public registration API but only verify existing phone trust.
        return self.backend.verify_fixed_ca(device)
