@echo off
rem NetDoc fault injector for the validation experiment.
rem   fault.bat F01 make    break it        fault.bat F01 undo    restore it        fault.bat status
setlocal
cd /d "%~dp0.."
net session >nul 2>&1 || (echo Run this as administrator. & pause & exit /b 1)
if /i "%~1"=="status" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "eval\faults\fault.ps1" -Do status
    exit /b
)
if "%~2"=="" (
    echo Usage: %~nx0 F01 make ^| %~nx0 F01 undo ^| %~nx0 status
    echo   F01 DNS 1.2.3.4   F02 wrong gateway   F03 dead proxy   F04 hosts naver.com
    echo   F05 adapter off   F06 firewall browsers   F07 prefer 2.4GHz   F08 power saving
    echo   F09 hotspot without data, manual   F10 normal
    echo   F11 Wi-Fi radio off   F12 WLAN service off   F13 DHCP client off   F14 IPv4 unchecked
    echo   F15 device disabled   F16 clock +400 days   F18 WinHTTP proxy   F19 hijacking routes
    echo   F20 MTU 1280   F21 auto-connect off + disconnect   F22 firewall blocks all out   F23 env proxy   F24 per-network DNS, Settings app
    echo   F25 weak access point of the same Wi-Fi, needs two access points with one name
    echo   F26 2.4 GHz network of the same router under another name, start on the 5 GHz one
    echo   F27 firewall blocks outgoing ping only, web still works
    echo   F28 firewall blocks Google addresses only, needs the AI deep check
    exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "eval\faults\fault.ps1" -Id %~1 -Do %~2
