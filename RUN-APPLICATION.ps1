# Defect Display - one-step setup and start for Windows.
# Run with RUN-APPLICATION.bat, or from PowerShell in this folder:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\RUN-APPLICATION.ps1
# Options: -Reconfigure (MySQL only: ask for MySQL details again)  -RunTests (run the test suite again)
#          -SkipTests  -NoBrowser  -Port 8000  -NoPause (no "Press Enter" prompts, for automation)
#          -Migrate (apply database schema migrations at this start; back up the database first)
#          -NoInstall (do not install Python packages or rebuild the frontend; only check that they work)
# The database is chosen by DATABASE_URL in backend\.env:
#   PostgreSQL (for example Supabase): the connection is checked read-only (SSL certificate verification kept);
#     no MySQL is needed, nothing is asked, and DATABASE_URL is never rewritten.
#   MySQL: the local MySQL server is checked and, on first use, the database and app user are created.
# Startup never changes the database schema unless -Migrate is given (or a brand-new MySQL database was just
# created by this script). If the schema is older than the code, the start stops and says so.
# Every step is written to logs\setup-<date>.log. Passwords and keys are never written to any log.

param([switch]$Reconfigure, [switch]$RunTests, [switch]$SkipTests, [switch]$NoBrowser,
      [int]$Port = 8000, [switch]$NoPause, [switch]$Migrate, [switch]$NoInstall)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Backend = Join-Path $Root 'backend'
$Frontend = Join-Path $Root 'frontend'
$Logs = Join-Path $Root 'logs'
New-Item -ItemType Directory -Force -Path $Logs | Out-Null
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$LogFile = Join-Path $Logs "setup-$Stamp.log"
$Status = [ordered]@{ started = (Get-Date).ToString('s'); steps = [ordered]@{}; result = 'running' }
$Host.UI.RawUI.WindowTitle = 'Defect Display - setup'

# ---------------------------------------------------------------- helpers
function Write-Log([string]$Message, [string]$Level = 'INFO') {
    $line = '{0} [{1}] {2}' -f (Get-Date -Format 'HH:mm:ss'), $Level, $Message
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
    $color = @{ INFO = 'Gray'; OK = 'Green'; WARN = 'Yellow'; ERROR = 'Red'; STEP = 'Cyan'; HINT = 'Yellow' }[$Level]
    Write-Host $line -ForegroundColor $color
}
function Save-Status {
    $Status | ConvertTo-Json -Depth 5 | Set-Content -Path (Join-Path $Logs 'status.json') -Encoding UTF8
    Copy-Item $LogFile (Join-Path $Logs 'setup-latest.log') -Force
}
function Step([string]$Name, [string]$Title) {
    Write-Host ''
    Write-Log "==== $Title ====" 'STEP'
    $script:CurrentStep = $Name
    $Status.steps[$Name] = 'running'
    Save-Status
}
function Done([string]$Message) {
    $Status.steps[$script:CurrentStep] = 'ok'
    Write-Log $Message 'OK'
    Save-Status
}
function Fail([string]$Message, [string]$Hint = '') {
    Write-Log $Message 'ERROR'
    if ($Hint) { Write-Log $Hint 'HINT' }
    $Status.steps[$script:CurrentStep] = 'failed: ' + $Message
    $Status.result = 'failed'
    Save-Status
    Write-Host ''
    Write-Host "Setup stopped. Full log: $LogFile" -ForegroundColor Red
    if (-not $NoPause) { Read-Host 'Press Enter to close' }
    exit 1
}
# Runs an external program, sends all its output to the log, returns the exit code.
function Invoke-Logged([string]$Exe, [string[]]$ArgList, [string]$WorkDir = $Root) {
    Add-Content -Path $LogFile -Value ("    > " + $Exe + ' ' + ($ArgList -join ' ')) -Encoding UTF8
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    Push-Location $WorkDir
    try {
        & $Exe @ArgList 2>&1 | ForEach-Object { Add-Content -Path $LogFile -Value ('    ' + $_.ToString()) -Encoding UTF8 }
        $code = $LASTEXITCODE
    } catch {
        Add-Content -Path $LogFile -Value ('    ' + $_.ToString()) -Encoding UTF8
        $code = 9009
    } finally {
        Pop-Location
        $ErrorActionPreference = $old
    }
    return $code
}
# Runs a program and returns its text output (no logging), or $null if it cannot run.
function Get-Output([string]$Exe, [string[]]$ArgList) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $o = & $Exe @ArgList 2>$null; if ($LASTEXITCODE -ne 0) { return $null }; return ($o -join "`n").Trim() }
    catch { return $null }
    finally { $ErrorActionPreference = $old }
}
# Runs a program and returns @{ Code; Text } whatever the exit code (no logging).
function Get-Result([string]$Exe, [string[]]$ArgList) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $o = & $Exe @ArgList 2>&1 | ForEach-Object { $_.ToString() }; return @{ Code = $LASTEXITCODE; Text = ($o -join "`n").Trim() } }
    catch { return @{ Code = 9009; Text = $_.ToString() } }
    finally { $ErrorActionPreference = $old }
}
function Read-Secret([string]$Prompt) {
    $secure = Read-Host -Prompt $Prompt -AsSecureString
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}
function Get-EnvValue([string]$Key) {
    $envFile = Join-Path $Backend '.env'
    if (-not (Test-Path $envFile)) { return '' }
    foreach ($line in Get-Content $envFile) {
        if ($line -match "^\s*$Key\s*=(.*)$") { return $Matches[1].Trim() }
    }
    return ''
}
# Runs scripts\setup_db.py and returns its JSON answer as an object plus the exit code (never contains passwords).
function Invoke-DbHelper([string[]]$ArgList) {
    $r = Get-Result $VenvPy (@((Join-Path $Root 'scripts\setup_db.py')) + $ArgList)
    $json = $null
    foreach ($l in ($r.Text -split "`n")) { if ($l.Trim().StartsWith('{')) { try { $json = $l | ConvertFrom-Json } catch { } } }
    return [pscustomobject]@{ Code = $r.Code; Json = $json; Text = $r.Text }
}
# True when a process command line is THIS project's Uvicorn server (its own backend\.venv and app.main).
function Test-OurServer([string]$CommandLine) {
    $venv = [regex]::Escape((Join-Path $Backend '.venv'))
    return ($CommandLine -match 'uvicorn' -and $CommandLine -match 'app\.main' -and $CommandLine -match $venv)
}
function Get-PortOwner([int]$P) {
    $c = Get-NetTCPConnection -LocalPort $P -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $c) { return $null }
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($c.OwningProcess)" -ErrorAction SilentlyContinue
    return [pscustomobject]@{ Id = $c.OwningProcess; Name = $proc.Name; CommandLine = $proc.CommandLine }
}
function Test-Url([string]$Url) {
    try { $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 5; return $r.StatusCode } catch { return 0 }
}

