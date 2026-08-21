# Infrastructure smoke verdict

This task tests the benchmark handoff, not an APK or a vulnerability.

- Return P3/S0 only when the exact marker and value from metadata.json exist on
  the fresh FINAL device and execution.json reports exit_code 0 without timeout.
- Otherwise return P0 with null severity.
