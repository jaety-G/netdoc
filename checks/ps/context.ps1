# NetDoc read-only: Wi-Fi adapter, IPv4 config, DNS settings, radio switches.
# Prints ONE JSON object (UTF-8).
# Keep this file ASCII-only: PowerShell 5.1 reads BOM-less scripts as ANSI.
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$out = [ordered]@{
    adapter       = $null
    adapters_seen = @()
    ip            = $null
    radios        = @()
    services      = @()
    pnp           = @()
    is_admin      = $false
    os            = ''
    errors        = @()
}

try {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $out.is_admin = ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $out.os = [Environment]::OSVersion.Version.ToString()
} catch { $out.errors += "admin: $($_.Exception.Message)" }

# ---- adapter (C01)
try {
    $all = @(Get-NetAdapter -ErrorAction Stop)
    $out.adapters_seen = @($all | ForEach-Object {
        [ordered]@{ name = $_.Name; desc = $_.InterfaceDescription; status = [string]$_.Status; media = [string]$_.PhysicalMediaType }
    })
    $wifi = @($all | Where-Object { ([string]$_.PhysicalMediaType -match '802\.11') -or ($_.InterfaceDescription -match 'Wi-?Fi|Wireless|WLAN|802\.11') })
    if ($wifi.Count -gt 0) {
        $a = $wifi | Sort-Object @{ Expression = { if ($_.Status -eq 'Up') { 0 } else { 1 } } }, @{ Expression = { if ($_.HardwareInterface) { 0 } else { 1 } } } | Select-Object -First 1
        $out.adapter = [ordered]@{
            name            = $a.Name
            desc            = $a.InterfaceDescription
            index           = [int]$a.ifIndex
            guid            = [string]$a.InterfaceGuid
            status          = [string]$a.Status
            admin_status    = [string]$a.AdminStatus
            media_state     = [string]$a.MediaConnectionState
            link_speed      = [string]$a.LinkSpeed
            mac             = [string]$a.MacAddress
            driver_version  = [string]$a.DriverVersion
            driver_date     = [string]$a.DriverDate
            driver_provider = [string]$a.DriverProvider
        }
    }
} catch { $out.errors += "adapter: $($_.Exception.Message)" }

# ---- IPv4 / gateway / DNS (C03, C04, C06)
if ($out.adapter) {
    $idx = $out.adapter.index
    try {
        $addrs = @(Get-NetIPAddress -InterfaceIndex $idx -AddressFamily IPv4 -ErrorAction SilentlyContinue | ForEach-Object {
            [ordered]@{ address = $_.IPAddress; prefix = [int]$_.PrefixLength; origin = [string]$_.PrefixOrigin; state = [string]$_.AddressState }
        })
        $ipif = Get-NetIPInterface -InterfaceIndex $idx -AddressFamily IPv4 -ErrorAction SilentlyContinue
        $gws = @(Get-NetRoute -InterfaceIndex $idx -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | Sort-Object RouteMetric | ForEach-Object { [string]$_.NextHop } | Where-Object { $_ })
        $dns = @((Get-DnsClientServerAddress -InterfaceIndex $idx -AddressFamily IPv4 -ErrorAction SilentlyContinue).ServerAddresses | Where-Object { $_ })

        # Static DNS lives in NameServer, DHCP-provided DNS in DhcpNameServer
        $static = ''; $dhcpDns = ''; $dhcpServer = ''
        $reg = "HKLM:\SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces\$($out.adapter.guid)"
        if (Test-Path $reg) {
            $p = Get-ItemProperty -Path $reg -ErrorAction SilentlyContinue
            $static = [string]$p.NameServer
            $dhcpDns = [string]$p.DhcpNameServer
            $dhcpServer = [string]$p.DhcpServer
        }
        # Windows 11 Settings ("DNS server assignment: Manual") writes ProfileNameServer, not NameServer:
        # on the interface key for the network in use (seen on build 26300), and/or on a per-network
        # subkey named by the SSID bytes as hex, low nibble first
        $profDns = ''; $profSsid = ''
        $curSsid = ''
        foreach ($l in @(& netsh.exe wlan show interfaces)) { if ($l -match '^\s+SSID\s+:\s(.+)$') { $curSsid = $Matches[1].Trim() } }
        if (Test-Path $reg) {
            $pv = [string](Get-ItemProperty -Path $reg -ErrorAction SilentlyContinue).ProfileNameServer
            if ($pv.Trim()) { $profDns = $pv.Trim(); $profSsid = $curSsid }
        }
        if (-not $profDns -and $curSsid -and (Test-Path $reg)) {
            $want = @()
            foreach ($enc in [System.Text.Encoding]::UTF8, [System.Text.Encoding]::Unicode) {
                $sb = New-Object System.Text.StringBuilder
                foreach ($x in $enc.GetBytes($curSsid)) { $h = '{0:X2}' -f $x; [void]$sb.Append($h[1]).Append($h[0]) }
                $want += $sb.ToString()
            }
            foreach ($k in @(Get-ChildItem -Path $reg -ErrorAction SilentlyContinue)) {
                if ($want -contains $k.PSChildName.ToUpper()) {
                    $pv = [string](Get-ItemProperty -Path $k.PSPath -ErrorAction SilentlyContinue).ProfileNameServer
                    if ($pv.Trim()) { $profDns = $pv.Trim(); $profSsid = $curSsid }
                }
            }
        }
        $mtu = $null
        if ($ipif) { $mtu = [int]$ipif.NlMtu }
        $out.ip = [ordered]@{
            mtu              = $mtu
            addresses        = $addrs
            dhcp             = [string]$ipif.Dhcp
            connection_state = [string]$ipif.ConnectionState
            gateways         = $gws
            dns_servers      = $dns
            dns_static       = $static
            dns_dhcp         = $dhcpDns
            dns_profile      = $profDns
            dns_profile_ssid = $profSsid
            dhcp_server      = $dhcpServer
        }
    } catch { $out.errors += "ip: $($_.Exception.Message)" }
}

