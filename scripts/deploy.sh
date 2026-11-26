#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_ROOT"

SKIP_MODELS=false
for arg in "$@"; do
  case "$arg" in
    --skip-models) SKIP_MODELS=true ;;
  esac
done

echo "============================================================"
echo "  Parenting-KB 本地育儿知识库 & AI 问诊助手 一键部署 (Linux/WSL2)"
echo "============================================================"

# 1. 环境与 WSL2 MTU 检查
echo -e "\n[1/6] 检查 Docker 与 GPU 环境..."
command -v docker >/dev/null 2>&1 || { echo "[ERROR] 未检测到 docker，请先安装 Docker Engine 与 Docker Compose 插件。"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "[ERROR] docker compose 不可用。"; exit 1; }

if grep -qi microsoft /proc/version 2>/dev/null; then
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

# 2. 初始化 .env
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

# 3. 下载本地模型
echo -e "\n[3/6] 检查并拉取本地模型（ModelScope）..."
if [[ "$SKIP_MODELS" == "false" ]]; then
  PY_BIN="python3"
  command -v "$PY_BIN" >/dev/null 2>&1 || { echo "[ERROR] 未检测到 python3，请安装后重试或使用 --skip-models。"; exit 1; }
  "$PY_BIN" scripts/download_models.py
else
  echo "[SKIP] 已指定 --skip-models，跳过模型下载。"
fi

# 4. 预拉取 llama.cpp 镜像（国内镜像加速）
echo -e "\n[4/6] 检查 llama.cpp CUDA 推理镜像..."
LLM_IMAGE="ghcr.io/ggml-org/llama.cpp:server-cuda"
if [[ -z "$(docker images -q "$LLM_IMAGE")" ]]; then
  echo "[INFO] 尝试从 ghcr.nju.edu.cn 镜像加速拉取..."
  if docker pull ghcr.nju.edu.cn/ggml-org/llama.cpp:server-cuda; then
    docker tag ghcr.nju.edu.cn/ggml-org/llama.cpp:server-cuda "$LLM_IMAGE"
  else
    echo "[INFO] 回退官方源拉取 $LLM_IMAGE ..."
    docker pull "$LLM_IMAGE"
  fi
else
  echo "[SKIP] 本地已存在 $LLM_IMAGE"
fi

# 5. 构建并启动服务
echo -e "\n[5/6] 启动 Docker Compose 全栈服务..."
docker compose up -d --build

# 6. 健康探活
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
