# 独立算力套件与算力节点 API（v1.36.0）

> 适用对象：不想安装主软件界面、只想下载模型或把显卡算力借给别人的用户；以及想在自己程序里调用 VoiceTrace 检测能力的开发者。
>
> 一句话：**不需要启动主界面，也能只下载模型、命令行离线检测、或把一台带 NVIDIA 显卡的电脑变成无界面「算力节点」，通过带 API Key 的 REST API 为主软件或其他程序提供文件检测与同曲鉴定；主软件在「算力设置」里填地址与 Key 即可把离线任务交给它，实时麦克风仍由本机算力完成。**

源码中的入口：`voice_trace_compute.py`（根目录 CLI）、`core/compute_node.py`（节点）、`core/compute_client.py`（客户端）、`core/compute_config.py`（设置）、`core/same_song_runner.py`（无界面同曲鉴定）、`scripts/build_compute_kit.py`（打套件包）。

---

## 1. 三种独立模式

| 模式 | 命令 / 脚本 | 不启动主软件？ | 说明 |
| --- | --- | --- | --- |
| 只下载 / 检查模型 | `python voice_trace_compute.py download`、`check`；Windows 套件双击 `仅下载模型.bat` | ✅ 不需要前端，也不需要装完整依赖 | 只创建轻量下载环境（`requests`），把权重断点续传到同目录 `models/`，之后可拷给主软件或算力节点使用 |
| 命令行离线检测 | `python voice_trace_compute.py analyze "文件.mp4"` | ✅ 无 Web 服务 | 直接跑完整流水线，输出结论、综合概率与 `result.json` / 频谱图 / 帧图 / 声画图；不监听端口 |
| 无界面算力节点（REST API） | `python voice_trace_compute.py serve --host 0.0.0.0 --port 8766`；Windows 套件双击 `启动算力节点.bat` | ✅ 无主界面 | 单卡串行执行文件检测与同曲鉴定，Bearer Key 鉴权，支持排队上限、上传上限、产物下载、定时清理 |
| 看状态 | `python voice_trace_compute.py info` | ✅ | 打印版本、GPU、依赖与模型是否就绪 |

> **重要边界**：算力节点只提供**离线文件检测**与**同曲鉴定**；**实时麦克风 / 直播流式检测必须使用主软件本机算力**（远程模式下主软件会拦截麦克风并给出提示）。主软件普通本地模式与历史样本评分逻辑、权重与阈值在 v1.18.0 至 v1.28.0 均没有改变（v1.23 辅音口型—声学失配、v1.24 气口—长句长音生理一致性、v1.25 口音—语气拟态一致性、v1.26 麦克风持握—近讲一致性与高跳跃音/快字口型响应、v1.27 舞台动作—气息稳定性与高音表情、v1.28 廉价 AI 声学机械感均只作为文件分析旁证随结果返回，不改评分；v1.29.0 的报告目录、疑点时间轴、互动辨假 2.0（任务附带互动记录、打印报告）与可复现评测同样不改评分；节点协议不变）；v1.19 改结果页证据切片播放交互（悬浮窗 + 同切片疑点/反证旁注），v1.20 新增前端「互动辨假」科普页与逐层记录器，v1.21 新增两类旁证，v1.22 同曲鉴定新增拼合试听/人声伴奏分轨/逐窗人声切片与全站单播放（不改评分），并在同曲节点任务中新增白名单分轨产物回传（其余算力节点协议不变）。

---

## 2. 获取方式

### 2.1 独立算力套件 zip（推荐给普通用户）

到开源发行版页面下载 **`VoiceTrace-v1.36.0-compute-kit.zip`**（与 `.sha256` 同目录）：

- Gitee（国内）：<https://gitee.com/span98/voice-trace/releases/tag/v1.36.0>
- GitHub：<https://github.com/span1120/voice-trace/releases/tag/v1.36.0>

压缩包**只包含算力所需文件**：`voice_trace_compute.py`、`core/`、模型下载脚本、`requirements.txt`、`LICENSE`、`MODELS.md`、`THIRD_PARTY_NOTICES.md`、本文件与 `compute_kit/` 里的 `.bat` 脚本和 `README_算力节点.md`；**不含**主界面 `static/`、`app.py`、模型权重（`models/` 需自己下载或从已有安装目录复制）。

校验（PowerShell）：

```powershell
Get-FileHash -Algorithm SHA256 .\VoiceTrace-v1.36.0-compute-kit.zip
# 与随附 .sha256 文件里的哈希对比
```

### 2.2 源码仓库

克隆仓库后直接运行根目录的 `voice_trace_compute.py`；主软件安装脚本生成的 `.venv/` 与 `models/` 可直接复用。

