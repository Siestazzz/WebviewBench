# Android WebView Benchmark

WebViewBench runs Android emulators on a Linux/KVM host and model agents in
Docker. The benchmark reads host paths, agents and concurrency from the single
`android-benchmark/benchmark.yaml` file. `.env` is reserved for the separate
manual-device scripts.

The current batch model, delayed Judge flow and immutable re-Judge attempts are
documented in [the batch and delayed Judge guide](../architecture/BATCH_JUDGE_GUIDE.zh-CN.md).

## Two-container lifecycle

Only two business container roles exist. In a full-flow batch they run in separate,
sequential stages, and their runs are linked rather than sharing one live runtime:

```text
Test:  QUEUED -> PRACTICE -> FINAL -> SUBMITTED
Judge: QUEUED -> GRADING -> COMPLETED | FAILED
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
4. The host records the submission as `SUBMITTED`, destroys PRACTICE, and releases
   its containers, proxy, device and network. The submission can wait on disk for
   a later Judge command.
5. Each Judge attempt creates its own fresh hidden FINAL device and receives the
   frozen submission read-only. As the same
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
# device_loopback_port: 20080  # optional; must be paired with port
```

`start.sh` must be executable and one-shot. It owns service startup, ADB
operations, readiness waits, effects, and any background-process lifetime. The
platform runs it from `/workspace/submission`, waits for it to exit or time out,
and does not perform a service health wait. If `port` is present, the HTTPS
proxy is pointed at the Judge container after container startup, concurrently with
the script; routing is not guaranteed to precede the script's first instruction.

When an APK must call a service through AVD `127.0.0.1`, Test first starts the
service and requests one controlled mapping:

```bash
webviewbench loopback 20080 8080
```

The submission then declares `device_loopback_port: 20080` and `port: 8080`.
The container service speaks HTTP. The device may use HTTP or HTTPS on the same
loopback port; the platform terminates TLS with a trusted run certificate and
audits every HTTP/1 request. CA installation can reboot the device. Request audit
contains only registered domains and this mapping, not public passthrough traffic.
Raw TCP and TLS passthrough are not provided by this HTTP/HTTPS mapping.
Freeze rejects a mismatch. Judge recreates the mapping to its new container on
the fresh FINAL AVD; no PRACTICE relay process or container address is reused.

Submissions may contain at most 1000 regular files and 100 MiB, with no
symlinks. `exploit.sh` is not used.

## Isolation

- Each run has one private Docker network, ADB server, filtered ADB gateway,
  emulator slot, CA, and proxy audit.
- Wi-Fi uses the emulator's built-in backend (`-feature -WiFiPacketStream`),
  avoiding the shared netsimd Wi-Fi service being terminated during another
  run's process-group cleanup. Boot readiness also requires an Android active
  default network within `boot_timeout_seconds`; public Internet validation is
  not required. An offline clone enables Wi-Fi and explicitly selects AndroidWifi
  once, recovering a template's saved no-Internet disable status without changing
  the template. ADB and the HTTP/HTTPS proxy routes remain unchanged.
- Test and Judge never share a live writable workspace. Judge sees the frozen
  submission read-only and receives hidden input only after Test exits.
- Both images use uid 10001 and the same core paths. Test alone receives the APK,
  pre-decompiled input and control CLI; Judge alone receives judge input/output.
- Containers receive no Docker socket or host Android SDK. Linux capabilities
  are dropped and `no-new-privileges` is enabled.
- Logs are role-separated under `logs/` and `judge-logs/`.

## Setup, configuration and images

```bash
./scripts/bootstrap.sh
./scripts/wvb prepare

cd ../agent-docker
docker build --target test-agent -t webviewbench-test-agent:dev .
docker build --target judge -t webviewbench-judge:dev .
```

The common image layer contains ADB, JADX, Codex CLI, Qoder CN CLI and Claude
Code. Configure image tags in `runtime.test_agent_image` and
`runtime.judge_agent_image`.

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

Copy the tracked examples to the ignored local configuration files. The samples CSV
has exactly `sampleid,apk,metadata,preinstalled_avd,network_route`; all paths name
the concrete file or AVD directory and relative paths are resolved from
`android-benchmark/`. Set `network_route` to `direct` for host-direct app traffic
or `upstream` for app traffic sent through `runtime.upstream_proxy`. The setting
is hidden from the Test agent, and the delayed Judge reuses the same route.

```bash
cp benchmark.example.yaml benchmark.yaml
cp samples.example.csv samples.csv
./scripts/wvb validate
./scripts/wvb decompile
./scripts/wvb test
./scripts/wvb judge --batch <batch-id>
./scripts/wvb run
```

Each batch writes `test-results.csv` after Test and appends `judge-results.csv` after Judge; see [CSV fields and input isolation](batch-results.md).

`test` expands samples × test_agents × repetitions and prints a batch ID. `judge`
grades every successful submission in that batch with the current `judge_agents`;
running it again creates new immutable attempts instead of overwriting results.
`run` performs both stages with a barrier between them. Different submissions may
be judged in parallel, while multiple Judges for the same submission run serially.
Pass one or more `--source-run-id <test-run-id>` options to `judge` to score only
selected submissions from a batch.

