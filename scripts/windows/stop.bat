@echo off
REM ============================================================
REM Parenting-KB Windows 一键停止脚本（自动兼容 Docker Desktop / WSL2）
REM ============================================================
chcp 65001 >nul
cd /d "%~dp0..\.."

where docker >nul 2>&1
if %ERRORLEVEL%==0 (
    echo [INFO] 检测到宿主机 Docker Desktop，正在安全停止全部容器...
    docker compose down
) else (
    echo [INFO] 宿主机无 Docker Desktop，通过 WSL2 ^(Ubuntu-24.04^) 安全停止全部容器...
    powershell -NoProfile -Command "$p=(Get-Location).Path; $d=$p.Substring(0,1).ToLower(); $r=$p.Substring(2).Replace('\','/'); wsl -d Ubuntu-24.04 -u root -- bash -c \"cd '/mnt/$d$r' && docker compose down\""
)

echo [ OK ] 已安全停止（本地向量数据、模型与会话记录均保留在 data/ 目录）。
pause