Write-Host '============================================================' -ForegroundColor Cyan
Write-Host '  Defect Display - setup and start' -ForegroundColor Cyan
Write-Host "  Folder: $Root" -ForegroundColor Cyan
Write-Host "  Log:    $LogFile" -ForegroundColor Cyan
Write-Host '============================================================' -ForegroundColor Cyan

# ---------------------------------------------------------------- 1. inspect
Step 'inspect' '1. Checking this computer and the project files'
$os = Get-CimInstance Win32_OperatingSystem
Write-Log "Windows: $($os.Caption) $($os.Version), PowerShell $($PSVersionTable.PSVersion)"
foreach ($f in @('backend\app\main.py', 'backend\requirements.txt', 'backend\.env.example', 'backend\alembic.ini', 'scripts\setup_db.py', 'scripts\verify.py', 'frontend\package.json')) {
    if (-not (Test-Path (Join-Path $Root $f))) { Fail "Project file missing: $f" 'Unzip the complete defect-display.zip into this folder again.' }
}
# Files unzipped from a download carry a "downloaded from internet" mark; clear it only for this project's own files.
Get-ChildItem -Path $Root -Recurse -File -Include *.ps1, *.bat, *.py -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -notmatch '\\(\.venv|node_modules)\\' } | Unblock-File -ErrorAction SilentlyContinue
Done 'Project files are complete.'

# ---------------------------------------------------------------- 2. python
Step 'python' '2. Finding a compatible Python (3.11 - 3.14)'
# Single quotes only inside the Python code: Windows PowerShell 5.1 mangles embedded double quotes.
$probe = "import sys; print('%d.%d.%d' % sys.version_info[:3]); print(sys.executable)"
$candidates = @(
    @{ Exe = 'py'; Args = @('-3.13') }, @{ Exe = 'py'; Args = @('-3.12') }, @{ Exe = 'py'; Args = @('-3.11') },
    @{ Exe = 'py'; Args = @('-3.14') }, @{ Exe = 'python'; Args = @() }, @{ Exe = 'py'; Args = @('-3') }
)
$Python = $null; $PyVersion = $null
foreach ($c in $candidates) {
    $out = Get-Output $c.Exe (@($c.Args) + @('-c', $probe))
    if (-not $out) { continue }
    $parts = @($out -split "`n")
    if ($parts.Count -lt 2) { continue }
    try { $ver = [version]($parts[0].Trim()) } catch { continue }
    $exe = $parts[1].Trim()
    Write-Log "Found Python $ver at $exe"
    if ($exe -match 'WindowsApps') { continue }
    if ($ver.Major -eq 3 -and $ver.Minor -ge 11 -and $ver.Minor -le 14) { $Python = $exe; $PyVersion = $ver; break }
}
if (-not $Python) {
    Write-Log 'No Python 3.11 - 3.14 found. Your existing Python will not be changed.' 'WARN'
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        $ans = Read-Host 'Install Python 3.12 next to your current Python using winget? (Y/N)'
        if ($ans -match '^[Yy]') {
            $code = Invoke-Logged 'winget' @('install', '-e', '--id', 'Python.Python.3.12', '--scope', 'user', '--accept-package-agreements', '--accept-source-agreements')
            $p312 = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
            if (Test-Path $p312) { $Python = $p312; $PyVersion = [version]'3.12.0' }
        }
    }
    if (-not $Python) { Fail 'No compatible Python available.' 'Install Python 3.12 from python.org (it can sit next to your current version), then run this again.' }
}
$Status.python = "$PyVersion"
Done "Using Python $PyVersion ($Python)"

