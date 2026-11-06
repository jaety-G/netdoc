# NetDoc read-only: PC settings that can block the web - proxy, hosts file, firewall outbound blocks.
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Test-Tcp([string]$h, [int]$port, [int]$ms) {
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $t = $c.ConnectAsync($h, $port)
        return ($t.Wait($ms) -and $c.Connected)
    } catch { return $false } finally { $c.Close() }
}

$out = [ordered]@{ proxy = $null; winhttp = $null; env_proxy = @(); hosts = $null; firewall = $null; routes = $null; nrpt = @(); errors = @() }

function Split-HostPort([string]$s) {
    if ($s -match 'https=([^;]+)') { $s = $Matches[1] } elseif ($s -match 'http=([^;]+)') { $s = $Matches[1] }
    $s = $s -replace '^[a-zA-Z]+://', '' -replace '/.*$', ''
    $parts = $s.Split(':')
    $port = 80
    if ($parts.Count -ge 2) { [int]::TryParse($parts[1], [ref]$port) | Out-Null }
    return @($parts[0], $port)
}

# ---- proxy (WinINet, current user)
try {
    $is = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings' -ErrorAction Stop
    $server = [string]$is.ProxyServer
    $enabled = ([int]$is.ProxyEnable -eq 1)
    $hostPart = ''; $portPart = 0; $reach = $null
    if ($enabled -and $server) {
        $s = $server
        if ($s -match 'https=([^;]+)') { $s = $Matches[1] } elseif ($s -match 'http=([^;]+)') { $s = $Matches[1] }
        $s = $s -replace '^[a-zA-Z]+://', ''
        $parts = $s.Split(':')
        $hostPart = $parts[0]
        $portPart = 80
        if ($parts.Count -ge 2) { [int]::TryParse($parts[1].TrimEnd('/'), [ref]$portPart) | Out-Null }
        $reach = Test-Tcp $hostPart $portPart 2000
    }
    $out.proxy = [ordered]@{
        enabled   = $enabled
        server    = $server
        host      = $hostPart
        port      = $portPart
        reachable = $reach
        bypass    = [string]$is.ProxyOverride
        pac       = [string]$is.AutoConfigURL
    }
} catch { $out.errors += "proxy: $($_.Exception.Message)" }

# ---- WinHTTP proxy (used by Windows Update, Store, many services): binary value
#   offset 8 = flags (bit 2 = proxy), offset 12 = length of proxy string, then the string
try {
    $wh = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Internet Settings\Connections' -Name WinHttpSettings -ErrorAction SilentlyContinue).WinHttpSettings
    $w = [ordered]@{ enabled = $false; server = ''; reachable = $null }
    if ($wh -and $wh.Length -ge 16) {
        $flags = [BitConverter]::ToInt32($wh, 8)
        $len = [BitConverter]::ToInt32($wh, 12)
        if ($len -gt 0 -and $len -lt 1024 -and (16 + $len) -le $wh.Length) {
            $w.server = [System.Text.Encoding]::ASCII.GetString($wh, 16, $len)
            $w.enabled = (($flags -band 2) -ne 0)
        }
    }
    if ($w.enabled -and $w.server) {
        $hp = Split-HostPort $w.server
        $w.reachable = Test-Tcp $hp[0] $hp[1] 2000
    }
    $out.winhttp = $w
} catch { $out.errors += "winhttp: $($_.Exception.Message)" }

# ---- proxy environment variables (git, pip, npm, curl ...)
try {
    $envs = @()
    foreach ($scope in 'Machine', 'User') {
        foreach ($n in 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY') {
            $v = [Environment]::GetEnvironmentVariable($n, $scope)
            if ($v) {
                $hp = Split-HostPort $v
                $envs += [ordered]@{ scope = $scope; name = $n; value = $v; reachable = (Test-Tcp $hp[0] $hp[1] 2000) }
            }
        }
    }
    $out.env_proxy = $envs
} catch { $out.errors += "env: $($_.Exception.Message)" }

