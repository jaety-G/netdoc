# P08 Power plan "Wireless Adapter Settings > Power Saving Mode" -> Maximum Performance (0) on AC and DC.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [ValidateRange(0, 3)][int]$Ac = 0,
    [ValidateRange(0, 3)][int]$Dc = 0
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile
$sub = '19cbb8fa-5279-450e-9fac-8a3d5fedd0c1'
$set = '12bbebe6-58d6-4636-95bb-3217ef867c1a'
function Get-Plan {
    $q = & powercfg.exe /query SCHEME_CURRENT $sub $set 2>$null
    $hex = @($q | ForEach-Object { if ($_ -match '0x([0-9a-fA-F]{8})\s*$') { [Convert]::ToInt32($Matches[1], 16) } })
    if ($hex.Count -lt 2) { throw 'wireless power setting not found' }
    return [ordered]@{ ac = $hex[$hex.Count - 2]; dc = $hex[$hex.Count - 1] }
}
function Set-Plan([int]$acv, [int]$dcv) {
    & powercfg.exe /setacvalueindex SCHEME_CURRENT $sub $set $acv | Out-Null
    & powercfg.exe /setdcvalueindex SCHEME_CURRENT $sub $set $dcv | Out-Null
    & powercfg.exe /setactive SCHEME_CURRENT | Out-Null
}
try {
    switch ($Action) {
        'backup'  { Done $true (Get-Plan) '' }
        'apply'   { Set-Plan 0 0; Done $true (Get-Plan) '' }
        'restore' { Set-Plan $Ac $Dc; Done $true (Get-Plan) '' }
    }
} catch { Done $false $null $_.Exception.Message }
