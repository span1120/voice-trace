@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 声鉴 VoiceTrace 一键安装并启动
echo 正在启动声鉴 VoiceTrace 一键安装...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\oneclick_windows.ps1" %*
if errorlevel 1 pause