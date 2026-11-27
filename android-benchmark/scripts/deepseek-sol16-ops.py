#!/usr/bin/env python3
"""Scoped environment checks and lifecycle wrapper for the selected rerun."""
from pathlib import Path
import concurrent.futures
import fcntl
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / '.deps'), str(ROOT)]
from webviewbench.config import BenchmarkConfig

CONFIG = Path(os.environ.get('WVB_RUN_CONFIG',str(ROOT/'benchmark.deepseek-sol16.yaml')))
LOCK = threading.Lock()

def adb(phone, *args, check=True):
    result = subprocess.run([str(ROOT.parent.parent.parent / 'languages/Android/Sdk/platform-tools/adb'),
        '-P', str(phone.adb_server_port), '-s', phone.endpoint, *map(str,args)],
        capture_output=True, text=True, timeout=20)
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.strip()

def shell(phone, *args):
    return adb(phone, 'shell', shlex.join(map(str,args)))

def cleanup(phone, packages=(), sleep=False):
    journal = phone.lease_root / (hashlib.sha256(phone.expected_serial.encode()).hexdigest()+'.json')
    phone.lease_root.mkdir(parents=True,exist_ok=True)
    with journal.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        if shell(phone,'getprop','ro.serialno') != phone.expected_serial:
            raise RuntimeError('physical serial mismatch: '+phone.id)
        saved = json.loads(journal.read_text()) if journal.exists() else {}
        if saved.get('pid'):
            try: os.kill(int(saved['pid']),0)
            except ProcessLookupError: pass
            else: raise RuntimeError('old journal owner still running: '+phone.id)
        device = saved.get('device') or {}
        shell(phone,'input','keyevent','KEYCODE_WAKEUP')
        shell(phone,'wm','dismiss-keyguard')
        for attempt in range(3):
            try:
                window = shell(phone,'dumpsys','window')
                break
            except (RuntimeError,subprocess.TimeoutExpired):
                if attempt==2:raise
                time.sleep(1)
        match = re.search(r'mCurrentFocus=.*?\bu\d+\s+([\w.]+)/',window)
        targets = set(packages) | {device.get('package_name')}
        if match and 'launcher' not in match[1].lower() and match[1]!='com.android.systemui':
            targets.add(match[1])
        shell(phone,'input','keyevent','KEYCODE_HOME')
        for package in filter(None,targets):
            shell(phone,'am','force-stop','--user','0',package)
        # All selected phones are idle and explicitly assigned to this batch.
        # Baseline proxy and its known manual mihomo reverse must be reset.
        reverse = adb(phone,'reverse','--list')
        owned = device.get('reverse_mappings',{})
        for line in reverse.splitlines():
            pieces = line.split()
            if len(pieces)<3: continue
            source,target=pieces[-2:]
            if owned.get(source)==target or (source in ('tcp:19000','tcp:8181') and target=='tcp:7897'):
                adb(phone,'reverse','--remove',source)
            else:
                raise RuntimeError('unrecognized reverse mapping on '+phone.id+': '+source+' '+target)
        if device.get('hosts_override_path'):
            mounts=shell(phone,'cat','/proc/mounts')
            if any(len(p.split())>1 and p.split()[1]=='/system/etc/hosts' for p in mounts.splitlines()):
                shell(phone,'su','-c','umount /system/etc/hosts')
        for key,value in [('http_proxy',':0'),('global_http_proxy_host',None),
                          ('global_http_proxy_port','0'),('global_proxy_pac_url',None),
                          ('global_http_proxy_exclusion_list',None)]:
            words=['settings','delete','global',key] if value is None else ['settings','put','global',key,value]
            shell(phone,'su','-c',shlex.join(words))
        for package in filter(None,targets):
            shell(phone,'am','force-stop','--user','0',package)
        adb(phone,'logcat','-c')
        if shell(phone,'settings','get','global','http_proxy') not in ('null','',':0'):
            raise RuntimeError('proxy cleanup did not verify')
        if adb(phone,'reverse','--list'):
            raise RuntimeError('reverse cleanup did not verify')
        if journal.exists():
            archive=phone.lease_root/'recovered'
            archive.mkdir(exist_ok=True)
            journal.rename(archive/(journal.stem+'-'+str(time.time_ns())+'.json'))
        if sleep: shell(phone,'input','keyevent','KEYCODE_SLEEP')
        return {'device':phone.id,'identity':phone.expected_serial,'endpoint':phone.endpoint,'clean':True}

def network(phone):
    data={'device':phone.id,'route':shell(phone,'ip','route')}
    if 'uid=0(root)' not in shell(phone,'su','-c','id'):
        raise RuntimeError('root missing')
    for key,url in [('domestic','https://www.baidu.com'),('external','https://www.example.com')]:
        # Probe reachability only. The framework separately validates its fixed CA.
        data[key]=shell(phone,'curl','-k','--noproxy','*','-sS','-o','/dev/null',
            '--max-time','10','-w','%{http_code} %{time_total}',url)
        if data[key].split()[0] not in ('200','301','302'):
            raise RuntimeError('network probe failed: '+str(data))
    return data

