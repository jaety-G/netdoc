# NetDoc read-only: resolve names against each configured DNS server directly.
# -Server bypasses the local DNS cache and the hosts file, so a dead server cannot hide behind cached answers.
# All queries (and the control query) run at the same time: a dead server costs one timeout (~7 s), not one per name.
param(
    [Parameter(Mandatory = $true)][string]$Servers,
    [Parameter(Mandatory = $true)][string]$Names,
    [string]$Control = ''
)
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$serverList = @($Servers -split ',' | Where-Object { $_ })
$nameList = @($Names -split ',' | Where-Object { $_ })

# one query; returns a hashtable. Used inside runspaces, so it must not depend on script variables.
$query = {
    param([string]$n, [string]$s)
    # load the DnsClient module BEFORE timing: in a new runspace the first Resolve-DnsName autoloads it (0.5-1 s),
    # which made every answer look slow (C06 "slow 500-1000 ms" on healthy networks after the parallel change)
    Import-Module DnsClient -ErrorAction SilentlyContinue
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    try {
        $r = Resolve-DnsName -Name $n -Server $s -Type A -DnsOnly -QuickTimeout -ErrorAction Stop
        $sw.Stop()
        $ips = @($r | Where-Object { $_.Type -eq 'A' } | ForEach-Object { [string]$_.IPAddress })
        return @{ name = $n; server = $s; ok = $true; ms = [int]$sw.ElapsedMilliseconds; answers = $ips; error = '' }
    } catch [System.Management.Automation.CommandNotFoundException] {
        return   # DnsClient module not loaded in this runspace: nothing back, the query is redone in the main one
    } catch {
        $sw.Stop()
        return @{ name = $n; server = $s; ok = $false; ms = [int]$sw.ElapsedMilliseconds; answers = @(); error = $_.Exception.Message }
    }
}

$jobs = @()
foreach ($n in $nameList) { foreach ($s in $serverList) { $jobs += , @($n, $s, 'main') } }
# Control query to a public DNS server: tells "my DNS server is dead" apart from "DNS traffic is blocked"
if ($Control -and $nameList.Count -gt 0) { $jobs += , @($nameList[0], $Control, 'control') }

$answers = @{}
$mode = 'parallel'
try {
    $pool = [runspacefactory]::CreateRunspacePool(1, [Math]::Min(8, [Math]::Max(1, $jobs.Count)))
    $pool.Open()
    $running = @()
    foreach ($j in $jobs) {
        $ps = [powershell]::Create()
        $ps.RunspacePool = $pool
        [void]$ps.AddScript($query).AddArgument($j[0]).AddArgument($j[1])
        $running += , @($j, $ps, $ps.BeginInvoke())
    }
    foreach ($r in $running) {
        $res = $r[1].EndInvoke($r[2])
        if ($res.Count -gt 0) { $answers[$r[0][0] + '|' + $r[0][1] + '|' + $r[0][2]] = $res[0] }
        $r[1].Dispose()
    }
    $pool.Close()
} catch {
    $mode = 'sequential'
}
# runspaces unavailable or a query gave nothing back: the missing queries one after another
foreach ($j in $jobs) {
    $k = $j[0] + '|' + $j[1] + '|' + $j[2]
    if (-not $answers.ContainsKey($k)) { $answers[$k] = & $query $j[0] $j[1]; if ($mode -eq 'parallel') { $mode = 'mixed' } }
}

$results = @()
$ctlResult = $null   # not $control: PowerShell names are case-insensitive and would wipe -Control
foreach ($j in $jobs) {
    $a = $answers[$j[0] + '|' + $j[1] + '|' + $j[2]]
    if ($j[2] -eq 'control') {
        $ctlResult = [ordered]@{ server = $a.server; name = $a.name; ok = $a.ok; ms = $a.ms; error = $a.error }
    } else {
        $results += [ordered]@{ name = $a.name; server = $a.server; ok = $a.ok; ms = $a.ms; answers = @($a.answers); error = $a.error }
    }
}

[ordered]@{ results = $results; control = $ctlResult; mode = $mode } | ConvertTo-Json -Depth 5 -Compress
