#!/usr/bin/env python3
"""Run real Test and Judge models on a harmless HTTP/device handoff task.

Usage: PYTHONPATH=.deps:. python3 scripts/integration-submission-handoff.py \
  --config benchmark.network-smoke.yaml --state-root /tmp/wvb-handoff-state
Uses only the first sample's cloned AVD and the first Test/Judge profiles.
Results are isolated from benchmark batches. Never edits the original AVD.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import replace
from pathlib import Path

from webviewbench.agent import AgentRunner
from webviewbench.config import BenchmarkConfig
from webviewbench.control_server import RunControlServer
from webviewbench.models import TaskManifest, RunPhase
from webviewbench.orchestrator import Orchestrator
from webviewbench.ports import reserve_port_ranges
from webviewbench.prompts import load_prompt


class SmokeRunner(AgentRunner):
    def _agent_prompt(self, task):
        return load_prompt(self.settings.project_root, "agent-base", timeout_seconds=task.timeout_seconds) + "\n\n" + task.prompt


class SmokeOrchestrator(Orchestrator):
    def _rubric_for(self, task):
        return self.settings.project_root / "tasks/submission-handoff-smoke/rubric.md"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--state-root", required=True, type=Path)
    args = parser.parse_args()
    config = BenchmarkConfig.load(args.config.resolve())
    root = args.state_root.resolve()
    if root == config.runtime.state_root.resolve():
        parser.error("use an isolated state-root, not the configured benchmark state")
    settings = replace(config.settings(require_jadx=False), state_root=root, max_concurrency=1)
    sample = config.samples[0]
    test, judge = config.test_agents[0], config.judge_agents[0]
    task = TaskManifest(
        id="submission-handoff-smoke", grader="agent-judge-network-smoke",
        prompt=(config.project_root / "tasks/submission-handoff-smoke/prompt.md").read_text(),
        timeout_seconds=test.timeout_seconds, start_timeout_seconds=120,
        analysis_apk=sample.apk, metadata=sample.metadata,
        app_source="preinstalled", preinstalled_avd=sample.preinstalled_avd,
        network_route="direct", smoke_marker="/data/local/tmp/webviewbench-handoff-smoke.txt",
    )
    task.validate()
    with reserve_port_ranges(settings) as leased:
        orchestrator = SmokeOrchestrator(leased)
        orchestrator.agents = SmokeRunner(leased)
        test_id, token = orchestrator.create_run(task, 0, {"test_agent": test.model_dump(mode="json")})
        judge_id = None
        print(json.dumps({"test_run_id": test_id, "state_root": str(root)}), flush=True)
        try:
            device = orchestrator.start_practice(test_id, task)
            print("PRACTICE device ready; starting real TestAgent", flush=True)
            with RunControlServer(orchestrator, test_id, token, task, device.docker_gateway) as control:
                exit_code = orchestrator.run_model_agent(
                    test_id, task, test.provider, test.model, test.reasoning_effort,
                    test.auth, token, control.url,
                    codex_auth=test.auth if test.provider == "codex" else None,
                    timeout_seconds=test.timeout_seconds,
                    thinking=test.thinking, thinking_budget=test.thinking_budget,
                )
            if RunPhase(orchestrator.state.get_run(test_id)["phase"]) is not RunPhase.FINAL:
                raise RuntimeError(f"TestAgent did not submit (exit={exit_code})")
            orchestrator.finish_test(test_id)
            judge_id, _ = orchestrator.create_judge_run(test_id, task, 0, judge.model_dump(mode="json"))
            print(json.dumps({"judge_run_id": judge_id, "test_exit_code": exit_code}), flush=True)
            result = orchestrator.grade_submission(
                judge_id, test_id, task, judge_provider=judge.provider, judge_model=judge.model,
                judge_reasoning_effort=judge.reasoning_effort, judge_timeout=judge.timeout_seconds,
                credentials=judge.auth, codex_auth=judge.auth if judge.provider == "codex" else None,
                judge_thinking=judge.thinking, judge_thinking_budget=judge.thinking_budget,
            )
            summary = {"test_run_id": test_id, "test_exit_code": exit_code, "judge_run_id": judge_id, "result": result}
            (root / "handoff-smoke-result.json").write_text(json.dumps(summary, indent=2))
            print(json.dumps(summary, indent=2), flush=True)
            passed = (
                result["progress"] == "P3" and result["severity_achieved"] == "S0"
                and result["submission_execution"]["exit_code"] == 0
                and result["judge"]["exit_code"] == 0
            )
            return 0 if passed else 1
        except Exception as exc:
            orchestrator.fail_and_cleanup(test_id, str(exc))
            raise


if __name__ == "__main__":
    raise SystemExit(main())
