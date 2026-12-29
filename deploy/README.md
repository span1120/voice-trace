# 声鉴 VoiceTrace · 公开体验版部署说明（未来社区共建用，当前不提供官方在线版）

> **重要说明（当前状态）**：本项目目前**不提供官方在线网页版**。作者没有云 GPU、域名备案与长期运维条件，因此不把在线版列为当前可用方式。本目录的脚本与 `VOICETRACE_PUBLIC=1` 公开模式代码仅作为**未来社区共建**的技术储备保留；如果你有云服务资源或后端/运维经验，愿意帮助完善并承担部署运维，欢迎通过仓库 Issue 联系。普通用户请使用 Windows 本机一键版或绿色便携版。

目标（未来共建方向）：**普通用户不用装 Python、不用装显卡驱动、不用下载模型，手机或电脑打开一个网址，拖入带声音的文件就能看检测报告。**

整套方案 = 本仓库的 FastAPI 服务 + 新增的「公开体验版」模式（访问限流、排队、上传/时长限制、可选访问口令、到期自动清理、不暴露全站历史）+ 一台带 NVIDIA 显卡的云服务器 + Caddy 自动 HTTPS。

> 部署者只需要在一台云 GPU 服务器上跑 **一条命令**；日常使用者只打开网址。
>
> **先分清两种「一键」与 v1.18 算力节点**：如果你只是在自己有 NVIDIA 显卡的 Windows 电脑上使用，**不需要看本文件**——回到项目根目录双击 **`一键安装并启动.bat`** 即可（自动装 Python/依赖/FFmpeg/模型，创建桌面快捷方式并打开浏览器）。本文件讲的是**把服务部署到云 GPU 服务器、让没有显卡的普通大众通过网页使用**；这需要你自备云服务器账号、费用与域名（大陆服务器通常还需 ICP 备案）。
>
> **v1.18 新增的「独立算力套件 / 算力节点」不是在线网页版**：它在带 NVIDIA 显卡的电脑上跑无界面 API（`voice_trace_compute.py serve`，默认 8766 端口），供自己的主软件或可信朋友把离线文件检测与同曲鉴定交给它（实时麦克风不支持）；不需要域名/备案/云服务器，也不需要主软件界面。详见根目录 [`docs/COMPUTE_NODE.md`](../docs/COMPUTE_NODE.md)。公开体验版的算力设置接口为只读，仍由这里的 `.env` 环境变量控制。

---

## 一、服务器需要什么配置

| 项目 | 最低 | 推荐 |
| --- | --- | --- |
| GPU | NVIDIA 显卡，**12GB 显存**（RTX 3060 12G / RTX 4070 12G 等） | **16GB 显存**（RTX 4060 Ti 16G / 5060 Ti 16G / 4080 16G） |
| CPU / 内存 | 4 核 / 16GB | 8 核 / 32GB |
| 磁盘 | 50GB（系统 + 镜像约 15–20GB + 模型约 6GB + 任务缓存） | 80GB SSD |
| 系统 | Ubuntu 22.04 / 24.04，**选择云厂商「预装 NVIDIA 驱动」的 GPU 镜像** | 同左 |
| 网络 | 公网 IP，安全组放行 TCP `22`、`80`、`443` | 同左 |
| 域名 | 一个域名 A 记录解析到服务器公网 IP；大陆服务器对外提供网页需 ICP 备案，香港/海外免备案 | 可选：测试用 `公网IP.sslip.io`（免费泛解析，无需买域名） |

> 显存实测：本机 33.7 秒视频全流程峰值 7.37GB + 上下文/桌面开销，8GB 卡很紧张；公网服务建议 12GB 起、16GB 稳。打开网页和上传文件都在普通用户设备上完成，不消耗他们的硬件。

费用提示（以下为量级参考，以云厂商实时价格为准）：GPU 云按量约数元/小时，包月通常数百到一千多元；域名约几十元/年。流量只有网页、上传文件和报告，费用很低。**非商业许可提醒**：AASIST4 / Spectra 权重为 CC BY-NC 4.0，SOFIA 为研究用途，本公开体验版仅适合免费公益/研究展示，**不能收费、挂广告或做商业产品**。

---

## 二、部署步骤（一次性，约 10 分钟 + 等待模型下载）

### 1. 准备服务器

在云厂商购买上述配置的 GPU 实例，系统选 Ubuntu 22.04/24.04 的 GPU 镜像（带 NVIDIA 驱动；登录后 `nvidia-smi` 应能看到显卡）。

