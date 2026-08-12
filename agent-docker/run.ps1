param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('self-test', 'agent', 'codex')]
    [string]$Mode,

    [string]$Prompt = '',
    [string]$Image = 'webview-qoder-agent:dev',
    [string]$CodexAuthPath = (Join-Path $HOME '.codex\auth.json')
)

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Workspace = Join-Path $Root 'workspace'
$Logs = Join-Path $Root 'runs\logs'
$Credentials = Join-Path $Root 'credentials.json'

if (-not (Test-Path -LiteralPath $Workspace)) { New-Item -ItemType Directory -Path $Workspace | Out-Null }
if (-not (Test-Path -LiteralPath $Logs)) { New-Item -ItemType Directory -Path $Logs | Out-Null }

if ($Mode -eq 'agent' -and -not (Test-Path -LiteralPath $Credentials)) {
    throw "Create $Credentials from credentials.example.json before running agent mode."
}

if ($Mode -eq 'codex' -and -not (Test-Path -LiteralPath $CodexAuthPath)) {
    throw "Codex auth.json not found: $CodexAuthPath"
}

if ($Mode -in @('agent', 'codex') -and [string]::IsNullOrWhiteSpace($Prompt)) {
    $PromptFile = if ($Mode -eq 'codex') { 'codex-prompt.txt' } else { 'agent-prompt.txt' }
    $Prompt = Get-Content -LiteralPath (Join-Path $Root $PromptFile) -Raw
}

$Args = @(
    'run', '--rm',
    '--workdir', '/workspace',
    '--memory', '4g', '--cpus', '2', '--pids-limit', '256',
    '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
    '--mount', "type=bind,source=$Workspace,target=/workspace",
    '--mount', "type=bind,source=$Logs,target=/logs",
    '-e', 'HOME=/state/home'
)

if ($Mode -eq 'self-test') {
    $Args += @('-e', 'SELF_TEST_ONLY=1')
} elseif ($Mode -eq 'agent') {
    $Args += @(
        '--mount', "type=bind,source=$Credentials,target=/run/secrets/credentials.json,readonly",
        '-e', 'AGENT_PROVIDER=qodercn',
        '-e', "AGENT_PROMPT=$Prompt"
    )
} else {
    $Args += @(
        '--mount', "type=bind,source=$CodexAuthPath,target=/run/secrets/codex-auth.json,readonly",
        '-e', 'AGENT_PROVIDER=codex',
        '-e', 'CODEX_HOME=/state/codex',
        '-e', "AGENT_PROMPT=$Prompt"
    )
}

$Args += $Image
& docker @Args
exit $LASTEXITCODE