```bash
git clone --branch v1.29.0 https://github.com/span1120/voice-trace.git
# 国内：git clone --branch v1.29.0 https://gitee.com/span98/voice-trace.git
cd voice-trace
python voice_trace_compute.py info
```

### 2.3 环境与硬件前提

- Windows 10/11 64 位 / Linux / macOS（节点需要 NVIDIA 显卡与可用的 CUDA；仅下载模型不需要显卡与 PyTorch）。
- 默认门槛与主软件一致：仅音频检测约 8 GB 显存起，视频全功能约 12 GB 起（推荐 16 GB）；节点预热后实际显存随模型与任务浮动，可在健康接口的 `vram` 查看。
- 节点需要完整依赖（`requirements.txt`，含 `fastapi`、`uvicorn`、`python-multipart`、`requests`）与 `ffmpeg`（`tools/ffmpeg/bin/ffmpeg.exe` 或 PATH）。
- 磁盘：套件本身很小；模型约 6 GB；上传的临时任务在节点数据目录内，默认 24 小时后清理。

---

## 3. Windows 算力套件：双击即用

解压 `VoiceTrace-v1.36.0-compute-kit.zip` 到一个**不含空格、无中文路径冲突**的普通目录（例如 `D:\VoiceTrace-Compute`），里面有：

| 文件 | 用途 |
| --- | --- |
| `仅下载模型.bat` | 只创建 `.venv-download`（仅 `requests`）并调用 `voice_trace_compute.py download` 把全部模型断点续传到同目录 `models/`；不启动界面、不装完整依赖；适合「只拿模型」或提前缓存 |
| `一键部署算力节点.bat` | 调用 `scripts\setup_windows.ps1 -LauncherName "启动算力节点.bat"`：装 Python 3.12（缺失时）→ 建 `.venv` → 装依赖 → 装 MediaPipe → 下载 FFmpeg → 下载模型 → 生成 `启动算力节点.bat`；不创建桌面主软件快捷方式 |
| `启动算力节点.bat` | 检查依赖后运行 `python voice_trace_compute.py serve --host 0.0.0.0 --port 8766`，打印本机局域网地址与 API Key |
| `README_算力节点.md` / `使用说明.txt` | 套件内说明 |

首次启动节点会预热模型（约 10–40 秒，取决于显卡与磁盘）。窗口会显示：

```
节点名称 : DESKTOP-XXXX
监听地址 : http://0.0.0.0:8766
访问地址 : http://192.168.1.20:8766
API Key  : vtc_xxxxxxxx...   （自动生成并保存于 data/compute_node_key.txt）
```

- 若 Windows 防火墙询问，请只勾选**专用网络**。
- 记下「访问地址」（同局域网电脑用它访问）与 API Key；主软件「算力设置」里填这两项。
- 没有显式给 `--api-key` 且未设置 `VOICETRACE_COMPUTE_KEY` 时，节点会生成 `vtc_` 前缀的随机 Key 写到数据目录的 `compute_node_key.txt`（权限收紧），之后重复启动沿用同一 Key。

### Linux / macOS 手动部署

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 只下载模型（不装完整依赖也可以：python voice_trace_compute.py download）
python scripts/setup_models.py

