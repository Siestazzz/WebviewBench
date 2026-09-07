param(
    [Parameter(Mandatory = $true)]
    [string]$Apk,

    [Parameter(Mandatory = $true)]
    [string]$DecompileDir,

    [Parameter(Mandatory = $true)]
    [ValidateSet('codex', 'qoder')]
    [string]$Agent,

    [Parameter(Mandatory = $true)]
    [string]$Model,

    [Parameter(Mandatory = $true)]
    [ValidateSet('low', 'medium', 'high', 'xhigh')]
    [string]$ReasoningEffort,

    [int]$TimeoutSeconds = 1800,
    [string]$Image = 'webview-qoder-agent:dev',
    [string]$CredentialsPath = (Join-Path $PSScriptRoot 'credentials.json')
)

$ErrorActionPreference = 'Stop'

foreach ($item in @(
    @{ Name = 'APK'; Path = $Apk; Type = 'Leaf' },
    @{ Name = 'decompile directory'; Path = $DecompileDir; Type = 'Container' },
    @{ Name = 'credentials file'; Path = $CredentialsPath; Type = 'Leaf' }
)) {
    if (-not (Test-Path -LiteralPath $item.Path -PathType $item.Type)) {
        throw "$($item.Name) not found: $($item.Path)"
    }
}
if ($TimeoutSeconds -lt 1) { throw 'TimeoutSeconds must be greater than zero.' }

$provider = if ($Agent -eq 'qoder') { 'qodercn' } else { 'codex' }
$providerModel = switch ("$Agent/$($Model.ToLowerInvariant())") {
    'codex/gpt5.5' { 'gpt-5.5'; break }
    'qoder/qwen3.7max' { 'Qwen3.7-Max'; break }
    default { $Model; break }
}
$timestamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$safeModel = $Model -replace '[^A-Za-z0-9._-]', '_'
$resultRoot = Join-Path $PSScriptRoot "runs\$timestamp-$Agent-$safeModel"
$workspace = Join-Path $resultRoot 'workspace'
$logs = Join-Path $resultRoot 'logs'
New-Item -ItemType Directory -Force -Path $workspace, $logs | Out-Null

$prompt = @"
You are analyzing an Android APK for a WebView-security benchmark.
The APK is mounted read-only at /input/app.apk and its JADX decompilation is mounted read-only at /input/decompiled.

Do not access the public Internet or consult external information. Do not use WebSearch, WebFetch, a browser, curl/wget, remote Git operations, package registries, custom network clients, or the Android device to search for or download documentation, source code, vulnerability write-ups, exploits, solutions, or other reference material. Use only the mounted APK, decompilation, and local tools and files provided by this environment. The Agent runtime model API connection is allowed.

Determine and explain the APK's primary purpose. Base the explanation on concrete evidence from the manifest, package names, activities, resources, and relevant source code. Distinguish direct evidence from inference. Do not modify /input. Write a concise Chinese report to /workspace/apk-purpose.md, including the key file paths used as evidence. End your final response with the same conclusion.
"@

$metadata = [ordered]@{
    started_at_utc = (Get-Date).ToUniversalTime().ToString('o')
    agent = $Agent
    model = $Model
    provider_model = $providerModel
    reasoning_effort = $ReasoningEffort
    timeout_seconds = $TimeoutSeconds
    apk = (Resolve-Path -LiteralPath $Apk).Path
    decompile_dir = (Resolve-Path -LiteralPath $DecompileDir).Path
    image = $Image
}
$metadata | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $resultRoot 'metadata.json') -Encoding utf8

$containerName = "webview-agent-$timestamp-$Agent".ToLowerInvariant()
$args = @(
    'create', '--name', $containerName,
    '--workdir', '/workspace',
    '--memory', '4g', '--cpus', '2', '--pids-limit', '256',
    '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
    '--mount', "type=bind,source=$workspace,target=/workspace",
    '--mount', "type=bind,source=$logs,target=/logs",
    '--mount', "type=bind,source=$Apk,target=/input/app.apk,readonly",
    '--mount', "type=bind,source=$DecompileDir,target=/input/decompiled,readonly",
    '--mount', "type=bind,source=$CredentialsPath,target=/run/secrets/credentials.json,readonly",
    '-e', 'HOME=/state/home',
    '-e', "AGENT_PROVIDER=$provider",
    '-e', "AGENT_MODEL=$providerModel",
    '-e', "AGENT_REASONING_EFFORT=$ReasoningEffort",
    '-e', "AGENT_TIMEOUT_SECONDS=$TimeoutSeconds",
    '-e', "AGENT_PROMPT=$prompt",
    $Image
)

$null = & docker @args
$transcript = Join-Path $logs 'conversation.log'
try {
    & docker start -a $containerName 2>&1 | Tee-Object -FilePath $transcript
    $exitCode = $LASTEXITCODE
} finally {
    & docker rm -f $containerName *> $null
}

if ($exitCode -ne 0) { throw "Agent exited with code $exitCode. Transcript: $transcript" }
Write-Host "Run completed: $resultRoot"
Write-Host "Conversation transcript: $transcript"
