<#
.SYNOPSIS
    Registers a Windows Task Scheduler task that runs `uv run agent` once a day.

.DESCRIPTION
    - Runs as the current user, only while that user is logged on, so the agent sees the
      user-level ANTHROPIC_API_KEY. The key is never stored in the task.
    - Starts as soon as possible after a missed start and may wake the computer.
    - Appends stdout and stderr to logs/scheduler.log (gitignored), with a start line,
      an end line and the exit code.
    - Hardening against stalls after a cold boot: waits up to 2 minutes for a network
      connection, runs `uv run --frozen` (installs exactly what uv.lock pins and never
      re-resolves), sets UV_HTTP_TIMEOUT, and stops the task after 20 minutes.
    - Paths (repo, uv) are resolved when this script runs; nothing machine-specific is
      stored in the repository.

.EXAMPLE
    powershell -NoProfile -File scripts\register_task.ps1
    powershell -NoProfile -File scripts\register_task.ps1 -At 06:30
    powershell -NoProfile -File scripts\register_task.ps1 -PrintOnly   # show the command, register nothing
#>
param(
    [string]$At = "07:00",
    [string]$TaskName = "feed-agent daily",
    [switch]$PrintOnly
)

$ErrorActionPreference = "Stop"

$repo = Split-Path -Parent $PSScriptRoot
$uv = (Get-Command uv -ErrorAction Stop).Source
$logDir = Join-Path $repo "logs"
$log = Join-Path $logDir "scheduler.log"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# Paths go inside single-quoted PowerShell strings in the task command; double any
# apostrophes so paths like C:\Users\O'Neil\... still parse.
function ConvertTo-Quoted([string]$s) { "'" + $s.Replace("'", "''") + "'" }
$qRepo = ConvertTo-Quoted $repo
$qUv = ConvertTo-Quoted $uv
$qLog = ConvertTo-Quoted $log

# Steps, in order: log a start line; wait up to 120 s for a network connection; run the
# agent from the lockfile with an HTTP timeout; log the exit code; exit with it so Task
# Scheduler's Last Run Result shows failures.
$command = "Set-Location -LiteralPath $qRepo; " +
    "`$env:UV_HTTP_TIMEOUT = '30'; " +
    "'--- start ' + (Get-Date -Format o) | Out-File -FilePath $qLog -Append -Encoding utf8; " +
    "`$n = 0; while (-not [Net.NetworkInformation.NetworkInterface]::GetIsNetworkAvailable() -and `$n -lt 24) { Start-Sleep -Seconds 5; `$n++ }; " +
    "if (`$n -gt 0) { 'waited ' + (`$n * 5) + ' s for network' | Out-File -FilePath $qLog -Append -Encoding utf8 }; " +
    "& $qUv run --frozen agent 2>&1 | Out-File -FilePath $qLog -Append -Encoding utf8; " +
    "`$code = `$LASTEXITCODE; " +
    "'--- end ' + (Get-Date -Format o) + ' exit ' + `$code | Out-File -FilePath $qLog -Append -Encoding utf8; " +
    "exit `$code"

$arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -Command `"$command`""
if ($PrintOnly) {
    "powershell.exe $arguments"
    return
}

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument $arguments `
    -WorkingDirectory $repo

$trigger = New-ScheduledTaskTrigger -Daily -At $At

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -WakeToRun `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 20) `
    -MultipleInstances IgnoreNew

$principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Description "Runs the feed agent once a day and writes out/YYYY-MM-DD.md." `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Force | Out-Null

Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo |
    Select-Object TaskName, LastRunTime, NextRunTime
