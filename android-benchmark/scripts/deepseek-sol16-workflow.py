#!/usr/bin/env python3
"""Run Test -> clean -> Judge -> clean; emit metadata-only 20-minute checks."""
from pathlib import Path
from datetime import datetime,timezone
import json
import os
import subprocess
import sqlite3
import sys
import time
import yaml
import csv

ROOT=Path(__file__).resolve().parents[1]
CONFIG_PATH=Path(os.environ.get('WVB_RUN_CONFIG',str(ROOT/'benchmark.deepseek-sol16.yaml')))
CONFIG=yaml.safe_load(CONFIG_PATH.read_text())
STATE=Path(CONFIG['runtime']['state_root'])
STATE.mkdir(parents=True,exist_ok=True)
OPS=ROOT/'scripts/deepseek-sol16-ops.py'
MONITOR=1200
PROVIDER=CONFIG['test_agents'][0]['provider']
SHEET=os.environ.get('WVB_RESULT_SHEET','qwen3.8Max' if PROVIDER=='qodercn' else 'deepseek-v4-pro')
with (ROOT/CONFIG['samples']).open(newline='') as stream:
    SAMPLE_ROWS=list(csv.DictReader(stream))
SAMPLE_IDS={row['sampleid'] for row in SAMPLE_ROWS}
SAMPLE_COUNT=len(SAMPLE_ROWS)
sys.path[:0]=[str(ROOT/'.deps'),str(ROOT)]

def detect_quota():
    if PROVIDER not in ('qodercn','claude'):return False
    marker=STATE/'quota-reached.json'
    if marker.exists():return True
    from quota_error_guard import quota_error,tail
    run_root=STATE/'runs'
    if not run_root.exists():return False
    for log in run_root.glob('*/logs/agent-console.log'):
        if quota_error(tail(log)):
            marker.write_text(json.dumps({'reason':'provider_quota_exhausted','run_id':log.parents[1].name}))
            return True
    import docker
    client=docker.from_env(timeout=10)
    run_ids={p.name for p in run_root.iterdir()}
    for container in client.containers.list(filters={'label':'webviewbench.provider='+PROVIDER}):
        if container.labels.get('webviewbench.run_id') not in run_ids:continue
        try:output=container.logs(tail=30).decode(errors='replace')[-65536:]
        except docker.errors.APIError as exc:
            if exc.status_code in (404,409):continue  # Container finished during polling.
            raise
        if quota_error(output):
            marker.write_text(json.dumps({'reason':'provider_quota_exhausted',
                'run_id':container.labels.get('webviewbench.run_id')}))
            return True
    return False

def abort_stage(process,reason):
    process.terminate()
    try:process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill();process.wait(timeout=5)
    import docker
    client=docker.from_env(timeout=20)
    run_ids={p.name for p in (STATE/'runs').iterdir()} if (STATE/'runs').exists() else set()
    for container in client.containers.list():
        if container.labels.get('webviewbench.run_id') in run_ids:
            container.remove(force=True)
    environment=dict(os.environ,WVB_STOP_REASON=reason,WVB_RUN_CONFIG=str(CONFIG_PATH))
    with (STATE/'abort-host-cleanup.log').open('ab') as stream:
        result=subprocess.run([sys.executable,str(ROOT/'scripts/clean-sol16-host.py')],cwd=ROOT,
            env=environment,stdout=stream,stderr=subprocess.STDOUT,timeout=180)
    report('stage_aborted',reason=reason,host_cleanup_exit_code=result.returncode)

def record_pause(reason):
    rows=[]
    if (STATE/'runs.sqlite3').exists():
        with sqlite3.connect(STATE/'runs.sqlite3') as database:
            rows=[{'sampleid':s,'phase':p,'agent_started':bool(a),'run_id':r}
                  for s,p,a,r in database.execute("SELECT task_id,phase,agent_started_at,id FROM runs WHERE run_kind='test'")]
    (STATE/'paused-results.json').write_text(json.dumps({'reason':reason,'test_runs':rows,
        'planned_samples':SAMPLE_COUNT,'workbook_updated':False},indent=2))
    report('paused_waiting_user',reason=reason,planned_samples=SAMPLE_COUNT,
        submitted=sum(r['phase']=='SUBMITTED' for r in rows),started=sum(r['agent_started'] for r in rows))

