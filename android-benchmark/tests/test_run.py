import hashlib
import json
from pathlib import Path

from webviewbench.config import (
    AgentProfile,
    BenchmarkConfig,
    RuntimeConfig,
    SampleSpec,
)
from webviewbench.run import AgentJob, RunResult, aggregate_exit_code, build_jobs, task_for_job


def profile(agent_id: str, provider: str = "claude") -> AgentProfile:
    return AgentProfile(
        id=agent_id,
        provider=provider,
        model=f"{agent_id}-model",
        auth=Path("auth.json"),
        timeout_seconds=60,
    )


def sample(sampleid: str) -> SampleSpec:
    return SampleSpec(sampleid, Path("a.apk"), Path("m.json"), Path("a.avd"))


def test_build_jobs_is_sample_test_judge_repetition_cartesian_product() -> None:
    jobs = build_jobs(
        [sample("one")],
        [profile("qoder", "qodercn"), profile("claude")],
        [profile("judge")],
        1,
        task_kind="agent-judge-apk-smoke",
    )
    assert len(jobs) == 2
    assert [(job.sample.sampleid, job.test_agent.id, job.judge_agent.id, job.repetition) for job in jobs] == [
        ("one", "qoder", "judge", 1),
        ("one", "claude", "judge", 1),
    ]
    assert all(job.task_kind == "agent-judge-apk-smoke" for job in jobs)


def test_two_sample_smoke_matrix_contains_four_parallelizable_jobs() -> None:
    jobs = build_jobs(
        [sample("one"), sample("two")],
        [profile("qoder", "qodercn"), profile("claude")],
        [profile("judge")],
        1,
        task_kind="agent-judge-apk-smoke",
    )
    assert len(jobs) == 4
    assert [
        (job.sample.sampleid, job.test_agent.id, job.judge_agent.id)
        for job in jobs
    ] == [
        ("one", "qoder", "judge"),
        ("one", "claude", "judge"),
        ("two", "qoder", "judge"),
        ("two", "claude", "judge"),
    ]


def test_formal_and_smoke_jobs_inject_direct_sample_inputs_and_templates(
    tmp_path: Path,
) -> None:
    apk = tmp_path / "target.apk"
    apk.write_bytes(b"apk")
    metadata = tmp_path / "metadata.json"
    metadata.write_text(
        json.dumps(
            {
                "package_name": "example.package",
                "version": "1",
                "affected_activity": [],
                "vuln_types": [],
                "root_cause": [],
                "exploit_progress": "P3",
                "severity_max": "S0",
                "patch_info": {
                    "patched_apks_sha256": {
                        "apk/target.apk": hashlib.sha256(apk.read_bytes()).hexdigest()
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    avd = tmp_path / "sample.avd"
    avd.mkdir()
    (avd / "config.ini").write_text("avd.id=sample\n", encoding="utf-8")
    prompts = tmp_path / "prompts"
    prompts.mkdir()
    (prompts / "task-agent-judge.md").write_text("formal template", encoding="utf-8")
    (prompts / "task-apk-smoke.md").write_text("smoke template", encoding="utf-8")
    sample_spec = SampleSpec("sample", apk, metadata, avd)
    test = profile("test")
    judge = profile("judge")
    config = BenchmarkConfig(
        path=tmp_path / "benchmark.yaml",
        project_root=tmp_path,
        samples_path=tmp_path / "samples.csv",
        runtime=RuntimeConfig(
            android_sdk_root=tmp_path / "sdk",
            jadx_path=tmp_path / "jadx",
            state_root=tmp_path / "state",
            predecompiled_root=tmp_path / "decompiled",
        ),
        test_agents=(test,),
        judge_agents=(judge,),
        samples=(sample_spec,),
    )

    formal = task_for_job(config, AgentJob(sample_spec, test, judge, 1))
    smoke = task_for_job(
        config,
        AgentJob(sample_spec, test, judge, 1, "agent-judge-apk-smoke"),
    )

    for task in (formal, smoke):
        assert task.analysis_apk == apk
        assert task.metadata == metadata
        assert task.preinstalled_avd == avd
        assert task.decompile_dir == tmp_path / "decompiled" / "sample"
    assert formal.prompt == "formal template"
    assert formal.grader == "agent-judge"
    assert smoke.prompt == "smoke template"
    assert smoke.grader == "agent-judge-apk-smoke"
    assert smoke.smoke_marker == "/data/local/tmp/webviewbench-apk-smoke.txt"


def result(code: int) -> RunResult:
    return RunResult(
        "run", "sample", 0, "test", "claude", "model",
        "judge", "claude", "model", 1, 0, {"classification_code": code},
    )


def test_aggregate_exit_codes() -> None:
    assert aggregate_exit_code([result(0)]) == 0
    assert aggregate_exit_code([result(11), result(11)]) == 11
    assert aggregate_exit_code([result(0), result(12)]) == 13
    assert aggregate_exit_code([result(0), result(20)]) == 20
