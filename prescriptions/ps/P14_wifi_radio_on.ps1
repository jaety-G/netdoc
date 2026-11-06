# P14 Turn the Wi-Fi radio on (airplane mode / Wi-Fi switched off in quick settings). Hardware switches cannot be turned on.
param([Parameter(Mandatory = $true)][ValidateSet('backup', 'apply', 'restore')][string]$Action)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')   # Done, New-BackupFile, Read-BackupFile

try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    function Await($op, [type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(10000) | Out-Null; return $task.Result }
    [Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
    $access = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) ([Windows.Devices.Radios.RadioAccessStatus])
    $radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
    $wifi = $radios | Where-Object { [string]$_.Kind -eq 'WiFi' } | Select-Object -First 1
    if (-not $wifi) { throw 'Wi-Fi radio not found' }
    $before = [string]$wifi.State
    if ($Action -eq 'backup') { Done $true ([ordered]@{ state = $before }) '' }
    $want = 'On'
    if ($Action -eq 'restore') { $want = 'Off' }
    if ($before -eq 'Disabled') { throw 'Wi-Fi is switched off in hardware (Fn key or switch)' }
    $res = Await ($wifi.SetStateAsync([Windows.Devices.Radios.RadioState]::$want)) ([Windows.Devices.Radios.RadioAccessStatus])
    if ([string]$res -ne 'Allowed') { throw "radio change refused: $res (access $access)" }
    Done $true ([ordered]@{ before = $before; now = $want }) ''
} catch { Done $false $null $_.Exception.Message }