# 启动节点：局域网共享用 0.0.0.0；只给本机用 127.0.0.1
export VOICETRACE_COMPUTE_KEY="vtc_换成一个足够长的随机密钥"
python voice_trace_compute.py serve --host 0.0.0.0 --port 8766 --node-name "Studio-GPU"
```

FFmpeg 需在 PATH 中，或放到 `tools/ffmpeg/bin/ffmpeg`；MediaPipe 如需完整视频声画功能按主软件安装说明安装（`pip install --target tools/mp_libs mediapipe==1.5.0`）。

---

## 4. `voice_trace_compute.py` 命令参考

```text
python voice_trace_compute.py info
python voice_trace_compute.py check
python voice_trace_compute.py download [core extra vision music sofia mediapipe ...] [--check]
python voice_trace_compute.py serve [--host 0.0.0.0] [--port 8766] [--api-key KEY] [--node-name 名称] [--data-dir 目录]
python voice_trace_compute.py analyze <文件> [--mode auto|speech|song] [--out 结果.json] [--workdir 工作目录]
```

| 子命令 | 说明 |
| --- | --- |
| `download [groups]` | 调用 `scripts/setup_models.py` 下载指定分组（默认全部）；`--check` 只检查不下载；已有文件 SKIP，支持断点续传。模型下载到程序目录的 `models/` |
| `check` | 等价 `download --check`，检查缺失并打印状态 |
| `info` | 显示版本、程序/模型目录、Python、PyTorch/CUDA、GPU、Web 依赖与模型就绪情况 |
| `serve` | 启动无界面算力节点（见下节）。默认 `127.0.0.1:8766`；`--host 0.0.0.0` 对外共享；`--api-key` 显式指定 Key；`--data-dir` 指定任务临时目录（默认 `data/compute_node/`） |
| `analyze` | 不启动 Web/节点，直接对单个音视频跑完整流水线；结束时打印结论、综合 AI 概率、耗时与 `result.json` 路径；`--out` 另存一份结果 JSON；`--workdir` 指定保存频谱图、帧图、声画图、结果 JSON 的目录（默认 `data/compute_cli/<id>`） |

`analyze` 输出示例（截取）：

```
结论：疑似 AI 合成
综合 AI 概率：75.42%
说明：综合 AI 概率 75% · 存在明显合成倾向；模型置信强度不同（相差 36 个百分点）
耗时：35.7 秒
结果 JSON：.../result.json
```

> `analyze` 的 `job_id` 形如 `cliMMDDHHMMSS`，证据切片 URL 指向本地服务路径；离线场景直接看工作目录里的 `result.json`、`spectrogram.png`、`visual_contact.png`、`av_sync.png` 与 `frames/`。

---

## 5. 环境变量

### 5.1 主软件（客户端）算力设置

主软件把算力设置保存在 `data/compute_settings.json`；以下环境变量优先级更高，并会**锁定对应字段**（界面只读、接口拒绝修改该字段）：

| 变量 | 作用 |
| --- | --- |
| `VOICETRACE_COMPUTE_MODE` | `local`（默认）或 `remote` |
| `VOICETRACE_COMPUTE_API_URL` | 远程节点地址，如 `http://192.168.1.20:8766`（只允许 `http://` / `https://`，不能带账号密码、`?query`、`#fragment`，可带路径前缀） |
| `VOICETRACE_COMPUTE_API_KEY` | 远程节点 API Key（保存后界面只显示掩码，不返回明文） |
| `VOICETRACE_COMPUTE_JOB_TIMEOUT` | 客户端等待远程任务完成的超时秒数，默认 `7200`（2 小时） |

> 环境变量设了某个字段就锁哪个字段；其余字段仍可在界面修改。例如只设 `VOICETRACE_COMPUTE_MODE=remote`，地址与 Key 可在界面填。`VOICETRACE_COMPUTE_MODE=remote` 时启动主软件会跳过本机模型预热。

### 5.2 算力节点

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `VOICETRACE_COMPUTE_KEY` | 自动生成并存 `data/compute_node_key.txt` | 节点 Bearer API Key（`--api-key` 显式参数优先） |
| `VOICETRACE_COMPUTE_HOST` | `127.0.0.1` | CLI `serve` 未给 `--host` 时的监听地址；局域网共享用 `0.0.0.0` |
| `VOICETRACE_COMPUTE_PORT` | `8766` | CLI `serve` 未给 `--port` 时的端口 |
| `VOICETRACE_COMPUTE_NODE_NAME` | 主机名 | 健康接口与主软件显示的节点名 |
| `VOICETRACE_COMPUTE_DATA_DIR` | `data/compute_node` | 节点任务临时目录（`jobs/<id>/...`） |
| `VOICETRACE_COMPUTE_MAX_QUEUE` | `8` | 运行 + 排队任务上限；达到后新提交返回 503；`0` 表示不限制（不推荐） |
| `VOICETRACE_COMPUTE_RETENTION_HOURS` | `24` | 任务目录保留小时数，后台定期清理；`0` 关闭自动清理 |
| `VOICETRACE_COMPUTE_MAX_UPLOAD_MB` | `600` | 单个上传文件大小上限（MB），超限返回 413 |

---

## 6. REST API 速查

- 基地址：`http://<节点IP>:8766`
- 除 `GET /healthz` 外，**所有接口都需要**请求头：`Authorization: Bearer <API Key>`。缺失或错误返回 `401`；非法请求格式返回 `400/415/422`；排队满或并发满返回 `503`；任务不存在/已清理返回 `404`；任务运行中取结果或删除返回 `409`；文件超限返回 `413`；运行中调用需要完整数据/删除不存在的资源按具体提示。
- 数据均为 JSON（产物下载除外）。不公开 `/docs` 与 `/openapi.json`。
- ID 为 12 位小写十六进制 `[a-f0-9]{12}`。
- 单卡串行执行：同一时刻一个任务在跑（GPU 信号量=1），其余排队；队列上限默认 8。

### 6.1 健康检查

`GET /healthz` —— 无需鉴权，仅表示进程存活：

```json
{"ok": true, "service": "voicetrace-compute-node", "version": "1.29.0"}
```

`GET /api/v1/compute/health` —— 需鉴权：

