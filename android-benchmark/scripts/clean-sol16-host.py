#!/usr/bin/env python3
"""Release only interrupted batch host resources, preserving submissions."""
from pathlib import Path
import json
import os
import signal
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'.deps'),str(ROOT)]
from webviewbench.config import BenchmarkConfig
from webviewbench.orchestrator import Orchestrator
from webviewbench.models import DeviceRecord,RunPhase
config=BenchmarkConfig.load(Path(os.environ.get('WVB_RUN_CONFIG',str(ROOT/'benchmark.deepseek-sol16.yaml'))))
o=Orchestrator(config.settings())
root=o.settings.state_root
ids={p.name for p in (root/'runs').iterdir()}

for run_id in ids:
    run=o.state.get_run(run_id)
    if run.get('device') and run['device'].get('backend')=='avd':
        device=DeviceRecord(**run['device'])
        if Path(device.work_dir).resolve().is_relative_to(root/'runs'):
            o.devices.destroy(device)
            o.state.set_device(run_id,None)
    if run['phase'] not in ('SUBMITTED','COMPLETED','FAILED'):
        o.state.transition(run_id,RunPhase.FAILED,error=os.environ.get('WVB_STOP_REASON','Interrupted for wireless-debugging network-change recovery'))

# Terminate authenticated run-scoped helpers, including ones whose handles were
# owned by the interrupted parent process. No unrelated ADB server is stopped.
for proc in Path('/proc').iterdir():
    if not proc.name.isdigit():continue
    try:
        words=(proc/'cmdline').read_bytes().split(b'\0')
        text=b' '.join(words).decode(errors='replace')
    except OSError:continue
    if not any(name in text for name in ('service_proxy.py','adb_proxy.py','loopback_proxy.py','tcp_relay.py')):continue
    owned=str(root) in text
    if not owned and 'adb_proxy.py' in text:
        owned=any(('172.' in text and ('--target-port '+str(p)) in text)
                  for p in range(o.settings.adb_server_port_base,o.settings.adb_server_port_base+o.settings.avd_parallel))
        if not owned:
            owned=any('--serial '+p.endpoint in text for p in config.runtime.remote_devices)
    if owned:
        try:os.kill(int(proc.name),signal.SIGTERM)
        except ProcessLookupError:pass
        print('stopped_helper',proc.name,flush=True)
for network in o.devices.avd.docker.networks.list():
    if (network.attrs.get('Labels') or {}).get('webviewbench.run_id') in ids:
        network.reload()
        if not network.attrs.get('Containers'):network.remove()
print('host_cleanup_done',flush=True)
