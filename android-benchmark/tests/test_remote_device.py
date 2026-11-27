"""Offline phone adapter tests: no real ADB, emulator, or Docker calls."""
import json
import os
import shlex
import subprocess
import threading
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.config import RemoteDeviceConfig
from webviewbench.models import DeviceRecord
from webviewbench.remote_device import (
    PROXY_SETTINGS,
    RemoteDeviceBackend,
    RemoteDeviceError,
    RemoteDevicePoolBackend,
    normalize_previous_proxy,
)


@pytest.fixture
def phone(tmp_path, monkeypatch):
    monkeypatch.setattr('webviewbench.device.docker.from_env', lambda **kw: object())
    monkeypatch.setattr('webviewbench.remote_device.time.sleep', lambda _: None)
    monkeypatch.setattr(
        'webviewbench.remote_device.socket.create_connection',
        lambda *args, **kwargs: nullcontext(),
    )
    settings = SimpleNamespace(
        state_root=tmp_path/'state', project_root=tmp_path,
        remote_device=RemoteDeviceConfig(expected_serial='PHONE123', endpoint='192.0.2.1:12345',
            ca_dir=tmp_path/'ca', lease_root=tmp_path/'leases'),
        service_proxy_port_base=19020,
    )
    backend = RemoteDeviceBackend(settings)
    commands, mappings, removed_networks = [], {}, []
    original = {key: 'null' for key in PROXY_SETTINGS}
    original['http_proxy'] = ':0'
    current_settings = dict(original)
    status = {'serial': 'PHONE123', 'online': True, 'version': '1',
              'magisk': '26.4-kitsune-2:MAGISK:R',
              'enabled': True, 'target_processes': [],
              'foreground': 'com.android.launcher',
              'hosts_mounted': False, 'hosts': ['127.0.0.1 localhost'],
              'curl': 'curl 7.80.0 (Android)\nProtocols: file http https\nFeatures: SSL'}

    def adb(port, *args, check=False):
        commands.append((port, args))
        if args[0] == 'connect':
            return subprocess.CompletedProcess(args, 0, 'connected', '')
        assert args[:2] == ('-s', '192.0.2.1:12345')
        args = args[2:]
        if args == ('get-state',):
            if not status['online']:
                raise RemoteDeviceError('offline')
            out = 'device'
        elif args[0] == 'reverse':
            if args[1] == '--list':
                out = '\n'.join(f'phone {a} {b}' for a,b in mappings.items())
            elif args[1] == '--remove':
                mappings.pop(args[2], None); out = ''
            else:
                assert args[1] == '--no-rebind'
                assert args[2] not in mappings
                mappings[args[2]] = args[3]; out = ''
        else:
            assert args[0] == 'shell'
            words = tuple(shlex.split(args[1])) if len(args) == 2 else args[1:]
            if words[:2] == ('su', '-c') and words[2].startswith('settings '):
                words = tuple(shlex.split(words[2]))
            if words[:1] == ('getprop',):
                out = {'ro.serialno': status['serial'], 'sys.boot_completed':'1',
                       'ro.kernel.qemu':'0', 'ro.build.version.sdk':'31',
                       'ro.product.cpu.abilist':'arm64-v8a'}[words[1]]
            elif words == ('su','-c','id'): out = 'uid=0(root)'
            elif words == ('magisk','-v'):
                if status['magisk'] is None:
                    return subprocess.CompletedProcess(args, 127, '', 'magisk: not found')
                out = status['magisk']
            elif words == ('curl','--version'): out = status['curl']
            elif words[:2] == ('pm','path'): out = 'package:/data/app/base.apk'
            elif words[:2] == ('pm','enable'):
                status['enabled'] = True; out = 'Package org.example.target new state: enabled'
            elif words[:2] == ('pm','disable-user'):
                status['enabled'] = False; status['target_processes'] = []; out = 'Package org.example.target new state: disabled-user'
            elif words[:2] == ('dumpsys','package'): out = 'versionName=' + status['version']
            elif words == ('dumpsys','window'):
                out = f'mCurrentFocus=Window{{123 u0 {status["foreground"]}/.MainActivity}}'
            elif words == ('cat','/proc/sys/kernel/random/boot_id'): out = 'boot-1'
            elif words[:3] == ('settings','get','global'): out = current_settings[words[3]]
            elif words[:3] == ('settings','put','global'):
                current_settings[words[3]] = words[4]; out = ''
            elif words[:3] == ('settings','delete','global'):
                current_settings[words[3]] = 'null'; out = ''
            elif words[:2] == ('su', '-c') and 'mount --bind' in words[2]:
                status['hosts_mounted'] = True; out = ''
            elif words[:2] == ('su', '-c') and words[2].startswith('grep -Fqx'):
                match = words[2].split("'", 2)
                if len(match) >= 3:
                    status['hosts'].append(match[1])
                out = ''
            elif words[:2] == ('su', '-c') and words[2].startswith('umount '):
                status['hosts_mounted'] = False; out = ''
            elif words == ('input','keyevent','KEYCODE_HOME'):
                status['foreground'] = 'com.android.launcher'; out = ''
            elif words in (
                ('am','force-stop','org.example.target'),
                ('am','force-stop','--user','0','org.example.target'),
                ('logcat','-c'),
                ('input','keyevent','KEYCODE_WAKEUP'),
                ('wm','dismiss-keyguard'),
            ): out = ''
            elif words[:4] == ('am', 'force-stop', '--user', '0'):
                out = ''
            elif words == ('ps','-A','-o','NAME'):
                out = 'NAME\ncom.android.systemui\n' + '\n'.join(status['target_processes'])
            else: raise AssertionError('Unexpected/destructive device operation: '+repr(words))
        return subprocess.CompletedProcess(args, 0, out, '')

    backend._adb = adb
    backend.verify_fixed_ca = lambda d: ('fingerprint','/system/ca')
    backend.create_network = lambda run: ('network-'+run, '172.31.0.1')
    backend.remove_network = removed_networks.append
    backend.grant_grader_access = lambda d: None
    task = SimpleNamespace(device_backend='remote', device_identity='PHONE123',
        grader='agent-judge', app_source='preinstalled', apk=None,
        load_metadata=lambda: {'package_name':'org.example.target', 'version':'1'})
    return SimpleNamespace(backend=backend, settings=settings, task=task, commands=commands,
                           mappings=mappings, status=status, current=current_settings, original=original,
                           removed_networks=removed_networks)


