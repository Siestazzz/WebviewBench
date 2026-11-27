#!/usr/bin/env python3
"""Prepare only the two resource/API-interrupted samples; retain all history."""
from pathlib import Path
from datetime import datetime,timezone
import csv
import json
import shutil
import yaml

ROOT=Path(__file__).resolve().parents[1]
stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
label='qwen38-api2-'+stamp
state=Path('/HDD/d3008/WebViewBench')/label
state.mkdir(exist_ok=False)
with (ROOT/'samples.qwen38-sol29.csv').open(newline='') as stream:
    reader=csv.DictReader(stream)
    fields=reader.fieldnames
    rows=[row for row in reader if row['sampleid'] in {
        'CVE-2025-27388','BUGCROWD-bf6f1ebf-df4f-410c-aaf0-e25b373b2f75'}]
assert len(rows)==2
sample_path=ROOT/('samples.'+label+'.csv')
with sample_path.open('w',newline='') as stream:
    writer=csv.DictWriter(stream,fieldnames=fields)
    writer.writeheader();writer.writerows(rows)
config=yaml.safe_load((ROOT/'benchmark.qwen38-sol29.yaml').read_text())
config['samples']=str(sample_path)
config['runtime']['state_root']=str(state)
endpoints={'pixel3xl':'10.162.249.102:41353','pixel3xl_2':'10.162.218.81:37461'}
phones=[]
for phone in config['runtime']['remote_devices']:
    if phone['id'] in endpoints:
        phones.append(dict(phone,endpoint=endpoints[phone['id']]))
assert len(phones)==2
config['runtime']['remote_devices']=phones
target=ROOT/('benchmark.'+label+'.yaml')
target.write_text(yaml.safe_dump(config,sort_keys=False))
workbook=Path('/HDD/d3008/WebViewBench/metadata/模型运行结果汇总.xlsx')
backup=workbook.with_name('模型运行结果汇总.before-api2-'+stamp+'.xlsx')
shutil.copy2(workbook,backup)
selection={'sampleids':[r['sampleid'] for r in rows],
           'sol_review_sampleids':[r['sampleid'] for r in rows]+['Shopee-1'],
           'historical_state_root':'/HDD/d3008/WebViewBench/qwen38-sol-review-20261107',
           'original_workbook_backup':str(backup),'sheet':'qwen3.8Max',
           'config':str(target),'state_root':str(state),'merge_policy':'best_of_two'}
(state/'selection.json').write_text(json.dumps(selection,indent=2))
shutil.copy2(ROOT.parent/'docs/WebViewBench评分准则.md',state/'rubric-used.md')
print(json.dumps(selection))
