# NetDoc read-only probe (AI deep check): the first hops toward Target, by sending pings with a growing TTL
# (same idea as tracert, but language independent). Shows where packets stop after the router.
param([Parameter(Mandatory = $true)][string]$Target, [int]$MaxHops = 6)
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$pinger = New-Object System.Net.NetworkInformation.Ping
$buf = New-Object byte[] 32
$hops = @()
$reached = $false
for ($ttl = 1; $ttl -le [Math]::Min(10, $MaxHops); $ttl++) {
    $opt = New-Object System.Net.NetworkInformation.PingOptions($ttl, $true)
    $t0 = [int]$sw.ElapsedMilliseconds
    try {
        $rep = $pinger.Send($Target, 1000, $buf, $opt)
        $addr = ''; if ($rep.Address) { $addr = $rep.Address.ToString() }
        $hops += [ordered]@{ ttl = $ttl; addr = $addr; status = [string]$rep.Status; ms = [int]$sw.ElapsedMilliseconds - $t0 }
        if ($rep.Status -eq 'Success') { $reached = $true; break }
    } catch { $hops += [ordered]@{ ttl = $ttl; addr = ''; status = 'Error'; ms = $null } }
}
[ordered]@{ target = $Target; hops = $hops; reached = $reached; ms = [int]$sw.ElapsedMilliseconds } | ConvertTo-Json -Depth 4 -Compress
