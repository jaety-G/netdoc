@echo off
rem NetDoc P24 probe: reconnect to the current access point by BSSID (Wi-Fi may drop a few seconds).
rem Writes eval\tools\p24_probe.json
cd /d "%~dp0\..\.."
echo Reconnecting to the current access point by BSSID...
powershell -NoProfile -ExecutionPolicy Bypass -File "eval\tools\p24_probe.ps1" > "eval\tools\p24_probe.json"
type "eval\tools\p24_probe.json"
echo.
echo Saved: eval\tools\p24_probe.json
pause
