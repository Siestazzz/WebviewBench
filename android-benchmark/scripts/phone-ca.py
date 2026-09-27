#!/usr/bin/env python3
"""Manage a persistent physical-device CA; private keys never leave the host."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def run(*args):
    return subprocess.run(list(map(str, args)), check=True, capture_output=True,
                          text=True, timeout=120).stdout.strip()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ca-dir', type=Path, default=ROOT / '.secrets/physical-device-ca')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init')
    install = commands.add_parser('install')
    install.add_argument('--serial', required=True)
    install.add_argument('--device-id', required=True, help='Expected ro.serialno')
    verify = commands.add_parser('verify')
    verify.add_argument('--serial', required=True)
    verify.add_argument('--device-id', required=True)
    issue = commands.add_parser('issue')
    issue.add_argument('--domain', required=True)
    issue.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    directory = args.ca_dir.resolve()
    key, cert = directory / 'ca.key.pem', directory / 'ca.cert.pem'
    if args.command == 'init':
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        directory.chmod(0o700)
        if key.exists() != cert.exists():
            raise RuntimeError('Incomplete CA; refusing to replace it')
        if not cert.exists():
            run('openssl', 'req', '-x509', '-newkey', 'rsa:3072', '-nodes',
                '-keyout', key, '-out', cert, '-days', '3650', '-sha256',
                '-subj', '/O=WebViewBench/CN=WebViewBench Physical Device Root CA',
                '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0',
                '-addext', 'keyUsage=critical,keyCertSign,cRLSign')
        print(run('openssl', 'x509', '-in', cert, '-noout', '-fingerprint', '-sha256'))
        return
    if not key.is_file() or not cert.is_file():
        raise RuntimeError('Run init first; never silently rotate the CA')
    run('openssl', 'x509', '-in', cert, '-checkend', '86400', '-noout')
    if args.command == 'issue':
        domain = args.domain.encode('idna').decode().lower().rstrip('.')
        if len(domain) > 253 or '.' not in domain or not all(
            re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part)
            for part in domain.split('.')
        ):
            raise ValueError('Expected a plain DNS domain')
        args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
        leaf_key = args.output / (domain + '.key.pem')
        leaf_cert = args.output / (domain + '.cert.pem')
        if leaf_key.exists() or leaf_cert.exists():
            raise RuntimeError('Output already exists; refusing to overwrite')
        csr = args.output / (domain + '.csr.pem')
        ext = args.output / (domain + '.ext')
        ext.write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:' + domain + '\n')
        try:
            run('openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes',
                '-keyout', leaf_key, '-out', csr, '-subj', '/CN=' + domain)
            run('openssl', 'x509', '-req', '-in', csr, '-CA', cert, '-CAkey', key,
                '-set_serial', '0x' + secrets.token_hex(16), '-days', '365',
                '-sha256', '-extfile', ext, '-out', leaf_cert)
            print(run('openssl', 'verify', '-CAfile', cert, '-verify_hostname', domain, leaf_cert))
        finally:
            csr.unlink(missing_ok=True)
            ext.unlink(missing_ok=True)
        return

    def adb(*words):
        return run('adb', '-s', args.serial, *words)

    def root(command):
        return adb('shell', 'su', '-c', shlex.quote(command))

    if adb('shell', 'getprop', 'ro.serialno') != args.device_id:
        raise RuntimeError('Device identity mismatch')
    if adb('shell', 'getprop', 'ro.kernel.qemu') == '1':
        raise RuntimeError('Refusing to provision an emulator')
    if args.command == 'install':
        if 'version=v1.5.8' not in root('cat /data/adb/modules/MoveCertificate/module.prop').splitlines():
            raise RuntimeError('Installer requires MoveCertificate v1.5.8; verify supports any provisioned system CA')
    digest = run('openssl', 'x509', '-in', cert, '-subject_hash_old', '-noout')
    der = directory / 'ca.cert.der'
    run('openssl', 'x509', '-in', cert, '-outform', 'DER', '-out', der)
    expected = hashlib.sha256(der.read_bytes()).hexdigest()
    remote = f'/system/etc/security/cacerts/{digest}.0'
    if args.command == 'verify':
        if adb('shell', 'sha256sum', remote).split()[0] != expected:
            raise RuntimeError('System CA differs from host CA')
        print('System CA verified: ' + remote)
        return
    # Refuse hash collisions or silent replacement of another CA.
    for path in (remote, f'/data/local/tmp/cert/{digest}.0'):
        existing = root(f'if [ -f {path} ]; then sha256sum {path}; fi')
        if existing and existing.split()[0] != expected:
            raise RuntimeError('Existing certificate differs: ' + path)
    wrapper_ca = '/data/local/tmp/webviewbench-root-ca.pem'
    existing = root(f'if [ -f {wrapper_ca} ]; then sha256sum {wrapper_ca}; fi')
    if existing and existing.split()[0] != hashlib.sha256(cert.read_bytes()).hexdigest():
        raise RuntimeError('Existing curl CA differs; refusing replacement')
    root('mkdir -p /data/local/tmp/cert; chmod 0777 /data/local/tmp/cert')
    adb('push', str(der), f'/data/local/tmp/cert/{digest}.0')
    adb('push', str(cert), wrapper_ca)
    root(f'chmod 0644 /data/local/tmp/cert/{digest}.0 {wrapper_ca}; sync')
    print('CA staged. Reboot only this phone once, then run verify. No CA private key was uploaded.')


if __name__ == '__main__':
    main()
