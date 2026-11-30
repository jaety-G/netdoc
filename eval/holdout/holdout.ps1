# NetDoc held-out test set (not uploaded: keep it out of rule development). Run as administrator.
#   holdout.ps1 -Id H1 -Do make     break it (saves the original state first)
#   holdout.ps1 -Id H1 -Do undo     put it back
# H1 manual route sends Google's address ranges to a dead next hop (not a whole-internet hijack)
# H2 firewall blocks DNS only (UDP/TCP 53, all programs)
# H3 DNS policy (NRPT) sends *.google.com to a DNS server that does not exist
# H4 two known faults at once: manual DNS 1.2.3.4 (F01) + dead proxy (F03)
# H5 two known faults at once: hosts pins naver.com (F04) + outgoing ping blocked (F27)
param(
    [Parameter(Mandatory = $true)][ValidateSet('H1', 'H2', 'H3', 'H4', 'H5')][string]$Id,
    [Parameter(Mandatory = $true)][ValidateSet('make', 'undo')][string]$Do
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$dir = Join-Path $PSScriptRoot 'state'
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$stateFile = Join-Path $dir "$Id.json"
$faultPs = Join-Path $PSScriptRoot '..\faults\fault.ps1'
function Save-State($obj) { $obj | ConvertTo-Json -Depth 5 | Set-Content -Path $stateFile -Encoding UTF8 }
function Load-State {
    if (-not (Test-Path $stateFile)) { throw "$Id is not made" }
    return Get-Content -Path $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
}
function Done-State { Remove-Item -Path $stateFile -Force -ErrorAction SilentlyContinue }
function Get-Wifi {
    $a = Get-NetAdapter | Where-Object { ([string]$_.PhysicalMediaType -match '802\.11') -or ($_.InterfaceDescription -match 'Wi-?Fi|Wireless|WLAN') } |
        Where-Object { $_.Status -eq 'Up' } | Select-Object -First 1
    if (-not $a) { throw 'Connect to Wi-Fi first' }
    return $a
}

switch ($Id) {
    'H1' {
        $prefixes = @('142.250.0.0/15', '172.217.0.0/16')
        if ($Do -eq 'make') {
            $a = Get-Wifi
            $gw = [string](Get-NetRoute -DestinationPrefix '0.0.0.0/0' -InterfaceIndex $a.ifIndex | Sort-Object RouteMetric | Select-Object -First 1).NextHop
            $p = $gw.Split('.')
            $dead = "$($p[0]).$($p[1]).$($p[2]).254"
            if ($dead -eq $gw) { $dead = "$($p[0]).$($p[1]).$($p[2]).253" }
            Save-State @{ index = $a.ifIndex; prefixes = $prefixes; next_hop = $dead }
            foreach ($x in $prefixes) {
                New-NetRoute -DestinationPrefix $x -InterfaceIndex $a.ifIndex -NextHop $dead -RouteMetric 1 -PolicyStore ActiveStore | Out-Null
            }
            Write-Output "Routes $($prefixes -join ', ') -> $dead (until reboot)"
        } else {
            $s = Load-State
            foreach ($x in @($s.prefixes)) {
                Remove-NetRoute -DestinationPrefix $x -InterfaceIndex $s.index -NextHop $s.next_hop -Confirm:$false -ErrorAction SilentlyContinue
            }
            Done-State
        }
    }
    'H2' {
        $names = @('NetDoc H2 block DNS UDP', 'NetDoc H2 block DNS TCP')
        if ($Do -eq 'make') {
            Save-State @{ names = $names }
            New-NetFirewallRule -DisplayName $names[0] -Direction Outbound -Protocol UDP -RemotePort 53 -Action Block -Profile Any | Out-Null
            New-NetFirewallRule -DisplayName $names[1] -Direction Outbound -Protocol TCP -RemotePort 53 -Action Block -Profile Any | Out-Null
            Clear-DnsClientCache
        } else {
            $s = Load-State
            foreach ($n in @($s.names)) { Get-NetFirewallRule -DisplayName $n -ErrorAction SilentlyContinue | Remove-NetFirewallRule }
            Clear-DnsClientCache
            Done-State
        }
    }
    'H3' {
        if ($Do -eq 'make') {
            Save-State @{ comment = 'NetDoc H3' }
            Add-DnsClientNrptRule -Namespace '.google.com' -NameServers '10.255.255.1' -Comment 'NetDoc H3' | Out-Null
            Clear-DnsClientCache
        } else {
            Get-DnsClientNrptRule | Where-Object { $_.Comment -eq 'NetDoc H3' } | ForEach-Object { Remove-DnsClientNrptRule -Name $_.Name -Force }
            Clear-DnsClientCache
            Done-State
        }
    }
    'H4' {
        if ($Do -eq 'make') { & $faultPs -Id F01 -Do make; & $faultPs -Id F03 -Do make; Save-State @{ parts = @('F01', 'F03') } }
        else { & $faultPs -Id F03 -Do undo; & $faultPs -Id F01 -Do undo; Done-State }
    }
    'H5' {
        if ($Do -eq 'make') { & $faultPs -Id F04 -Do make; & $faultPs -Id F27 -Do make; Save-State @{ parts = @('F04', 'F27') } }
        else { & $faultPs -Id F27 -Do undo; & $faultPs -Id F04 -Do undo; Done-State }
    }
}
Write-Output "$Id $Do done."
