$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$shortcuts = New-Object System.Collections.Generic.List[object]
$shell = $null
try {
    $shell = New-Object -ComObject WScript.Shell
} catch {}

$locations = @(
    @{ Scope = 'DesktopUser'; Path = [Environment]::GetFolderPath('Desktop') },
    @{ Scope = 'DesktopCommon'; Path = [Environment]::GetFolderPath('CommonDesktopDirectory') },
    @{ Scope = 'StartMenuUser'; Path = [Environment]::GetFolderPath('Programs') }
)

foreach ($loc in $locations) {
    if (-not $loc.Path -or -not (Test-Path $loc.Path)) { continue }
    Get-ChildItem -Path $loc.Path -Filter '*.lnk' -Recurse -ErrorAction SilentlyContinue | ForEach-Object {
        $target = ''
        $argsText = ''
        $hotkey = ''
        $runAdmin = $false
        try {
            if ($null -ne $shell) {
                $lnk = $shell.CreateShortcut($_.FullName)
                $target = [string]$lnk.TargetPath
                $argsText = [string]$lnk.Arguments
                $hotkey = [string]$lnk.Hotkey
            }
            # Read RunAsAdmin flag (byte 0x15, bit 0x20) in .lnk header
            $bytes = [System.IO.File]::ReadAllBytes($_.FullName)
            if ($bytes.Length -gt 21) {
                $runAdmin = (($bytes[21] -band 0x20) -ne 0)
            }
        } catch {}
        $shortcuts.Add([ordered]@{
            scope        = $loc.Scope
            name         = $_.BaseName
            path         = $_.FullName
            target       = $target
            arguments    = $argsText
            hotkey       = $hotkey
            run_as_admin = $runAdmin
        })
    }
}

$result = [ordered]@{
    area        = 'shortcuts'
    captured_at = (Get-Date).ToUniversalTime().ToString('o')
    status      = 'ok'
    shortcuts   = $shortcuts.ToArray()
}

$result | ConvertTo-Json -Depth 5
