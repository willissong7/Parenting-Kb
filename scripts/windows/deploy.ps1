<#
.SYNOPSIS
    Parenting-KB Windows 一键部署脚本（自动兼容 Docker Desktop 与 WSL2 原生 Docker）
.DESCRIPTION
    完整执行流程：
      1. 自动检测运行模式：优先使用宿主机 Docker Desktop；若未安装则自动回退至 WSL2 内 Docker Engine
      2. 检测 NVIDIA GPU 可用性
      3. 从 .env.example 初始化 .env（默认启用 data/models/ 离线模型路径）
      4. 调用 scripts/common/download_models.py 从 ModelScope 拉取 3 个本地模型（幂等跳过）
      5. 预拉取 llama.cpp CUDA 镜像（优先南京大学 GHCR 国内镜像加速，失败自动回退官方源）
      6. 执行 docker compose up -d --build 启动 5 容器全栈
      7. 轮询 :8088/health 与 :8090/health 探活，并自动打开 /chat 与 /admin 页面
.PARAMETER SkipModels
    跳过模型下载（适合已手动放好 data/models/ 的场景）
.PARAMETER NoBrowser
    部署完成后不自动弹出浏览器
.PARAMETER WslDistro
    当宿主机未安装 Docker Desktop 时，指定回退使用的 WSL2 发行版名称（默认 Ubuntu-24.04）
#>
param(
    [switch]$SkipModels,
    [switch]$NoBrowser,
    [string]$WslDistro = "Ubuntu-24.04"
)

$ErrorActionPreference = "Stop"

# 定位项目根目录（当前脚本位于 scripts/windows/，向上两级即仓库根目录）
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $ProjectRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Parenting-KB 本地育儿知识库 & AI 问诊助手 一键部署 (Windows)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# ------------------------------------------------------------
# 1. 检测 Docker 运行形态（Docker Desktop vs WSL2 原生 Docker）
# ------------------------------------------------------------
Write-Host "`n[1/6] 检查 Docker 与 GPU 环境..." -ForegroundColor Yellow
$UseWslDocker = $false
$WslProjectPath = ""

if (Get-Command docker -ErrorAction SilentlyContinue) {
    # 场景 A：Windows 宿主机已安装 Docker Desktop
    docker compose version | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] docker compose 不可用，请确认 Docker Desktop 已启动并升级至最新版。" -ForegroundColor Red
        exit 1
    }
    Write-Host "[ OK ] 检测到宿主机 Docker Desktop。" -ForegroundColor Green
} elseif (Get-Command wsl -ErrorAction SilentlyContinue) {
    # 场景 B：宿主机无 Docker Desktop，自动探测 WSL2 内的原生 Docker Engine
    wsl -d $WslDistro -u root -- docker compose version 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] 未检测到 Docker Desktop，且 WSL2 ($WslDistro) 内也未检测到 docker compose。" -ForegroundColor Red
        Write-Host "        请参考 scripts\windows\deploy_windows.md 安装 Docker Desktop 或在 WSL2 中安装 Docker Engine。" -ForegroundColor Yellow
        exit 1
    }
    $UseWslDocker = $true
    # 将 Windows 路径（如 E:\Gitee\parenting-kb）转换为 WSL2 挂载路径（/mnt/e/Gitee/parenting-kb）
    $drive = $ProjectRoot.Substring(0, 1).ToLower()
    $rest = $ProjectRoot.Substring(2).Replace("\", "/")
    $WslProjectPath = "/mnt/$drive$rest"
    Write-Host "[ OK ] 宿主机无 Docker Desktop，已自动切换为 WSL2 ($WslDistro) 原生 Docker 模式。" -ForegroundColor Green
    Write-Host "       WSL2 挂载路径: $WslProjectPath" -ForegroundColor DarkGray
} else {
    Write-Host "[ERROR] 既未检测到 Docker Desktop，也未检测到 WSL2，请先完成基础环境安装。" -ForegroundColor Red
    exit 1
}

# 检测 NVIDIA GPU 驱动状态
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $gpuInfo = nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | Select-Object -First 1
    Write-Host "[ OK ] 检测到 NVIDIA GPU: $gpuInfo" -ForegroundColor Green
} else {
    Write-Host "[WARN] 未检测到 nvidia-smi，GPU 加速容器可能无法启动。" -ForegroundColor DarkYellow
}

# 辅助函数：根据运行模式在宿主机或 WSL2 中执行 Docker 命令
function Invoke-DockerCmd {
    param([string]$Cmd)
    if ($UseWslDocker) {
        wsl -d $WslDistro -u root -- bash -c "cd '$WslProjectPath' && $Cmd"
    } else {
        Invoke-Expression $Cmd
    }
}

