# Android WebView Benchmark MVP

This project runs Android emulators directly on the Linux/KVM host. Agent containers
stay in Docker and can reach only their run-scoped ADB gateway and control API. All
runtime state remains under this project's `.state/` directory.

## Current lifecycle

Every agent starts with a clean **PRACTICE** device and remains alive while devices are
changed behind the stable run gateway:

1. The runner creates a run, private Docker network, ADB server and practice emulator.
   The practice device is the only device the agent ever gets; it is never replaced.
2. The agent dynamically tests its solution through standard `adb`.
3. The agent can run an HTTP service in its own container, register its port with
   `webviewbench service PORT`, and register one or more HTTPS domains with
   `webviewbench certificate DOMAIN`. The run proxy routes only registered domains to
   that service and records requests.
4. It may run `webviewbench dryrun` any number of times to rehearse the submission:
   the current `/workspace/submission` is snapshotted, started in exactly the graded
   restricted container, registered domains are temporarily routed to it, and
   `exploit.sh` runs against the practice device with the same environment grading
   uses. Exit code, stdout/stderr and `/evidence` land in `/workspace/dryruns/<n>/`
   for the agent to inspect. A dry-run never grades anything and never swaps devices.
5. Before FINAL, the agent writes an executable submission under
   `/workspace/submission`. Once satisfied, it runs `webviewbench final`. This freezes
   the submission, starts it in a new restricted container, destroys PRACTICE, and
   waits for an identical clean FINAL emulator.
6. The agent can dynamically test the frozen service from FINAL, reinstall the
   run-scoped CA, and write final device state. It then runs `webviewbench submit`.
7. Submit immediately revokes the run-facing ADB gateway and token. The hidden host
   grader checks that same FINAL device and the frozen service, then cleanup removes
   runtime disks, containers, processes, private keys and the private network.

For `agent-judge` tasks the final phase is hidden: the agent's ADB access is revoked
the moment FINAL starts, and grading runs one merged judge container whose entrypoint
first executes the frozen `exploit.sh` (recording `/evidence/exploit/execution.json`)
and then starts the judge model in the same container. The judge does its own adb
verification; the host does not pre-collect device evidence.

The included `write-file` task is intentionally small. It checks both benchmark paths:
the agent writes `/data/local/tmp/webviewbench-result.txt` on FINAL and submits a tiny
HTTPS response service. The hidden grader reads the file and actively probes the frozen
service after agent access has been revoked.

## Safety boundary

- Emulators use project-local AVD clones under `.state/`; the host default ADB server
  and unrelated AVDs are not used.
- Each slot has a different emulator port and private ADB server. The agent-facing ADB
  proxy filters discovery and pins all transports to that run's serial.
- Each run has an internal Docker network. Control API Bearer tokens are run-scoped.
- Agent containers receive no Docker socket, Android SDK, grader code or host files.
- Formal services reuse the configured agent image, but run in a fresh container with
  no model credentials, ADB gateway, control token or agent workspace. Only the frozen
  submission is mounted read-only; the root filesystem is read-only and all Linux
  capabilities are dropped.
- Each run owns a CA. Its private key stays under the run's control-plane secrets and is
  deleted during cleanup. Agents can request installation only by supplying a valid
  public FQDN; IPs, wildcards, localhost, internal service names and reserved domains
  are rejected.
- No script edits `~/.zshrc`, `/etc`, global Python packages or Android SDK contents.
- Authentication defaults to ignored, mode-`0600` copies under `.secrets/`; benchmark
  runs do not read credentials from sibling projects.

## Setup

```bash
./scripts/bootstrap.sh
./scripts/wvb prepare
./scripts/wvb decompile --task sample-001
```

The already installed Android 31 Google APIs x86_64 image is used to create
`.state/base-avd`. Dependencies live in `.deps/`, not the global Python environment.
Every allocated emulator is provisioned with the pinned Android/Bionic curl asset at
`/system/bin/curl`. Its native resolver uses Android DNS, while an automatically restored
`adb reverse` route sends the wrapper's proxy traffic through device-local
`127.0.0.1:19000`; no `eth0` binding or synthetic `resolv.conf` is needed. Provisioning
restores adbd to the non-root `shell` identity before the agent is started.

