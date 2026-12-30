$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$patterns = @('GoogleUpdate', 'GoogleUpdater', 'MicrosoftEdgeUpdate', 'Adobe', 'ARM', 'Firefox', 'Mozilla')
$tasks = New-Object System.Collections.Generic.List[object]

try {
    if (Get-Command Get-ScheduledTask -ErrorAction SilentlyContinue) {
        Get-ScheduledTask -ErrorAction Stop | Where-Object {
            $name = "$($_.TaskPath)$($_.TaskName)"
            $matched = $false
            foreach ($pat in $patterns) {
                if ($name -like "*$pat*") { $matched = $true; break }
            }
            $matched
        } | ForEach-Object {
            $tasks.Add([ordered]@{
                path  = [string]$_.TaskPath
                name  = [string]$_.TaskName
                state = [string]$_.State
            })
        }
    }
} catch {}

$services = New-Object System.Collections.Generic.List[object]
try {
    Get-Service -ErrorAction Stop | Where-Object {
        $n = $_.Name
        $n -in @('gupdate', 'gupdatem', 'edgeupdate', 'edgeupdatem', 'AdobeARMservice', 'MozillaMaintenance')
    } | ForEach-Object {
        $services.Add([ordered]@{
            name       = [string]$_.Name
            status     = [string]$_.Status
            start_type = [string]$_.StartType
        })
    }
} catch {}

$result = [ordered]@{
    area        = 'updaters'
    captured_at = (Get-Date).ToUniversalTime().ToString('o')
    status      = 'ok'
    tasks       = $tasks.ToArray()
    services    = $services.ToArray()
}

$result | ConvertTo-Json -Depth 5
