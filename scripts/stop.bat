@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo [INFO] 正在停止 Parenting-KB 全部容器...
docker compose down
echo [ OK ] 已安全停止（本地向量数据、模型与会话记录均保留在 data/ 目录）。
pause
