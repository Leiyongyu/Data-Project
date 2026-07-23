$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$runtimeDir = Join-Path $projectRoot ".run"
$frontendDir = Join-Path $projectRoot "frontend"
$pythonExe = Join-Path $projectRoot ".venv\Scripts\python.exe"
$backendPidFile = Join-Path $runtimeDir "backend.pid"
$frontendPidFile = Join-Path $runtimeDir "frontend.pid"
$frontendPort = 5174

New-Item -ItemType Directory -Path $runtimeDir -Force | Out-Null

function Stop-ProcessTreeFromFile {
    param([string]$PidFile, [string]$ServiceName)

    if (-not (Test-Path -LiteralPath $PidFile)) {
        return
    }

    $savedPid = Get-Content -LiteralPath $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($savedPid -match '^\d+$' -and (Get-Process -Id ([int]$savedPid) -ErrorAction SilentlyContinue)) {
        Write-Host "Stopping ${ServiceName} (PID $savedPid)..." -ForegroundColor Yellow
        & taskkill.exe /PID $savedPid /T /F 2>$null | Out-Null
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
}

function Stop-ProjectListener {
    param([int]$Port, [string]$ServiceName)

    $listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    foreach ($listener in $listeners) {
        $processId = [int]$listener.OwningProcess
        $processInfo = Get-CimInstance Win32_Process -Filter "ProcessId = $processId" -ErrorAction SilentlyContinue
        $commandLine = [string]$processInfo.CommandLine
        if ($commandLine.Contains($projectRoot) -or $commandLine.Contains("backend.main:app")) {
            Write-Host "Stopping stale ${ServiceName} process (PID $processId)..." -ForegroundColor Yellow
            & taskkill.exe /PID $processId /T /F 2>$null | Out-Null
        } else {
            throw "Port $Port is occupied by another program (PID $processId). No unrelated process was stopped."
        }
    }
}

function Wait-HttpReady {
    param([string]$Url, [string]$ServiceName, [int]$Attempts = 30)

    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        try {
            $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2
            if ($response.StatusCode -ge 200 -and $response.StatusCode -lt 500) {
                Write-Host "${ServiceName} is ready: $Url" -ForegroundColor Green
                return $true
            }
        } catch {
            Start-Sleep -Milliseconds 700
        }
    }
    Write-Host "${ServiceName} is not ready. Check the log files in .run." -ForegroundColor Red
    return $false
}

if (-not (Test-Path -LiteralPath $pythonExe)) {
    throw "Python virtual environment was not found: $pythonExe"
}
if (-not (Test-Path -LiteralPath (Join-Path $frontendDir "node_modules"))) {
    throw "Frontend dependencies are missing. Run npm install in the frontend directory first."
}
$npmCommand = Get-Command npm.cmd -ErrorAction Stop

Write-Host "`n=== Restarting Date-Project ===" -ForegroundColor Cyan
Stop-ProcessTreeFromFile -PidFile $backendPidFile -ServiceName "backend"
Stop-ProcessTreeFromFile -PidFile $frontendPidFile -ServiceName "frontend"
Start-Sleep -Milliseconds 600
Stop-ProjectListener -Port 8000 -ServiceName "backend"
Stop-ProjectListener -Port $frontendPort -ServiceName "frontend"

$backendProcess = Start-Process `
    -FilePath $pythonExe `
    -ArgumentList "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--reload" `
    -WorkingDirectory $projectRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $runtimeDir "backend.log") `
    -RedirectStandardError (Join-Path $runtimeDir "backend-error.log") `
    -PassThru
$backendProcess.Id | Set-Content -LiteralPath $backendPidFile -Encoding ascii

$frontendProcess = Start-Process `
    -FilePath $npmCommand.Source `
    -ArgumentList "run", "dev", "--", "--port", "$frontendPort", "--strictPort" `
    -WorkingDirectory $frontendDir `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $runtimeDir "frontend.log") `
    -RedirectStandardError (Join-Path $runtimeDir "frontend-error.log") `
    -PassThru
$frontendProcess.Id | Set-Content -LiteralPath $frontendPidFile -Encoding ascii

Write-Host "Backend started, PID: $($backendProcess.Id)" -ForegroundColor DarkGray
Write-Host "Frontend started, PID: $($frontendProcess.Id)" -ForegroundColor DarkGray

$backendReady = Wait-HttpReady -Url "http://127.0.0.1:8000/api/health" -ServiceName "Backend"
$frontendReady = Wait-HttpReady -Url "http://127.0.0.1:$frontendPort" -ServiceName "Frontend"

if (-not ($backendReady -and $frontendReady)) {
    exit 1
}

Write-Host "`nRestart complete. Open: http://localhost:$frontendPort" -ForegroundColor Cyan
