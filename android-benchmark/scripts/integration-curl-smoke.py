from __future__ import annotations

import argparse
import json
from pathlib import Path

from webviewbench.config import Settings
from webviewbench.orchestrator import Orchestrator


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("benchmark.smoke.yaml"))
    args = parser.parse_args()
    settings = Settings.load(config_path=args.config)
    orchestrator = Orchestrator(settings)
    task = orchestrator.load_task("write-file")
    run_id, _ = orchestrator.create_run(task, 0)
    try:
        device = orchestrator.start_practice(run_id, task)
        backend = orchestrator.devices
        identity = backend.adb(device, "shell", "id", check=True).stdout.strip()
        before = backend.adb(device, "shell", "curl", "--version", check=True).stdout.splitlines()[0]
        probe = backend.adb(
            device,
            "shell",
            "curl",
            "--noproxy",
            "*",
            "--silent",
            "--show-error",
            "--max-time",
            "20",
            "--output",
            "/dev/null",
            "--write-out",
            "%{remote_ip}",
            "https://example.com/",
        )
        if probe.returncode == 6:
            raise RuntimeError(f"Android DNS failed before reboot: {probe.stderr.strip()}")
        backend.adb(device, "reboot", check=True)
        backend.wait_ready(device)
        after = backend.adb(device, "shell", "curl", "--version", check=True).stdout.splitlines()[0]
        identity_after = backend.adb(device, "shell", "id", check=True).stdout.strip()
        probe_after = backend.adb(
            device,
            "shell",
            "curl",
            "--noproxy",
            "*",
            "--silent",
            "--show-error",
            "--max-time",
            "20",
            "--output",
            "/dev/null",
            "--write-out",
            "%{remote_ip}",
            "https://example.com/",
        )
        if probe_after.returncode == 6:
            raise RuntimeError(f"Android DNS failed after reboot: {probe_after.stderr.strip()}")
        print(
            json.dumps(
                {
                    "run_id": run_id,
                    "identity": identity,
                    "curl_before_reboot": before,
                    "https_probe_exit_code": probe.returncode,
                    "https_probe_remote_ip": probe.stdout,
                    "curl_after_reboot": after,
                    "https_probe_after_reboot_exit_code": probe_after.returncode,
                    "https_probe_after_reboot_remote_ip": probe_after.stdout,
                    "identity_after_reboot": identity_after,
                },
                indent=2,
            )
        )
    finally:
        orchestrator.fail_and_cleanup(run_id, "curl integration smoke complete")


if __name__ == "__main__":
    main()
