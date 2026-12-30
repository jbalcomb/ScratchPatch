$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$pdfExtensions = New-Object System.Collections.Generic.List[object]

$browserRoots = @(
    @{ Browser = 'chrome'; Path = "$env:LOCALAPPDATA\Google\Chrome\User Data" },
    @{ Browser = 'edge'; Path = "$env:LOCALAPPDATA\Microsoft\Edge\User Data" }
)

$probeError = ''
foreach ($b in $browserRoots) {
    $exists = $false
    try {
        $exists = Test-Path -Path $b.Path -ErrorAction Stop
    } catch {
        $probeError = $_.Exception.Message
        continue
    }
    if (-not $exists) { continue }
    $profiles = Get-ChildItem -Path $b.Path -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -eq 'Default' -or $_.Name -like 'Profile *' }
    foreach ($prof in $profiles) {
        $extRoot = Join-Path $prof.FullName 'Extensions'
        if (-not (Test-Path -Path $extRoot -ErrorAction SilentlyContinue)) { continue }
        Get-ChildItem -Path $extRoot -Directory -ErrorAction SilentlyContinue | ForEach-Object {
            $extId = $_.Name
            $latest = Get-ChildItem -Path $_.FullName -Directory -ErrorAction SilentlyContinue |
                Sort-Object Name -Descending | Select-Object -First 1
            if ($null -eq $latest) { return }
            $manifestPath = Join-Path $latest.FullName 'manifest.json'
            if (-not (Test-Path -Path $manifestPath -ErrorAction SilentlyContinue)) { return }
            try {
                $manifest = Get-Content -Path $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
                $name = [string]$manifest.name
                $desc = [string]$manifest.description
                # Known Adobe Acrobat PDF extension IDs + keyword check
                if ($extId -eq 'efaidnbmnnnibpcajpcglclefindmkaj' -or
                    $name -match 'pdf|acrobat' -or $desc -match '\bpdf\b') {
                    $pdfExtensions.Add([ordered]@{
                        browser = $b.Browser
                        profile = $prof.Name
                        id      = $extId
                        name    = $name
                        version = [string]$manifest.version
                    })
                }
            } catch {}
        }
    }
}

$result = [ordered]@{
    area           = 'browsers'
    captured_at    = (Get-Date).ToUniversalTime().ToString('o')
    status         = if ($probeError -and $pdfExtensions.Count -eq 0) { 'unavailable' } else { 'ok' }
    error          = $probeError
    pdf_extensions = $pdfExtensions.ToArray()
}

$result | ConvertTo-Json -Depth 5
