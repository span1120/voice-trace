@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 声鉴 VoiceTrace 一键安装到 D 盘
echo 正在把声鉴 VoiceTrace 安装到 D:\VoiceTrace，并在桌面创建快捷方式...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\oneclick_windows.ps1" -InstallDir "D:\VoiceTrace" %*
if errorlevel 1 pause