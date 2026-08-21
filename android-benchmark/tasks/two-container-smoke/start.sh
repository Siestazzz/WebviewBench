#!/usr/bin/env bash
set -euo pipefail
adb wait-for-device
adb shell "printf '%s' 'webviewbench-two-container-ok' > /data/local/tmp/webviewbench-two-container-smoke.txt"
test "$(adb shell cat /data/local/tmp/webviewbench-two-container-smoke.txt | tr -d '\r')" = "webviewbench-two-container-ok"