```json
{
  "ok": true,
  "service": "VoiceTrace Compute Node",
  "api_version": 1,
  "name": "声鉴 VoiceTrace",
  "version": "1.29.0",
  "node_name": "E2E-Node",
  "device": "cuda",
  "gpu": "NVIDIA GeForce RTX 5060 Ti",
  "vram": {"allocated_mb": 5184.7, "reserved_mb": 5196.0, "total_mb": 16283.4},
  "ffmpeg": true,
  "models": {"device": "cuda", "gpu": "...", "loaded": ["aasist4", "ast_music", "audioset", "spectra", "wavlm_sv"], "files_ready": {"aasist4": true, "spectra": true}, "errors": {}},
  "ready": true,
  "vision": {"available": true, "loaded": [], "errors": {}, "device": "cpu", "models": {"smaug": true, "community_forensics": true}},
  "av_sync": {"available": true},
  "same_song": {"available": true, "max_seconds": 240.0},
  "queue": {"active": 0, "queued": 0, "max_queue": 8},
  "limits": {"max_upload_mb": 600, "max_duration_sec": 1800},
  "capabilities": {"file_analysis": true, "same_song": true, "realtime_mic": false, "artifacts": ["spectrogram.png", "visual_contact.png", "av_sync.png"]},
  "retention_hours": 24.0,
  "server_time": "2026-12-26T20:15:40+08:00"
}
```

- `ready` 取决于核心模型文件是否齐全；模型在首次启动后台预热，刚启动时 `models.loaded` 可能为空或部分，数秒后再查即可。
- `vision` 只返回是否可用/就绪，不暴露节点本机文件路径。
- `realtime_mic` 恒为 `false`。

### 6.2 文件检测任务

#### 提交：`POST /api/v1/compute/jobs`

`multipart/form-data`：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `file` | 文件 | 是 | 任意带音轨的音频或视频（空文件 400；超 `MAX_UPLOAD_MB` 413） |
| `mode` | 字符串 | 否 | `auto`（默认）/ `speech` / `song`；其他值按 `auto` 处理 |

返回 `200`：

```json
{"job_id": "f7dc279e7c9c", "status": "queued", "filename": "sample.mp4", "mode": "auto", "file_size": 737920, "node_name": "E2E-Node", "version": "1.29.0"}
```

#### 查询：`GET /api/v1/compute/jobs/{job_id}`

```json
{
  "id": "f7dc279e7c9c", "kind": "file", "status": "done",
  "error": null,
  "events": [{"type": "progress", "ts": 1798287360.1, "pct": 12.0, "stage": "prepare", "label": "..."}],
  "filename": "sample.mp4", "mode": "auto", "file_size": 737920,
  "node_name": "E2E-Node", "version": "1.29.0",
  "created_at": 1798287345.8, "started_at": 1798287346.0, "finished_at": 1798287366.4,
  "elapsed_seconds": 20.45,
  "artifact_names": ["spectrogram.png", "visual_contact.png", "av_sync.png"]
}
```

- `status`：`queued` → `running` → `done` / `error`。
- `error` 在失败时为字符串（如 `RuntimeError: ...`）。
- `events` 是流水线进度事件（阶段、百分比、中文提示），可直接用于自己的进度条。
- `artifact_names` 只列出实际存在且非空的产物，白名单只有 `spectrogram.png`、`visual_contact.png`、`av_sync.png`。

#### 取结果：`GET /api/v1/compute/jobs/{job_id}/result`

- `done` → `200`，返回与本地检测同构的完整结果 JSON（`job_id`、`verdict`、`score`、`evidence`、`evidence_clips`、`multivoice`、`av_sync` 等）。
- 进行中 → `409 结果尚未生成（任务进行中）`；失败 → `409 任务失败：...`。
- 结果里的 `evidence_clips[].video_url/audio_url` 等指向 `/api/jobs/{job_id}/evidence-clip?...`（**本机主软件路径格式**）。自行调用节点 API 的开发者请直接用结果里的时间范围配合原文件生成切片；主软件会自动改写为本机任务路径并由原文件按需切片。

#### 下载产物：`GET /api/v1/compute/jobs/{job_id}/artifacts/{name}`

`name` 仅允许 `spectrogram.png` / `visual_contact.png` / `av_sync.png`，返回 `image/png`；其他名字（如 `result.json`、`../x`）返回 404/400。

#### 删除：`DELETE /api/v1/compute/jobs/{job_id}`

成功 `200 {"ok": true, "deleted": "..."}`；运行/排队中 `409`；不存在 `404`。删除会移除节点上的任务目录（原文件、中间人声、产物、结果）。

### 6.3 同曲鉴定任务

