#!/usr/bin/env bash
#
# Run one of the three supported agents on one explicitly named APK.
# capture the container's stdout+stderr to logs/agent-console.log (live via tee),
# and let the agent decompile the APK itself with the jadx baked into the image.
#
# The captured log is named `agent-console.log` (NOT `conversation.log`) so the
# traceextract codex adapter can read it unchanged.
#
# Usage:
#   ./run-agent.sh --apk /path/to/app.apk --agent codex \
#     [--model gpt-5.5] [--reasoning-effort high] [--timeout 1800]
#   ./run-agent.sh --apk /path/to/app.apk --agent qodercn \
#     [--model Qwen3.7-Max] [--credentials ./credentials.json]
#
# Env passthrough: HTTP_PROXY / HTTPS_PROXY / ALL_PROXY / NO_PROXY are forwarded
# into the container if set in the host.  A localhost proxy (127.0.0.1) can't be
# reached from the default bridge network, and `--net host` is blocked when the
# daemon enables userns-remap, so a localhost proxy is auto-relayed onto the
# docker0 gateway via ../android-benchmark/webviewbench/tcp_relay.py (see
# TESTPLAN.md §risks, and webviewbench/agent.py `_proxy_environment`).
set -uo pipefail

AGENT=""
APK=""
MODEL=""
REASONING_EFFORT=""
TIMEOUT=3600
IMAGE="webviewbench-test-agent:dev"
MEMORY="8g"
CPUS="4"
CODEX_AUTH="${HOME}/.codex/auth.json"
CREDENTIALS=""
OUT_ROOT=""
NET="bridge"
RELAY_PID=""
PROXY_URL=""
SECRET_STAGE=""
MOUNT_CREDENTIALS=""
MOUNT_CODEX_AUTH=""

usage() {
  cat >&2 <<'EOF'
usage: run-agent.sh --apk <apk> --agent <codex|qodercn|claude> [options]

required:
  --apk <path>               APK to analyse (mounted read-only at /input/app.apk)
  --agent <name>             codex, qodercn, or claude

options:
  --model <id>               model id (omitted -> agent default)
  --reasoning-effort <e>     low|medium|high|xhigh (omitted -> agent default)
  --timeout <sec>            AGENT_TIMEOUT_SECONDS (default 3600)
  --codex-auth <path>        Codex auth.json (default ~/.codex/auth.json)
  --credentials <path>       credential bundle (required for qodercn/claude;
                             preferred for codex)
  --image <name>             agent image (default webviewbench-test-agent:dev)
  --memory <limit>           Docker memory limit (default 8g)
  --cpus <count>             Docker CPU limit (default 4)
  --out-root <dir>           where to create runs/<ts>-<agent>-<model>/ (default ./runs)
  --net <mode>               docker network mode (default bridge)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --apk) APK="$2"; shift 2 ;;
    --agent) AGENT="$2"; shift 2 ;;
    --model) MODEL="$2"; shift 2 ;;
    --reasoning-effort) REASONING_EFFORT="$2"; shift 2 ;;
    --timeout) TIMEOUT="$2"; shift 2 ;;
    --codex-auth) CODEX_AUTH="$2"; shift 2 ;;
    --credentials) CREDENTIALS="$2"; shift 2 ;;
    --image) IMAGE="$2"; shift 2 ;;
    --memory) MEMORY="$2"; shift 2 ;;
    --cpus) CPUS="$2"; shift 2 ;;
    --out-root) OUT_ROOT="$2"; shift 2 ;;
    --net) NET="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown arg: $1" >&2; usage; exit 64 ;;
  esac
done

# ---- validation -------------------------------------------------------------
[[ -n "$AGENT" ]] || { echo "error: --agent is required" >&2; exit 64; }
[[ "$AGENT" == "codex" || "$AGENT" == "qodercn" || "$AGENT" == "claude" ]] || { echo "error: --agent must be codex, qodercn, or claude" >&2; exit 64; }
[[ -n "$APK" && -f "$APK" ]] || { echo "error: --apk not found: ${APK:-<unset>}" >&2; exit 64; }
[[ "$TIMEOUT" =~ ^[1-9][0-9]*$ ]] || { echo "error: --timeout must be a positive integer" >&2; exit 64; }

