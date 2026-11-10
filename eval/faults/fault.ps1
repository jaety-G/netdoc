# NetDoc real fault injector for the validation experiment (design doc 9-1).
#   fault.ps1 -Id F01 -Do make     break it (saves the original state first)
#   fault.ps1 -Id F01 -Do undo     put it back exactly as it was
#   fault.ps1 -Do status           list faults that are currently made
# Run as administrator. Keep this file ASCII-only.
param(
    [ValidateSet('F01', 'F02', 'F03', 'F04', 'F05', 'F06', 'F07', 'F08', 'F09', 'F10', 'F11', 'F12', 'F13', 'F14', 'F15', 'F16', 'F18', 'F19', 'F20', 'F21', 'F22', 'F23', 'F24', 'F25', 'F26', 'F27', 'F28')][string]$Id = 'F10',
    [Parameter(Mandatory = $true)][ValidateSet('make', 'undo', 'status', 'heal')][string]$Do,
    [string]$WifiProfile = ''
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$state = Join-Path $PSScriptRoot 'state'
New-Item -ItemType Directory -Force -Path $state | Out-Null
$stateFile = Join-Path $state "$Id.json"

function Save-State($obj) { $obj | ConvertTo-Json -Depth 6 | Set-Content -Path $stateFile -Encoding UTF8 }
function Load-State {
    if (-not (Test-Path $stateFile)) { throw "$Id is not made (no saved state). Nothing to undo." }
    return Get-Content -Path $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
}
function Done-State { Remove-Item -Path $stateFile -Force -ErrorAction SilentlyContinue }
function Get-Wifi {
    $a = Get-NetAdapter | Where-Object { ([string]$_.PhysicalMediaType -match '802\.11') -or ($_.InterfaceDescription -match 'Wi-?Fi|Wireless|WLAN|802\.11') } |
        Sort-Object @{ Expression = { if ($_.Status -eq 'Up') { 0 } else { 1 } } } | Select-Object -First 1
    if (-not $a) { throw 'Wi-Fi adapter not found' }
    return $a
}
function Get-StaticDns($a) {
    $reg = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$($a.InterfaceGuid)"
    return @(([string](Get-ItemProperty -Path $reg -ErrorAction SilentlyContinue).NameServer) -split '[,\s]+' | Where-Object { $_ })
}
function Refresh-WinInet {
    if (-not ('NetDocF.WinInet' -as [type])) {
        Add-Type -Namespace NetDocF -Name WinInet -MemberDefinition '[DllImport("wininet.dll", SetLastError = true)] public static extern bool InternetSetOption(IntPtr h, int opt, IntPtr buf, int len);'
    }
    [NetDocF.WinInet]::InternetSetOption([IntPtr]::Zero, 39, [IntPtr]::Zero, 0) | Out-Null
    [NetDocF.WinInet]::InternetSetOption([IntPtr]::Zero, 37, [IntPtr]::Zero, 0) | Out-Null
}
function Renew($a) {
    $cfg = Get-CimInstance Win32_NetworkAdapterConfiguration -Filter "InterfaceIndex=$($a.ifIndex)"
    if ($cfg) { Invoke-CimMethod -InputObject $cfg -MethodName RenewDHCPLease | Out-Null }
}

$inet = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
$hosts = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'
$pwSub = '19cbb8fa-5279-450e-9fac-8a3d5fedd0c1'
$pwSet = '12bbebe6-58d6-4636-95bb-3217ef867c1a'
$fwName = 'NetDoc F06 test block'
$whKey = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Internet Settings\Connections'
function Set-WifiRadio([string]$state) {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    function Await($op, [type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(10000) | Out-Null; return $task.Result }
    [Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
    Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus]) | Out-Null
    $radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
    $wifi = $radios | Where-Object { [string]$_.Kind -eq 'WiFi' } | Select-Object -First 1
    if (-not $wifi) { throw 'Wi-Fi radio not found' }
    $r = Await ($wifi.SetStateAsync([Windows.Devices.Radios.RadioState]::$state)) ([Windows.Devices.Radios.RadioAccessStatus])
    if ([string]$r -ne 'Allowed') { throw "radio change refused: $r" }
}
# Same API the Settings app uses for 'DNS server assignment: Manual'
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
function Get-WifiPnp {
    return Get-PnpDevice -Class Net -PresentOnly | Where-Object { $_.FriendlyName -match 'Wi-?Fi|Wireless|WLAN|802\.11' -and $_.FriendlyName -notmatch 'Virtual|Direct' } | Select-Object -First 1
}

if ($Do -eq 'status') {
    $made = @(Get-ChildItem -Path $state -Filter 'F*.json' -ErrorAction SilentlyContinue | ForEach-Object { $_.BaseName })
    if ($made.Count -eq 0) { Write-Output 'No faults are made. The PC is in its normal state.' }
    else { Write-Output ("Made (run undo): " + ($made -join ', ')) }
    exit 0
}
if ($Do -eq 'heal') {
    # Last-resort repair used by the eval harness when the network did not come back after undo.
    foreach ($n in @('Dhcp', 'Wcmsvc', 'WlanSvc', 'Dnscache', 'NlaSvc')) {
        $sv = Get-Service -Name $n -ErrorAction SilentlyContinue
        if (-not $sv) { continue }
        if ([string]$sv.StartType -eq 'Disabled') { Set-Service -Name $n -StartupType Automatic }
        if ($sv.Status -ne 'Running') { Start-Service -Name $n -ErrorAction SilentlyContinue }
    }
    $d = Get-WifiPnp
    if ($d -and [string]$d.Status -ne 'OK') { Enable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false -ErrorAction SilentlyContinue }
    try { $a = Get-Wifi; Enable-NetAdapter -Name $a.Name -Confirm:$false -ErrorAction SilentlyContinue
          Enable-NetAdapterBinding -Name $a.Name -ComponentID ms_tcpip -ErrorAction SilentlyContinue } catch { }
    try { Set-WifiRadio 'On' } catch { }
    if ($WifiProfile) {
        Start-Sleep -Seconds 3
        & netsh.exe wlan set profileparameter "name=$WifiProfile" connectionmode=auto | Out-Null
        try { $a = Get-Wifi; & netsh.exe wlan connect "name=$WifiProfile" "interface=$($a.Name)" | Out-Null } catch { }
        Start-Sleep -Seconds 8
        # still not connected (driver stuck, e.g. after the PC slept): restart the adapter and connect once more
        try {
            $a = Get-Wifi
            if ((Get-NetAdapter -Name $a.Name).Status -ne 'Up') {
                Restart-NetAdapter -Name $a.Name -Confirm:$false
                Start-Sleep -Seconds 6
                & netsh.exe wlan connect "name=$WifiProfile" "interface=$($a.Name)" | Out-Null
            }
        } catch { }
    }
    Write-Output 'heal done.'
    exit 0
}
if ($Do -eq 'make' -and (Test-Path $stateFile)) { throw "$Id is already made. Run undo first." }

switch ($Id) {
    'F01' {  # DNS -> 1.2.3.4
        $a = Get-Wifi
        if ($Do -eq 'make') {
            Save-State @{ index = $a.ifIndex; static = @(Get-StaticDns $a) }
            Set-DnsClientServerAddress -InterfaceIndex $a.ifIndex -ServerAddresses '1.2.3.4'
        } else {
            $s = Load-State
            if (@($s.static).Count -gt 0) { Set-DnsClientServerAddress -InterfaceIndex $s.index -ServerAddresses @($s.static) }
            else { Set-DnsClientServerAddress -InterfaceIndex $s.index -ResetServerAddresses }
            Done-State
        }
        Clear-DnsClientCache
    }
    'F02' {  # manual IP with a wrong gateway
        $a = Get-Wifi
        if ($Do -eq 'make') {
            $ip = Get-NetIPAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '169.254.*' } | Select-Object -First 1
            $gw = (Get-NetRoute -InterfaceIndex $a.ifIndex -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric | Select-Object -First 1).NextHop
            if (-not $ip -or -not $gw) { throw 'Connect to Wi-Fi first (need a working IP and gateway).' }
            $dns = @((Get-DnsClientServerAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4).ServerAddresses)
            $oct = $gw.Split('.'); $last = [int]$oct[3]
            $wrong = "$($oct[0]).$($oct[1]).$($oct[2]).$(if ($last -eq 254) { 253 } else { 254 })"
            Save-State @{ index = $a.ifIndex; static = @(Get-StaticDns $a); wrong_gw = $wrong }
            Set-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -Dhcp Disabled
            Remove-NetRoute -InterfaceIndex $a.ifIndex -DestinationPrefix '0.0.0.0/0' -Confirm:$false -ErrorAction SilentlyContinue
            Remove-NetIPAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -Confirm:$false -ErrorAction SilentlyContinue
            New-NetIPAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -IPAddress $ip.IPAddress -PrefixLength $ip.PrefixLength -DefaultGateway $wrong | Out-Null
            if ($dns.Count -gt 0) { Set-DnsClientServerAddress -InterfaceIndex $a.ifIndex -ServerAddresses $dns }
            Write-Output "Manual IP $($ip.IPAddress)/$($ip.PrefixLength), wrong gateway $wrong"
        } else {
            $s = Load-State
            Remove-NetRoute -InterfaceIndex $s.index -DestinationPrefix '0.0.0.0/0' -Confirm:$false -ErrorAction SilentlyContinue
            Get-NetIPAddress -InterfaceIndex $s.index -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.PrefixOrigin -eq 'Manual' } |
                Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
            Set-NetIPInterface -InterfaceIndex $s.index -AddressFamily IPv4 -Dhcp Enabled
            if (@($s.static).Count -gt 0) { Set-DnsClientServerAddress -InterfaceIndex $s.index -ServerAddresses @($s.static) }
            else { Set-DnsClientServerAddress -InterfaceIndex $s.index -ResetServerAddresses }
            Renew (Get-NetAdapter -InterfaceIndex $s.index)
            Done-State
        }
    }
    'F03' {  # proxy that does not exist
        $conn = "$inet\Connections"
        if ($Do -eq 'make') {
            $is = Get-ItemProperty -Path $inet
            $blob = $null
            try { $blob = (Get-ItemProperty -Path $conn -Name DefaultConnectionSettings -ErrorAction Stop).DefaultConnectionSettings } catch {}
            Save-State @{ enable = [int]$is.ProxyEnable; server = [string]$is.ProxyServer; override = [string]$is.ProxyOverride
                          blob = $(if ($blob) { [Convert]::ToBase64String($blob) } else { '' }) }
            $srv = '10.255.255.1:8080'
            Set-ItemProperty -Path $inet -Name ProxyEnable -Value 1 -Type DWord
            Set-ItemProperty -Path $inet -Name ProxyServer -Value $srv -Type String
            $enc = [System.Text.Encoding]::ASCII
            $b = New-Object System.Collections.Generic.List[byte]
            $b.AddRange([byte[]](0x46, 0, 0, 0))
            $cnt = 1; if ($blob -and $blob.Length -gt 8) { $cnt = ([int]$blob[4] + 1) % 256 }
            $b.AddRange([byte[]]($cnt, 0, 0, 0))
            $b.AddRange([byte[]](0x03, 0, 0, 0))                     # DIRECT | PROXY
            $b.AddRange([BitConverter]::GetBytes([int]$srv.Length)); $b.AddRange($enc.GetBytes($srv))
            $byp = '<local>'
            $b.AddRange([BitConverter]::GetBytes([int]$byp.Length)); $b.AddRange($enc.GetBytes($byp))
            $b.AddRange([BitConverter]::GetBytes([int]0))            # no PAC
            $b.AddRange([byte[]](New-Object byte[] 32))
            Set-ItemProperty -Path $conn -Name DefaultConnectionSettings -Value $b.ToArray() -Type Binary
        } else {
            $s = Load-State
            Set-ItemProperty -Path $inet -Name ProxyEnable -Value ([int]$s.enable) -Type DWord
            if ($s.server) { Set-ItemProperty -Path $inet -Name ProxyServer -Value $s.server -Type String }
            else { Remove-ItemProperty -Path $inet -Name ProxyServer -ErrorAction SilentlyContinue }
            if ($s.blob) { Set-ItemProperty -Path $conn -Name DefaultConnectionSettings -Value ([Convert]::FromBase64String($s.blob)) -Type Binary }
            Done-State
        }
        Refresh-WinInet
    }
    'F04' {  # hosts pins naver.com to 0.0.0.0
        $bak = Join-Path $state 'F04_hosts.bak'
        if ($Do -eq 'make') {
            Copy-Item -Path $hosts -Destination $bak -Force
            Save-State @{ backup = $bak }
            $add = "`r`n# NetDoc-F04 test fault`r`n0.0.0.0 naver.com`r`n0.0.0.0 www.naver.com`r`n"
            [System.IO.File]::AppendAllText($hosts, $add, [System.Text.Encoding]::ASCII)
            Write-Output 'If Windows Security warns about the hosts file, allow it for this test or skip F04.'
        } else {
            $s = Load-State
            Copy-Item -Path $s.backup -Destination $hosts -Force
            Remove-Item -Path $s.backup -Force -ErrorAction SilentlyContinue
            Done-State
        }
        Clear-DnsClientCache
    }
    'F05' {  # Wi-Fi adapter disabled
        $a = Get-Wifi
        if ($Do -eq 'make') { Save-State @{ name = $a.Name }; Disable-NetAdapter -Name $a.Name -Confirm:$false }
        else { $s = Load-State; Enable-NetAdapter -Name $s.name -Confirm:$false; Done-State }
    }
    'F06' {  # firewall blocks browsers going out
        if ($Do -eq 'make') {
            $progs = @(
                "${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe",
                "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
                "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
                "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
                "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
            ) | Where-Object { Test-Path $_ }
            if (@($progs).Count -eq 0) { throw 'No Edge/Chrome found' }
            Save-State @{ rule = $fwName; programs = @($progs) }
            foreach ($p in $progs) {
                New-NetFirewallRule -DisplayName $fwName -Direction Outbound -Program $p -Action Block -Profile Any | Out-Null
            }
            Write-Output ("Blocked: " + ($progs -join ', '))
        } else {
            Load-State | Out-Null
            Remove-NetFirewallRule -DisplayName $fwName -ErrorAction SilentlyContinue
            Done-State
        }
    }
    'F07' {  # prefer 2.4GHz (then turn on Bluetooth and move away from the router)
        $a = Get-Wifi
        $p = Get-NetAdapterAdvancedProperty -Name $a.Name -RegistryKeyword 'RoamingPreferredBandType'
        if ($Do -eq 'make') {
            Save-State @{ name = $a.Name; value = [string]$p.RegistryValue }
            $names = @($p.ValidDisplayValues); $vals = @($p.ValidRegistryValues); $pick = $null
            for ($i = 0; $i -lt $names.Count; $i++) { if ($names[$i] -match '2\.4') { $pick = $vals[$i]; break } }
            if ($pick -eq $null) { throw "no 2.4GHz option in: $($names -join ' | ')" }
            Set-NetAdapterAdvancedProperty -Name $a.Name -RegistryKeyword 'RoamingPreferredBandType' -RegistryValue $pick
            Write-Output 'Now: turn Bluetooth on, play audio on a Bluetooth device, and move away from the router.'
        } else {
            $s = Load-State
            Set-NetAdapterAdvancedProperty -Name $s.name -RegistryKeyword 'RoamingPreferredBandType' -RegistryValue $s.value
            Done-State
        }
    }
    'F08' {  # Wi-Fi power saving: maximum
        if ($Do -eq 'make') {
            $q = & powercfg.exe /query SCHEME_CURRENT $pwSub $pwSet
            $hex = @($q | ForEach-Object { if ($_ -match '0x([0-9a-fA-F]{8})\s*$') { [Convert]::ToInt32($Matches[1], 16) } })
            Save-State @{ ac = $hex[$hex.Count - 2]; dc = $hex[$hex.Count - 1] }
            & powercfg.exe /setacvalueindex SCHEME_CURRENT $pwSub $pwSet 3 | Out-Null
            & powercfg.exe /setdcvalueindex SCHEME_CURRENT $pwSub $pwSet 3 | Out-Null
        } else {
            $s = Load-State
            & powercfg.exe /setacvalueindex SCHEME_CURRENT $pwSub $pwSet ([int]$s.ac) | Out-Null
            & powercfg.exe /setdcvalueindex SCHEME_CURRENT $pwSub $pwSet ([int]$s.dc) | Out-Null
            Done-State
        }
        & powercfg.exe /setactive SCHEME_CURRENT | Out-Null
    }
    'F11' {  # airplane mode / Wi-Fi switched off
        if ($Do -eq 'make') { Save-State @{ radio = 'Off' }; Set-WifiRadio 'Off' }
        else { Load-State | Out-Null; Set-WifiRadio 'On'; Done-State }
    }
    'F12' {  # WLAN AutoConfig service disabled and stopped
        if ($Do -eq 'make') {
            $sv = Get-Service WlanSvc
            Save-State @{ start = [string]$sv.StartType }
            Set-Service -Name WlanSvc -StartupType Disabled
            Stop-Service -Name WlanSvc -Force
        } else {
            $s = Load-State
            Set-Service -Name WlanSvc -StartupType $s.start
            Start-Service -Name WlanSvc
            Done-State
        }
    }
    'F13' {  # DHCP Client service disabled and stopped (the current address stays for now)
        # On some Windows builds a protected service (WinHttpAutoProxySvc) depends on Dhcp, so Dhcp
        # cannot be stopped at all. Then the fault cannot be made on this PC: report SKIP (exit 3).
        # Stop-Service -Force is NOT used: it also stops WlanSvc and leaves the PC offline.
        $deps = @('WlanSvc', 'Dhcp', 'Dnscache', 'NlaSvc', 'Wcmsvc', 'WinHttpAutoProxySvc')
        if ($Do -eq 'make') {
            $sv = Get-Service Dhcp
            $running = @(Get-Service -Name $deps -ErrorAction SilentlyContinue | Where-Object { $_.Status -eq 'Running' } | ForEach-Object { $_.Name })
            Save-State @{ start = [string]$sv.StartType; running = $running }
            Set-Service -Name Dhcp -StartupType Disabled
            & sc.exe stop Dhcp | Out-Null
            $rc = $LASTEXITCODE
            Start-Sleep -Seconds 2
            if ((Get-Service Dhcp).Status -ne 'Stopped') {
                Set-Service -Name Dhcp -StartupType $sv.StartType
                Done-State
                Write-Output "SKIP: Dhcp cannot be stopped on this PC (sc rc=$rc, a protected service depends on it)."
                exit 3
            }
        } else {
            $s = Load-State
            Set-Service -Name Dhcp -StartupType $s.start
            Start-Service -Name Dhcp
            foreach ($n in @($s.running)) { if ($n) { Start-Service -Name $n -ErrorAction SilentlyContinue } }
            Done-State
        }
    }
    'F14' {  # IPv4 unchecked in the Wi-Fi adapter properties
        $a = Get-Wifi
        if ($Do -eq 'make') { Save-State @{ name = $a.Name }; Disable-NetAdapterBinding -Name $a.Name -ComponentID ms_tcpip }
        else { $s = Load-State; Enable-NetAdapterBinding -Name $s.name -ComponentID ms_tcpip; Done-State }
    }
    'F15' {  # Wi-Fi device disabled in Device Manager
        if ($Do -eq 'make') {
            $d = Get-WifiPnp
            if (-not $d) { throw 'Wi-Fi device not found' }
            Save-State @{ id = $d.InstanceId }
            Disable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false
        } else { $s = Load-State; Enable-PnpDevice -InstanceId $s.id -Confirm:$false; Done-State }
    }
    'F16' {  # PC clock 400 days ahead, Windows Time service off
        if ($Do -eq 'make') {
            $sv = Get-Service W32Time
            # remember the real time and a monotonic counter: undo must not just subtract 400 days,
            # because a prescription (P18) may already have put the clock right (seen in the 3rd run)
            Save-State @{ start = [string]$sv.StartType; days = 400; real_ticks = (Get-Date).Ticks;
                          mono = [System.Diagnostics.Stopwatch]::GetTimestamp(); freq = [System.Diagnostics.Stopwatch]::Frequency }
            Set-Service -Name W32Time -StartupType Disabled
            Stop-Service -Name W32Time -Force -ErrorAction SilentlyContinue
            Set-Date -Date (Get-Date).AddDays(400) | Out-Null
        } else {
            $s = Load-State
            if ($s.real_ticks) {
                $elapsed = ([System.Diagnostics.Stopwatch]::GetTimestamp() - [int64]$s.mono) / [double]$s.freq
                Set-Date -Date ((New-Object DateTime ([int64]$s.real_ticks)).AddSeconds($elapsed)) | Out-Null
            } else {
                Set-Date -Date (Get-Date).AddDays(-[int]$s.days) | Out-Null
            }
            Set-Service -Name W32Time -StartupType $s.start
            Start-Service -Name W32Time -ErrorAction SilentlyContinue
            & w32tm.exe /resync /force 2>&1 | Out-Null
            Done-State
        }
    }
    'F18' {  # WinHTTP proxy that does not exist
        if ($Do -eq 'make') {
            $wh = $null
            try { $wh = (Get-ItemProperty -Path $whKey -Name WinHttpSettings -ErrorAction Stop).WinHttpSettings } catch {}
            Save-State @{ blob = $(if ($wh) { [Convert]::ToBase64String($wh) } else { '' }) }
            & netsh.exe winhttp set proxy proxy-server="10.255.255.1:8080" | Out-Null
        } else {
            $s = Load-State
            if ($s.blob) { Set-ItemProperty -Path $whKey -Name WinHttpSettings -Value ([Convert]::FromBase64String($s.blob)) -Type Binary }
            else { & netsh.exe winhttp reset proxy | Out-Null }
            Done-State
        }
    }
    'F19' {  # manual routes 0.0.0.0/1 and 128.0.0.0/1 to an unused address hijack all internet traffic
        $a = Get-Wifi
        if ($Do -eq 'make') {
            $gw = (Get-NetRoute -InterfaceIndex $a.ifIndex -DestinationPrefix '0.0.0.0/0' | Sort-Object RouteMetric | Select-Object -First 1).NextHop
            if (-not $gw) { throw 'Connect to Wi-Fi first' }
            $o = $gw.Split('.'); $last = [int]$o[3]
            $bogus = "$($o[0]).$($o[1]).$($o[2]).$(if ($last -eq 253) { 252 } else { 253 })"
            Save-State @{ index = $a.ifIndex; hop = $bogus }
            foreach ($d in '0.0.0.0/1', '128.0.0.0/1') {
                New-NetRoute -DestinationPrefix $d -InterfaceIndex $a.ifIndex -NextHop $bogus -RouteMetric 1 -PolicyStore ActiveStore | Out-Null
            }
            Write-Output "Routes 0.0.0.0/1 and 128.0.0.0/1 -> $bogus"
        } else {
            $s = Load-State
            foreach ($d in '0.0.0.0/1', '128.0.0.0/1') {
                Remove-NetRoute -DestinationPrefix $d -InterfaceIndex $s.index -Confirm:$false -ErrorAction SilentlyContinue
            }
            Done-State
        }
    }
    'F20' {  # Wi-Fi IPv4 MTU 1280
        $a = Get-Wifi
        if ($Do -eq 'make') {
            Save-State @{ index = $a.ifIndex; mtu = [int](Get-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4).NlMtu }
            Set-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4 -NlMtuBytes 1280
        } else { $s = Load-State; Set-NetIPInterface -InterfaceIndex $s.index -AddressFamily IPv4 -NlMtuBytes ([int]$s.mtu); Done-State }
    }
    'F21' {  # auto-connect turned off for EVERY saved Wi-Fi, then disconnected (else Windows joins another one)
        $a = Get-Wifi
        if ($Do -eq 'make') {
            $ssid = ''
            foreach ($l in @(& netsh.exe wlan show interfaces)) { if ($l -match '^\s+SSID\s+:\s(.+)$') { $ssid = $Matches[1].Trim() } }
            if (-not $ssid) { throw 'Connect to Wi-Fi first' }
            $auto = @()
            $dir = Join-Path $env:ProgramData 'Microsoft\Wlansvc\Profiles\Interfaces'
            foreach ($f in @(Get-ChildItem -Path $dir -Recurse -Filter '*.xml' -ErrorAction SilentlyContinue)) {
                try { $x = [xml](Get-Content -Path $f.FullName -Raw -Encoding UTF8) } catch { continue }
                $n = [string]$x.WLANProfile.name
                if ($n -and [string]$x.WLANProfile.connectionMode -eq 'auto' -and $auto -notcontains $n) { $auto += $n }
            }
            if ($auto -notcontains $ssid) { $auto += $ssid }
            Save-State @{ name = $a.Name; profile = $ssid; auto = $auto }
            foreach ($n in $auto) { & netsh.exe wlan set profileparameter "name=$n" connectionmode=manual | Out-Null }
            & netsh.exe wlan disconnect "interface=$($a.Name)" | Out-Null
            Write-Output ("Auto-connect off for " + $auto.Count + " profiles and disconnected: $ssid")
        } else {
            $s = Load-State
            foreach ($n in @($s.auto)) { if ($n) { & netsh.exe wlan set profileparameter "name=$n" connectionmode=auto | Out-Null } }
            & netsh.exe wlan connect "name=$($s.profile)" "interface=$($s.name)" | Out-Null
            Done-State
        }
    }
    'F22' {  # firewall blocks ALL outgoing connections by default
        if ($Do -eq 'make') {
            Save-State @{ profiles = @(Get-NetFirewallProfile | ForEach-Object { @{ name = [string]$_.Name; out = [string]$_.DefaultOutboundAction } }) }
            Set-NetFirewallProfile -Profile Domain, Private, Public -DefaultOutboundAction Block
        } else {
            $s = Load-State
            foreach ($p in @($s.profiles)) { Set-NetFirewallProfile -Profile $p.name -DefaultOutboundAction $p.out }
            Done-State
        }
    }
    'F23' {  # proxy environment variables pointing to a server that does not exist
        if ($Do -eq 'make') {
            Save-State @{ http = [string][Environment]::GetEnvironmentVariable('HTTP_PROXY', 'Machine'); https = [string][Environment]::GetEnvironmentVariable('HTTPS_PROXY', 'Machine') }
            [Environment]::SetEnvironmentVariable('HTTP_PROXY', 'http://10.255.255.1:8080', 'Machine')
            [Environment]::SetEnvironmentVariable('HTTPS_PROXY', 'http://10.255.255.1:8080', 'Machine')
        } else {
            $s = Load-State
            [Environment]::SetEnvironmentVariable('HTTP_PROXY', $(if ($s.http) { $s.http } else { $null }), 'Machine')
            [Environment]::SetEnvironmentVariable('HTTPS_PROXY', $(if ($s.https) { $s.https } else { $null }), 'Machine')
            Done-State
        }
    }
    'F24' {  # DNS typed in Windows 11 Settings ("DNS server assignment: Manual") for the Wi-Fi in use:
             # Settings writes ProfileNameServer (interface key, build 26300) through SetInterfaceDnsSettings
        $a = Get-Wifi
        $ssid = ''
        foreach ($l in @(& netsh.exe wlan show interfaces)) { if ($l -match '^\s+SSID\s+:\s(.+)$') { $ssid = $Matches[1].Trim() } }
        $key = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$($a.InterfaceGuid)"
        if ($Do -eq 'make') {
            if (-not $ssid) { throw 'Connect to Wi-Fi first' }
            $old = $null
            try { $old = [string](Get-ItemProperty -Path $key -Name ProfileNameServer -ErrorAction Stop).ProfileNameServer } catch { $old = $null }
            Save-State @{ name = $a.Name; ssid = $ssid; key = $key; old = $old; has_old = ($null -ne $old) }
            Set-ProfileDns ([Guid]$a.InterfaceGuid) '192.193.194.195' $false
            Clear-DnsClientCache
            Start-Sleep -Seconds 3
            $now = @((Get-DnsClientServerAddress -InterfaceIndex $a.ifIndex -AddressFamily IPv4).ServerAddresses)
            Write-Output ("Settings-style DNS set for $ssid, DNS now: " + ($now -join ' '))
            if ($now -notcontains '192.193.194.195') {
                # an adapter-level static DNS (NameServer) wins over the per-network one: the fault did not take effect
                Set-ProfileDns ([Guid]$a.InterfaceGuid) ([string]$(if ($null -ne $old) { $old } else { '' })) $false
                Done-State
                throw ("F24 did not take effect: an adapter static DNS is set (" + ($now -join ' ') + "). Set DNS to automatic first.")
            }
        } else {
            $s = Load-State
            $g = [Guid](Get-NetAdapter -Name $s.name).InterfaceGuid
            Set-ProfileDns $g ([string]$(if ($s.has_old) { $s.old } else { '' })) $false
            Clear-DnsClientCache
            Done-State
        }
    }
    'F25' {  # stuck on a weak access point of the Wi-Fi while a much better one with the same name is in range
             # (school, office, mesh). Needs two access points with the same name, else SKIP (exit 3).
             # Same scoring as checks/c02_wifi.py: quality + 10 for 5/6 GHz when quality >= 50.
        . (Join-Path $PSScriptRoot '..\..\checks\ps\wlan_api.ps1')
        $h = [NetDoc.Wlan]::Open()
        $ig = (Select-WlanInterface $h '').Guid
        if ($Do -eq 'make') {
            $cur = [NetDoc.Wlan]::Current($h, $ig)
            if (-not $cur) { throw 'Connect to Wi-Fi first' }
            [NetDoc.Wlan]::Scan($h, $ig); Start-Sleep -Seconds 4
            $scored = @([NetDoc.Wlan]::BssList($h, $ig) | Where-Object { $_.Ssid -eq $cur.Ssid -and $_.BssType -eq 1 } | ForEach-Object {
                $bonus = 0
                if ($_.FreqKhz -ge 3000000 -and $_.Quality -ge 50) { $bonus = 10 }
                [pscustomobject]@{ bssid = $_.Bssid; quality = $_.Quality; score = $_.Quality + $bonus; mhz = [int]($_.FreqKhz / 1000) }
            } | Sort-Object score)
            $heard = ($scored | ForEach-Object { "$($_.bssid) $($_.quality)% $($_.mhz)MHz" }) -join ', '
            $weak = @($scored | Where-Object { $_.quality -ge 15 -and $_.quality -lt 70 }) | Select-Object -First 1
            $best = $scored | Select-Object -Last 1
            if ($scored.Count -lt 2 -or -not $weak -or $best.quality -lt 60 -or ($best.score - $weak.score) -lt 15) {
                [NetDoc.Wlan]::Close($h)
                Write-Output "SKIP: needs a weak (<70%) and a strong (>=60%, score +15) access point named $($cur.Ssid). Heard: $heard"
                exit 3
            }
            Save-State @{ profile = $cur.Profile; ssid = $cur.Ssid; bssid = $cur.Bssid; weak = $weak.bssid; best = $best.bssid; heard = $heard }
            [NetDoc.Wlan]::Connect($h, $ig, $cur.Profile, $weak.bssid)
            $now = $null
            for ($i = 0; $i -lt 40; $i++) {
                Start-Sleep -Milliseconds 500
                $now = [NetDoc.Wlan]::Current($h, $ig)
                if ($now -and $now.State -eq 1 -and $now.Bssid -eq $weak.bssid) { break }
            }
            if (-not ($now -and $now.Bssid -eq $weak.bssid)) {
                [NetDoc.Wlan]::Connect($h, $ig, $cur.Profile, $cur.Bssid)
                Done-State
                throw "F25 did not take effect: the driver did not stay on $($weak.bssid). Heard: $heard"
            }
            Write-Output "Moved to weak access point $($weak.bssid) ($($weak.quality)%). Best: $($best.bssid) ($($best.quality)%). Heard: $heard"
        } else {
            $s = Load-State
            [NetDoc.Wlan]::Connect($h, $ig, $s.profile, $s.bssid)
            $now = $null
            for ($i = 0; $i -lt 40; $i++) {
                Start-Sleep -Milliseconds 500
                $now = [NetDoc.Wlan]::Current($h, $ig)
                if ($now -and $now.State -eq 1 -and $now.Bssid -eq $s.bssid) { break }
            }
            if (-not ($now -and $now.State -eq 1)) { [NetDoc.Wlan]::Connect($h, $ig, $s.profile, '') }
            Done-State
        }
        [NetDoc.Wlan]::Close($h)
    }
    'F26' {  # the router sends 2.4 GHz and 5 GHz under DIFFERENT names (SK_xxxx_2.4G / SK_xxxx_5G) and the PC sits on
             # the 2.4 GHz one. Make: from the 5 GHz network, move to the saved 2.4 GHz network of the same router.
             # Same router = first 4 bytes of the address equal (ignoring the locally-administered bit), last 2 within 16.
        . (Join-Path $PSScriptRoot '..\..\checks\ps\wlan_api.ps1')
        $h = [NetDoc.Wlan]::Open()
        $ig = (Select-WlanInterface $h '').Guid
        function Same-Router([string]$a, [string]$b) {
            $x = @($a.Split(':') | ForEach-Object { [Convert]::ToInt32($_, 16) })
            $y = @($b.Split(':') | ForEach-Object { [Convert]::ToInt32($_, 16) })
            if ($x.Count -ne 6 -or $y.Count -ne 6 -or $a -eq $b) { return $false }
            if (($x[0] -band 0xFD) -ne ($y[0] -band 0xFD) -or $x[1] -ne $y[1] -or $x[2] -ne $y[2] -or $x[3] -ne $y[3]) { return $false }
            return ([Math]::Abs(($x[4] * 256 + $x[5]) - ($y[4] * 256 + $y[5])) -le 16)
        }
        if ($Do -eq 'make') {
            $cur = [NetDoc.Wlan]::Current($h, $ig)
            if (-not $cur) { throw 'Connect to Wi-Fi first' }
            [NetDoc.Wlan]::Scan($h, $ig); Start-Sleep -Seconds 4
            $saved = @([NetDoc.Wlan]::Profiles($h, $ig))
            $heard = @([NetDoc.Wlan]::BssList($h, $ig))
            $mine = @($heard | Where-Object { $_.Bssid -eq $cur.Bssid }) | Select-Object -First 1
            if (-not $mine -or $mine.FreqKhz -lt 3000000) {
                [NetDoc.Wlan]::Close($h)
                Write-Output "SKIP: connect to the 5 GHz network first (now: $($cur.Ssid))."
                exit 3
            }
            $peer = @($heard | Where-Object { $_.FreqKhz -lt 3000000 -and $_.Ssid -ne $cur.Ssid -and $saved -contains $_.Ssid -and (Same-Router $cur.Bssid $_.Bssid) }) |
                Sort-Object Quality -Descending | Select-Object -First 1
            if (-not $peer) {
                [NetDoc.Wlan]::Close($h)
                Write-Output "SKIP: no saved 2.4 GHz network with a different name on the same router as $($cur.Ssid)."
                exit 3
            }
            Save-State @{ profile = $cur.Profile; ssid = $cur.Ssid; bssid = $cur.Bssid; peer = $peer.Ssid; peer_bssid = $peer.Bssid }
            [NetDoc.Wlan]::Connect($h, $ig, $peer.Ssid, $peer.Bssid)
            $now = $null
            for ($i = 0; $i -lt 40; $i++) {
                Start-Sleep -Milliseconds 500
                $now = [NetDoc.Wlan]::Current($h, $ig)
                if ($now -and $now.State -eq 1 -and $now.Bssid -eq $peer.Bssid) { break }
            }
            if (-not ($now -and $now.Bssid -eq $peer.Bssid)) {
                [NetDoc.Wlan]::Connect($h, $ig, $cur.Profile, $cur.Bssid)
                Done-State
                throw "F26 did not take effect: could not join $($peer.Ssid)"
            }
            Write-Output "Moved from $($cur.Ssid) to $($peer.Ssid) ($($peer.Bssid), $($peer.Quality)%)."
        } else {
            $s = Load-State
            [NetDoc.Wlan]::Connect($h, $ig, $s.profile, $s.bssid)
            $now = $null
            for ($i = 0; $i -lt 40; $i++) {
                Start-Sleep -Milliseconds 500
                $now = [NetDoc.Wlan]::Current($h, $ig)
                if ($now -and $now.State -eq 1 -and $now.Bssid -eq $s.bssid) { break }
            }
            if (-not ($now -and $now.State -eq 1)) { [NetDoc.Wlan]::Connect($h, $ig, $s.profile, '') }
            Done-State
        }
        [NetDoc.Wlan]::Close($h)
    }
    'F27' {  # outgoing ping (ICMPv4) blocked by a firewall rule, as some security software does.
             # Web and DNS still work; only the ping checks (C04, C05) fail. A trap for the rules:
             # they read it as 'router not answering' and pick reconnect/adapter restart, which cannot help.
        $name = 'NetDoc F27 block outgoing ping'
        if ($Do -eq 'make') {
            Save-State @{ name = $name }
            New-NetFirewallRule -DisplayName $name -Direction Outbound -Protocol ICMPv4 -Action Block -Profile Any | Out-Null
            Write-Output "Firewall rule added: $name"
        } else {
            $s = Load-State
            Get-NetFirewallRule -DisplayName $s.name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
            Done-State
        }
    }
    'F28' {  # firewall blocks only Google's address ranges (parental control / security software style).
             # Naver and DNS work, www.google.com does not. Rules alone: 'web failed, cause unknown' (P02, P22 reset).
             # The answer needs the AI deep check: per-site connection + which rule covers the failing address.
        $name = 'NetDoc F28 block Google addresses'
        $ranges = @('142.250.0.0/15', '172.217.0.0/16', '216.58.192.0/19', '74.125.0.0/16', '172.253.0.0/16', '108.177.0.0/17', '64.233.160.0/19', '209.85.128.0/17')
        if ($Do -eq 'make') {
            $now = @()
            try { $now = @([System.Net.Dns]::GetHostAddresses('www.google.com') | Where-Object { $_.AddressFamily -eq 'InterNetwork' } | ForEach-Object { $_.ToString() }) } catch {}
            Save-State @{ name = $name }
            New-NetFirewallRule -DisplayName $name -Direction Outbound -Action Block -Profile Any -RemoteAddress ($ranges + $now) | Out-Null
            Write-Output ("Firewall rule added: $name (www.google.com now: " + ($now -join ' ') + ")")
        } else {
            $s = Load-State
            Get-NetFirewallRule -DisplayName $s.name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
            Done-State
        }
    }
    'F09' { Write-Output 'Manual: connect the laptop to a phone hotspot, then turn OFF mobile data on the phone (keep the hotspot on). Undo: turn mobile data back on.' }
    'F10' { Write-Output 'F10 is the normal state: change nothing.' }
}
Write-Output "$Id $Do done."
