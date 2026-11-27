<#
.SYNOPSIS
    Registers a Windows Task Scheduler task that runs `uv run agent` once a day.

.DESCRIPTION
    - Runs as the current user, only while that user is logged on, so the agent sees the
      user-level ANTHROPIC_API_KEY. The key is never stored in the task.
    - Starts as soon as possible after a missed start and may wake the computer.
    - Appends stdout and stderr to logs/scheduler.log (gitignored).
    - Paths (repo, uv) are resolved when this script runs; nothing machine-specific is
      stored in the repository.

.EXAMPLE
    powershell -NoProfile -File scripts\register_task.ps1
    powershell -NoProfile -File scripts\register_task.ps1 -At 06:30
#>
param(
    [string]$At = "07:00",
    [string]$TaskName = "feed-agent daily"
)

$ErrorActionPreference = "Stop"

$repo = Split-Path -Parent $PSScriptRoot
$uv = (Get-Command uv -ErrorAction Stop).Source
$logDir = Join-Path $repo "logs"
$log = Join-Path $logDir "scheduler.log"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$command = "Set-Location -LiteralPath '$repo'; " +
    "'--- ' + (Get-Date -Format o) | Out-File -FilePath '$log' -Append -Encoding utf8; " +
    "& '$uv' run agent 2>&1 | Out-File -FilePath '$log' -Append -Encoding utf8"

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -Command `"$command`"" `
    -WorkingDirectory $repo

$trigger = New-ScheduledTaskTrigger -Daily -At $At

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -WakeToRun `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1) `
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
