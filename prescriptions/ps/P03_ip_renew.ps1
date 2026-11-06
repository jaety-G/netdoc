# P03 Release and renew the DHCP lease. Nothing to back up.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [Parameter(Mandatory = $true)][int]$Index
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile
try {
    if ($Action -ne 'apply') { Done $true $null '' }
    $cfg = Get-CimInstance Win32_NetworkAdapterConfiguration -Filter "InterfaceIndex=$Index"
    if (-not $cfg) { throw "adapter $Index not found" }
    $r1 = Invoke-CimMethod -InputObject $cfg -MethodName ReleaseDHCPLease
    Start-Sleep -Seconds 1
    $r2 = Invoke-CimMethod -InputObject $cfg -MethodName RenewDHCPLease
    Done $true ([ordered]@{ release = [int]$r1.ReturnValue; renew = [int]$r2.ReturnValue }) ''
} catch { Done $false $null $_.Exception.Message }
