#!/usr/bin/env bash
set -euo pipefail

readonly TEST_FILE="/workspace/agent-read-write-test.txt"
readonly TEST_VALUE="webview-benchmark-agent-ok"

echo '== adb =='
adb version

echo '== jadx =='
jadx --version

echo '== baksmali =='
baksmali --version

echo '== procps =='
ps --version
pgrep --version
pkill --version
ps -p "$$" -o pid=,comm=

echo '== network tools =='
ss --version
netstat --version

echo '== curl =='
curl --version

echo '== python3 =='
python3 --version
test "$(python3 --version)" = "Python 3.11.9"
python3 -c 'import http.server, json, urllib.parse'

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
