#!/usr/bin/env python3
"""Exercise proxy allocate/release without starting an agent or exploit."""
from pathlib import Path
from dataclasses import replace
import concurrent.futures
import json
import shlex
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'.deps'),str(ROOT)]
from webviewbench.config import BenchmarkConfig
from webviewbench.orchestrator import Orchestrator
from webviewbench.run import AgentJob,task_for_job

config=BenchmarkConfig.load(ROOT/'benchmark.deepseek-sol16.yaml')
settings=replace(config.settings(),state_root=config.runtime.state_root/'lifecycle-check')
settings.state_root.mkdir(parents=True,exist_ok=True)
orchestrator=Orchestrator(settings)

def check(index,phone):
    sample=next(s for s in config.samples if s.remote_device_id==phone.id)
    task=task_for_job(config,AgentJob(sample,config.test_agents[0],1))
    run_id,_=orchestrator.create_run(task,settings.avd_parallel+index,run_kind='environment-check')
    try:
        device=orchestrator.start_practice(run_id,task)
        command=shlex.join(['curl','-k','-sS','-o','/dev/null','--max-time','12',
                           '-w','%{http_code} %{time_total}','https://www.example.com'])
        result=orchestrator.devices.adb(device,'shell',command,check=True)
        if result.stdout.strip().split()[0] not in ('200','301','302'):
            raise RuntimeError('HTTPS failed: '+result.stdout.strip())
        print(json.dumps({'device':phone.id,'stage':'network','result':result.stdout.strip()}),flush=True)
    finally:
        orchestrator.fail_and_cleanup(run_id,'Environment-only lifecycle check completed; no agent started')
    current=orchestrator.state.get_run(run_id)
    if current.get('device') or 'cleanup failed:' in (current.get('error') or ''):
        raise RuntimeError('Incomplete environment cleanup on '+phone.id+': '+str(current.get('error')))
    print(json.dumps({'device':phone.id,'stage':'cleanup','ok':True}),flush=True)

if __name__=='__main__':
    for cycle in range(2):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures=[pool.submit(check,i,p) for i,p in enumerate(settings.remote_devices)]
            for future in futures: future.result()
        print('lifecycle_cycle_passed',cycle+1,flush=True)
