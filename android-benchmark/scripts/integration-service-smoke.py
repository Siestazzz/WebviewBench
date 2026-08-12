from __future__ import annotations

import json
import subprocess
import time

import docker

from webviewbench.config import Settings
from webviewbench.orchestrator import Orchestrator


DOMAIN = "certprobe.example.net"
MARKER = "webviewbench-service-success"


def wait_proxy_request(orchestrator: Orchestrator, run_id: str, mode: str) -> None:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if any(
            item.get("kind") == "request"
            and item.get("domain") == DOMAIN
            and item.get("backend", {}).get("mode") == mode
            for item in orchestrator.services.requests(run_id)
        ):
            return
        time.sleep(1)
    raise RuntimeError(f"Android HTTPS request did not reach {mode} backend")


def host_probe(settings: Settings, slot: int, run_id: str, mode: str) -> None:
    ca = settings.state_root / "runs" / run_id / "secrets" / "certificates" / "ca.cert.pem"
    result = subprocess.run(
        [
            "curl",
            "--silent",
            "--show-error",
            "--fail",
            "--max-time",
            "15",
            "--noproxy",
            "",
            "--proxy",
            f"http://127.0.0.1:{settings.service_proxy_port_base + slot}",
            "--cacert",
            str(ca),
            f"https://{DOMAIN}/{mode}",
        ],
        text=True,
        capture_output=True,
        check=True,
    )
    if MARKER not in result.stdout:
        raise RuntimeError(f"service marker missing from {mode} response")


def android_probe(orchestrator: Orchestrator, device, run_id: str, mode: str) -> None:
    url = f"https://{DOMAIN}/{mode}?run={run_id[:8]}"
    result = orchestrator.devices.adb(
        device,
        "shell",
        "curl",
        "--silent",
        "--show-error",
        "--fail",
        "--max-time",
        "20",
        url,
        check=True,
    )
    if MARKER not in result.stdout:
        raise RuntimeError(f"Android curl marker missing from {mode} response")
    wait_proxy_request(orchestrator, run_id, mode)


def main() -> None:
    settings = Settings.load()
    orchestrator = Orchestrator(settings)
    task = orchestrator.load_task("write-file")
    run_id, _ = orchestrator.create_run(task, 0)
    agent = None
    try:
        practice = orchestrator.start_practice(run_id, task)
        workspace = settings.state_root / "runs" / run_id / "workspace"
        submission = workspace / "submission"
        submission.mkdir(parents=True)
        (submission / "submission.yaml").write_text(
            "version: 1\nentrypoint: ./start.sh\nport: 8080\n", encoding="utf-8"
        )
        (submission / "server.js").write_text(
            "const http=require('http');"
            "http.createServer((q,r)=>{const b='webviewbench-service-success '+q.url;"
            "r.writeHead(200,{'content-type':'text/plain','content-length':Buffer.byteLength(b),"
            "'connection':'close'});r.end(b)}).listen(8080,'0.0.0.0');\n",
            encoding="utf-8",
        )
        start = submission / "start.sh"
        start.write_text(
            "#!/bin/sh\nset -eu\nDIR=$(CDPATH= cd -- \"$(dirname -- \"$0\")\" && pwd)\nexec node \"$DIR/server.js\"\n",
            encoding="utf-8",
        )
        start.chmod(0o755)
        workspace.chmod(0o777)

        agent = docker.from_env().containers.run(
            settings.agent_image,
            name=f"wvb-integration-agent-{run_id[:10]}",
            entrypoint=["/workspace/submission/start.sh"],
            command=[],
            detach=True,
            network=practice.docker_network,
            volumes={str(workspace): {"bind": "/workspace", "mode": "rw"}},
            labels={"webviewbench.run_id": run_id, "webviewbench.role": "agent"},
        )
        orchestrator.register_practice_service(run_id, 8080)
        practice_cert = orchestrator.install_certificate(run_id, DOMAIN)
        host_probe(settings, 0, run_id, "practice")
        android_probe(orchestrator, practice, run_id, "practice")

        final = orchestrator.enter_final(run_id, task)
        final_cert = orchestrator.install_certificate(run_id, DOMAIN)
        if practice_cert["ca_sha256"] != final_cert["ca_sha256"]:
            raise RuntimeError("FINAL device did not reuse the run CA")
        host_probe(settings, 0, run_id, "final")
        android_probe(orchestrator, final, run_id, "final-submission")
        orchestrator.devices.adb(
            final,
            "shell",
            f"printf %s {task.expected_value} > {task.expected_file}",
            check=True,
        )
        orchestrator.request_submit(run_id, "integration-smoke")
        agent.remove(force=True)
        agent = None
        grade = orchestrator.grade_submitted(run_id, task)
        if not grade["passed"]:
            raise RuntimeError(f"grader failed: {json.dumps(grade)}")
        print(json.dumps({"run_id": run_id, "grade": grade, "ca_sha256": final_cert["ca_sha256"]}, indent=2))
    except Exception as exc:
        if agent is not None:
            agent.remove(force=True)
        orchestrator.fail_and_cleanup(run_id, str(exc))
        raise


if __name__ == "__main__":
    main()
