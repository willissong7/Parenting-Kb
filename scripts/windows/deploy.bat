@echo off
REM ============================================================
REM Parenting-KB Windows 一键部署入口（双击运行）
REM 自动调用同目录 deploy.ps1，兼容 Docker Desktop 与 WSL2 Docker
REM ============================================================
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy.ps1" %*
pause