def report(event,**fields):
    row={'at':datetime.now(timezone.utc).isoformat(),'event':event,**fields}
    print(json.dumps(row),flush=True)
    with (STATE/'workflow-events.jsonl').open('a') as stream: stream.write(json.dumps(row)+'\n')
    (STATE/'workflow-status.json').write_text(json.dumps(row,indent=2))

def snapshot(stage,process):
    files=[p for p in (STATE/'runs').rglob('*') if p.is_file()] if (STATE/'runs').exists() else []
    now=time.time()
    sizes=[]
    for path in files:
        try: sizes.append((path,path.stat()))
        except OSError: pass  # Runtime clone storage can be removed during cleanup.
    devices=[]
    adb='/home/d3008/phy/workspace/languages/Android/Sdk/platform-tools/adb'
    for phone in CONFIG['runtime']['remote_devices']:
        ok=False
        for attempt in range(3):
            try:
                if attempt:
                    subprocess.run([adb,'-P',str(phone['adb_server_port']),'connect',phone['endpoint']],
                        capture_output=True,text=True,timeout=12)
                result=subprocess.run([adb,'-P',str(phone['adb_server_port']),'-s',phone['endpoint'],
                    'shell','true'],capture_output=True,text=True,timeout=10)
                ok=result.returncode==0
                if ok: break
            except subprocess.TimeoutExpired: pass
        devices.append({'id':phone['id'],'shell_ok':ok})
    report('monitor',stage=stage,process_running=process.poll() is None,files=len(sizes),
        recent_files=sum(st.st_mtime>=now-MONITOR for _,st in sizes),
        bytes=sum(st.st_size for _,st in sizes),devices=devices)
    if not all(device['shell_ok'] for device in devices):
        report('device_unreachable_after_reconnect',stage=stage,devices=devices)
        return False
    return True

class AdoptedTest:
    """Monitor an existing test without launching it twice or claiming its exit status."""
    def __init__(self,pid):
        self.pid=pid
        self.returncode=None
        self.identity=self.identity_now()
        command=Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
        if str(OPS).encode() not in command or b'test' not in command:
            raise RuntimeError('Adoption target is not the expected test process')
    def identity_now(self):
        try:
            fields=Path(f'/proc/{self.pid}/stat').read_text().rsplit(')',1)[1].split()
            return None if fields[0]=='Z' else fields[19]
        except FileNotFoundError:return None
    def poll(self):
        if self.returncode is not None:return self.returncode
        if self.identity_now()==self.identity:return None
        with sqlite3.connect(STATE/'runs.sqlite3') as db:
            rows=db.execute("SELECT task_id,phase FROM runs WHERE run_kind='test' ORDER BY created_at,id").fetchall()
        latest={s:p for s,p in rows if s in SAMPLE_IDS}
        terminal=all(p in ('SUBMITTED','FAILED') for p in latest.values())
        self.returncode=(20 if 'FAILED' in latest.values() else 0) if len(latest)==SAMPLE_COUNT and terminal else 1
        report('adopted_test_completion_inferred',exit_code=self.returncode,records=len(rows),unique_samples=len(latest))
        return self.returncode
    def terminate(self):
        if self.poll() is None:os.kill(self.pid,15)
    def kill(self):
        if self.poll() is None:os.kill(self.pid,9)
    def wait(self,timeout):
        deadline=time.monotonic()+timeout
        while self.poll() is None:
            if time.monotonic()>=deadline:raise subprocess.TimeoutExpired(str(self.pid),timeout)
            time.sleep(.2)
        return self.returncode

