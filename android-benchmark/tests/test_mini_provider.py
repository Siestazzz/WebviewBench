import json
from pathlib import Path
import pytest
from webviewbench.agent import AgentRunner
from webviewbench.config import AgentProfile, BenchmarkConfigDocument


def test_mini_secret_volume_excludes_other_providers_and_extra_fields(tmp_path):
    source=tmp_path/'credentials.json'
    source.write_text(json.dumps({'mini':{'api_key':'test-key','base_url':'https://example.test','hidden':'omit'},'claude':{'api_key':'other'}}))
    runner=object.__new__(AgentRunner)
    runner._prepare_secret_bytes_volume=lambda run,kind,data,target: json.loads(data)
    payload=runner._prepare_provider_secret_volume('run','secret','mini',source)
    assert payload=={'version':1,'mini':{'api_key':'test-key','base_url':'https://example.test'}}


def test_mini_profile_rejects_unsupported_thinking_options(tmp_path):
    data=dict(id='mini',provider='mini',model='deepseek-flash',auth=tmp_path/'secret',timeout_seconds=300)
    assert AgentProfile(**data,thinking='disabled').provider=='mini'
    for extra in ({'thinking':'adaptive'}, {'thinking_budget':1000}, {'reasoning_effort':'high'}):
        with pytest.raises(ValueError):AgentProfile(**data,**extra)


def test_mini_rejected_as_judge_before_running(tmp_path):
    profile=AgentProfile(id='mini',provider='mini',model='test',auth=tmp_path/'secret',timeout_seconds=300)
    document=BenchmarkConfigDocument.model_construct(judge_agents=[profile])
    with pytest.raises(ValueError,match='Test-only'):document.independent_judge()


def test_entrypoint_has_explicit_mini_branch():
    path=Path(__file__).resolve().parents[2]/'agent-docker/entrypoint.sh'
    assert 'run_agent python3 -m minagent.benchmark_entry' in path.read_text()
