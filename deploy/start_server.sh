#!/usr/bin/env bash
# 声鉴 VoiceTrace · 云 GPU 服务器一键上线脚本（Ubuntu 22.04/24.04 + NVIDIA GPU）
# 用法：把项目放到服务器上后执行  sudo bash deploy/start_server.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 root 运行：sudo bash deploy/start_server.sh"
  exit 1
fi

if ! command -v nvidia-smi >/dev/null 2>&1; then
  echo "未检测到 nvidia-smi：请使用带 NVIDIA 驱动的 GPU 云服务器镜像，或先安装显卡驱动。"
  exit 1
fi

echo "== 检测到 GPU =="
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader

if [ ! -f .env ]; then
  cp .env.example .env
  echo "已从 .env.example 创建 .env"
fi

get_env() { grep -E "^$1=" .env | tail -n 1 | cut -d= -f2- | tr -d '\r' || true; }
set_env() { sed -i "s|^$1=.*|$1=$2|" .env; }

DOMAIN_VAL="$(get_env DOMAIN)"
if [ -z "$DOMAIN_VAL" ] || [ "$DOMAIN_VAL" = "vt.example.com" ]; then
  if [ -t 0 ]; then
    read -r -p "请输入已解析到本服务器的域名（测试可填 公网IP.sslip.io，如 1.2.3.4.sslip.io）: " INPUT_DOMAIN || true
    if [ -n "${INPUT_DOMAIN:-}" ]; then
      set_env DOMAIN "$INPUT_DOMAIN"
      DOMAIN_VAL="$INPUT_DOMAIN"
    fi
  fi
fi
if [ -z "$DOMAIN_VAL" ] || [ "$DOMAIN_VAL" = "vt.example.com" ]; then
  echo "请先编辑 .env，把 DOMAIN 改成解析到本服务器的域名，再重新运行本脚本。"
  exit 1
fi

CODE_VAL="$(get_env VOICETRACE_ACCESS_CODE)"
if [ "$CODE_VAL" = "change-me-please" ]; then
  CODE_VAL="$(head -c 6 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  set_env VOICETRACE_ACCESS_CODE "$CODE_VAL"
  echo "已自动生成访问口令：$CODE_VAL（写入了 .env）"
fi

AVAIL_KB="$(df -Pk /var/lib 2>/dev/null | awk 'NR==2 {print $4}' || echo 0)"
AVAIL_GB="$(( ${AVAIL_KB:-0} / 1048576 ))"
if [ "$AVAIL_GB" -lt 25 ]; then
  echo "警告：当前磁盘可用约 ${AVAIL_GB} GB，建议至少 30 GB（镜像 + 模型 + 任务缓存）。"
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "== 安装 Docker =="
  curl -fsSL https://get.docker.com | sh
  systemctl enable --now docker
fi

if ! docker info --format '{{json .Runtimes}}' 2>/dev/null | grep -q '"nvidia"'; then
  echo "== 安装 NVIDIA Container Toolkit =="
  apt-get update
  apt-get install -y ca-certificates curl gnupg
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
    | gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
    > /etc/apt/sources.list.d/nvidia-container-toolkit.list
  apt-get update
  apt-get install -y nvidia-container-toolkit
  nvidia-ctk runtime configure --runtime=docker
  systemctl restart docker
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "未找到 docker compose v2 插件，请先安装 docker-compose-plugin。"
  exit 1
fi

echo "== 构建并启动（首次构建下载依赖 + 首次启动下载约 6GB 模型，需要几分钟到几十分钟）=="
docker compose up -d --build

echo ""
echo "================ 部署完成 ================"
echo "访问地址：https://$DOMAIN_VAL"
if [ -n "$CODE_VAL" ] && [ "$CODE_VAL" != "change-me-please" ]; then
  echo "访问口令：$CODE_VAL"
else
  echo "访问口令：无（任何人打开即可直接使用）"
fi
echo "查看启动日志：docker compose logs -f voicetrace"
echo "首次启动会自动下载模型（约 6GB），下载完成后服务就绪；打开网页若提示加载中请稍等几分钟。"
echo "请确认云服务器安全组已放行 TCP 80 / 443（不要让 8765 直接暴露公网）。"