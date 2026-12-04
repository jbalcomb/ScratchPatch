<#
.SYNOPSIS
  Stop and remove the Courier tasks (gateway, ntfy and, if installed, NATS) and their
  `tailscale serve` entries. Keys, tokens, senders, devices, bin\ and data\ (logs, audit log,
  message caches) are kept.
#>
param([int]$GatewayPort = 8766, [int]$NtfyPort = 2586, [int]$NatsPort = 4222)
$ErrorActionPreference = "Stop"

foreach ($taskName in "Courier Gateway", "Courier NATS", "Courier ntfy") {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $taskName
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        Write-Host "Removed '$taskName'."
    } elseif ($taskName -ne "Courier NATS") {
        Write-Host "No task named '$taskName'."
    }
}
# The tasks' pythonw launchers are gone; stop the servers they started.
$bin = Join-Path (Split-Path -Parent $PSScriptRoot) "bin"
foreach ($server in @(@("ntfy", "ntfy.exe"), @("nats-server", "nats-server.exe"))) {
    $exe = Join-Path $bin $server[1]
    Get-Process $server[0] -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe } | Stop-Process -Force
}
$tailscale = (Get-Command tailscale -ErrorAction SilentlyContinue).Source
if ($tailscale) {
    foreach ($port in $GatewayPort, $NtfyPort) {
        & $tailscale serve --https=$port off 2>$null
        if (-not $LASTEXITCODE) { Write-Host "Removed the tailscale serve entry for port $port." }
    }
    & $tailscale serve --tcp=$NatsPort off 2>$null
    if (-not $LASTEXITCODE) { Write-Host "Removed the tailscale serve entry for port $NatsPort." }
}
Write-Host "Kept: $HOME\.config\courier (keys, tokens, senders, devices), bin\ and data\."
