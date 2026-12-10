@echo off
REM Defect Display - double-click to set up (first time) and start the application.
REM It runs RUN-APPLICATION.ps1 next to this file. ExecutionPolicy Bypass applies to this one
REM PowerShell process only; no Windows security setting is changed.
title Defect Display
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0RUN-APPLICATION.ps1" %*
if errorlevel 1 (
  echo.
  echo Something went wrong. The log is in the "logs" folder: logs\setup-latest.log
  pause
)
