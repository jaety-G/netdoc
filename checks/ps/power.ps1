# NetDoc read-only: Wi-Fi power saving - power plan "Wireless Adapter Settings > Power Saving Mode",
# device power management, driver advanced properties (MIMO power save, preferred band, roaming).
param([Parameter(Mandatory = $true)][int]$Index)
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$out = [ordered]@{
    adapter        = ''
    allow_turn_off = ''
    advanced       = @()
    plan           = [ordered]@{ ac = $null; dc = $null }
    on_ac          = $null
    errors         = @()
}

try {
    $a = Get-NetAdapter -InterfaceIndex $Index -ErrorAction Stop
    $out.adapter = $a.Name
    try {
        $pm = Get-NetAdapterPowerManagement -Name $a.Name -ErrorAction Stop
        $out.allow_turn_off = [string]$pm.AllowComputerToTurnOffDevice
    } catch { $out.errors += "pm: $($_.Exception.Message)" }
    try {
        $out.advanced = @(Get-NetAdapterAdvancedProperty -Name $a.Name -ErrorAction Stop | ForEach-Object {
            [ordered]@{ name = [string]$_.DisplayName; value = [string]$_.DisplayValue; keyword = [string]$_.RegistryKeyword; raw = [string]$_.RegistryValue }
        })
    } catch { $out.errors += "advanced: $($_.Exception.Message)" }
} catch { $out.errors += "adapter: $($_.Exception.Message)" }

# Power plan: subgroup 19cbb8fa... (Wireless Adapter Settings), setting 12bbebe6... (Power Saving Mode)
# The two last hex values are "Current AC" and "Current DC" index (labels are localized, values are not).
try {
    $q = & powercfg.exe /query SCHEME_CURRENT 19cbb8fa-5279-450e-9fac-8a3d5fedd0c1 12bbebe6-58d6-4636-95bb-3217ef867c1a 2>$null
    $hex = @($q | ForEach-Object { if ($_ -match '0x([0-9a-fA-F]{8})\s*$') { [Convert]::ToInt32($Matches[1], 16) } })
    if ($hex.Count -ge 2) {
        $out.plan.ac = $hex[$hex.Count - 2]
        $out.plan.dc = $hex[$hex.Count - 1]
    } else { $out.errors += 'plan: setting not found' }
} catch { $out.errors += "plan: $($_.Exception.Message)" }

try {
    Add-Type -AssemblyName System.Windows.Forms
    $out.on_ac = ([string][System.Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus -eq 'Online')
} catch { $out.errors += "on_ac: $($_.Exception.Message)" }

$out | ConvertTo-Json -Depth 5 -Compress
