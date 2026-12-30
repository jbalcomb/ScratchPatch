$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$cpuPct = $null
$memPct = $null
$diskFreeGb = $null
$defenderCpu = $null

try {
    $os = Get-CimInstance -ClassName Win32_OperatingSystem -ErrorAction Stop
    if ($os.TotalVisibleMemorySize -gt 0) {
        $used = $os.TotalVisibleMemorySize - $os.FreePhysicalMemory
        $memPct = [math]::Round(($used / $os.TotalVisibleMemorySize) * 100, 1)
    }
} catch {}

try {
    $sample = Get-Counter '\Processor(_Total)\% Processor Time' -ErrorAction Stop
    $cpuPct = [math]::Round($sample.CounterSamples[0].CookedValue, 1)
} catch {}

try {
    $drive = Get-PSDrive -Name C -ErrorAction Stop
    $diskFreeGb = [math]::Round($drive.Free / 1GB, 2)
} catch {}

$topProcs = @()
try {
    $topProcs = @(Get-Process -ErrorAction Stop |
        Sort-Object CPU -Descending |
        Select-Object -First 8 |
        ForEach-Object {
            [ordered]@{
                name   = [string]$_.ProcessName
                id     = [int]$_.Id
                cpu_s  = if ($null -ne $_.CPU) { [math]::Round($_.CPU, 1) } else { 0.0 }
                mem_mb = [math]::Round($_.WorkingSet64 / 1MB, 1)
            }
        })
} catch {}

$result = [ordered]@{
    area             = 'perf'
    captured_at      = (Get-Date).ToUniversalTime().ToString('o')
    status           = 'ok'
    cpu_pct          = $cpuPct
    mem_pct          = $memPct
    disk_free_gb     = $diskFreeGb
    defender_cpu_pct = $defenderCpu
    top_processes    = $topProcs
}

$result | ConvertTo-Json -Depth 5
