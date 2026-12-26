@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 声鉴 VoiceTrace 算力节点 - 一键部署

echo ============================================================
echo   声鉴 VoiceTrace 独立算力节点 - 一键部署
echo   只安装算力节点需要的 Python 环境、推理依赖、FFmpeg 与模型
echo   不会安装主软件界面（不需要浏览器 / app.py）
echo ============================================================
echo.
echo 首次部署约需 3-15 分钟（取决于网速与是否已装 Python / FFmpeg）。
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup_windows.ps1" -LauncherName "启动算力节点.bat" %*
if errorlevel 1 (
  echo.
  echo 部署未全部完成（详见上方提示）；重新双击本文件可续装 / 续传模型。
  pause
  exit /b 1
)

echo.
echo 部署完成！
echo 以后双击「启动算力节点.bat」即可把本机 GPU 作为 API 算力节点共享。
echo 启动后窗口会显示 API 地址与 API Key，填到主软件「算力设置」里即可使用。
pause