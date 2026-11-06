@echo off
rem NetDoc start (development): run as administrator, start server on 127.0.0.1, open browser.
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
setlocal
chcp 65001 >nul
cd /d "%~dp0"
rem Find a real Python 3.10+ ("python" may be only the Microsoft Store shortcut that prints "Python")
set "PYEXE="
py -3.12 -c "import sys" >nul 2>&1 && set "PYEXE=py -3.12"
if not defined PYEXE py -3 -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1 && set "PYEXE=py -3"
if not defined PYEXE python -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1 && set "PYEXE=python"
if not defined PYEXE (
    echo [!] Python 3.12 is not installed.
    echo     The "python" command on this PC is only the Microsoft Store shortcut.
    echo     Install Python, then run this file again:
    echo       winget install -e --id Python.Python.3.12
    echo     or download from https://www.python.org/downloads/ and check "Add python.exe to PATH".
    pause
    exit /b 1
)
%PYEXE% -c "import fastapi, uvicorn" >nul 2>&1 || %PYEXE% -m pip install -r requirements.txt
%PYEXE% -m server
pause
