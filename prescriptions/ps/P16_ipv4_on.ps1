# P16 Turn IPv4 (TCP/IPv4 checkbox in the adapter properties) back on.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [Parameter(Mandatory = $true)][int]$Index,
    [int]$WasEnabled = 0
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

try {
    $a = Get-NetAdapter -InterfaceIndex $Index
    $b = Get-NetAdapterBinding -Name $a.Name -ComponentID ms_tcpip
    switch ($Action) {
        'backup'  { Done $true ([ordered]@{ enabled = [bool]$b.Enabled }) '' }
        'apply'   { Enable-NetAdapterBinding -Name $a.Name -ComponentID ms_tcpip; Done $true $null '' }
        'restore' {
            if ($WasEnabled -ne 0) { Enable-NetAdapterBinding -Name $a.Name -ComponentID ms_tcpip }
            else { Disable-NetAdapterBinding -Name $a.Name -ComponentID ms_tcpip }
            Done $true $null ''
        }
    }
} catch { Done $false $null $_.Exception.Message }
