#!/usr/bin/env bash
set -euo pipefail

readonly TEST_FILE="/workspace/agent-read-write-test.txt"
readonly TEST_VALUE="webview-benchmark-agent-ok"

echo '== adb =='
adb version

echo '== jadx =='
jadx --version

echo '== qoder cn cli =='
qoderclicn --version

echo '== codex cli =='
codex --version

echo '== claude code cli =='
claude --version

echo '== file read/write =='
printf '%s\n' "$TEST_VALUE" > "$TEST_FILE"
test "$(<"$TEST_FILE")" = "$TEST_VALUE"
printf 'read/write verified: %s\n' "$TEST_FILE"
