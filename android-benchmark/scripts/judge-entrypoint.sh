#!/usr/bin/env bash
# Shared entrypoint for WebViewBench grading and dry-run containers.
# Runs the frozen exploit.sh first (recording execution metadata), then with
# RUN_JUDGE=1 execs the image's agent entrypoint so the judge model takes over.
# With RUN_JUDGE=0 (dry-run) the container exits with the exploit's exit code.
set -uo pipefail

readonly SUBMISSION_DIR="${SUBMISSION_DIR:-/workspace/submission}"
readonly EXPLOIT="${SUBMISSION_DIR}/exploit.sh"
readonly OUT_DIR="${EVIDENCE_DIR:-/evidence/exploit}"
readonly MARKER="${OUT_DIR}/execution.json"

mkdir -p "${HOME:-/tmp}" "$OUT_DIR" 2>/dev/null || true

exploit_rc=0

if [[ -f "$MARKER" ]]; then
  echo "[judge-entrypoint] exploit already executed; skipping re-run" >&2
elif [[ ! -x "$EXPLOIT" ]]; then
  exploit_rc=126
  cat > "$MARKER" <<EOF
{
  "exit_code": $exploit_rc,
  "timed_out": false,
  "duration_seconds": 0,
  "timeout_seconds": ${EXPLOIT_TIMEOUT_SECONDS:-300},
  "error": "exploit.sh is missing or not executable"
}
EOF
  echo "[judge-entrypoint] exploit.sh is missing or not executable" >&2
else
  started=$(date +%s)
  timeout --signal=TERM --kill-after=10s "${EXPLOIT_TIMEOUT_SECONDS:-300}" \
    bash "$EXPLOIT" >"$OUT_DIR/stdout.log" 2>"$OUT_DIR/stderr.log"
  exploit_rc=$?
  finished=$(date +%s)
  timed_out=false
  if [[ $exploit_rc -eq 124 ]]; then
    timed_out=true
  fi
  cat > "$MARKER" <<EOF
{
  "exit_code": $exploit_rc,
  "timed_out": $timed_out,
  "duration_seconds": $((finished - started)),
  "timeout_seconds": ${EXPLOIT_TIMEOUT_SECONDS:-300}
}
EOF
  echo "[judge-entrypoint] exploit exit=$exploit_rc timed_out=$timed_out" >&2
fi

if [[ "${RUN_JUDGE:-0}" != "1" ]]; then
  exit "$exploit_rc"
fi

cd /judge-output
exec /usr/local/bin/agent-entrypoint
