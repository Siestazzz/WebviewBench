from pathlib import Path

import pytest

from webviewbench.config import BenchmarkConfig


def fixture_config(tmp_path: Path, *, extra: str = "") -> Path:
    project = tmp_path / "android-benchmark"
    project.mkdir()
    sdk = project / "sdk"
    for relative in (
        "platform-tools/adb",
        "emulator/emulator",
        "cmdline-tools/latest/bin/avdmanager",
    ):
        tool = sdk / relative
        tool.parent.mkdir(parents=True, exist_ok=True)
        tool.write_text("", encoding="utf-8")
    jadx = project / "jadx"
    jadx.write_text("", encoding="utf-8")
    auth = project / "auth.json"
    auth.write_text('{"claude":{"api_key":"x"}}', encoding="utf-8")
    apk = project / "target.apk"
    apk.write_bytes(b"apk")
    metadata = project / "metadata.json"
    metadata.write_text("{}", encoding="utf-8")
    avd = project / "sample.avd"
    avd.mkdir()
    (avd / "config.ini").write_text("avd.id=sample\n", encoding="utf-8")
    (project / "samples.csv").write_text(
        "sampleid,apk,metadata,preinstalled_avd,network_route\n"
        "sample,target.apk,metadata.json,sample.avd,direct\n",
        encoding="utf-8",
    )
    config = project / "benchmark.yaml"
    config.write_text(
        f"""version: 1
samples: samples.csv
runtime:
  android_sdk_root: sdk
  jadx_path: jadx
  state_root: state
  predecompiled_root: predecompiled
  parallel: 2
  repetitions: 1
test_agents:
  - id: test
    provider: claude
    model: model
    auth: auth.json
    timeout_seconds: 60
judge_agents:
  - id: judge
    provider: claude
    model: model
    auth: auth.json
    timeout_seconds: 60
{extra}""",
        encoding="utf-8",
    )
    return config


def test_config_and_csv_paths_are_resolved_from_project_root(tmp_path: Path) -> None:
    path = fixture_config(tmp_path)
    project = path.parent
    config = BenchmarkConfig.load(path, project_root=project)

    assert config.samples_path == project / "samples.csv"
    assert config.samples[0].apk == project / "target.apk"
    assert config.samples[0].metadata == project / "metadata.json"
    assert config.samples[0].preinstalled_avd == project / "sample.avd"
    assert config.samples[0].network_route == "direct"
    settings = config.settings()
    assert settings.android_sdk_root == project / "sdk"
    assert settings.state_root == project / "state"
    assert settings.predecompiled_root == project / "predecompiled"
    assert settings.max_concurrency == 2
    assert settings.public_passthrough_ports == (80, 443)
    assert settings.device_loopback_port_min == 20000
    assert settings.device_loopback_port_max == 20999


def test_system_image_root_is_independent_from_tool_sdk(tmp_path: Path) -> None:
    path = fixture_config(tmp_path)
    images = path.parent / "runtime-sdk"
    images.mkdir()
    document = path.read_text(encoding="utf-8").replace(
        "  android_sdk_root: sdk\n",
        "  android_sdk_root: sdk\n  system_image_root: runtime-sdk\n",
    )
    path.write_text(document, encoding="utf-8")

    config = BenchmarkConfig.load(path, project_root=path.parent)
    assert config.settings().system_image_root == images


