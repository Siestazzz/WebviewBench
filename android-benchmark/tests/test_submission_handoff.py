import json
import os
import subprocess
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.services import RunServiceManager, SubmissionError
from webviewbench.orchestrator import Orchestrator
from webviewbench.models import RunPhase, TaskManifest
from webviewbench.control_server import RunControlServer
from test_control_server import FakeOrchestrator, request

ROOT = Path(__file__).resolve().parents[1]


def manager(tmp_path):
    obj = RunServiceManager.__new__(RunServiceManager)
    obj.settings = SimpleNamespace(state_root=tmp_path)
    obj.certificates = SimpleNamespace(registry=lambda run: {"domains": ["smoke.test"]})
    obj._loopback_processes = {}
    source = tmp_path / "runs/run/workspace/submission"
    source.mkdir(parents=True)
    (source / "submission.yaml").write_text("version: 1\nentrypoint: ./start.sh\nport: 20080\ndevice_loopback_port: null\n")
    (source / "start.sh").write_text("#!/bin/sh\nexit 0\n")
    (source / "start.sh").chmod(0o755)
    obj._write_route("run", {"backend": {"port": 20080}, "domains": {}})
    return obj, source


@pytest.mark.parametrize("manifest", [
    {"port": None}, {"port": 20082},
    {"port": 20082, "device_loopback_port": 20083},
])
def test_final_ports_replace_trial_registrations(tmp_path, manifest):
    import yaml
    obj, source = manager(tmp_path)
    trial = {"device_port": 20000, "service_port": 8080}
    mapping = obj._runtime("run") / "loopback.json"
    mapping.write_text(json.dumps(trial))
    (source / "submission.yaml").write_text(yaml.safe_dump({
        "version": 1, "entrypoint": "./start.sh", "device_loopback_port": None, **manifest}))
    obj.validate_network_context(manifest, obj.submission_context("run"))
    obj.freeze_submission("run")
    context = obj.freeze_submission_context("run")
    assert context["service_port"] == manifest["port"]
    expected = ({"device_port": 20083, "service_port": 20082}
                if manifest.get("device_loopback_port") else None)
    assert context["loopback"] == expected
    assert context["domains"] == ["smoke.test"]
    assert json.loads(mapping.read_text()) == trial
    assert obj._read_route("run")["backend"]["port"] == 20080


@pytest.mark.parametrize("port", [20085, 80])
def test_freeze_uses_and_validates_the_copied_manifest(tmp_path, monkeypatch, port):
    import shutil
    obj, source = manager(tmp_path)
    copy = shutil.copytree
    def changed_copy(src, dst, **kwargs):
        result = copy(src, dst, **kwargs)
        (Path(dst) / "submission.yaml").write_text(
            f"version: 1\nentrypoint: ./start.sh\nport: {port}\ndevice_loopback_port: null\n")
        return result
    monkeypatch.setattr(shutil, "copytree", changed_copy)
    if port == 80:
        with pytest.raises(SubmissionError) as error:
            obj.freeze_submission("run")
        assert error.value.code == "DOMAIN_PORT_OUT_OF_RANGE"
        assert not (source.parent.parent / "submission").exists()
    else:
        obj.freeze_submission("run")
        assert obj.freeze_submission_context("run")["service_port"] == port


