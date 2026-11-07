# P24 Move to a better access point (BSSID) of the same Wi-Fi, using the saved profile.
#   backup   remember the current access point and profile (returned as data, no file: nothing on disk changes)
#   apply    fresh scan, check the target is still heard, connect to it, wait until connected (up to 20 s)
#   restore  connect back to the original access point; nothing to do if already there
# The connection drops for a few seconds while moving.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [string]$Bssid = '',
    [string]$WifiProfile = '',
    [string]$Guid = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

function Wait-Bssid($h, $ig, [string]$target, [int]$limitMs) {
    $spent = 0
    while ($spent -lt $limitMs) {
        Start-Sleep -Milliseconds 500; $spent += 500
        $now = [NetDoc.Wlan]::Current($h, $ig)
        if ($now -and $now.State -eq 1 -and ((-not $target) -or $now.Bssid -eq $target)) { return @($now, $spent) }
    }
    return @([NetDoc.Wlan]::Current($h, $ig), $spent)
}

try {
    . (Join-Path $PSScriptRoot '..\..\checks\ps\wlan_api.ps1')
    $h = [NetDoc.Wlan]::Open()
    $iface = Select-WlanInterface $h $Guid
    $ig = $iface.Guid
    $cur = [NetDoc.Wlan]::Current($h, $ig)
    $target = $Bssid.ToLower().Replace('-', ':')

    if ($Action -eq 'backup') {
        if (-not $cur) { throw 'not connected to Wi-Fi' }
        Done $true ([ordered]@{ guid = $ig.ToString(); profile = $cur.Profile; ssid = $cur.Ssid; bssid = $cur.Bssid;
                                quality = $cur.Quality }) ''
    }
    if (-not $target -or -not $WifiProfile) { throw 'Bssid and WifiProfile are required' }
    $from = ''
    if ($cur) { $from = $cur.Bssid }

    if ($Action -eq 'restore') {
        if ($cur -and $cur.State -eq 1 -and $from -eq $target) {
            Done $true ([ordered]@{ already = $true; bssid = $from }) ''
        }
        [NetDoc.Wlan]::Connect($h, $ig, $WifiProfile, $target)
        $w = Wait-Bssid $h $ig $target 20000
        if (-not ($w[0] -and $w[0].Bssid -eq $target)) {
            # the original access point is gone: let Windows pick any access point of the profile
            [NetDoc.Wlan]::Connect($h, $ig, $WifiProfile, '')
            $w = Wait-Bssid $h $ig '' 20000
        }
        $now = $w[0]
        $nb = ''; if ($now) { $nb = $now.Bssid }
        Done ([bool]($now -and $now.State -eq 1)) ([ordered]@{ bssid = $nb; reached = ($nb -eq $target); waited_ms = $w[1] }) ''
    }

    # apply: the list C02 used may be a minute old, so look again before moving
    $seen = $null
    try {
        [NetDoc.Wlan]::Scan($h, $ig); Start-Sleep -Milliseconds 4000
        $seen = @([NetDoc.Wlan]::BssList($h, $ig) | Where-Object { $_.Bssid -eq $target }) | Select-Object -First 1
    } catch { $seen = $null }
    if (-not $seen) { Done $false ([ordered]@{ from = $from; to = $target; heard = $false }) 'target access point not heard any more' }
    [NetDoc.Wlan]::Connect($h, $ig, $WifiProfile, $target)
    $w = Wait-Bssid $h $ig $target 20000
    $now = $w[0]
    $nb = ''; $q = $null
    if ($now) { $nb = $now.Bssid; $q = $now.Quality }
    $reached = [bool]($now -and $now.State -eq 1 -and $nb -eq $target)
    $data = [ordered]@{ from = $from; to = $target; now = $nb; reached = $reached; quality_seen = $seen.Quality;
                        quality_now = $q; waited_ms = $w[1]; profile = $WifiProfile }
    [NetDoc.Wlan]::Close($h)
    if ($reached) { Done $true $data '' }
    Done $false $data 'did not end up on the target access point'
} catch { Done $false $null $_.Exception.Message }
