@echo off
REM Stops the Defect Display server that RUN-APPLICATION started.
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$c = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if (-not $c) { Write-Host 'Defect Display is not running.'; exit 0 }; $p = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $c.OwningProcess); if ($p.CommandLine -match 'uvicorn' -and $p.CommandLine -match 'app\.main') { Stop-Process -Id $c.OwningProcess -Force; Write-Host 'Defect Display stopped.' } else { Write-Host ('Port 8000 is used by ' + $p.Name + ', not Defect Display. Nothing stopped.') }"
pause
