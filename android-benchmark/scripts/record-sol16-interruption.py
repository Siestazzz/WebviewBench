#!/usr/bin/env python3
"""Persist operational outcomes of the user-stopped batch; leave scores intact."""
from pathlib import Path
from datetime import datetime,timezone
import csv
import json
import sqlite3
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'.deps'),str(ROOT)]
from webviewbench.state import StateStore
from webviewbench.models import RunPhase
import docker

STATE=Path('/HDD/d3008/WebViewBench/deepseek-sol-review-20261107')
store=StateStore(STATE/'runs.sqlite3')
db=sqlite3.connect(STATE/'runs.sqlite3')
db.row_factory=sqlite3.Row
rows=[dict(r) for r in db.execute('SELECT id,task_id,phase,error,agent_started_at,batch_id FROM runs ORDER BY created_at')]
for row in rows:
    if row['phase'] not in ('FAILED','SUBMITTED','COMPLETED'):
        store.transition(row['id'],RunPhase.FAILED,error='Stopped by user after shared ADB server fatal; no grading performed')
        row['phase']='FAILED'
        row['error']='Stopped by user after shared ADB server fatal; no grading performed'
client=docker.from_env(timeout=30)
run_ids={r['id'] for r in rows}
removed=[]
for network in client.networks.list():
    if (network.attrs.get('Labels') or {}).get('webviewbench.run_id') in run_ids:
        network.reload()
        if network.attrs.get('Containers'):
            raise RuntimeError('Run network still has containers: '+network.name)
        network.remove()
        removed.append(network.name)
with (STATE/'interrupted-results.csv').open('w',newline='') as stream:
    writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
    writer.writeheader();writer.writerows(rows)
summary={'at':datetime.now(timezone.utc).isoformat(),'event':'user_stopped_and_cleaned',
    'samples':len(rows),'model_started':sum(bool(r['agent_started_at']) for r in rows),
    'judge_started':False,'review_started':False,'workbook_scores_changed':False,
    'removed_run_networks':removed,
    'adb_fatal':'2026-11-07 09:40:02.972 pid 637631: handle_packet disallowed connect to tcp:21607 from 10.162.146.11:42037',
    'avd_failure':'Added network preflight ran before service proxy startup; curl failed before model start'}
(STATE/'interruption.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False))
(STATE/'workflow-status.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False))
print(json.dumps(summary,ensure_ascii=False))
