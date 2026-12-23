param(
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$Host.UI.RawUI.WindowTitle = "CamelTv AI 测试 Agent 一键启动"

$Worktree    = "F:\CamelTv\worktrees\codex-sports-qa-agent"
$BackendDir  = Join-Path $Worktree "test-platform-v2\backend"
$FrontendDir = Join-Path $Worktree "test-platform-v2\frontend"
$PythonExe   = "F:\CamelTv\.venv312\Scripts\python.exe"

$NodeCandidates = @(
    "C:\Users\xiaoxiang\.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin\node.exe",
    "F:\CamelTv\.venv312\Lib\site-packages\playwright\driver\node.exe",
    "C:\Program Files\nodejs\node.exe"
)
$NodeExe = $NodeCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  CamelTv 资深测试 AI Agent (v4 · 5页工作台) 一键启动" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "工作目录: $Worktree"

if (-not (Test-Path $PythonExe)) {
    Write-Host "[错误] 未找到 Python 环境: $PythonExe" -ForegroundColor Red
    exit 1
}
if (-not $NodeExe) {
    Write-Host "[错误] 未找到 Node.js 运行时，请检查 Node 安装路径。" -ForegroundColor Red
    exit 1
}
$NodeDir = Split-Path -Parent $NodeExe
Write-Host "Python  : $PythonExe"
Write-Host "Node.js : $NodeExe"

function Test-PortListening([int]$Port) {
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    return [bool]$conn
}

# 1. Start Backend (127.0.0.1:8000)
if (Test-PortListening 8000) {
    Write-Host "[跳过] 后端已在 8000 端口运行。" -ForegroundColor Yellow
} else {
    Write-Host "[启动] 正在新窗口启动 FastAPI 后端 (http://127.0.0.1:8000)..." -ForegroundColor Green
    $beCmd = @"
`$Host.UI.RawUI.WindowTitle = 'CamelTv-Backend (8000)'
`$env:PYTHONIOENCODING = 'utf-8'
`$env:PATH = '$NodeDir;' + `$env:PATH
Set-Location '$BackendDir'
& '$PythonExe' -m uvicorn app.main:app --host 127.0.0.1 --port 8000
"@
    $beEnc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($beCmd))
    Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $beEnc)
}

# 2. Start Frontend (127.0.0.1:5173)
if (Test-PortListening 5173) {
    Write-Host "[跳过] 前端已在 5173 端口运行。" -ForegroundColor Yellow
} else {
    Write-Host "[启动] 正在新窗口启动 Vite 前端 (http://127.0.0.1:5173)..." -ForegroundColor Green
    $feCmd = @"
`$Host.UI.RawUI.WindowTitle = 'CamelTv-Frontend (5173)'
`$env:PATH = '$NodeDir;' + `$env:PATH
`$env:NODE_OPTIONS = '--max-old-space-size=4096'
`$env:VITE_DEV_PORT = '5173'
`$env:VITE_PROXY_TARGET = 'http://127.0.0.1:8000'
Set-Location '$FrontendDir'
& '$NodeExe' '.\node_modules\vite\bin\vite.js' --config vite.config.ts --host 127.0.0.1 --port 5173 --strictPort
"@
    $feEnc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($feCmd))
    Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $feEnc)
}

# 3. Wait for both services to be healthy
Write-Host "[等待] 正在检测前后端服务就绪状态（最多 45 秒）..."
$beReady = $false
$feReady = $false
for ($i = 0; $i -lt 45; $i++) {
    if (-not $beReady) {
        try {
            $r = Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -UseBasicParsing -TimeoutSec 2
            if ($r.StatusCode -eq 200) { $beReady = $true }
        } catch {}
    }
    if (-not $feReady) {
        try {
            $r2 = Invoke-WebRequest -Uri "http://127.0.0.1:5173/" -UseBasicParsing -TimeoutSec 2
            if ($r2.StatusCode -eq 200) { $feReady = $true }
        } catch {}
    }
    if ($beReady -and $feReady) { break }
    Start-Sleep -Seconds 1
}

Write-Host ""
if ($beReady -and $feReady) {
    Write-Host "[成功] 前后端全部启动就绪！" -ForegroundColor Green
    Write-Host "  前端工作台 : http://127.0.0.1:5173/" -ForegroundColor Cyan
    Write-Host "  后端 Swagger: http://127.0.0.1:8000/docs" -ForegroundColor Cyan
    Write-Host "  关闭服务   : 直接关闭弹出的 CamelTv-Backend 和 CamelTv-Frontend 两个窗口即可。"
    if (-not $NoBrowser) {
        Start-Process "http://127.0.0.1:5173/"
    }
    Start-Sleep -Seconds 3
    exit 0
} else {
    Write-Host "[警告] 启动超时: 后端就绪=$beReady, 前端就绪=$feReady" -ForegroundColor Yellow
    Write-Host "请查看弹出的 CamelTv-Backend / CamelTv-Frontend 窗口日志排查原因。" -ForegroundColor Yellow
    exit 1
}