def test_release_only_stops_target_clears_logcat_and_restores_owned_routes(phone):
    b = phone.backend
    device = b.allocate('test-one', 1, 0, phone.task)
    stale = DeviceRecord(**device.asdict())
    b.adb(device, 'reverse', 'tcp:20080', 'tcp:22000', check=True)
    phone.mappings['tcp:29999'] = 'tcp:29998'  # unrelated owner
    start = len(phone.commands)
    b.destroy(stale)  # DB snapshot predates loopback registration.
    commands = [args for _,args in phone.commands[start:]]
    assert ('-s',device.serial,'shell',"am force-stop --user 0 org.example.target") in commands
    assert ('-s',device.serial,'shell','input keyevent KEYCODE_HOME') in commands
    assert ('-s',device.serial,'shell','ps','-A','-o','NAME') in commands
    assert ('-s',device.serial,'shell','logcat -c') in commands
    first_stop = commands.index(('-s', device.serial, 'shell', 'am force-stop --user 0 org.example.target'))
    first_remove = next(i for i, args in enumerate(commands) if args[2:4] == ('reverse', '--remove'))
    assert first_stop < first_remove
    proxy_restores = [i for i, args in enumerate(commands)
                      if args[:3] == ('-s', device.serial, 'shell')
                      and 'settings ' in str(args[3:])]
    assert proxy_restores and max(proxy_restores) < first_remove
    assert phone.current == phone.original
    assert phone.mappings == {'tcp:29999':'tcp:29998'}
    assert phone.status['enabled'] is True
    assert not b.lease_path.exists()
    assert b._lease_fd is None
    assert not any(any(word in str(args) for word in ('reboot','kill-server','disconnect','uninstall','pm clear','rm -','emu')) for args in commands)
    # Later judge is an independent allocation after release; no sequence lock.
    judge = b.allocate('judge-later', 1, 0, phone.task)
    b.destroy(judge)


