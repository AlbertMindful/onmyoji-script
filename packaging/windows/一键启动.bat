@echo off
chcp 65001 >nul
title Onmyoji Script
set "ROOT=%~dp0"
if exist "%ROOT%.venv\Scripts\python.exe" (
    "%ROOT%.venv\Scripts\python.exe" "%ROOT%app\scripts\gui.py" --remote --no-tunnel --port 17890
) else (
    echo 尚未完成安装初始化，请先双击「安装到电脑.bat」。
    pause
)
