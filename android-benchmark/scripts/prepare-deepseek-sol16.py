#!/usr/bin/env python3
"""Prepare the user-selected DeepSeek rerun without changing benchmark code."""
from pathlib import Path
import csv
import json
import yaml

ROOT = Path(__file__).resolve().parents[1]
STATE = Path('/HDD/d3008/WebViewBench/deepseek-sol-review-20261107')
IDS = ['CVE-2026-13462', 'Shopee-1', 'CVE-2024-45045', 'CVE-2024-23727',
       'CVE-2024-45203', 'CNVD-2026-27239', 'iHerb-1',
       'BUGCROWD-bf6f1ebf-df4f-410c-aaf0-e25b373b2f75', 'Likee-1',
       'CVE-2021-25463', 'CVE-2026-33978', 'Booking-1', 'Expedia-1',
       'NVDB-CAPPVD-2026524761', 'huya-1', 'lds-1']
SOURCES = ['samples.deepseekv4pro-v2-final-9.csv', 'samples.deepseekv4pro-v2-mixed-10.csv',
           'samples.deepseekv4pro-failures-mixed-8.csv', 'samples.qwen38max-technical-8.csv',
           'samples.deepseekv4pro-phone-next-8.csv', 'samples.official-domain-rerun-deepseek-avd.csv']
rows = {}
for name in SOURCES:
    with (ROOT / name).open(newline='') as stream:
        for row in csv.DictReader(stream):
            rows.setdefault(row['sampleid'], row)
manual = ROOT.parent / 'android-runtime/avds/manual-test-instances'
for sample, avd in [('huya-1', 'wvb-manual-02'), ('lds-1', 'wvb-manual-06')]:
    directory = Path('/HDD/d3008/WebViewBench/metadata') / sample
    metadata = directory / 'metadata.json'
    apk_name = 'huyazhibo_13.3.24_patched.apk' if sample == 'huya-1' else 'patched_aligned.apk'
    rows[sample] = dict(sampleid=sample, apk=str(directory / 'apk' / apk_name),
                        metadata=str(metadata), preinstalled_avd=str(manual / (avd + '.avd')),
                        network_route='upstream', remote_device='', device_backend='avd')
config = yaml.safe_load((ROOT / 'benchmark.deepseekv4pro-v2-final-9.yaml').read_text())
config['samples'] = 'samples.deepseek-sol16.csv'
runtime = config['runtime']
runtime.update(state_root=str(STATE), emulator_port_base=5900, adb_server_port_base=16600,
               service_proxy_port_base=21600, loopback_relay_port_base=23600)
template = runtime['remote_devices'][0]
runtime['remote_devices'] = [dict(template, id=i, expected_serial=s, endpoint=e) for i,s,e in [
    ('pixel2xl','711KPMZ0567027','10.162.207.73:39620'),
    ('pixel3xl','8BDY0XX4D','10.162.249.102:42883'),
    ('pixel3xl_2','8A3Y0EDF9','10.162.218.81:38033'),
    ('oneplus9','eac07095','10.162.146.11:42037')]]
columns = ['sampleid','apk','metadata','preinstalled_avd','network_route','remote_device','device_backend']
selected = []
for sample in IDS:
    row = rows[sample]
    row['device_backend'] = 'remote' if row.get('remote_device') else 'avd'
    if not Path(row['metadata']).is_absolute():
        row['metadata'] = str(ROOT / row['metadata'])
    for key in ('apk', 'metadata'):
        if not Path(row[key]).is_file():
            raise FileNotFoundError(row[key])
    selected.append(row)
with (ROOT / config['samples']).open('w', newline='') as stream:
    writer = csv.DictWriter(stream, fieldnames=columns, extrasaction='ignore')
    writer.writeheader()
    writer.writerows(selected)
(ROOT / 'benchmark.deepseek-sol16.yaml').write_text(yaml.safe_dump(config,sort_keys=False))
STATE.mkdir(exist_ok=True)
(STATE / 'selection.json').write_text(json.dumps({'sampleids':IDS,'config':str(ROOT / 'benchmark.deepseek-sol16.yaml'),
    'review_model':'gpt-6.1-sol','review_mode':'offline_no_device','review_authoritative':True},indent=2))
print('Prepared',len(selected),'samples;',STATE)
