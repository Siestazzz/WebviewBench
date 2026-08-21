import json
from pathlib import Path
from types import SimpleNamespace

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
