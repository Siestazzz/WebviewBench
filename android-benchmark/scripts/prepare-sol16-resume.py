#!/usr/bin/env python3
from pathlib import Path
import csv
import json
import sqlite3
import sys
import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'.deps'),str(ROOT)]
from webviewbench.batch_csv import write_test_csv

old_config=ROOT/'benchmark.deepseek-sol16.yaml'
config=yaml.safe_load(old_config.read_text())
old=Path(config['runtime']['state_root'])
new=old.with_name('deepseek-sol-review-20261107-retry02')
new.mkdir(exist_ok=True)
db=sqlite3.connect(old/'runs.sqlite3');db.row_factory=sqlite3.Row
retained=[dict(r) for r in db.execute("SELECT * FROM runs WHERE run_kind='test' AND phase='SUBMITTED'")]
retained_ids={r['task_id'] for r in retained}
with (ROOT/config['samples']).open(newline='') as stream:
    reader=csv.DictReader(stream);columns=reader.fieldnames;all_rows=list(reader)
pending=[row for row in all_rows if row['sampleid'] not in retained_ids]
csv_path=ROOT/'samples.deepseek-sol16-resume.csv'
with csv_path.open('w',newline='') as stream:
    writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader();writer.writerows(pending)
config['samples']=csv_path.name
config['runtime']['state_root']=str(new)
new_config=ROOT/'benchmark.deepseek-sol16-resume.yaml'
new_config.write_text(yaml.safe_dump(config,sort_keys=False))
batch_ids={r['batch_id'] for r in retained}
if len(batch_ids)!=1:raise RuntimeError('Unexpected retained source batches')
batch_id=batch_ids.pop()
profile=config['test_agents'][0]
tests=[]
for row in retained:
    tests.append(dict(run_id=row['id'],batch_id=batch_id,sampleid=row['task_id'],repetition=1,
        slot=row['slot'],test_agent=profile['id'],test_provider=profile['provider'],test_model=profile['model'],
        agent_exit_code='',submitted=True,started_at=row['created_at'],finished_at='',duration_seconds=''))
write_test_csv(old,batch_id,tests)
context={'config':str(old_config),'batch_id':batch_id,'state_root':str(old),'sheet':'deepseek-v4-pro',
         'source_run_ids':[r['id'] for r in retained]}
(new/'retained-batch.json').write_text(json.dumps(context,indent=2))
(new/'selection.json').write_text(json.dumps({'sampleids':[r['sampleid'] for r in all_rows],
    'retained':sorted(retained_ids),'rerun':[r['sampleid'] for r in pending],
    'review_model':'gpt-6.1-sol','review_mode':'offline_no_device','review_authoritative':True},indent=2))
print(json.dumps({'retained_submissions':len(retained),'pending_tests':len(pending),
                  'new_config':str(new_config),'state_root':str(new)}))
