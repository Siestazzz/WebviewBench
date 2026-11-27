#!/usr/bin/env python3
"""Small model-availability probe; never print credentials or conversation."""
from pathlib import Path
import json
import re
import sys
import os
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'.deps'),str(ROOT)]
from webviewbench.config import BenchmarkConfig
from webviewbench.agent import AgentRunner
config=BenchmarkConfig.load(Path(os.environ.get('WVB_RUN_CONFIG',str(ROOT/'benchmark.qwen38-sol29.yaml'))))
settings=config.settings()
runner=AgentRunner(settings)
run_id='availability-qwen38-'+uuid4().hex[:12]
volume=None
container=None
relay=None
try:
    volume=runner._prepare_provider_secret_volume(run_id,'availability','qodercn',config.test_agents[0].auth)
    logs=settings.state_root/'availability-logs'
    logs.mkdir(exist_ok=True)
    proxy,relay=runner._proxy_environment(0,logs)
    environment={'AGENT_PROVIDER':'qodercn','AGENT_MODEL':'Qwen3.8-Max',
            'AGENT_REASONING_EFFORT':'medium','AGENT_TIMEOUT_SECONDS':'75',
            'AGENT_PROMPT':'Reply only OK. Do not use any tools or access files.',**proxy}
    container=runner.docker.containers.run(settings.test_agent_image,detach=True,network='bridge',
        name='wvb-'+run_id,
        volumes={volume.name:{'bind':'/run/secrets','mode':'ro'}},
        environment=environment,
        labels={'webviewbench.run_id':run_id,'webviewbench.role':'availability-probe'},
        mem_limit='2g',nano_cpus=1_000_000_000,pids_limit=128)
    status=container.wait(timeout=100)['StatusCode']
    output=container.logs().decode(errors='replace')
    quota=bool(re.search(r'insufficient.{0,30}(credit|balance|quota)|quota.{0,30}(exhaust|exceed)|credit.{0,30}(exhaust|insufficient)|余额不足|额度.{0,10}(不足|耗尽|用完)',output,re.I))
    errors=[line[:400] for line in output.splitlines() if re.search(r'error|quota|credit|insufficient|failed|unauthorized|forbidden|额度|余额',line,re.I)]
    # Record only error classification; the full probe conversation is discarded.
    result={'model':'Qwen3.8-Max','exit_code':status,'quota_exhausted':quota,
            'response_seen':bool(re.search(r'\bOK\b',output)),'error_detected':bool(errors)}
    (settings.state_root/'availability.json').write_text(json.dumps(result,indent=2))
    print(json.dumps(result),flush=True)
    if status or quota or not result['response_seen']:
        # Availability diagnostics may be inspected separately from benchmark artifacts.
        if errors:print('availability_error',errors[-1],flush=True)
        sys.exit(1)
finally:
    if container is not None:container.remove(force=True)
    if volume is not None:volume.remove(force=True)
    if relay is not None:
        relay.terminate()
        relay.wait(timeout=5)
