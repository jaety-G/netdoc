# NetDoc read-only: which of the given programs are running, and how many bytes the Wi-Fi adapter has received/sent.
# Used by assistant plans such as "when Zoom starts" or "until this download finishes" (rx byte rate).
param(
    [string]$Names = ''
)
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$running = New-Object System.Collections.Generic.List[string]
foreach ($n in ($Names -split ',')) {
    if (-not $n) { continue }
    $p = Get-Process -Name $n -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($p) { $running.Add($n) }
}

$rx = [int64]0; $tx = [int64]0; $found = $false
try {
    foreach ($ni in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
        if ($ni.OperationalStatus -ne [System.Net.NetworkInformation.OperationalStatus]::Up) { continue }
        if ($ni.NetworkInterfaceType -ne [System.Net.NetworkInformation.NetworkInterfaceType]::Wireless80211) { continue }
        $s = $ni.GetIPStatistics()
        $rx += $s.BytesReceived; $tx += $s.BytesSent; $found = $true
    }
} catch { }

[ordered]@{
    running  = $running.ToArray()
    rx_bytes = $rx
    tx_bytes = $tx
    wifi_up  = $found
    t_ms     = [int64]([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds())
} | ConvertTo-Json -Depth 3 -Compress
