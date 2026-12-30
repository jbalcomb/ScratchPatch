param(
    [string]$PoliciesFile = ''
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$edition = ''
try {
    $cv = Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' -ErrorAction Stop
    $edition = [string]$cv.ProductName
    if ($cv.EditionID) {
        $edition = "$edition ($($cv.EditionID))"
    }
} catch {
    $edition = 'unknown'
}

$policyResults = New-Object System.Collections.Generic.List[object]

if ($PoliciesFile -and (Test-Path $PoliciesFile)) {
    $spec = Get-Content -Path $PoliciesFile -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach ($rule in @($spec.policies)) {
        $hive = if ($rule.hive -eq 'HKCU') { 'HKCU:' } else { 'HKLM:' }
        $fullPath = "$hive\$($rule.path)"
        $val = $null
        $err = ''
        try {
            if (Test-Path -Path $fullPath -ErrorAction SilentlyContinue) {
                $props = Get-ItemProperty -Path $fullPath -Name $rule.name -ErrorAction SilentlyContinue
                if ($null -ne $props) {
                    $prop = $props.PSObject.Properties[$rule.name]
                    if ($null -ne $prop) {
                        $val = $prop.Value
                    }
                }
            }
        } catch {
            $err = $_.Exception.Message
        }
        $policyResults.Add([ordered]@{
            id    = [string]$rule.id
            hive  = [string]$rule.hive
            path  = [string]$rule.path
            name  = [string]$rule.name
            value = $val
            error = $err
        })
    }
}

$result = [ordered]@{
    area        = 'policies'
    captured_at = (Get-Date).ToUniversalTime().ToString('o')
    status      = 'ok'
    os_edition  = $edition
    policies    = $policyResults.ToArray()
}

$result | ConvertTo-Json -Depth 5
