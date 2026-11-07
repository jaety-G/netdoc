# Probe for P24 on a PC with only one access point: ask WlanConnect to join the access point we are on now,
# by BSSID, through the real P24 script. Checks that Windows accepts the BSSID request (a wrong struct fails at once).
# The Wi-Fi may drop for a few seconds.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\..\checks\ps\wlan_api.ps1')
$h = [NetDoc.Wlan]::Open()
$ig = (Select-WlanInterface $h '').Guid
$c = [NetDoc.Wlan]::Current($h, $ig)
[NetDoc.Wlan]::Close($h)
if (-not $c) { Write-Output '{"ok":false,"error":"not connected to Wi-Fi"}'; exit 0 }
& (Join-Path $PSScriptRoot '..\..\prescriptions\ps\P24_bssid_switch.ps1') -Action apply -Bssid $c.Bssid -WifiProfile $c.Profile -Guid $ig.ToString()
