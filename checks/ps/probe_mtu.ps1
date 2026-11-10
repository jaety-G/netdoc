# NetDoc read-only probe (AI deep check): which packet sizes get through to Target without being split
# (Don't Fragment). 1472 bytes of data = a full 1500-byte packet. If big ones vanish but small ones pass,
# some sites can open slowly or not at all (path MTU problem, e.g. a VPN or PPPoE line).
param([Parameter(Mandatory = $true)][string]$Target)
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$pinger = New-Object System.Net.NetworkInformation.Ping
$opt = New-Object System.Net.NetworkInformation.PingOptions(64, $true)
$res = @()
$best = 0
foreach ($size in @(1472, 1452, 1400, 1300, 1200, 1000, 548)) {
    $ok = $false; $st = ''
    foreach ($try in 1..2) {
        try { $rep = $pinger.Send($Target, 1000, (New-Object byte[] $size), $opt); $st = [string]$rep.Status } catch { $st = 'Error' }
        if ($st -eq 'Success') { $ok = $true; break }
    }
    $res += [ordered]@{ size = $size; ok = $ok; status = $st }
    if ($ok -and $size -gt $best) { $best = $size }
}
[ordered]@{ target = $Target; sizes = $res; largest_ok = $best } | ConvertTo-Json -Depth 4 -Compress
