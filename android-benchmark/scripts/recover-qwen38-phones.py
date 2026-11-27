#!/usr/bin/env python3
"""Recover idle benchmark phone journals, preserving app/login data."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import time

ADB = '/home/d3008/phy/workspace/languages/Android/Sdk/platform-tools/adb'
ROOT = Path('/home/d3008/.local/state/webviewbench/device-leases')
PHONES = [('10.162.129.216:5555', '711KPMZ0567027'),
          ('10.162.178.9:5555', '8A3Y0EDF9'),
          ('10.162.180.51:5555', '8BDY0XX4D')]

def adb(endpoint, *args):
    result = subprocess.run([ADB, '-P', '15020', '-s', endpoint, *args],
                            capture_output=True, text=True, timeout=12)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()

def recover(endpoint, identity):
    journal = ROOT / (hashlib.sha256(identity.encode()).hexdigest() + '.json')
    with journal.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if adb(endpoint, 'shell', 'getprop', 'ro.serialno') != identity:
            raise RuntimeError('physical identity mismatch')
        data = json.loads(journal.read_text()) if journal.exists() else {}
        if data.get('pid'):
            try:
                os.kill(data['pid'], 0)
            except ProcessLookupError:
                pass
            else:
                raise RuntimeError('journal owner is still alive')
        device = data.get('device') or {}
        window = adb(endpoint, 'shell', 'dumpsys', 'window')
        import re
        match = re.search(r'mCurrentFocus=.*?\bu\d+\s+([\w.]+)/', window)
        adb(endpoint, 'shell', 'input', 'keyevent', 'KEYCODE_HOME')
        packages = {device.get('package_name')}
        if match and 'launcher' not in match[1].lower() and match[1] != 'com.android.systemui':
            packages.add(match[1])
        for package in filter(None, packages):
            adb(endpoint, 'shell', 'am', 'force-stop', '--user', '0', package)
        mappings = {}
        for line in adb(endpoint, 'reverse', '--list').splitlines():
            parts = line.split()
            if len(parts) >= 3:
                mappings[parts[-2]] = parts[-1]
        for source, target in device.get('reverse_mappings', {}).items():
            if source in mappings:
                if mappings[source] != target:
                    raise RuntimeError('mapping changed externally: ' + source)
                adb(endpoint, 'reverse', '--remove', source)
        path = device.get('hosts_override_path')
        if path:
            if not path.startswith('/data/local/tmp/webviewbench-hosts-'):
                raise RuntimeError('unexpected hosts override path')
            adb(endpoint, 'shell', 'su', '-c', 'umount /system/etc/hosts')
            # Preserve the old hosts file for diagnosis; only undo its mount.
        previous = device.get('previous_settings') or {
            'http_proxy': ':0', 'global_http_proxy_host': 'null',
            'global_http_proxy_port': '0', 'global_proxy_pac_url': 'null',
            'global_http_proxy_exclusion_list': 'null'}
        for key in sorted(previous, key=lambda key: key != 'http_proxy'):
            value = previous[key]
            words = ['settings', 'delete', 'global', key] if value in ('null', '') else ['settings', 'put', 'global', key, value]
            adb(endpoint, 'shell', 'su', '-c', shlex.join(words))
        for package in filter(None, packages):
            adb(endpoint, 'shell', 'am', 'force-stop', '--user', '0', package)
        adb(endpoint, 'logcat', '-c')
        proxy = adb(endpoint, 'shell', 'settings', 'get', 'global', 'http_proxy')
        reverse = adb(endpoint, 'reverse', '--list')
        if proxy not in (':0', 'null', ''):
            raise RuntimeError('proxy remains: ' + proxy)
        if any(source in reverse.split() for source in device.get('reverse_mappings', {})):
            raise RuntimeError('owned reverse remains')
        if journal.exists():
            archive = ROOT / 'recovered'
            archive.mkdir(exist_ok=True)
            journal.rename(archive / (journal.stem + '-' + str(time.time_ns()) + '.json'))
        print(json.dumps({'endpoint': endpoint, 'identity': identity, 'clean': True, 'proxy': proxy}))

if __name__ == '__main__':
    for endpoint, identity in PHONES:
        try:
            recover(endpoint, identity)
        except Exception as error:
            print(json.dumps({'endpoint': endpoint, 'clean': False, 'error': str(error)}))
