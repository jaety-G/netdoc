# P06 Connect to a saved Wi-Fi that is in range and turn its auto-connect back on. Nothing to back up.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [Parameter(Mandatory = $true)][string]$Name,
    [string]$WifiProfile = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

try {
    if ($Action -ne 'apply') { Done $true $null '' }
    # 'netsh wlan show profiles': every "    <label> : <name>" line is a saved profile (any Windows language)
    $profiles = @()
    foreach ($l in @(& netsh.exe wlan show profiles "interface=$Name")) {
        if ($l -match '^\s{2,}\S.*?\s:\s(.+)$') { $profiles += $Matches[1].Trim() }
    }
    $inRange = @()
    foreach ($l in @(& netsh.exe wlan show networks "interface=$Name")) {
        if ($l -match '^SSID \d+\s+:\s(.*)$') { $inRange += $Matches[1].Trim() }
    }
    $pick = $WifiProfile
    if (-not $pick) { $pick = @($profiles | Where-Object { $inRange -contains $_ } | Select-Object -First 1)[0] }
    if (-not $pick -and $profiles.Count -gt 0) { $pick = $profiles[0] }
    if (-not $pick) { throw 'no saved Wi-Fi profile' }
    & netsh.exe wlan set profileparameter "name=$pick" connectionmode=auto | Out-Null
    & netsh.exe wlan disconnect "interface=$Name" | Out-Null
    Start-Sleep -Seconds 2
    & netsh.exe wlan connect "name=$pick" "interface=$Name" | Out-Null
    Done $true ([ordered]@{ profile = $pick; saved = $profiles.Count; in_range = $inRange.Count; connect_rc = $LASTEXITCODE }) ''
} catch { Done $false $null $_.Exception.Message }
