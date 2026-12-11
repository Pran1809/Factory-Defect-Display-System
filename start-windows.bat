@echo off
REM Starts the Defect Display server on Windows.
REM First run: creates a Python virtual environment and installs packages.
cd /d "%~dp0backend"

where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found. Install Python 3.11 or newer from python.org and tick "Add python.exe to PATH".
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  python -m venv .venv
  if errorlevel 1 ( pause & exit /b 1 )
  ".venv\Scripts\python.exe" -m pip install --upgrade pip
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 ( echo Package installation failed. & pause & exit /b 1 )
)

if not exist ".env" (
  copy ".env.example" ".env" >nul
  echo.
  echo A settings file was created at backend\.env
  echo Fill in DATABASE_URL ^(and OPENAI_API_KEY if you have it^), save, then run this file again.
  notepad ".env"
  pause
  exit /b 0
)

echo.
echo Starting... Open http://localhost:8000 in your browser.
echo Factory TVs on the same network: http://YOUR-PC-IP:8000/display
echo Press Ctrl+C to stop.
echo.
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port 8000
pause
