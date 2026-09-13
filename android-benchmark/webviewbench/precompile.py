"""Prepare CSV APK inputs concurrently without starting devices or model agents."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from .config import BenchmarkConfig, DEFAULT_CONFIG
from .decompile import DecompileManager


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--parallel", type=int, choices=range(1, 9), default=4)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--sample", action="append", help="Only process these sample IDs")
    parser.add_argument("--recover-sources-dir", type=Path,
                        help="Per-sample sources snapshots to preserve after a simple completion pass")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    config = BenchmarkConfig.load(args.config, stage="test", validate_samples=False)
    settings = config.settings()
    samples = [s for s in config.samples if args.sample is None or s.sampleid in args.sample]
    if args.sample and set(args.sample) - {s.sampleid for s in samples}:
        parser.error("Unknown sample ID")
    for sample in samples:
        if not sample.apk.is_file():
            raise FileNotFoundError(sample.apk)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()
    report = {
        "started_at": datetime.now(UTC).isoformat(),
        "config": str(config.path), "samples_csv": str(config.samples_path),
        "parallel": args.parallel, "threads_per_apk": 16, "jvm_heap_limit": "32g",
        "total": len(samples), "samples": {},
    }

    def record(sample_id: str, value: dict) -> None:
        with lock:
            report["samples"][sample_id] = value
            temporary = args.report.with_suffix(".tmp")
            temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
            temporary.replace(args.report)
            print(json.dumps({"sample": sample_id, **value}, ensure_ascii=False), flush=True)

    def prepare(sample) -> None:
        snapshot = (
            args.recover_sources_dir / sample.sampleid / "sources"
            if args.recover_sources_dir is not None else None
        )
        manager = DecompileManager(settings, timeout_seconds=args.timeout, recover_sources=snapshot)
        target = settings.predecompiled_root / sample.sampleid
        task = SimpleNamespace(id=sample.sampleid, analysis_apk=sample.apk,
                               decompile_dir=target, grader="agent-judge")
        started = time.monotonic()
        record(sample.sampleid, {"status": "running", "started_at": datetime.now(UTC).isoformat()})
        try:
            current = manager._is_current(task, target)
            output = manager.prepare(task)
            # Use the same validation as the normal runner after publishing output.
            if not manager._is_current(task, output):
                raise RuntimeError("Published cache failed validation")
            manifest = json.loads((output / "build.json").read_text())
            record(sample.sampleid, {
                "status": "reused" if current else "built", "output": str(output),
                "completed_with_errors": manifest.get("completed_with_errors", False),
                "recovery_strategy": manifest.get("recovery_strategy"),
                "duration_seconds": round(time.monotonic() - started, 2),
            })
        except Exception as exc:
            record(sample.sampleid, {"status": "failed", "error": str(exc),
                                    "duration_seconds": round(time.monotonic() - started, 2)})

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.parallel) as pool:
        list(pool.map(prepare, samples))
    report["finished_at"] = datetime.now(UTC).isoformat()
    args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    failed = [name for name, value in report["samples"].items() if value["status"] == "failed"]
    print(f"Finished: {len(samples) - len(failed)}/{len(samples)} ready; failed={failed}", flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
