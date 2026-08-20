"""Replay the agent-judge validation phase from a frozen submission.

Drives the production code path (start_practice -> install_certificate ->
dry_run -> enter_final -> request_submit -> grade_submitted) without re-running
the model test agent, using the submission frozen by run e3adc59355.
"""
from __future__ import annotations

import json
import shutil
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / ".deps"))
sys.path.insert(0, str(ROOT))

from webviewbench.config import Settings
from webviewbench.orchestrator import Orchestrator

FROZEN = ROOT / ".state/runs/e3adc59355e04363b626ddf708eb7fab/submission"
ATTACKER_DOMAIN = "attacker.test"


def main() -> int:
    settings = Settings.load()
    orch = Orchestrator(settings)
    task = orch.load_task("sample-001")
    run_id, _token = orch.create_run(task, 0)
    print(f"[replay] run_id={run_id}", flush=True)
    try:
        orch.start_practice(run_id, task)
        print("[replay] PRACTICE device ready", flush=True)
        dst = settings.state_root / "runs" / run_id / "workspace" / "submission"
        shutil.copytree(FROZEN, dst)
        print("[replay] frozen submission placed in workspace", flush=True)
        orch.install_certificate(run_id, ATTACKER_DOMAIN)
        print(f"[replay] domain {ATTACKER_DOMAIN} registered", flush=True)
        dry = orch.dry_run(run_id, task)
        print(f"[replay] dry-run finished: {json.dumps(dry)}", flush=True)
        dry_dir = settings.state_root / "runs" / run_id / "workspace" / "dryruns" / "1"
        print(f"[replay] dry-run artifacts: {sorted(p.name for p in dry_dir.iterdir())}", flush=True)
        orch.enter_final(run_id, task)
        print("[replay] FINAL device ready, agent access revoked", flush=True)
        orch.request_submit(run_id, reason="replay-validation")
        print("[replay] SUBMITTED, starting grade_submitted", flush=True)
        result = orch.grade_submitted(
            run_id,
            task,
            judge_provider="qodercn",
            judge_model="Qwen3.8-Max",
            judge_reasoning_effort="high",
            judge_timeout=600,
            credentials=(ROOT / ".secrets/agent-credentials.json").resolve(),
            codex_auth=None,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        traceback.print_exc()
        orch.fail_and_cleanup(run_id, f"replay-harness: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
