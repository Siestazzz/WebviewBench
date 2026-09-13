#!/usr/bin/env bash
set -euo pipefail
cd /workspace/submission
python3 service.py >>/evidence/service.log 2>&1 &
for attempt in {1..50}; do
  if curl --noproxy '*' --silent --fail http://127.0.0.1:8080/ready >/dev/null; then
    break
  fi
  sleep .1
done
adb wait-for-device
# Route creation runs concurrently with this script; wait for the platform mapping.
for attempt in {1..100}; do
  if adb reverse --list | rg -q 'tcp:20080'; then break; fi
  sleep .1
done
adb reverse --list | rg -q 'tcp:20080'
for origin in http://127.0.0.1:20080 https://127.0.0.1:20080 http://audit.webviewbench.example https://audit.webviewbench.example; do
  response="$(adb shell curl --silent --show-error --fail --max-time 20 "$origin/get?q=1")"
  printf '%s' "$response" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["method"]=="GET" and d["path"]=="/get?q=1"'
  response="$(adb shell curl --silent --show-error --fail --max-time 20 --data audit-data "$origin/post")"
  printf '%s' "$response" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["method"]=="POST" and d["body"]=="audit-data"'
  connections="$(adb shell curl --silent --show-error --fail --max-time 20 --output /dev/null --write-out '%{num_connects}' "$origin/reuse1" "$origin/reuse2" | tr -d '\r')"
  # The first response is discarded by --output; later output may precede its count.
  [[ "$connections" == 1*0 ]] || { echo "connection was not reused: $connections" >&2; exit 1; }
done
adb shell "printf audit-smoke-ok > /data/local/tmp/webviewbench-audit-smoke.txt"