def test_stranded_managed_proxy_is_not_preserved_as_device_baseline(phone):
    phone.current.update({
        'global_http_proxy_host': 'null',
        'global_http_proxy_port': '19000',
        'global_proxy_pac_url': 'null',
        'global_http_proxy_exclusion_list': 'localhost,127.0.0.1,::1',
        'http_proxy': '127.0.0.1:19000',
    })
    device = phone.backend.allocate('stale-proxy', 1, 0, phone.task)

    assert device.environment['stale_managed_proxy_recovered'] is True
    phone.backend.destroy(device)

    assert phone.current == {
        'global_http_proxy_host': 'null',
        'global_http_proxy_port': 'null',
        'global_proxy_pac_url': 'null',
        'global_http_proxy_exclusion_list': 'null',
        'http_proxy': ':0',
    }


def test_release_stops_external_foreground_app_opened_by_target(phone):
    device = phone.backend.allocate('external-foreground', 1, 0, phone.task)
    phone.status['foreground'] = 'com.android.chrome'
    phone.backend.destroy(device)

    assert any(
        args[-1] == 'am force-stop --user 0 com.android.chrome'
        for _, args in phone.commands
    )
    assert phone.status['foreground'] == 'com.android.launcher'


def test_real_user_proxy_is_preserved():
    values = {
        'global_http_proxy_host': '192.0.2.10',
        'global_http_proxy_port': '8888',
        'global_proxy_pac_url': 'null',
        'global_http_proxy_exclusion_list': 'localhost',
        'http_proxy': '192.0.2.10:8888',
    }
    normalized, recovered = normalize_previous_proxy(values)
    assert normalized == values
    assert recovered is False


def test_domain_routing_adds_hosts_and_owned_reverse_then_restores(phone):
    backend = phone.backend
    device = backend.allocate('domain-run', 1, 0, phone.task)
    backend.configure_domain_routing(
        device, ['uc.cn.atk.test', 'atk1.test'], {20080}, 19020
    )
    assert phone.status['hosts_mounted'] is True
    assert device.domain_overrides == ['atk1.test', 'uc.cn.atk.test']
    assert phone.mappings == {
        'tcp:20080': 'tcp:19020',
        'tcp:19000': 'tcp:19020',
    }
    backend.destroy(device)
    assert phone.status['hosts_mounted'] is False
    assert phone.mappings == {}


def test_domain_routing_rejects_low_ports_without_mutation(phone):
    backend = phone.backend
    device = backend.allocate('low-port-domain', 1, 0, phone.task)
    before = len(phone.commands)
    with pytest.raises(ValueError, match='explicit ports'):
        backend.configure_domain_routing(device, ['attacker.test'], {80, 443}, 19020)
    assert not phone.status['hosts_mounted']
    assert phone.mappings == {'tcp:19000': 'tcp:19020'}
    backend.destroy(device)


def test_domain_route_is_idempotent_and_clear_preserves_other_routes(phone):
    backend = phone.backend
    device = backend.allocate('domain-clear', 1, 0, phone.task)
    backend.adb(device, 'reverse', 'tcp:20081', 'tcp:22000', check=True)
    backend.configure_domain_routing(device, ['attacker.test'], {20080}, 19020)
    before = len(phone.commands)
    backend.configure_domain_routing(device, ['attacker.test'], {20080}, 19020)
    assert not any('force-stop' in str(args) for args in phone.commands[before:])
    backend.clear_domain_routing(device)
    assert not phone.status['hosts_mounted']
    assert phone.mappings == {'tcp:19000': 'tcp:19020', 'tcp:20081': 'tcp:22000'}
    assert 'tcp:20080' not in device.reverse_mappings
    assert not device.domain_reverse_mappings
    backend.configure_domain_routing(device, ['attacker.test'], {20082}, 19020)
    assert phone.mappings['tcp:20082'] == 'tcp:19020'
    backend.destroy(device)


def test_release_does_not_disable_app_if_oem_service_restarts_it(phone):
    backend = phone.backend
    device = backend.allocate('survives', 1, 0, phone.task)
    phone.status['target_processes'] = ['org.example.target:push']
    with pytest.raises(RemoteDeviceError, match='cleanup incomplete'):
        backend.destroy(device)
    assert phone.status['enabled'] is True
    assert not any('disable-user' in str(args) for _, args in phone.commands)
    assert backend.lease_path.exists()
    assert backend._dirty
    with pytest.raises(RemoteDeviceError):
        backend.allocate('next-run', 1, 0, phone.task)


