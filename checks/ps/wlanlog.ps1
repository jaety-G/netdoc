# NetDoc read-only: Wi-Fi connect/disconnect/fail events and power (sleep/resume/shutdown) events.
# Classification (normal vs abnormal disconnect) is done in Python (checks/c09_drops.py).
param([int]$Days = 3)
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$start = (Get-Date).AddDays(-$Days)
$out = [ordered]@{ days = $Days; since = $start.ToString('o'); wlan = @(); power = @(); errors = @(); ms = [ordered]@{} }
$sw = [System.Diagnostics.Stopwatch]::StartNew()

# Time filter via XPath timediff (milliseconds). The hashtable StartTime filter fails on PCs with a
# custom Korean short-date format ("26-11-02(Mon) PM 1:31:52 is not a valid DateTime").
$ms = [int64]$Days * 86400000
function Get-Events([string]$log, [int[]]$ids, [string[]]$providers = @()) {
    $idq = ($ids | ForEach-Object { "EventID=$_" }) -join ' or '
    $pq = ''
    if ($providers.Count -gt 0) { $pq = 'Provider[' + (($providers | ForEach-Object { "@Name='$_'" }) -join ' or ') + '] and ' }
    $xp = "*[System[$pq($idq) and TimeCreated[timediff(@SystemTime) <= $ms]]]"
    try { return Get-WinEvent -LogName $log -FilterXPath $xp -ErrorAction Stop }
    catch {
        if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*') { return }
        throw
    }
}

# 8001 connected, 8002 connection failed, 8003 disconnected
try {
    $ev = @(Get-Events 'Microsoft-Windows-WLAN-AutoConfig/Operational' @(8001, 8002, 8003))
    $ev = @($ev | Sort-Object TimeCreated | Select-Object -Last 500)
    $out.ms.wlan_query = [int]$sw.ElapsedMilliseconds
    $out.wlan = @($ev | ForEach-Object {
        $e = $_
        $d = @{}
        try { foreach ($n in ([xml]$e.ToXml()).Event.EventData.Data) { $d[[string]$n.Name] = [string]$n.'#text' } } catch {}
        $reason = $d['Reason']
        if (-not $reason) { $reason = $d['FailureReason'] }
        if (-not $reason -and $e.Id -ne 8001 -and $e.Message) {
            $reason = ($e.Message -split "`n" | Where-Object { $_.Trim() } | Select-Object -Last 1).Trim()
        }
        [ordered]@{
            t       = $e.TimeCreated.ToString('o')
            id      = [int]$e.Id
            ssid    = [string]$d['SSID']
            profile = [string]$d['ProfileName']
            reason  = [string]$reason
            code    = [string]$d['ReasonCode']
            mode    = [string]$d['ConnectionMode']
        }
    })
} catch { $out.errors += "wlan: $($_.Exception.Message)" }
$out.ms.wlan_total = [int]$sw.ElapsedMilliseconds

# Power / boot events from the System log
try {
    # only the providers classified below: event IDs like 1/12/13 are shared by many System-log providers
    $prov = @('Microsoft-Windows-Kernel-Power', 'Microsoft-Windows-Power-Troubleshooter', 'Microsoft-Windows-Kernel-General', 'EventLog', 'User32')
    $sys = @(Get-Events 'System' @(1, 12, 13, 42, 107, 506, 507, 1074, 6005, 6006) $prov)
    $items = @()
    foreach ($e in ($sys | Sort-Object TimeCreated)) {
        $p = $e.ProviderName; $k = ''
        switch ($e.Id) {
            42   { if ($p -like '*Kernel-Power') { $k = 'sleep' } }
            506  { if ($p -like '*Kernel-Power') { $k = 'sleep' } }
            507  { if ($p -like '*Kernel-Power') { $k = 'resume' } }
            107  { if ($p -like '*Kernel-Power') { $k = 'resume' } }
            1    { if ($p -like '*Power-Troubleshooter') { $k = 'resume' } }
            12   { if ($p -like '*Kernel-General') { $k = 'boot' } }
            13   { if ($p -like '*Kernel-General') { $k = 'shutdown' } }
            6005 { if ($p -eq 'EventLog') { $k = 'boot' } }
            6006 { if ($p -eq 'EventLog') { $k = 'shutdown' } }
            1074 { if ($p -eq 'User32') { $k = 'shutdown' } }
        }
        if ($k) { $items += [ordered]@{ t = $e.TimeCreated.ToString('o'); kind = $k; id = [int]$e.Id } }
        if ($items.Count -ge 2000) { break }
    }
    $out.power = $items
} catch { $out.errors += "power: $($_.Exception.Message)" }
$out.ms.total = [int]$sw.ElapsedMilliseconds

$out | ConvertTo-Json -Depth 5 -Compress
