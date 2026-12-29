@echo off
rem Steam: "...\Launch-AC8-OP.cmd" --steam %%command%%  (args after --steam are ignored)
if /i "%~1"=="--steam" (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Launch-AC8-OP.ps1"
) else (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Launch-AC8-OP.ps1" %*
)
if errorlevel 1 pause
