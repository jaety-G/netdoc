# NetDoc speed measurement (B mode). Reads only; downloads test data from Cloudflare's speed test server.
#   idle phase  : 3 s of pings to the gateway and an outside address + adapter traffic (is something else using the line?)
#   load phase  : Streams parallel downloads (MaxMB in total, at most Seconds) while pinging -> throughput and
#                 latency under load (a router queue that fills up shows as latency rising during the download)
#   cost        : Windows connection cost (Unrestricted / Fixed / Variable = metered, e.g. a phone hotspot)
# MaxMB 0 = idle phase and cost only (no download). The URL is fixed here: callers cannot point it elsewhere.
# Throughput is computed in Python (checks/speed.py) from the byte samples, skipping TCP slow start.
param(
    [int]$MaxMB = 25,
    [int]$Seconds = 8,
    [int]$Streams = 4,
    [string]$Gateway = '',
    [string]$External = '1.1.1.1',
    [int]$Index = -1
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$out = [ordered]@{ ok = $false; gateway = ''; external = $External; cost = $null; idle = $null; load = $null;
                   errors = @(); ms = 0 }
$sw = [System.Diagnostics.Stopwatch]::StartNew()

function Get-Bytes([int]$ifx) {
    if ($ifx -lt 0) { return $null }
    try {
        $a = Get-NetAdapter -InterfaceIndex $ifx -ErrorAction Stop
        $st = Get-NetAdapterStatistics -Name $a.Name -ErrorAction Stop
        return @([int64]$st.ReceivedBytes, [int64]$st.SentBytes)
    } catch { return $null }
}

try {
    # ---------------- connection cost (metered?)
    try {
        $null = [Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType = WindowsRuntime]
        $prof = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
        if ($prof) {
            $c = $prof.GetConnectionCost()
            $out.cost = [ordered]@{ type = [string]$c.NetworkCostType; roaming = [bool]$c.Roaming;
                                    over_limit = [bool]$c.OverDataLimit; approaching = [bool]$c.ApproachingDataLimit;
                                    profile = [string]$prof.ProfileName }
        }
    } catch { $out.errors += "cost: $($_.Exception.Message)" }

    $gw = $Gateway
    $ifi = $Index
    if (-not $gw) {
        $r = Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Sort-Object RouteMetric | Select-Object -First 1
        if ($r) { $gw = [string]$r.NextHop; if ($ifi -lt 0) { $ifi = [int]$r.ifIndex } }
    }
    $out.gateway = $gw
    $pinger = New-Object System.Net.NetworkInformation.Ping
    function Ping-One([string]$target, [string]$tag, [string]$phase) {
        if (-not $target) { return }
        $t = [int]$sw.ElapsedMilliseconds
        try {
            $rep = $pinger.Send($target, 1000)
            $rtt = -1; if ($rep.Status -eq 'Success') { $rtt = [int]$rep.RoundtripTime }
        } catch { $rtt = -1 }
        $script:pings += , @($t, $tag, $rtt, $phase)
    }

    # ---------------- idle phase: 3 s
    $script:pings = @()
    $b0 = Get-Bytes $ifi
    $t0 = [int]$sw.ElapsedMilliseconds
    while (([int]$sw.ElapsedMilliseconds - $t0) -lt 3000) {
        Ping-One $gw 'g' 'idle'
        Ping-One $External 'e' 'idle'
        Start-Sleep -Milliseconds 200
    }
    $b1 = Get-Bytes $ifi
    $dt = ([int]$sw.ElapsedMilliseconds - $t0)
    $out.idle = [ordered]@{ ms = $dt; rx_bytes = $null; tx_bytes = $null }
    if ($b0 -and $b1) { $out.idle.rx_bytes = $b1[0] - $b0[0]; $out.idle.tx_bytes = $b1[1] - $b0[1] }

    # ---------------- load phase
    if ($MaxMB -gt 0) {
        [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.SecurityProtocolType]::Tls12
        [System.Net.ServicePointManager]::DefaultConnectionLimit = 32
        $n = [Math]::Max(1, [Math]::Min(8, $Streams))
        $per = [int64]([Math]::Ceiling($MaxMB * 1MB / $n))
        $state = [hashtable]::Synchronized(@{ stop = $false; bytes = (New-Object 'int64[]' $n);
                                             errors = [System.Collections.ArrayList]::Synchronized((New-Object System.Collections.ArrayList)) })
        # Each request asks for at most 5 MB: on the real PC (11/7) 6.5 MB requests always worked and
        # 15.7 MB requests were refused with 403 Forbidden. A stream fetches 5 MB pieces until its share is done.
        $worker = {
            param($share, $state, $slot)
            $piece = [int64]5000000
            $left = [int64]$share
            $buf = New-Object byte[] 65536
            try {
                while ($left -gt 0 -and -not $state.stop) {
                    $ask = [Math]::Min($piece, $left)
                    $req = [System.Net.HttpWebRequest]::Create("https://speed.cloudflare.com/__down?bytes=$ask")
                    $req.UserAgent = 'NetDoc-speed'; $req.Timeout = 15000; $req.ReadWriteTimeout = 15000
                    $resp = $req.GetResponse(); $s = $resp.GetResponseStream()
                    while (-not $state.stop) {
                        $got = $s.Read($buf, 0, $buf.Length)
                        if ($got -le 0) { break }
                        $state.bytes[$slot] += $got
                    }
                    $s.Close(); $resp.Close()
                    $left -= $ask
                }
            } catch { [void]$state.errors.Add("stream ${slot}: $($_.Exception.Message)") }
        }
        $pool = [RunspaceFactory]::CreateRunspacePool(1, $n); $pool.Open()
        $jobs = @()
        $tl = [int]$sw.ElapsedMilliseconds
        for ($i = 0; $i -lt $n; $i++) {
            $ps = [PowerShell]::Create(); $ps.RunspacePool = $pool
            [void]$ps.AddScript($worker).AddArgument($per).AddArgument($state).AddArgument($i)
            $jobs += , @($ps, $ps.BeginInvoke())
        }
        $samples = @()
        $limit = [Math]::Max(2, [Math]::Min(20, $Seconds)) * 1000
        $tick = 0
        while ($true) {
            $el = [int]$sw.ElapsedMilliseconds - $tl
            $total = [int64]0; foreach ($x in $state.bytes) { $total += $x }
            $samples += , @($el, $total)
            $alive = @($jobs | Where-Object { -not $_[1].IsCompleted }).Count
            if ($alive -eq 0 -or $el -ge $limit) { break }
            if ($tick % 2 -eq 0) { Ping-One $gw 'g' 'load' } else { Ping-One $External 'e' 'load' }
            $tick++
            Start-Sleep -Milliseconds 150
        }
        $state.stop = $true
        foreach ($j in $jobs) { try { [void]$j[0].EndInvoke($j[1]) } catch {}; $j[0].Dispose() }
        $pool.Close()
        $total = [int64]0; foreach ($x in $state.bytes) { $total += $x }
        $out.load = [ordered]@{ streams = $n; target_bytes = $per * $n; bytes = $total;
                                ms = [int]$sw.ElapsedMilliseconds - $tl; samples = $samples;
                                errors = @($state.errors) }
    }
    $out.pings = $script:pings
    $out.ok = $true
} catch { $out.errors += "speed: $($_.Exception.Message)" }
$out.ms = [int]$sw.ElapsedMilliseconds
$out | ConvertTo-Json -Depth 6 -Compress
