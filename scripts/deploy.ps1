<#
.SYNOPSIS
    Parenting-KB Windows 一键部署脚本 (Docker Desktop / WSL2 GPU)
.DESCRIPTION
    自动完成：环境与 GPU 校验 -> 生成 .env -> 下载本地模型 -> 拉取镜像 -> 启动 5 容器 -> 健康探活 -> 打开 Web 控制台。
#>
param(
    [switch]$SkipModels,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Parenting-KB 本地育儿知识库 & AI 问诊助手 一键部署 (Windows)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. 检查 Docker 与 Docker Compose
Write-Host "`n[1/6] 检查 Docker 与 GPU 环境..." -ForegroundColor Yellow
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Write-Host "[ERROR] 未检测到 docker 命令。请先安装 Docker Desktop（启用 WSL2 后端）后重试。" -ForegroundColor Red
    exit 1
}
docker compose version | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERROR] docker compose 不可用，请升级 Docker Desktop。" -ForegroundColor Red
    exit 1
}
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $gpuInfo = nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | Select-Object -First 1
    Write-Host "[ OK ] 检测到 NVIDIA GPU: $gpuInfo" -ForegroundColor Green
} else {
    Write-Host "[WARN] 未检测到 nvidia-smi，GPU 加速容器可能无法启动。" -ForegroundColor DarkYellow
}

# 2. 生成或校验 .env
Write-Host "`n[2/6] 初始化 .env 配置文件..." -ForegroundColor Yellow
$EnvFile = Join-Path $ProjectRoot ".env"
if (-not (Test-Path $EnvFile)) {
    Copy-Item (Join-Path $ProjectRoot ".env.example") $EnvFile
    Add-Content -Path $EnvFile -Value "`nINFINITY_EMBEDDING_PATH=/data/models/embedding/Qwen/Qwen3-Embedding-0.6B"
    Add-Content -Path $EnvFile -Value "INFINITY_RERANKER_PATH=/data/models/reranking/BAAI/bge-reranker-v2-m3"
    Write-Host "[ OK ] 已从 .env.example 生成 .env（默认启用本地 ModelScope 离线模型路径）" -ForegroundColor Green
} else {
    Write-Host "[SKIP] 已存在 .env，保留现有配置。" -ForegroundColor Green
}

# 3. 下载本地模型 (ModelScope)
Write-Host "`n[3/6] 检查并拉取本地模型（Embedding + Reranker + Qwen3-8B-Q4_K_M）..." -ForegroundColor Yellow
if (-not $SkipModels) {
    $PyExe = if (Test-Path (Join-Path $ProjectRoot ".venv\Scripts\python.exe")) {
        Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        "python"
    } else {
        Write-Host "[ERROR] 未检测到 Python 3，请安装 Python 3.11+ 或传入 -SkipModels 手动放置模型。" -ForegroundColor Red
        exit 1
    }
    & $PyExe (Join-Path $PSScriptRoot "download_models.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] 模型下载失败，请检查网络连接后重试。" -ForegroundColor Red
        exit 1
    }
} else {
    Write-Host "[SKIP] 已指定 -SkipModels，跳过模型下载。" -ForegroundColor DarkYellow
}

# 4. 预拉取 llama.cpp CUDA 镜像（带国内南京大学 GHCR 镜像源自动回退）
Write-Host "`n[4/6] 检查 llama.cpp CUDA 推理镜像..." -ForegroundColor Yellow
$LlmImage = "ghcr.io/ggml-org/llama.cpp:server-cuda"
$existingImg = docker images -q $LlmImage
if (-not $existingImg) {
    Write-Host "[INFO] 尝试从国内镜像 ghcr.nju.edu.cn 加速拉取 $LlmImage ..." -ForegroundColor Cyan
    docker pull ghcr.nju.edu.cn/ggml-org/llama.cpp:server-cuda
    if ($LASTEXITCODE -eq 0) {
        docker tag ghcr.nju.edu.cn/ggml-org/llama.cpp:server-cuda $LlmImage
    } else {
        Write-Host "[INFO] 回退至官方源拉取 $LlmImage ..." -ForegroundColor DarkYellow
        docker pull $LlmImage
    }
} else {
    Write-Host "[SKIP] 本地已存在 $LlmImage" -ForegroundColor Green
}

# 5. 构建并启动 5 容器全栈
Write-Host "`n[5/6] 启动 Docker Compose 全栈服务（qdrant / infinity / llm / kb-server / kb-agent）..." -ForegroundColor Yellow
docker compose up -d --build
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERROR] docker compose 启动失败，请检查端口占用（6333/7997/8081/8088/8090）或查看日志。" -ForegroundColor Red
    exit 1
}

# 6. 健康探活
Write-Host "`n[6/6] 等待服务就绪（首次加载模型约需 30~90 秒）..." -ForegroundColor Yellow
$ready = $false
for ($i = 1; $i -le 45; $i++) {
    Start-Sleep -Seconds 3
    try {
        $h1 = Invoke-RestMethod -Uri "http://localhost:8088/health" -TimeoutSec 3
        $h2 = Invoke-RestMethod -Uri "http://localhost:8090/health" -TimeoutSec 3
        if ($h1.status -eq "ok" -and $h2.status -eq "ok") {
            $ready = $true
            break
        }
        Write-Host "  [$i/45] 等待模型加载: kb-server=$($h1.status), kb-agent=$($h2.status)" -ForegroundColor DarkGray
    } catch {
        Write-Host "  [$i/45] 服务启动中..." -ForegroundColor DarkGray
    }
}

Write-Host "`n============================================================" -ForegroundColor Green
if ($ready) {
    Write-Host "  [SUCCESS] Parenting-KB 全栈已就绪！" -ForegroundColor Green
} else {
    Write-Host "  [WARN] 容器已启动，但部分模型仍在加载，请稍后刷新页面或执行 docker compose logs -f 查看。" -ForegroundColor Yellow
}
Write-Host "  育儿问答台 (/chat) : http://localhost:8090/" -ForegroundColor Cyan
Write-Host "  管理控制台 (/admin): http://localhost:8088/admin" -ForegroundColor Cyan
Write-Host "  MCP SSE 接入点     : http://localhost:8088/mcp/sse" -ForegroundColor Cyan
Write-Host "  初始账号           : willis (管理员) / nami (成员)，初密 123456（首次登录需改密）" -ForegroundColor White
Write-Host "============================================================" -ForegroundColor Green

if (-not $NoBrowser) {
    Start-Process "http://localhost:8090/"
    Start-Process "http://localhost:8088/admin"
}
