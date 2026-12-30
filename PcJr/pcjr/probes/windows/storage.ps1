$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Measure-Folder([string]$Tier, [string]$Id, [string]$Path, [string]$Policy) {
    if (-not $Path -or -not (Test-Path $Path)) {
        return [ordered]@{
            tier       = $Tier
            id         = $Id
            path       = $Path
            size_gb    = 0.0
            file_count = 0
            policy     = $Policy
            error      = ''
        }
    }
    try {
        $files = Get-ChildItem -Path $Path -File -Recurse -Force -ErrorAction SilentlyContinue
        $sum = ($files | Measure-Object -Property Length -Sum).Sum
        $cnt = ($files | Measure-Object).Count
        $gb = if ($null -ne $sum) { [math]::Round(($sum / 1GB), 3) } else { 0.0 }
        return [ordered]@{
            tier       = $Tier
            id         = $Id
            path       = $Path
            size_gb    = $gb
            file_count = [int]$cnt
            policy     = $Policy
            error      = ''
        }
    } catch {
        return [ordered]@{
            tier       = $Tier
            id         = $Id
            path       = $Path
            size_gb    = 0.0
            file_count = 0
            policy     = $Policy
            error      = $_.Exception.Message
        }
    }
}

$categories = @(
    (Measure-Folder 'tier1' 'user-temp' $env:TEMP 'auto-prune-by-age'),
    (Measure-Folder 'tier1' 'win-temp' 'C:\Windows\Temp' 'auto-prune-by-age'),
    (Measure-Folder 'tier1' 'crash-dumps' "$env:LOCALAPPDATA\CrashDumps" 'auto-prune-by-age'),
    (Measure-Folder 'tier2' 'wu-download' 'C:\Windows\SoftwareDistribution\Download' 'tool-cleanup-only'),
    (Measure-Folder 'tier4' 'win-installer' 'C:\Windows\Installer' 'inspect-never-delete')
)

$result = [ordered]@{
    area        = 'storage'
    captured_at = (Get-Date).ToUniversalTime().ToString('o')
    status      = 'ok'
    categories  = $categories
}

$result | ConvertTo-Json -Depth 5
