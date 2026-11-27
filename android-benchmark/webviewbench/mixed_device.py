"""Route each task/device to its backend while keeping one state and slot space."""
from .device import HostEmulatorBackend
from .remote_device import RemoteDevicePoolBackend
from .certificates import CertificateManager
from .remote_certificates import RemoteCertificateManager


class MixedDeviceBackend:
    def __init__(self, settings):
        self.settings = settings
        self.avd = HostEmulatorBackend(settings)
        self.remote = RemoteDevicePoolBackend(settings, slot_offset=settings.avd_parallel)
        self.base_home = self.avd.base_home

    def allocate(self, run_id, generation, slot, task):
        backend = self.remote if task.device_backend == 'remote' else self.avd
        if task.device_backend == 'avd' and not 0 <= slot < self.settings.avd_parallel:
            raise ValueError('AVD task assigned outside the AVD slot range')
        return backend.allocate(run_id, generation, slot, task)

    def prepare_base(self):
        return self.avd.prepare_base()

    def remove_network(self, name):
        return self.avd.remove_network(name)

    def __getattr__(self, name):
        # All these operations take a concrete DeviceRecord as their first arg.
        if name not in {'adb', 'destroy', 'wait_ready', 'configure_reverse_proxy',
                        'configure_domain_routing', 'clear_domain_routing',
                        'grant_grader_access', 'revoke_agent_access', 'verify_fixed_ca'}:
            raise AttributeError(name)
        def dispatch(device, *args, **kwargs):
            backend = self.remote if device.backend == 'remote' else self.avd
            return getattr(backend, name)(device, *args, **kwargs)
        return dispatch


class MixedCertificateManager(CertificateManager):
    def __init__(self, state_root, backend, proxy_port_base, ca_dir):
        super().__init__(state_root, backend, proxy_port_base)
        self.remote = RemoteCertificateManager(state_root, backend, proxy_port_base, ca_dir)

    def register_and_install(self, run_id, device, domain):
        if device.backend == 'remote':
            return self.remote.register_and_install(run_id, device, domain)
        return super().register_and_install(run_id, device, domain)

    def register_loopback_and_install(self, run_id, device):
        if device.backend == 'remote':
            return self.remote.register_loopback_and_install(run_id, device)
        return super().register_loopback_and_install(run_id, device)
