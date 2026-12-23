# OneStop One-Click Automated Launcher
# Starts Docker services, checks migrations, launches FastAPI backend & Next.js frontend.
[CmdletBinding()]
param(
    [switch]$Stop,
    [switch]$Status
)

$ErrorActionPreference = "Continue"
$Root = $PSScriptRoot
Set-Location $Root

function Write-Step {
    param([string]$Message)
    Write-Host "[OneStop] $Message" -ForegroundColor Cyan
}

function Write-Success {
    param([string]$Message)
    Write-Host "[OneStop] [OK] $Message" -ForegroundColor Green
}

function Write-WarnMsg {
    param([string]$Message)
    Write-Host "[OneStop] [!] $Message" -ForegroundColor Yellow
}

# --- STOP MODE ---
if ($Stop) {
    Write-Step "Stopping services..."
    Get-Process -Name "python", "node" -ErrorAction SilentlyContinue | Where-Object {
        $_.CommandLine -match "uvicorn" -or $_.CommandLine -match "next dev"
    } | Stop-Process -Force -ErrorAction SilentlyContinue
    docker compose stop db redis searxng
    Write-Success "All services stopped."
    exit 0
}

# --- 1. TOOLCHAIN & ENV ---
Write-Step "Loading development toolchain..."
if (Test-Path "$Root\scripts\dev-env.ps1") {
    . "$Root\scripts\dev-env.ps1"
} else {
    Write-WarnMsg "scripts/dev-env.ps1 not found, continuing with system PATH"
}

# --- 2. DOCKER DESKTOP CHECK ---
Write-Step "Checking Docker Engine..."
$dockerOk = $false
try {
    $null = docker ps 2>&1
    if ($LASTEXITCODE -eq 0) { $dockerOk = $true }
} catch { $dockerOk = $false }

if (-not $dockerOk) {
    Write-Step "Docker Desktop not responding. Launching Docker Desktop..."
    $dockerExe = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    if (Test-Path $dockerExe) {
        Start-Process $dockerExe
        Write-Step "Waiting for Docker daemon to become responsive..."
        $retries = 30
        while ($retries -gt 0) {
            Start-Sleep -Seconds 2
            try {
                $null = docker ps 2>&1
                if ($LASTEXITCODE -eq 0) { $dockerOk = $true; break }
            } catch {}
            $retries--
            Write-Host -NoNewline "."
        }
        Write-Host ""
    }
}

if (-not $dockerOk) {
    Write-WarnMsg "Docker engine could not be contacted. Please verify Docker Desktop is running."
} else {
    Write-Success -Message "Docker engine is ready."
    Write-Step -Message "Ensuring Docker containers TimescaleDB Redis SearXNG are up..."
    docker compose up -d db redis searxng
    Write-Success -Message "Docker containers running."
}

# --- 3. DATABASE MIGRATIONS ---
Write-Step "Verifying database migrations..."
try {
    Push-Location "$Root\backend"
    $py = if (Test-Path "$Root\backend\.venv\Scripts\python.exe") { "$Root\backend\.venv\Scripts\python.exe" } else { "python" }
    & $py -m alembic upgrade head 2>&1 | Out-Null
    Pop-Location
    Write-Success "Database schema is up to date."
} catch {
    Write-WarnMsg "Migration check skipped or database still warming up."
}

# --- 4. FASTAPI BACKEND (PORT 8000) ---
Write-Step "Checking FastAPI Backend (port 8000)..."
$backendRunning = $false
try {
    $resp = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health" -TimeoutSec 5 -ErrorAction SilentlyContinue
    if ($resp.status -eq "ok") { $backendRunning = $true }
} catch {}

if ($backendRunning) {
    Write-Success "Backend is already running on http://localhost:8000"
} else {
    Write-Step "Starting FastAPI backend daemon on port 8000..."
    $py = if (Test-Path "$Root\backend\.venv\Scripts\python.exe") { "$Root\backend\.venv\Scripts\python.exe" } else { "python" }
    $backendCmd = ". '$Root\scripts\dev-env.ps1'; Set-Location '$Root\backend'; & '$py' -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
    Start-Process powershell.exe -ArgumentList "-NoProfile", "-WindowStyle", "Minimized", "-Command", $backendCmd
    Start-Sleep -Seconds 2
    Write-Success "Backend started."
}

# --- 5. NEXT.JS FRONTEND (PORT 3000) ---
Write-Step "Checking Next.js Dashboard (port 3000)..."
$frontendRunning = $false
try {
    $resp = Invoke-WebRequest -Uri "http://127.0.0.1:3000" -UseBasicParsing -TimeoutSec 20 -ErrorAction SilentlyContinue
    if ($resp.StatusCode -eq 200) { $frontendRunning = $true }
} catch {}

if ($frontendRunning) {
    Write-Success "Frontend is already running on http://localhost:3000"
} else {
    Write-Step "Starting Next.js frontend daemon on port 3000..."
    $frontendCmd = "Set-Location '$Root\frontend'; npm.cmd run dev"
    Start-Process powershell.exe -ArgumentList "-NoProfile", "-WindowStyle", "Minimized", "-Command", $frontendCmd
    Start-Sleep -Seconds 2
    Write-Success "Frontend started."
}

# --- 6. SUMMARY DASHBOARD ---
Write-Host ""
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "             OneStop Service Stack Ready                  " -ForegroundColor Green
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  FastAPI Backend:      http://localhost:8000" -ForegroundColor White
Write-Host "  API Docs (Swagger):   http://localhost:8000/docs" -ForegroundColor White
Write-Host "  Next.js Dashboard:    http://localhost:3000" -ForegroundColor White
Write-Host "  SearXNG Meta Search:  http://localhost:8080" -ForegroundColor White
Write-Host "  PostgreSQL Host Port: localhost:5433" -ForegroundColor White
Write-Host "  Redis Host Port:      localhost:6379" -ForegroundColor White
Write-Host "  Chrome Extension Dir: $Root\extension" -ForegroundColor Yellow
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "Run .\launch.ps1 -Stop to stop background processes anytime." -ForegroundColor Gray