# ------------------------------------------------------------
# 2. 生成或复用 .env 配置文件
# ------------------------------------------------------------
Write-Host "`n[2/6] 初始化 .env 配置文件..." -ForegroundColor Yellow
$EnvFile = Join-Path $ProjectRoot ".env"
if (-not (Test-Path $EnvFile)) {
    Copy-Item (Join-Path $ProjectRoot ".env.example") $EnvFile
    # 写入离线 ModelScope 模型标准路径（按 能力大类/厂商/模型名 组织）
    Add-Content -Path $EnvFile -Value "`nINFINITY_EMBEDDING_PATH=/data/models/embedding/Qwen/Qwen3-Embedding-0.6B"
    Add-Content -Path $EnvFile -Value "INFINITY_RERANKER_PATH=/data/models/reranking/BAAI/bge-reranker-v2-m3"
    Write-Host "[ OK ] 已从 .env.example 生成 .env（默认启用本地离线模型路径）" -ForegroundColor Green
} else {
    Write-Host "[SKIP] 已存在 .env，保留现有配置。" -ForegroundColor Green
}

# ------------------------------------------------------------
# 3. 从 ModelScope 幂等下载 3 个本地模型（已存在则自动跳过）
# ------------------------------------------------------------
Write-Host "`n[3/6] 检查并拉取本地模型（Embedding + Reranker + Qwen3-8B-Q4_K_M）..." -ForegroundColor Yellow
if (-not $SkipModels) {
    $PyExe = if (Test-Path (Join-Path $ProjectRoot ".venv\Scripts\python.exe")) {
        Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        "python"
    } else {
        Write-Host "[ERROR] 未检测到 Python 3，请安装 Python 3.10+ 或传入 -SkipModels 手动放置模型。" -ForegroundColor Red
        exit 1
    }
    & $PyExe (Join-Path $ProjectRoot "scripts\common\download_models.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERROR] 模型下载失败，请检查网络连接后重试。" -ForegroundColor Red
        exit 1
    }
} else {
    Write-Host "[SKIP] 已指定 -SkipModels，跳过模型下载。" -ForegroundColor DarkYellow
}

# ------------------------------------------------------------
# 4. 预拉取 llama.cpp CUDA 镜像（带国内南京大学 GHCR 镜像源自动加速）
# ------------------------------------------------------------
Write-Host "`n[4/6] 检查 llama.cpp CUDA 推理镜像..." -ForegroundColor Yellow
$LlmImage = "ghcr.io/ggml-org/llama.cpp:server-cuda"
$existingImg = Invoke-DockerCmd "docker images -q $LlmImage"
if (-not $existingImg) {
    Write-Host "[INFO] 尝试从国内镜像 ghcr.nju.edu.cn 加速拉取 $LlmImage ..." -ForegroundColor Cyan
    Invoke-DockerCmd "docker pull ghcr.nju.edu.cn/ggml-org/llama.cpp:server-cuda"
    if ($LASTEXITCODE -eq 0) {
        Invoke-DockerCmd "docker tag ghcr.nju.edu.cn/ggml-org/llama.cpp:server-cuda $LlmImage"
    } else {
        Write-Host "[INFO] 国内镜像拉取失败，回退至官方源拉取 $LlmImage ..." -ForegroundColor DarkYellow
        Invoke-DockerCmd "docker pull $LlmImage"
    }
} else {
    Write-Host "[SKIP] 本地已存在 $LlmImage" -ForegroundColor Green
}

# ------------------------------------------------------------
# 5. 构建并启动 5 容器全栈
# ------------------------------------------------------------
Write-Host "`n[5/6] 启动 Docker Compose 全栈服务（qdrant / infinity / llm / kb-server / kb-agent）..." -ForegroundColor Yellow
Invoke-DockerCmd "docker compose up -d --build"
if ($LASTEXITCODE -ne 0) {
    Write-Host "[ERROR] docker compose 启动失败，请检查端口占用（6333/7997/8081/8088/8090）或查看容器日志。" -ForegroundColor Red
    exit 1
}

# ------------------------------------------------------------
# 6. 轮询健康检查接口，等待大模型与向量引擎加载就绪
# ------------------------------------------------------------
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
Write-Host "  局域网访问放行     : 双击 scripts\windows\enable_lan_access.bat" -ForegroundColor DarkGray
Write-Host "============================================================" -ForegroundColor Green

if (-not $NoBrowser) {
    Start-Process "http://localhost:8090/"
    Start-Process "http://localhost:8088/admin"
}