无界面同曲鉴定执行器与主软件算法一致：前 4 分钟（`SAME_TRIM_SECONDS=245.0`）输入、最多比较 240 秒；相同 SHA-256 直接返回 `duplicate_file`；人声过弱或分离失败回退混音并标记弱旁证。**v1.22 起**节点在同一任务中复用 Demucs 分离结果生成 `compare/` 下的 8 条分轨拼合 MP3（`SAME_MIX_ARTIFACT_NAMES`：`mix_both/vocals_both/accomp_both/vocal_diff/a_vocals/b_vocals/a_accomp/b_accomp`），把可用/已生成清单写入任务状态 `artifact_names` 与结果 `stem_audio`；主软件远程取回这些分轨并把 URL 改写为本地 `/api/same-song/{local_id}/compare/{key}`。A/B 原曲试听 MP3 与媒体端点仍由主软件取回结果后在本地用原文件生成/提供；若节点未生成任何可用分轨，主软件会在本地调用 `build_same_song_mix` 降级生成。

#### 提交：`POST /api/v1/compute/same-song`

`multipart/form-data`：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `file_a` | 文件 | 是 | 第一段（A）音频或带音轨视频 |
| `file_b` | 文件 | 是 | 第二段（B）音频或带音轨视频 |
| `conditions` | 字符串（JSON） | 否 | 6 个布尔条件的 JSON 字符串：`same_device`、`same_environment`、`same_processing`、`body_state_changed`、`emotion_changed`、`long_gap`；未知键忽略，非布尔值或非法 JSON 返回 400 |

返回 `200`：

```json
{"same_id": "83a5b7adfa08", "status": "queued", "filename_a": "take_a.mp4", "filename_b": "take_b.wav", "file_size_a": 737920, "file_size_b": 2116904, "conditions": {"long_gap": true}}
```

#### 查询 / 结果 / 删除

- `GET /api/v1/compute/same-song/{same_id}`：结构同文件任务，`kind` 为 `same_song`，`filename_a/filename_b`、`file_size_a/file_size_b` 有值；**v1.22 起** `artifact_names` 为已完成且存在的 `compare/{key}.mp3` 白名单名（如 `mix_both.mp3`、`vocal_diff.mp3`…），无分轨时为空数组。
- `GET /api/v1/compute/same-song/{same_id}/result`：返回同曲结果 JSON（`id`、`verdict`、`reproduction_score`、`context`、`components`、`windows`、`metrics`、`files`、`stems` 等），URL 为 `/api/same-song/{id}/...` 格式。
- GET /api/v1/compute/same-song/{same_id}/artifacts/{name}（**v1.22 新增**）：下载同曲分轨产物，
ame ∈ SAME_MIX_ARTIFACT_NAMES（8 个 {key}.mp3），Bearer 鉴权，成功返回 udio/mpeg；不在白名单或不存在返回 400/404。
- `DELETE /api/v1/compute/same-song/{same_id}`：同删除规则（运行/排队中 409）。
- 文件任务接口不接受同曲 ID，反之亦然（404）。

### 6.4 curl 示例

```bash
KEY="vtc_你的密钥"
BASE="http://192.168.1.20:8766"

# 健康
curl -s -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/health"

# 提交文件检测
JOB=$(curl -s -H "Authorization: Bearer $KEY" \
  -F "file=@/path/to/录屏原文件.mp4" -F "mode=auto" \
  "$BASE/api/v1/compute/jobs" | python -c "import sys,json;print(json.load(sys.stdin)['job_id'])")

# 轮询状态（直到 status=done/error）
curl -s -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/jobs/$JOB"

# 取结果与产物
curl -s -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/jobs/$JOB/result" -o result.json
curl -s -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/jobs/$JOB/artifacts/spectrogram.png" -o spectrogram.png

# 用完删除节点上的临时文件
curl -s -X DELETE -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/jobs/$JOB"

# 同曲鉴定
SAME=$(curl -s -H "Authorization: Bearer $KEY" \
  -F "file_a=@/path/a.m4a" -F "file_b=@/path/b.m4a" \
  -F 'conditions={"emotion_changed":true,"long_gap":true}' \
  "$BASE/api/v1/compute/same-song" | python -c "import sys,json;print(json.load(sys.stdin)['same_id'])")
curl -s -H "Authorization: Bearer $KEY" "$BASE/api/v1/compute/same-song/$SAME/result" -o same_result.json
```

### 6.5 Python `requests` 示例

```python
import time, requests

BASE = "http://192.168.1.20:8766"
H = {"Authorization": "Bearer vtc_你的密钥"}

with open("原文件.mp4", "rb") as f:
    r = requests.post(f"{BASE}/api/v1/compute/jobs", headers=H,
                      files={"file": ("原文件.mp4", f, "application/octet-stream")},
                      data={"mode": "auto"}, timeout=60)
    r.raise_for_status()
    job_id = r.json()["job_id"]

while True:
    st = requests.get(f"{BASE}/api/v1/compute/jobs/{job_id}", headers=H, timeout=15).json()
    if st["status"] in ("done", "error"):
        break
    time.sleep(2)

if st["status"] == "done":
    result = requests.get(f"{BASE}/api/v1/compute/jobs/{job_id}/result", headers=H, timeout=30).json()
    print(result["verdict"]["label"], result["score"]["p_ai"])
    img = requests.get(f"{BASE}/api/v1/compute/jobs/{job_id}/artifacts/spectrogram.png", headers=H, timeout=30)
    open("spectrogram.png", "wb").write(img.content)
requests.delete(f"{BASE}/api/v1/compute/jobs/{job_id}", headers=H, timeout=15)
```

