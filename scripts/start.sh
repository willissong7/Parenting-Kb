#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
docker compose up -d
docker compose ps
echo ""
echo "  育儿问答台 (/chat) : http://localhost:8090/"
echo "  管理控制台 (/admin): http://localhost:8088/admin"
echo "  MCP SSE 接入点     : http://localhost:8088/mcp/sse"
