import re
from types import SimpleNamespace

from webviewbench.models import TaskManifest
from webviewbench.orchestrator import Orchestrator
from webviewbench.run_names import new_run_id, resource_id
from webviewbench.state import StateStore


def test_readable_ids_include_agent_model_and_unique_suffix():
    profile = {"id": "Claude Code", "provider": "claude", "model": "deepseek-v4-pro"}
    ids = {new_run_id("test", profile) for _ in range(100)}
    assert len(ids) == 100
    assert all(re.fullmatch(r"test-claudecode-deepseekv4pro-[a-f0-9]{12}", item) for item in ids)
    assert new_run_id("judge", profile).startswith("judge-claudecode-deepseekv4pro-")


def test_same_agent_and_model_get_distinct_resource_names():
    first = "test-claudecode-deepseekv4pro-123456abcdef"
    second = "test-claudecode-deepseekv4pro-abcdef123456"
    assert resource_id(first) == "123456abcdef"
    assert resource_id(first, 8) == "123456ab"
    assert resource_id(first) != resource_id(second)
    old = "0123456789abcdef0123456789abcdef"
    assert resource_id(old, 8) == old[:8]
    assert resource_id("run") == "run"


def test_profile_strings_are_safe_bounded_path_components():
    identity = new_run_id("test", {"id": "../A/Agent:" + "x" * 200, "model": "vendor/Model V1"})
    assert re.fullmatch(r"[a-z0-9-]+", identity)
    assert len(identity) <= 147


def test_orchestrator_persists_readable_run_and_paths(tmp_path):
    orchestrator = object.__new__(Orchestrator)
    orchestrator.settings = SimpleNamespace(max_concurrency=1, state_root=tmp_path)
    orchestrator.state = StateStore(tmp_path / "runs.sqlite3")
    task = TaskManifest("sample", "harmless", "file", expected_file="/data/local/tmp/marker", expected_value="ok")
    job = {"test_agent": {"id": "claude-code", "model": "deepseek-v4-pro"}}
    identity, _ = orchestrator.create_run(task, 0, job)
    assert identity.startswith("test-claudecode-deepseekv4pro-sample-")
    assert (tmp_path / "runs" / identity / "task-private.json").exists()
    assert orchestrator.state.get_run(identity)["task_id"] == "sample"


def test_sample_names_remain_recognizable_and_resources_use_random_suffix():
    profile = {"provider": "claude", "model": "deepseek-v4-pro"}
    for sample in ("CVE-2024-23727", "chewy_26.23.0", "Likee-1"):
        identity = new_run_id("test", profile, sample)
        safe_sample = sample.replace(".", "-")
        assert re.fullmatch(
            rf"test-claudecode-deepseekv4pro-{re.escape(safe_sample)}-[a-f0-9]{{12}}", identity
        )
        assert resource_id(identity) == identity[-12:]
        assert new_run_id("judge", profile, sample).startswith(
            f"judge-claudecode-deepseekv4pro-{safe_sample}-"
        )


def test_sample_path_characters_are_sanitized_and_total_name_is_bounded():
    identity = new_run_id("test", {"id": "x" * 200, "model": "y" * 200}, "../" + "Z" * 300)
    assert re.fullmatch(r"[A-Za-z0-9_-]+", identity)
    assert len(identity.encode()) < 255
