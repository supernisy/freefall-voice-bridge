@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PY=%~dp0src-freefall\.venv312\Scripts\python.exe"
if not exist "%PY%" set "PY=%~dp0src-freefall\.venv\Scripts\python.exe"
set "PYTHONIOENCODING=utf-8"
set "FREEFALL_CABIN_DATA=%~dp0runs\demo-cabin"
set "FREEFALL_DISTILL_QUEUE=%~dp0runs\demo-distill.jsonl"
"%PY%" demo_fullchain.py --run-live
echo.
pause
endlocal