Expected project-local credential files are:

```text
.secrets/codex-auth.json
.secrets/agent-credentials.json
```

They are ignored by git. The runner checks that the credential required by the selected
provider exists before allocating a device.

## Run agents with runtime-selected concurrency

Use the single `run` entry point. Repeat `--task` to select samples; every selected provider runs every selected task exactly once. `--parallel` is only the worker limit.

```bash
./scripts/wvb run \
  --task sample-001 \
  --parallel 1 \
  --providers qodercn \
  --qoder-model Qwen3.8-Max \
  --agent-timeout 3600 \
  --judge-provider qodercn \
  --judge-model Qwen3.8-Max
```

The test-agent timeout is capped at 3600 seconds. The worker count must not exceed `WEBVIEWBENCH_MAX_CONCURRENCY`, which defaults to 8.
Before allocating an emulator, Agent Judge tasks verify or build complete JADX output
with `--show-bad-code` under
`/HDD/d3008/WebViewBench/WebViewBench-predecompiled/<task-id>`. The APK and complete
decompilation are mounted read-only as `/inputs/target.apk` and `/inputs/decompile`.
Model containers use four CPUs and 8 GiB of memory. JADX remains installed for retrying
individual classes that failed during the complete pre-decompilation.

Artifacts are stored under `.state/runs/<run-id>/`, including:

- `logs/agent-console.log` and agent metadata;
- `logs/control-api.jsonl` lifecycle audit;
- `service/requests.jsonl` and `service/route.json` HTTPS routing audit;
- the frozen `submission/` and non-secret runtime metadata;
- per-generation emulator and ADB proxy logs;
- final grader evidence and `result.json`.

## Agent-visible commands

The runner mounts a small CLI into the agent container:

```text
webviewbench status
webviewbench dryrun
webviewbench service PORT
webviewbench certificate DOMAIN
webviewbench requests
webviewbench final
webviewbench submit
```

The CLI wraps the stable HTTP endpoints using an injected run-scoped token. Direct HTTP
API compatibility is retained at `GET /v1/run`, `POST /v1/dryrun`,
`POST /v1/certificates`, `POST /v1/service`, `GET /v1/site/requests`,
`POST /v1/device/final`, and `POST /v1/submit`.

The formal submission contract is deliberately image-agnostic and minimal:

```text
/workspace/submission/
├── submission.yaml   # version: 1, entrypoint: ./start.sh, port: <1-65535>
├── start.sh          # executable frozen attacker service
├── exploit.sh        # executable clean-device replay; required by agent-judge tasks
└── ...               # at most 1000 regular files / 100 MiB; no symlinks
```

`start.sh` must keep the service in the foreground and listen on `0.0.0.0` at the declared port. Every container that runs agent-authored scripts offers the same path contract: the submission at `/workspace/submission`, a writable `/evidence` for artifacts, and `/tmp` as scratch. In the formal service container `/evidence` and `/tmp` are ephemeral tmpfs; in the grading/dry-run container `/evidence` persists on the host.

For `agent-judge`, the test agent only receives the analysis APK; hidden metadata is injected into a separate judge-only secret volume after the test agent exits. FINAL is inaccessible to the test agent. Grading uses a single merged container: its entrypoint (`scripts/judge-entrypoint.sh`) runs the frozen `exploit.sh` first and then starts the judge model, which verifies effects with its own adb calls and writes `verdict.json`. The raw proxy audit log is mounted read-only at `/run/requests.jsonl` for the judge; the host derives the final classification from the verdict.

## Tests and recovery

```bash
./scripts/test

# Deterministic two-emulator practice/final integration (no model API use)
./scripts/integration-service-smoke

# Verify automatic /system/bin/curl provisioning and reboot persistence
PYTHONPATH=.deps:. python3 scripts/integration-curl-smoke.py
```

Normal completion cleans all live resources while retaining audit artifacts. If a runner
is interrupted, inspect only resources carrying WebViewBench labels and the device
metadata below `.state/runs`; do not kill the host default ADB server or unrelated
emulators.
