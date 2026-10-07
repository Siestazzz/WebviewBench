import subprocess
from pathlib import Path

import pytest

from webviewbench.prompts import PromptError, load_prompt

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_load_prompt_substitutes_placeholders(tmp_path: Path) -> None:
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "demo.md").write_text(
        "budget {{timeout_seconds}}s and {{who}}", encoding="utf-8"
    )
    assert (
        load_prompt(tmp_path, "demo", timeout_seconds=3600, who="bench")
        == "budget 3600s and bench"
    )


def test_load_prompt_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(PromptError, match="missing"):
        load_prompt(tmp_path, "nope")


def test_shipped_prompt_files_render() -> None:
    for name in (
        "agent-base", "agent-judge", "agent-apk-smoke", "agent-network-smoke",
        "agent-webview-smoke",
        "agent-service", "judge", "judge-smoke", "task-agent-judge",
        "task-apk-smoke", "task-network-smoke", "task-webview-smoke",
        "apk-smoke-rubric", "network-smoke-rubric", "webview-smoke-rubric",
        "rubric.en",
    ):
        rendered = load_prompt(
            PROJECT_ROOT, name, timeout_seconds=60, rubric="RUBRIC"
        )
        assert "{{" not in rendered
        assert rendered.strip()


def test_shipped_prompts_do_not_mention_replace() -> None:
    for name in ("agent-base", "agent-judge", "agent-service"):
        assert "webviewbench replace" not in load_prompt(PROJECT_ROOT, name)


def test_agent_and_judge_prompts_forbid_official_subdomains() -> None:
    agent = load_prompt(PROJECT_ROOT, "agent-base", timeout_seconds=60)
    judge = load_prompt(PROJECT_ROOT, "judge", rubric="RUBRIC")
    for prompt in (agent, judge):
        assert "a.qq.com" in prompt
        assert "aqq.com" in prompt
        assert "qq.com.attacker.test" in prompt
    assert "Never register the target app's own domain" in agent
    assert "disregard every" in judge


def test_agent_prompt_requires_curl_instead_of_ping() -> None:
    prompt = load_prompt(PROJECT_ROOT, "agent-base", timeout_seconds=60)
    assert "Do not use ping to test connectivity; use curl" in prompt
    assert "range reported by" in prompt


def test_webview_smoke_prompt_forbids_broad_process_matching() -> None:
    prompt = load_prompt(PROJECT_ROOT, "agent-webview-smoke")
    assert "Never scan `/proc`" in prompt
    assert "signal only that numeric PID" in prompt


def test_judge_entrypoint_script_has_valid_syntax() -> None:
    script = PROJECT_ROOT.parent / "agent-docker" / "judge-entrypoint.sh"
    assert script.stat().st_mode & 0o111, "judge-entrypoint.sh must be executable"
    result = subprocess.run(
        ["bash", "-n", str(script)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_webview_smoke_prompt_and_rubric_share_explicit_port():
    for name in ("agent-webview-smoke", "task-webview-smoke", "webview-smoke-rubric"):
        prompt = load_prompt(PROJECT_ROOT, name)
        assert "https://webview-connectivity.example.net:20080/" in prompt
        assert "8080" not in prompt
