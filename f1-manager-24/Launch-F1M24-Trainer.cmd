@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m f1m24_trainer %*
) else (
  uv run --no-dev python -m f1m24_trainer %*
)
if not errorlevel 1 exit /b 0
if /i "%~1"=="--game" (start "" /d "%~dp2" "%~2" & exit /b 0)
pause
