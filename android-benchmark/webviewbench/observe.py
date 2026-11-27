"""Replay a frozen Test submission on a disposable, inspectable FINAL device."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import socket
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator

from .config import BenchmarkConfig
from .models import ALLOWED_TRANSITIONS, RunPhase, TaskManifest
from .orchestrator import Orchestrator
from .ports import reserve_port_ranges
from .services import submission_network_context


def _manual_state_root(config: BenchmarkConfig) -> Path:
    # Match scripts/start_device.sh and the existing Windows scrcpy launcher.
    env_path = config.project_root / ".env"
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("WEBVIEWBENCH_DATA_ROOT="):
            value = line.partition("=")[2].strip().strip('"\'')
            if not value or "$" in value:
                raise ValueError("WEBVIEWBENCH_DATA_ROOT must be a literal path in .env")
            return Path(value).expanduser().resolve() / "manual-device-state"
    raise ValueError(f"WEBVIEWBENCH_DATA_ROOT is missing from {env_path}")


def _port_free(port: int) -> bool:
    with socket.socket() as probe:
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


@contextmanager
def _connection_metadata(manual_root: Path, device) -> Iterator[tuple[Path, int]]:
    """Publish the exact connection.json format expected by start-remote-scrcpy.ps1."""
    manual_root.mkdir(parents=True, exist_ok=True)
    runs_root = manual_root / "runs"
    runs_root.mkdir(exist_ok=True)
    # Physical devices do not have an AVD name.  Use their stable hardware
    # identity so observe-submit can publish metadata without resolving to the
    # shared ``runs/`` directory itself.
    device_name = device.avd_name or f"remote-{device.physical_serial}"
    run_dir = runs_root / device_name
    if run_dir.exists():
        raise FileExistsError(f"manual-device metadata already exists: {run_dir}")
    lock_fd = os.open(manual_root, os.O_RDONLY | os.O_CLOEXEC)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        claimed: set[int] = set()
        for path in runs_root.glob("*/connection.json"):
            try:
                value = json.loads(path.read_text(encoding="utf-8")).get("scrcpy_port")
                if value is not None:
                    claimed.add(int(value))
            except (OSError, ValueError, TypeError):
                continue
        port = next(
            (candidate for candidate in range(27183, 27383)
             if candidate not in claimed and _port_free(candidate)),
            None,
        )
        if port is None:
            raise RuntimeError("no free scrcpy port in 27183..27382")
        run_dir.mkdir()
        metadata = {
            "avd": device_name,
            "serial": device.serial,
            "pid": device.emulator_pid,
            "adb_port": device.adb_server_port,
            "emu_port": device.emulator_port,
            "scrcpy_port": port,
            "started_at": datetime.now(UTC).isoformat(),
            "purpose": "observe-submit (not scored)",
        }
        (run_dir / "connection.json").write_text(
            json.dumps(metadata, indent=2), encoding="utf-8"
        )
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)
    try:
        yield run_dir / "connection.json", port
    finally:
        (run_dir / "connection.json").unlink(missing_ok=True)
        run_dir.rmdir()


def observe(config: BenchmarkConfig, source_run_id: str) -> None:
    requested = config.settings(require_jadx=False)
    if requested.device_backend == "avd":
        requested = replace(requested, max_concurrency=1)
    with reserve_port_ranges(requested) as settings:
        orchestrator = Orchestrator(settings)
        manual_root = _manual_state_root(config)
        source = orchestrator.state.get_run(source_run_id)
        if source.get("run_kind") != "test" or RunPhase(source["phase"]) is not RunPhase.SUBMITTED:
            raise ValueError("source must be a SUBMITTED Test run")
        source_root = settings.state_root / "runs" / source_run_id
        task = TaskManifest.load_private(source_root / "task-private.json")
        context = json.loads(
            (source_root / "submission-context.json").read_text(encoding="utf-8")
        )
        manifest = orchestrator.services._validate_submission(source_root / "submission")
        context = submission_network_context(manifest, context)
        orchestrator.services.validate_network_context(manifest, context)

        from .run import _remote_slot_for_identity
        slot = (_remote_slot_for_identity(settings, task.device_identity)
                if task.device_backend == "remote" else 0)
        run_id, _ = orchestrator.create_run(
            task, slot, {"source_run_id": source_run_id, "purpose": "observe-submit"},
            run_kind="observe", source_run_id=source_run_id, profile_id="manual",
        )
        run_root = settings.state_root / "runs" / run_id
        device = None
        try:
            shutil.copytree(source_root / "submission", run_root / "submission")
            (run_root / "submission-context.json").write_text(json.dumps(context))
            proxy_started = False
            if task.device_backend == "remote":
                orchestrator.services.start_proxy(
                    run_id, slot, use_upstream=task.network_route == "upstream"
                )
                proxy_started = True
            device = orchestrator._allocate_device(run_id, slot, task)
            orchestrator.state.set_device(run_id, device.asdict())
            if not proxy_started:
                orchestrator.services.start_proxy(
                    run_id, slot, use_upstream=task.network_route == "upstream"
                )
            for domain in context.get("domains", []):
                orchestrator.services.register_domain(run_id, device, str(domain))
            if manifest.get("device_loopback_port") is not None:
                orchestrator.certificates.register_loopback_and_install(run_id, device)
            orchestrator.state.transition(run_id, RunPhase.GRADING)
            with _connection_metadata(manual_root, device) as (metadata, scrcpy_port):
                print(f"Observation run: {run_id}", flush=True)
                print(f"Connection metadata: {metadata}", flush=True)
                print(f"PC: .\\start-remote-scrcpy.ps1 {metadata.parent.name}", flush=True)
                print(
                    f"ADB: {device.serial} via server port {device.adb_server_port}; "
                    f"scrcpy port {scrcpy_port}", flush=True,
                )
                print("Replaying frozen start.sh now; this run is NOT scored.", flush=True)

                def hold_device():
                    execution = orchestrator._read_start_execution(run_root / "evidence")
                    print(f"start.sh completed: {json.dumps(execution)}", flush=True)
                    print("Device is available for scrcpy. Press Enter (or Ctrl-C) to clean up.", flush=True)
                    try:
                        input()
                    except EOFError:
                        pass
                    return execution

                orchestrator.agents.run_file_judge(
                    run_id, device, task,
                    route_container=lambda container: orchestrator._route_submission_container(
                        run_id, device, container, manifest, "final-judge"
                    ),
                    grade=hold_device,
                    submission_manifest=manifest,
                    hold_seconds=86400,
                )
            orchestrator.state.transition(run_id, RunPhase.COMPLETED)
        except BaseException as exc:
            phase = RunPhase(orchestrator.state.get_run(run_id)["phase"])
            if RunPhase.FAILED in ALLOWED_TRANSITIONS[phase]:
                orchestrator.state.transition(run_id, RunPhase.FAILED, error=str(exc))
            raise
        finally:
            orchestrator._cleanup_after_grade(run_id, device)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--source-run-id", required=True)
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("run this command in an interactive terminal so the device stays available")
    config = BenchmarkConfig.load(args.config, stage="judge")

    def stop(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        observe(config, args.source_run_id)
    except KeyboardInterrupt:
        print("\nObservation stopped; device cleaned up.")


if __name__ == "__main__":
    main()
