# Windows: start the activity agent at every login, hidden. Run in PowerShell from this folder:
#   powershell -ExecutionPolicy Bypass -File install-windows.ps1
# Needs Python 3 (python.org or the Microsoft Store). Remove with:
#   Unregister-ScheduledTask -TaskName RecommenderActivity -Confirm:$false
$dest = Join-Path $env:USERPROFILE ".config\recommender"
New-Item -ItemType Directory -Force $dest | Out-Null
Copy-Item -Force (Join-Path $PSScriptRoot "activity_agent.py") $dest
$pythonw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $pythonw) { throw "pythonw.exe not found: install Python 3 and tick 'Add to PATH'." }
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$dest\activity_agent.py`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName RecommenderActivity -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName RecommenderActivity
Write-Host "Installed. It reads $dest\agent.json; test with: python `"$dest\activity_agent.py`" --once"
