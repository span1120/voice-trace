@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 声鉴 VoiceTrace 算力节点

if not exist ".venv\Scripts\python.exe" goto no_env
".venv\Scripts\python.exe" -c "import torch, fastapi, uvicorn, librosa, demucs, torchcrepe" >nul 2>nul
if errorlevel 1 goto bad_env

echo 正在启动算力节点（默认监听 0.0.0.0:8766，首次会加载模型，请稍候）...
echo 关闭本窗口或按 Ctrl+C 即可停止节点。
echo.
".venv\Scripts\python.exe" -u voice_trace_compute.py serve --host 0.0.0.0 --port 8766 %*
if errorlevel 1 pause
exit /b %errorlevel%

:no_env
echo [提示] 还没有安装算力节点运行环境：请先双击「一键部署算力节点.bat」。
pause
exit /b 1

:bad_env
echo [提示] .venv 里的推理依赖不完整：请重新双击「一键部署算力节点.bat」补装依赖。
pause
exit /b 1