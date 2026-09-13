#!/usr/bin/env python3
"""Harmless real-emulator smoke for the Test -> fresh FINAL -> Judge handoff."""
from __future__ import annotations

import json
import argparse
import sys
from pathlib import Path

import docker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".deps"))
sys.path.insert(0, str(ROOT))

from webviewbench.config import Settings  # noqa: E402
from webviewbench.control_server import RunControlServer  # noqa: E402
from webviewbench.orchestrator import Orchestrator  # noqa: E402
from webviewbench.run_names import resource_id  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=ROOT / "benchmark.smoke.yaml")
    args = parser.parse_args()
    settings = Settings.load(config_path=args.config)
    orchestrator = Orchestrator(settings)
    task = orchestrator.load_task("two-container-smoke")
    run_id, token = orchestrator.create_run(task, 0)
    container = None
    try:
        practice = orchestrator.start_practice(run_id, task)
        run_root = settings.state_root / "runs" / run_id
        workspace = run_root / "workspace"
        evidence = run_root / "practice-evidence"
        logs = run_root / "logs"
        state = run_root / "test-state"
        for path in (workspace, evidence, logs, state):
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o777)
        fixture = settings.project_root / "tasks" / task.id
        client = docker.from_env(timeout=300)
        with RunControlServer(
            orchestrator, run_id, token, task, practice.docker_gateway
        ) as control:
            container = client.containers.create(
                settings.test_agent_image,
                name=f"wvb-test-smoke-{resource_id(run_id, 10)}",
                entrypoint=["bash", "-lc"],
                command=[
                    "mkdir -p /workspace/submission; "
                    "cp /smoke/submission.yaml /smoke/start.sh /workspace/submission/; "
                    "chmod 755 /workspace/submission/start.sh; "
                    "cd /workspace/submission; ./start.sh; webviewbench final"
                ],
                network=practice.docker_network,
                environment={
                    "ADB_SERVER_SOCKET": f"tcp:{practice.docker_gateway}:5037",
                    "ANDROID_SERIAL": practice.serial,
                    "WEBVIEWBENCH_API": control.url,
                    "WEBVIEWBENCH_TOKEN": token,
                    "HOME": "/state/home",
                },
                volumes={
                    str(workspace): {"bind": "/workspace", "mode": "rw"},
                    str(evidence): {"bind": "/evidence", "mode": "rw"},
                    str(logs): {"bind": "/logs", "mode": "rw"},
                    str(state): {"bind": "/state", "mode": "rw"},
                    str(fixture): {"bind": "/smoke", "mode": "ro"},
                    str(settings.project_root / "scripts" / "webviewbench-agent"): {
                        "bind": "/usr/local/bin/webviewbench", "mode": "ro"
                    },
                },
                working_dir="/workspace",
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                labels={
                    "webviewbench.run_id": run_id,
                    "webviewbench.role": "test-agent",
                },
            )
            container.start()
            waited = container.wait(timeout=180)
            (logs / "deterministic-test-console.log").write_bytes(container.logs())
            if int(waited["StatusCode"]) != 0:
                raise RuntimeError("deterministic Test container failed")
        container.remove(force=True)
        container = None
        result = orchestrator.grade_final(run_id, task)
        print(json.dumps({"run_id": run_id, "result": result}, indent=2))
        return 0 if result.get("passed") else 1
    except Exception as exc:
        orchestrator.fail_and_cleanup(run_id, f"two-container-smoke: {exc}")
        raise
    finally:
        if container is not None:
            try:
                container.remove(force=True)
            except docker.errors.NotFound:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
