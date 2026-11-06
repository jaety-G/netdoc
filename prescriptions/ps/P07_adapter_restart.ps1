# P07 Turn the Wi-Fi device on (Device Manager or Network Connections) or restart it. Nothing to back up.
param(
    [Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action,
    [int]$Index = -1
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

try {
    if ($Action -ne 'apply') { Done $true $null '' }
    $did = @()
    foreach ($d in @(Get-PnpDevice -Class Net -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
            $_.FriendlyName -match 'Wi-?Fi|Wireless|WLAN|802\.11' -and $_.FriendlyName -notmatch 'Virtual|Direct' })) {
        $pc = [int](Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName DEVPKEY_Device_ProblemCode -ErrorAction SilentlyContinue).Data
        if ($pc -eq 22) { Enable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false; $did += 'pnp_enable' }
        elseif ($pc -ne 0) {
            Disable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false; Start-Sleep -Seconds 2
            Enable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false; $did += "pnp_restart_$pc"
        }
    }
    if ($did.Count -gt 0) { Start-Sleep -Seconds 4 }
    $a = $null
    if ($Index -ge 0) { $a = Get-NetAdapter -InterfaceIndex $Index -ErrorAction SilentlyContinue }
    if (-not $a) {
        $a = Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object { ([string]$_.PhysicalMediaType -match '802\.11') -or ($_.InterfaceDescription -match 'Wi-?Fi|Wireless|WLAN') } | Select-Object -First 1
    }
    if ($a) {
        if ([string]$a.Status -eq 'Disabled') { Enable-NetAdapter -Name $a.Name -Confirm:$false; $did += 'enable' }
        elseif ($did.Count -eq 0) {
            Disable-NetAdapter -Name $a.Name -Confirm:$false; Start-Sleep -Seconds 3
            Enable-NetAdapter -Name $a.Name -Confirm:$false; $did += 'restart'
        }
    }
    if ($did.Count -eq 0) { throw 'Wi-Fi adapter not found' }
    Done $true ([ordered]@{ did = $did }) ''
} catch { Done $false $null $_.Exception.Message }
