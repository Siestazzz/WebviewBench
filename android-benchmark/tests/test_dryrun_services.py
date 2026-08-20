import json
from pathlib import Path
from types import SimpleNamespace

from webviewbench.services import RunServiceManager


def make_manager(state_root: Path) -> RunServiceManager:
    manager = object.__new__(RunServiceManager)
    manager.settings = SimpleNamespace(state_root=state_root)
    return manager


def write_route(state_root: Path, backend: dict | None) -> None:
    runtime = state_root / "runs" / "run1" / "service"
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "route.json").write_text(
        json.dumps({"domains": {}, "backend": backend}), encoding="utf-8"
    )


def read_backend(state_root: Path) -> dict | None:
    route = json.loads(
        (state_root / "runs" / "run1" / "service" / "route.json").read_text(encoding="utf-8")
    )
    return route.get("backend")


def test_restore_backend_only_reverts_our_own_container(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    previous = {"host": "172.30.0.2", "port": 8080, "mode": "practice"}
    write_route(tmp_path, {"host": "10.0.0.9", "port": 8080, "mode": "dryrun", "container": "wvb-drysvc-x"})
    manager.restore_backend("run1", "wvb-drysvc-x", previous)
    assert read_backend(tmp_path) == previous


def test_restore_backend_leaves_foreign_changes_alone(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    foreign = {"host": "10.0.0.8", "port": 8080, "mode": "final-submission", "container": "wvb-submission-y"}
    write_route(tmp_path, foreign)
    manager.restore_backend("run1", "wvb-drysvc-x", {"host": "old", "port": 1})
    assert read_backend(tmp_path) == foreign


def test_current_backend_reads_route(tmp_path: Path) -> None:
    manager = make_manager(tmp_path)
    backend = {"host": "10.0.0.7", "port": 9000, "mode": "practice"}
    write_route(tmp_path, backend)
    assert manager.current_backend("run1") == backend