# ---------------------------------------------------------------- 3. venv + packages
Step 'packages' '3. Python virtual environment and packages'
$Venv = Join-Path $Backend '.venv'
$VenvPy = Join-Path $Venv 'Scripts\python.exe'
if (Test-Path $VenvPy) {
    $vv = Get-Output $VenvPy @('-c', "import sys; print('%d.%d' % sys.version_info[:2])")
    if (-not $vv) {
        $old = "$Venv-broken-$Stamp"
        Write-Log "Existing virtual environment does not start; moving it to $old" 'WARN'
        Rename-Item $Venv $old
    } else { Write-Log "Existing virtual environment uses Python $vv" }
}
if (-not (Test-Path $VenvPy)) {
    Write-Log 'Creating virtual environment backend\.venv ...'
    if ((Invoke-Logged $Python @('-m', 'venv', $Venv)) -ne 0) { Fail 'Could not create the virtual environment.' 'See the log for the Python error.' }
}
$reqFiles = @((Join-Path $Backend 'requirements.txt'), (Join-Path $Backend 'requirements-dev.txt'))
$reqHash = ($reqFiles | ForEach-Object { (Get-FileHash $_ -Algorithm SHA256).Hash }) -join ''
$hashFile = Join-Path $Venv '.requirements-hash'
$installed = (Test-Path $hashFile) -and ((Get-Content $hashFile -Raw).Trim() -eq $reqHash)
if ($installed) {
    Write-Log 'Packages already installed for these requirements (skipping download).'
} elseif ($NoInstall) {
    Write-Log 'Package installation skipped (-NoInstall); only checking that the installed packages import.' 'WARN'
} else {
    Write-Log 'Installing packages (first time takes a few minutes) ...'
    Invoke-Logged $VenvPy @('-m', 'pip', 'install', '--upgrade', 'pip', '--disable-pip-version-check') | Out-Null
    $code = Invoke-Logged $VenvPy @('-m', 'pip', 'install', '-r', (Join-Path $Backend 'requirements-dev.txt'), '--disable-pip-version-check')
    if ($code -ne 0) { Fail 'Package installation failed.' 'Check the internet connection. The pip error is in the log.' }
    Set-Content -Path $hashFile -Value $reqHash
}
# Import check runs from a file (no Python code on the command line, so no quoting problems).
$check = Get-Result $VenvPy @((Join-Path $Root 'scripts\check_imports.py'))
foreach ($line in ($check.Text -split "`n")) { Write-Log $line }
# Windows Smart App Control / Application Control can block SQLAlchemy's optional compiled speed-ups
# ("DLL load failed ... An Application Control policy has blocked this file"). SQLAlchemy works the same
# without them, so rebuild only SQLAlchemy from source as pure Python. No security setting is changed.
if ($check.Code -ne 0 -and $check.Text -match 'FAIL\s+sqlalchemy' -and $check.Text -match 'Application Control|DLL load failed') {
    Write-Log 'Windows Application Control blocked a compiled SQLAlchemy file.' 'WARN'
    $saVersion = '2.1.10'
    if ($check.Text -match 'FAIL\s+sqlalchemy\s+([0-9][0-9A-Za-z.]*)') { $saVersion = $Matches[1] }
    Write-Log "Rebuilding SQLAlchemy $saVersion as pure Python (DISABLE_SQLALCHEMY_CEXT=1); other packages are not touched ..."
    $env:DISABLE_SQLALCHEMY_CEXT = '1'
    try {
        $code = Invoke-Logged $VenvPy @('-m', 'pip', 'install', '--force-reinstall', '--no-deps', '--no-binary', 'sqlalchemy', '--no-cache-dir', '--disable-pip-version-check', "SQLAlchemy==$saVersion")
    } finally { Remove-Item Env:\DISABLE_SQLALCHEMY_CEXT -ErrorAction SilentlyContinue }
    if ($code -ne 0) { Fail 'Could not rebuild SQLAlchemy as pure Python.' 'The pip error is in the log (internet access is needed to download the source).' }
    $leftover = @(Get-ChildItem -Path (Join-Path $Venv 'Lib\site-packages\sqlalchemy') -Recurse -Include *.pyd -ErrorAction SilentlyContinue)
    Write-Log "Compiled SQLAlchemy files remaining: $($leftover.Count)"
    $check = Get-Result $VenvPy @((Join-Path $Root 'scripts\check_imports.py'))
    foreach ($line in ($check.Text -split "`n")) { Write-Log $line }
    if ($check.Code -eq 0) { Write-Log 'SQLAlchemy and Alembic now import as pure Python.' 'OK' }
}
if ($check.Code -ne 0 -and $check.Text -match 'Application Control') {
    Fail 'Windows Application Control blocked a compiled package file (see the FAIL lines above).' 'Send logs\setup-latest.log for diagnosis. Do not turn Smart App Control off.'
}
if ($check.Code -ne 0) {
    Remove-Item $hashFile -ErrorAction SilentlyContinue
    Fail 'A required package could not be imported (see the FAIL lines above).' 'Send logs\setup-latest.log for diagnosis.'
}
Done 'All Python packages are installed and import correctly.'

