@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo [INFO] 正在启动 Parenting-KB 全部容器...
docker compose up -d
echo.
docker compose ps
echo.
echo   育儿问答台 (/chat) : http://localhost:8090/
echo   管理控制台 (/admin): http://localhost:8088/admin
echo   MCP SSE 接入点     : http://localhost:8088/mcp/sse
pause
