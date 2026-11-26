#!/usr/bin/env bash
# ============================================================
# Parenting-KB Linux / WSL2 一键启动脚本
# ============================================================
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

# 后台拉起全部 5 个容器并输出运行状态
docker compose up -d
docker compose ps
echo ""
echo "  育儿问答台 (/chat) : http://localhost:8090/"
echo "  管理控制台 (/admin): http://localhost:8088/admin"
echo "  MCP SSE 接入点     : http://localhost:8088/mcp/sse"
