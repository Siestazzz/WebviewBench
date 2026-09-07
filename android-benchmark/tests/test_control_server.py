import json
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from webviewbench.control_server import RunControlServer
from webviewbench.models import RunPhase, TaskManifest


class FakeState:
    def __init__(self) -> None:
        self.phase = RunPhase.PRACTICE

    def get_run(self, run_id: str) -> dict:
        return {"id": run_id, "phase": self.phase}


class FakeOrchestrator:
    def __init__(self, root: Path) -> None:
        self.settings = SimpleNamespace(state_root=root)
        self.state = FakeState()
        self.calls: list[str] = []

    def public_status(self, run_id: str) -> dict:
        return {"id": run_id, "phase": self.state.phase, "device_ready": True}

    def enter_final(self, run_id: str, task: TaskManifest) -> SimpleNamespace:
        self.calls.append("final")
        self.state.phase = RunPhase.FINAL
        return SimpleNamespace(ready=True, generation=2)

    def register_practice_loopback(
        self, run_id: str, device_port: int, service_port: int
    ) -> dict:
        self.calls.append(f"loopback:{device_port}:{service_port}")
        return {"device_port": device_port, "service_port": service_port}


def request(
    url: str, token: str | None, method: str = "GET", payload: dict | None = None
) -> tuple[int, dict]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    data = json.dumps(payload).encode() if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    item = urllib.request.Request(url, headers=headers, method=method, data=data)
    try:
        with urllib.request.urlopen(item) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def test_run_control_server_auth_and_final_handoff(tmp_path: Path) -> None:
    orchestrator = FakeOrchestrator(tmp_path)
    task = TaskManifest("task", "prompt", "file", "/data/local/tmp/result", "ok")
    with RunControlServer(orchestrator, "run1", "secret", task, "127.0.0.1", 0) as server:
        assert request(f"{server.url}/v1/run", None)[0] == 401
        assert request(f"{server.url}/v1/run", "secret")[1]["phase"] == "PRACTICE"
        assert request(f"{server.url}/v1/device/final", "secret", "POST")[1] == {
            "phase": "FINAL",
            "accepted": True,
            "submission_frozen": True,
            "generation": 2,
        }
        assert request(f"{server.url}/v1/submit", "secret", "POST")[0] == 404
    assert orchestrator.calls == ["final"]


def test_run_control_server_removes_dryrun_submit_and_replace(tmp_path: Path) -> None:
    orchestrator = FakeOrchestrator(tmp_path)
    task = TaskManifest("task", "prompt", "file", "/data/local/tmp/result", "ok")
    with RunControlServer(orchestrator, "run1", "secret", task, "127.0.0.1", 0) as server:
        assert request(f"{server.url}/v1/dryrun", "secret", "POST")[0] == 404
        assert request(f"{server.url}/v1/submit", "secret", "POST")[0] == 404
        assert request(f"{server.url}/v1/device/replace", "secret", "POST")[0] == 404
    assert orchestrator.calls == []


def test_run_control_server_registers_loopback(tmp_path: Path) -> None:
    orchestrator = FakeOrchestrator(tmp_path)
    task = TaskManifest("task", "prompt", "file", "/data/local/tmp/result", "ok")
    with RunControlServer(orchestrator, "run1", "secret", task, "127.0.0.1", 0) as server:
        status, body = request(
            f"{server.url}/v1/loopback",
            "secret",
            "POST",
            {"device_port": 20080, "service_port": 8080},
        )
    assert status == 200
    assert body == {"device_port": 20080, "service_port": 8080}
    assert orchestrator.calls == ["loopback:20080:8080"]
