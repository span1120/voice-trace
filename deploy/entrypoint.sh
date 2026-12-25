#!/bin/sh
set -eu
cd /app

# 首次启动时模型卷为空：自动下载全部模型权重（约 6 GB，支持断点续跑）
if [ "${VOICETRACE_AUTO_SETUP_MODELS:-1}" = "1" ] && [ ! -f /app/models/AASIST4/model.safetensors ]; then
  echo "[VoiceTrace] 首次启动：下载模型权重（约 6 GB，可中断后重启续传）..."
  python /app/scripts/setup_models.py
fi

exec "$@"