@pytest.mark.parametrize("loopback", [None, 20081])
def test_legacy_replay_cli_uses_final_ports_without_rewriting_source(tmp_path, loopback):
    from webviewbench.agent import AgentRunner
    source = tmp_path / "old/submission"
    source.mkdir(parents=True)
    path = source.parent / "submission-context.json"
    old = {"domains": [], "service_port": 8080,
           "loopback": {"device_port": 20000, "service_port": 8080}}
    path.write_text(json.dumps(old))
    runner = AgentRunner.__new__(AgentRunner)
    runner.settings = SimpleNamespace(project_root=ROOT)
    run_root = tmp_path / "judge"
    run_root.mkdir()
    manifest = {"port": 20080}
    if loopback is not None:
        manifest["device_loopback_port"] = loopback
    runner._replay_volumes(run_root, source, manifest)
    config = json.loads((run_root / "replay-runtime/config.json").read_text())
    expected = {"device_port": loopback, "service_port": 20080} if loopback else None
    assert config["loopback"] == expected
    assert config["service_port"] == 20080
    assert json.loads(path.read_text()) == old
    env = {"PATH": os.environ["PATH"], "WEBVIEWBENCH_REPLAY_DIR": str(run_root / "replay-runtime")}
    cli = str(ROOT / "scripts/webviewbench-final")
    accepted = ["loopback", "20081", "20080"] if loopback else ["service", "20080"]
    assert subprocess.run([cli, *accepted], env=env, capture_output=True).returncode == 0
    assert subprocess.run([cli, "loopback", "20000", "8080"], env=env, capture_output=True).returncode != 0


def test_freeze_validates_copy_and_keeps_context(tmp_path, monkeypatch):
    obj, source = manager(tmp_path)
    assert obj.validate_submission("run")["valid"]
    root = source.parent.parent
    assert not (root / "submission").exists()
    obj.freeze_submission("run")
    obj.clear_practice_service("run")
    assert obj.freeze_submission_context("run")["service_port"] == 20080
    assert (root / "submission/start.sh").read_text() == (source / "start.sh").read_text()


def test_failed_freeze_rolls_back_every_published_file(tmp_path, monkeypatch):
    obj, source = manager(tmp_path)
    original = Path.replace
    def fail_context(self, target):
        if self.name == "submission-context.json":
            raise OSError("injected disk error")
        return original(self, target)
    monkeypatch.setattr(Path, "replace", fail_context)
    with pytest.raises(OSError, match="injected"):
        obj.freeze_submission("run")
    root = source.parent.parent
    assert not (root / "submission").exists()
    assert not (root / "submission-runtime.json").exists()
    assert not (root / "submission-context.json").exists()
    assert not list(root.glob(".submission-*"))


def test_clear_unused_network_allows_portless_submission(tmp_path):
    obj, source = manager(tmp_path)
    obj.clear_practice_service("run")
    (source / "submission.yaml").write_text("version: 1\nentrypoint: ./start.sh\nport: null\ndevice_loopback_port: null\n")
    assert obj.validate_submission("run")["manifest"]["port"] is None
    obj.validate_network_context({"port": None}, {})


def test_rejected_final_does_not_revoke_device():
    calls = []
    obj = Orchestrator.__new__(Orchestrator)
    obj._run_lock = lambda run: nullcontext()
    obj.state = SimpleNamespace(get_run=lambda run: {"phase": RunPhase.PRACTICE},
                                transition=lambda *args: calls.append("transition"))
    obj._device_from_run = lambda run: object()
    def reject(run):
        raise SubmissionError("missing manifest", "SUBMISSION_MANIFEST_MISSING")
    obj.services = SimpleNamespace(freeze_submission=reject)
    obj.devices = SimpleNamespace(revoke_agent_access=lambda dev: calls.append("revoke"))
    with pytest.raises(SubmissionError):
        obj.enter_final("run", None)
    assert calls == []


def test_control_reports_repairable_error(tmp_path):
    obj = FakeOrchestrator(tmp_path)
    def reject(*args):
        raise SubmissionError("submission.yaml is required", "SUBMISSION_MANIFEST_MISSING")
    obj.enter_final = reject
    obj.validate_submission = reject
    task = TaskManifest("task", "prompt", "file", "/data/local/tmp/result", "ok")
    with RunControlServer(obj, "run", "secret", task, "127.0.0.1", 0) as server:
        for endpoint in ("/v1/device/final", "/v1/submission/validate"):
            status, body = request(server.url + endpoint, "secret", "POST")
            assert status == 422
            assert body == {"code": "SUBMISSION_MANIFEST_MISSING", "detail": "submission.yaml is required",
                            "retryable": True, "phase": "PRACTICE"}