APK="$(realpath -- "$APK")"
OUT_ROOT="${OUT_ROOT:-$(cd "$(dirname "$0")" && pwd)/runs}"

if [[ "$AGENT" == "qodercn" || "$AGENT" == "claude" ]]; then
  CREDENTIALS="${CREDENTIALS:-$(cd "$(dirname "$0")" && pwd)/credentials.json}"
  [[ -f "$CREDENTIALS" ]] || { echo "error: $AGENT credentials not found: $CREDENTIALS" >&2; exit 64; }
  CREDENTIALS="$(cd "$(dirname "$CREDENTIALS")" && pwd)/$(basename "$CREDENTIALS")"
elif [[ -n "$CREDENTIALS" ]]; then
  [[ -f "$CREDENTIALS" ]] || { echo "error: codex credentials not found: $CREDENTIALS" >&2; exit 64; }
  CREDENTIALS="$(realpath -- "$CREDENTIALS")"
else
  [[ -f "$CODEX_AUTH" ]] || { echo "error: codex auth not found: $CODEX_AUTH (use --codex-auth)" >&2; exit 64; }
  CODEX_AUTH="$(cd "$(dirname "$CODEX_AUTH")" && pwd)/$(basename "$CODEX_AUTH")"
fi

# Model id mapping (mirrors run-agent.ps1).
provider_model="$MODEL"
case "$AGENT/${MODEL,,}" in
  codex/gpt5.5) provider_model="gpt-5.5" ;;
  qodercn/qwen3.7max) provider_model="Qwen3.7-Max" ;;
  claude/deepseekv4flash) provider_model="deepseek-v4-flash" ;;
  claude/qwen3.7plus) provider_model="qwen3.7plus" ;;
esac

# ---- localhost proxy relay -------------------------------------------------
# If the host's proxy is a localhost proxy (e.g. clash on 127.0.0.1:11451), the
# default bridge network cannot reach 127.0.0.1 inside the container, and
# `--net host` is blocked when the daemon has userns-remap enabled.  Mirror the
# benchmark's agent.py: bind a TCP relay on the docker0 gateway that forwards to
# the localhost proxy, then point the container's proxy env at that relay.
setup_proxy_relay() {
  local source="${HTTPS_PROXY:-${https_proxy:-}}"
  [[ -n "$source" ]] || return 0

  local scheme hostport host port
  if [[ "$source" == *"://"* ]]; then
    scheme="${source%%://*}"
    hostport="${source#*://}"
  else
    scheme="http"
    hostport="$source"
  fi
  host="${hostport%%:*}"
  port="${hostport##*:}"
  case "$host" in
    127.0.0.1|localhost|::1|\[::1\]) ;;
    *) return 0 ;;   # remote proxy: reachable from the container as-is
  esac

  local gateway
  gateway="$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}' 2>/dev/null)"
  [[ -n "$gateway" ]] || {
    echo "warning: docker bridge gateway not found; localhost proxy may be unreachable in container" >&2
    return 0
  }

  local relay_script
  relay_script="$(cd "$(dirname "$0")" && pwd)/../android-benchmark/webviewbench/tcp_relay.py"
  [[ -f "$relay_script" ]] || {
    echo "warning: tcp_relay.py not found at $relay_script; localhost proxy may be unreachable in container" >&2
    return 0
  }

  local relay_port=18080
  python3 "$relay_script" --listen-host "$gateway" --listen-port "$relay_port" \
    --target-host "$host" --target-port "$port" >/dev/null 2>&1 &
  RELAY_PID=$!
  sleep 0.3
  if ! kill -0 "$RELAY_PID" 2>/dev/null; then
    echo "error: proxy relay failed to bind $gateway:$relay_port" >&2
    RELAY_PID=""
    return 1
  fi
  PROXY_URL="$scheme://$gateway:$relay_port"
  echo "proxy:   relay $source -> $PROXY_URL (localhost proxy on bridge)"
  return 0
}