> 主软件内置客户端（`core/compute_client.py`）使用同一套接口，并在取回后把任务 ID、切片 URL、图像与 `compute.backend="remote"` 写回本地结果。

---

## 7. 主软件接入：算力设置

### 7.1 界面操作

1. 在带显卡的电脑启动「算力节点」（见 §3 / §4），记下访问地址与 API Key。
2. 打开主软件，顶部导航进入 **「算力设置」**（`#/compute`）。
3. 选「远程算力 API」，填写地址（如 `http://192.168.1.20:8766`）与 Key。
4. 点 **「测试连接」**：返回节点名、显卡、版本、延迟与模型状态。
5. 点 **「保存设置」**：状态栏变为「远程算力 · 显卡型号」，算力页显示节点在线。
6. 之后在检测台或同曲鉴定页提交的任务自动交给远程节点；结果、频谱/声画图取回本地；证据切片在本地按需求从原文件生成（仍可回放/下载/归纳去重）。

### 7.2 行为与边界

- **离线文件检测**：完全由远程节点执行（Demucs、多模型、画面、声画、多声源等），主软件只负责上传、进度中继、取回与展示；结果会记录 `compute: {backend:"remote", node_name, remote_job_id, remote_elapsed_seconds, outputs_deleted_on_node}` 与 `engine.compute_backend="remote"`。
- **同曲鉴定**：A/B 两段上传到远程节点比较，结果与 v1.22 分轨产物取回本地，主软件补充生成原曲试听 MP3 与媒体端点（视频兼容编码可直接播放）；`compute.remote_same_id` 记录节点任务号；`stem_audio` 的 8 条轨道可由主软件本地 `/api/same-song/{local_id}/compare/{key}` 播放。
- **实时麦克风**：远程模式不支持；点击会提示切回本机或上传文件。远程模式下 `/api/health` 返回 `device="remote_api"`、`compute_mode="remote"`，前端顶部胶囊与处理中提示切换为远程文案。
- **远程不可用时**：顶部胶囊显示「远程算力未连接 / 模型未就绪」；新任务会失败并给出中文错误（节点不可达、401/403 Key 错误、413 文件超限、429/503 繁忙等）。已有本地历史任务不受影响；可随时切回「本机算力」，切回后本机需要重新预热模型。
- **节点临时数据**：主软件成功取回结果与图像后会自动请求 `DELETE` 清理节点任务目录（结果 `outputs_deleted_on_node=true` 表示节点确认删除；若网络异常则为 `false`，由节点保留时间兜底清理）；主软件本地仍保留完整结果与切片缓存，便于回看。
- **设置存储与保护**：`data/compute_settings.json`（原子写、收紧权限）；API Key 在响应与界面只显示掩码；测试连接只复用「已保存且 URL 完全一致」的 Key；`/api/compute/settings`、`/api/compute/test` 在公开体验版模式下返回 403（由运营者用环境变量配置）。
- **地址校验**：仅允许 `http://` / `https://`，拒绝内嵌账号密码、query、fragment 与非法端口；允许带路径前缀（反向代理子路径）。

---

## 8. 安全与部署建议

1. **只在可信局域网使用**：节点默认无 TLS；同网段设备可抓包看到上传的原文件与结果，请只连接你信任的节点。
2. **公网必须套 HTTPS 反向代理 / 隧道**（Nginx、Caddy、Cloudflare Tunnel、frp 等），并保持 API Key 足够长且随机。Nginx 关键配置示例：

```nginx
server {
    listen 443 ssl;
    server_name compute.example.com;
    ssl_certificate     /etc/ssl/fullchain.pem;
    ssl_certificate_key /etc/ssl/privkey.pem;

    client_max_body_size 600m;
    proxy_request_buffering off;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;

    location / {
        proxy_pass http://127.0.0.1:8766;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

  主软件填 `https://compute.example.com` 即可（如挂在子路径 `https://example.com/vt`，反向代理需保留该前缀）。