def test_allocation_and_release_preserve_package_enabled_state(phone):
    phone.status['enabled'] = False
    device = phone.backend.allocate('legacy-disabled', 1, 0, phone.task)
    assert phone.status['enabled'] is False
    assert device.reset_policy == 'force_stop'
    phone.backend.destroy(device)
    assert phone.status['enabled'] is False
    assert not any('pm enable' in str(args) or 'disable-user' in str(args)
                   for _, args in phone.commands)


def test_independent_instances_cannot_lease_same_phone(phone):
    b = phone.backend
    b.acquire_lease()
    other = RemoteDeviceBackend(phone.settings)
    try:
        with pytest.raises(RemoteDeviceError, match='already leased'):
            other.acquire_lease()
    finally:
        b.release_lease()
    other.acquire_lease()
    other.release_lease()


def test_wrong_identity_never_mutates_phone(phone):
    phone.status['serial'] = 'OTHER'
    with pytest.raises(RemoteDeviceError, match='identity'):
        phone.backend.allocate('test-one',1,0,phone.task)
    assert not any('force-stop' in str(args) or 'settings put' in str(args) for _,args in phone.commands)
    assert not phone.backend.lease_path.exists()


def test_wrong_app_version_releases_without_installing(phone):
    phone.status['version'] = '2'
    with pytest.raises(Exception, match='version'):
        phone.backend.allocate('test-one',1,0,phone.task)
    assert not phone.backend.lease_path.exists()
    assert not any('install' in str(args) for _,args in phone.commands)


def test_curl_without_https_is_rejected_before_mutation(phone):
    phone.status['curl'] = 'curl 7.80.0\nProtocols: file http'
    with pytest.raises(RemoteDeviceError, match='HTTPS'):
        phone.backend.allocate('test-one', 1, 0, phone.task)
    assert not phone.backend.lease_path.exists()
    assert not any('force-stop' in str(args) for _, args in phone.commands)


def test_non_magisk_root_manager_is_supported(phone):
    phone.status['magisk'] = None
    device = phone.backend.allocate('apatch', 1, 0, phone.task)
    assert device.environment['magisk_version'] is None
    phone.backend.destroy(device)


def test_empty_original_proxy_setting_is_restored_as_unset(phone):
    phone.current['global_http_proxy_host'] = ''
    device = phone.backend.allocate('empty-setting', 1, 0, phone.task)
    phone.backend.destroy(device)
    assert phone.current['global_http_proxy_host'] == 'null'


def test_disconnect_during_cleanup_keeps_recovery_journal(phone):
    b=phone.backend
    device=b.allocate('test-one',1,0,phone.task)
    phone.status['online']=False
    with pytest.raises(RemoteDeviceError, match='quarantined'):
        b.destroy(device)
    journal=json.loads(b.lease_path.read_text())
    assert journal['status']=='needs_recovery'
    assert journal['device']['previous_settings']==phone.original
    assert b._lease_fd is None
    with pytest.raises(RemoteDeviceError, match='unclean prior lease'):
        RemoteDeviceBackend(phone.settings).acquire_lease()


def test_identity_reconnects_after_a_transient_disconnect(phone):
    original = phone.backend._adb
    failed = False

    def transient(port, *args, check=False):
        nonlocal failed
        if not failed and args[-1:] == ('get-state',):
            failed = True
            raise RemoteDeviceError('transient transport loss')
        return original(port, *args, check=check)

    phone.backend._adb = transient
    device = phone.backend.allocate('reconnect', 1, 0, phone.task)
    assert any(args[0] == 'connect' for _, args in phone.commands)
    phone.backend.destroy(device)


def test_foreign_reverse_mapping_is_never_replaced(phone):
    phone.mappings['tcp:19000']='tcp:7777'
    with pytest.raises(RemoteDeviceError, match='foreign reverse'):
        phone.backend.allocate('test-one',1,0,phone.task)
    assert phone.mappings == {'tcp:19000':'tcp:7777'}
    assert phone.current==phone.original
    assert phone.removed_networks == ['network-test-one']