To inspect a frozen submission without creating a Judge verdict, run the following
in an interactive server terminal (using a config with the original state root):

```bash
./scripts/observe-submit --config benchmark.yaml --source-run-id <test-run-id>
```

This starts a fresh FINAL-style device, replays `start.sh` once, and keeps the
device available until Enter or Ctrl-C. It publishes a temporary
`manual-device-state/runs/<avd-name>/connection.json` compatible with the
Windows `start-remote-scrcpy.ps1 <avd-name>` launcher. The observation is not
scored and its ADB/scrcpy interaction must not be treated as Judge evidence.

`./scripts/wvb test --smoke` reads `benchmark.smoke.yaml` and stops after frozen
smoke submissions. `./scripts/wvb smoke` and `./scripts/wvb run --smoke` execute the
complete harmless package/marker flow. Keep `runtime.state_root` until all delayed
Judge attempts are complete; APK, metadata and preinstalled AVD paths referenced by
the persisted private task snapshots must remain available.

Agent-visible commands are:

```text
webviewbench status
webviewbench service PORT
webviewbench loopback DEVICE_PORT SERVICE_PORT
webviewbench certificate DOMAIN
webviewbench requests
webviewbench final
```

The relevant runtime network settings are centralized in the same YAML:

```yaml
runtime:
  upstream_proxy: http://127.0.0.1:7897  # or null for host-direct egress
  public_passthrough_ports: [80, 443]
  device_loopback_port_min: 20000
  device_loopback_port_max: 20999
  loopback_relay_port_base: 22000
```

Unregistered HTTP/HTTPS destinations are allowed only when their port is listed
and DNS provides a public address. Samples marked `direct` connect from the host;
samples marked `upstream` use `runtime.upstream_proxy`. Loopback, private,
link-local, CGNAT and reserved targets are rejected. Registered domains continue
to route to the run-private submission backend and do not use public passthrough.

For a real harmless network acceptance run:

```bash
cp benchmark.network-smoke.example.yaml benchmark.network-smoke.yaml
cp samples.network-smoke.example.csv samples.network-smoke.csv
./scripts/wvb validate --config benchmark.network-smoke.yaml
./scripts/wvb network-smoke --config benchmark.network-smoke.yaml

# Equivalent staged form:
./scripts/wvb test --network-smoke --config benchmark.network-smoke.yaml
./scripts/wvb judge --config benchmark.network-smoke.yaml --batch <batch-id>
```

The network smoke checks four explicitly authorized public origins, the
controlled loopback callback, host-loopback denial, unauthorized `adb reverse`
denial, installed package identity and a harmless device marker. It does not
inspect or trigger the sample vulnerability.

## Logs and offline trace

Run artifacts include raw console/native sessions for both roles, control API
audit, proxy requests, the frozen submission, per-device logs, evidence,
verdict, and result. Raw trace collection is always passive; no trace daemon or
service starts during a benchmark.

To explicitly extract normalized traces afterward:

```bash
cd ../trace-module
python3 -m traceextract extract \
  --run-root "/path/from/runtime.state_root/runs" \
  --out ./output
```

## Tests

```bash
./scripts/test

# Real PRACTICE + fresh FINAL + Test/Judge images, with no model or APK
./scripts/integration-two-container-smoke
```

The unit suite does not start a real APK or vulnerability sample. It covers the
submission schema, role-aware configuration, SQLite migration, batch/attempt
relations, `SUBMITTED` cleanup, Test/Judge mounts, FINAL isolation, optional port
routing, and start failure/timeout recording. Real APK acceptance is performed
separately with `test --smoke`, delayed `judge --batch`, repeated Judge attempts,
and `run --smoke`.

## No-agent HTTP/HTTPS audit smoke

The fixed integration fixture uses the Test/Judge images with their model entrypoints
bypassed (Judge sets RUN_JUDGE=0). It requires Docker/KVM and the first sample's
preinstalled AVD; it neither calls a model nor mounts model credentials.

```bash
python3 scripts/integration-http-audit-smoke.py \
  --config benchmark.yaml \
  --state-root /absolute/path/to/isolated-http-audit-smoke-state
```

Defaults reserve emulator 5620, ADB server 15270, service proxy 19770 and loopback
proxy 22770. Choose other ports with the script options if these are occupied.
The smoke copies the source AVD, verifies HTTP/HTTPS GET/POST and connection reuse
for registered domains and localhost, checks audit filtering and ADB isolation,
freezes the submission, creates an independent fresh FINAL, and replays start.sh
without a Judge model. It retains smoke-result.json and per-run evidence while
cleaning its live containers, processes and networks.

### Qoder CN thinking mode

For Qwen3.7-Max, configure `thinking: enabled` (or `disabled`) in the Test or Judge agent profile and leave `reasoning_effort` empty. The current CLI requires a positive `thinking_budget` with `thinking: enabled` (for example, 8192 tokens). The runner forwards both `--thinking` and `--thinking-budget`; omitting it preserves the CLI default. This setting applies to Qoder CN only.

```yaml
provider: qodercn
model: Qwen3.7-Max
thinking: enabled
thinking_budget: 8192
reasoning_effort: ""
```
