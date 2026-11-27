#!/usr/bin/env python3
"""Verify the real Claude Code CLI and a harmless tool call, without devices."""
from pathlib import Path
from uuid import uuid4
import json
import os
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'.deps'),str(ROOT)]
from webviewbench.config import BenchmarkConfig
from webviewbench.agent import AgentRunner
config=BenchmarkConfig.load(Path(os.environ['WVB_RUN_CONFIG']))
settings=config.settings()
profile=config.test_agents[0]
runner=AgentRunner(settings)
run_id='availability-claude-'+uuid4().hex[:12]
container=volume=relay=None
try:
    volume=runner._prepare_provider_secret_volume(run_id,'availability','claude',profile.auth)
    logs=settings.state_root/'availability-logs'
    logs.mkdir(exist_ok=True)
    proxy,relay=runner._proxy_environment(0,logs)
    environment={'AGENT_PROVIDER':'claude','AGENT_MODEL':profile.model,
        'AGENT_REASONING_EFFORT':profile.reasoning_effort,'AGENT_TIMEOUT_SECONDS':'120',
        'AGENT_PROMPT':"Use the Bash tool exactly once to run: printf GLM53_TOOL_OK. Then reply only GLM53_READY. Do not read files, access devices, access network, or use other tools.",**proxy}
    container=runner.docker.containers.run(settings.test_agent_image,detach=True,network='bridge',
        name='wvb-'+run_id,volumes={volume.name:{'bind':'/run/secrets','mode':'ro'}},environment=environment,
        labels={'webviewbench.run_id':run_id,'webviewbench.role':'availability-probe'},
        mem_limit='2g',nano_cpus=1_000_000_000,pids_limit=128)
    code=container.wait(timeout=160)['StatusCode']
    output=container.logs().decode(errors='replace')
    events=[]
    for line in output.splitlines():
        try:event=json.loads(line)
        except ValueError:continue
        if isinstance(event,dict):events.append(event)
    blocks=[block for event in events for block in (event.get('message') or {}).get('content',[])
            if isinstance(block,dict)]
    tool_seen=any(b.get('type')=='tool_use' and b.get('name')=='Bash' for b in blocks)
    final_ok=any(e.get('type')=='result' and not e.get('is_error') and 'GLM53_READY' in str(e.get('result','')) for e in events)
    result={'provider':'claude','model':profile.model,'effort':profile.reasoning_effort,
            'exit_code':code,'bash_tool_seen':tool_seen,'final_response_ok':final_ok,
            'api_error_seen':any(e.get('type')=='error' or e.get('is_error') is True for e in events)}
    (settings.state_root/'availability.json').write_text(json.dumps(result,indent=2))
    print(json.dumps(result),flush=True)
    if code or not tool_seen or not final_ok:raise SystemExit(1)
finally:
    if container is not None:container.remove(force=True)
    if volume is not None:volume.remove(force=True)
    if relay is not None:
        relay.terminate();relay.wait(timeout=5)
