#!/usr/bin/env bash
set -euo pipefail

readonly AGENT_PROVIDER="${AGENT_PROVIDER:-qodercn}"
readonly CREDENTIALS_FILE="${CREDENTIALS_FILE:-/run/secrets/credentials.json}"
readonly CODEX_AUTH_FILE="${CODEX_AUTH_FILE:-/run/secrets/codex-auth.json}"
readonly AGENT_MODEL="${AGENT_MODEL:-}"
readonly AGENT_REASONING_EFFORT="${AGENT_REASONING_EFFORT:-}"
readonly AGENT_TIMEOUT_SECONDS="${AGENT_TIMEOUT_SECONDS:-}"

mkdir -p /workspace /logs

if [[ "${SELF_TEST_ONLY:-0}" == "1" ]]; then
  exec /usr/local/bin/agent-self-test
fi

if [[ -z "${AGENT_PROMPT:-}" ]]; then
  echo "AGENT_PROMPT is required unless SELF_TEST_ONLY=1." >&2
  exit 64
fi

run_agent() {
  if [[ -n "$AGENT_TIMEOUT_SECONDS" ]]; then
    if [[ ! "$AGENT_TIMEOUT_SECONDS" =~ ^[1-9][0-9]*$ ]]; then
      echo "AGENT_TIMEOUT_SECONDS must be a positive integer." >&2
      exit 64
    fi
    exec timeout --signal=TERM --kill-after=15s "$AGENT_TIMEOUT_SECONDS" "$@"
  fi
  exec "$@"
}

case "$AGENT_PROVIDER" in
  qodercn)
    readonly SETTINGS_DIR="${HOME}/.qoder-cn"
    mkdir -p "$SETTINGS_DIR"

    # Qoder CN enables automatic upgrades by default. Disable it so benchmark
    # runs use the CLI version baked into the image.
    printf '%s\n' '{"general":{"enableAutoUpdate":false}}' > "$SETTINGS_DIR/settings.json"

    if [[ -f "$CREDENTIALS_FILE" ]]; then
      QODERCN_PERSONAL_ACCESS_TOKEN="$(jq -er '.qodercn.personal_access_token' "$CREDENTIALS_FILE")"
      export QODERCN_PERSONAL_ACCESS_TOKEN
    fi
    if [[ -z "${QODERCN_PERSONAL_ACCESS_TOKEN:-}" ]]; then
      echo "Qoder CN credentials missing. Mount credentials.json at $CREDENTIALS_FILE." >&2
      exit 64
    fi
    # Keep Qoder's persisted session beside the captured stdout/stderr so its
    # conversation can be exported even though this container is removed.
    args=(qoderclicn --config-dir /logs/qoder-state --permission-mode "${QODER_PERMISSION_MODE:-bypass_permissions}" --print)
    [[ -n "$AGENT_MODEL" ]] && args+=(--model "$AGENT_MODEL")
    [[ -n "$AGENT_REASONING_EFFORT" ]] && args+=(--reasoning-effort "$AGENT_REASONING_EFFORT")
    args+=("$AGENT_PROMPT")
    run_agent "${args[@]}"
    ;;
  codex)
    export CODEX_HOME="${CODEX_HOME:-/state/codex}"
    mkdir -p "$CODEX_HOME"
    # Do not let Codex write refreshes, history, or configuration to the host
    # credential file. The read-only bind mount is copied into container state.
    if [[ -f "$CREDENTIALS_FILE" ]]; then
      umask 077
      jq -e '.codex.auth' "$CREDENTIALS_FILE" > "$CODEX_HOME/auth.json"
      chmod 600 "$CODEX_HOME/auth.json"
    elif [[ -f "$CODEX_AUTH_FILE" ]]; then
      install -m 600 "$CODEX_AUTH_FILE" "$CODEX_HOME/auth.json"
    else
      echo "Codex credentials missing. Mount credentials.json or auth.json." >&2
      exit 64
    fi
    # Docker is the outer sandbox here. Docker Desktop disallows the user
    # namespaces needed by Codex's nested workspace-write (bubblewrap) sandbox,
    # so use the CLI's no-inner-sandbox mode while retaining the Docker limits
    # supplied by run.ps1.
    args=(codex exec --sandbox danger-full-access --skip-git-repo-check --ephemeral --json)
    [[ -n "$AGENT_MODEL" ]] && args+=(--model "$AGENT_MODEL")
    [[ -n "$AGENT_REASONING_EFFORT" ]] && args+=(-c "model_reasoning_effort=\"$AGENT_REASONING_EFFORT\"")
    args+=("$AGENT_PROMPT")
    run_agent "${args[@]}"
    ;;
  *)
    echo "Unsupported AGENT_PROVIDER: $AGENT_PROVIDER (expected qodercn or codex)." >&2
    exit 64
    ;;
esac