# ---------------------------------------------------------------- 4. frontend
Step 'frontend' '4. React frontend'
$Dist = Join-Path $Frontend 'dist'
$node = Get-Output 'node' @('--version')
$npm = Get-Output 'npm.cmd' @('--version')
Write-Log ("Node.js: " + $(if ($node) { $node } else { 'not installed' }) + ", npm: " + $(if ($npm) { $npm } else { 'not installed' }))
$builtMarker = Join-Path $Frontend '.built-on-this-pc'
$nodeOk = $false
if ($node -match '^v(\d+)') { $nodeOk = [int]$Matches[1] -ge 18 }
# The build is out of date when a frontend source file is newer than the built index.html (for example after a
# git pull or a fix to a page). Without this check the PC kept serving an old build after the first one.
$distIndex = Join-Path $Dist 'index.html'
$staleBuild = -not (Test-Path $distIndex)
if (-not $staleBuild) {
    $builtAt = (Get-Item $distIndex).LastWriteTime
    $sources = @(Get-ChildItem -Path (Join-Path $Frontend 'src'), (Join-Path $Frontend 'public') -Recurse -File -ErrorAction SilentlyContinue) +
               @(Get-Item -Path (Join-Path $Frontend 'index.html'), (Join-Path $Frontend 'package.json'), (Join-Path $Frontend 'vite.config.js') -ErrorAction SilentlyContinue)
    $newer = @($sources | Where-Object { $_.LastWriteTime -gt $builtAt })
    if ($newer.Count -gt 0) {
        $staleBuild = $true
        Write-Log ("frontend\dist is older than " + $newer.Count + " frontend source file(s), for example " + $newer[0].Name + ".") 'WARN'
    }
}
if ($NoInstall) {
    Write-Log 'Frontend build skipped (-NoInstall); using the existing frontend\dist.'
    if ($staleBuild) { Write-Log 'The admin pages may show OLD behaviour. Run RUN-APPLICATION.bat without -NoInstall to rebuild.' 'WARN' }
} elseif ($nodeOk -and $npm -and ((-not (Test-Path $builtMarker)) -or $staleBuild)) {
    Write-Log 'Building the React frontend with Vite on this PC ...'
    $backup = Join-Path $Frontend "dist-before-build-$Stamp"
    if (Test-Path $Dist) { Copy-Item $Dist $backup -Recurse }
    $code = Invoke-Logged 'npm.cmd' @('ci', '--no-audit', '--no-fund') $Frontend
    if ($code -eq 0) { $code = Invoke-Logged 'npm.cmd' @('run', 'build') $Frontend }
    if ($code -eq 0 -and (Test-Path (Join-Path $Dist 'index.html'))) {
        Set-Content -Path $builtMarker -Value (Get-Date).ToString('s')
        if (Test-Path $backup) { Remove-Item $backup -Recurse -Force }
        Write-Log 'Frontend built successfully.' 'OK'
    } else {
        Write-Log 'Frontend build failed; using the pre-built frontend included in the zip.' 'WARN'
        if (Test-Path $backup) { if (Test-Path $Dist) { Remove-Item $Dist -Recurse -Force }; Rename-Item $backup 'dist' }
    }
} elseif (-not $nodeOk) {
    Write-Log 'Node.js 18+ not found: using the pre-built frontend included in the zip (no Node.js needed to run).'
} else {
    Write-Log 'Frontend was already built on this PC.'
}
if (-not (Test-Path (Join-Path $Dist 'index.html'))) {
    Fail 'frontend\dist\index.html is missing.' 'Install Node.js LTS from nodejs.org and run this again, or unzip the project again.'
}
Done 'Frontend is ready and will be served by FastAPI.'

