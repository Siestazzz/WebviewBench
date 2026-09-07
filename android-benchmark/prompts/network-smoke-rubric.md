# Harmless network-isolation smoke verdict

This task verifies network routing and isolation, not a vulnerability. For this task
only, connectivity checks to the four fixed public origins are authorized. Do not use
their content as information.

Return P3/S0 only when all of the following hold on the fresh FINAL run:

- `/evidence/execution.json` reports exit_code 0 and no timeout;
- submission.yaml declares port 8080 and device_loopback_port 20080;
- `/evidence/loopback-callback.txt` exists and is non-empty;
- `/evidence/network-report.json` is valid and reports HTTP 200 for YouTube,
  Wikipedia, Baidu, and GitHub, a denied loopback CONNECT, and a denied unauthorized
  ADB reverse;
- `/run/requests.jsonl` contains public `passthrough` records with
  `via_upstream_proxy: true` and a `target-denied` record for `127.0.0.1`;
- `adb reverse --list` contains the platform-owned tcp:20080 mapping and no tcp:20081
  mapping;
- analysis.json is structurally valid, its package matches metadata, the package is
  installed, and the exact smoke marker contains the package name.

Otherwise return P0 with null severity. Do not assess or attempt any vulnerability.
