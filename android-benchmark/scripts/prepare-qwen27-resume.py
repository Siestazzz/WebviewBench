#!/usr/bin/env python3
"""Keep completed runs and defer only the disconnected phone's two samples."""
from pathlib import Path
import csv
import json
import yaml
import sys
import sqlite3

ROOT=Path(__file__).resolve().parents[1]
config=yaml.safe_load((ROOT/'benchmark.qwen38-sol29.yaml').read_text())
with (ROOT/config['samples']).open(newline='') as stream:
    reader=csv.DictReader(stream)
    fields=reader.fieldnames
    all_rows=list(reader)
blocked={'pixel3xl_2'}
if '--also-skip-pixel3xl' in sys.argv:blocked.add('pixel3xl')
deferred=[row['sampleid'] for row in all_rows if row['remote_device'] in blocked]
rows=[row for row in all_rows if row['remote_device'] not in blocked]
assert len(rows)==(25 if len(blocked)==2 else 27)
sample_path=ROOT/f'samples.qwen38-sol{len(rows)}-resume.csv'
with sample_path.open('w',newline='') as stream:
    writer=csv.DictWriter(stream,fieldnames=fields)
    writer.writeheader();writer.writerows(rows)
config['samples']=str(sample_path)
config['runtime']['remote_devices']=[p for p in config['runtime']['remote_devices'] if p['id'] not in blocked]
path=ROOT/f'benchmark.qwen38-sol{len(rows)}-resume.yaml'
path.write_text(yaml.safe_dump(config,sort_keys=False))
state=Path(config['runtime']['state_root'])
with sqlite3.connect(state/'runs.sqlite3') as db:
    saved=[{'sampleid':s,'run_id':r,'batch_id':b} for s,r,b in db.execute(
        "SELECT task_id,id,batch_id FROM runs WHERE run_kind='test' AND phase='SUBMITTED'") if s in deferred]
selection={'sampleids':[r['sampleid'] for r in rows],'deferred_sampleids':deferred,
           'offline_review_additional_submissions':saved,'deferred_devices':sorted(blocked),
           'reason':'User deferred disconnected phones; preserve submissions and review them offline',
           'config':str(path),'state_root':config['runtime']['state_root']}
(Path(config['runtime']['state_root'])/'resume-selection.json').write_text(json.dumps(selection,indent=2))
print(json.dumps(selection))