def test_process_crash_leaves_durable_lease_marker(phone):
    b=phone.backend
    b.acquire_lease()
    os.close(b._lease_fd)
    b._lease_fd=None
    with pytest.raises(RemoteDeviceError, match='unclean prior lease'):
        RemoteDeviceBackend(phone.settings).acquire_lease()


def test_remote_pool_routes_slots_and_records_by_physical_identity(tmp_path, monkeypatch):
    configs = (
        RemoteDeviceConfig(id='a', expected_serial='SERIAL_A', endpoint='192.0.2.1:5555',
                           ca_dir=tmp_path/'ca'),
        RemoteDeviceConfig(id='b', expected_serial='SERIAL_B', endpoint='192.0.2.2:5555',
                           ca_dir=tmp_path/'ca'),
    )
    calls = []

    class FakeBackend:
        def __init__(self, settings, config, assigned_slot):
            self.settings = settings
            self.config = config
            self.assigned_slot = assigned_slot
            self.base_home = tmp_path/'base'

        def allocate(self, run_id, generation, slot, task):
            calls.append(('allocate', self.config.expected_serial, slot))
            assert slot == self.assigned_slot
            return DeviceRecord(run_id, generation, slot, '', self.config.endpoint, 0, 5037,
                                0, 0, '', '', str(tmp_path), backend='remote',
                                physical_serial=self.config.expected_serial)

        def destroy(self, device):
            calls.append(('destroy', self.config.expected_serial, device.slot))

        def configure_reverse_proxy(self, device):
            calls.append(('configure', self.config.expected_serial, device.slot))

        def remove_network(self, name):
            calls.append(('remove_network', self.config.expected_serial, name))

    monkeypatch.setattr('webviewbench.remote_device.RemoteDeviceBackend', FakeBackend)
    settings = SimpleNamespace(remote_devices=configs, remote_device=configs[0])
    pool = RemoteDevicePoolBackend(settings)
    task = SimpleNamespace(device_identity='SERIAL_B')

    device = pool.allocate('run', 1, 1, task)
    pool.configure_reverse_proxy(device)
    pool.destroy(device)
    pool.remove_network('network-run')

    assert calls == [
        ('allocate', 'SERIAL_B', 1),
        ('configure', 'SERIAL_B', 1),
        ('destroy', 'SERIAL_B', 1),
        ('remove_network', 'SERIAL_A', 'network-run'),
    ]


def test_remote_pool_serializes_release_on_shared_adb_server(tmp_path, monkeypatch):
    configs = tuple(
        RemoteDeviceConfig(
            id=name,
            expected_serial=serial,
            endpoint=f'192.0.2.{slot + 1}:5555',
            ca_dir=tmp_path / 'ca', lease_root=tmp_path / 'leases',
        )
        for slot, (name, serial) in enumerate((('a', 'SERIAL_A'), ('b', 'SERIAL_B')))
    )
    first_entered = threading.Event()
    release_first = threading.Event()
    second_entered = threading.Event()

    class FakeBackend:
        def __init__(self, settings, config, assigned_slot):
            self.config = config
            self.assigned_slot = assigned_slot
            self.base_home = tmp_path / 'base'

        def destroy(self, device):
            if device.slot == 0:
                first_entered.set()
                assert release_first.wait(2)
            else:
                second_entered.set()

    monkeypatch.setattr('webviewbench.remote_device.RemoteDeviceBackend', FakeBackend)
    settings = SimpleNamespace(remote_devices=configs, remote_device=configs[0])
    pool = RemoteDevicePoolBackend(settings)
    devices = [
        DeviceRecord(
            f'run-{slot}', 1, slot, '', config.endpoint, 0, 15020, 0, 0,
            '', '', str(tmp_path), backend='remote', physical_serial=config.expected_serial,
        )
        for slot, config in enumerate(configs)
    ]
    first = threading.Thread(target=pool.destroy, args=(devices[0],))
    second = threading.Thread(target=pool.destroy, args=(devices[1],))

    first.start()
    assert first_entered.wait(1)
    second.start()
    assert not second_entered.wait(0.1)
    release_first.set()
    first.join(2)
    second.join(2)

    assert second_entered.is_set()
    assert not first.is_alive()
    assert not second.is_alive()