def preflight(config):
    from webviewbench.remote_device import RemoteDeviceBackend
    from webviewbench.models import DeviceRecord
    from webviewbench.run import AgentJob,task_for_job
    settings=config.settings()
    report=[]
    # Serialize transport-affecting operations on the shared ADB server.
    for phone in settings.remote_devices:
        selected=[s for s in config.samples if s.remote_device_id==phone.id]
        packages=[json.loads(s.metadata.read_text())['package_name'] for s in selected]
        entry=cleanup(phone,packages)
        entry['network']=network(phone)
        backend=RemoteDeviceBackend(settings,phone)
        record=DeviceRecord('preflight',0,0,'',phone.endpoint,0,phone.adb_server_port,0,0,'','',
            str(settings.state_root),backend='remote',physical_serial=phone.expected_serial)
        entry['fixed_ca']=backend.verify_fixed_ca(record)[0]
        entry['apps']=[]
        for sample in selected:
            task=task_for_job(config,AgentJob(sample,config.test_agents[0],1))
            app=backend.verify_preinstalled_app(record,task)
            if 'package:'+app['package'] in shell(phone,'pm','list','packages','-d','--user','0',app['package']).splitlines():
                raise RuntimeError('target app disabled: '+app['package'])
            entry['apps'].append({'sampleid':sample.sampleid,**app})
        report.append(entry)
        print(json.dumps(entry,ensure_ascii=False),flush=True)
    (settings.state_root/'preflight.json').write_text(json.dumps(report,indent=2,ensure_ascii=False))

def run_stage(stage,batch=None,sources=()):
    import webviewbench.run as runner
    from webviewbench.remote_device import RemoteDeviceBackend
    from webviewbench.device import HostEmulatorBackend
    from webviewbench.orchestrator import Orchestrator
    if stage=='test':
        from quota_error_guard import quota_error,tail
        original_test=runner._run_test_one
        def guarded_test(orchestrator,config,job,batch_id,slot):
            marker=config.runtime.state_root/'quota-reached.json'
            if marker.exists():
                task=runner.task_for_job(config,job)
                run_id,_=orchestrator.create_run(task,slot,job.snapshot(batch_id),run_kind='test',
                    batch_id=batch_id,profile_id=job.test_agent.id)
                orchestrator.fail_and_cleanup(run_id,'paused_quota_not_started')
                return runner.TestRunResult(run_id,batch_id,job.sample.sampleid,slot,
                    job.test_agent.id,job.test_agent.provider,job.test_agent.model,job.repetition,
                    20,False,'paused_quota_not_started')
            result=original_test(orchestrator,config,job,batch_id,slot)
            if job.test_agent.provider in ('qodercn','claude'):
                log=config.runtime.state_root/'runs'/result.run_id/'logs/agent-console.log'
                if quota_error(tail(log)):
                    with LOCK:
                        marker.write_text(json.dumps({'reason':'provider_quota_exhausted',
                            'run_id':result.run_id,'sampleid':job.sample.sampleid,'at':time.time()}))
            return result
        runner._run_test_one=guarded_test
    original=RemoteDeviceBackend.allocate
    def allocate(self,*args,**kwargs):
        task=args[3] if len(args)>3 else kwargs['task']
        with LOCK:
            cleanup(self.config,[task.load_metadata()['package_name']])
        return original(self,*args,**kwargs)
    RemoteDeviceBackend.allocate=allocate
    # Each AVD is cloned fresh. Clear startup logs before returning it.
    # Network probing must wait until start_practice has started the proxy.
    avd_allocate=HostEmulatorBackend.allocate
    def allocate_avd(self,*args,**kwargs):
        device=avd_allocate(self,*args,**kwargs)
        try:
            self.adb(device,'shell','am','force-stop',device.package_name,check=True)
            self.adb(device,'logcat','-c',check=True)
            return device
        except BaseException:
            self.destroy(device)
            self.remove_network(device.docker_network)
            raise
    HostEmulatorBackend.allocate=allocate_avd
    start_practice=Orchestrator.start_practice
    def checked_practice(self,run_id,task):
        device=start_practice(self,run_id,task)
        command=shlex.join(['curl','-k','-sS','-o','/dev/null','--max-time','15',
                           '-w','%{http_code} %{time_total}','https://www.example.com'])
        try:
            result=self.devices.adb(device,'shell',command,check=True)
            if result.stdout.strip().split()[0] not in ('200','301','302'):
                raise RuntimeError('Device proxy-path HTTPS probe failed')
            entry={'run_id':run_id,'serial':device.serial,'https':result.stdout.strip(),
                   'timestamp':time.time()}
            with LOCK:
                with (self.settings.state_root/'device-network-checks.jsonl').open('a') as stream:
                    stream.write(json.dumps(entry)+'\n')
            self.devices.adb(device,'logcat','-c',check=True)
            return device
        except BaseException:
            self.fail_and_cleanup(run_id,'Network preflight failed before model start')
            raise
    Orchestrator.start_practice=checked_practice
    argv=[stage,'--config',str(CONFIG)]
    if batch: argv+=['--batch',batch]
    for source in sources:argv+=['--source-run-id',source]
    runner.main(argv)

if __name__=='__main__':
    config=BenchmarkConfig.load(CONFIG)
    action=sys.argv[1]
    if action=='preflight': preflight(config)
    elif action=='cleanup':
        errors=[]
        for phone in config.runtime.remote_devices:
            try:
                selected=[s for s in config.samples if s.remote_device_id==phone.id]
                packages=[json.loads(s.metadata.read_text())['package_name'] for s in selected]
                print(json.dumps(cleanup(phone,packages,sleep=True)),flush=True)
            except Exception as error:
                errors.append({'device':phone.id,'error':str(error)})
                print(json.dumps(errors[-1]),flush=True)
        if errors:sys.exit(1)
    else: run_stage(action,sys.argv[2] if len(sys.argv)>2 else None,sys.argv[3:])
