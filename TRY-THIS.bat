@echo off
title Freefall + Token Plan - live computer use
cd /d "%~dp0src-freefall"

echo.
echo   ================================================
echo    Freefall + your Token Plan key
echo    LIVE MODE: the mouse WILL move and click
echo   ================================================
echo.
echo   To change the task: edit the set "TASK=..." line below.
echo   To stop: double-press Esc, or just move your mouse.
echo.

set "TASK=Click the Start button in the bottom-left corner of the taskbar"

if "%TOKEN_PLAN_API_KEY%"=="" (
  echo   [ERROR] TOKEN_PLAN_API_KEY not visible in this terminal.
  pause
  exit /b 1
)
set "OPENAI_COMPATIBLE_API_KEY=%TOKEN_PLAN_API_KEY%"
set "FREEFALL_OPENAI_COMPATIBLE_BASE_URL=https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"

echo   Task: %TASK%
echo   Brain: qwen4-max (Token Plan gateway)  ^|  Safety: local
echo.

".venv\Scripts\python.exe" -m freefall run --live --yes-live ^
  --provider openai-compatible:qwen4-max ^
  --decider local ^
  --text "%TASK%" ^
  --max-turns 4

echo.
echo   Done. Edit the TASK line to try something else.
pause
