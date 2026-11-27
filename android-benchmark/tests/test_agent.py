import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.agent import MODEL_MEM_LIMIT, MODEL_NANO_CPUS, AgentRunner


def install_prompts(project_root: Path) -> None:
    """Provide the real prompt files for code paths that render them."""
    prompts = project_root / "prompts"
    prompts.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().parents[1] / "prompts"
    for name in ("agent-base.md", "agent-judge.md", "agent-service.md", "rubric.en.md"):
        (prompts / name).write_text((source / name).read_text(encoding="utf-8"), encoding="utf-8")


def test_model_containers_use_four_cores_and_eight_gib() -> None:
    assert MODEL_MEM_LIMIT == "8g"
    assert MODEL_NANO_CPUS == 4_000_000_000


def test_model_volumes_expose_only_agent_inputs(tmp_path: Path) -> None:
    runner = object.__new__(AgentRunner)
    runner.settings = SimpleNamespace(project_root=tmp_path / "project")
    workspace = tmp_path / "run" / "workspace"
    evidence = tmp_path / "run" / "practice-evidence"
    logs = tmp_path / "run" / "logs"
    state = tmp_path / "run" / "test-state"
    apk = tmp_path / "docs" / "target.apk"
    decompile = tmp_path / "predecompiled" / "sample"

    volumes = runner._model_volumes(workspace, evidence, logs, state, apk, decompile)

    assert {entry["bind"] for entry in volumes.values()} == {
        "/workspace",
        "/evidence",
        "/logs",
        "/state",
        "/usr/local/bin/webviewbench",
        "/inputs/target.apk",
        "/inputs/decompile",
    }
    assert volumes[str(apk)]["mode"] == "ro"
    assert volumes[str(decompile)]["mode"] == "ro"
    serialized = repr(volumes)
    assert "metadata" not in serialized
    assert "judge-input" not in serialized
    assert "/submission" not in serialized
    assert "/judge-input" not in serialized


def test_run_model_cleans_relay_when_secret_setup_fails(tmp_path: Path) -> None:
    runner = object.__new__(AgentRunner)
    project_root = tmp_path / "project"
    install_prompts(project_root)
    runner.settings = SimpleNamespace(
        state_root=tmp_path / "state",
        project_root=project_root,
        test_agent_image="test-agent",
    )
    credentials = tmp_path / "credentials.json"
    credentials.write_text(
        '{"qodercn":{"personal_access_token":"test"}}', encoding="utf-8"
    )
    apk = tmp_path / "target.apk"
    apk.write_bytes(b"apk")
    relay = SimpleNamespace(pid=4242)
    terminated: list[int] = []
    runner._check_submission_writable = lambda workspace: None
    runner._proxy_environment = lambda slot, logs: ({}, relay)
    runner._prepare_provider_secret_volume = lambda *args: (_ for _ in ()).throw(
        RuntimeError("secret setup failed")
    )
    runner._terminate_group = terminated.append
    task = SimpleNamespace(
        grader="agent-judge", prompt="test", analysis_apk=apk,
        decompile_dir=tmp_path / "decompile", timeout_seconds=3600,
    )
    device = SimpleNamespace(slot=0, docker_gateway="172.30.0.1", serial="emulator-5554")

    with pytest.raises(RuntimeError, match="secret setup failed"):
        runner.run_model(
            "run-id",
            device,
            task,
            "qodercn",
            "Qwen3.8-Max",
            "high",
            credentials,
            "token",
            "http://control",
        )

    assert terminated == [4242]


def test_claude_secret_is_scoped_to_selected_provider(tmp_path: Path) -> None:
    source = tmp_path / "credentials.json"
    source.write_text(
        json.dumps(
            {
                "qodercn": {"personal_access_token": "must-not-leak"},
                "claude": {"api_key": "claude-key", "base_url": "https://example.test"},
            }
        ),
        encoding="utf-8",
    )
    runner = object.__new__(AgentRunner)
    captured: dict[str, object] = {}

    def capture(run_id: str, kind: str, payload: bytes, target: str) -> str:
        captured.update(json.loads(payload))
        return "volume"

    runner._prepare_secret_bytes_volume = capture
    assert runner._prepare_provider_secret_volume(
        "run", "test", "claude", source
    ) == "volume"
    assert captured == {
        "version": 1,
        "claude": {"api_key": "claude-key", "base_url": "https://example.test"},
    }


def test_prepare_workspace_makes_nested_inputs_writable_preserves_executable(tmp_path):
    sub = tmp_path / 'submission'
    nested = sub / 'nested'
    nested.mkdir(parents=True)
    regular = nested / 'data'; regular.write_text('payload'); regular.chmod(0o444)
    script = nested / 'start.sh'; script.write_text('#!/bin/sh\n'); script.chmod(0o555)
    nested.chmod(0o555)
    AgentRunner._prepare_submission_workspace(tmp_path)
    assert nested.stat().st_mode & 0o777 == 0o777
    assert regular.stat().st_mode & 0o777 == 0o666
    assert script.stat().st_mode & 0o777 == 0o777
    assert regular.read_text() == 'payload'


def test_workspace_preflight_failure_is_reported_and_container_removed(tmp_path):
    calls = []
    container = SimpleNamespace(start=lambda: calls.append('start'),
        wait=lambda **kw: {'StatusCode': 1}, logs=lambda: b'Permission denied',
        remove=lambda **kw: calls.append('remove'))
    runner = object.__new__(AgentRunner)
    runner.settings = SimpleNamespace(test_agent_image='test')
    runner.docker = SimpleNamespace(containers=SimpleNamespace(create=lambda *a, **kw: container))
    with pytest.raises(RuntimeError, match='not writable.*Permission denied'):
        runner._check_submission_writable(tmp_path)
    assert calls == ['start', 'remove']
