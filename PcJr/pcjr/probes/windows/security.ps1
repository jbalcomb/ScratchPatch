$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$defender = [ordered]@{
    status                  = 'unavailable'
    realtime_enabled        = $null
    tamper_protection       = $null
    scan_avg_cpu_load_factor = $null
    signature_age_days      = $null
    error                   = ''
}

try {
    if (Get-Command Get-MpComputerStatus -ErrorAction SilentlyContinue) {
        $mp = Get-MpComputerStatus -ErrorAction Stop
        $pref = Get-MpPreference -ErrorAction SilentlyContinue
        $defender = [ordered]@{
            status                   = 'ok'
            realtime_enabled         = [bool]$mp.RealTimeProtectionEnabled
            tamper_protection        = [bool]$mp.IsTamperProtected
            scan_avg_cpu_load_factor = if ($null -ne $pref) { $pref.ScanAvgCPULoadFactor } else { $null }
            signature_age_days       = $mp.AntivirusSignatureAge
            error                    = ''
        }
    } else {
        $defender.error = 'Get-MpComputerStatus not available'
    }
} catch {
    $defender.error = $_.Exception.Message
}

$profiles = New-Object System.Collections.Generic.List[object]
$fwStatus = 'ok'
$fwError = ''

try {
    if (Get-Command Get-NetFirewallProfile -ErrorAction SilentlyContinue) {
        Get-NetFirewallProfile -ErrorAction Stop | ForEach-Object {
            $profiles.Add([ordered]@{
                name             = [string]$_.Name
                enabled          = [bool]$_.Enabled
                default_inbound  = [string]$_.DefaultInboundAction
                default_outbound = [string]$_.DefaultOutboundAction
            })
        }
    } else {
        $fwStatus = 'unavailable'
        $fwError = 'Get-NetFirewallProfile not available'
    }
} catch {
    $fwStatus = 'unavailable'
    $fwError = $_.Exception.Message
}

$result = [ordered]@{
    area        = 'security'
    captured_at = (Get-Date).ToUniversalTime().ToString('o')
    status      = 'ok'
    defender    = $defender
    firewall    = [ordered]@{
        status   = $fwStatus
        error    = $fwError
        profiles = $profiles.ToArray()
    }
}

$result | ConvertTo-Json -Depth 6
