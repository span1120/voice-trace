# 声鉴 VoiceTrace · 独立算力套件（Compute Kit）

这个套件**不包含主软件界面（没有 app.py、网页、历史记录）**，只做两件事：

1. **只下载模型**：不装主软件、不装 GPU 依赖，就能把全部模型权重下到本目录 `models\`；
2. **把带显卡的电脑变成算力节点**：启动一个无界面的本地/局域网 API 服务，把 GPU 算力借给另一台装了 VoiceTrace 的电脑使用，替代那台电脑的本机算力。

> 模型权重不随压缩包分发（体积约 6 GB 且受上游许可证约束，仅限非商业用途，详见 `MODELS.md`、`THIRD_PARTY_NOTICES.md`）。本套件只包含代码与脚本，遵循仓库的 MIT 许可证；模型仍遵循各自许可证。
>
> v1.22 起，同曲鉴定节点任务会复用 Demucs 分离结果生成 8 条同曲分轨拼合 MP3（原曲/人声/伴奏拼合、人声反相差异、A/B 人声与伴奏），并在 `artifact_names` 与 `/api/v1/compute/same-song/{same_id}/artifacts/{name}` 提供；主软件远程取回后直接显示「拼合试听 · 人声/伴奏分轨」与逐窗「人声切片」，若节点没有可用分轨则主软件本地降级生成。其余文件检测与节点鉴权不变。
>
> v1.23 起，文件检测结果中的「辅音口型—声学失配」是主软件本机/节点文件分析流程里的旁证，随 `result.json` 原样返回；节点 API 协议、鉴权与产物白名单均不变。

---

## 一、Windows 普通用户：双击即可

把 `VoiceTrace-v1.38.0-compute-kit.zip` 解压到**路径不含特殊符号、有足够磁盘空间（建议 ≥ 15 GB）**的目录，例如 `D:\VoiceTrace-算力节点\`。

| 脚本 | 作用 | 适合谁 |
|---|---|---|
| `仅下载模型.bat` | 只创建轻量下载环境（仅 `requests`）并把模型下到 `models\`；支持断点续跑 | 只想先拿模型、已有其它电脑会搭节点、或想拷给主软件用 |
| `一键部署算力节点.bat` | 自动装 Python 3.12 + `.venv` 推理依赖 + FFmpeg + 全部模型，**不装主软件界面** | 想把这台电脑变成 API 算力节点 |
| `启动算力节点.bat` | 启动无界面算力节点，默认监听 `0.0.0.0:8766`，窗口会打印 API 地址与 API Key | 已部署完成后日常启动 |

### 1. 只下载模型（不装主软件本体）

1. 电脑安装 Python 3.12（安装时勾选 *Add python.exe to PATH*）；
2. 双击 `仅下载模型.bat`，等待约 6 GB 下载完成（中断后重新双击即可续传）；
3. 模型在 `models\`。如果只想给主软件用：把整个 `models` 文件夹复制到主软件根目录（与 `app.py` 同级）即可，无需再下载；
4. 如果之后要在这台电脑启动算力节点，再双击 `一键部署算力节点.bat`（会自动复用已下载好的模型，只补装依赖与 FFmpeg）。

> 只想检查模型是否齐全：`python voice_trace_compute.py check`；只下某组：`python voice_trace_compute.py download core extra`。

### 2. 一键部署并启动算力节点

1. 双击 `一键部署算力节点.bat`，等待环境、FFmpeg、模型就绪；
2. 双击 `启动算力节点.bat`。首次启动会加载模型（约 1–3 分钟）；窗口会显示类似：

```text
  声鉴 VoiceTrace 算力节点  v1.38.0
  节点名称 : My-GPU-PC
  本机访问 : http://127.0.0.1:8766
  局域网   : http://192.168.1.20:8766
  API Key  : vtc_xxxxxxxxxxxxxxxxxxxx  （自动生成并保存于 ...\data\compute_node_key.txt）
```

3. Windows 防火墙首次询问时勾选「专用网络」允许（否则别的电脑连不进来）；
4. 保持这个窗口开着。关闭窗口或按 `Ctrl+C` 即停止节点；
5. 记下 `http://<这台电脑的局域网IP>:8766` 与 API Key。

### 3. 在另一台电脑的主软件里接入

1. 打开声鉴 VoiceTrace 主软件 → 顶部/首页进入 **「算力设置」**（`#/compute`）；
2. 选择「远程算力 API」，填写：
   - **API 地址**：`http://192.168.1.20:8766`（换成上面窗口显示的局域网地址；同一台电脑用 `http://127.0.0.1:8766`）
   - **API Key**：`vtc_...`（启动窗口或 `data\compute_node_key.txt`）
