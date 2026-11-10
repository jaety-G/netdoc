@echo off
rem NetDoc held-out test set: every fault in eval\holdout runs A mode twice, rules only and rules + AI.
rem   double-click = all faults once. run_holdout.bat --ids H1 H3 --repeat 2 --modes ai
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
title NetDoc held-out test - do not close
%PYEXE% eval\run_holdout.py %*
echo.
echo Finished. Results are in eval\results\holdout_*
pause