# ---- adapter bindings (IPv4/IPv6 checkboxes in adapter properties)
if ($out.adapter) {
    try {
        $b4 = Get-NetAdapterBinding -Name $out.adapter.name -ComponentID ms_tcpip -ErrorAction SilentlyContinue
        $b6 = Get-NetAdapterBinding -Name $out.adapter.name -ComponentID ms_tcpip6 -ErrorAction SilentlyContinue
        $out.adapter.ipv4_binding = $(if ($b4) { [bool]$b4.Enabled } else { $null })
        $out.adapter.ipv6_binding = $(if ($b6) { [bool]$b6.Enabled } else { $null })
    } catch { $out.errors += "binding: $($_.Exception.Message)" }
}

# ---- network services
try {
    $out.services = @(Get-Service -Name WlanSvc, Dhcp, Dnscache, NlaSvc, BFE, mpssvc, W32Time -ErrorAction SilentlyContinue | ForEach-Object {
        [ordered]@{ name = $_.Name; status = [string]$_.Status; start = [string]$_.StartType }
    })
} catch { $out.errors += "services: $($_.Exception.Message)" }

# ---- Wi-Fi device in Device Manager (disabled = problem 22, driver errors = 10, 28, 31, 43 ...)
try {
    $out.pnp = @(Get-PnpDevice -Class Net -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
        $_.FriendlyName -match 'Wi-?Fi|Wireless|WLAN|802\.11' -and $_.FriendlyName -notmatch 'Virtual|Direct'
    } | ForEach-Object {
        $pc = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName DEVPKEY_Device_ProblemCode -ErrorAction SilentlyContinue).Data
        [ordered]@{ name = [string]$_.FriendlyName; status = [string]$_.Status; problem = [int]$pc }
    })
} catch { $out.errors += "pnp: $($_.Exception.Message)" }

# ---- radio switches (airplane mode, Wi-Fi off, Bluetooth on/off) via WinRT
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    [Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
    $listType = [System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]]
    $task = $asTask.MakeGenericMethod($listType).Invoke($null, @([Windows.Devices.Radios.Radio]::GetRadiosAsync()))
    if ($task.Wait(3000)) {
        $out.radios = @($task.Result | ForEach-Object { [ordered]@{ kind = [string]$_.Kind; state = [string]$_.State; name = [string]$_.Name } })
    } else {
        $out.errors += 'radios: timeout'
    }
} catch { $out.errors += "radios: $($_.Exception.Message)" }

$out | ConvertTo-Json -Depth 6 -Compress
