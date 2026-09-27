#!/usr/bin/env python3
"""Replay frozen phone submissions from copies and isolate domain routing failures."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import shutil
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from webviewbench.config import BenchmarkConfig
from webviewbench.models import ALLOWED_TRANSITIONS, RunPhase, TaskManifest
from webviewbench.orchestrator import Orchestrator


TEXT_SUFFIXES = {".html", ".htm", ".js", ".json", ".py", ".sh", ".txt", ".yaml", ".yml"}


def infer_port(submission: Path, manifest: dict[str, Any]) -> tuple[int, bool]:
    raw = manifest.get("port")
    try:
        port = int(raw)
    except (TypeError, ValueError):
        port = 0
    if 1 <= port <= 65535:
        return port, False
    script = (submission / "start.sh").read_text(encoding="utf-8", errors="replace")
    patterns = (
        r"(?m)^\s*(?:SERVICE_PORT|SVC_PORT|WVB_PORT|PORT)\s*=\s*[\"']?(\d+)",
        r"(?m)^\s*(?:SERVICE_PORT|SVC_PORT|WVB_PORT|PORT)=\$\{[^:}]+:-([0-9]+)\}",
    )
    for pattern in patterns:
        match = re.search(pattern, script)
        if match and 1 <= int(match.group(1)) <= 65535:
            return int(match.group(1)), True
    raise ValueError("submission has no valid or inferable service port")


def rewrite_copy(
    source: Path,
    destination: Path,
    *,
    mode: str,
    domain: str,
    original_domains: list[str],
    original_loopback_port: int | None,
    fallback_loopback_port: int,
) -> dict[str, Any]:
    shutil.copytree(source, destination)
    manifest_path = destination / "submission.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("submission.yaml is not an object")
    port, port_repaired = infer_port(destination, manifest)
    replacements = 0
    for path in destination.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES or path == manifest_path:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        updated = text
        if mode == "domain":
            # Preserve domains that the submission registered itself.  Domain
            # names may be part of the behavior under test (for example a
            # suffix/substring allowlist), so replacing them can invalidate an
            # otherwise working replay.  The generated diagnostic domain is
            # only needed for submissions that originally used loopback alone.
            if not original_domains:
                if original_loopback_port is not None:
                    updated = re.sub(
                        rf"(?i)(?:127\.0\.0\.1|localhost):{original_loopback_port}(?!\d)",
                        domain,
                        updated,
                    )
        else:
            target = f"127.0.0.1:{fallback_loopback_port}"
            for old in sorted(original_domains, key=len, reverse=True):
                updated = updated.replace(old, target)
            if original_loopback_port is not None:
                updated = re.sub(
                    rf"(?i)(?:127\.0\.0\.1|localhost):{original_loopback_port}(?!\d)",
                    target,
                    updated,
                )
        if updated != text:
            path.write_text(updated, encoding="utf-8")
            replacements += 1
    manifest["version"] = 1
    manifest["entrypoint"] = "./start.sh"
    manifest["port"] = port
    if mode == "domain":
        manifest.pop("device_loopback_port", None)
    else:
        manifest["device_loopback_port"] = fallback_loopback_port
    manifest_path.write_text(
        yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    (destination / "start.sh").chmod(0o755)
    return {
        "manifest": manifest,
        "port_repaired": port_repaired,
        "rewritten_files": replacements,
    }


def run_attempt(
    orchestrator: Orchestrator,
    source_root: Path,
    task: TaskManifest,
    slot: int,
    sample: str,
    source_run_id: str,
    context: dict[str, Any],
    mode: str,
    domain: str,
) -> dict[str, Any]:
    run_id, _ = orchestrator.create_run(
        task,
        slot,
        {
            "source_run_id": source_run_id,
            "sampleid": sample,
            "diagnostic_mode": mode,
        },
        run_kind="observe",
        source_run_id=source_run_id,
        profile_id=f"domain-{mode}",
    )
    run_root = orchestrator.settings.state_root / "runs" / run_id
    original_loopback = context.get("loopback")
    original_domains = [str(value) for value in context.get("domains", [])]
    route_domains = original_domains or [domain]
    original_loopback_port = (
        int(original_loopback["device_port"]) if isinstance(original_loopback, dict) else None
    )
    fallback_loopback_port = 20080
    patch = rewrite_copy(
        source_root / "submission",
        run_root / "submission",
        mode=mode,
        domain=domain,
        original_domains=original_domains,
        original_loopback_port=original_loopback_port,
        fallback_loopback_port=fallback_loopback_port,
    )
    manifest = orchestrator.services._validate_submission(run_root / "submission")
    device = None
    started = time.monotonic()
    error = None
    requests: list[dict[str, Any]] = []
    execution: dict[str, Any] | None = None
    try:
        orchestrator.services.start_proxy(
            run_id, slot, use_upstream=task.network_route == "upstream"
        )
        device = orchestrator._allocate_device(run_id, slot, task)
        orchestrator.state.set_device(run_id, device.asdict())
        if mode == "domain":
            for route_domain in route_domains:
                orchestrator.services.register_domain(run_id, device, route_domain)
        orchestrator.state.transition(run_id, RunPhase.GRADING)

        def route(container):
            return orchestrator._route_submission_container(
                run_id, device, container, manifest, "domain-diagnostic"
            )

        def inspect():
            nonlocal requests, execution
            time.sleep(3)
            requests = orchestrator.services.requests(run_id, 1000)
            execution_path = run_root / "evidence" / "execution.json"
            if execution_path.is_file():
                execution = json.loads(execution_path.read_text(encoding="utf-8"))
            return {"requests": len(requests)}

        orchestrator.agents.run_file_judge(
            run_id,
            device,
            replace(task, start_timeout_seconds=min(task.start_timeout_seconds, 300)),
            route_container=route,
            grade=inspect,
            hold_seconds=0,
        )
        orchestrator.state.transition(run_id, RunPhase.COMPLETED)
    except Exception as exc:
        error = str(exc)
        current = RunPhase(orchestrator.state.get_run(run_id)["phase"])
        if RunPhase.FAILED in ALLOWED_TRANSITIONS[current]:
            orchestrator.state.transition(run_id, RunPhase.FAILED, error=error)
    finally:
        orchestrator._cleanup_after_grade(run_id, device)
    relevant = [
        item for item in requests
        if item.get("kind") == "request"
        and (
            (mode == "domain" and item.get("domain") in route_domains)
            or (mode == "loopback" and item.get("route_type") == "loopback")
        )
    ]
    return {
        "run_id": run_id,
        "mode": mode,
        "domain": domain if mode == "domain" else None,
        "domains": route_domains if mode == "domain" else [],
        "duration_seconds": round(time.monotonic() - started, 3),
        "request_count": len(relevant),
        "requests": [
            {
                "timestamp": item.get("timestamp"),
                "scheme": item.get("scheme"),
                "authority": item.get("authority"),
                "method": item.get("method"),
                "path": item.get("path"),
                "headers": item.get("headers"),
            }
            for item in relevant[:20]
        ],
        "execution": execution,
        "error": error,
        **patch,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--batch", required=True)
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument(
        "--sample", action="append", default=[],
        help="only diagnose this sample id (repeatable)",
    )
    args = parser.parse_args()

    config = BenchmarkConfig.load(args.config, project_root=args.config.resolve().parent, stage="test")
    settings = replace(config.settings(require_jadx=False), state_root=args.state_root.resolve())
    settings.state_root.mkdir(parents=True, exist_ok=False)
    orchestrator = Orchestrator(settings)
    source_state = config.runtime.state_root
    batch_path = source_state / "batches" / args.batch / "batch.json"
    batch = json.loads(batch_path.read_text(encoding="utf-8"))
    devices = settings.remote_devices or (settings.remote_device,)
    slot_by_serial = {device.expected_serial: slot for slot, device in enumerate(devices)}
    grouped: list[list[dict[str, Any]]] = [[] for _ in devices]
    unavailable: list[dict[str, Any]] = []
    for item in batch.get("test_runs", []):
        if args.sample and item["sampleid"] not in args.sample:
            continue
        source_root = source_state / "runs" / item["run_id"]
        if not (source_root / "submission" / "start.sh").is_file():
            unavailable.append({
                "sample": item["sampleid"],
                "source_run_id": item["run_id"],
                "outcome": "no_submission",
                "error": item.get("error"),
            })
            continue
        task = TaskManifest.load_private(source_root / "task-private.json")
        context_path = source_root / "submission-context.json"
        context = (
            json.loads(context_path.read_text(encoding="utf-8"))
            if context_path.is_file() else {"domains": [], "loopback": None}
        )
        slot = slot_by_serial[str(task.device_identity)]
        grouped[slot].append({
            "item": item,
            "source_root": source_root,
            "task": task,
            "context": context,
            "slot": slot,
        })

    def execute_slot(assigned: list[dict[str, Any]]) -> list[dict[str, Any]]:
        results = []
        for value in assigned:
            item = value["item"]
            safe = re.sub(r"[^a-z0-9-]+", "-", item["sampleid"].lower()).strip("-")[:35]
            domain = f"diag-{safe}-{item['run_id'][-6:]}.wvb.test"
            domain_attempt = run_attempt(
                orchestrator,
                value["source_root"],
                value["task"],
                value["slot"],
                item["sampleid"],
                item["run_id"],
                value["context"],
                "domain",
                domain,
            )
            result = {
                "sample": item["sampleid"],
                "source_run_id": item["run_id"],
                "device_slot": value["slot"],
                "original_submitted": bool(item.get("submitted")),
                "original_context": value["context"],
                "domain_attempt": domain_attempt,
            }
            if domain_attempt["request_count"]:
                result["outcome"] = "domain_callback_ok"
            else:
                loopback_attempt = run_attempt(
                    orchestrator,
                    value["source_root"],
                    value["task"],
                    value["slot"],
                    item["sampleid"],
                    item["run_id"],
                    value["context"],
                    "loopback",
                    domain,
                )
                result["loopback_attempt"] = loopback_attempt
                result["outcome"] = (
                    "domain_callback_failed"
                    if loopback_attempt["request_count"]
                    else "url_load_not_confirmed"
                )
            results.append(result)
            print(json.dumps({
                "sample": result["sample"],
                "outcome": result["outcome"],
                "domain_requests": domain_attempt["request_count"],
                "loopback_requests": result.get("loopback_attempt", {}).get("request_count"),
            }, ensure_ascii=False), flush=True)
        return results

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(execute_slot, assigned) for assigned in grouped if assigned]
        results = [item for future in futures for item in future.result()]
    report = {
        "version": 1,
        "batch_id": args.batch,
        "created_at": datetime.now(UTC).isoformat(),
        "source_state_root": str(source_state),
        "diagnostic_state_root": str(settings.state_root),
        "summary": {
            "domain_callback_ok": sum(item["outcome"] == "domain_callback_ok" for item in results),
            "domain_callback_failed": sum(item["outcome"] == "domain_callback_failed" for item in results),
            "url_load_not_confirmed": sum(item["outcome"] == "url_load_not_confirmed" for item in results),
            "no_submission": len(unavailable),
        },
        "results": sorted(results + unavailable, key=lambda item: item["sample"]),
    }
    output = settings.state_root / "domain-diagnostic-report.json"
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"report": str(output), **report["summary"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
