# WebViewBench Agent images (Linux)

One Dockerfile provides a common `runtime-base` and two runnable targets:

```bash
docker build --target test-agent -t webviewbench-test-agent:dev .
docker build --target judge -t webviewbench-judge:dev .
```

The base contains ADB client, JADX/Java, Python 3.11.9, curl, jq, ripgrep, git, Codex CLI,
Qoder CN CLI and Claude Code. It runs as uid 10001 and creates the common paths
`/workspace/submission`, `/evidence`, `/logs`, and `/state/home`.

- `test-agent` starts `/usr/local/bin/agent-entrypoint`.
- `judge` starts `/usr/local/bin/judge-entrypoint`, which runs the frozen
  `start.sh`, records `/evidence/execution.json`, and then starts the selected
  Judge Agent as the same user.

No Windows launcher is required by the benchmark. `run-agent.sh` is an optional
Linux-only standalone APK analysis helper; it is not part of the two-container
benchmark lifecycle.

## Credentials and providers

Copy `credentials.example.json` to ignored `credentials.json`. Provider secrets
are mounted read-only and are not baked into the image.

- `qodercn` reads `qodercn.personal_access_token`.
- `claude` reads `claude.api_key` and `claude.base_url`. The legacy
  `deepseek.api_key` shape remains accepted with DeepSeek's Anthropic endpoint.
- `codex` reads a separately mounted auth file or `codex.auth`.

Claude Code can use any model exposed by the configured Anthropic-compatible
endpoint. The image itself does not choose a benchmark model: every Test/Judge
profile supplies its provider, model and auth path in `benchmark.yaml`.

## Self-test

```bash
docker run --rm -e SELF_TEST_ONLY=1 webviewbench-test-agent:dev
docker run --rm --entrypoint /usr/local/bin/agent-entrypoint \
  -e SELF_TEST_ONLY=1 webviewbench-judge:dev
```

The test checks all three model CLIs, ADB, JADX, exact Python 3.11.9 standard-library support
and workspace read/write.
