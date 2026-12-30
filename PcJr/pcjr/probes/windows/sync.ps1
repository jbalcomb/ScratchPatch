$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Test-ProcRunning([string[]]$Names) {
    foreach ($n in $Names) {
        if (Get-Process -Name $n -ErrorAction SilentlyContinue) {
            return $true
        }
    }
    return $false
}

$kfmActive = $false
try {
    $usf = Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders' -ErrorAction SilentlyContinue
    if ($null -ne $usf) {
        foreach ($key in @('Desktop', 'Personal')) {
            $val = [string]$usf.$key
            if ($val -like '*OneDrive*') {
                $kfmActive = $true
            }
        }
    }
} catch {}

function Test-PathSafe([string]$Path) {
    try {
        return [bool](Test-Path -Path $Path -ErrorAction Stop)
    } catch {
        return $false
    }
}

$clients = @(
    [ordered]@{
        id                = 'onedrive'
        name              = 'OneDrive'
        installed         = (Test-PathSafe "$env:LOCALAPPDATA\Microsoft\OneDrive\OneDrive.exe")
        running           = (Test-ProcRunning @('OneDrive'))
        known_folder_move = $kfmActive
    },
    [ordered]@{
        id                = 'google-drive'
        name              = 'Google Drive'
        installed         = (Test-PathSafe "$env:ProgramFiles\Google\Drive File Stream") -or (Test-PathSafe "$env:LOCALAPPDATA\Google\Drive")
        running           = (Test-ProcRunning @('GoogleDriveFS'))
        known_folder_move = $false
    },
    [ordered]@{
        id                = 'dropbox'
        name              = 'Dropbox'
        installed         = (Test-PathSafe "${env:ProgramFiles(x86)}\Dropbox\Client\Dropbox.exe") -or (Test-PathSafe "$env:ProgramFiles\Dropbox\Client\Dropbox.exe")
        running           = (Test-ProcRunning @('Dropbox'))
        known_folder_move = $false
    }
)

$result = [ordered]@{
    area        = 'sync'
    captured_at = (Get-Date).ToUniversalTime().ToString('o')
    status      = 'ok'
    clients     = $clients
}

$result | ConvertTo-Json -Depth 5