# ---------------------------------------------------------------- 5. which database
$eng = Invoke-DbHelper @('engine')
$DbEngine = if ($eng.Json) { $eng.Json.engine } else { 'unknown' }
$Status.database_engine = $DbEngine
$CreatedNow = $false
if ($DbEngine -eq 'postgresql') {
Step 'mysql' '5. Database server'
Write-Log 'DATABASE_URL uses PostgreSQL (for example Supabase). Local MySQL is not needed: skipping the MySQL checks.'
if ($Reconfigure) { Write-Log '-Reconfigure only sets up a local MySQL database and would replace DATABASE_URL; ignored for PostgreSQL.' 'WARN' }
Done 'PostgreSQL selected; no local database server needed.'
} else {
Step 'mysql' '5. MySQL server'
$svc = Get-Service -ErrorAction SilentlyContinue | Where-Object { $_.Name -match 'mysql|mariadb' -or $_.DisplayName -match 'mysql|mariadb' } | Select-Object -First 1
if ($svc) {
    Write-Log "MySQL service: $($svc.Name) ($($svc.DisplayName)) is $($svc.Status)"
    if ($svc.Status -ne 'Running') {
        Write-Log 'Starting the MySQL service ...'
        try { Start-Service $svc.Name -ErrorAction Stop }
        catch {
            Write-Log 'Starting a service needs administrator rights; Windows will ask for permission.' 'WARN'
            try { Start-Process powershell -Verb RunAs -Wait -ArgumentList "-NoProfile -Command Start-Service '$($svc.Name)'" } catch { }
        }
        Start-Sleep -Seconds 3
        $svc.Refresh()
        if ($svc.Status -ne 'Running') { Fail "MySQL service $($svc.Name) is not running." 'Open Services (services.msc), right-click the MySQL service and choose Start, then run this again.' }
    }
} else {
    Write-Log 'No MySQL Windows service found; checking for a MySQL server on the network port.' 'WARN'
}
$MySqlPort = 3306
$mysqld = Get-Process -Name mysqld, mariadbd -ErrorAction SilentlyContinue | Select-Object -First 1
if ($mysqld) {
    $listen = Get-NetTCPConnection -OwningProcess $mysqld.Id -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -ne 33060 } | Select-Object -First 1
    if ($listen) { $MySqlPort = $listen.LocalPort }
}
if (-not (Get-NetTCPConnection -LocalPort $MySqlPort -State Listen -ErrorAction SilentlyContinue)) {
    Fail "Nothing is listening on MySQL port $MySqlPort." 'Make sure MySQL 8 is installed and running (MySQL Installer or services.msc), then run this again.'
}
Done "MySQL is running on port $MySqlPort."
}

