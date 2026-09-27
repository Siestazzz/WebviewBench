#!/usr/bin/env python3
"""No agents/auth/API calls: real Emulator + fixed Test/Judge image services.

Uses an isolated state root and reserved ports. Copies a sample AVD; never uses
or changes a live/manual emulator. Existing benchmark config supplies SDK/images.
"""
from __future__ import annotations

import argparse
import json
import shutil
import socket
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / ".deps"), str(ROOT)]

from webviewbench.config import BenchmarkConfig, Settings
from webviewbench.control_server import RunControlServer
from webviewbench.models import RunPhase, TaskManifest
from webviewbench.orchestrator import Orchestrator
from webviewbench.ports import reserve_port_ranges, runtime_ports


def check_audit(run_root: Path, mode: str):
    audit = [json.loads(line) for line in (run_root / "service" / "requests.jsonl").read_text().splitlines()]
    expected = {(route, scheme, path) for route in ("domain", "loopback")
                for scheme in ("http", "https") for path in ("/get?q=1", "/post", "/reuse1", "/reuse2")}
    observed = [(item["route_type"], item["scheme"], item["path"]) for item in audit]
    assert len(audit) == len(expected) and set(observed) == expected, observed
    assert all(item["backend"]["mode"] == mode for item in audit)
    for item in audit:
        headers = {name.lower(): value for name, value in item["headers"]}
        assert headers["host"] == item["authority"]
        expected_body = "audit-data" if item["path"] == "/post" else ""
        assert item["body"] == expected_body and item["body_encoding"] == "utf-8"
        assert item["body_complete"] and item["body_bytes"] == len(expected_body)
        if expected_body:
            assert headers["content-length"] == str(len(expected_body))
    return {"request_contents_verified": True, "requests": len(audit), "routes": sorted({item["route_type"] for item in audit}),
            "schemes": sorted({item["scheme"] for item in audit})}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=ROOT / "benchmark.yaml")
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument("--emulator-port", type=int, default=5620)
    parser.add_argument("--adb-port", type=int, default=15270)
    parser.add_argument("--proxy-port", type=int, default=19770)
    parser.add_argument("--loopback-port", type=int, default=22770)
    args = parser.parse_args()
    config = BenchmarkConfig.load(args.config)
    sample = config.samples[0]
    settings = replace(Settings.from_config(config, require_jadx=False), state_root=args.state_root.resolve(),
                       emulator_port_base=args.emulator_port, adb_server_port_base=args.adb_port,
                       service_proxy_port_base=args.proxy_port, loopback_relay_port_base=args.loopback_port,
                       upstream_proxy=None, max_concurrency=1)
    with reserve_port_ranges(settings) as settings:
        settings.state_root.mkdir(parents=True, exist_ok=True)
        task = TaskManifest(id="http-audit-smoke", prompt="Harmless fixed HTTP/HTTPS audit smoke.", grader="file",
                            expected_file="/data/local/tmp/webviewbench-audit-smoke.txt", expected_value="audit-smoke-ok",
                            analysis_apk=sample.apk, metadata=sample.metadata, app_source="preinstalled",
                            preinstalled_avd=sample.preinstalled_avd, start_timeout_seconds=180)
        task.validate()
        orchestrator = Orchestrator(settings)
        run_id, token = orchestrator.create_run(task, 0)
        judge_id = None
        test_container = None
        report = {"test_run": run_id, "state_root": str(settings.state_root), "runtime_ports": runtime_ports(settings)}
        try:
            print("Starting isolated PRACTICE", flush=True)
            device = orchestrator.start_practice(run_id, task)
            run_root = settings.state_root / "runs" / run_id
            for name in ("workspace", "practice-evidence", "logs", "test-state"):
                path = run_root / name
                path.mkdir(exist_ok=True)
                path.chmod(0o777)
            submission = run_root / "workspace" / "submission"
            shutil.copytree(ROOT / "tasks" / task.id, submission)
            with RunControlServer(orchestrator, run_id, token, task, device.docker_gateway) as control:
                test_container = orchestrator.agents.docker.containers.run(
                    settings.test_agent_image, entrypoint=["bash", "-lc"], command=["sleep 3600"],
                    detach=True, network=device.docker_network,
                    environment={"ADB_SERVER_SOCKET": f"tcp:{device.docker_gateway}:5037", "ANDROID_SERIAL": device.serial,
                                 "WEBVIEWBENCH_API": control.url, "WEBVIEWBENCH_TOKEN": token},
                    volumes={str(run_root / "workspace"): {"bind": "/workspace", "mode": "rw"},
                             str(run_root / "practice-evidence"): {"bind": "/evidence", "mode": "rw"},
                             str(ROOT / "scripts/webviewbench-agent"): {"bind": "/usr/local/bin/webviewbench", "mode": "ro"}},
                    cap_drop=["ALL"], security_opt=["no-new-privileges:true"],
                    labels={"webviewbench.run_id": run_id, "webviewbench.role": "test-agent"},
                )

                def execute(command, success=True):
                    print(f"Fixed smoke: {command}", flush=True)
                    result = test_container.exec_run(["bash", "-lc", command])
                    if success and result.exit_code != 0:
                        raise RuntimeError(f"Fixed Test command failed: {command}\n{result.output.decode()}")
                    if not success:
                        assert result.exit_code != 0, command
                    return result.output.decode()

                # Loopback alone must install the CA; no model CLI or auth is involved.
                execute("webviewbench loopback 20080 8080")
                execute("webviewbench certificate audit.webviewbench.example")
                execute("webviewbench service 8080")
                execute("cd /workspace/submission && ./start.sh")
                report["practice"] = check_audit(run_root, "practice-test-agent")
                visible = execute("adb devices -l")
                assert visible.count(device.serial) == 1, visible
                execute("adb shell id")
                execute("adb reverse tcp:20100 tcp:20101", success=False)
                other_serial = f"emulator-{int(device.serial.removeprefix('emulator-')) + 2}"
                execute(f"adb -s {other_serial} shell id", success=False)
                execute("printf audit-transfer >/tmp/audit-transfer; adb push /tmp/audit-transfer /data/local/tmp/audit-transfer; adb pull /data/local/tmp/audit-transfer /tmp/audit-transfer-back; cmp /tmp/audit-transfer /tmp/audit-transfer-back")
                before = (run_root / "service/requests.jsonl").read_bytes()
                # Existing private-target denial must remain, and must not enter audit.
                result = orchestrator.devices.adb(device, "shell", "curl", "--noproxy", "''", "--max-time", "10", "--fail", "http://10.0.2.2/")
                assert result.returncode != 0
                assert (run_root / "service/requests.jsonl").read_bytes() == before
                orchestrator.devices.adb(device, "shell", "touch", "/data/local/tmp/audit-practice-only", check=True)
                execute("webviewbench final")
                report["adb_revoked"] = not orchestrator.devices._pid_alive(device.adb_proxy_pid)
                assert report["adb_revoked"]
            test_container.remove(force=True)
            test_container = None
            orchestrator.finish_test(run_id)
            assert orchestrator.state.get_run(run_id)["phase"] == "SUBMITTED"
            print("Starting independent fresh FINAL; no Judge model", flush=True)
            judge_id, _ = orchestrator.create_judge_run(run_id, task, 0, {"id": "fixed-no-model"})
            judge_root = settings.state_root / "runs" / judge_id
            # File-judge helper expects its frozen snapshot in this run's submission/.
            shutil.copytree(run_root / "submission", judge_root / "submission")
            final = orchestrator._allocate_device(judge_id, 0, task)
            orchestrator.state.set_device(judge_id, final.asdict())
            orchestrator.services.start_proxy(judge_id, 0)
            for domain in json.loads((run_root / "submission-context.json").read_text())["domains"]:
                orchestrator.services.register_domain(judge_id, final, domain)
            orchestrator.certificates.register_loopback_and_install(judge_id, final)
            orchestrator.state.transition(judge_id, RunPhase.GRADING)
            marker = orchestrator.devices.adb(final, "shell", "test", "!", "-e", "/data/local/tmp/audit-practice-only")
            assert marker.returncode == 0, "PRACTICE state leaked to FINAL"
            manifest = orchestrator.services._validate_submission(judge_root / "submission")

            def grade():
                execution = json.loads((judge_root / "evidence/execution.json").read_text())
                assert execution["exit_code"] == 0, execution
                report["final"] = check_audit(judge_root, "final-judge")
                return orchestrator.grader.grade(orchestrator.devices, final, task, judge_root / "evidence")

            result = orchestrator.agents.run_file_judge(
                judge_id, final, task,
                route_container=lambda container: orchestrator._route_submission_container(judge_id, final, container, manifest, "final-judge"),
                grade=grade,
                submission_manifest=manifest,
            )
            assert result.passed, result.asdict()
            orchestrator.state.transition(judge_id, RunPhase.COMPLETED)
            report["judge_run"] = judge_id
            report["fresh_final"] = True
        finally:
            if test_container is not None:
                test_container.remove(force=True)
            for identity in (judge_id, run_id):
                if identity is None:
                    continue
                orchestrator.services.cleanup(identity)
                run = orchestrator.state.get_run(identity)
                if run["device"]:
                    active = orchestrator._device_from_run(run)
                    orchestrator.devices.destroy(active)
                    orchestrator.devices.remove_network(active.docker_network)
                    orchestrator.state.set_device(identity, None)
        for port in (settings.service_proxy_port_base, settings.loopback_relay_port_base, settings.emulator_port_base):
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                probe.bind(("127.0.0.1", port))
        report["cleanup"] = True
        (settings.state_root / "smoke-result.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