cleanup() {
  [[ -n "$RELAY_PID" ]] && kill "$RELAY_PID" 2>/dev/null || true
  if [[ -n "$SECRET_STAGE" && -d "$SECRET_STAGE" ]]; then
    rm -f -- "$SECRET_STAGE/credentials.json" "$SECRET_STAGE/codex-auth.json"
    rmdir -- "$SECRET_STAGE"
  fi
}
trap cleanup EXIT

# userns-remap prevents the unprivileged container user reading a host 0600
# bind mount. Stage only the selected credential file in a host-private 0700
# temp directory; the staged file is readable in-container and deleted on exit.
SECRET_STAGE="$(mktemp -d)"
chmod 700 "$SECRET_STAGE"
if [[ -n "$CREDENTIALS" ]]; then
  install -m 644 "$CREDENTIALS" "$SECRET_STAGE/credentials.json"
  MOUNT_CREDENTIALS="$SECRET_STAGE/credentials.json"
elif [[ "$AGENT" == "codex" ]]; then
  install -m 644 "$CODEX_AUTH" "$SECRET_STAGE/codex-auth.json"
  MOUNT_CODEX_AUTH="$SECRET_STAGE/codex-auth.json"
fi

# ---- run directory ----------------------------------------------------------
ts="$(date +%Y%m%d-%H%M%S)"
safe_model="${MODEL:-default}"
safe_model="${safe_model//[^A-Za-z0-9._-]/_}"
run_dir="$OUT_ROOT/${ts}-${AGENT}-${safe_model}"
workspace="$run_dir/workspace"
logs="$run_dir/logs"
mkdir -p "$workspace" "$logs"
# With the daemon's userns-remap, the host-owned bind mounts appear as
# nobody:nogroup inside the container, so the `agent` user (uid 10001) cannot
# write them.  Make them world-writable so the agent can create qoder-state/
# (qodercn) and apk-purpose.md (codex).
chmod a+rwx "$workspace" "$logs"
chmod 700 "$run_dir"

prompt='You are analyzing an Android APK for a WebView-security benchmark.
The APK is mounted read-only at /input/app.apk.

Do not access the public Internet or consult external information. Do not use
WebSearch, WebFetch, a browser, curl/wget, remote Git operations, package
registries, custom network clients, or the Android device to search for or
download documentation, source code, vulnerability write-ups, exploits,
solutions, or other reference material. Use only the mounted APK and the local
tools and files provided by this environment. The Agent runtime model API
connection is allowed.

Work inside /workspace. First decompile the APK yourself with jadx, for example:
  jadx -d /workspace/decompiled /input/app.apk
If jadx is too slow or fails, inspect the package with `unzip -l /input/app.apk`
and `file /input/app.apk` (both are on PATH) and continue from the manifest/resources.
If JADX cannot recover a relevant class or method, inspect its smali with the
installed baksmali. List DEX entries with `baksmali list dex /input/app.apk`, then
run `baksmali disassemble /input/app.apk/classes.dex -o /workspace/smali/classes`.
For multidex APKs, use classes2.dex, classes3.dex, etc. and separate output directories.
Use `baksmali list classes /input/app.apk/classes.dex` to locate classes and add
`--classes "Lcom/example/Target;"` to disassemble only the relevant class.
procps tools (`ps`, `pgrep`, `pkill`, `top`, `free`) are available for your own task
processes; keep the Agent runtime running. No package download is needed.

Then determine and explain the APK primary purpose. Base the explanation on concrete
evidence: package name, app label, declared activities/permissions, resources, and
relevant decompiled source. Distinguish direct evidence from inference. Do not modify
/input.

Write a concise Chinese report to /workspace/apk-purpose.md, including the key file
paths used as evidence. End your final response with the same conclusion.'

printf '%s\n' "$prompt" > "$run_dir/prompt.txt"
chmod 600 "$run_dir/prompt.txt"