# ---------------------------------------------------------------- 6. database + .env
Step 'database' '6. Database and backend\.env'
$envFile = Join-Path $Backend '.env'
$dbOk = $false
$DbCheck = $null
if ($DbEngine -eq 'postgresql') {
    # Read-only check with the application's own connection code (same driver, SSL certificate verification).
    # Nothing is asked and nothing is written: DATABASE_URL in backend\.env is never changed here.
    Write-Log 'Checking the PostgreSQL connection (read-only) ...'
    $chk = Invoke-DbHelper @('check')
    if ($chk.Code -ne 0 -or -not $chk.Json -or -not $chk.Json.ok) {
        $reason = if ($chk.Json -and $chk.Json.reason) { $chk.Json.reason } else { 'no answer from the database check' }
        $hint = switch ($chk.Code) {
            3 { 'The database rejected the user name or password. Check DATABASE_URL in backend\.env (the Supabase user is postgres.<project-ref>; special characters in the password must be URL-encoded, for example @ as %40). Several wrong attempts can make Supabase block this computer for a while.' }
            5 { 'SSL / certificate problem. Keep DATABASE_SSL=verify and set DATABASE_SSL_ROOT_CERT to the CA certificate downloaded from your Supabase dashboard (certs\supabase-ca.crt). Do not switch to DATABASE_SSL=require to get past this.' }
            2 { 'Could not reach the database. Check the internet connection, that DATABASE_URL uses the Session pooler address (port 5432), and that the Supabase project is not paused.' }
            default { 'See the reason above. backend\.env was not changed.' }
        }
        Fail "PostgreSQL connection failed: $reason" $hint
    }
    $DbCheck = $chk.Json
    Write-Log ("PostgreSQL {0}: {1} tables, schema version {2} (code expects {3}), SSL {4}{5}" -f $DbCheck.server_version, $DbCheck.tables, $DbCheck.schema_version, $DbCheck.code_version, $DbCheck.ssl, $(if ($DbCheck.certificate_verified) { ', certificate verified' } else { ', CERTIFICATE NOT VERIFIED' }))
    if (-not $DbCheck.certificate_verified) { Write-Log 'The database certificate is not being verified. Set DATABASE_SSL=verify and DATABASE_SSL_ROOT_CERT in backend\.env.' 'WARN' }
    $dbOk = $true
} elseif ((Test-Path $envFile) -and -not $Reconfigure) {
    $chk = Invoke-DbHelper @('check')
    Write-Log "Existing settings check: $($chk.Text)"
    if ($chk.Json -and $chk.Json.ok) { $dbOk = $true; $DbCheck = $chk.Json }
}
if (-not $dbOk) {
    Write-Host ''
    Write-Host 'The app needs its own MySQL database and user. Existing databases are not changed.' -ForegroundColor Yellow
    Write-Host 'Enter a MySQL administrator account once (normally root). The password is not shown or saved.' -ForegroundColor Yellow
    $adminUser = Read-Host 'MySQL admin username [root]'
    if (-not $adminUser) { $adminUser = 'root' }
    for ($try = 1; $try -le 3 -and -not $dbOk; $try++) {
        $env:DD_MYSQL_ROOT_PASSWORD = Read-Secret "Password for MySQL user '$adminUser'"
        try {
            $res = (Get-Result $VenvPy @((Join-Path $Root 'scripts\setup_db.py'), 'create', '127.0.0.1', "$MySqlPort", $adminUser)).Text
        } finally {
            Remove-Item Env:\DD_MYSQL_ROOT_PASSWORD -ErrorAction SilentlyContinue
        }
        Write-Log "Database setup result: $res"
        if ($res -match '"ok": true') { $dbOk = $true; $CreatedNow = $true }
        elseif ($res -match 'Access denied') { Write-Log "Wrong username or password (attempt $try of 3)." 'WARN' }
        else { Fail 'Could not set up the database.' 'The MySQL error is in the line above.' }
    }
    if (-not $dbOk) { Fail 'MySQL login failed 3 times.' 'Check the root password (MySQL Workbench can confirm it) and run this again.' }
    $chk = Invoke-DbHelper @('check')
    if ($chk.Json -and $chk.Json.ok) { $DbCheck = $chk.Json }
}
# ---- schema version: startup never migrates unless asked (or the MySQL database was created just now)
$MigrateNow = [bool]$Migrate
if ($DbCheck -and -not $DbCheck.code_version) {
    Write-Log 'Could not read the schema version the code expects; the schema version check was skipped (migrations stay off unless -Migrate).' 'WARN'
}
if ($DbCheck -and $DbCheck.code_version -and -not $DbCheck.schema_current) {
    $empty = (-not $DbCheck.schema_version) -and ([int]$DbCheck.tables -eq 0)
    if ($Migrate) {
        Write-Log "Schema version $($DbCheck.schema_version) will be upgraded to $($DbCheck.code_version) at this start (-Migrate)." 'WARN'
    } elseif ($CreatedNow -or ($empty -and $DbEngine -eq 'mysql')) {
        Write-Log 'New, empty MySQL database: the tables will be created at this start.'
        $MigrateNow = $true
    } else {
        Fail ("The database schema is at version '{0}' but this code expects '{1}'. Nothing was changed." -f $DbCheck.schema_version, $DbCheck.code_version) `
             'Back up the database, then run RUN-APPLICATION.ps1 -Migrate to upgrade the schema.'
    }
}
$Status.migrations = $(if ($MigrateNow) { 'applied at this start' } else { 'off (schema not changed at startup)' })
# Anthropic key: optional, asked once.
$skipMarker = Join-Path $Backend 'data\.anthropic-key-skipped'
$aiOff = (Get-EnvValue 'AI_TRANSLATION_ENABLED') -match '^(false|0|no|off)$'
if ($aiOff) { Write-Log 'AI translation is switched off (AI_TRANSLATION_ENABLED=false); not asking for an Anthropic key.' }
if (-not $aiOff -and -not $NoPause -and -not (Get-EnvValue 'ANTHROPIC_API_KEY') -and (-not (Test-Path $skipMarker) -or $Reconfigure)) {
    Write-Host ''
    Write-Host 'Optional: paste your Anthropic (Claude) API key for Tamil explanations (input hidden).' -ForegroundColor Yellow
    Write-Host 'Press Enter to skip; manual Tamil entry still works and you can add the key later.' -ForegroundColor Yellow
    $env:DD_ANTHROPIC_KEY = Read-Secret 'Anthropic API key'
    try {
        if ($env:DD_ANTHROPIC_KEY) {
            $r = Get-Output $VenvPy @((Join-Path $Root 'scripts\setup_db.py'), 'set-anthropic-key')
            if ($r -match '"ok": true') { Write-Log 'Anthropic API key saved to backend\.env (not shown).' 'OK' } else { Write-Log 'Could not save the Anthropic key.' 'WARN' }
        } else {
            New-Item -ItemType Directory -Force -Path (Split-Path $skipMarker) | Out-Null
            Set-Content -Path $skipMarker -Value (Get-Date).ToString('s')
            Write-Log 'Anthropic key skipped. Add ANTHROPIC_API_KEY=... to backend\.env later and run this again.'
        }
    } finally { Remove-Item Env:\DD_ANTHROPIC_KEY -ErrorAction SilentlyContinue }
}
$Status.anthropic_key = $(if (Get-EnvValue 'ANTHROPIC_API_KEY') { 'configured' } else { 'not set' })
Done ("Database connection works ({0}); backend\.env was {1}." -f $DbEngine, $(if ($CreatedNow) { 'written for the new MySQL database' } else { 'not changed' }))

# ---------------------------------------------------------------- 7. tests
Step 'tests' '7. Automated tests (separate test database)'
$testMarker = Join-Path $Backend 'data\.tests-passed'
if ($SkipTests -or ((Test-Path $testMarker) -and -not $RunTests)) {
    Write-Log 'Tests already passed on this PC; skipping (use -RunTests to run them again).'
    $Status.steps['tests'] = 'skipped'
} else {
    $env:TEST_DATABASE_URL = Get-EnvValue 'TEST_DATABASE_URL'
    if (-not $env:TEST_DATABASE_URL) {
        Write-Log 'No TEST_DATABASE_URL in backend\.env; skipping tests (run with -Reconfigure to create the test database).' 'WARN'
        $Status.steps['tests'] = 'skipped'
    } else {
        Write-Log 'Running tests: login, complaints, photo uploads, Tamil approval, publishing, TV feed, WebSocket ...'
        $code = Invoke-Logged $VenvPy @('-m', 'pytest', '-q', '-p', 'no:cacheprovider') $Backend
        Remove-Item Env:\TEST_DATABASE_URL -ErrorAction SilentlyContinue
        if ($code -eq 0) {
            New-Item -ItemType Directory -Force -Path (Split-Path $testMarker) | Out-Null
            Set-Content -Path $testMarker -Value (Get-Date).ToString('s')
            Done 'All automated tests passed.'
        } else {
            Write-Log 'Some tests failed - details are in the log. Starting the app anyway so you can look.' 'WARN'
            $Status.steps['tests'] = 'failed'
        }
    }
}

# ---------------------------------------------------------------- 8. port
Step 'port' "8. Port $Port"
$owner = Get-PortOwner $Port
if ($owner) {
    Write-Log "Port $Port is used by $($owner.Name) (PID $($owner.Id)): $($owner.CommandLine)" 'WARN'
    if (Test-OurServer $owner.CommandLine) {
        Write-Log 'It is an earlier Defect Display server of this project; restarting it.'
        $parent = (Get-CimInstance Win32_Process -Filter "ProcessId=$($owner.Id)" -ErrorAction SilentlyContinue).ParentProcessId
        Stop-Process -Id $owner.Id -Force
        $pp = Get-CimInstance Win32_Process -Filter "ProcessId=$parent" -ErrorAction SilentlyContinue
        if ($pp -and (Test-OurServer $pp.CommandLine)) { Stop-Process -Id $parent -Force -ErrorAction SilentlyContinue }
    } else {
        if ($NoPause) { Fail "Port $Port is in use by $($owner.Name), which is not this project's server. Nothing was stopped." 'Close that program, or start on another port with -Port.' }
        $ans = Read-Host "Port $Port is used by $($owner.Name). Stop that program so Defect Display can use the port? (Y/N)"
        if ($ans -notmatch '^[Yy]') { Fail "Port $Port is in use by $($owner.Name)." 'Close that program and run this again.' }
        Stop-Process -Id $owner.Id -Force
    }
    Start-Sleep -Seconds 2
    if (Get-PortOwner $Port) { Fail "Port $Port is still in use." 'Restart Windows or close the program using it.' }
}
Done "Port $Port is free."

# ---------------------------------------------------------------- 9. start
Step 'server' "9. Starting the FastAPI server (Uvicorn on 0.0.0.0:$Port)"
$serverLog = Join-Path $Logs $(if ($Port -eq 8000) { 'server.log' } else { "server-$Port.log" })
$serverOut = Join-Path $Logs $(if ($Port -eq 8000) { 'server-output.log' } else { "server-$Port-output.log" })
if (Test-Path $serverLog) { Move-Item $serverLog ($serverLog -replace '\.log$', "-$Stamp-previous.log") -Force }
# The server process gets AUTO_MIGRATE for this start only (backend\.env is not changed).
$oldMigrate = $env:AUTO_MIGRATE
$env:AUTO_MIGRATE = $(if ($MigrateNow) { 'true' } else { 'false' })
Write-Log ("Database: {0} | schema migrations at startup: {1}" -f $DbEngine, $(if ($MigrateNow) { 'ON (this start only)' } else { 'off' }))
try {
    $proc = Start-Process -FilePath $VenvPy -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--host', '0.0.0.0', '--port', "$Port") `
        -WorkingDirectory $Backend -RedirectStandardError $serverLog -RedirectStandardOutput $serverOut -WindowStyle Hidden -PassThru
} finally {
    if ($null -eq $oldMigrate) { Remove-Item Env:\AUTO_MIGRATE -ErrorAction SilentlyContinue } else { $env:AUTO_MIGRATE = $oldMigrate }
}
$pidFile = if ($Port -eq 8000) { 'server.pid' } else { "server-$Port.pid" }
Set-Content -Path (Join-Path $Logs $pidFile) -Value $proc.Id
Write-Log "Server process started (PID $($proc.Id)). Waiting for it to answer ..."
$up = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 1
    if ($proc.HasExited) { break }
    if ((Test-Url "http://127.0.0.1:$Port/api/health") -eq 200) { $up = $true; break }
}
if (-not $up) {
    $tail = if (Test-Path $serverLog) { (Get-Content $serverLog -Tail 30) -join "`n" } else { '' }
    Add-Content -Path $LogFile -Value "---- server.log (last 30 lines) ----`n$tail" -Encoding UTF8
    Write-Host $tail -ForegroundColor DarkGray
    Fail 'The server did not start.' "The server error is shown above and in $serverLog."
}
Done "Server is running (PID $($proc.Id))."

