#!/usr/bin/env python3
from pathlib import Path
from datetime import datetime,timezone
import csv
import json
import shutil
import yaml
from openpyxl import load_workbook

ROOT=Path(__file__).resolve().parents[1]
STATE=Path('/HDD/d3008/WebViewBench/qwen38-sol-review-20261107')
WORKBOOK=Path('/HDD/d3008/WebViewBench/metadata/模型运行结果汇总.xlsx')
EXCLUDED={'qimao-1','fanqiexiaoshuo-1','txxw-1','realtor-1','dainikbhaskar-1',
          'CVE-2023-43481','Likee-1','ctrip-1'}
book=load_workbook(WORKBOOK,read_only=True,data_only=True)
it=iter(book['qwen3.8Max'].iter_rows(values_only=True));headers=next(it)
selected=[]
for values in it:
    row=dict(zip(headers,values));sample=row.get('样本ID')
    if sample and sample not in EXCLUDED and str(row.get('利用结果') or '').strip().lower() not in {'full','exceed','exceeded'}:
        selected.append(row)
if len(selected)!=29:raise RuntimeError('Expected 29 remaining Qwen failures, got '+str(len(selected)))
routes={}
for name in ['samples.official-domain-rerun-qwen38-phone.csv','samples.official-domain-rerun-qwen38-avd.csv',
             'samples.deepseek-sol16.csv','samples.qwen38max-technical-8.csv']:
    with (ROOT/name).open(newline='') as stream:
        for row in csv.DictReader(stream):routes.setdefault(row['sampleid'],row.get('network_route','upstream'))
selected.sort(key=lambda d:(str(d.get('在哪台真机') or d.get('AVD') or ''),str(d['样本ID'])))
rows=[]
for row in selected:
    remote=row.get('真机ID')
    avd=''
    if not remote:
        name=row['AVD']
        candidates=[ROOT.parent/'android-runtime/avds/manual-test-instances'/(name+'.avd'),
                    Path('/HDD/d3008/WebViewBench/avds/instances')/(name+'.avd')]
        avd=str(next((p for p in candidates if (p/'config.ini').is_file()),''))
        if not avd:raise FileNotFoundError('AVD '+name)
    for key in ['APK路径','Metadata路径']:
        if not Path(row[key]).is_file():raise FileNotFoundError(row[key])
    rows.append(dict(sampleid=row['样本ID'],apk=row['APK路径'],metadata=row['Metadata路径'],
        preinstalled_avd=avd,network_route=routes.get(row['样本ID'],'upstream'),
        remote_device=remote or '',device_backend='remote' if remote else 'avd'))
csv_path=ROOT/'samples.qwen38-sol29.csv'
with csv_path.open('w',newline='') as stream:
    writer=csv.DictWriter(stream,fieldnames=['sampleid','apk','metadata','preinstalled_avd','network_route','remote_device','device_backend'])
    writer.writeheader();writer.writerows(rows)
config=yaml.safe_load((ROOT/'benchmark.deepseek-sol16.yaml').read_text())
qwen=yaml.safe_load((ROOT/'benchmark.qwen38max-technical-8.yaml').read_text())
config['samples']=csv_path.name
config['test_agents']=qwen['test_agents']
config['runtime'].update(state_root=str(STATE),emulator_port_base=5920,adb_server_port_base=16700,
    service_proxy_port_base=21700,loopback_relay_port_base=23700)
target=ROOT/'benchmark.qwen38-sol29.yaml'
target.write_text(yaml.safe_dump(config,sort_keys=False))
STATE.mkdir(exist_ok=True)
stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
backup=WORKBOOK.with_name('模型运行结果汇总.before-qwen29-'+stamp+'.xlsx')
shutil.copy2(WORKBOOK,backup)
(STATE/'selection.json').write_text(json.dumps({'sampleids':[r['sampleid'] for r in rows],
    'excluded':sorted(EXCLUDED),'original_workbook_backup':str(backup),'sheet':'qwen3.8Max',
    'review_model':'gpt-6.1-sol','review_mode':'offline_no_device','merge_policy':'best_of_two'},indent=2,ensure_ascii=False))
shutil.copy2(ROOT.parent/'docs/WebViewBench评分准则.md',STATE/'rubric-used.md')
print(json.dumps({'samples':len(rows),'avd':sum(r['device_backend']=='avd' for r in rows),
    'remote':sum(r['device_backend']=='remote' for r in rows),'config':str(target),'state':str(STATE)},ensure_ascii=False))