3. 点击 **测试连接**，看到节点名称 / 显卡 / 模型状态后，点击 **保存设置**（保存后状态栏变为「远程算力 · 显卡型号」）；
4. 回到首页上传原文件检测，或使用同曲鉴定——计算实际在算力节点上完成，结果、图谱与证据切片链接会自动取回本机。

> 也可以不点界面，直接设置环境变量（优先级高于界面保存）：
> `VOICETRACE_COMPUTE_MODE=remote`、`VOICETRACE_COMPUTE_API_URL=http://192.168.1.20:8766`、`VOICETRACE_COMPUTE_API_KEY=vtc_...`

---

## 二、Linux / macOS / 服务器手动部署

要求：Python 3.10+（推荐 3.12），NVIDIA 显卡建议 ≥ 8 GB 显存（视频全功能建议 12 GB，推荐 16 GB），FFmpeg。

```bash
# 在解压后的套件目录中
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# 安装 FFmpeg（Ubuntu/Debian 示例）：sudo apt-get install -y ffmpeg

# 只下载模型（不需要先装 torch）
python voice_trace_compute.py download

# 启动算力节点（局域网共享加 --host 0.0.0.0；公网建议只监听 127.0.0.1 并套 HTTPS 反向代理）
python voice_trace_compute.py serve --host 0.0.0.0 --port 8766
```

其它命令：

```bash
python voice_trace_compute.py check                 # 检查模型是否齐全
python voice_trace_compute.py info                  # 版本 / GPU / 依赖 / 模型状态
python voice_trace_compute.py analyze 样本.mp4      # 不开任何服务，命令行直接检测
python voice_trace_compute.py serve --help          # 节点参数
```

指定固定 Key（适合服务器 / systemd）：

```bash
VOICETRACE_COMPUTE_KEY="你的长随机密钥" python voice_trace_compute.py serve --host 0.0.0.0 --port 8766
```

---

## 三、算力节点 API 一览（v1 / Bearer Key）

除 `/healthz` 外全部需要请求头：`Authorization: Bearer <API Key>`。

| 方法与路径 | 说明 |
|---|---|
| `GET /healthz` | 无鉴权存活探针（返回 `ok`、服务名与版本） |
| `GET /api/v1/compute/health` | 节点名称、版本、GPU/显存、模型就绪状态、FFmpeg、队列与上限 |
| `POST /api/v1/compute/jobs` | 上传待检测文件：`multipart/form-data`，字段 `file`、可选 `mode=auto\|speech\|song`；返回 `job_id` |
| `GET /api/v1/compute/jobs/{id}` | 状态（`queued`/`running`/`done`/`error`）、进度事件、可用图像产物列表 |
| `GET /api/v1/compute/jobs/{id}/result` | 完整检测结果 JSON（字段与主软件结果一致） |
| `GET /api/v1/compute/jobs/{id}/artifacts/{name}` | 取回图像产物：`spectrogram.png`、`visual_contact.png`、`av_sync.png` |
| `DELETE /api/v1/compute/jobs/{id}` | 删除节点上的临时文件（仅 `done`/`error` 状态可删；运行中返回 409） |
| `POST /api/v1/compute/same-song` | 同曲鉴定：`multipart/form-data`，字段 `file_a`、`file_b`、可选 `conditions`（JSON 字符串） |
| `GET /api/v1/compute/same-song/{id}` | 同曲鉴定状态与进度 |
| `GET /api/v1/compute/same-song/{id}/result` | 同曲鉴定完整结果 JSON |
| `DELETE /api/v1/compute/same-song/{id}` | 删除节点上的临时文件 |

### curl 示例

```bash
KEY="vtc_你的Key"
BASE="http://192.168.1.20:8766"

# 健康检查
curl -s -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/health"

# 提交检测
curl -s -H "Authorization: Bearer $KEY" -F "file=@样本.mp4" -F "mode=auto" "$BASE/api/v1/compute/jobs"
# 返回：{"job_id":"a1b2c3d4e5f6","status":"queued",...}

# 轮询（直到 status=done）
curl -s -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/jobs/a1b2c3d4e5f6"

# 取结果并保存
curl -s -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/jobs/a1b2c3d4e5f6/result" -o result.json

# 取回图谱产物
curl -s -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/jobs/a1b2c3d4e5f6/artifacts/spectrogram.png" -o spectrogram.png

# 用完后删除节点上的上传与临时文件（主软件会自动调用）
curl -s -X DELETE -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/jobs/a1b2c3d4e5f6"
```

Python 调用示例见主仓库 `docs/COMPUTE_NODE.md`。

