#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
docker compose down
echo "[ OK ] Parenting-KB 已安全停止（data/ 目录下的数据与模型均完整保留）。"
