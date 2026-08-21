# WebView Container Agents — MVP

This is a minimal container runtime for the first stage of a WebView-security benchmark. It contains only:

- Qoder CN CLI, OpenAI Codex CLI, and Anthropic Claude Code CLI;
- `adb` client, without the Android SDK, an emulator, or Android Studio;
- JADX CLI and a Java runtime;
- a writable `/workspace` for an agent's files.

## Build

```powershell
docker build -t webview-qoder-agent:dev .
```

## Verify tools and filesystem access

```powershell
.\run.ps1 -Mode self-test
```

The self-test succeeds only when `adb version`, `jadx --version`, `qoderclicn --version`, `codex --version`, `claude --version`, and a write/read check in `/workspace` all succeed. Its output file is `workspace/agent-read-write-test.txt`.

## Run Qoder CN

Copy `credentials.example.json` to `credentials.json`, put the Qoder PAT in the copy, and keep it out of source control. Then run:

```powershell
.\run.ps1 -Mode agent
```

The default prompt asks Qoder CN itself to run `adb version`, `jadx --version`, and to prove it can write then read a workspace file. Its evidence is written to `workspace/qoder-agent-result.md` and `workspace/qoder-agent-write-test.txt`. Pass `-Prompt '...'` to use a different task.

The credential file is mounted read-only at `/run/secrets/credentials.json`; the entrypoint maps only `.qodercn.personal_access_token` to `QODERCN_PERSONAL_ACCESS_TOKEN` for Qoder CN CLI. The token is never embedded in the image or logged by the launcher.

## Run Codex

Codex CLI is installed from the official `@openai/codex` npm package. By default the launcher uses the local Codex Desktop/CLI login file at `~/.codex/auth.json` (on this Windows host, `C:\\Users\\22596\\.codex\\auth.json`):

```powershell
.\\run.ps1 -Mode codex
```

Use `-CodexAuthPath 'C:\\path\\to\\auth.json'` to select a different login file. The host file is bind-mounted read-only at `/run/secrets/codex-auth.json`. At startup it is copied with mode `0600` into the container-only `CODEX_HOME=/state/codex`, where Codex reads `auth.json`; this prevents session refreshes, history, or configuration from being written back to the host. The default Codex prompt produces `workspace/codex-agent-result.md` and `workspace/codex-agent-write-test.txt`.

Codex runs with `--sandbox danger-full-access` **inside** this already-restricted Docker container. This is intentional: Docker Desktop blocks the unprivileged user namespaces needed by Codex's nested `workspace-write` bubblewrap sandbox. The outer launcher remains the security boundary: non-root `agent` user, dropped Linux capabilities, `no-new-privileges`, CPU/memory/PID limits, and only `/workspace` and `/logs` mounted from the host.

## Run Claude Code with DeepSeek

Add `deepseek.api_key` to the ignored `credentials.json`, then run Claude Code against
DeepSeek's Anthropic-compatible endpoint:

```powershell
.\run.ps1 -Mode claude
```

The launcher selects `deepseek-v4-flash` with medium effort. The entrypoint exports the
key only as `ANTHROPIC_AUTH_TOKEN`, maps every Claude Code default/subagent model to the
selected DeepSeek model, disables auto-updates and session persistence, and runs in
non-interactive `bypassPermissions` mode inside the restricted container. The key is
never embedded in the image or passed on the command line.

## Unified APK analysis entrypoint

`run-agent.ps1` has the same interface for Claude, Codex, and Qoder. It needs an APK, a JADX decompilation directory, provider, model, reasoning effort, and optionally a timeout. The fixed task is to explain the APK's purpose using evidence; every run is written below `runs/` with `metadata.json`, `logs/conversation.log`, and the agent-created `workspace/apk-purpose.md`.

```powershell
.\run-agent.ps1 -Apk .\test.apk -DecompileDir .\test -Agent codex -Model gpt-5.5 -ReasoningEffort high -TimeoutSeconds 1800

.\run-agent.ps1 -Apk .\test.apk -DecompileDir .\test -Agent claude -Model deepseek-v4-flash -ReasoningEffort medium -TimeoutSeconds 1800
```

The launcher reads one ignored `credentials.json`. It may contain `qodercn.personal_access_token`, `deepseek.api_key`, and `codex.auth` (the JSON object from an existing Codex `auth.json`). It is mounted read-only and no token is written to run artifacts.

This MVP deliberately does not include an Android emulator, Docker-in-Docker, an ADB target device, CyberGym, or a network allowlist. `adb version` verifies that the client is installed; a later stage can provide a target Android device/emulator at a controlled address.