# ---- IPv4 routes: default routes on every interface + unusual manual routes
try {
    $all = @(Get-NetRoute -AddressFamily IPv4 -ErrorAction SilentlyContinue)
    $ifm = @{}
    foreach ($i in @(Get-NetIPInterface -AddressFamily IPv4 -ErrorAction SilentlyContinue)) { $ifm[[int]$i.ifIndex] = [int]$i.InterfaceMetric }
    $ad = @{}
    foreach ($x in @(Get-NetAdapter -ErrorAction SilentlyContinue)) { $ad[[int]$x.ifIndex] = [string]$x.Status }
    $pick = $all | Where-Object {
        $_.DestinationPrefix -eq '0.0.0.0/0' -or
        ([int]($_.DestinationPrefix.Split('/')[1]) -le 8 -and $_.DestinationPrefix -ne '0.0.0.0/0' -and $_.NextHop -ne '0.0.0.0') -or
        ($_.DestinationPrefix -match '/32$' -and $_.NextHop -ne '0.0.0.0' -and $_.DestinationPrefix -notmatch '^(127|224|255)\.')
    } | Select-Object -First 200
    $out.routes = @($pick | ForEach-Object {
        [ordered]@{
            dest = [string]$_.DestinationPrefix; next_hop = [string]$_.NextHop; index = [int]$_.ifIndex
            alias = [string]$_.InterfaceAlias; metric = [int]$_.RouteMetric + [int]$ifm[[int]$_.ifIndex]
            protocol = [string]$_.Protocol; if_status = [string]$ad[[int]$_.ifIndex]
        }
    })
} catch { $out.errors += "routes: $($_.Exception.Message)" }

# ---- NRPT (name resolution policy) rules that force other DNS servers
try {
    $out.nrpt = @(Get-DnsClientNrptRule -ErrorAction SilentlyContinue | ForEach-Object {
        [ordered]@{ namespace = [string]($_.Namespace -join ','); servers = [string]($_.NameServers -join ',') }
    } | Select-Object -First 20)
} catch { $out.errors += "nrpt: $($_.Exception.Message)" }

# ---- hosts file
try {
    $path = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'
    $entries = @()
    $n = 0
    foreach ($line in @(Get-Content -Path $path -ErrorAction Stop)) {
        $n++
        $t = ($line -replace '#.*$', '').Trim()
        if (-not $t) { continue }
        $f = @($t -split '\s+')
        if ($f.Count -lt 2) { continue }
        if ($entries.Count -lt 500) {
            $entries += [ordered]@{ line = $n; ip = $f[0]; names = @($f[1..($f.Count - 1)]) }
        }
    }
    $out.hosts = [ordered]@{ path = $path; entries = $entries }
} catch { $out.errors += "hosts: $($_.Exception.Message)" }

# ---- firewall
try {
    $profiles = @(Get-NetFirewallProfile -ErrorAction Stop | ForEach-Object {
        [ordered]@{ name = [string]$_.Name; enabled = [string]$_.Enabled; default_outbound = [string]$_.DefaultOutboundAction }
    })
    $active = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue | ForEach-Object { [string]$_.NetworkCategory })
    $rules = @()
    foreach ($r in @(Get-NetFirewallRule -Direction Outbound -Action Block -Enabled True -ErrorAction SilentlyContinue)) {
        $app = $r | Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue
        $port = $r | Get-NetFirewallPortFilter -ErrorAction SilentlyContinue
        $addr = $r | Get-NetFirewallAddressFilter -ErrorAction SilentlyContinue
        $rules += [ordered]@{
            name        = [string]$r.DisplayName
            group       = [string]$r.Group
            profile     = [string]$r.Profile
            program     = [string]$app.Program
            package     = [string]$app.Package
            protocol    = [string]$port.Protocol
            remote_port = [string]$port.RemotePort
            remote_addr = [string]$addr.RemoteAddress
        }
        if ($rules.Count -ge 200) { break }
    }
    $out.firewall = [ordered]@{ profiles = $profiles; active_categories = $active; outbound_block_rules = $rules }
} catch { $out.errors += "firewall: $($_.Exception.Message)" }

$out | ConvertTo-Json -Depth 6 -Compress
