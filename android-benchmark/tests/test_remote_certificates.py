import hashlib
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import subprocess

import pytest
from webviewbench.remote_certificates import RemoteCertificateManager
from webviewbench.certificates import CertificateError


def test_fixed_ca_survives_test_cleanup_and_signs_delayed_judge_domains(tmp_path):
    ca=tmp_path/'ca';ca.mkdir()
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes',
        '-keyout',str(ca/'ca.key.pem'),'-out',str(ca/'ca.cert.pem'),'-days','3',
        '-subj','/CN=Test Phone Root','-addext','basicConstraints=critical,CA:TRUE'],check=True,capture_output=True)
    hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in ca.iterdir()}
    calls=[]
    backend=SimpleNamespace(verify_fixed_ca=lambda d: ('fp','/system/ca'),
        configure_reverse_proxy=lambda d:calls.append(d.run_id))
    manager=RemoteCertificateManager(tmp_path,backend,19000,ca)
    device=SimpleNamespace(run_id='test',generation=1)
    for domain in ('first.example.com','second.example.com'):
        manager.register_and_install('test',device,domain)
    assert manager.registry('test')['domains']==['first.example.com','second.example.com']
    manager.remove_private_keys('test')
    device=SimpleNamespace(run_id='judge',generation=1)
    manager.register_and_install('judge',device,'first.example.com')
    cert,key=manager.tls_files('judge','first.example.com')
    dates = subprocess.check_output(['openssl', 'x509', '-in', str(cert), '-noout', '-dates'], text=True).splitlines()
    start, end = [datetime.strptime(line.split('=', 1)[1], '%b %d %H:%M:%S %Y %Z') for line in dates]
    assert end - start == timedelta(days=30)
    subprocess.run(['openssl','verify','-CAfile',str(ca/'ca.cert.pem'),'-verify_hostname','first.example.com',str(cert)],check=True,capture_output=True)
    loop_cert,_=manager.register_loopback_and_install('judge',device)
    subprocess.run(['openssl','verify','-CAfile',str(ca/'ca.cert.pem'),'-verify_ip','127.0.0.1',str(loop_cert)],check=True,capture_output=True)
    assert not (manager._cert_dir('judge')/'ca.key.pem').exists()
    manager.remove_private_keys('judge')
    assert {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in ca.iterdir()}==hashes
    assert not key.exists()
    assert calls==['test','test','judge','judge']
    # Never rotate an existing run's CA silently.
    (manager._cert_dir('judge')/'ca.cert.pem').write_text('different')
    with pytest.raises(CertificateError,match='changed'):
        manager.register_and_install('judge',device,'new.example.com')
