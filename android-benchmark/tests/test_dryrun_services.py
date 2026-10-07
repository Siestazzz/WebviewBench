import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.services import RunServiceManager


def make_manager(state_root: Path) -> RunServiceManager:
    manager = object.__new__(RunServiceManager)
    manager.settings = SimpleNamespace(state_root=state_root)
    return manager


def write_route(state_root: Path) -> None:
    runtime = state_root / "runs" / "run1" / "service"
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "route.json").write_text(
        json.dumps({"domains": {}, "backend": {"mode": "practice-test-agent"}}),
        encoding="utf-8",
    )


class FakeContainer:
    name = "wvb-judge-run1"
    attrs = {
        "NetworkSettings": {
            "Networks": {"wvb-run1": {"IPAddress": "172.30.0.3"}}
        }
    }

    def reload(self) -> None:
        pass


def test_final_route_points_directly_to_judge_without_health_wait(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    write_route(tmp_path)
    backend = manager.route_container(
        "run1", FakeContainer(), "wvb-run1", 8080, "final-judge"
    )
    assert backend == {
        "host": "172.30.0.3",
        "port": 8080,
        "mode": "final-judge",
        "container": "wvb-judge-run1",
    }


def test_submission_without_port_clears_proxy_backend(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    write_route(tmp_path)
    assert manager.route_container(
        "run1", FakeContainer(), "wvb-run1", None, "final-judge"
    ) is None
    route = json.loads(
        (tmp_path / "runs" / "run1" / "service" / "route.json").read_text()
    )
    assert route["backend"] is None


@pytest.mark.parametrize("backend", ["remote", "avd"])
def test_domain_route_uses_only_explicit_port(tmp_path: Path, backend) -> None:
    manager = make_manager(tmp_path)
    manager.settings.service_proxy_port_base = 19000
    calls = []
    manager.certificates = SimpleNamespace(
        registry=lambda run_id: {"domains": ["uc.cn.atk.test"]},
        backend=SimpleNamespace(
            configure_domain_routing=lambda *args: calls.append(args)
        ),
    )
    device = SimpleNamespace(backend=backend, slot=2)
    manager.route_direct_domains("run1", device, 20080)
    assert calls == [
        (device, ["uc.cn.atk.test"], {20080}, 19002)
    ]


def test_proxy_start_resets_route_and_passes_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = make_manager(tmp_path)
    manager.settings.service_proxy_port_base = 19000
    manager.settings.upstream_proxy = "http://127.0.0.1:7897"
    manager._proxy_processes = {}
    commands: list[list[str]] = []

    class Process:
        pid = 1

        def poll(self):
            return None

    monkeypatch.setattr(
        "webviewbench.services.subprocess.Popen",
        lambda command, **kwargs: commands.append(command) or Process(),
    )
    monkeypatch.setattr("webviewbench.services.time.sleep", lambda seconds: None)

    manager.start_proxy("run1", 2, use_upstream=True)
    route = tmp_path / "runs" / "run1" / "service" / "route.json"
    assert commands[0][commands[0].index("--route") + 1] == str(route)
    assert commands[0][commands[0].index("--upstream-proxy") + 1] == (
        "http://127.0.0.1:7897"
    )
    assert json.loads(route.read_text(encoding="utf-8"))["backend"] is None
    assert (route.parent / "requests.jsonl").is_file()


def test_direct_proxy_start_omits_upstream_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = make_manager(tmp_path)
    manager.settings.service_proxy_port_base = 19000
    manager.settings.upstream_proxy = "http://127.0.0.1:7897"
    manager._proxy_processes = {}
    commands: list[list[str]] = []

    class Process:
        pid = 1

        def poll(self):
            return None

    monkeypatch.setattr(
        "webviewbench.services.subprocess.Popen",
        lambda command, **kwargs: commands.append(command) or Process(),
    )
    monkeypatch.setattr("webviewbench.services.time.sleep", lambda seconds: None)

    manager.start_proxy("run1", 2, use_upstream=False)
    assert "--upstream-proxy" not in commands[0]


def test_loopback_route_is_run_scoped_and_installs_adb_reverse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = make_manager(tmp_path)
    manager.settings.device_loopback_port_min = 20000
    manager.settings.device_loopback_port_max = 20999
    manager.settings.loopback_relay_port_base = 22000
    manager._loopback_processes = {}
    adb_calls: list[tuple] = []
    manager.certificates = SimpleNamespace(
        register_loopback_and_install=lambda *args: (tmp_path / "loopback.cert.pem", tmp_path / "loopback.key.pem"),
        backend=SimpleNamespace(
            adb=lambda *args, **kwargs: adb_calls.append((args, kwargs))
        )
    )

    class Process:
        pid = 1234

        def poll(self):
            return None

    commands: list[list[str]] = []
    monkeypatch.setattr(
        "webviewbench.services.subprocess.Popen",
        lambda command, **kwargs: commands.append(command) or Process(),
    )
    monkeypatch.setattr("webviewbench.services.time.sleep", lambda seconds: None)
    device = SimpleNamespace(slot=2)
    result = manager.route_loopback_container(
        "run1", device, FakeContainer(), "wvb-run1", 20080, 8080, "final-judge"
    )

    assert result["host_relay_port"] == 22002
    assert commands[0][commands[0].index("--target-port") + 1] == "8080"
    assert adb_calls[0][0][1:] == (
        "reverse", "tcp:20080", "tcp:22002"
    )
    persisted = json.loads(
        (tmp_path / "runs" / "run1" / "service" / "loopback.json").read_text()
    )
    assert persisted["device_port"] == 20080
