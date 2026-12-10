@echo off
REM Resets the admin login to admin / admin123. Only the admin account is changed; no data is lost.
REM Add --force-change after the file name in a terminal to require a new password at next sign-in.
title Defect Display - reset admin password
cd /d "%~dp0"
if not exist "backend\.venv\Scripts\python.exe" (
  echo Run RUN-APPLICATION.bat first; the Python environment does not exist yet.
  pause
  exit /b 1
)
"backend\.venv\Scripts\python.exe" "scripts\reset_admin.py" %*
echo.
echo Sign in at http://localhost:8000/admin with  admin / admin123
pause
