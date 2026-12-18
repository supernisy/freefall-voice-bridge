@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo.
echo  === Direct Voice Control (DRY RUN - no clicks) ===
echo  Ear : Token Plan realtime ASR (fun-asr, cloud)
echo  Hand: Freefall + qwen4-max (plan only)
echo.
echo  Speak into mic to see what it would do. Ctrl+C quits.
echo.
if "%TOKEN_PLAN_API_KEY%"=="" (
  for /f "usebackq tokens=2,*" %%A in (`reg query "HKCU\Environment" /v TOKEN_PLAN_API_KEY 2^>nul ^| find /i "TOKEN_PLAN_API_KEY"`) do set "TOKEN_PLAN_API_KEY=%%B"
)
if "%TOKEN_PLAN_API_KEY%"=="" (
  echo ERROR: TOKEN_PLAN_API_KEY not found in environment or registry.
  pause
  exit /b 1
)
echo KEY loaded (len check): %TOKEN_PLAN_API_KEY:~0,6%...
"src-freefall\.venv\Scripts\python.exe" voice_bridge.py --dry-run
pause
