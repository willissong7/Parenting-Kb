#!/usr/bin/env bash
# ============================================================
# Parenting-KB Linux / WSL2 一键停止脚本（保留 data/ 持久化数据）
# ============================================================
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

docker compose down
echo "[ OK ] Parenting-KB 已安全停止（data/ 目录下的数据与模型均完整保留）。"