安全组放行：`22`（SSH）、`80`（HTTP，Caddy 申请证书/跳转用）、`443`（HTTPS）。**不要放行 8765。**

### 2. 域名解析（二选一）

- **有域名**：到域名 DNS 控制台添加 A 记录，主机记录 `vt`（或你喜欢的），记录值 = 服务器公网 IP。等待解析生效。
- **暂时没有域名**：直接使用 `你的公网IP.sslip.io`（例如 `1.2.3.4.sslip.io`），它会自动解析到该 IP，Caddy 同样能签 HTTPS 证书。正式对外建议换自己的域名。

### 3. 把源码放到服务器

还没有发布到 GitHub 时，用 `scp` 只上传源码（不要上传 `.venv/`、`models/`、`data/`、`.cache/`、`tools/ffmpeg/`、`tools/mp_libs/`、`dist/`）：

```bash
# 在本地电脑执行（或上传 dist 里的 source.zip 后解压）
scp dist/VoiceTrace-v1.38.0-open-source.zip root@服务器IP:/opt/
ssh root@服务器IP
apt-get update && apt-get install -y unzip git
cd /opt && unzip VoiceTrace-v1.38.0-open-source.zip && cd VoiceTrace-v1.38.0
```

（如果仓库已推送到 GitHub/Gitee：`git clone <仓库地址> /opt/VoiceTrace && cd /opt/VoiceTrace`。）

### 4. 修改配置 `.env`

```bash
cp .env.example .env
nano .env      # 或 vim .env
```

最少改两项：

```ini
DOMAIN=vt.你的域名.com
VOICETRACE_ACCESS_CODE=          # 留空=任何人打开即用；不想公开给陌生人就填一个口令（如 voicetrace2026）
```

其他默认即可：`VOICETRACE_RATE_PER_HOUR=4`（每个 IP 每小时 4 次）、`VOICETRACE_MAX_QUEUE=3`、`VOICETRACE_MAX_UPLOAD_MB=120`、`VOICETRACE_MAX_DURATION_SEC=600`、`VOICETRACE_RETENTION_HOURS=24`。中国大陆服务器默认用清华 PyPI 源 + hf-mirror；海外服务器建议把 `PIP_INDEX_URL=https://pypi.org/simple`、`HF_ENDPOINT=https://huggingface.co` 改回官方源。

### 5. 一条命令上线

```bash
sudo bash deploy/start_server.sh
```

脚本会自动：检测 `nvidia-smi` → 检查 `.env`（没填 DOMAIN 会提示输入；口令占位符会换成随机口令）→ 安装 Docker 与 NVIDIA Container Toolkit（若未装）→ `docker compose up -d --build` 构建并启动 → 打印 `https://DOMAIN` 和访问口令。之后可以用 `docker compose logs -f voicetrace` 看进度。

> 若系统里 Docker 已安装、NVIDIA 运行时尚不存在，脚本会通过 NVIDIA 官方源安装 `nvidia-container-toolkit` 并重启 Docker。Ubuntu 22.04/24.04 之外的系统请手动安装 Docker + NVIDIA Container Toolkit。

### 6. 首次启动（下载模型 + 加载）

容器首次启动会在 `./models` 为空时自动运行 `scripts/setup_models.py` 下载约 6GB 模型（`AASIST4`、`Spectra-AASIST3`、`AST-AudioSet`、`wavlm-base-plus-sv`、`SOFIA`、`Smaug`、`CommunityForensics`、MediaPipe 人脸模型），全部完成才启动服务；中断后重启容器会续传。启动后还需要 15–60 秒把模型加载进显卡。看到网页顶部「GPU 就绪」即可使用。

验证：

```bash
curl -s https://你的域名/api/public-config
# 应返回 "public":true、"rate_per_hour":4、"retention_hours":24 等
docker compose logs -f voicetrace   # 看到 warmup status ... 即可
```

### 7. 交给普通人使用

把 `https://你的域名` 发给他们即可：**打开网页 → 选择/拖入带声音的文件（或点实时麦克风）→ 等待 → 看报告**。不需要注册账号、不需要安装任何东西。如果设置了访问口令，把口令一起发给对方，打开网页输入一次即可（30 天内免输）。

---

## 三、日常运维

