#!/usr/bin/env python3
"""Retry failed/missing Judge attempts once, using only database lifecycle state."""
from pathlib import Path
import fcntl
import json
import os
import runpy
import sqlite3

m=runpy.run_path(str(Path(__file__).with_name('deepseek-sol16-workflow.py')),run_name='judge_recovery')
state=m['STATE']

def pending():
    chosen=m['selected_test_sources']()
    with sqlite3.connect(state/'runs.sqlite3') as db:
        latest={source:(run,phase) for source,run,phase in db.execute(
            "SELECT source_run_id,id,phase FROM runs WHERE run_kind='judge' ORDER BY created_at,id")}
    return [row for row in chosen.values() if row['phase']=='SUBMITTED'
            and latest.get(row['id'],('', 'MISSING'))[1] in ('FAILED','MISSING')]

class Probe:
    def poll(self):return None

with (state/'workflow.lock').open('a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
    status=json.loads((state/'workflow-status.json').read_text())
    if status['event']!='ready_for_sol_review':raise RuntimeError('Normal workflow has not completed')
    rows=pending()
    groups={}
    for row in rows:groups.setdefault(row['batch_id'],[]).append(row['id'])
    m['report']('judge_recovery_planned',samples=[r['task_id'] for r in rows],attempt_limit=1)
    for batch,sources in groups.items():
        if not m['snapshot']('judge-recovery-preflight',Probe()):
            m['stage']('cleanup')
            m['record_pause']('device_unreachable_after_reconnect')
            raise SystemExit(76)
        m['stage']('judge',batch,*sources,log_suffix='-recovery-'+batch)
        if m['stage']('cleanup'):
            m['report']('needs_attention',stage='judge_recovery_cleanup')
            raise SystemExit(1)
    remaining=pending()
    report={'attempted':len(rows),'remaining_failed_or_missing':[r['task_id'] for r in remaining]}
    (state/'judge-recovery-summary.json').write_text(json.dumps(report,indent=2))
    m['report']('ready_for_sol_review',**report)
