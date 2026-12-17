@echo off
REM Final check: runs all automated tests again (separate test database), then starts the app.
cd /d "%~dp0"
call "%~dp0RUN-APPLICATION.bat" -RunTests
pause