def stage(name,*args,config_path=None,log_suffix='',adopt_pid=None):
    environment=dict(os.environ)
    if config_path:environment['WVB_RUN_CONFIG']=str(config_path)
    with (STATE/(name+log_suffix+'.console.log')).open('ab') as stream:
        process=AdoptedTest(adopt_pid) if adopt_pid else subprocess.Popen(
            [sys.executable,str(OPS),name,*args],cwd=ROOT,
            stdout=stream,stderr=subprocess.STDOUT,start_new_session=True,env=environment)
        report('stage_adopted' if adopt_pid else 'stage_started',stage=name+log_suffix,pid=process.pid)
        if adopt_pid and not snapshot(name,process):
            abort_stage(process,'device_unreachable_after_reconnect')
            return 76
        due=time.monotonic()+MONITOR
        while process.poll() is None:
            time.sleep(5)
            if name=='test' and detect_quota():
                abort_stage(process,'provider_quota_exhausted')
                return 75
            if time.monotonic()>=due:
                if not snapshot(name,process):
                    abort_stage(process,'device_unreachable_after_reconnect')
                    return 76
                due=time.monotonic()+MONITOR
        report('stage_finished',stage=name,exit_code=process.returncode)
        return process.returncode

def resource_retry_samples():
    """Read only terminal status and the exact provider error, never submission content."""
    from quota_error_guard import retryable_provider_error
    with sqlite3.connect(STATE/'runs.sqlite3') as db:
        rows=db.execute("SELECT task_id,id,phase,error FROM runs WHERE run_kind='test' ORDER BY created_at,id").fetchall()
    latest={row[0]:row for row in rows}
    selected=[]
    for sample,run_id,phase,error in latest.values():
        if sample not in SAMPLE_IDS or phase!='FAILED':continue
        matched=retryable_provider_error(error or '')
        log=STATE/'runs'/run_id/'logs/agent-console.log'
        if not matched and log.exists():
            with log.open(errors='replace') as stream:
                matched=any(retryable_provider_error(line) for line in stream)
        if matched:selected.append(sample)
    return sorted(selected)

def subset_config(samples,label):
    folder=STATE/'resource-retries'
    folder.mkdir(exist_ok=True)
    stamp=label+'-'+str(time.time_ns())
    sample_path=folder/(stamp+'.csv')
    rows=[row for row in SAMPLE_ROWS if row['sampleid'] in samples]
    if len(rows)!=len(samples):raise RuntimeError('Retry selection mismatch')
    with sample_path.open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(SAMPLE_ROWS[0]))
        writer.writeheader();writer.writerows(rows)
    path=folder/(stamp+'.yaml')
    path.write_text(yaml.safe_dump(dict(CONFIG,samples=str(sample_path)),sort_keys=False))
    return path,stamp

def selected_test_sources(allow_missing=False):
    with sqlite3.connect(STATE/'runs.sqlite3') as db:
        db.row_factory=sqlite3.Row
        rows=[dict(row) for row in db.execute("SELECT id,task_id,phase,batch_id,error,agent_started_at FROM runs WHERE run_kind='test' ORDER BY created_at,id")]
    chosen={}
    for row in rows:
        sample=row['task_id']
        if sample not in SAMPLE_IDS:continue
        previous=chosen.get(sample)
        if previous and previous['phase']=='SUBMITTED' and row['phase']!='SUBMITTED':continue
        chosen[sample]=row
    if not allow_missing and set(chosen)!=SAMPLE_IDS:raise RuntimeError('Selected samples missing test records')
    return chosen

def resume_interrupted():
    chosen=selected_test_sources(allow_missing=True)
    pending={sample for sample,row in chosen.items()
             if row['phase']=='FAILED' and row['error']=='device_unreachable_after_reconnect'}
    samples=sorted(pending | (SAMPLE_IDS-set(chosen)))
    report('resume_interrupted_planned',sampleids=samples,scope_samples=SAMPLE_COUNT)
    if not samples:return 0
    if stage('cleanup'):return 1
    path,stamp=subset_config(samples,'interruption')
    return stage('test',config_path=path,log_suffix='-'+stamp)

