@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在安装声鉴 VoiceTrace 运行环境与模型...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup_windows.ps1" %*
if errorlevel 1 pause