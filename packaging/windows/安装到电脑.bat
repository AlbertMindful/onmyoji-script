@echo off
chcp 65001 >nul
title Onmyoji Script - 安装到电脑
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts_win\install_windows.ps1"
if errorlevel 1 (
    echo.
    echo 安装过程中出现错误，请查看上方提示信息。
    pause
)