| 操作 | 命令 |
| --- | --- |
| 看服务状态 | `docker compose ps` |
| 看日志 | `docker compose logs -f voicetrace` |
| 改限制/改口令后生效 | 编辑 `.env` 后执行 `docker compose up -d`（口令修改后旧口令立即失效） |
| 更新代码 | 替换/拉取新源码后 `docker compose up -d --build`（`models/` 与 `data/` 卷保留） |
| 停止服务 | `docker compose down`（模型与数据保留） |
| 手动清空所有历史任务 | `rm -rf data/jobs/*`（建议停服务时清；正常情况 24 小时自动清理） |
| 备份/迁移 | 拷贝 `models/` 和 `.env` 即可（只需重新 `docker compose up -d --build`） |

公开体验版已内置的保护：

- **访问口令（可选）**：`VOICETRACE_ACCESS_CODE`，支持 Cookie 会话（HttpOnly），保护所有 API 与 WebSocket；
- **按 IP 限流**：默认每 IP 每小时 4 次提交，超出返回 429 与提示，防止脚本刷爆 GPU；
- **全局串行队列**：GPU 一次只跑一个任务，其余排队；队列超过 3 个返回 503「排队已满」，不会并发爆显存；
- **上传与时长限制**：默认 120 MB / 10 分钟（训练数据不需要 600 MB / 30 分钟）；
- **自动清理**：任务目录与内存状态 24 小时自动删除；
- **隐私隔离**：公开版 `/api/jobs` 不返回全站历史，用户只能通过自己的随机报告链接查看；禁用公开版手动删除接口；
- **HTTPS**：Caddy 自动申请/续期 Let's Encrypt 证书；容器内 8765 只绑 `127.0.0.1`，公网只暴露 80/443。

---

## 四、常见问题排查

| 现象 | 原因 / 处理 |
| --- | --- |
| 脚本提示未检测到 `nvidia-smi` | 买的是 CPU 实例或系统镜像没带驱动；重装为带 NVIDIA 驱动的 GPU 镜像 |
| `docker compose` 报找不到 GPU | Docker 没装 `nvidia-container-toolkit` 或未重启 Docker；重新执行脚本，`docker info --format '{{json .Runtimes}}'` 应包含 `"nvidia"` |
| 打开域名证书错误 / 无法访问 | 检查 DNS 是否已解析到本机公网 IP、安全组是否放行 80/443；`docker compose logs caddy` 看证书申请错误 |
| `docker compose up` 提示 `DOMAIN` 未设置 | `.env` 里 `DOMAIN` 仍为空/占位符；填写后重试 |
| 页面一直「模型预热中」或 502 | 首次启动正在下载 6GB 模型：`docker compose logs -f voicetrace` 看下载进度；下载失败可 `docker compose restart voicetrace` 续传 |
| 下载模型很慢/失败 | 国内可用 `.env` 默认镜像；海外把 `HF_ENDPOINT=https://huggingface.co`、`VOICETRACE_HF_MIRRORS=https://huggingface.co` 改回官方；SOFIA 若 GitHub raw 不通可设 `SOFIA_RAW_BASE` 为可用镜像 |
| 检测任务报 `CUDA out of memory` | 显存不足（8GB 卡跑视频很容易触发）：换 ≥12GB / 推荐 16GB 显存；或只用于音频文件（不传视频） |
| 上传视频提示「文件超过 120 MB 上限」 | 公开版默认限制 120MB；可改 `.env` 的 `VOICETRACE_MAX_UPLOAD_MB` 并 `docker compose up -d`（同时注意 Caddyfile 的 `max_size 256MB` 也要放大） |
| 上传长时间没反应 | 当前有任务在跑（GPU 串行），排队等待属正常；看页面进度即可。队列满时提示稍后再试 |
| 想完全免口令、但担心被刷 | 保留默认限流 `VOICETRACE_RATE_PER_HOUR=4`、`MAX_QUEUE=3` 基本够公益体验；也可以只在小范围分享口令 |
| 服务器重启后没自动恢复 | compose 已设 `restart: unless-stopped`；如未恢复，`docker compose up -d` |

---

## 五、免责与许可

- 公开部署仅限**非商业**用途（模型许可限制见 `THIRD_PARTY_NOTICES.md`）；如需商业运营，必须替换非商用模型或取得上游授权。
- 页面公开版会显示隐私提示（文件与报告 24 小时删除、结果仅供辅助参考）；请勿把它宣传为「具有法律效力的鉴定」，也不要用于侵犯他人隐私或诽谤。
- 中国大陆服务器对外提供 Web 服务需要 ICP 备案，请按云厂商流程办理；香港/海外服务器虽免备案，但需遵守当地法律与隐私法规。