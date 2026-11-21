# NetDoc read-only: access points (BSSIDs) this PC can hear, and the one it is connected to.
# C02 uses this to find a better access point of the same Wi-Fi name (prescription P24).
# Ies=1 also returns each access point's raw information elements (base64) so NetDoc can read the
# AP name some access points announce (Cisco, Aruba) or the WPS device name of home routers.
# Scan=1 asks for a fresh scan first (about 4 s). The basic check uses the cached list (Scan=0) because
# a scan while connected briefly leaves the channel and would disturb the ping checks running at the same time.
param([int]$Scan = 0, [string]$Guid = '', [int]$Ies = 0)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$out = [ordered]@{ ok = $false; scanned = $false; iface = $null; current = $null; bss = @(); profiles = @(); errors = @(); ms = 0 }
$sw = [System.Diagnostics.Stopwatch]::StartNew()
try {
    . (Join-Path $PSScriptRoot 'wlan_api.ps1')
    $h = [NetDoc.Wlan]::Open()
    $iface = Select-WlanInterface $h $Guid
    $out.iface = [ordered]@{ guid = $iface.Guid.ToString(); desc = $iface.Desc; state = $iface.State }
    if ($Scan -eq 1) {
        try { [NetDoc.Wlan]::Scan($h, $iface.Guid); Start-Sleep -Milliseconds 4000; $out.scanned = $true }
        catch { $out.errors += "scan: $($_.Exception.Message)" }
    }
    $c = [NetDoc.Wlan]::Current($h, $iface.Guid)
    if ($c) {
        $out.current = [ordered]@{ ssid = $c.Ssid; bssid = $c.Bssid; profile = $c.Profile; quality = $c.Quality;
                                   phy = $c.Phy; rx_kbps = $c.RxKbps; tx_kbps = $c.TxKbps; state = $c.State }
    }
    $out.bss = @([NetDoc.Wlan]::BssList($h, $iface.Guid, ($Ies -eq 1)) | ForEach-Object {
        $e = [ordered]@{ ssid = $_.Ssid; bssid = $_.Bssid; rssi = $_.Rssi; quality = $_.Quality; freq_khz = $_.FreqKhz;
                         phy = $_.Phy; type = $_.BssType }
        if ($_.Ies) { $e.ies = $_.Ies }
        $e
    })
    try { $out.profiles = @([NetDoc.Wlan]::Profiles($h, $iface.Guid)) } catch { $out.errors += "profiles: $($_.Exception.Message)" }
    [NetDoc.Wlan]::Close($h)
    $out.ok = $true
} catch { $out.errors += "bss: $($_.Exception.Message)" }
$out.ms = [int]$sw.ElapsedMilliseconds
$out | ConvertTo-Json -Depth 5 -Compress
