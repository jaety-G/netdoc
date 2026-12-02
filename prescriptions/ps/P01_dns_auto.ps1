# P01 DNS back to automatic (DHCP).
# Manual DNS can live in two places, and both are cleared:
#   1. the adapter (ncpa.cpl / netsh / PowerShell): Tcpip[6]\Parameters\Interfaces\{guid}\NameServer
#   2. one Wi-Fi network (Windows 11 Settings "DNS server assignment"):
#      Tcpip[6]\Parameters\Interfaces\{guid}\<SSID as nibble-swapped hex>\ProfileNameServer
# backup: every value to a file. restore: put them back from that file and reconnect.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [Parameter(Mandatory = $true)][int]$Index,
    [string]$BackupFile = '',
    [string]$Servers = ''
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile
function Get-Ssid {
    foreach ($l in @(& netsh.exe wlan show interfaces)) { if ($l -match '^\s+SSID\s+:\s(.+)$') { return $Matches[1].Trim() } }
    return ''
}
function Ssid-Keys([string]$ssid) {
    # each byte as two hex digits, low nibble first (Windows' per-network key name), as UTF-8 and as UTF-16
    $keys = @()
    foreach ($enc in [System.Text.Encoding]::UTF8, [System.Text.Encoding]::Unicode) {
        $sb = New-Object System.Text.StringBuilder
        foreach ($x in $enc.GetBytes($ssid)) { $h = '{0:X2}' -f $x; [void]$sb.Append($h[1]).Append($h[0]) }
        $keys += $sb.ToString()
    }
    return $keys
}
function Find-ProfileKey([string]$base, [string]$ssid) {
    if (-not $ssid -or -not (Test-Path $base)) { return $null }
    $want = Ssid-Keys $ssid
    foreach ($k in @(Get-ChildItem -Path $base -ErrorAction SilentlyContinue)) {
        if ($want -contains $k.PSChildName.ToUpper()) { return $k.PSPath }
    }
    return $null
}
# The Settings app changes ProfileNameServer through SetInterfaceDnsSettings (iphlpapi, Windows 10 1903+).
# Writing the registry value alone is not picked up, so the same API is used here.
function Set-ProfileDns([Guid]$guid, [string]$servers, [bool]$v6) {
    if (-not ('NetDoc.DnsApi' -as [type])) {
        Add-Type -Namespace NetDoc -Name DnsApi -MemberDefinition @'
[StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
public struct Settings {
    public uint Version;
    public ulong Flags;
    public IntPtr Domain;
    public IntPtr NameServer;
    public IntPtr SearchList;
    public uint RegistrationEnabled;
    public uint RegisterAdapterName;
    public uint EnableLLMNR;
    public uint QueryAdapterName;
    [MarshalAs(UnmanagedType.LPWStr)] public string ProfileNameServer;
}
[DllImport("iphlpapi.dll")]
public static extern uint SetInterfaceDnsSettings(Guid iface, ref Settings settings);
'@
    }
    $st = New-Object NetDoc.DnsApi+Settings
    $st.Version = 1
    $st.Flags = [uint64]0x0200
    if ($v6) { $st.Flags = [uint64]0x0201 }
    $st.ProfileNameServer = $servers
    $rc = [NetDoc.DnsApi]::SetInterfaceDnsSettings($guid, [ref]$st)
    if ($rc -ne 0) { throw "SetInterfaceDnsSettings failed: $rc" }
}
function Get-Val($path, $name) {
    try { return [string](Get-ItemProperty -Path $path -Name $name -ErrorAction Stop).$name } catch { return $null }
}
function Now-Dns { return @((Get-DnsClientServerAddress -InterfaceIndex $Index -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses | Where-Object { $_ }) }
function Reconnect([string]$ssid, [string]$ifname) {
    if (-not $ssid) { return }
    & netsh.exe wlan disconnect "interface=$ifname" | Out-Null
    Start-Sleep -Seconds 2
    & netsh.exe wlan connect "name=$ssid" "interface=$ifname" | Out-Null
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Seconds 1
        if ((Get-NetAdapter -InterfaceIndex $Index).Status -eq 'Up' -and (Now-Dns).Count -gt 0) { break }
    }
}

try {
    $a = Get-NetAdapter -InterfaceIndex $Index
    $ssid = Get-Ssid
    $places = @()
    foreach ($stack in 'Tcpip', 'Tcpip6') {
        $base = "HKLM:\SYSTEM\CurrentControlSet\Services\$stack\Parameters\Interfaces\$($a.InterfaceGuid)"
        $places += [ordered]@{ stack = $stack; path = $base; name = 'NameServer' }
        # Settings app, network in use: ProfileNameServer right on the interface key (build 26300)
        $places += [ordered]@{ stack = $stack; path = $base; name = 'ProfileNameServer' }
        $pk = Find-ProfileKey $base $ssid
        if ($pk) { $places += [ordered]@{ stack = $stack; path = $pk; name = 'ProfileNameServer' } }
    }
    switch ($Action) {
        'backup' {
            $saved = @()
            foreach ($p in $places) {
                $v = Get-Val $p.path $p.name
                $saved += [ordered]@{ stack = $p.stack; path = [string]$p.path; name = $p.name; exists = ($null -ne $v); value = [string]$v }
            }
            $f = New-BackupFile 'P01' ([ordered]@{ adapter = $a.Name; index = $Index; ssid = $ssid; values = $saved; servers = @(Now-Dns) })
            $manual = @($saved | Where-Object { $_.value.Trim() } | ForEach-Object { "$($_.stack) $($_.name)" })
            Done $true ([ordered]@{ backup_file = $f; servers = @(Now-Dns); ssid = $ssid; manual_places = $manual }) ''
        }
        'apply' {
            $before = @(Now-Dns)
            $profileCleared = $false
            $cleared = @()
            $apiErr = ''

            foreach ($p in $places) {
                $v = Get-Val $p.path $p.name
                if ($p.name -eq 'ProfileNameServer' -and $v -and $v.Trim()) {
                    $isIface = ([string]$p.path).TrimEnd('\') -like "*$($a.InterfaceGuid)"
                    $how = 'registry'
                    if ($isIface) {
                        try { Set-ProfileDns ([Guid]$a.InterfaceGuid) '' ($p.stack -eq 'Tcpip6'); $how = 'api' } catch { $apiErr = $_.Exception.Message }
                    }
                    # empty string = "Automatic" (what the Settings app itself leaves behind)
                    $nv = Get-Val $p.path $p.name
                    if ($nv -and $nv.Trim()) { Set-ItemProperty -Path $p.path -Name $p.name -Value '' }
                    $cleared += "$($p.stack) $($p.name) via $how"
                    $profileCleared = $true
                }
            }
            Set-DnsClientServerAddress -InterfaceIndex $Index -ResetServerAddresses
            Clear-DnsClientCache
            $now = @(Now-Dns)
            # a per-network setting is applied when Wi-Fi connects: reconnect if the old servers are still in use
            $still = @($now | Where-Object { $before -contains $_ })
            $reconnected = $false
            if ($profileCleared -or ($now.Count -gt 0 -and $still.Count -eq $now.Count)) {
                Reconnect $ssid $a.Name
                Clear-DnsClientCache
                $reconnected = $true
                $now = @(Now-Dns)
            }
            Done $true ([ordered]@{ servers_before = $before; servers_now = $now; profile_cleared = $profileCleared; cleared = $cleared;
                                     api_error = $apiErr; reconnected = $reconnected }) ''
        }
        'restore' {
            if ($BackupFile) {
                $bk = Read-BackupFile $BackupFile
                $profileBack = $false
                $allowedPath = '^(Microsoft\.PowerShell\.Core\\Registry::HKEY_LOCAL_MACHINE|HKLM:)\\SYSTEM\\CurrentControlSet\\Services\\Tcpip6?\\Parameters\\Interfaces\\\{[0-9A-Fa-f-]+\}(\\[0-9A-Fa-f]+)?$'
                foreach ($v in @($bk.values)) {
                    if ($v.name -eq 'NameServer') { continue }
                    if (-not $v.exists) { continue }
                    if ($v.name -ne 'ProfileNameServer' -or $v.stack -notin 'Tcpip', 'Tcpip6') { continue }
                    if ([string]$v.path -notmatch $allowedPath) { throw "disallowed registry path in backup: $($v.path)" }
                    $isIface = ([string]$v.path).TrimEnd('\') -like "*$($a.InterfaceGuid)"
                    if ($isIface -and ([string]$v.value).Trim()) {
                        try { Set-ProfileDns ([Guid]$a.InterfaceGuid) ([string]$v.value) ($v.stack -eq 'Tcpip6') } catch { }
                    }
                    Set-ItemProperty -Path $v.path -Name $v.name -Value ([string]$v.value)
                    $profileBack = $true
                }
                $static = @(@($bk.values) | Where-Object { $_.name -eq 'NameServer' } | ForEach-Object { [string]$_.value })
                $list = @(($static -join ',') -split '[,\s]+' | Where-Object { $_ })
                if ($list.Count -gt 0) { Set-DnsClientServerAddress -InterfaceIndex $Index -ServerAddresses $list }
                if ($profileBack) { Reconnect ([string]$bk.ssid) $a.Name }
                Clear-DnsClientCache
                Done $true ([ordered]@{ servers_now = @(Now-Dns) }) ''
            }
            $list = @($Servers -split ',' | Where-Object { $_ })
            if ($list.Count -eq 0) { throw 'no backup to restore' }
            Set-DnsClientServerAddress -InterfaceIndex $Index -ServerAddresses $list
            Clear-DnsClientCache
            Done $true ([ordered]@{ servers_now = $list }) ''
        }
    }
} catch { Done $false $null $_.Exception.Message }
