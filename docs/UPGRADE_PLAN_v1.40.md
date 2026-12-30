# 声鉴 VoiceTrace v1.40.0 · 极速轻量版 + 安装器第三方案

> 目标：给「只想快速听一下像不像 AI / 不想装 12 GB 全家桶 / 没有 NVIDIA 显卡」的普通用户一个真正轻量的入口，同时把它完整接进现有的 Windows 单文件安装器 `VoiceTrace-Setup.exe`。

## 1. 极速轻量版是什么

极速轻量版是**独立入口** `lite_app.py` + 独立前端 `static/lite.html / lite.css / lite.js`，不导入完整版 `app.py` 的流水线，只保留两项能力：

| 能力 | 说明 |
| --- | --- |
| **实时声音码表** | 麦克风 / 立体声混音 / VB-CABLE / VoiceMeeter / OBS 等虚拟跳线输入；声音一接入约 0.5 秒起、每 0.25 秒刷新 0–100 声学可疑度（`core/live_suspicion.py`，纯 numpy，CPU 毫秒级）；4.0375 秒窗就绪后 AASIST4 + Spectra-AASIST3 双旗舰在后台每 1.5 秒复核并接管主表盘。 |
| **上传音频报告** | 拖入音频/视频文件（最大 200 MB，支持常见格式，FFmpeg 解码为 16 kHz 单声道），后台任务分析最长前 600 秒，均匀抽样最多 16 个 4.04 秒窗；输出可打印的浅色 HTML 报告：整段 AI 概率、档位、双模型分、逐窗表、快速初筛曲线与四分量均值、可疑窗口列表、局限声明。 |

不包含（完整版独有）：视频画面 AI、声画一致性、人声分离/修音/同曲鉴定、全部旁证模块、实时检测后的完整六维报告与 WAV 保存/剪辑。轻量版页面与报告均写明「快速初筛是弱线索，不等同于模型 AI 概率；不能替代完整版取证」。

## 2. 评分口径（不改任何已有模型与阈值）

- 双旗舰模型：AASIST4（权重 0.72）+ Spectra-AASIST3（权重 0.28）；逐窗用完整版同一 `calibrate_p_fake` 校准后按 logit 加权融合，再 sigmoid。
- 整段概率取各窗融合后的均值；快速初筛只作 0–100 声学线索展示与曲线，不参与最终模型概率。
- 档位：≥70 高度倾向 AI / 合成；≥50 可疑偏高；≥30 证据不足 / 需人工复核；<30 更倾向真实录音。
- 与完整版离线模型权重、校准函数、阈值保持一致；没有新增或修改任何已有评分公式。

## 3. 安装器整合（`VoiceTrace-Setup.exe`）

安装方案下拉从 2 项扩展为 3 项：

| 方案 | 适用 | 模型 | 磁盘至少 | 下载量（约） |
| --- | --- | --- | --- | --- |
| 完整本地版 | NVIDIA 12 GB+ 显存 | 全部 | 22 GB | 11–13 GB |
| 本地音频优先版 | NVIDIA 8 GB+ 显存或远程算力 | 全部音频模型（跳过画面 AI） | 18 GB | 10–12 GB |
| **极速轻量版（新）** | 任何电脑 / 无显卡也可 | 仅 AASIST4 + Spectra（约 3.4 GB） | 8 GB | 约 4.2 GB |

- **自动推荐**：无 NVIDIA 显卡或显存 < 8 GB 的电脑，默认推荐「极速轻量版」；有 8 GB 以上 NVIDIA 仍推荐「本地音频优先版」（完整功能优先），但可手动切换极速轻量版。磁盘不足时也会自动降级推荐更轻的方案。
- **不覆盖原安装**：如果目标盘已有完整版/音频优先版安装（`D:\VoiceTrace`），默认把极速轻量版装到同盘 `D:\VoiceTraceLite`，避免改变原安装的启动模式；界面在手工选到旧目录时也会给出黄色提醒。
- **独立依赖**：新增 `requirements-lite.txt`（PyPI 的 Windows CPU 版 torch 2.9.1 + torchaudio + transformers + fastapi + uvicorn + soundfile + imageio-ffmpeg + requests 等，干净 venv 约 0.69 GB，uv + 清华源约 36 秒装完）。`setup_windows.ps1 -Profile lite` 使用该清单、轻量导入探针并跳过 MediaPipe。
- **只下双旗舰模型**：模型阶段 `-ModelGroups core`，仅 AASIST4 + Spectra，约 3.4 GB；其余模型组全部跳过。
- **启动器识别**：`client_launcher.cs` 读取 `data/install_info.txt` 的 `profile=lite`，启动 `uvicorn lite_app:app`；窗口标题/副标题变为「声鉴 VoiceTrace 极速版 · 实时声音码表 · 音频文件报告」；默认端口 8766（完整版 8765），两个版本可同时运行互不干扰。
- **快捷方式**：「声鉴 VoiceTrace 极速版」，与完整版快捷方式并存。
- **安装器内置修复**：修复全新 `.venv` 尚未安装依赖时，PowerShell 5.1 在 `$ErrorActionPreference='Stop'` 下因探针 stderr 触发 NativeCommandError 导致 deps 阶段直接失败的问题（新增 `Invoke-QuietProbe` 统一安全执行探针）；`requests` 已加入轻量依赖与探针，避免模型下载器 `fast_download.py` 缺包。

## 4. 接口速查（极速轻量版）