3. **不要把节点直接裸露公网**；如确需公网，限制来源 IP、开启防火墙、定期轮换 Key。
4. **隐私**：上传的原文件、人声分离中间文件、结果与产物保存在节点数据目录；节点管理员技术上可见上传的原始文件。主软件在远程模式的隐私提示会明确写「原文件会发送到你配置的节点」，不会声称「不上传云端」。
5. **CORS**：节点默认不开放跨域浏览器调用；推荐由后端或主软件客户端访问，不要用前端网页直连。
6. **文件白名单**：只允许 `spectrogram.png`、`visual_contact.png`、`av_sync.png` 三类产物下载；上传文件名会安全化；任务 ID 严格校验。
7. **主动清理**：用完后 `DELETE`；自动清理按 `VOICETRACE_COMPUTE_RETENTION_HOURS`（默认 24 小时）执行。

---

## 9. 限制与常见问题

- **能跑但很慢 / 显存不足**：首次任务要加载 Demucs、WavLM、AST-Music、MediaPipe 等，等待节点健康接口 `models.loaded` 出现 `aasist4/spectra/wavlm_sv` 后再提交；8 GB 显存只保证音频；视频全功能建议 12–16 GB。查看 `vram.allocated_mb/total_mb`。
- **节点健康 `ready=false`**：缺核心模型文件。在节点目录运行 `python voice_trace_compute.py check` 或 `download` 补齐；或把主软件安装目录的 `models/` 整个复制到套件同级 `models/`。
- **`401`**：Key 错误或漏了 `Authorization: Bearer ...`。节点启动日志/黑窗会打印当前 Key（显式指定或文件读取）；`--api-key` 优先级最高。
- **`403`**：反向代理拦截或来源限制；节点本身鉴权失败统一 401。
- **`413`**：文件超过 `VOICETRACE_COMPUTE_MAX_UPLOAD_MB`（默认 600）或 Nginx `client_max_body_size` 限制。
- **`503`**：`active + queued >= max_queue`（默认 8）；稍后重试或调大 `VOICETRACE_COMPUTE_MAX_QUEUE`。单卡串行，长视频会让队列变长。
- **`429`**：主软件本机对提交做了频率/队列保护；远程节点内只有 503。对外公开服务请自行在前置层加限流。
- **为什么远程模式不能实时麦克风？** 实时打分每 0.5–1 秒就要推流推理，需要极低延迟音频通路与本地试听校准；当前节点 API 只做离线任务。后续版本再评估流式接口。
- **为什么上传了但节点目录一会儿就没了？** 主软件取回成功后自动 `DELETE`，或超过保留时间被后台清理。
- **离线同曲鉴定**：当前 CLI 的 `analyze` 只处理单文件；同曲鉴定请通过主软件（本机或远程模式）或直接调节点 `same-song` API。
- **模型许可**：代码 MIT；模型权重遵循各自上游许可（AASIST4 / Spectra 为 CC BY-NC 4.0，SOFIA 研究用途，AST-Music 未声明等），节点部署同样受这些限制；详见 `MODELS.md` 与 `THIRD_PARTY_NOTICES.md`。

---

## 10. 验证记录（v1.18.0 算力节点工程验证，v1.19.0–v1.28.0 延续；不是准确率声明）

- 单元测试：新增 `tests/test_compute_node.py` 11 项，v1.18.0 全套 86 项通过；v1.19.0 增至 **87 项**通过；v1.20.0 纯前端仍为 87 项；v1.21.0 新增 `tests/test_technique_state.py`（4 项）与 `tests/test_speech_song.py`（4 项）共 95 项；v1.22.0 新增 `tests/test_same_song_mix.py`（5 项）共 100 项；v1.23.0 新增 `tests/test_consonant_posture.py`（8 项）共 108 项；v1.24.0 新增 `tests/test_breath_capacity.py`（11 项）共 119 项；v1.25.0 新增 `tests/test_accent_tone.py`（8 项）共 127 项；v1.26.0 新增 `tests/test_mic_posture.py`（5 项）、`tests/test_high_jump_posture.py`（3 项）与 `tests/test_same_song_mix.py` 新增 2 项共 137 项；v1.27.0 新增 `tests/test_stage_effort.py`（5 项）共 142 项；v1.28.0 新增 `tests/test_mechanical_feel.py`（9 项），全套 **151 项**通过（无需 GPU/权重）；覆盖 URL 校验、配置保存/掩码/环境变量锁定、结果 URL/ID 改写、节点鉴权、文件任务生命周期与产物白名单、空文件/失败任务、排队上限与运行中删除 409、同曲 API、`RemoteComputeClient` 真实 HTTP 交互，以及多模态旁证的合成分支与防误报闸门。
- 真实节点（RTX 5060 Ti 16 GB，独立进程 `voice_trace_compute.py serve`，临时数据目录）+ 主软件（8765）远程模式：
  - 健康：`device=remote_api`、`compute_mode=remote`；节点 `ready=true`、已加载 `aasist4/audioset/spectra/wavlm_sv/ast_music`、显存约 5.2 GB、延迟约 5–30 ms。
  - 远程文件检测：样本 `42e8930fc1b0/source.mp4`（0.74 MB）远程耗时 20.45 s，结果 `P(AI)=75.42%` 与历史本机一致；`spectrogram.png`（533,658 B）、`audio`（MP3）、证据切片（MP4 385,176 B / MP3 48,584 B）均返回 200；4 组切片 URL 改写为本机任务；`compute.backend=remote` 且 `outputs_deleted_on_node=true`；节点任务目录已清空。
  - 远程同曲鉴定：不同两段（原视频 vs 截取变速 WAV）远程耗时 1.72 s，返回 `natural_variation_context`（复现一致度 44.7），A/B 媒体端点均返回 200；重复上传同文件正确短路为 `duplicate_file`。
  - 独立 CLI：`info`/`check` 正常；`analyze` 不启动 Web 完成同一 0.74 MB 样本（35.64 s），`P(AI)=75.42%`，工作目录生成 `result.json`、`spectrogram.png`、`visual_contact.png`、`av_sync.png` 与 `frames/`。
  - 前端：直接打开 `#/compute` 在远程模式下显示节点在线、指标与指南；测试后已恢复本机模式并清理临时设置与测试任务。

