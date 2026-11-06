# P20 Remove manual routes that hijack internet traffic. Routes are given as dest_nexthop_ifindex.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [string]$Routes = '',
    [string]$BackupFile = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

function Find-Route([string]$spec) {
    $p = $spec.Split('_')
    return @(Get-NetRoute -AddressFamily IPv4 -DestinationPrefix $p[0] -InterfaceIndex ([int]$p[2]) -ErrorAction SilentlyContinue |
        Where-Object { $_.NextHop -eq $p[1] })
}
try {
    $specs = @($Routes -split ',' | Where-Object { $_ })
    switch ($Action) {
        'backup' {
            $saved = @()
            foreach ($sp in $specs) {
                foreach ($r in (Find-Route $sp)) {
                    $persist = @(Get-NetRoute -PolicyStore PersistentStore -DestinationPrefix $r.DestinationPrefix -InterfaceIndex $r.ifIndex -ErrorAction SilentlyContinue).Count -gt 0
                    $saved += [ordered]@{ dest = $r.DestinationPrefix; next_hop = $r.NextHop; index = [int]$r.ifIndex; metric = [int]$r.RouteMetric; persistent = $persist }
                }
            }
            Done $true ([ordered]@{ backup_file = (New-BackupFile 'P20' $saved); count = $saved.Count }) ''
        }
        'apply' {
            $n = 0
            foreach ($sp in $specs) {
                foreach ($r in (Find-Route $sp)) {   # count only routes that were really there
                    Remove-NetRoute -DestinationPrefix $r.DestinationPrefix -InterfaceIndex $r.ifIndex -NextHop $r.NextHop -Confirm:$false -ErrorAction SilentlyContinue
                    $n++
                }
            }
            Done $true ([ordered]@{ removed = $n; asked = $specs.Count }) ''
        }
        'restore' {
            foreach ($r in @(Read-BackupFile $BackupFile)) {
                if (-not $r) { continue }
                $store = 'ActiveStore'
                if ($r.persistent) { $store = 'PersistentStore' }
                New-NetRoute -DestinationPrefix $r.dest -InterfaceIndex $r.index -NextHop $r.next_hop -RouteMetric $r.metric -PolicyStore $store -ErrorAction SilentlyContinue | Out-Null
                if ($r.persistent) { New-NetRoute -DestinationPrefix $r.dest -InterfaceIndex $r.index -NextHop $r.next_hop -RouteMetric $r.metric -PolicyStore ActiveStore -ErrorAction SilentlyContinue | Out-Null }
            }
            Done $true $null ''
        }
    }
} catch { Done $false $null $_.Exception.Message }
