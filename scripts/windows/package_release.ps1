<#
.SYNOPSIS
    生成干净的 Parenting-KB 分发源码发布包（不含模型大文件、向量库、个人会话 DB 与 .venv）
#>
param(
    [string]$Version = (Get-Date -Format "yyyyMMdd")
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$DistDir = Join-Path $ProjectRoot "dist"
$StageDir = Join-Path $DistDir "parenting-kb-$Version"
$ZipPath = Join-Path $DistDir "parenting-kb-release-$Version.zip"

if (Test-Path $StageDir) { Remove-Item -Recurse -Force $StageDir }
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
New-Item -ItemType Directory -Force -Path $StageDir | Out-Null

# 复制根级核心文件
$RootFiles = @(
    "AGENTS.md",
    "README.md",
    "pyproject.toml",
    "Dockerfile",
    "Dockerfile.infinity",
    "docker-compose.yml",
    ".dockerignore",
    ".gitignore",
    ".env.example"
)
foreach ($f in $RootFiles) {
    $src = Join-Path $ProjectRoot $f
    if (Test-Path $src) { Copy-Item $src (Join-Path $StageDir $f) }
}

# 复制源码、测试、脚本与文档（排除缓存与运行产物）
$SubDirs = @("src", "tests", "scripts", "docs")
foreach ($d in $SubDirs) {
    Copy-Item -Recurse -Force (Join-Path $ProjectRoot $d) (Join-Path $StageDir $d)
}

# 清理 __pycache__ 与 *.egg-info
Get-ChildItem -Path $StageDir -Recurse -Directory -Include "__pycache__","*.egg-info" | Remove-Item -Recurse -Force

# 保留最小 data 骨架与儿科词典
New-Item -ItemType Directory -Force -Path (Join-Path $StageDir "data\raw_docs"), (Join-Path $StageDir "data\models"), (Join-Path $StageDir "data\qdrant"), (Join-Path $StageDir "data\server"), (Join-Path $StageDir "data\agent") | Out-Null
Copy-Item (Join-Path $ProjectRoot "data\pediatric_dict.txt") (Join-Path $StageDir "data\pediatric_dict.txt")
New-Item -ItemType File -Force -Path (Join-Path $StageDir "data\raw_docs\.gitkeep") | Out-Null

Compress-Archive -Path "$StageDir\*" -DestinationPath $ZipPath -CompressionLevel Optimal
Remove-Item -Recurse -Force $StageDir

$SizeKB = [math]::Round((Get-Item $ZipPath).Length / 1KB, 1)
Write-Host "[ OK ] 已生成干净发布包: $ZipPath ($SizeKB KB)" -ForegroundColor Green