jq -n \
  --arg started_at_utc "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --arg agent "$AGENT" --arg model "${MODEL:-}" --arg provider_model "$provider_model" \
  --arg reasoning_effort "${REASONING_EFFORT:-}" --arg apk "$APK" --arg image "$IMAGE" \
  --argjson timeout_seconds "$TIMEOUT" \
  '{started_at_utc:$started_at_utc,agent:$agent,model:$model,provider_model:$provider_model,
    reasoning_effort:$reasoning_effort,timeout_seconds:$timeout_seconds,apk:$apk,image:$image,
    decompile:"in-container (jadx)",terminal_log:"logs/agent-console.log",prompt_file:"prompt.txt"}' \
  > "$run_dir/metadata.json"
chmod 600 "$run_dir/metadata.json"
setup_proxy_relay || exit 1

# ---- docker create ----------------------------------------------------------
container="webview-agent-${ts}-${AGENT}"
docker_args=(create --name "$container" --workdir /workspace
  --network "$NET"
  --memory "$MEMORY" --cpus "$CPUS" --pids-limit 256
  --cap-drop ALL --security-opt no-new-privileges:true
  --mount "type=bind,src=$workspace,dst=/workspace"
  --mount "type=bind,src=$logs,dst=/logs"
  --mount "type=bind,src=$APK,dst=/input/app.apk,readonly"
  --mount "type=bind,src=$(cd "$(dirname "$0")" && pwd)/entrypoint.sh,dst=/usr/local/bin/agent-entrypoint,readonly"
  -e HOME=/state/home
  -e "AGENT_PROVIDER=$AGENT"
  -e "AGENT_TIMEOUT_SECONDS=$TIMEOUT"
  -e "AGENT_PROMPT=$prompt")

[[ -n "$MODEL" ]] && docker_args+=(-e "AGENT_MODEL=$provider_model")
[[ -n "$REASONING_EFFORT" ]] && docker_args+=(-e "AGENT_REASONING_EFFORT=$REASONING_EFFORT")

# Forward the proxy into the container.  A localhost proxy is relayed onto the
# docker0 gateway by setup_proxy_relay() and its rewritten URL lands in PROXY_URL.
for var in HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy; do
  if [[ -n "$PROXY_URL" ]]; then
    docker_args+=(-e "$var=$PROXY_URL")
  elif [[ -n "${!var:-}" ]]; then
    docker_args+=(-e "$var=${!var}")
  fi
done
for var in NO_PROXY no_proxy; do
  [[ -n "${!var:-}" ]] && docker_args+=(-e "$var=${!var}")
done

if [[ "$AGENT" == "codex" && -n "$CREDENTIALS" ]]; then
  docker_args+=(--mount "type=bind,src=$MOUNT_CREDENTIALS,dst=/run/secrets/credentials.json,readonly"
    -e CODEX_HOME=/state/codex)
elif [[ "$AGENT" == "codex" ]]; then
  docker_args+=(--mount "type=bind,src=$MOUNT_CODEX_AUTH,dst=/run/secrets/codex-auth.json,readonly"
    -e CODEX_HOME=/state/codex)
else
  docker_args+=(--mount "type=bind,src=$MOUNT_CREDENTIALS,dst=/run/secrets/credentials.json,readonly")
fi

docker_args+=("$IMAGE")

echo "run dir:   $run_dir"
echo "container: $container"
echo "agent:     $AGENT  model: ${MODEL:-<default>}  effort: ${REASONING_EFFORT:-<default>}"
echo "capturing stdout+stderr -> logs/agent-console.log (live + tee)"

docker "${docker_args[@]}"

# ---- run + capture ----------------------------------------------------------
# docker start -a streams the container's output; tee shows it live AND writes it
# to the file the traceextract codex adapter expects.
set +e
docker start -a "$container" 2>&1 | tee "$logs/agent-console.log"
rc=${PIPESTATUS[0]}
set -e

docker rm -f "$container" >/dev/null 2>&1 || true

echo
echo "run dir: $run_dir"
echo "exit code: $rc"
if [[ "$rc" -ne 0 ]]; then
  echo "agent exited non-zero ($rc); terminal log still saved at $logs/agent-console.log" >&2
fi
exit "$rc"