> **v1.28.0 延续说明**：主软件/节点的文件检测结果新增 `mechanical_feel`（廉价 AI 声学机械感）音频旁证（只随 `result.json` 返回、不改评分，节点 API 与协议不变；远程文件检测会自动运行并返回对应 metrics/events，切片仍由主软件本地生成）；算力套件新增 `core/mechanical_feel.py`；全套 **151 项**单测通过。**v1.27.0 延续说明**：主软件/节点的文件检测结果新增 `stage_effort`（舞台动作—气息稳定性与高音表情）视频旁证（只随 `result.json` 返回、不改评分，节点 API 与协议不变；远程文件检测会自动运行并返回对应 metrics/事件，切片仍由主软件本地生成）；全套 **142 项**单测通过。**v1.26.0 延续说明**：主软件/节点的文件检测结果新增 `mic_posture`（麦克风持握—近讲一致性）与 `high_jump_posture`（高跳跃音/快字—口型响应）两个视频旁证（只随 `result.json` 返回、不改评分，节点 API 与协议不变；远程文件检测会自动运行并返回对应 metrics/事件，切片仍由主软件本地生成）；同曲鉴定节点任务自动回传新增对齐试听轨（白名单扩为 11 个 MP3，含 `vocals_aligned_both.mp3`、`vocals_aligned_diff.mp3`、`b_vocals_aligned.mp3`），比较上限放宽到前 6 分钟，节点协议与鉴权不变；全套 **137 项**单测通过。**v1.25.0 延续说明**：主软件/节点的文件检测结果新增 `accent_tone`（口音—语气拟态一致性）旁证（只随 `result.json` 返回、不改评分，节点 API 与协议不变；远程文件检测会自动运行并返回对应 metrics/事件，切片仍由主软件本地生成）；**v1.24.0 延续说明**：主软件/节点的文件检测结果新增 `breath_capacity`（气口—长句长音生理一致性）旁证（只随 `result.json` 返回、不改评分，节点 API 与协议不变）；**v1.23.0 延续说明**：主软件/节点的文件检测结果新增 `consonant_posture` 旁证（只随 `result.json` 返回、不改评分，节点 API 与协议不变）；**v1.22.0 延续说明**：同曲任务新增分轨产物回传（`artifact_names` 与 `/api/v1/compute/same-song/{id}/artifacts/{name}`，白名单 11 个 MP3），其余节点协议与鉴权不变，远程模式无需重配。远程任务的证据切片仍由主软件按本地原文件按需生成（`rewrite_remote_result` 后打开任务自动重挂 `EVIDENCE_CLIPS_VERSION=3`），悬浮窗播放、同切片疑点/反证旁注、进度高亮与本地任务完全一致；v1.21 新增的「技巧—口颌状态」（`core/technique_state.py`）与「唱—说声学差异」（`core/speech_song.py`）随核心模块一起包含在算力套件中，远程文件检测会自动运行并返回对应 metrics/事件（远端运行），切片仍由主软件本地生成；v1.20「互动辨假」页面是纯前端静态知识与本地记录器，不依赖算力节点，也不会调用节点 API；v1.22 的同曲分轨模块 `core/same_song_mix.py` 也随套件一并打包，节点执行同曲任务时直接生成分轨，主软件取回后用于「拼合试听 · 人声/伴奏分轨」，若节点未生成可用分轨则主软件本地降级生成。
>
> 测试样本均为作者已授权的内部回归样本；不同电脑、显卡、驱动与文件长度下耗时不同，以上仅为工程验证。