# NetDoc read-only probe (AI deep check): try a TCP connection to each address:port, all at the same time.
# Shows whether only some ports are blocked, e.g. DNS (53) fails while web (443) to the same server works.
# Targets: comma list of ipv4:port (checked by the gateway). Nothing is sent after the connection is made.
param([Parameter(Mandatory = $true)][string]$Targets)
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$items = @()
foreach ($t in @($Targets.Split(',') | Where-Object { $_ })) {
    $parts = $t.Split(':')
    $it = [ordered]@{ target = $t; ip = $parts[0]; port = [int]$parts[1]; ok = $false; ms = $null; error = ''; client = $null; task = $null }
    try {
        $it.client = New-Object System.Net.Sockets.TcpClient
        $it.task = $it.client.ConnectAsync($it.ip, $it.port)
    } catch { $it.error = $_.Exception.Message }
    $items += , $it
}
$out = @()
foreach ($it in $items) {
    if ($it.task) {
        $left = [Math]::Max(0, 2500 - [int]$sw.ElapsedMilliseconds)
        try {
            $done = $it.task.Wait($left)
            $it.ok = $done -and $it.client.Connected
            if ($it.ok) { $it.ms = [int]$sw.ElapsedMilliseconds } elseif (-not $done) { $it.error = 'timeout' }
        } catch {
            $m = $_.Exception.InnerException
            while ($m -and $m.InnerException) { $m = $m.InnerException }
            if ($m) { $it.error = $m.Message } else { $it.error = $_.Exception.Message }
        }
        try { $it.client.Close() } catch {}
    }
    $out += [ordered]@{ target = $it.target; ip = $it.ip; port = $it.port; ok = $it.ok; ms = $it.ms; error = $it.error }
}
[ordered]@{ ports = $out; ms = [int]$sw.ElapsedMilliseconds } | ConvertTo-Json -Depth 4 -Compress
