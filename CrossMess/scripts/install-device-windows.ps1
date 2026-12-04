<#
.SYNOPSIS
  Install the Courier device agent as a Windows scheduled task.

.DESCRIPTION
  Creates .venv with Courier's dependencies, writes ~/.config/courier/device.toml if there is
  none (subscriptions, the broker and the gateway key it trusts), and registers "Courier Device",
  which starts at logon (it needs your session to reach the clipboard) and is checked every
  5 minutes (restarted if it died).

  On the machine that runs the gateway, -Ntfy and -GatewayKey default to this machine's. On any
  other device, copy ntfy-device.token from the gateway machine's ~/.config/courier first.
  Rerunning it is safe; an existing device.toml is kept.

  With -Nats URL -Name NAME the agent uses NATS (Phase B) with its own key instead of ntfy: run
  `add-device NAME --channels ...` on the gateway machine and copy NAME.device.nk into
  ~/.config/courier first. An existing device.toml is switched in place (`device-broker`), so its
  policy is kept; `python -m crossmess device-broker ntfy` switches it back.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install-device-windows.ps1
  powershell -ExecutionPolicy Bypass -File scripts\install-device-windows.ps1 -Ntfy https://box.tailnet.ts.net:2586 -GatewayKey <key>
  powershell -ExecutionPolicy Bypass -File scripts\install-device-windows.ps1 -Nats nats://box.tailnet.ts.net:4222 -Name laptop
#>
param(
    [string]$Ntfy,
    [string]$Nats,
    [string]$Name,
    [string]$GatewayKey,
    [string]$TaskName = "Courier Device"
)
$ErrorActionPreference = "Stop"

$project = Split-Path -Parent $PSScriptRoot
$src = Join-Path $project "src"
$data = Join-Path $project "data"
$config = Join-Path $HOME ".config\courier"
$deviceToml = Join-Path $config "device.toml"

if ($Nats -and -not $Name) { throw "-Nats needs -Name (the name given to add-device on the gateway machine)." }
$usesNats = $Nats -or ((Test-Path $deviceToml) -and (Select-String -Path $deviceToml -Pattern '^\s*\[nats\]' -Quiet))

$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python -or $python -like "*\WindowsApps\*") {
    throw "Python 3.11+ not found on PATH. Install it from python.org (tick 'Add to PATH')."
}
& $python -c "import sys; sys.exit(sys.version_info < (3, 11))"
if ($LASTEXITCODE) { throw "$python is older than 3.11." }

$venvPython = Join-Path $project ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) { & $python -m venv (Join-Path $project ".venv") }
& $venvPython -m pip install --quiet --disable-pip-version-check "cryptography>=42"
if ($LASTEXITCODE) { throw "Installing cryptography into .venv failed (above)." }
if ($usesNats) {
    & $venvPython -m pip install --quiet --disable-pip-version-check "nats-py>=2.17" "nkeys>=0.2"
    if ($LASTEXITCODE) { throw "Installing nats-py and nkeys into .venv failed (above)." }
}
$pythonw = Join-Path $project ".venv\Scripts\pythonw.exe"

New-Item -ItemType Directory -Force $config, $data | Out-Null
icacls $config /inheritance:r /grant:r "${env:USERNAME}:(OI)(CI)F" "SYSTEM:(OI)(CI)F" | Out-Null
if ($Nats) {
    if (-not (Test-Path (Join-Path $config "$Name.device.nk"))) {
        throw "No device key at $config\$Name.device.nk. On the gateway machine run add-device $Name --channels ... and copy the key here."
    }
} elseif (-not $usesNats -and -not (Test-Path (Join-Path $config "ntfy-device.token"))) {
    throw "No device token at $config\ntfy-device.token. Copy it from the gateway machine's ~/.config/courier."
}

function Invoke-Crossmess([string[]]$CliArgs, $What) {
    Push-Location $src
    try { & $venvPython -m crossmess @CliArgs | Out-Null } finally { Pop-Location }
    if ($LASTEXITCODE) { throw "$What failed (above)." }
}

if ((Test-Path $deviceToml) -and $Nats) {
    Invoke-Crossmess @("device-broker", "nats", "--url", $Nats, "--name", $Name) "device-broker"
    Write-Host "Switched $deviceToml to NATS ($Nats); the previous version is device.toml.bak."
} elseif ($Nats) {
    $initArgs = @("device-init", "--nats", $Nats, "--name", $Name)
    if ($GatewayKey) { $initArgs += @("--gateway-key", $GatewayKey) }
    Invoke-Crossmess $initArgs "device-init"
    Write-Host "Wrote $deviceToml."
} elseif (-not (Test-Path $deviceToml)) {
    if (-not $Ntfy) {
        $tailscale = (Get-Command tailscale -ErrorAction SilentlyContinue).Source
        if (-not $tailscale -or -not (Get-ScheduledTask -TaskName "Courier ntfy" -ErrorAction SilentlyContinue)) {
            throw "Pass -Ntfy https://<broker machine>.<tailnet>.ts.net:2586 (this machine doesn't run ntfy)."
        }
        $Ntfy = "https://" + ((& $tailscale status --json | ConvertFrom-Json).Self.DNSName).TrimEnd(".") + ":2586"
    }
    $initArgs = @("device-init", "--ntfy", $Ntfy)
    if ($GatewayKey) { $initArgs += @("--gateway-key", $GatewayKey) }
    Invoke-Crossmess $initArgs "device-init"
    Write-Host "Wrote $deviceToml."
} else {
    Write-Host "Kept $deviceToml."
}

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) { Stop-ScheduledTask -TaskName $TaskName }
$log = Join-Path $data "device.log"
$logStart = if (Test-Path $log) { (Get-Item $log).Length } else { 0 }  # only this start's lines count
$action = New-ScheduledTaskAction -Execute $pythonw `
    -Argument "-m crossmess device --data `"$data`" --log-file `"$log`"" -WorkingDirectory $src
$triggers = @(
    (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME),
    (New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5))
)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers -Settings $settings `
    -Description "Courier device agent: acts on messages per $deviceToml. Installed by $PSCommandPath." -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

$up = $false
foreach ($i in 1..20) {
    Start-Sleep -Seconds 1
    if (-not (Test-Path $log)) { continue }
    $stream = [IO.File]::Open($log, "Open", "Read", "ReadWrite")
    try { [void]$stream.Seek($logStart, "Begin"); $new = (New-Object IO.StreamReader($stream)).ReadToEnd() }
    finally { $stream.Close() }
    if ($new -match "subscribed to|NATS: \S+ pulling") { $up = $true; break }
}
if (-not $up) { throw "The agent didn't subscribe within 20 s. See $log." }
Write-Host "Courier Device is running and subscribed (task '$TaskName')."
Write-Host ""
Write-Host "Policy:  $deviceToml   (restart the task after editing it)"
Write-Host "Inbox:   cd $src; ..\.venv\Scripts\python -m crossmess inbox"
Write-Host "Logs:    $log, $data\device.jsonl"
Write-Host "Remove:  .\scripts\uninstall-device-windows.ps1"
