# Stops the Defect Display server of THIS project folder (started by RUN-APPLICATION or by hand).
# Run with STOP-APPLICATION.bat, or:  powershell -NoProfile -ExecutionPolicy Bypass -File .\STOP-APPLICATION.ps1 [-Port 8000]
# Only processes whose command line is this folder's backend\.venv Python running "uvicorn app.main" on the
# given port are stopped. Any other program - including another copy of Defect Display in a different
# folder - is left alone. No database is touched.

param([int]$Port = 8000)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Venv = [regex]::Escape((Join-Path $Root 'backend\.venv'))
$PortPattern = "--port\s+$Port(\s|$)"

function Test-OurServer($Proc) {
    return ($Proc -and $Proc.CommandLine -and $Proc.CommandLine -match $Venv -and
            $Proc.CommandLine -match 'uvicorn' -and $Proc.CommandLine -match 'app\.main' -and $Proc.CommandLine -match $PortPattern)
}

$all = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue)
$ours = @($all | Where-Object { Test-OurServer $_ })

$listen = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($listen -and -not ($ours | Where-Object { $_.ProcessId -eq $listen.OwningProcess })) {
    $other = Get-CimInstance Win32_Process -Filter "ProcessId=$($listen.OwningProcess)" -ErrorAction SilentlyContinue
    $name = if ($other) { $other.Name } else { "process $($listen.OwningProcess)" }
    Write-Host "Port $Port is used by $name, which is not this folder's Defect Display server. It was not stopped." -ForegroundColor Yellow
}
if (-not $ours) {
    Write-Host "Defect Display (this folder, port $Port) is not running." -ForegroundColor Gray
    exit 0
}

# Stop the server process(es): the venv launcher and the Python process it started.
foreach ($p in $ours) {
    try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; Write-Host "Stopped PID $($p.ProcessId)." }
    catch { if (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue) { Write-Host "Could not stop PID $($p.ProcessId): $($_.Exception.Message)" -ForegroundColor Red } }
}
Start-Sleep -Seconds 2
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.OwningProcess -in $ours.ProcessId }) {
    Write-Host "Defect Display is still running on port $Port." -ForegroundColor Red
    exit 1
}
$pidFile = Join-Path $Root $(if ($Port -eq 8000) { 'logs\server.pid' } else { "logs\server-$Port.pid" })
if (Test-Path $pidFile) { Remove-Item $pidFile -ErrorAction SilentlyContinue }
Write-Host "Defect Display (port $Port) stopped." -ForegroundColor Green
exit 0
