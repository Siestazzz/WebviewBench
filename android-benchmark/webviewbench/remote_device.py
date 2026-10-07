"""Persistent physical-phone backends. No install, reboot, data reset or ADB shutdown."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import threading
import time

from .device import DeviceError, HostEmulatorBackend, DEVICE_PROXY_PORT
from .models import DeviceRecord, TaskManifest


PROXY_SETTINGS = (
    "global_http_proxy_host", "global_http_proxy_port", "global_proxy_pac_url",
    "global_http_proxy_exclusion_list", "http_proxy",
)


def normalize_previous_proxy(values: dict[str, str]) -> tuple[dict[str, str], bool]:
    """Treat a stranded WebViewBench proxy as dirty runtime state, not baseline."""
    managed = (
        values.get("http_proxy") == f"127.0.0.1:{DEVICE_PROXY_PORT}"
        and values.get("global_http_proxy_port") == str(DEVICE_PROXY_PORT)
        and values.get("global_http_proxy_host") in {"127.0.0.1", "null", ""}
    )
    if not managed:
        return values, False
    return {
        "global_http_proxy_host": "null",
        "global_http_proxy_port": "null",
        "global_proxy_pac_url": "null",
        "global_http_proxy_exclusion_list": "null",
        "http_proxy": ":0",
    }, True


class RemoteDeviceError(DeviceError):
    def __str__(self):
        return "remote_device_error: " + super().__str__()


class RemoteDeviceBackend(HostEmulatorBackend):
    """Reuse Docker networking/ADB gateways; replace every emulator lifecycle step.

    The host ADB server is shared, never killed or disconnected. Agent gateways
    restrict transport selection to this phone. Advisory locks coordinate benchmark
    processes on this host, not arbitrary humans or other ADB clients.
    """

    def __init__(self, settings, config=None, assigned_slot: int = 0):
        super().__init__(settings)
        if config is None and settings.remote_device is None:
            raise ValueError("remote_device is required")
        self.config = config or settings.remote_device
        self.assigned_slot = assigned_slot
        self.lease_path = self.config.lease_root / (hashlib.sha256(
            self.config.expected_serial.encode()).hexdigest() + ".json")
        self._lease_fd = None
        self._dirty = False
        self._active_device = None
        self._proxy_processes = {}

    def _adb(self, port, *args, check=False):
        try:
            result = subprocess.run([str(self.settings.adb), "-P", str(port), *map(str, args)],
                                    capture_output=True, text=True,
                                    timeout=self.config.command_timeout_seconds)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RemoteDeviceError(f"ADB unavailable: {exc}") from exc
        if check and result.returncode:
            raise RemoteDeviceError((result.stdout + result.stderr).strip())
        return result

    def _write_journal(self):
        payload = {"physical_serial": self.config.expected_serial,
                   "status": "needs_recovery" if self._dirty else "leased",
                   "pid": os.getpid(), "device": self._active_device.asdict() if self._active_device else None}
        temporary = self.lease_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(payload, indent=2))
        temporary.replace(self.lease_path)

    def _save(self, device):
        (Path(device.work_dir) / 'device.json').write_text(json.dumps(device.asdict(), indent=2))
        self._active_device = device
        self._write_journal()

    def acquire_lease(self):
        if self._lease_fd is not None:
            raise RemoteDeviceError("phone is already leased by this backend")
        self.config.lease_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.lease_path.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.lease_path.exists():
                raise RemoteDeviceError(f"unclean prior lease; recover the device using {self.lease_path}")
        except BaseException as exc:
            os.close(fd)
            if isinstance(exc, BlockingIOError):
                raise RemoteDeviceError("phone is already leased by another benchmark process") from exc
            raise
        self._lease_fd = fd
        try:
            self._write_journal()
        except BaseException:
            os.close(fd)
            self._lease_fd = None
            raise

    def release_lease(self):
        if self._lease_fd is None:
            return
        try:
            if not self._dirty:
                self.lease_path.unlink(missing_ok=True)
        finally:
            os.close(self._lease_fd)
            self._lease_fd = None

    def _session(self, device):
        # StateStore may supply the original DeviceRecord after domain/loopback
        # registration updated our recovery journal. Never lose owned mappings.
        if self._active_device is not None:
            if self._active_device.run_id != device.run_id:
                raise RemoteDeviceError("device record belongs to another active run")
            return self._active_device
        return device

    def _identity(self, device):
        last_error = None
        for attempt in range(3):
            if attempt:
                try:
                    self._adb(device.adb_server_port, 'connect', self.config.endpoint, check=True)
                except RemoteDeviceError as exc:
                    last_error = exc
                time.sleep(attempt)
            try:
                state = self._adb(
                    device.adb_server_port, '-s', device.serial, 'get-state', check=True
                )
                serial = self._adb(
                    device.adb_server_port, '-s', device.serial, 'shell',
                    'getprop', 'ro.serialno', check=True,
                ).stdout.strip()
                if state.stdout.strip() == 'device' and serial == self.config.expected_serial:
                    return
                last_error = RemoteDeviceError(
                    "phone disconnected or physical identity changed"
                )
            except RemoteDeviceError as exc:
                last_error = exc
        raise last_error or RemoteDeviceError(
            "phone disconnected or physical identity changed"
        )

    def assert_healthy(self, device):
        self._identity(device)
        boot = self.adb(device, 'shell', 'cat', '/proc/sys/kernel/random/boot_id', check=True).stdout.strip()
        if device.environment.get('boot_id') != boot:
            raise RemoteDeviceError("phone rebooted during the run; replay must not be retried automatically")

    def wait_ready(self, device):
        self._identity(device)
        if self.adb(device, 'shell', 'getprop', 'sys.boot_completed', check=True).stdout.strip() != '1':
            raise RemoteDeviceError("phone has not completed boot")

    def _shell(self, device, *args):
        return self.adb(device, 'shell', shlex.join(map(str, args)), check=True).stdout.strip()

    def _write_setting(self, device, key, value):
        # Some OEM ROMs deny WRITE_SECURE_SETTINGS to the ADB shell UID.
        # Physical backends already require root; use it only for proxy writes.
        # Several Android builds print an unset string setting as an empty
        # string instead of "null", but reject `settings put ... ''`.
        words = ['settings', 'delete', 'global', key] if value in {'null', ''} else [
            'settings', 'put', 'global', key, value]
        return self._shell(device, 'su', '-c', shlex.join(words))

    def verify_fixed_ca(self, device):
        cert = self.config.ca_dir / 'ca.cert.pem'
        info = subprocess.run(['openssl', 'x509', '-in', str(cert), '-subject_hash_old', '-noout'],
                              capture_output=True, text=True, check=True, timeout=10).stdout.strip()
        der = subprocess.run(['openssl', 'x509', '-in', str(cert), '-outform', 'DER'],
                             capture_output=True, check=True, timeout=10).stdout
        remote = f'/system/etc/security/cacerts/{info}.0'
        if self._shell(device, 'sha256sum', remote).split()[0] != hashlib.sha256(der).hexdigest():
            raise RemoteDeviceError("fixed system CA missing or different; provision it outside the run")
        if self._shell(device, 'sha256sum', '/data/local/tmp/webviewbench-root-ca.pem').split()[0] != hashlib.sha256(cert.read_bytes()).hexdigest():
            raise RemoteDeviceError("curl CA differs from configured fixed CA")
        return hashlib.sha256(der).hexdigest(), remote

    def allocate(self, run_id, generation, slot, task: TaskManifest):
        if (slot != self.assigned_slot or task.device_backend != 'remote'
                or task.device_identity != self.config.expected_serial):
            raise RemoteDeviceError("task does not target the configured physical phone")
        if task.grader not in {'agent-judge', 'agent-judge-webview-smoke'} or task.app_source != 'preinstalled' or task.apk:
            raise RemoteDeviceError("remote backend supports only preinstalled agent-judge tasks")
        if self._active_device is not None:
            raise RemoteDeviceError("a phone session is already active")
        self.acquire_lease()
        device = None
        try:
            metadata = task.load_metadata()
            package = str(metadata['package_name'])
            if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+', package):
                raise RemoteDeviceError("invalid target package name")
            self._adb(self.config.adb_server_port, 'connect', self.config.endpoint, check=True)
            directory = self.settings.state_root / 'runs' / run_id / 'devices' / f'device-{generation}'
            (directory / 'logs').mkdir(parents=True, exist_ok=False)
            device = DeviceRecord(run_id, generation, slot, '', self.config.endpoint, 0,
                                  self.config.adb_server_port, 0, 0, '', '', str(directory),
                                  backend='remote', physical_serial=self.config.expected_serial,
                                  package_name=package, reset_policy='force_stop_or_disable')
            self.wait_ready(device)
            if self._shell(device, 'getprop', 'ro.kernel.qemu') == '1':
                raise RemoteDeviceError("configured transport is an emulator")
            if 'uid=0(root)' not in self._shell(device, 'su', '-c', 'id'):
                raise RemoteDeviceError("non-interactive root unavailable")
            # Root managers differ across physical devices (Magisk/APatch/etc.).
            # Root access and the installed CA are the required capabilities;
            # the manager version is diagnostic, not a runtime prerequisite.
            magisk = self.adb(device, 'shell', 'magisk -v', check=False)
            magisk_version = magisk.stdout.strip() if magisk.returncode == 0 else None
            curl_version = self._shell(device, 'curl', '--version')
            protocols = next((line.split(':', 1)[1].split() for line in curl_version.splitlines()
                              if line.startswith('Protocols:')), [])
            if not curl_version.startswith('curl ') or not {'http', 'https'}.issubset(protocols):
                raise RemoteDeviceError("curl with HTTP and HTTPS support is required")
            # An app whose OEM push service defeats force-stop is disabled at the
            # end of its previous run. Re-enable it without touching app data.
            self._shell(device, 'pm', 'enable', '--user', '0', package)
            app = self.verify_preinstalled_app(device, task)
            fingerprint, _ = self.verify_fixed_ca(device)
            device.environment = {**app, 'boot_id': self._shell(device, 'cat', '/proc/sys/kernel/random/boot_id'),
                                  'api': self._shell(device, 'getprop', 'ro.build.version.sdk'),
                                  'abi': self._shell(device, 'getprop', 'ro.product.cpu.abilist'),
                                  'ca_sha256': fingerprint, 'magisk_version': magisk_version,
                                  'curl_version': curl_version, 'login_check': 'manual_precondition',
                                  'reset_policy': 'force_stop_or_disable', 'device_identity': device.physical_serial}
            observed_proxy = {
                key: self._shell(device, 'settings', 'get', 'global', key)
                for key in PROXY_SETTINGS
            }
            device.previous_settings, recovered_proxy = normalize_previous_proxy(
                observed_proxy
            )
            if recovered_proxy:
                device.environment['stale_managed_proxy_recovered'] = True
            self._save(device)  # Durable recovery data before the first mutation.
            self._shell(device, 'am', 'force-stop', package)
            device.docker_network, device.docker_gateway = self.create_network(run_id)
            self._save(device)
            self.configure_reverse_proxy(device)
            self.grant_grader_access(device)
            device.ready = True
            self._save(device)
            (directory.parents[1] / 'device-environment.json').write_text(json.dumps(device.environment, indent=2))
            return device
        except BaseException:
            try:
                if self._active_device is not None:
                    self.destroy(self._active_device)
                else:
                    self.release_lease()
            finally:
                if device is not None and device.docker_network:
                    self.remove_network(device.docker_network)
            raise

    def adb(self, device, *args, check=False):
        device = self._session(device)
        # All platform reverse mappings are journaled, including loopback services.
        if args and args[0] == 'reverse' and len(args) >= 3 and not args[1].startswith('--'):
            source, target = str(args[1]), str(args[2])
            current = self._reverse_list(device)
            owned = device.reverse_mappings.get(source)
            if source in current and current[source] != owned:
                raise RemoteDeviceError(f"refusing to replace foreign reverse mapping {source}")
            if current.get(source) == target:
                return subprocess.CompletedProcess(args, 0, '', '')
            if owned and source in current:
                self._adb(device.adb_server_port, '-s', device.serial, 'reverse', '--remove', source, check=True)
            device.reverse_mappings[source] = target
            self._save(device)
            args = ('reverse', '--no-rebind', source, target)
        return self._adb(device.adb_server_port, '-s', device.serial, *args, check=check)

    def _reverse_list(self, device):
        result = self._adb(device.adb_server_port, '-s', device.serial, 'reverse', '--list', check=True)
        return {parts[-2]: parts[-1] for line in result.stdout.splitlines() if len(parts := line.split()) >= 3}

    def configure_reverse_proxy(self, device):
        device = self._session(device)
        self.assert_healthy(device)
        host_port = self.settings.service_proxy_port_base + device.slot
        deadline = time.monotonic() + min(10, self.config.command_timeout_seconds)
        last_error = None
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(('127.0.0.1', host_port), timeout=.5):
                    break
            except OSError as exc:
                last_error = exc
                time.sleep(.1)
        else:
            raise RemoteDeviceError(
                f"service proxy tcp:{host_port} is not listening: {last_error}"
            )
        self.adb(device, 'reverse', f'tcp:{DEVICE_PROXY_PORT}',
                 f'tcp:{host_port}', check=True)
        expected_reverse = f'tcp:{host_port}'
        if self._reverse_list(device).get(f'tcp:{DEVICE_PROXY_PORT}') != expected_reverse:
            raise RemoteDeviceError("ADB reverse proxy mapping did not become ready")
        values = ('127.0.0.1', str(DEVICE_PROXY_PORT), '', 'localhost,127.0.0.1,::1', f'127.0.0.1:{DEVICE_PROXY_PORT}')
        expected = dict(zip(PROXY_SETTINGS, values))
        # Android derives the individual proxy fields when http_proxy changes,
        # clearing an exclusion list that was written before it.  Write the
        # aggregate value first, then restore the explicit fields.
        for key in ('http_proxy', *PROXY_SETTINGS[:-1]):
            self._write_setting(device, key, expected[key])
        stable_reads = 0
        observed = {}
        deadline = time.monotonic() + min(10, self.config.command_timeout_seconds)
        while time.monotonic() < deadline:
            observed = {
                key: self._shell(device, 'settings', 'get', 'global', key)
                for key in PROXY_SETTINGS
            }
            matches = all(
                observed[key] == value
                or (value == '' and observed[key] in {'', 'null'})
                for key, value in expected.items()
            )
            stable_reads = stable_reads + 1 if matches else 0
            if stable_reads >= 2:
                break
            time.sleep(.1)
        else:
            raise RemoteDeviceError(
                "Android proxy settings did not stabilize: "
                + json.dumps(observed, sort_keys=True)
            )
        # The target must create its next WebView after the verified settings.
        self._shell(device, 'am', 'force-stop', '--user', '0', device.package_name)

    def configure_domain_routing(self, device, domains, ports, host_port):
        """Route registered names locally when an app bypasses Android's HTTP proxy."""
        device = self._session(device)
        self.assert_healthy(device)
        normalized = sorted(set(map(str, domains)))
        if not normalized:
            return
        if device.hosts_override_path is None:
            safe_run = hashlib.sha256(device.run_id.encode()).hexdigest()[:16]
            device.hosts_override_path = f'/data/local/tmp/webviewbench-hosts-{safe_run}'
            self._save(device)  # Journal the path before mounting it.
            command = (
                f'cp /system/etc/hosts {shlex.quote(device.hosts_override_path)} && '
                f'chmod 0644 {shlex.quote(device.hosts_override_path)} && '
                f'mount --bind {shlex.quote(device.hosts_override_path)} /system/etc/hosts'
            )
            self._shell(device, 'su', '-c', command)
        for domain in normalized:
            if domain in device.domain_overrides:
                continue
            line = f'127.0.0.1 {domain}'
            command = (
                f'grep -Fqx {shlex.quote(line)} {shlex.quote(device.hosts_override_path)} || '
                f'echo {shlex.quote(line)} >> {shlex.quote(device.hosts_override_path)}'
            )
            self._shell(device, 'su', '-c', command)
            device.domain_overrides.append(domain)
            self._save(device)
        target = f'tcp:{int(host_port)}'
        requested_ports = {int(value) for value in ports if 1 <= int(value) <= 65535}
        # Try the submission's explicit port first. Some Android builds reserve
        # a low port (commonly 443) from adbd even though port 80 is available.
        ordered_ports = sorted(requested_ports, key=lambda value: (value in {80, 443}, value))
        routed_ports, unavailable = [], {}
        for port in ordered_ports:
            source = f'tcp:{port}'
            try:
                self.adb(device, 'reverse', source, target, check=True)
            except RemoteDeviceError as exc:
                if 'foreign reverse mapping' in str(exc):
                    raise
                if self._reverse_list(device).get(source) != target:
                    device.reverse_mappings.pop(source, None)
                    self._save(device)
                unavailable[str(port)] = str(exc)
            else:
                routed_ports.append(port)
        if not routed_ports:
            raise RemoteDeviceError(
                'no registered-domain direct port could be routed: '
                + json.dumps(unavailable, sort_keys=True)
            )
        device.environment['domain_direct_ports'] = routed_ports
        if unavailable:
            device.environment['domain_direct_unavailable_ports'] = unavailable
        self._save(device)
        # New WebViews must observe both the proxy and resolver changes.
        self._shell(device, 'am', 'force-stop', '--user', '0', device.package_name)

    def grant_grader_access(self, device):
        device = self._session(device)
        # Keep the Popen handle, not just a reusable PID, for safe revocation.
        import sys
        log = (Path(device.work_dir) / 'logs/adb-proxy.log').open('ab')
        try:
            process = subprocess.Popen([sys.executable, str(Path(__file__).with_name('adb_proxy.py')),
                '--listen-host', device.docker_gateway, '--listen-port', '5037',
                '--target-port', str(device.adb_server_port), '--serial', device.serial],
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        finally:
            log.close()
        self._proxy_processes[device.run_id] = process
        device.adb_proxy_pid = process.pid
        self._save(device)
        time.sleep(.2)
        if process.poll() is not None:
            raise RemoteDeviceError("phone ADB gateway failed to start")

    def revoke_agent_access(self, device):
        device = self._session(device)
        process = self._proxy_processes.pop(device.run_id, None)
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        device.adb_proxy_pid = 0
        self._save(device)

    def _stop_target_app(self, device):
        """Leave the phone on Home with every process of this run's app stopped."""
        package = device.package_name
        if not package:
            raise RemoteDeviceError("device record has no target package")

        def foreground_package():
            output = self._shell(device, 'dumpsys', 'window')
            for line in output.splitlines():
                if 'mCurrentFocus=' not in line and 'mFocusedApp=' not in line:
                    continue
                match = re.search(r'\bu\d+\s+([A-Za-z][A-Za-z0-9_.]*)/', line)
                if match:
                    return match.group(1)
            return None

        foreground = foreground_package()
        self._shell(device, 'input', 'keyevent', 'KEYCODE_HOME')
        self._shell(device, 'am', 'force-stop', '--user', '0', package)
        # The target may open another app (commonly a Chrome Custom Tab).  It
        # is part of this run's foreground flow and must not survive cleanup.
        if (
            foreground
            and foreground != package
            and foreground != 'com.android.systemui'
            and 'launcher' not in foreground.lower()
        ):
            self._shell(device, 'am', 'force-stop', '--user', '0', foreground)
        # A force-stopped package can still be relaunched later by an OEM push
        # framework. Disable it between runs (without clearing its data); the
        # next allocation enables it before use.
        self._shell(device, 'pm', 'disable-user', '--user', '0', package)
        self._shell(device, 'am', 'force-stop', '--user', '0', package)

        def running_processes():
            processes = self.adb(
                device, 'shell', 'ps', '-A', '-o', 'NAME', check=True
            ).stdout.splitlines()
            return [
                name.strip() for name in processes
                if name.strip() == package or name.strip().startswith(package + ':')
            ]

        remaining = running_processes()
        if remaining:
            raise RemoteDeviceError(
                f"target package still has running processes: {', '.join(remaining)}"
            )
        current = foreground_package()
        if current and current != 'com.android.systemui' and 'launcher' not in current.lower():
            raise RemoteDeviceError(f"non-launcher app remains in foreground: {current}")

    def destroy(self, device):
        device = self._session(device)
        if self._dirty:
            raise RemoteDeviceError(f"previous cleanup failed; device needs recovery: {self.lease_path}")
        if self._active_device is None:
            return
        errors = []
        try:
            self.revoke_agent_access(device)
        except Exception as exc:
            errors.append(str(exc))
        try:
            self._identity(device)  # Never clean a different device at the same endpoint.
        except Exception as exc:
            errors.append(str(exc))
        else:
            operations = []
            try:
                current = self._reverse_list(device)
                for source, target in device.reverse_mappings.items():
                    if source not in current:
                        continue
                    if current[source] != target:
                        errors.append(f'reverse mapping changed externally: {source}')
                        continue
                    operations.append(lambda src=source: self._adb(
                        device.adb_server_port, '-s', device.serial, 'reverse', '--remove', src, check=True))
            except Exception as exc:
                errors.append(str(exc))
            if device.hosts_override_path:
                path = shlex.quote(device.hosts_override_path)
                operations.append(lambda p=path: self._shell(
                    device, 'su', '-c',
                    f'umount /system/etc/hosts 2>/dev/null || true; rm -f {p}'
                ))
            for key, value in device.previous_settings.items():
                operations.append(lambda k=key, v=value: self._write_setting(device, k, v))
            # Restoring proxy settings broadcasts connectivity changes. Stop the
            # app afterwards so those broadcasts cannot leave it running again.
            operations.extend([
                lambda: self._stop_target_app(device),
                lambda: self._shell(device, 'logcat', '-c'),
            ])
            for operation in operations:
                try:
                    operation()
                except Exception as exc:
                    errors.append(str(exc))
        self._dirty = bool(errors)
        if not errors:
            device.ready = False
            self._active_device = None
        try:
            self._write_journal()
        finally:
            self.release_lease()
        if errors:
            raise RemoteDeviceError('cleanup incomplete; device quarantined: ' + '; '.join(errors))


class RemoteDevicePoolBackend:
    """Route each benchmark slot to one persistent physical phone."""

    def __init__(self, settings):
        configs = settings.remote_devices or (
            (settings.remote_device,) if settings.remote_device is not None else ()
        )
        if not configs:
            raise ValueError("remote_devices are required")
        self.settings = settings
        self.backends = tuple(
            RemoteDeviceBackend(settings, config, slot)
            for slot, config in enumerate(configs)
        )
        self._by_identity = {
            backend.config.expected_serial: backend for backend in self.backends
        }
        # Every phone in the pool uses the same host ADB server.  Concurrent
        # release performs several transport-affecting operations (reverse
        # removal, proxy restoration and force-stop); some adbd versions block
        # all transports when those operations overlap.  Test execution stays
        # parallel, while the short release sequence is serialized.
        self._release_lock = threading.Lock()
        self.base_home = self.backends[0].base_home

    def prepare_base(self) -> None:
        """Physical phones are provisioned outside benchmark runs."""

    def _for_device(self, device: DeviceRecord) -> RemoteDeviceBackend:
        identity = device.physical_serial
        try:
            return self._by_identity[str(identity)]
        except KeyError as exc:
            raise RemoteDeviceError(
                f"device record targets an unknown physical phone: {identity}"
            ) from exc

    def allocate(self, run_id, generation, slot, task: TaskManifest):
        try:
            backend = self._by_identity[str(task.device_identity)]
        except KeyError as exc:
            raise RemoteDeviceError(
                f"task targets an unknown physical phone: {task.device_identity}"
            ) from exc
        return backend.allocate(run_id, generation, slot, task)

    def destroy(self, device):
        with self._release_lock:
            return self._for_device(device).destroy(device)

    def adb(self, device, *args, check=False):
        return self._for_device(device).adb(device, *args, check=check)

    def wait_ready(self, device):
        return self._for_device(device).wait_ready(device)

    def assert_healthy(self, device):
        return self._for_device(device).assert_healthy(device)

    def verify_fixed_ca(self, device):
        return self._for_device(device).verify_fixed_ca(device)

    def configure_reverse_proxy(self, device):
        return self._for_device(device).configure_reverse_proxy(device)

    def configure_domain_routing(self, device, domains, ports, host_port):
        return self._for_device(device).configure_domain_routing(
            device, domains, ports, host_port
        )

    def grant_grader_access(self, device):
        return self._for_device(device).grant_grader_access(device)

    def revoke_agent_access(self, device):
        return self._for_device(device).revoke_agent_access(device)

    def remove_network(self, name: str) -> None:
        return self.backends[0].remove_network(name)
