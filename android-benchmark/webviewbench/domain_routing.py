"""Owned hosts/reverse routes shared by cloned AVDs and persistent phones."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shlex


class DomainRoutingMixin:
    def _domain_device(self, device):
        if device.backend == 'remote':
            return self._session(device)
        if not hasattr(self, '_domain_sessions'):
            self._domain_sessions = {}
        return self._domain_sessions.setdefault((device.run_id, device.generation), device)

    def _domain_save(self, device):
        if device.backend == 'remote':
            self._save(device)
        else:
            (Path(device.work_dir) / 'device.json').write_text(json.dumps(device.asdict(), indent=2))

    def _domain_shell(self, device, *args):
        return self.adb(device, 'shell', shlex.join(map(str, args)), check=True).stdout.strip()

    def _domain_reverses(self, device):
        output = self.adb(device, 'reverse', '--list', check=True).stdout
        return {parts[-2]: parts[-1] for line in output.splitlines()
                if len(parts := line.split()) >= 3}

    def configure_domain_routing(self, device, domains, ports, host_port):
        from .certificates import normalize_domain
        device = self._domain_device(device)
        if device.backend == 'remote':
            self.assert_healthy(device)
        names = sorted({normalize_domain(name) for name in domains})
        requested = sorted(set(map(int, ports)))
        low = getattr(self.settings, 'device_loopback_port_min', 20000)
        high = getattr(self.settings, 'device_loopback_port_max', 20999)
        if not names or not requested:
            return
        if any(not low <= port <= high for port in requested):
            raise ValueError(f'registered domains require explicit ports in {low}-{high}')
        target = f'tcp:{int(host_port)}'
        wanted = {f'tcp:{port}': target for port in requested}
        current = self._domain_reverses(device)
        for source in wanted:
            if source in current and current[source] != device.domain_reverse_mappings.get(source):
                raise RuntimeError(f'refusing to replace foreign reverse mapping {source}')
        unchanged = (device.domain_overrides == names and device.domain_reverse_mappings == wanted
                     and all(current.get(k) == v for k, v in wanted.items()))
        if unchanged:
            return
        # Reconfigure only our route, retaining unrelated loopback mappings.
        if device.hosts_override_path or device.domain_reverse_mappings:
            self.clear_domain_routing(device)
        safe = hashlib.sha256(device.run_id.encode()).hexdigest()[:16]
        path = f'/data/local/tmp/webviewbench-hosts-{safe}'
        device.hosts_override_path = path
        self._domain_save(device)
        self._domain_shell(device, 'su', '-c',
            f'cp /system/etc/hosts {shlex.quote(path)} && chmod 0644 {shlex.quote(path)} && '
            f'mount --bind {shlex.quote(path)} /system/etc/hosts')
        for domain in names:
            line = shlex.quote(f'127.0.0.1 {domain}')
            self._domain_shell(device, 'su', '-c',
                f'grep -Fqx {line} {shlex.quote(path)} || echo {line} >> {shlex.quote(path)}')
            device.domain_overrides.append(domain)
            self._domain_save(device)
        for source, destination in wanted.items():
            device.domain_reverse_mappings[source] = destination
            self._domain_save(device)
            if device.backend == 'remote':
                self.adb(device, 'reverse', source, destination, check=True)
            else:
                self.adb(device, 'reverse', '--no-rebind', source, destination, check=True)
        actual = self._domain_reverses(device)
        if any(actual.get(k) != v for k, v in wanted.items()):
            raise RuntimeError('domain reverse mapping did not become ready')
        device.environment['domain_direct_ports'] = requested
        self._domain_save(device)
        if device.package_name:
            self._domain_shell(device, 'am', 'force-stop', '--user', '0', device.package_name)

    def clear_domain_routing(self, device):
        device = self._domain_device(device)
        current = self._domain_reverses(device)
        for source, target in list(device.domain_reverse_mappings.items()):
            if source in current:
                if current[source] != target:
                    raise RuntimeError(f'domain reverse mapping changed externally: {source}')
                self.adb(device, 'reverse', '--remove', source, check=True)
            device.domain_reverse_mappings.pop(source, None)
            self._domain_save(device)
        if device.hosts_override_path:
            path = shlex.quote(device.hosts_override_path)
            # Fail closed: never report restored hosts while the bind mount remains.
            self._domain_shell(device, 'su', '-c', f'umount /system/etc/hosts && rm -f {path}')
            device.hosts_override_path = None
        device.domain_overrides = []
        device.environment.pop('domain_direct_ports', None)
        self._domain_save(device)