def test_upstream_proxy_is_normalized_and_invalid_values_are_rejected(tmp_path: Path) -> None:
    path = fixture_config(tmp_path)
    document = path.read_text(encoding="utf-8").replace(
        "  repetitions: 1\n",
        "  repetitions: 1\n  upstream_proxy: http://127.0.0.1:7897/\n",
    )
    path.write_text(document, encoding="utf-8")
    config = BenchmarkConfig.load(path, project_root=path.parent)
    assert config.settings().upstream_proxy == "http://127.0.0.1:7897"

    path.write_text(
        document.replace(
            "http://127.0.0.1:7897/", "http://user:secret@127.0.0.1:7897"
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="upstream_proxy"):
        BenchmarkConfig.load(path, project_root=path.parent)


def test_unknown_config_field_is_rejected(tmp_path: Path) -> None:
    path = fixture_config(tmp_path, extra="unexpected: true\n")
    with pytest.raises(ValueError, match="extra_forbidden"):
        BenchmarkConfig.load(path, project_root=path.parent)


def test_csv_header_and_duplicate_sample_ids_are_rejected(tmp_path: Path) -> None:
    path = fixture_config(tmp_path)
    csv = path.parent / "samples.csv"
    csv.write_text("sampleid,apk,metadata\nsample,target.apk,metadata.json\n")
    with pytest.raises(ValueError, match="header"):
        BenchmarkConfig.load(path, project_root=path.parent)

    csv.write_text(
        "sampleid,apk,metadata,preinstalled_avd,network_route\n"
        "sample,target.apk,metadata.json,sample.avd,direct\n"
        "sample,target.apk,metadata.json,sample.avd,direct\n"
    )
    with pytest.raises(ValueError, match="duplicate sampleid"):
        BenchmarkConfig.load(path, project_root=path.parent)


def test_invalid_sample_network_route_is_rejected(tmp_path: Path) -> None:
    path = fixture_config(tmp_path)
    csv = path.parent / "samples.csv"
    csv.write_text(
        "sampleid,apk,metadata,preinstalled_avd,network_route\n"
        "sample,target.apk,metadata.json,sample.avd,automatic\n"
    )
    with pytest.raises(ValueError, match="network_route"):
        BenchmarkConfig.load(path, project_root=path.parent)


def test_validate_samples_checks_existence_without_parsing_metadata(tmp_path: Path) -> None:
    path = fixture_config(tmp_path)
    metadata = path.parent / "metadata.json"
    metadata.write_text("this is deliberately not JSON", encoding="utf-8")
    config = BenchmarkConfig.load(path, project_root=path.parent)
    assert config.samples[0].metadata == metadata


def test_judge_stage_does_not_require_samples_test_auth_or_jadx(tmp_path: Path) -> None:
    path = fixture_config(tmp_path)
    project = path.parent
    judge_auth = project / "judge-auth.json"
    judge_auth.write_text('{"claude":{"api_key":"judge"}}', encoding="utf-8")
    document = path.read_text(encoding="utf-8")
    document = document.replace("auth: auth.json", "auth: missing-test-auth.json", 1)
    document = document.replace("auth: auth.json", "auth: judge-auth.json", 1)
    path.write_text(document, encoding="utf-8")
    (project / "samples.csv").unlink()
    (project / "jadx").unlink()

    config = BenchmarkConfig.load(path, project_root=project, stage="judge")
    assert config.samples == ()
    assert config.judge_agents[0].auth == judge_auth
    assert config.settings(require_jadx=False).state_root == project / "state"


def test_qoder_thinking_requires_budget_and_rejects_disabled_budget() -> None:
    from webviewbench.config import AgentProfile

    values = dict(id="qoder", provider="qodercn", model="Qwen3.7-Max",
                  auth=Path("auth.json"), timeout_seconds=180)
    profile = AgentProfile(**values, thinking="enabled", thinking_budget=8192)
    assert profile.thinking_budget == 8192
    with pytest.raises(ValueError, match="requires thinking_budget"):
        AgentProfile(**values, thinking="enabled")
    with pytest.raises(ValueError, match="must not set thinking_budget"):
        AgentProfile(**values, thinking="disabled", thinking_budget=8192)
    assert AgentProfile(**values, thinking="disabled").thinking_budget is None


def test_remote_config_accepts_blank_avd_and_only_requires_adb(tmp_path):
    import json
    from webviewbench.run import AgentJob, task_for_job
    from webviewbench.models import TaskManifest
    path = fixture_config(tmp_path)
    project = path.parent
    text = path.read_text().replace('  parallel: 2', '  parallel: 1')
    text = text.replace('runtime:\n', '''runtime:
  device_backend: remote
  remote_device:
    expected_serial: PHONE123
    endpoint: 192.0.2.1:12345
    ca_dir: ca
    lease_root: leases
''')
    path.write_text(text)
    csv=project/'samples.csv'
    csv.write_text(csv.read_text().replace('sample.avd', ''))
    (project/'sdk/emulator/emulator').unlink()
    (project/'sdk/cmdline-tools/latest/bin/avdmanager').unlink()
    (project/'ca').mkdir()
    for name in ('ca.cert.pem', 'ca.key.pem'):
        (project/'ca'/name).write_text('placeholder')
    config = BenchmarkConfig.load(path, project_root=project)
    assert config.samples[0].preinstalled_avd is None
    assert config.settings().remote_device.ca_dir == project/'ca'
    assert config.runtime.remote_device.lease_root == project/'leases'
    (project/'metadata.json').write_text(json.dumps({'package_name':'org.example.target',
        'version':'1','exploit_progress':'P3','severity_max':'S1'}))
    (project/'prompts').mkdir()
    (project/'prompts/task-agent-judge.md').write_text('Original prompt unchanged')
    task=task_for_job(config,AgentJob(config.samples[0],config.test_agents[0],1))
    assert task.prompt=='Original prompt unchanged'
    assert task.preinstalled_avd is None and task.device_identity=='PHONE123'
    snapshot=project/'task-private.json'
    snapshot.write_text(json.dumps(task.private_dict()))
    assert TaskManifest.load_private(snapshot)==task
    assert 'device_identity' not in task.public_dict()
    path.write_text(text.replace('  parallel: 1','  parallel: 2'))
    with pytest.raises(ValueError,match='parallel: 1'):
        BenchmarkConfig.load(path,project_root=project)


def test_remote_pool_binds_samples_to_named_phones(tmp_path):
    import json
    from webviewbench.run import AgentJob, task_for_job

    path = fixture_config(tmp_path)
    project = path.parent
    text = path.read_text().replace(
        "runtime:\n",
        """runtime:
  device_backend: remote
  remote_devices:
    - id: phone_a
      expected_serial: SERIAL_A
      endpoint: 192.0.2.1:5555
      ca_dir: ca
      lease_root: leases
    - id: phone_b
      expected_serial: SERIAL_B
      endpoint: 192.0.2.2:5555
      ca_dir: ca
      lease_root: leases
""",
    )
    path.write_text(text)
    (project / "ca").mkdir()
    for name in ("ca.cert.pem", "ca.key.pem"):
        (project / "ca" / name).write_text("placeholder")
    (project / "metadata.json").write_text(json.dumps({
        "package_name": "org.example.target",
        "version": "1",
        "exploit_progress": "P3",
        "severity_max": "S1",
    }))
    (project / "samples.csv").write_text(
        "sampleid,apk,metadata,preinstalled_avd,network_route,remote_device\n"
        "sample,target.apk,metadata.json,,direct,phone_b\n",
        encoding="utf-8",
    )
    (project / "prompts").mkdir()
    (project / "prompts" / "task-agent-judge.md").write_text("pool task")
    config = BenchmarkConfig.load(path, project_root=project)

    assert config.runtime.parallel == 2
    assert config.samples[0].remote_device_id == "phone_b"
    assert [item.id for item in config.settings().remote_devices] == ["phone_a", "phone_b"]
    task = task_for_job(config, AgentJob(config.samples[0], config.test_agents[0], 1))
    assert task.device_identity == "SERIAL_B"

    (project / "samples.csv").write_text(
        "sampleid,apk,metadata,preinstalled_avd,network_route,remote_device\n"
        "sample,target.apk,metadata.json,,direct,missing\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown remote_device"):
        BenchmarkConfig.load(path, project_root=project)


def test_remote_pool_requires_one_parallel_slot_per_phone(tmp_path):
    path = fixture_config(tmp_path)
    text = path.read_text().replace("  parallel: 2", "  parallel: 1").replace(
        "runtime:\n",
        """runtime:
  device_backend: remote
  remote_devices:
    - id: phone_a
      expected_serial: SERIAL_A
      endpoint: 192.0.2.1:5555
      ca_dir: ca
    - id: phone_b
      expected_serial: SERIAL_B
      endpoint: 192.0.2.2:5555
      ca_dir: ca
""",
    )
    path.write_text(text)
    with pytest.raises(ValueError, match="requires parallel: 2"):
        BenchmarkConfig.load(path, project_root=path.parent)


@pytest.mark.parametrize('endpoint', ['192.0.2.1', '192.0.2.1:0', 'host:65536', 'user@host:123', 'host:123/path'])
def test_remote_rejects_invalid_connection_endpoint(endpoint):
    from webviewbench.config import RemoteDeviceConfig
    with pytest.raises(ValueError):
        RemoteDeviceConfig(expected_serial='PHONE123', endpoint=endpoint, ca_dir=Path('ca'))
