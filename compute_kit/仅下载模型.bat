@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 声鉴 VoiceTrace 算力节点 - 仅下载模型

echo ============================================================
echo   声鉴 VoiceTrace - 只下载 / 校验模型（不启动软件界面）
echo   模型保存到本目录 models\ ，约 6 GB，支持断点续跑
echo ============================================================
echo.

set "PY=.venv-download\Scripts\python.exe"
if exist "%PY%" goto have_py

echo [1/3] 创建轻量下载环境（只装 requests，不装 GPU 依赖）...
where py >nul 2>nul
if errorlevel 1 goto try_python
py -3.12 -m venv .venv-download >nul 2>nul
if exist "%PY%" goto have_py
python -m venv .venv-download
goto after_venv

:try_python
python -m venv .venv-download

:after_venv
if not exist "%PY%" (
  echo [错误] 没找到可用的 Python 3.10+。
  echo 请先安装 Python 3.12（安装时勾选 Add python.exe to PATH）：
  echo https://www.python.org/downloads/windows/
  pause
  exit /b 1
)

:have_py
"%PY%" -c "import requests" >nul 2>nul
if not errorlevel 1 goto have_requests
echo [2/3] 安装下载依赖 requests ...
"%PY%" -m pip install requests -i https://pypi.tuna.tsinghua.edu.cn/simple
if errorlevel 1 (
  echo [错误] requests 安装失败，请检查网络后重试。
  pause
  exit /b 1
)

:have_requests
echo [3/3] 开始下载 / 校验模型（约 6 GB；中断后重新双击即可续传）...
echo.
"%PY%" -u voice_trace_compute.py download %*
if errorlevel 1 (
  echo.
  echo 部分模型下载失败：重新双击本文件即可续传；也可检查网络后重试。
  pause
  exit /b 1
)

echo.
echo 模型已就绪：%~dp0models
echo 要把这台电脑变成 API 算力节点：先双击「一键部署算力节点.bat」装完整推理依赖，
echo 再双击「启动算力节点.bat」。只下模型不装依赖也可以把 models 目录拷给其它电脑使用。
pause