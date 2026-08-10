# DocFlow 开发环境启动脚本
# 用法: .\scripts\start_dev.ps1
#
# 功能:
#   1. 读取 .env 中 API_PORT 作为期望端口
#   2. 检测端口是否可用，不可用则自动找空闲端口
#   3. 同步更新前端 .env.local 中的 VITE_DOCFLOW_API_BASE_URL
#   4. 启动后端 (uvicorn) 和前端 (vite dev)
#
# 避免因端口冲突导致前后端端口不一致的问题。

param(
    [switch]$BackendOnly,
    [switch]$FrontendOnly
)

$ErrorActionPreference = "Stop"
$ROOT = Split-Path -Parent (Split-Path -Parent $PSCommandPath)

Write-Host "═══════════════════════════════════════════════" -ForegroundColor Cyan
Write-Host "  DocFlow 开发环境启动器" -ForegroundColor Cyan
Write-Host "═══════════════════════════════════════════════" -ForegroundColor Cyan

# ── 1. 加载 .env 获取期望端口 ──────────────────────────────────────────
$envFile = Join-Path $ROOT ".env"
$desiredPort = 8000
if (Test-Path $envFile) {
    Get-Content $envFile -Encoding UTF8 | ForEach-Object {
        if ($_ -match '^\s*API_PORT\s*=\s*(\d+)') {
            $desiredPort = [int]$matches[1]
        }
    }
}
Write-Host "期望端口: $desiredPort (来自 .env)" -ForegroundColor Gray

# ── 2. 检测端口可用性 ──────────────────────────────────────────────────
function Test-PortAvailable {
    param([int]$Port)
    try {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Any, $Port)
        $listener.Start()
        $listener.Stop()
        return $true
    } catch {
        return $false
    }
}

function Find-AvailablePort {
    param([int]$StartPort)
    for ($p = $StartPort; $p -lt $StartPort + 100; $p++) {
        if (Test-PortAvailable $p) {
            return $p
        }
    }
    throw "无法在 $StartPort ~ $($StartPort+99) 范围内找到可用端口"
}

$actualPort = $desiredPort
if (-not (Test-PortAvailable $desiredPort)) {
    Write-Host "⚠ 端口 $desiredPort 已被占用，正在查找可用端口..." -ForegroundColor Yellow
    $actualPort = Find-AvailablePort $desiredPort
    Write-Host "  找到可用端口: $actualPort" -ForegroundColor Green
} else {
    Write-Host "✓ 端口 $actualPort 可用" -ForegroundColor Green
}

# ── 3. 同步前端配置 ────────────────────────────────────────────────────
$frontendEnvLocal = Join-Path $ROOT "frontend\.env.local"
$frontendApiUrl = "http://127.0.0.1:$actualPort"

# 读取或创建 .env.local
$envContent = ""
if (Test-Path $frontendEnvLocal) {
    $envContent = [IO.File]::ReadAllText($frontendEnvLocal, [Text.Encoding]::UTF8)
}

if ($envContent -match 'VITE_DOCFLOW_API_BASE_URL\s*=') {
    $envContent = $envContent -replace 'VITE_DOCFLOW_API_BASE_URL\s*=.*', "VITE_DOCFLOW_API_BASE_URL=$frontendApiUrl"
} else {
    $envContent += "`nVITE_DOCFLOW_API_BASE_URL=$frontendApiUrl`n"
}

[IO.File]::WriteAllText($frontendEnvLocal, $envContent.TrimEnd() + "`n", [Text.Encoding]::UTF8)
Write-Host "✓ 前端 .env.local 已同步: VITE_DOCFLOW_API_BASE_URL=$frontendApiUrl" -ForegroundColor Green

# ── 4. 激活虚拟环境 ────────────────────────────────────────────────────
$venvActivate = Join-Path $ROOT ".venv\Scripts\Activate.ps1"
if (-not (Test-Path $venvActivate)) {
    Write-Host "✗ 虚拟环境未找到: $venvActivate" -ForegroundColor Red
    Write-Host "  请先运行: python -m venv .venv && .venv\Scripts\pip install -r requirements.txt" -ForegroundColor Yellow
    exit 1
}

# ── 5. 启动服务 ────────────────────────────────────────────────────────
$startBackend = -not $FrontendOnly
$startFrontend = -not $BackendOnly

Write-Host ""
Write-Host "───────────────────────────────────────────────" -ForegroundColor Cyan
Write-Host "  启动服务" -ForegroundColor Cyan
Write-Host "───────────────────────────────────────────────" -ForegroundColor Cyan
Write-Host "  后端: http://localhost:$actualPort (FastAPI)" -ForegroundColor White
Write-Host "  前端: http://localhost:5173 (Vite)" -ForegroundColor White
Write-Host "  API文档: http://localhost:$actualPort/docs" -ForegroundColor White
Write-Host "───────────────────────────────────────────────" -ForegroundColor Cyan
Write-Host ""

if ($startBackend -and $startFrontend) {
    Write-Host "启动后端和前端（分别在独立窗口）..." -ForegroundColor Green
    
    $backendCmd = "cd '$ROOT'; .venv\Scripts\python -m uvicorn api.main:app --host 0.0.0.0 --port $actualPort --reload"
    $frontendCmd = "cd '$ROOT\frontend'; npm run dev"
    
    Start-Process powershell -ArgumentList "-NoExit", "-Command", $backendCmd
    Start-Process powershell -ArgumentList "-NoExit", "-Command", $frontendCmd
    
    Write-Host "✓ 后端窗口已启动 (端口 $actualPort)" -ForegroundColor Green
    Write-Host "✓ 前端窗口已启动 (端口 5173)" -ForegroundColor Green
}
elseif ($startBackend) {
    Write-Host "仅启动后端..." -ForegroundColor Green
    & "$ROOT\.venv\Scripts\python.exe" -m uvicorn api.main:app --host 0.0.0.0 --port $actualPort --reload
}
elseif ($startFrontend) {
    Write-Host "仅启动前端..." -ForegroundColor Green
    Push-Location "$ROOT\frontend"
    try {
        npm run dev
    } finally {
        Pop-Location
    }
}

Write-Host ""
Write-Host "═══════════════════════════════════════════════" -ForegroundColor Cyan
Write-Host "  DocFlow 启动完成" -ForegroundColor Cyan
Write-Host "═══════════════════════════════════════════════" -ForegroundColor Cyan