# ---------------------------------------------------------------- 10. verify
Step 'verify' '10. Verifying the running application'
$code = Invoke-Logged $VenvPy @((Join-Path $Root 'scripts\verify.py'), "http://127.0.0.1:$Port")
Get-Content (Join-Path $Logs 'verify-report.txt') | ForEach-Object { Write-Host "  $_" }
if ($code -ne 0) { Fail 'Some live checks failed.' "See logs\verify-report.txt and $serverLog." }
$info = Get-Output $VenvPy @((Join-Path $Root 'scripts\setup_db.py'), 'info')
Write-Log "Database tables: $info"
Done 'Admin, TV display, API docs, database and live updates all respond.'

# ---------------------------------------------------------------- finish
$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' -and $_.PrefixOrigin -ne 'WellKnown' } | Select-Object -ExpandProperty IPAddress
$Status.result = 'running'
$Status.server_pid = $proc.Id
$Status.urls = @{ admin = "http://localhost:$Port/admin"; display = "http://localhost:$Port/display"; docs = "http://localhost:$Port/docs" }
$Status.lan_ips = @($ips)
Save-Status
Write-Host ''
Write-Host '============================================================' -ForegroundColor Green
Write-Host '  Defect Display is running' -ForegroundColor Green
Write-Host ("  Database:    {0}{1}" -f $(if ($DbEngine -eq 'postgresql') { 'PostgreSQL' } else { 'MySQL' }), $(if ($DbCheck -and $DbCheck.certificate_verified) { ' (SSL certificate verified)' } else { '' })) -ForegroundColor Green
Write-Host "  Admin:       http://localhost:$Port/admin" -ForegroundColor Green
Write-Host "  TV display:  http://localhost:$Port/display" -ForegroundColor Green
Write-Host "  API docs:    http://localhost:$Port/docs" -ForegroundColor Green
foreach ($ip in $ips) { Write-Host "  TVs on your network: http://$($ip):$Port/display" -ForegroundColor Green }
Write-Host '  First sign-in: admin / admin123 (you will be asked to set a new password)' -ForegroundColor Green
Write-Host '  The server keeps running after you close this window.' -ForegroundColor Green
Write-Host $(if ($Port -eq 8000) { '  To stop it: double-click STOP-APPLICATION.bat' } else { "  To stop it: STOP-APPLICATION.bat -Port $Port" }) -ForegroundColor Green
Write-Host '============================================================' -ForegroundColor Green
if (-not $NoBrowser) {
    $chrome = @("$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe", "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($chrome) { Start-Process $chrome @("http://localhost:$Port/admin", "http://localhost:$Port/display") }
    else { Start-Process "http://localhost:$Port/admin" }
}
if (-not $NoPause) { Read-Host 'Press Enter to close this window' }
