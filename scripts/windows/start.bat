@echo off
REM ============================================================
REM Parenting-KB Windows 一键启动脚本（自动兼容 Docker Desktop / WSL2）
REM ============================================================
chcp 65001 >nul
cd /d "%~dp0..\.."

where docker >nul 2>&1
if %ERRORLEVEL%==0 (
    echo [INFO] 检测到宿主机 Docker Desktop，正在启动全部容器...
    docker compose up -d
    docker compose ps
) else (
    echo [INFO] 宿主机无 Docker Desktop，通过 WSL2 ^(Ubuntu-24.04^) 启动全部容器...
    powershell -NoProfile -Command "$p=(Get-Location).Path; $d=$p.Substring(0,1).ToLower(); $r=$p.Substring(2).Replace('\','/'); wsl -d Ubuntu-24.04 -u root -- bash -c \"cd '/mnt/$d$r' && docker compose up -d && docker compose ps\""
)

echo.
echo   育儿问答台 (/chat) : http://localhost:8090/
echo   管理控制台 (/admin): http://localhost:8088/admin
echo   MCP SSE 接入点     : http://localhost:8088/mcp/sse
pause
