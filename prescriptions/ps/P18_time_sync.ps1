# P18 Fix the PC clock: turn on Windows Time, set the time from an HTTP Date header
# (works even when HTTPS fails because of the wrong clock), then resync. Nothing to back up.
param([Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

try {
    if ($Action -ne 'apply') { Done $true $null '' }
    Set-Service -Name W32Time -StartupType Automatic -ErrorAction SilentlyContinue
    Start-Service -Name W32Time -ErrorAction SilentlyContinue
    Set-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\Parameters' -Name Type -Value 'NTP' -ErrorAction SilentlyContinue
    $skew = $null; $set = $false
    $r = Invoke-WebRequest -Uri 'http://www.msftconnecttest.com/connecttest.txt' -UseBasicParsing -TimeoutSec 6 -MaximumRedirection 0 -ErrorAction SilentlyContinue
    if ($r -and $r.Headers['Date']) {
        $server = [DateTime]::ParseExact([string]$r.Headers['Date'], 'r', [System.Globalization.CultureInfo]::InvariantCulture)
        $skew = [int]((Get-Date).ToUniversalTime() - $server).TotalSeconds
        if ([Math]::Abs($skew) -gt 60) { Set-Date -Date $server.ToLocalTime() | Out-Null; $set = $true }
    }
    & w32tm.exe /resync /force 2>&1 | Out-Null
    Done $true ([ordered]@{ skew_before = $skew; set_from_http = $set }) ''
} catch { Done $false $null $_.Exception.Message }
