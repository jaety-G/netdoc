@echo off
rem Build dist\NetDoc.exe (one file). Needs Python 3.12 and internet for the first package install.
setlocal
cd /d "%~dp0"
chcp 65001 >nul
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
echo Using Python: %PYEXE%

if not exist .venv-build\Scripts\python.exe (
    echo [1/4] Creating build environment .venv-build
    if exist .venv-build rmdir /s /q .venv-build
    %PYEXE% -m venv .venv-build || goto :fail
)
set PY=.venv-build\Scripts\python.exe

echo [2/4] Installing packages
%PY% -m pip install --disable-pip-version-check -q -r requirements.txt pyinstaller || goto :fail

echo [3/4] Running tests
%PY% -m pytest -q || goto :fail

echo [4/4] Building NetDoc.exe
%PY% -m PyInstaller --noconfirm --clean netdoc.spec || goto :fail

echo.
echo Self-test of the built exe (runs without the admin prompt):
set __COMPAT_LAYER=RunAsInvoker
dist\NetDoc.exe selftest --no-pause
set SELFTEST_RC=%errorlevel%
set __COMPAT_LAYER=
if not "%SELFTEST_RC%"=="0" goto :fail
echo.
echo Done: %~dp0dist\NetDoc.exe
pause
exit /b 0

:fail
echo.
echo [!] Build failed. See the messages above.
pause
exit /b 1
