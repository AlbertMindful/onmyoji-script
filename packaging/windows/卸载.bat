@echo off
chcp 65001 >nul
title 卸载阴阳师控制台
echo 正在卸载阴阳师控制台...
set "INSTALL_DIR=%LOCALAPPDATA%\OnmyojiConsole"
set "DESKTOP_LNK=%USERPROFILE%\Desktop\阴阳师控制台.lnk"
set "START_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\阴阳师控制台"

if exist "%DESKTOP_LNK%" del /f /q "%DESKTOP_LNK%"
if exist "%START_DIR%" rmdir /s /q "%START_DIR%"
if exist "%INSTALL_DIR%" rmdir /s /q "%INSTALL_DIR%"

echo 卸载完成！
pause
