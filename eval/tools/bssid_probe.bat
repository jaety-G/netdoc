@echo off
rem NetDoc probe: access points (BSSID) heard by this PC, through the Windows WLAN API (fresh scan, about 5 s).
rem Read-only. Writes eval\tools\bssid_probe.json so the result can be checked.
cd /d "%~dp0\..\.."
echo Scanning access points...
powershell -NoProfile -ExecutionPolicy Bypass -File "checks\ps\bssid.ps1" -Scan 1 > "eval\tools\bssid_probe.json"
type "eval\tools\bssid_probe.json"
echo.
echo Saved: eval\tools\bssid_probe.json
pause
