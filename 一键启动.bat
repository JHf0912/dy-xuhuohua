@echo off
chcp 65001 >nul
setlocal EnableExtensions
title 火花管家 - 一键启动
cd /d "%~dp0"

echo ============================================
echo   火花管家 dy-xuhuohua  一键启动
echo ============================================

rem 1) 服务已在运行：直接打开页面
powershell -NoProfile -Command "try { $c = New-Object System.Net.Sockets.TcpClient; $c.Connect('127.0.0.1', 8020); $c.Close(); exit 0 } catch { exit 1 }" >nul 2>&1
if %errorlevel%==0 (
    echo [提示] 服务已经在运行，正在打开 http://127.0.0.1:8020/
    start "" "http://127.0.0.1:8020/"
    ping -n 2 127.0.0.1 >nul
    exit /b 0
)

rem 2) 首次运行：没有虚拟环境时自动安装
if not exist ".venv\Scripts\python.exe" (
    echo [首次运行] 未找到运行环境，开始自动安装依赖和浏览器内核...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
    if errorlevel 1 (
        echo.
        echo [错误] 环境安装失败，请查看上面的提示。
        pause
        exit /b 1
    )
)

rem 3) 启动服务，稍后自动打开浏览器
start "" /b powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 3; Start-Process 'http://127.0.0.1:8020/'"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"

if errorlevel 1 (
    echo.
    echo [错误] 服务启动失败，请查看上面的提示。
)
echo.
echo 服务已退出。
pause
