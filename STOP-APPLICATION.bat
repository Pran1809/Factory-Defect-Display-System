@echo off
REM Stops the Defect Display server of this folder (only this project's own server process is stopped).
REM Optional: STOP-APPLICATION.bat -Port 8001
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0STOP-APPLICATION.ps1" %*
pause
