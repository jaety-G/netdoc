@echo off
rem NetDoc: compare local AI models (gemma4:e2b, qwen3.5:4b, exaone3.5:2.4b) on 40 student sentences.
rem Needs Ollama running and the models pulled:  ollama pull gemma4:e2b   (etc.)
rem   double-click                 all three models, all 40 sentences
rem   run_llm_compare.bat --models gemma4:e2b --limit 10
setlocal
chcp 65001 >nul
cd /d "%~dp0.."
set "PYEXE="
if exist .venv-build\Scripts\python.exe set "PYEXE=.venv-build\Scripts\python.exe"
if not defined PYEXE py -3.12 -c "import sys" >nul 2>&1 && set "PYEXE=py -3.12"
if not defined PYEXE python -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1 && set "PYEXE=python"
if not defined PYEXE (echo [!] Python 3.12 not found. & pause & exit /b 1)
title NetDoc local AI comparison - do not close
%PYEXE% eval\local_llm_compare.py %*
echo.
echo Finished. Results are in eval\results\
pause
