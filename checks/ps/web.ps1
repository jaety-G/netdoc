# NetDoc read-only: real HTTPS request like a browser (Windows PowerShell 5.1 uses the system/IE proxy),
# plus a direct TCP 443 connect that skips the proxy. Proxy fails + direct works = proxy problem.
param(
    [Parameter(Mandatory = $true)][string]$Urls,
    [int]$TimeoutSec = 6
)
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$sysProxy = [System.Net.WebRequest]::GetSystemWebProxy()
$results = @()

foreach ($u in @($Urls -split ',' | Where-Object { $_ })) {
    $uri = [Uri]$u
    $viaProxy = $false; $proxy = ''
    try {
        $viaProxy = -not $sysProxy.IsBypassed($uri)
        if ($viaProxy) { $proxy = [string]$sysProxy.GetProxy($uri) }
    } catch {}

    $ok = $false; $code = 0; $status = ''; $err = ''
    # the direct TCP 443 test runs while the HTTPS request is in flight (saves up to 3 s per site)
    $tcp = New-Object System.Net.Sockets.TcpClient
    $tcpTask = $null
    try { $tcpTask = $tcp.ConnectAsync($uri.Host, 443) } catch { }
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        $resp = Invoke-WebRequest -Uri $u -UseBasicParsing -TimeoutSec $TimeoutSec -MaximumRedirection 5
        $ok = $true; $code = [int]$resp.StatusCode
    } catch [System.Net.WebException] {
        if ($_.Exception.Response) {
            $ok = $true; $code = [int]$_.Exception.Response.StatusCode   # any HTTP answer = reachable
        } else {
            $status = [string]$_.Exception.Status; $err = $_.Exception.Message
        }
    } catch {
        $status = 'Other'; $err = $_.Exception.Message
    }
    $sw.Stop()
    $direct = $false
    try { if ($tcpTask) { $direct = ($tcpTask.Wait([Math]::Max(0, 3000 - [int]$sw.ElapsedMilliseconds)) -and $tcp.Connected) } } catch { }
    $tcp.Close()

    $results += [ordered]@{
        url        = $u
        host       = $uri.Host
        ok         = $ok
        code       = $code
        ms         = [int]$sw.ElapsedMilliseconds
        status     = $status
        error      = $err
        via_proxy  = $viaProxy
        proxy      = $proxy
        tcp_direct = $direct
    }
}

# Windows' own connectivity probe (NCSI). Plain HTTP on purpose:
# - a captive portal answers with a redirect or a different page
# - the Date header gives the real time even when HTTPS fails because the PC clock is wrong
$probe = [ordered]@{ status = 0; body = ''; location = ''; date = ''; skew_sec = $null; error = '' }
try {
    $ev = $null
    $r = Invoke-WebRequest -Uri 'http://www.msftconnecttest.com/connecttest.txt' -UseBasicParsing -TimeoutSec $TimeoutSec -MaximumRedirection 0 -ErrorAction SilentlyContinue -ErrorVariable ev
    if ($r) {
        $probe.status = [int]$r.StatusCode
        $c = [string]$r.Content
        $probe.body = $c.Substring(0, [Math]::Min(120, $c.Length))
        $probe.location = [string]$r.Headers['Location']
        $probe.date = [string]$r.Headers['Date']
    } elseif ($ev) {
        $ex = $ev[0].Exception
        if ($ex -is [System.Net.WebException] -and $ex.Response) {
            $probe.status = [int]$ex.Response.StatusCode
            $probe.location = [string]$ex.Response.Headers['Location']
            $probe.date = [string]$ex.Response.Headers['Date']
        } else { $probe.error = $ex.Message }
    }
    if ($probe.date) {
        $server = [DateTime]::ParseExact($probe.date, 'r', [System.Globalization.CultureInfo]::InvariantCulture)
        $probe.skew_sec = [int]((Get-Date).ToUniversalTime() - $server).TotalSeconds
    }
} catch { $probe.error = $_.Exception.Message }

[ordered]@{ results = $results; probe = $probe } | ConvertTo-Json -Depth 5 -Compress
