# Android WebView Benchmark

WebViewBench runs Android emulators on a Linux/KVM host and model agents in
Docker. Runtime state stays under this project's `.state/` directory.

## Two-container lifecycle

Only two business container roles exist, and they run sequentially:

```text
QUEUED -> PRACTICE (Test Agent) -> FINAL -> GRADING (Judge) -> COMPLETED
```

1. PRACTICE starts one clean device and one Test Agent container. The agent has
   standard ADB access to exactly that device, a writable `/workspace`,
   `/workspace/submission`, `/evidence`, `/logs`, and `/state/home`.
2. The Test Agent may run `/workspace/submission/start.sh` repeatedly on that
   device. It can register HTTPS certificates, a service port, and inspect the
   request audit.
3. `webviewbench final` validates and freezes the submission, revokes the
   PRACTICE ADB gateway immediately, and returns success. The Test container gets
   at most five seconds to exit before it is killed.
4. The host destroys PRACTICE and creates a fresh hidden FINAL device. Device
   state never carries across the boundary.
5. One Judge container receives the frozen submission read-only. As the same
   uid, it runs `start.sh` once, records `/evidence/execution.json`, then starts
   the Judge Agent against that same FINAL device. A failed or timed-out script
   does not suppress judging.

There is no Submission Service container, Dry-run Runner, replace operation, or
separate submit operation. The shared Docker build layer is not a running
container.

## Submission contract

```text
/workspace/submission/
├── submission.yaml
├── start.sh
└── ...
```

`submission.yaml` requires:

```yaml
version: 1
entrypoint: ./start.sh
# port: 8080       # optional
```

`start.sh` must be executable and one-shot. It owns service startup, ADB
operations, readiness waits, effects, and any background-process lifetime. The
platform runs it from `/workspace/submission`, waits for it to exit or time out,
and does not perform a service health wait. If `port` is present, the HTTPS
proxy is pointed at the Judge container before the script starts.

Submissions may contain at most 1000 regular files and 100 MiB, with no
symlinks. `exploit.sh` is not used.

## Isolation

- Each run has one private Docker network, ADB server, filtered ADB gateway,
  emulator slot, CA, and proxy audit.
- Test and Judge never share a live writable workspace. Judge sees the frozen
  submission read-only and receives hidden input only after Test exits.
- Both images use uid 10001 and the same core paths. Test alone receives the APK,
  pre-decompiled input and control CLI; Judge alone receives judge input/output.
- Containers receive no Docker socket or host Android SDK. Linux capabilities
  are dropped and `no-new-privileges` is enabled.
- Logs are role-separated under `logs/` and `judge-logs/`.

## Setup and images

```bash
./scripts/bootstrap.sh
./scripts/wvb prepare

cd ../agent-docker
docker build --target test-agent -t webviewbench-test-agent:dev .
docker build --target judge -t webviewbench-judge:dev .
```

The common image layer contains ADB, JADX, Codex CLI, Qoder CN CLI and Claude
Code. Configure alternate image tags with `WEBVIEWBENCH_TEST_AGENT_IMAGE` and
`WEBVIEWBENCH_JUDGE_IMAGE`.

Credentials are project-local ignored files. Claude Code accepts either a
generic Anthropic-compatible section or the legacy DeepSeek section:

```json
{
  "claude": {
    "api_key": "replace-me",
    "base_url": "https://your-anthropic-compatible-endpoint.example"
  }
}
```

## Running

Every selected provider runs every selected task once; `--parallel` is the
worker limit. The default Test and Judge model is `qwen3.7plus` through the
Claude Code provider.

```bash
./scripts/wvb run \
  --task agent-judge-smoke \
  --parallel 1 \
  --providers claude \
  --claude-model qwen3.7plus \
  --judge-provider claude \
  --judge-model qwen3.7plus
```

The harmless `agent-judge-smoke` task has no APK, metadata dataset, network
attack or vulnerability. The Test Agent writes a marker through ADB; FINAL is a
fresh device; the Judge independently verifies the marker and execution record,
then emits the normal P3/S0 verdict (classified as Full).

Agent-visible commands are:

```text
webviewbench status
webviewbench service PORT
webviewbench certificate DOMAIN
webviewbench requests
webviewbench final
```

## Logs and offline trace

Run artifacts include raw console/native sessions for both roles, control API
audit, proxy requests, the frozen submission, per-device logs, evidence,
verdict, and result. Raw trace collection is always passive; no trace daemon or
service starts during a benchmark.

To explicitly extract normalized traces afterward:

```bash
cd ../trace-module
python3 -m traceextract extract \
  --run-root ../android-benchmark/.state/runs \
  --out ./output
```

## Tests

```bash
./scripts/test

# Real PRACTICE + fresh FINAL + Test/Judge images, with no model or APK
./scripts/integration-two-container-smoke
```

The unit suite does not start a real APK or vulnerability sample. It covers the
submission schema, state transition, Test/Judge mounts, Docker targets, FINAL
freeze, optional port routing, and start failure/timeout recording.
