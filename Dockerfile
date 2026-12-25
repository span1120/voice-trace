# 声鉴 VoiceTrace · 公开体验版容器镜像
# 需要宿主机安装 NVIDIA 驱动与 NVIDIA Container Toolkit；模型权重不打进镜像，首次启动自动下载到挂载卷。
FROM python:3.12-slim-bookworm

ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONIOENCODING=utf-8 \
    HF_HOME=/app/.cache/hf \
    HF_HUB_DISABLE_XET=1

WORKDIR /app

# FFmpeg（音视频解码）+ OpenCV / MediaPipe 运行库
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ffmpeg ca-certificates curl libgl1 libglib2.0-0 libgomp1 libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

# PyTorch 2.9.1 在 PyPI 的 Linux 轮子自带 CUDA 12.8 运行库（nvidia-*-cu12），无需额外 --extra-index-url
COPY requirements.txt ./
RUN pip install --upgrade pip -i "$PIP_INDEX_URL" \
    && pip install -r requirements.txt -i "$PIP_INDEX_URL" \
    && pip install --target /app/tools/mp_libs mediapipe==1.5.0 -i "$PIP_INDEX_URL"

COPY . /app
RUN mkdir -p /app/models /app/data /app/.cache/hf \
    && chmod +x /app/deploy/entrypoint.sh

EXPOSE 8765

ENTRYPOINT ["/app/deploy/entrypoint.sh"]
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8765"]