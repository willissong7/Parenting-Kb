#!/usr/bin/env bash
# ============================================================
# Parenting-KB Linux / WSL2 一键部署脚本
# 流程：环境与 MTU 检测 -> 生成 .env -> ModelScope 拉取模型
#       -> 镜像加速拉取 -> docker compose 启动 -> 健康探活
# 用法：./scripts/linux/deploy.sh [--skip-models]
# ============================================================
set -euo pipefail

# 定位项目根目录（当前脚本位于 scripts/linux/，向上两级为仓库根目录）
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$PROJECT_ROOT"

# 解析命令行参数
SKIP_MODELS=false
for arg in "$@"; do
  case "$arg" in
    --skip-models) SKIP_MODELS=true ;;
  esac
done

echo "============================================================"
echo "  Parenting-KB 本地育儿知识库 & AI 问诊助手 一键部署 (Linux/WSL2)"
echo "============================================================"

# 1. 检查 Docker Engine、Compose 插件与 GPU 驱动；若在 WSL2 中额外检查 eth0 MTU
echo -e "\n[1/6] 检查 Docker 与 GPU 环境..."
command -v docker >/dev/null 2>&1 || { echo "[ERROR] 未检测到 docker，请先安装 Docker Engine 与 Docker Compose 插件。"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "[ERROR] docker compose 不可用。"; exit 1; }

if grep -qi microsoft /proc/version 2>/dev/null; then
  # WSL2 部分网络下 eth0 默认 MTU=9000 会导致拉取镜像 TLS 握手超时
  CUR_MTU=$(ip link show eth0 2>/dev/null | awk '/mtu/ {print $5}' || echo "1500")
  if [[ -n "$CUR_MTU" && "$CUR_MTU" -gt 1500 ]]; then
    echo "[WARN] 检测到 WSL2 eth0 MTU=$CUR_MTU（>1500），可能导致拉取镜像 TLS 超时。"
    echo "       建议执行: sudo ip link set dev eth0 mtu 1350"
  fi
fi

if command -v nvidia-smi >/dev/null 2>&1; then
  GPU_INFO=$(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | head -n1)
  echo "[ OK ] 检测到 NVIDIA GPU: $GPU_INFO"
else
  echo "[WARN] 未检测到 nvidia-smi，请确认已安装 NVIDIA 驱动与 nvidia-container-toolkit。"
fi

# 2. 初始化 .env（已存在则保留，不覆盖用户自定义配置）
echo -e "\n[2/6] 初始化 .env 配置文件..."
if [[ ! -f ".env" ]]; then
  cp .env.example .env
  {
    echo ""
    echo "INFINITY_EMBEDDING_PATH=/data/models/embedding/Qwen/Qwen3-Embedding-0.6B"
    echo "INFINITY_RERANKER_PATH=/data/models/reranking/BAAI/bge-reranker-v2-m3"
  } >> .env
  echo "[ OK ] 已从 .env.example 生成 .env"
else
  echo "[SKIP] 已存在 .env，保留现有配置。"
fi

# 3. 通过 ModelScope 幂等下载 3 个本地模型
echo -e "\n[3/6] 检查并拉取本地模型（ModelScope）..."
if [[ "$SKIP_MODELS" == "false" ]]; then
  PY_BIN="python3"
  command -v "$PY_BIN" >/dev/null 2>&1 || { echo "[ERROR] 未检测到 python3，请安装后重试或使用 --skip-models。"; exit 1; }
  "$PY_BIN" scripts/common/download_models.py
else
  echo "[SKIP] 已指定 --skip-models，跳过模型下载。"
fi

# 4. 预拉取 llama.cpp CUDA 镜像（优先南京大学 GHCR 镜像源加速）
echo -e "\n[4/6] 检查 llama.cpp CUDA 推理镜像..."
LLM_IMAGE="ghcr.io/ggml-org/llama.cpp:server-cuda"
if [[ -z "$(docker images -q "$LLM_IMAGE")" ]]; then
  echo "[INFO] 尝试从 ghcr.nju.edu.cn 镜像加速拉取..."
  if docker pull ghcr.nju.edu.cn/ggml-org/llama.cpp:server-cuda; then
    docker tag ghcr.nju.edu.cn/ggml-org/llama.cpp:server-cuda "$LLM_IMAGE"
  else
    echo "[INFO] 国内镜像失败，回退官方源拉取 $LLM_IMAGE ..."
    docker pull "$LLM_IMAGE"
  fi
else
  echo "[SKIP] 本地已存在 $LLM_IMAGE"
fi

# 5. 构建并启动 5 容器全栈
echo -e "\n[5/6] 启动 Docker Compose 全栈服务..."
docker compose up -d --build

# 6. 轮询健康探活，确认知识库服务与智能体服务均加载完成
echo -e "\n[6/6] 等待服务就绪（首次加载模型约需 30~90 秒）..."
READY=false
for i in $(seq 1 45); do
  sleep 3
  H1=$(curl -sf http://localhost:8088/health || true)
  H2=$(curl -sf http://localhost:8090/health || true)
  if [[ "$H1" == *'"status":"ok"'* && "$H2" == *'"status":"ok"'* ]]; then
    READY=true
    break
  fi
  echo "  [$i/45] 等待模型加载就绪..."
done

echo -e "\n============================================================"
if [[ "$READY" == "true" ]]; then
  echo "  [SUCCESS] Parenting-KB 全栈已就绪！"
else
  echo "  [WARN] 容器已启动，部分模型仍在初始化，请执行 docker compose logs -f 查看进度。"
fi
echo "  育儿问答台 (/chat) : http://localhost:8090/"
echo "  管理控制台 (/admin): http://localhost:8088/admin"
echo "  MCP SSE 接入点     : http://localhost:8088/mcp/sse"
echo "  初始账号           : willis (管理员) / nami (成员)，初密 123456（首次登录需改密）"
echo "============================================================"
