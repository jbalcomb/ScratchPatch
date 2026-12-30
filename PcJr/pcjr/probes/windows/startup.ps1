$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$items = New-Object System.Collections.Generic.List[object]

$runPaths = @(
    @{ Scope = 'HKCU'; Path = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' },
    @{ Scope = 'HKCU'; Path = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\RunOnce' },
    @{ Scope = 'HKLM'; Path = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run' },
    @{ Scope = 'HKLM'; Path = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\RunOnce' },
    @{ Scope = 'HKLM32'; Path = 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Run' }
)

foreach ($entry in $runPaths) {
    if (Test-Path $entry.Path) {
        try {
            $props = Get-ItemProperty -Path $entry.Path -ErrorAction Stop
            foreach ($p in $props.PSObject.Properties) {
                if ($p.Name -notlike 'PS*') {
                    $items.Add([ordered]@{
                        source = $entry.Scope
                        name   = $p.Name
                        value  = [string]$p.Value
                    })
                }
            }
        } catch {
            $items.Add([ordered]@{
                source = $entry.Scope
                name   = '<error>'
                value  = $_.Exception.Message
            })
        }
    }
}

$startupFolders = @(
    @{ Scope = 'StartupUser'; Path = [Environment]::GetFolderPath('Startup') },
    @{ Scope = 'StartupAll'; Path = [Environment]::GetFolderPath('CommonStartup') }
)

foreach ($folder in $startupFolders) {
    if ($folder.Path -and (Test-Path $folder.Path)) {
        Get-ChildItem -Path $folder.Path -File -ErrorAction SilentlyContinue | ForEach-Object {
            $items.Add([ordered]@{
                source = $folder.Scope
                name   = $_.Name
                value  = $_.FullName
            })
        }
    }
}

$result = [ordered]@{
    area        = 'startup'
    captured_at = (Get-Date).ToUniversalTime().ToString('o')
    status      = 'ok'
    items       = $items.ToArray()
}

$result | ConvertTo-Json -Depth 5
