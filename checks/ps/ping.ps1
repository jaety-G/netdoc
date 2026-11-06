# NetDoc read-only: ICMP echo N times with a short interval (ping.exe waits 1s between echoes).
# Stops early when the first EarlyStopAfter echoes all fail (= 100% loss).
param(
    [Parameter(Mandatory = $true)][string]$Target,
    [int]$Count = 50,
    [int]$IntervalMs = 200,
    [int]$TimeoutMs = 1000,
    [int]$EarlyStopAfter = 10
)
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$p = New-Object System.Net.NetworkInformation.Ping
$rtts = New-Object System.Collections.Generic.List[int]
$statuses = @{}
$sent = 0; $recv = 0; $early = $false; $err = ''

for ($i = 0; $i -lt $Count; $i++) {
    $sent++
    try {
        $r = $p.Send($Target, $TimeoutMs)
        if ($r.Status -eq [System.Net.NetworkInformation.IPStatus]::Success) {
            $recv++
            $rtts.Add([int]$r.RoundtripTime)
        } else {
            $k = [string]$r.Status
            $statuses[$k] = 1 + [int]$statuses[$k]
        }
    } catch {
        $k = 'Exception'
        $statuses[$k] = 1 + [int]$statuses[$k]
        $err = $_.Exception.InnerException.Message
        if (-not $err) { $err = $_.Exception.Message }
    }
    if ($recv -eq 0 -and $sent -ge $EarlyStopAfter) { $early = $true; break }
    if ($i -lt $Count - 1) { Start-Sleep -Milliseconds $IntervalMs }
}

[ordered]@{
    target        = $Target
    sent          = $sent
    received      = $recv
    rtts          = $rtts.ToArray()
    statuses      = $statuses
    stopped_early = $early
    error         = $err
} | ConvertTo-Json -Depth 4 -Compress
