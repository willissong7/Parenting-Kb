@echo off
REM ============================================================
REM Parenting-KB Windows 局域网访问放行入口（双击运行）
REM 自动弹出 UAC 请求管理员权限，放行 Windows 防火墙与 WSL2 Hyper-V 防火墙
REM ============================================================
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0enable_lan_access.ps1"
