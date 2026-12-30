$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$edition = ''
$build = ''
try {
    $cv = Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' -ErrorAction Stop
    $edition = [string]$cv.ProductName
    if ($cv.EditionID) {
        $edition = "$edition ($($cv.EditionID))"
    }
    $build = [string]$cv.CurrentBuild
} catch {
    $edition = 'unknown'
}

$reasons = New-Object System.Collections.Generic.List[string]
if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') {
    $reasons.Add('CBS RebootPending')
}
if (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') {
    $reasons.Add('WindowsUpdate RebootRequired')
}
try {
    $sm = Get-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager' -Name 'PendingFileRenameOperations' -ErrorAction SilentlyContinue
    if ($null -ne $sm -and $null -ne $sm.PendingFileRenameOperations) {
        $reasons.Add('PendingFileRenameOperations')
    }
} catch {}

$usoTasks = New-Object System.Collections.Generic.List[object]
try {
    if (Get-Command Get-ScheduledTask -ErrorAction SilentlyContinue) {
        Get-ScheduledTask -TaskPath '\Microsoft\Windows\UpdateOrchestrator\' -ErrorAction SilentlyContinue | ForEach-Object {
            $usoTasks.Add([ordered]@{
                name  = [string]$_.TaskName
                state = [string]$_.State
            })
        }
    }
} catch {}

$result = [ordered]@{
    area                      = 'updates'
    captured_at               = (Get-Date).ToUniversalTime().ToString('o')
    status                    = 'ok'
    os_edition                = $edition
    build                     = $build
    pending_reboot            = ($reasons.Count -gt 0)
    pending_reboot_reasons    = $reasons.ToArray()
    update_orchestrator_tasks = $usoTasks.ToArray()
}

$result | ConvertTo-Json -Depth 5