def test_final_cli_is_read_only_and_set_e_compatible(tmp_path):
    config = {"port": 20080, "domains": ["smoke.test"],
              "loopback": {"device_port": 20081, "service_port": 20080}}
    (tmp_path / "config.json").write_text(json.dumps(config))
    env = {"PATH": os.environ["PATH"], "WEBVIEWBENCH_REPLAY_DIR": str(tmp_path)}
    cli = str(ROOT / "scripts/webviewbench-final")
    for args in (["service", "20080"], ["certificate", "smoke.test"], ["loopback", "20081", "20080"], ["status"], ["requests"], ["final"]):
        assert subprocess.run([cli, *args], env=env, capture_output=True).returncode == 0
    for args in (["service", "20082"], ["certificate", "other.test"], ["loopback", "20082", "20080"], ["service-clear"]):
        assert subprocess.run([cli, *args], env=env, capture_output=True).returncode != 0
    result = subprocess.run(["bash", "-ec", '"$1" service 20080; echo continued', "bash", cli], env=env, capture_output=True, text=True)
    assert result.returncode == 0 and "continued" in result.stdout
    assert json.loads((tmp_path / "config.json").read_text()) == config


@pytest.mark.parametrize("release", [True, False])
def test_entrypoint_waits_for_network(tmp_path, release):
    source = tmp_path / "submission"
    evidence = tmp_path / "evidence"
    source.mkdir()
    evidence.mkdir()
    script = source / "start.sh"
    script.write_text('#!/bin/sh\nprintf started > "$EVIDENCE_DIR/started"\n')
    script.chmod(0o755)
    env = {**os.environ, "SUBMISSION_DIR": str(source), "EVIDENCE_DIR": str(evidence),
           "HOME": str(tmp_path / "home"), "WEBVIEWBENCH_REPLAY_DIR": str(tmp_path),
           "NETWORK_READY_TIMEOUT_SECONDS": "2", "RUN_JUDGE": "0", "JUDGE_HOLD_SECONDS": "0"}
    child = subprocess.Popen([str(ROOT.parent / "agent-docker/judge-entrypoint.sh")], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        time.sleep(0.3)
        assert child.poll() is None and not (evidence / "started").exists()
        if release:
            (tmp_path / "network-ready").touch()
        child.communicate(timeout=5)
        if release:
            assert child.returncode == 0
            assert (evidence / "started").read_text() == "started"
        else:
            assert child.returncode == 70
            assert not (evidence / "execution.json").exists()
            assert json.loads((evidence / "platform-error.json").read_text())["phase"] == "network_setup"
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_cancel_loopback_removes_only_owned_mapping(tmp_path):
    obj, source = manager(tmp_path)
    calls = []
    obj.certificates.backend = SimpleNamespace(adb=lambda *args, **kwargs: calls.append(args[1:]))
    obj._terminate_group = lambda pid: calls.append(pid)
    obj._loopback_processes["run"] = SimpleNamespace(pid=123)
    (obj._runtime("run") / "loopback.json").write_text(json.dumps({"device_port": 20081, "service_port": 20080}))
    obj.clear_practice_loopback("run", object())
    assert calls == [("reverse", "--remove", "tcp:20081"), 123]
    assert obj.loopback("run") is None
    assert "run" not in obj._loopback_processes
    assert obj.validate_submission("run")["valid"]


def test_repeat_loopback_registration_is_idempotent(tmp_path):
    obj, _ = manager(tmp_path)
    mapping = {"device_port": 20081, "service_port": 20080}
    (obj._runtime("run") / "loopback.json").write_text(json.dumps(mapping))
    obj._loopback_processes["run"] = SimpleNamespace(poll=lambda: None)
    assert obj.register_practice_loopback("run", object(), "network", 20081, 20080) == mapping


def test_route_failure_does_not_release_submission(tmp_path):
    from webviewbench.agent import AgentRunner
    runner = AgentRunner.__new__(AgentRunner)
    (tmp_path / "evidence").mkdir()
    (tmp_path / "replay-runtime").mkdir()
    def broken(container):
        raise RuntimeError("injected route failure")
    with pytest.raises(RuntimeError, match="injected route failure"):
        runner._route_replay(tmp_path, object(), broken)
    assert not (tmp_path / "replay-runtime/network-ready").exists()
    assert json.loads((tmp_path / "evidence/platform-error.json").read_text())["error"] == "route_setup_failed"


def test_fastapi_returns_same_submission_error(tmp_path, monkeypatch):
    import importlib
    import sys
    import asyncio
    obj = FakeOrchestrator(tmp_path)
    obj.state.get_run_by_token = lambda token: {"id": "run", "phase": "PRACTICE"}
    def reject(run):
        raise SubmissionError("submission.yaml is required", "SUBMISSION_MANIFEST_MISSING")
    obj.validate_submission = reject
    monkeypatch.setattr("webviewbench.config.Settings.load", lambda: obj.settings)
    monkeypatch.setattr("webviewbench.orchestrator.Orchestrator", lambda settings: obj)
    sys.modules.pop("webviewbench.api", None)
    try:
        api = importlib.import_module("webviewbench.api")
        messages = []
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        async def send(message):
            messages.append(message)
        asyncio.run(api.app({
            "type": "http", "http_version": "1.1", "method": "POST", "scheme": "http",
            "path": "/v1/submission/validate", "query_string": b"",
            "headers": [(b"authorization", b"Bearer secret")],
            "server": ("test", 80), "client": ("test", 1), "root_path": "",
        }, receive, send))
        assert messages[0]["status"] == 422
        assert json.loads(messages[1]["body"]) == {
            "code": "SUBMISSION_MANIFEST_MISSING", "detail": "submission.yaml is required",
            "retryable": True, "phase": "PRACTICE",
        }
    finally:
        sys.modules.pop("webviewbench.api", None)


@pytest.mark.parametrize("port", [80, 443, 19999, 21000])
def test_domain_service_requires_reserved_explicit_port(tmp_path, port):
    obj, source = manager(tmp_path)
    (source / "submission.yaml").write_text(f"version: 1\nentrypoint: ./start.sh\nport: {port}\ndevice_loopback_port: null\n")
    obj._write_route("run", {"backend": {"port": port}, "domains": {}})
    with pytest.raises(SubmissionError) as error:
        obj.validate_submission("run")
    assert error.value.code == "DOMAIN_PORT_OUT_OF_RANGE"


def test_domain_and_explicit_loopback_cannot_own_same_port(tmp_path):
    obj, source = manager(tmp_path)
    (source / "submission.yaml").write_text("version: 1\nentrypoint: ./start.sh\nport: 20080\ndevice_loopback_port: 20080\n")
    (obj._runtime("run") / "loopback.json").write_text(json.dumps({"device_port": 20080, "service_port": 20080}))
    with pytest.raises(SubmissionError) as error:
        obj.validate_submission("run")
    assert error.value.code == "DOMAIN_LOOPBACK_PORT_CONFLICT"

@pytest.mark.parametrize('field', ['version', 'entrypoint', 'port', 'device_loopback_port'])
def test_missing_final_field_is_repairable_and_does_not_freeze(tmp_path, field):
    import yaml
    obj, source = manager(tmp_path)
    manifest = {'version': 1, 'entrypoint': './start.sh',
                'port': 20080, 'device_loopback_port': None}
    del manifest[field]
    (source / 'submission.yaml').write_text(yaml.safe_dump(manifest))
    calls = []
    orch = Orchestrator.__new__(Orchestrator)
    orch._run_lock = lambda run: nullcontext()
    orch.state = SimpleNamespace(get_run=lambda run: {'phase': RunPhase.PRACTICE},
                                transition=lambda *args: calls.append('transition'))
    orch._device_from_run = lambda run: object()
    orch.services = obj
    orch.devices = SimpleNamespace(revoke_agent_access=lambda dev: calls.append('revoke'))
    api = FakeOrchestrator(tmp_path)
    api.enter_final = orch.enter_final
    api.validate_submission = lambda run: obj.validate_submission(run)
    task = TaskManifest('task', 'prompt', 'file', '/data/local/tmp/result', 'ok')
    with RunControlServer(api, 'run', 'secret', task, '127.0.0.1', 0) as server:
        for endpoint in ('/v1/submission/validate', '/v1/device/final'):
            status, body = request(server.url + endpoint, 'secret', 'POST')
            assert status == 422
            assert field in body['detail']
            assert body['phase'] == 'PRACTICE' and body['retryable']
    assert calls == []
    assert not (source.parent.parent / 'submission').exists()
    manifest[field] = {'version': 1, 'entrypoint': './start.sh',
                       'port': 20080, 'device_loopback_port': None}[field]
    (source / 'submission.yaml').write_text(yaml.safe_dump(manifest))
    assert obj.validate_submission('run')['valid']
    obj.freeze_submission('run')
    assert (source.parent.parent / 'submission').is_dir()


@pytest.mark.parametrize('fragment,detail', [
    ('device_loopback_prot: 20081\n', 'unknown'),
    ('port: 20081\n', 'duplicate'),
    ('version: true\n', 'duplicate'),
    ('123: ignored\n', 'keys must be strings'),
])
def test_new_final_rejects_ambiguous_or_misspelled_fields(tmp_path, fragment, detail):
    obj, source = manager(tmp_path)
    with (source / 'submission.yaml').open('a') as f:
        f.write(fragment)
    with pytest.raises(SubmissionError, match=detail):
        obj.freeze_submission('run')


@pytest.mark.parametrize('field,value', [
    ('version', True), ('version', 1.0), ('port', '20080'),
    ('port', True), ('port', 20080.5), ('port', 0), ('port', 65536),
    ('device_loopback_port', '20081'), ('device_loopback_port', 80),
    ('device_loopback_port', 21000), ('entrypoint', None),
])
def test_new_final_rejects_invalid_field_values(tmp_path, field, value):
    import yaml
    obj, source = manager(tmp_path)
    manifest = {'version': 1, 'entrypoint': './start.sh',
                'port': 20080, 'device_loopback_port': None}
    manifest[field] = value
    (source / 'submission.yaml').write_text(yaml.safe_dump(manifest))
    with pytest.raises(SubmissionError):
        obj.validate_submission('run')


def test_final_rejects_missing_service_for_loopback_and_empty_script(tmp_path):
    obj, source = manager(tmp_path)
    (source / 'submission.yaml').write_text(
        'version: 1\nentrypoint: ./start.sh\nport: null\ndevice_loopback_port: 20081\n')
    with pytest.raises(SubmissionError, match='requires submission port'):
        obj.validate_submission('run')
    (source / 'submission.yaml').write_text(
        'version: 1\nentrypoint: ./start.sh\nport: null\ndevice_loopback_port: null\n')
    (source / 'start.sh').write_text(' \n')
    with pytest.raises(SubmissionError, match='must not be empty'):
        obj.validate_submission('run')


def test_copy_cannot_drop_required_network_field(tmp_path, monkeypatch):
    import shutil
    obj, source = manager(tmp_path)
    original = shutil.copytree
    def incomplete_copy(src, dst, **kwargs):
        result = original(src, dst, **kwargs)
        (Path(dst) / 'submission.yaml').write_text('version: 1\nentrypoint: ./start.sh\nport: 20080\n')
        return result
    monkeypatch.setattr(shutil, 'copytree', incomplete_copy)
    with pytest.raises(SubmissionError, match='device_loopback_port'):
        obj.freeze_submission('run')
    assert not (source.parent.parent / 'submission').exists()