| 路径 | 说明 |
| --- | --- |
| `GET /`、`GET /lite` | 轻量版页面（实时码表 / 上传音频报告） |
| `GET /api/health` | `ready=true`、`edition=lite`、`version`、`device=cpu/cuda`、`gpu`、`models_ready`（与启动器健康检查契约一致） |
| `GET /api/lite/status` | 环境、引擎版本、限制与已加载模型 |
| `WS /ws/mic` | 与完整版协议对齐：`mic_ready`、`mic_fast`（0.5 s 起每 0.25 s）、`mic_window`（4.04 s 窗后台复核，每 1.5 s 一次）、`mic_error`、`mic_stopped` |
| `POST /api/lite/analyze` | `multipart file`（≤200 MB），返回 202 + `job_id` |
| `GET /api/lite/jobs/{id}` | 任务状态：`queued / decoding / models / done / error` 与进度 |
| `GET /api/lite/jobs/{id}/report.html` | 可打印 HTML 报告 |

## 5. 验证记录

- 单元测试 `tests/test_lite_app.py` 8 项全过（`python -m unittest tests.test_lite_app -v`）。
- GPU 端（8777，`lite_app`）：`ai_aria.mp3` 13.46 s → P(AI)=97.95%，AASIST4 99.65、Spectra 51.61，11 窗；`real_libri_0.wav` 5.86 s → 0.77%，AASIST4 3.88、Spectra 0.01，3 窗；耗时字段已修复为推理结束后真实耗时（首跑含模型加载约 16.1 s，二跑约 1 s）。
- 干净 CPU venv（只用 `requirements-lite.txt`，torch 2.9.1+cpu）：安装约 36 s、venv 约 688 MB；`ai_aria.mp3` 首跑 21.6 s（含模型加载）、二跑 8.1 s（11 窗约 0.73 s/窗），结果与 GPU 一致（97.95%）。
- Chrome 无头虚拟麦克风端到端：AI 假麦 2.2 s 快速初筛 65 可疑偏高，7.2 s 模型接管 99 高度可疑（AASIST4 99.8、Spectra 51.1）；真唱假麦 28 偏低，模型 1%；停止后按钮/状态正常。上传页端到端：`ai_aria.mp3` 报告 98.0%、11 窗、可打印/下载。
- 安装器（真实静默安装 `D:\Temp\lite_test\install_lite`，`--profile lite --source oneclick.zip`）：10 个步骤全部成功（`result=ok`，`profile=lite`），详见第 7 节。

## 6. 边界

- 极速轻量版是「快速初筛 + 双旗舰音频报告」，不含画面/声画/人声分离/同曲鉴定/旁证；快速四分量在真实语音上也可能偏高（例如 `real_libri_0` fast_mean 66.7），界面与报告明确提示以模型结论为准。
- 上传报告只分析前 600 秒、最多 16 窗，长音频会均匀抽样；不能替代完整版全片多维取证。
- CPU 版 PyTorch 在弱 CPU 上首次加载模型可能 10–30 秒，之后每窗约 0.5–1.5 秒；实时码表毫秒级，但双旗舰复核在 CPU 上可能慢于 GPU。
- 不修改任何已有模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定。

## 7. 安装器实测（v1.40.0）

- 命令：`dist\VoiceTrace-Setup.exe --auto-install --auto-exit --install-dir D:\Temp\lite_test\install_lite --profile lite --source D:\Temp\lite_test\VoiceTrace-OneClick-Setup-v1.40.0.zip --no-launch --no-shortcut --log-file ... --report ...`；报告 `result=ok / exit_code=0 / profile=lite`，preflight → download → extract → copy → python → venv → deps → ffmpeg → models → finish 全 `done`，launch `skipped`（`--no-launch`）。
- 实测中修掉两个真实故障：① PowerShell 5.1 在 `$ErrorActionPreference='Stop'` 下把新 venv 失败探针的 stderr 当终止错误（新增 `Invoke-QuietProbe` 统一静默探针）；② 轻量依赖漏了 `requests` 导致 `scripts/setup_models.py` 下载失败（补入 `requirements-lite.txt` 与两处探针）。
- 磁盘占用：`.venv` 0.68 GB，`models` 3.43 GB（仅下载 core 的 AASIST4 + Spectra-AASIST3；`models\SOFIA`、`models\mediapipe` 仅有安装占位文件，无大权重），依赖约 36 s 装完；双旗舰模型 4 文件 / 24 连接并行下载约 10 分钟（Spectra 4.5 MB/s、AASIST4 3.4 MB/s）。
- `data\install_info.txt` 写入 `profile=lite`、`version=1.40.0`、`install_dir=...`；最终自检通过（Python 3.12 / 依赖 `DEPS_OK torch=2.9.1+cpu cuda=False` / FFmpeg / core 模型）。
- 启动验证：运行安装目录 `声鉴VoiceTrace.exe --no-browser`，4 秒内 `http://127.0.0.1:8766/api/health` 返回 `ready=true / edition=lite / version=1.40.0 / device=cpu`，窗口标题「声鉴 VoiceTrace 极速版」；在安装后的 CPU 实例上上传 `data\demos\ai_aria.mp3`，25 秒内完成（首次含模型加载），`P(AI)=97.95%`、AASIST4 99.64%、Spectra 51.61%、11 窗，HTML 报告可生成（4888 字节）。测试后已结束进程并确认 8766 无监听。