@echo off
rem NetDoc probe: speed measurement for B mode. Downloads about 85 MB from speed.cloudflare.com (read-only, no settings change).
rem Writes eval\tools\speed_probe_idle.json, speed_probe.json, speed_probe_60.json
cd /d "%~dp0\..\.."
echo [1/3] Idle latency and connection cost, no download...
powershell -NoProfile -ExecutionPolicy Bypass -File "checks\ps\speed.ps1" -MaxMB 0 > "eval\tools\speed_probe_idle.json"
echo [2/3] Download test, 25 MB...
powershell -NoProfile -ExecutionPolicy Bypass -File "checks\ps\speed.ps1" -MaxMB 25 > "eval\tools\speed_probe.json"
echo [3/3] Download test, 60 MB, right after...
powershell -NoProfile -ExecutionPolicy Bypass -File "checks\ps\speed.ps1" -MaxMB 60 > "eval\tools\speed_probe_60.json"
echo.
echo Saved: eval\tools\speed_probe_60.json
pause
