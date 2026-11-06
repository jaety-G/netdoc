# P21 Set the Wi-Fi IPv4 MTU back to 1500.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [Parameter(Mandatory = $true)][int]$Index,
    [ValidateRange(576, 9000)][int]$Mtu = 1500
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

try {
    switch ($Action) {
        'backup'  { Done $true ([ordered]@{ mtu = [int](Get-NetIPInterface -InterfaceIndex $Index -AddressFamily IPv4).NlMtu }) '' }
        'apply'   { Set-NetIPInterface -InterfaceIndex $Index -AddressFamily IPv4 -NlMtuBytes 1500; Done $true $null '' }
        'restore' { Set-NetIPInterface -InterfaceIndex $Index -AddressFamily IPv4 -NlMtuBytes $Mtu; Done $true $null '' }
    }
} catch { Done $false $null $_.Exception.Message }
