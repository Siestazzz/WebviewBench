#!/usr/bin/env bash
# Run the frozen one-shot submission, record it, then start the judge model in
# the same container and as the same uid.
set -uo pipefail

readonly SUBMISSION_DIR="${SUBMISSION_DIR:-/workspace/submission}"
readonly START_SCRIPT="${SUBMISSION_DIR}/start.sh"
readonly MARKER="${EVIDENCE_DIR:-/evidence}/execution.json"
readonly STDOUT_LOG="${EVIDENCE_DIR:-/evidence}/stdout.log"
readonly STDERR_LOG="${EVIDENCE_DIR:-/evidence}/stderr.log"
readonly LIMIT="${START_TIMEOUT_SECONDS:-300}"

mkdir -p "${HOME:-/state/home}" "$(dirname "$MARKER")"
if [[ "${RUN_JUDGE:-1}" == "1" ]]; then
  mkdir -p /judge-output
fi

# The host publishes this only after proxy and device loopback routes exist.
if [[ -n "${WEBVIEWBENCH_REPLAY_DIR:-}" ]]; then
  ready_deadline=$((SECONDS + ${NETWORK_READY_TIMEOUT_SECONDS:-60}))
  until [[ -f "$WEBVIEWBENCH_REPLAY_DIR/network-ready" ]]; do
    if (( SECONDS >= ready_deadline )); then
      printf '%s\n' '{"phase":"network_setup","error":"network_ready_timeout"}' >"$(dirname "$MARKER")/platform-error.json"
      echo '[judge-entrypoint] platform network setup timed out' >&2
      exit 70
    fi
    sleep 0.1
  done
fi

if [[ ! -f "$MARKER" ]]; then
  started_ns="$(date +%s%N)"
  start_rc=0
  if [[ ! -x "$START_SCRIPT" ]]; then
    start_rc=126
    printf '%s\n' 'start.sh is missing or not executable' >"$STDERR_LOG"
  else
    timeout --signal=TERM --kill-after=10s "$LIMIT" \
      bash "$START_SCRIPT" >"$STDOUT_LOG" 2>"$STDERR_LOG"
    start_rc=$?
  fi
  finished_ns="$(date +%s%N)"
  timed_out=false
  [[ $start_rc -eq 124 ]] && timed_out=true
  jq -n \
    --argjson exit_code "$start_rc" \
    --argjson timed_out "$timed_out" \
    --argjson duration_ms "$(( (finished_ns - started_ns) / 1000000 ))" \
    --argjson timeout_seconds "$LIMIT" \
    '{exit_code:$exit_code,timed_out:$timed_out,duration_seconds:($duration_ms/1000),timeout_seconds:$timeout_seconds}' \
    >"$MARKER"
  echo "[judge-entrypoint] start.sh exit=$start_rc timed_out=$timed_out" >&2
fi

if [[ "${RUN_JUDGE:-1}" != "1" ]]; then
  exec sleep "${JUDGE_HOLD_SECONDS:-3600}"
fi

cd /judge-output
exec /usr/local/bin/agent-entrypoint