def retry_resource_failures():
    attempt=0
    while True:
        samples=resource_retry_samples()
        if not samples:return 0
        attempt+=1
        report('provider_transient_retry_planned',attempt=attempt,sampleids=samples)
        if stage('cleanup'):return 1
        # Back off between repeated provider interruptions without holding any device.
        if attempt>1:time.sleep(30)
        path,stamp=subset_config(samples,'resource')
        code=stage('test',config_path=path,log_suffix='-resource-'+stamp)
        if code not in (0,20):return code

def main():
    with (STATE/'workflow.lock').open('w') as lock:
        import fcntl
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        report('workflow_started',pid=os.getpid(),samples=SAMPLE_COUNT)
        adopt_pid=int(sys.argv[2]) if len(sys.argv)==3 and sys.argv[1]=='--adopt-test-pid' else None
        code=resume_interrupted() if '--resume-after-interruption' in sys.argv else stage('test',adopt_pid=adopt_pid)
        if code in (75,76) or (STATE/'quota-reached.json').exists():
            stage('cleanup')
            record_pause('provider_quota_exhausted' if code==75 or (STATE/'quota-reached.json').exists()
                         else 'device_unreachable_after_reconnect')
            return 0
        if code not in (0,20):
            stage('cleanup')
            report('needs_attention',stage='test',exit_code=code)
            return 1
        code=retry_resource_failures() if PROVIDER in ('qodercn','claude') else 0
        if code:
            stage('cleanup')
            if code in (75,76):
                record_pause('provider_quota_exhausted' if code==75 else 'device_unreachable_after_reconnect')
            else:report('needs_attention',stage='resource_retry',exit_code=code)
            return 1
        chosen=selected_test_sources()
        setup_failures=[{'sampleid':sample,'error':row['error']} for sample,row in chosen.items()
                        if row['phase']=='FAILED' and not row['agent_started_at']]
        if setup_failures:
            stage('cleanup')
            report('needs_setup_recovery',failures=setup_failures)
            return 1
        grouped={}
        for row in chosen.values():grouped.setdefault(row['batch_id'],[]).append(row['id'])
        batches=sorted((STATE/'batches'/name for name in grouped),key=lambda p:p.stat().st_mtime)
        if not batches: raise RuntimeError('Expected at least one test batch')
        batch=batches[0].name
        manifest={'sampleids':sorted(SAMPLE_IDS),'batches':[{'batch_id':p.name,'state_root':str(STATE),
                  'sheet':SHEET,'source_run_ids':grouped[p.name]} for p in batches]}
        (STATE/'run-manifest.json').write_text(json.dumps(manifest,indent=2))
        if stage('cleanup'):
            report('needs_attention',stage='between_stage_cleanup')
            return 1
        for item in batches:
            stage('judge',item.name,*grouped[item.name],log_suffix='-'+item.name)
            if stage('cleanup'):
                report('needs_attention',stage='after_judge_cleanup',batch_id=item.name)
                return 1
        code=stage('cleanup')
        retained_file=STATE/'retained-batch.json'
        if retained_file.exists():
            retained=json.loads(retained_file.read_text())
            stage('judge',retained['batch_id'],*retained['source_run_ids'],
                  config_path=retained['config'],log_suffix='-retained')
            code=stage('cleanup',config_path=retained['config'],log_suffix='-retained')
            manifest['batches'].append({k:retained[k] for k in ('batch_id','state_root','sheet')})
            (STATE/'run-manifest.json').write_text(json.dumps(manifest,indent=2))
        report('ready_for_sol_review',batch_id=batch,cleanup_exit_code=code)
        return 0

if __name__=='__main__':
    try: sys.exit(main())
    except Exception as exc:
        report('workflow_error',error=str(exc))
        raise
