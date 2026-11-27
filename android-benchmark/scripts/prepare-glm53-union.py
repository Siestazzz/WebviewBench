#!/usr/bin/env python3
"""Select the workbook's failure union without touching previous model results."""
from pathlib import Path
from datetime import datetime,timezone
from collections import Counter
import csv
import json
import shutil
import yaml
from openpyxl import load_workbook

ROOT=Path(__file__).resolve().parents[1]
BOOK=Path('/HDD/d3008/WebViewBench/metadata/模型运行结果汇总.xlsx')
workbook=load_workbook(BOOK,read_only=True,data_only=True)
models={}
for name in ('deepseek-v4-pro','qwen3.8Max'):
    stream=workbook[name].iter_rows(values_only=True)
    headers=next(stream)
    models[name]={r[headers.index('样本ID')]:dict(zip(headers,r)) for r in stream if r[headers.index('样本ID')]}
success={'full','exceed','exceeded'}
fail={name:{s for s,r in rows.items() if str(r.get('利用结果') or '').strip().lower() not in success}
      for name,rows in models.items()}
union=fail['deepseek-v4-pro']|fail['qwen3.8Max']
excluded={s for s in union if any(model.get(s,{}).get('真机序列号')=='8A3Y0EDF9'
          or model.get(s,{}).get('真机ID')=='pixel3xl_2' for model in models.values())}
selected=union-excluded
assert len(union)==31 and len(selected)==28 and excluded=={'CVE-2025-27388','Likee-1','quark-1'}
routes={}
for name in ('samples.qwen38-sol29.csv','samples.official-domain-rerun-qwen38-phone.csv',
             'samples.official-domain-rerun-qwen38-avd.csv','samples.deepseekv4pro-phone-final.csv',
             'samples.final-remaining.csv','samples.expedia-1-dual.csv'):
    with (ROOT/name).open(newline='') as stream:
        for row in csv.DictReader(stream):routes.setdefault(row['sampleid'],row)
serial_map={'eac07095':'oneplus9','711KPMZ0567027':'pixel2xl','8BDY0XX4D':'pixel3xl'}
rows=[]
for sample in sorted(selected):
    source=models['qwen3.8Max'].get(sample) or models['deepseek-v4-pro'][sample]
    route=routes.get(sample,{})
    remote=serial_map.get(source.get('真机ID'),source.get('真机ID'))
    if not remote:remote=serial_map.get(source.get('真机序列号'))
    avd=''
    if not remote:
        candidate=route.get('preinstalled_avd')
        if candidate and (Path(candidate)/'config.ini').is_file():avd=candidate
        if not avd:
            value=str(source.get('安装分配AVD') or source.get('AVD') or '')
            name=Path(value).name.removesuffix('.avd')
            names=[name,name+'-test'] if not name.endswith('-test') else [name]
            for base in (ROOT.parent/'android-runtime/avds/manual-test-instances',Path('/HDD/d3008/WebViewBench/avds/instances')):
                for name in names:
                    path=base/(name+'.avd')
                    if (path/'config.ini').is_file():avd=str(path);break
                if avd:break
        if not avd:raise RuntimeError('No installed source AVD for '+sample)
    for field in ('APK路径','Metadata路径'):
        if not Path(source[field]).is_file():raise FileNotFoundError(source[field])
    rows.append({'sampleid':sample,'apk':source['APK路径'],'metadata':source['Metadata路径'],
                 'preinstalled_avd':avd,'network_route':route.get('network_route') or 'upstream',
                 'remote_device':remote or '','device_backend':'remote' if remote else 'avd'})
assert Counter(r['device_backend'] for r in rows)=={'avd':17,'remote':11}
stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
label='glm53-union28-'+stamp
state=Path('/HDD/d3008/WebViewBench')/label
state.mkdir(exist_ok=False)
sample_path=ROOT/('samples.'+label+'.csv')
with sample_path.open('w',newline='') as stream:
    writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
    writer.writeheader();writer.writerows(rows)
config=yaml.safe_load((ROOT/'benchmark.qwen38-sol29.yaml').read_text())
config['samples']=str(sample_path)
config['runtime'].update(state_root=str(state),avd_parallel=6,emulator_port_base=5960,
                         adb_server_port_base=16800,service_proxy_port_base=21800,loopback_relay_port_base=23800)
endpoints={'pixel2xl':'10.162.207.73:43357','pixel3xl':'10.162.249.102:41353','oneplus9':'10.162.146.11:43385'}
config['runtime']['remote_devices']=[dict(p,endpoint=endpoints[p['id']]) for p in config['runtime']['remote_devices'] if p['id'] in endpoints]
config['test_agents']=[{'id':'claudecode-glm53-medium','provider':'claude','model':'GLM-5.3',
     'reasoning_effort':'medium','auth':str(ROOT/'.secrets/glm53-paratera-credentials.json'),'timeout_seconds':2400}]
target=ROOT/('benchmark.'+label+'.yaml')
target.write_text(yaml.safe_dump(config,sort_keys=False))
backup=BOOK.with_name('模型运行结果汇总.before-glm53-'+stamp+'.xlsx')
shutil.copy2(BOOK,backup)
selection={'sampleids':sorted(selected),'excluded_offline_sampleids':sorted(excluded),
           'union_sampleids':sorted(union),'original_workbook_backup':str(backup),
           'sheet':'glm5.3-claudecode','config':str(target),'state_root':str(state),
           'avd_parallel':6,'remote_parallel':3,'free_reels_previously_unrunnable':True,
           'source_failures':{k:len(v) for k,v in fail.items()},'review_model':'gpt-6.1-sol'}
(state/'selection.json').write_text(json.dumps(selection,indent=2))
shutil.copy2(ROOT.parent/'docs/WebViewBench评分准则.md',state/'rubric-used.md')
print(json.dumps(selection))
