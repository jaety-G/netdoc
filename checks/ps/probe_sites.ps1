# NetDoc read-only probe (AI deep check): for each site, look up its IPv4 addresses and try a direct TCP 443
# connection to the first one, all sites at the same time. Shows which sites fail and their addresses,
# so a firewall rule that blocks only some addresses can be matched (checks/c08 does not know the addresses).
param([Parameter(Mandatory = $true)][string]$Hosts)
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$items = @()
foreach ($name in @($Hosts.Split(',') | Where-Object { $_ })) {
    $it = [ordered]@{ host = $name; ips = @(); ip = ''; dns_ok = $false; tcp_ok = $false; ms = $null; error = ''; client = $null; task = $null; t0 = 0 }
    try {
        $it.ips = @([System.Net.Dns]::GetHostAddresses($name) | Where-Object { $_.AddressFamily -eq 'InterNetwork' } | ForEach-Object { $_.ToString() })
        $it.dns_ok = $it.ips.Count -gt 0
    } catch { $it.error = "dns: $($_.Exception.Message)" }
    if ($it.dns_ok) {
        $it.ip = $it.ips[0]
        $it.client = New-Object System.Net.Sockets.TcpClient
        $it.t0 = [int]$sw.ElapsedMilliseconds
        try { $it.task = $it.client.ConnectAsync($it.ip, 443) } catch { $it.error = "tcp: $($_.Exception.Message)" }
    }
    $items += , $it
}
$out = @()
foreach ($it in $items) {
    if ($it.task) {
        $left = [Math]::Max(0, 3000 - ([int]$sw.ElapsedMilliseconds - $it.t0))
        try {
            $done = $it.task.Wait($left)
            $it.tcp_ok = $done -and $it.client.Connected
            if ($it.tcp_ok) { $it.ms = [int]$sw.ElapsedMilliseconds - $it.t0 } elseif (-not $done) { $it.error = 'tcp: no answer in 3 s' }
        } catch { $it.error = "tcp: $($_.Exception.InnerException.Message)" }
        $it.client.Close()
    }
    $out += [ordered]@{ host = $it.host; ips = $it.ips; ip = $it.ip; dns_ok = $it.dns_ok; tcp_ok = $it.tcp_ok; ms = $it.ms; error = $it.error }
}
[ordered]@{ sites = $out; ms = [int]$sw.ElapsedMilliseconds } | ConvertTo-Json -Depth 4 -Compress
