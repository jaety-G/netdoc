# NetDoc read-only: ICMP echo N times with a short interval.
# Echoes are sent on a fixed schedule without waiting for each reply (SendPingAsync), so the run takes
# about Count x IntervalMs no matter how slow or lossy the target is (11/9 school PC: 50 echoes waited one by one
# took 32 s instead of 10 s).
# Stops early when the first EarlyStopAfter echoes all fail (= 100% loss).
# AutoGateway 1: ping this PC's default gateway (read from .NET, fast) so the gateway check can start before the
# slower context collection finishes. The caller compares 'target' with the gateway it knows.
param(
    [string]$Target = '',
    [int]$Count = 50,
    [int]$IntervalMs = 200,
    [int]$TimeoutMs = 1000,
    [int]$EarlyStopAfter = 10,
    [int]$AutoGateway = 0
)
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$dest = $Target
if ($AutoGateway -eq 1) {
    $dest = ''
    try {
        $nics = [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() | Where-Object {
            $_.OperationalStatus -eq [System.Net.NetworkInformation.OperationalStatus]::Up -and
            $_.NetworkInterfaceType -ne [System.Net.NetworkInformation.NetworkInterfaceType]::Loopback }
        foreach ($ni in $nics) {
            foreach ($g in $ni.GetIPProperties().GatewayAddresses) {
                $a = $g.Address
                if ($a.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork -and $a.ToString() -ne '0.0.0.0') {
                    $dest = $a.ToString(); break
                }
            }
            if ($dest) { break }
        }
    } catch { $dest = '' }
}
if (-not $dest) {
    [ordered]@{ target = ''; sent = 0; received = 0; rtts = @(); statuses = @{}; stopped_early = $false;
                error = 'no target' } | ConvertTo-Json -Depth 4 -Compress
    exit 0
}

$tasks = New-Object System.Collections.Generic.List[object]
$errs = New-Object System.Collections.Generic.List[string]
$early = $false

function Get-Reply($t) {
    # returns @(ok, rtt, statusName, errorText)
    if ($null -eq $t) { return @($false, 0, 'Exception', '') }
    try {
        [void]$t.Wait($TimeoutMs + 2000)
        if (-not $t.IsCompleted) { return @($false, 0, 'TimedOut', '') }
        $r = $t.Result
        if ($r.Status -eq [System.Net.NetworkInformation.IPStatus]::Success) { return @($true, [int]$r.RoundtripTime, '', '') }
        return @($false, 0, [string]$r.Status, '')
    } catch {
        $m = $_.Exception.InnerException
        while ($m -and $m.InnerException) { $m = $m.InnerException }
        $txt = if ($m) { $m.Message } else { $_.Exception.Message }
        return @($false, 0, 'Exception', $txt)
    }
}

for ($i = 0; $i -lt $Count; $i++) {
    try {
        $pg = New-Object System.Net.NetworkInformation.Ping
        $tasks.Add($pg.SendPingAsync($dest, $TimeoutMs))
    } catch {
        $tasks.Add($null)
        $errs.Add($_.Exception.Message)
    }
    if ($i -eq $EarlyStopAfter - 1) {
        $anyOk = $false
        foreach ($t in $tasks) { if ((Get-Reply $t)[0]) { $anyOk = $true; break } }
        if (-not $anyOk) { $early = $true; break }
    }
    if ($i -lt $Count - 1) { Start-Sleep -Milliseconds $IntervalMs }
}

$rtts = New-Object System.Collections.Generic.List[int]
$statuses = @{}
$recv = 0; $err = ''
foreach ($t in $tasks) {
    $res = Get-Reply $t
    if ($res[0]) { $recv++; $rtts.Add($res[1]) }
    else {
        $k = $res[2]
        $statuses[$k] = 1 + [int]$statuses[$k]
        if ($res[3]) { $err = $res[3] }
    }
}
if (-not $err -and $errs.Count -gt 0) { $err = $errs[0] }

[ordered]@{
    target        = $dest
    sent          = $tasks.Count
    received      = $recv
    rtts          = $rtts.ToArray()
    statuses      = $statuses
    stopped_early = $early
    error         = $err
} | ConvertTo-Json -Depth 4 -Compress
