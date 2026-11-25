@echo off
rem NetDoc on the virtual campus: test the chat assistant without touching this PC's Wi-Fi.
rem Opens http://127.0.0.1:8766/ . Records go to NetDoc_data\netdoc_sim.db, not the real records.
setlocal
cd /d "%~dp0.."
if not exist dist\NetDoc.exe (
    echo [!] dist\NetDoc.exe not found. Run build.bat first.
    pause
    exit /b 1
)
set __COMPAT_LAYER=RunAsInvoker
dist\NetDoc.exe --sim
