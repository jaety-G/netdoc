# NetDoc read-only: is the Wi-Fi radio on? (On / Off = switched off in quick settings or airplane mode /
# Disabled = hardware switch or Fn key). Used before chat and while guarding to tell "Wi-Fi is off" apart from
# "Wi-Fi is on but not connected" (11/27). Turning it on is P14 (prescriptions/ps/P14_wifi_radio_on.ps1, needs approval).
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$out = [ordered]@{ state = $null; error = '' }
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    function Await($op, [type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(8000) | Out-Null; return $task.Result }
    [Windows.Devices.Radios.Radio,Windows.System.Devices,ContentType=WindowsRuntime] | Out-Null
    $radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
    $wifi = $radios | Where-Object { [string]$_.Kind -eq 'WiFi' } | Select-Object -First 1
    if ($wifi) { $out.state = [string]$wifi.State } else { $out.error = 'Wi-Fi radio not found' }
} catch { $out.error = $_.Exception.Message }
$out | ConvertTo-Json -Depth 3 -Compress
