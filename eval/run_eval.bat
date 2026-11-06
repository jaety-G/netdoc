@echo off
rem NetDoc real-fault validation: make fault -> diagnose (rules + AI) -> apply prescriptions -> recheck -> undo fault.
rem Runs fully on this PC (the network is broken during each fault). Every fault is undone even on errors.
rem   double-click          asks which faults to run (Enter = all)
rem   run_eval.bat --faults F24 F01 --repeat 4 --no-ai     (any run_eval.py options)
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "$a = '%*'; if ($a) { Start-Process -FilePath '%~f0' -ArgumentList $a -Verb RunAs } else { Start-Process -FilePath '%~f0' -Verb RunAs }"
    exit /b
)
setlocal
chcp 65001 >nul
cd /d "%~dp0.."
set "PYEXE="
if exist .venv-build\Scripts\python.exe set "PYEXE=.venv-build\Scripts\python.exe"
if not defined PYEXE py -3.12 -c "import sys" >nul 2>&1 && set "PYEXE=py -3.12"
if not defined PYEXE python -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1 && set "PYEXE=python"
if not defined PYEXE (echo [!] Python 3.12 not found. & pause & exit /b 1)
set "ARGS=%*"
if not defined ARGS (
    set /p "FAULTS=Faults to test, e.g. F24 F01 (Enter = all): "
)
if not defined ARGS if defined FAULTS set "ARGS=--faults %FAULTS%"
title NetDoc validation - do not close
%PYEXE% eval\run_eval.py %ARGS%
echo.
echo Finished. Results are in eval\results\
pause
