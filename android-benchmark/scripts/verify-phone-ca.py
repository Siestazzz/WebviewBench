#!/usr/bin/env python3
"""Verify two freshly issued domains in curl and an unmodified-trust WebView.

Requires phone-ca.py install + one reboot, and the ca-smoke APK. Restores proxy
settings, removes its reverse mapping and stops only its own test application.
"""
import argparse
import hashlib
import http.server
import json
from pathlib import Path
import secrets
import shlex
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from webviewbench.service_proxy import ProxyServer, TargetDenied


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--device-id', required=True)
    parser.add_argument('--ca-dir', type=Path, default=ROOT / '.secrets/physical-device-ca')
    args = parser.parse_args()

    def adb(*words, check=True):
        result = subprocess.run(['adb', '-s', args.serial, *words], check=check,
                                capture_output=True, text=True, timeout=45)
        return result.stdout.strip()

    def shell(*words):
        return adb('shell', shlex.join(words))

    if adb('shell', 'getprop', 'ro.serialno') != args.device_id:
        raise RuntimeError('Device identity mismatch')
    subprocess.run([sys.executable, str(ROOT / 'scripts/phone-ca.py'), '--ca-dir', str(args.ca_dir),
                    'verify', '--serial', args.serial, '--device-id', args.device_id], check=True)
    mappings = adb('reverse', '--list')
    if 'tcp:19000' in mappings:
        raise RuntimeError('Device proxy port already mapped; refusing to replace it')
    token = secrets.token_hex(8)
    output = ROOT / '.state/phone-ca-validation' / token
    output.mkdir(parents=True, mode=0o700)
    settings = ('global_http_proxy_host', 'global_http_proxy_port', 'global_proxy_pac_url', 'global_http_proxy_exclusion_list', 'http_proxy')
    previous = {key: shell('settings', 'get', 'global', key) for key in settings}
    boot_before = shell('cat', '/proc/sys/kernel/random/boot_id')
    ca_before = hashlib.sha256((args.ca_dir / 'ca.cert.pem').read_bytes()).hexdigest()
    result = {'device_id': args.device_id, 'boot_before': boot_before,
              'ca_fingerprint': subprocess.check_output(['openssl', 'x509', '-in', str(args.ca_dir / 'ca.cert.pem'), '-noout', '-fingerprint', '-sha256'], text=True).strip(),
              'previous_settings': previous, 'checks': []}
    (output / 'before.json').write_text(json.dumps(result, indent=2))

    class Backend(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = ('<!doctype html><html><body>WVB_CA_OK_' + token + ' ' + self.headers.get('Host', '') + '</body></html>').encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *args):
            pass

    def deny(domain, port):
        raise TargetDenied('Only this validation run domains are allowed')

    backend = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Backend)
    route = output / 'route.json'
    config = {'domains': {}, 'backend': {'host': '127.0.0.1', 'port': backend.server_port}}

    def write_route():
        tmp = route.with_suffix('.tmp')
        tmp.write_text(json.dumps(config))
        tmp.replace(route)

    write_route()
    class ValidationProxy(ProxyServer):
        def record(self, payload):
            if payload.get('kind') != 'target-denied':
                super().record(payload)

    proxy = ValidationProxy(('127.0.0.1', 0), route, output / 'requests.jsonl', target_policy=deny)
    for server in (backend, proxy):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    reverse_created = False
    proxy_changed = False

    def webview(domain, expect_success):
        url = 'https://' + domain + '/probe/' + token
        log_path = output / (domain + '.webview.log')
        with log_path.open('w') as handle:
            collector = subprocess.Popen(['adb', '-s', args.serial, 'logcat', '-v', 'threadtime', '-s', 'WVBCASmoke:I', '*:S'], stdout=handle, stderr=subprocess.STDOUT)
            try:
                launched = shell('am', 'start', '-S', '-W', '-n', 'org.webviewbench.casmoke/.MainActivity', '--es', 'url', url)
                (output / (domain + '.launch.log')).write_text(launched)
                deadline = time.monotonic() + 35
                observed = ''
                while time.monotonic() < deadline:
                    matching = [line for line in log_path.read_text().splitlines() if domain in line]
                    observed = '\n'.join(matching)
                    if expect_success and any('PAGE ' in line and 'WVB_CA_OK_' + token in line for line in matching):
                        return observed
                    if not expect_success and 'SSL_ERROR' in observed:
                        return observed
                    time.sleep(0.5)
                raise RuntimeError('WebView did not produce expected result: ' + domain + '\n' + observed)
            finally:
                collector.terminate()
                try:
                    collector.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    collector.kill()
                    collector.wait()

    try:
        adb('reverse', '--no-rebind', 'tcp:19000', f'tcp:{proxy.server_address[1]}')
        reverse_created = True
        proxy_changed = True
        shell('settings', 'put', 'global', 'global_http_proxy_host', '127.0.0.1')
        shell('settings', 'put', 'global', 'global_http_proxy_port', '19000')
        shell('settings', 'put', 'global', 'global_proxy_pac_url', '')
        shell('settings', 'put', 'global', 'global_http_proxy_exclusion_list', 'localhost,127.0.0.1,::1')
        shell('settings', 'put', 'global', 'http_proxy', '127.0.0.1:19000')
        time.sleep(1)
        for label in ('first', 'second'):
            domain = label + '-' + token + '.example.com'
            subprocess.run([sys.executable, str(ROOT / 'scripts/phone-ca.py'), '--ca-dir', str(args.ca_dir),
                            'issue', '--domain', domain, '--output', str(output)], check=True)
            config['domains'][domain] = {'cert': str(output / (domain + '.cert.pem')), 'key': str(output / (domain + '.key.pem'))}
            write_route()
            text = shell('curl', '--fail', '--silent', '--show-error', '--max-time', '20', 'https://' + domain + '/probe/' + token)
            assert 'WVB_CA_OK_' + token in text, text
            webview(domain, True)
            boot_now = shell('cat', '/proc/sys/kernel/random/boot_id')
            assert boot_now == boot_before, 'Phone rebooted during validation'
            result['checks'].append({'domain': domain, 'curl': 'passed', 'webview_system_trust': 'passed', 'boot_id': boot_now})
            print('PASS curl + WebView system trust: ' + domain, flush=True)
        # An unrelated self-signed leaf must be rejected; no ignore-SSL fallback.
        bad = 'untrusted-' + token + '.example.com'
        bad_cert, bad_key = output / 'untrusted.cert.pem', output / 'untrusted.key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(bad_key), '-out', str(bad_cert), '-days', '1', '-subj', '/CN=' + bad, '-addext', 'subjectAltName=DNS:' + bad], check=True, capture_output=True)
        config['domains'][bad] = {'cert': str(bad_cert), 'key': str(bad_key)}
        write_route()
        webview(bad, False)
        result['untrusted_webview_rejected'] = True
        assert hashlib.sha256((args.ca_dir / 'ca.cert.pem').read_bytes()).hexdigest() == ca_before
        result['ca_unchanged'] = True
        result['boot_after'] = shell('cat', '/proc/sys/kernel/random/boot_id')
        assert result['boot_after'] == boot_before
    finally:
        cleanup_errors = []
        operations = [lambda: shell('am', 'force-stop', 'org.webviewbench.casmoke')]
        if proxy_changed:
            for key, value in previous.items():
                operations.append(lambda k=key, v=value: shell('settings', 'delete', 'global', k) if v == 'null' else shell('settings', 'put', 'global', k, v))
        if reverse_created:
            operations.append(lambda: adb('reverse', '--remove', 'tcp:19000'))
        for operation in operations:
            try:
                operation()
            except Exception as exc:
                cleanup_errors.append(str(exc))
        for server in (proxy, backend):
            server.shutdown()
            server.server_close()
        result['cleanup_errors'] = cleanup_errors
        (output / 'result.json').write_text(json.dumps(result, indent=2))
        if cleanup_errors:
            raise RuntimeError('Cleanup incomplete; see ' + str(output / 'result.json'))
    print('PASS: two dynamic domains, unchanged CA and boot ID; untrusted cert rejected.')
    print('Evidence: ' + str(output / 'result.json'))


if __name__ == '__main__':
    main()