---

## 四、行为与限制（请务必知悉）

- **单卡串行**：节点同一时刻只跑一个任务，其余排队；默认最多 8 个排队任务，超过返回 503。排队和运行任务数可在 `/api/v1/compute/health` 的 `queue` 查看。
- **上传上限**：默认 600 MB/文件（节点管理员可用环境变量 `VOICETRACE_COMPUTE_MAX_UPLOAD_MB` 调整）；视频过长会按主软件同样规则抽样分析。
- **数据生命周期**：上传文件与中间结果保存在节点 `data\compute_node\jobs\<id>\`；主软件取回结果与图像后会调用 `DELETE` 清理；即使清理失败，节点默认 **24 小时**自动删除过期任务（`VOICETRACE_COMPUTE_RETENTION_HOURS`，设为 0 关闭清理）。
- **远程模式不支持实时麦克风**：麦克风逐窗流式打分需要本机 GPU；远程算力模式请上传文件或录屏检测。主软件会在界面提示。
- **算力节点不是官方公共服务**：节点由你或朋友自行部署，节点管理员技术上可以看到上传的原始文件，请只连接你信任的节点；公网暴露请套 HTTPS 反向代理 / 内网穿透，并设置强随机 API Key。
- **同曲鉴定**：两段文件会各自截取前 4 分钟并在节点做 Demucs 人声分离后比较；人声分离不可用时与主软件一致退回混音并标为弱旁证。
- **统计检测不是判决书**：任何检测结果都可能误判或漏判，需结合原始文件、完整录屏、切片段回放与人工听审；禁止用本工具对他人进行无证据的公开指控。
- **许可证**：本套件代码 MIT；模型权重遵循各上游许可证（当前组合限非商业用途，详见 `MODELS.md`、`THIRD_PARTY_NOTICES.md`）。商用需自行取得相应授权。

---

## 五、隐私与安全建议

1. 只在**可信局域网**（家庭/工作室/朋友之间）或 **HTTPS 隧道**（Tailscale、ZeroTier、frp/反代 + TLS）上使用；不要在公网直接开放 `http://IP:8766`。
2. API Key 相当于节点钥匙：不要发到公开群；怀疑泄露时停止节点、删除 `data\compute_node_key.txt` 后重启即可自动换新 Key。
3. 节点上传临时目录会随任务增长，建议保留默认 24 小时清理；磁盘紧张时用 `VOICETRACE_COMPUTE_RETENTION_HOURS=6` 缩短。
4. 主软件把 Key 保存在本机 `data\compute_settings.json`（仅本机账户可读），界面只显示掩码；截图/录屏时请不要展示该文件。
5. 节点管理员若要限制并发/文件大小，可设置 `VOICETRACE_COMPUTE_MAX_QUEUE`（默认 8，0 不限）、`VOICETRACE_COMPUTE_MAX_UPLOAD_MB`（默认 600）。

---

## 六、常见问题

- **双击 `仅下载模型.bat` 提示没找到 Python**：安装 Python 3.12 并勾选 Add to PATH，然后重新双击。
- **下载中断 / 某个模型卡住**：重新双击 `仅下载模型.bat` 或 `一键部署算力节点.bat`，会自动跳过已完成文件并续传。
- **主软件提示无法连接节点**：先在节点电脑浏览器或 PowerShell 执行 `curl.exe -H "Authorization: Bearer 你的Key" http://127.0.0.1:8766/api/v1/compute/health` 自检；再检查另一台电脑能否 `ping` 通、Windows 防火墙是否放行 8766 专用网络、API 地址是否写成 `127.0.0.1`（在另一台电脑上应填节点电脑的局域网 IP）。
- **提示 401**：Key 错误或节点重启后换了 Key（删除 `compute_node_key.txt` 才会换）。
- **提示 404 远程算力接口不存在**：节点版本低于 v1.18，或 API 地址多了 `/api/v1/...` 路径；只填到端口（或反向代理前缀）即可。
- **启动节点显存不足**：关闭其它占显存程序；仅音频检测 8 GB 起，视频全功能建议 12 GB（推荐 16 GB）。也可用 `python voice_trace_compute.py serve` 只跑音频任务。
- **节点和主软件在同一台电脑**：API 地址填 `http://127.0.0.1:8766`，同样可用；若主软件本机算力够用，直接在「算力设置」用本机算力即可，不必多开一个服务。

---

作者与项目：声鉴 VoiceTrace（反对 AI 假唱/伪声欺骗、让真实回归真实的开源公益工具）。欢迎提交 Issue / Pull Request 一起把这套算力共享方案做得更安全、更好用。