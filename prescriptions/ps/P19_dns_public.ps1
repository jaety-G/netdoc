# P19 Use public DNS (1.1.1.1, 8.8.8.8) for now, when the DNS server the network gave us is dead.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [Parameter(Mandatory = $true)][int]$Index,
    [string]$Servers = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

try {
    $a = Get-NetAdapter -InterfaceIndex $Index
    switch ($Action) {
        'backup' {
            $reg = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$($a.InterfaceGuid)"
            $static = [string](Get-ItemProperty -Path $reg -ErrorAction SilentlyContinue).NameServer
            Done $true ([ordered]@{ servers = @($static -split '[,\s]+' | Where-Object { $_ }) }) ''
        }
        'apply' {
            Set-DnsClientServerAddress -InterfaceIndex $Index -ServerAddresses @('1.1.1.1', '8.8.8.8')
            Clear-DnsClientCache
            Done $true $null ''
        }
        'restore' {
            $list = @($Servers -split ',' | Where-Object { $_ })
            if ($list.Count -gt 0) { Set-DnsClientServerAddress -InterfaceIndex $Index -ServerAddresses $list }
            else { Set-DnsClientServerAddress -InterfaceIndex $Index -ResetServerAddresses }
            Clear-DnsClientCache
            Done $true $null ''
        }
    }
} catch { Done $false $null $_.Exception.Message }
