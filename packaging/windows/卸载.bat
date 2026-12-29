@echo off
chcp 65001 >nul
title 卸载Onmyoji Script
echo 正在卸载Onmyoji Script...
set "INSTALL_DIR=%LOCALAPPDATA%\OnmyojiConsole"
set "DESKTOP_LNK=%USERPROFILE%\Desktop\Onmyoji Script.lnk"
set "START_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Onmyoji Script"

if exist "%DESKTOP_LNK%" del /f /q "%DESKTOP_LNK%"
if exist "%START_DIR%" rmdir /s /q "%START_DIR%"
if exist "%INSTALL_DIR%" rmdir /s /q "%INSTALL_DIR%"

echo 卸载完成！
pause
