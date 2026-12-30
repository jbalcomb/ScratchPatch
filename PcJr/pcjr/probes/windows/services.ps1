$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

try {
    $services = @(Get-Service -ErrorAction Stop | Sort-Object Name | ForEach-Object {
        [ordered]@{
            name         = $_.Name
            display_name = $_.DisplayName
            status       = [string]$_.Status
            start_type   = [string]$_.StartType
        }
    })
    $result = [ordered]@{
        area        = 'services'
        captured_at = (Get-Date).ToUniversalTime().ToString('o')
        status      = 'ok'
        services    = $services
    }
} catch {
    $result = [ordered]@{
        area        = 'services'
        captured_at = (Get-Date).ToUniversalTime().ToString('o')
        status      = 'unavailable'
        error       = $_.Exception.Message
        services    = @()
    }
}

$result | ConvertTo-Json -Depth 5
