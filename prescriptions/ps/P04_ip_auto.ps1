# P04 Manual IP -> automatic (DHCP). backup: manual address, prefix, gateway, static DNS.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [Parameter(Mandatory = $true)][int]$Index,
    [string]$Address = '',
    [int]$Prefix = 24,
    [string]$Gateway = '',
    [string]$Servers = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile
try {
    $a = Get-NetAdapter -InterfaceIndex $Index
    switch ($Action) {
        'backup' {
            $ip = Get-NetIPAddress -InterfaceIndex $Index -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                Where-Object { $_.PrefixOrigin -eq 'Manual' } | Select-Object -First 1
            $gw = Get-NetRoute -InterfaceIndex $Index -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue |
                Sort-Object RouteMetric | Select-Object -First 1
            $reg = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$($a.InterfaceGuid)"
            $static = [string](Get-ItemProperty -Path $reg -ErrorAction SilentlyContinue).NameServer
            Done $true ([ordered]@{
                address = [string]$ip.IPAddress; prefix = [int]$ip.PrefixLength; gateway = [string]$gw.NextHop
                servers = @($static -split '[,\s]+' | Where-Object { $_ })
                dhcp = [string](Get-NetIPInterface -InterfaceIndex $Index -AddressFamily IPv4).Dhcp
            }) ''
        }
        'apply' {
            Remove-NetRoute -InterfaceIndex $Index -DestinationPrefix '0.0.0.0/0' -Confirm:$false -ErrorAction SilentlyContinue
            Get-NetIPAddress -InterfaceIndex $Index -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                Where-Object { $_.PrefixOrigin -eq 'Manual' } | Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
            Set-NetIPInterface -InterfaceIndex $Index -AddressFamily IPv4 -Dhcp Enabled
            Set-DnsClientServerAddress -InterfaceIndex $Index -ResetServerAddresses
            $cfg = Get-CimInstance Win32_NetworkAdapterConfiguration -Filter "InterfaceIndex=$Index"
            if ($cfg) { Invoke-CimMethod -InputObject $cfg -MethodName RenewDHCPLease | Out-Null }
            Done $true $null ''
        }
        'restore' {
            if (-not $Address) { throw 'no address to restore' }
            Set-NetIPInterface -InterfaceIndex $Index -AddressFamily IPv4 -Dhcp Disabled
            Remove-NetRoute -InterfaceIndex $Index -DestinationPrefix '0.0.0.0/0' -Confirm:$false -ErrorAction SilentlyContinue
            Get-NetIPAddress -InterfaceIndex $Index -AddressFamily IPv4 -ErrorAction SilentlyContinue |
                Where-Object { $_.PrefixOrigin -ne 'WellKnown' } | Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
            $p = @{ InterfaceIndex = $Index; IPAddress = $Address; PrefixLength = $Prefix; AddressFamily = 'IPv4' }
            if ($Gateway) { $p.DefaultGateway = $Gateway }
            New-NetIPAddress @p | Out-Null
            $list = @($Servers -split ',' | Where-Object { $_ })
            if ($list.Count -gt 0) { Set-DnsClientServerAddress -InterfaceIndex $Index -ServerAddresses $list }
            Done $true $null ''
        }
    }
} catch { Done $false $null $_.Exception.Message }
