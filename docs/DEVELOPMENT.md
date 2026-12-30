# 开发者指南（Development Guide）

面向想读代码、修 Bug、加检测维度、做二次开发或发版的人。用户安装与使用见 [`README.md`](../README.md) 与 [`快速上手.txt`](../快速上手.txt)，算法细节见 [`TECHNICAL_REPORT.md`](../TECHNICAL_REPORT.md)。

## 1. 环境准备

### 推荐开发环境

- Windows 10/11 x64 或 Ubuntu 22.04/24.04；
- Python 3.12；
- NVIDIA GPU（仅跑单元测试/静态检查不需要 GPU；跑真实推理建议 ≥8 GB 显存，视频全流程 ≥12 GB，推荐 16 GB）；
- FFmpeg（Windows 一键脚本放 `tools/ffmpeg/bin/ffmpeg.exe`；Linux 用系统包）；
- Node.js 20+（只用于 `node --check static/app.js` 语法检查）。

### 最短流程（已安装过本项目的机器）

```powershell
# Windows
.\.venv\Scripts\python.exe -m py_compile app.py core\config.py core\pipeline.py core\scoring.py
node --check static\app.js
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts\setup_models.py --check
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8765
```

```bash
# Linux / macOS 开发者（模型推理仅 NVIDIA CUDA 环境验证过，CPU 可跑纯逻辑测试）
python3.12 -m venv .venv && . ./.venv/bin/activate
pip install -r requirements.txt
pip install --target tools/mp_libs mediapipe==1.5.0
python scripts/setup_models.py
python -m uvicorn app:app --host 127.0.0.1 --port 8765
```

> `requirements.txt` 按 CUDA 12.8 实测版本固定了 PyTorch 2.9.1；其他 CUDA 版本请按 [PyTorch 官方安装矩阵](https://pytorch.org/get-started/locally/) 替换 `torch/torchvision/torchaudio`，不要盲目混装。

## 2. 代码地图

| 路径 | 职责 |
| --- | --- |
| `app.py` | FastAPI 服务：页面、上传/任务队列、公开模式鉴权与限流、结果 JSON、HTML 报告、打印模板、WebSocket/实时路径 |
| `core/config.py` | `APP_VERSION`、模型卡片、融合权重、阈值（含 `SONG_CONSENSUS_FLOOR`）、路径与环境配置 |
| `core/pipeline.py` | 主流水线：解码 → 内容路由 → 人声分离 → 滑窗推理 → 双视角仲裁 → 各取证模块 → `finalize_result` |
| `core/models.py` | 模型加载与推理封装：AASIST4、Spectra-AASIST3、AST-AudioSet、WavLM、AST-Music-60s 等；`calibrate_p_fake` |
| `core/singing.py` / `core/sofia_runtime.py` | SOFIA 歌声专项模型封装与运行时 |
| `core/scoring.py` | 窗口级/文件级融合、概率校准、双视角冲突仲裁、v1.9 跨源强一致下限、置信度、时间轴、`build_explanations` 证据与公式 |
| `core/forensics.py` | 六维声学取证：频谱天花板、谐波纹理、微韵律、说话人一致性、瞬态/接缝、来源元数据 |
| `core/pitch.py` | 修音（音高校正）检测：CREPE F0、半音量化、平台、阶梯瞬跳、颤音缺失 |
| `core/vision.py` | 视频逐帧画面 AI 检测（Smaug + CommunityForensics + 人脸区域复核） |
| `core/av_sync.py` | 声画跨模态一致性（MediaPipe 478 点 + 52 项表情 blendshape）、表情微动态、语气—表情匹配、神态—歌声情绪与口腔状态接入、融合调整；v1.12 新增内唇开口面积 `iaper`；v1.13 新增 `_mouth_visual_features` 内唇区域暗腔/组织填充像素比例 |
| `core/affect.py` | v1.10 神态—歌声情绪一致性旁证（笑意/紧绷 vs 歌声低沉/明亮；控制张口度的动态同步；纯 numpy + scipy，复用 av_sync 特征） |
| `core/oral_state.py` | v1.12–v1.13 口腔状态—发声开口一致性旁证（发声需求前 30% 高需求帧 vs 内唇开口面积/内唇间距/jawOpen；v1.13 新增张口时可见内口腔空腔（暗腔 <15% 且亮色组织 ≥55%）第三分量 45% 与回退路由；纯 numpy + scipy，可单测） |
| `core/preparation.py` | v1.16 预备动作—协同发音旁证（快速音高跃迁前口颌准备 55% / F1/F2 元音转换前唇形预动 45%；目标前 40–380 ms 首次越线提前量；仅旁证不改分；纯 numpy，可单测） |
| `core/beauty.py` | v1.14 美颜/磨皮滤镜干扰评估与 `resolve_face_clue` 门控；纯 numpy 可单测 |
| `core/same_song.py` | v1.15 同曲鉴定：F0/chroma + 移调搜索 + Sakoe-Chiba DTW + 五维复现一致度 + 6 轴情境条件 + 5 s 窗口；纯 numpy/scipy，不导入 librosa/torch（CI 可导入） |
| `core/evidence_clips.py` | v1.12–v1.19 证据切片元数据与同切片聚合：遍历全部证据列表、选 5–15 s 切片窗口、生成 `clip` URL；v1.19 `EVIDENCE_CLIPS_VERSION=3` 按起止各差 ≤0.35 s 聚合 `G1/G2…`（仅复用切片文件与聚合旁注），每条证据 `clip.member_id=E1…`，成员保留完整 `id/scope/side/side_label/title/detail/time_ranges/has_time_ranges/anchor`；`_normalize_time_ranges` 清洗精确区间；实际切片由 app.py 端点在 `clips/` 按需缓存 |
| `core/physiology.py` | 人声生理约束筛查（跨音区音色、大动态跨度下音色统一、音高—力量/明亮度、气口；`assess_dynamic_timbre` 纯逻辑可单测） |
| `core/articulation.py` | 发音/咬字动力学旁证 |
| `core/environment.py` | 录音环境/现场痕迹旁证 |
| `core/prosody.py` | 语气与共鸣动力学旁证 |
| `core/audio_io.py` | FFmpeg 解码、重采样、音频信息探测、人声轨读取 |
| `lite_app.py` | v1.40–v1.41 极速轻量版 FastAPI 服务：实时码表 + 双旗舰复核 + 边算边录 WAV 切片（真假表单分组、`/api/lite/live/{session}/clips/{file}`、停止补窗与 15 分钟上限）+ 上传音频 HTML 报告；模型权重/校准/50% 分界复用完整版 |
| `core/lite_kind.py` | v1.41 轻量唱歌/说话识别（纯 numpy 约 5 ms/4 s 窗，5 项启发式特征；仅展示，不参与评分） |
| `static/lite.html` / `lite.css` / `lite.js` | 极速轻量版单页：码表、真唱/假唱双表单、唱歌/说话标签、单播放器切片回听/下载、上传报告；支持 `WS /ws/mic` 的 `mic_kind` / `mic_window.record` / `mic_stopped` |
| `static/app.js` / `index.html` / `styles.css` | 单页前端：检测台、结果页、同曲鉴定、听看辨别、互动辨假（`#/interact`，v1.20）、技术原理、算力设置、历史记录；无构建步骤，直接由 FastAPI 托管 |
| `scripts/` | 安装、模型下载、便携版打包、smoke test、评测脚本 |
| `deploy/` | Dockerfile / docker-compose / Caddyfile / 一键服务器部署脚本与文档 |
| `tests/` | 不依赖 GPU 与模型权重的纯逻辑单元测试（CI 运行） |
| `TECHNICAL_REPORT.md` | 白皮书：模型选型、公式、阈值、校准、回归与局限（改动评分必须同步） |

### 一次检测的数据流（简化）

```text
上传文件 / 麦克风
  → FFmpeg 解码 + 元数据
  → AST-AudioSet 内容路由（speech / song / music）
  → 歌曲：Demucs 人声分离 → 原始混音 + 分离人声双视角滑窗（4.04 s / 1 s 步长）
  → AASIST4 + Spectra-AASIST3（+ 歌曲 SOFIA）逐窗推理 → 单模型校准 → 窗口融合
  → 双视角仲裁（一致 / 单视角 / 冲突折中）
  → AST-Music-60s 整曲视角（0.10 权重，±0.40 logit）
  → 声画一致性保守调整（可见人脸视频，±0.40 logit）
  → v1.9 跨源强一致下限（仅歌曲、仅保下限）
  → 置信度 + 局部可疑片段 + 时间轴
  → 六维声学取证 / 修音 / 画面 AI / 生理 / 咬字 / 环境 / 语气 / 语气—表情 / 神态—歌声情绪（旁证与解释）
  → finalize_result → 结果 JSON → Web 结果页 / HTML 报告
```

## 3. 如何新增/修改一个检测维度

1. **先确认许可与科学依据**：新模型或数据必须许可兼容（代码 MIT；不要引入 GPL/AGPL 导致分发冲突，或明确隔离为可选依赖）；README/TECHNICAL_REPORT 需写清它测什么、为什么、何时失效。
2. **放入独立模块**：例如 `core/new_dim.py`，提供 `analyze_xxx(...) -> dict`，内部包含 `available/applicable/score/components/metrics/metrics_cards/explanations/verdict/limitations`（可参考 `core/prosody.py` 或 `core/articulation.py` 的返回结构）；失败/不适用返回 `available: false`，不要让主流程崩溃。
3. **接入流水线**：在 `core/pipeline.py::_process_after_routing` 中调用并写入结果顶层字段；注意复用已解码音频/人声轨，避免重复解码。
4. **决定是否进入概率**：
   - 默认只作旁证：写进 `explanations.for_ai/for_real` 与 `limitations`，**不改** `p_ai`；
   - 若要改分：必须单独开 RFC/Issue，提供真/假样本回归、误报分析、与现有模型的独立性论证，并在 `TECHNICAL_REPORT.md` 记录公式与阈值。不要用少数样本硬调权重。
5. **结果页与报告**：`static/app.js` 增加卡片/chip/技术页说明；`app.py` 打印报告模板同步；必要时更新 `CITATION.cff`、`CHANGELOG.md`。
6. **测试**：
   - 纯逻辑放到 `tests/`（不加载模型权重）；
   - 有模型推理的做一次真样本 + AI 样本回归，记录在 `TECHNICAL_REPORT.md` §7；
   - 不要提交用户素材或大文件。

## 4. 评分校准规则（v1.9）维护提醒

`core/config.py::SONG_CONSENSUS_FLOOR` 与 `core/scoring.py::_evaluate_song_consensus_floor`：

- 仅 `content_type == "song"`、时长 ≥12 s、整曲模型可用、双视角可用时计算；
- `strong`：AASIST4 分离人声 ≥90% 且覆盖 ≥90% + SOFIA 人声 ≥45% + AST-Music ≥90% → 下限 86%；
- `convergent`：AASIST4 ≥65%/覆盖 ≥65% + Spectra ≥50%/覆盖 ≥50% + SOFIA ≥45% + AST-Music ≥90% → 下限 74%；
- 只取 `max(原分, 下限)`，不重复加 logit；`score.av_adjustment.p_after_av_pct` 必须保留校准前 AV 后值；
- 改阈值或公式前请先阅读 `TECHNICAL_REPORT.md` §4.2.5 与 §7.8，并在 `tests/test_calibration.py` 增补边界用例。

### 4.1 v1.10 神态—歌声情绪一致性（旁证）维护提醒

`core/affect.py::analyze_affect_congruence`：

- 只消费 `core/av_sync.py` 已算好的逐帧特征（`bs_smile` / `bs_frown` / `bs_brow_down` / `smile_geo` / `mar` / 音节时间 / MIDI / 谱质心 / 浊音掩码）；没有 blendshape 时只用几何 `smile_geo` 回退；
- 静态 55%：笑意帧需 `bs_smile≥0.30 且 smile_geo≥0.035`，占比 ≥0.22/≥0.35 分档；声音情绪代理 `V=0.55×clip((midi_med−60)/7,−1,1)+0.45×clip(log2(cent_med/1300)/0.8,−1,1)`；失配加分阈值见 `TECHNICAL_REPORT.md` §4.3.10；
- 动态 45%：笑意信号先对 `mar` 做最小二乘残差再与歌声代理平滑 0.8 s 后算 Spearman，样本要求 ≥4 s、n≥60、残差 std≥0.012、voice std≥0.15；
- 综合分不参与概率、不改 AV 五分量；进入顶层证据权重 0.62/0.40；**不能**写成情绪识别/读心术/知道歌词；
- 改动阈值须同步 `tests/test_affect.py` 并跑缓存 14 样本回归（至少确认真唱 db66、f5f5 不误报）。

### v1.12–v1.13 口腔状态维护提醒

`core/oral_state.py::analyze_oral_state`：

- 输入是 15 fps 统一网格上的声学序列与口型序列（`gap`、`iaper`、`bs_jaw`，v1.13 增加 `cavity_ratio`、`tissue_ratio`）；高需求帧由 `0.45×z(响度)+0.30×z(log2 谱质心)+0.25×z(音高)` 前 30% 定义，“嘴几乎未张开”= `gap<0.035`、`jawOpen<0.18` 且 `iaper` 低于本人有声帧第 35 百分位；总失配 ≥0.50 s 才加分，并设“高需求时开口度整体明显更大”的保守回调。
- v1.13：明显张口（`gap≥0.085` 且 `iaper≥0.012`）的高需求帧上，`cavity_ratio<0.15` 且 `tissue_ratio≥0.55` 记 `blocked`；累计 ≥0.50 s 且空腔分量 ≥56 才启用 `0.35/0.20/0.45` 新权重并取 `max(新加权分, v1.12 旧分)`，否则回退 60/40；强/弱疑点门槛与阈值见 `TECHNICAL_REPORT.md` §5.15。
- **不得写成“检测舌头/构音诊断”**：MediaPipe 478 点没有舌头关键点；文案统一写“近似可见开口度，舌体拱起遮挡内口腔会表现为开口不足，但需排除遮挡/闭口音/假声”。只作旁证，不改 AV 五分量、声画置信度与综合概率。
- 改阈值须同步 `tests/test_oral_state.py`（8 项），并至少用 0b740、2146（空腔充足/回退）、fa2c（空腔分量未达门槛）、737b（无高需求明显张口帧）与 191a7ef36b30（应触发强疑点）复核，防止把闭口音/换气或遮挡误报成“口腔失联”，也防止把“张嘴但无暗腔”再判成较匹配。

### v1.16 预备动作—协同发音维护提醒

`core/preparation.py::analyze_preparation`：

- 只复用 15 fps 统一网格上的 `midi/db/voiced/gap/iaper/bs_jaw/f1/f2/lipw`，不新增模型/权重；有效帧要求 `voiced` 且 `db > noise_floor_db+6` 且 `db > -36`，至少 `max(30, 2.5×fps)` 帧，否则 unavailable。
- 音高跃迁：前后 `[-0.45,-0.12]` s vs `[+0.12,+0.36]` s 中位差 ≥2.0 半音、持续 ≥55%、0.55 s NMS；目标后开口增益 ≥0.30 z 才评估；预备窗 `[-0.38,-0.02]` s 峰值 ≥20% 目标增益且 `lead_ms=(t_on−t_cross)×1000` 落在 40–400 ms 判 `passed`。元音转换：F1 ≥90 Hz（归一 140）或 F2 ≥150 Hz（归一 220，需 lipw），按较大标准化维选主维，F1 映射 mouth、F2 映射 lip_spread（按 Δ 方向）；预备窗 `[-0.28,-0.02]` s、提前 40–300 ms。
- 每类 ≥3 次可评估才出分；`score=50+40×clip((0.55−rate)/0.55,−1,1)`，再按 `min(1,N/5)` 向 50 收缩；综合 55/45，单类可用时权重 1 并乘 0.85 收缩。**不改 AV 五分量、声画置信度与综合概率**；证据权重 0.60/0.40×强度仅排序，事件 `time_range` 交给 `evidence_clips` 生成切片。
- **不得写成能识别翘舌/平舌、直接追踪舌头或构音诊断**：MediaPipe 478 点没有舌头关键点，只能用可见口颌/唇形 + F1/F2 做代理；不会唱歌的真人初学、轻声/假声/闭口音、慢歌、遮挡、侧脸、美颜滤镜、15 fps 抽帧与整体音画偏移都会造成缺失或误判，AI 也可能学会协同发音。
- 改阈值须同步 `tests/test_preparation.py`（9 项），并至少复核历史样本 42e8930fc1b0（40.1/匹配 3/4）、ead213891697（39.9/匹配 5/7）、ec8767104a2b（53.1/常见 3/6）、9d690fd5764a（53.1/常见 3/6），确认不会把自然预备或不可评估样本误抬成疑点。

`core/evidence_clips.py` + `app.py::job_evidence_clip`（v1.19 维护提醒）：

- 新任务在 `process_file` 存盘前调用 `attach_evidence_clips`；旧任务在 `_load_result_from_disk` 读取时自动补齐；若新增了证据列表字段，记得在 `_iter_evidence_lists` 注册，否则该列表证据不会带 `clip`。
- 切片窗口 5–15 s：优先证据清洗后的 `time_ranges`，否则回退时间轴融合 P(AI) 最高窗口；`anchor` 取 `evidence` 或 `fallback`。改变窗口策略时同步 `tests/test_evidence_clips.py`（当前 11 项，含 v3 版本、同切片聚合、成员完整 detail、`time_ranges` 清洗、共享组代表选择、旧版重挂）。
- v1.19 同切片聚合：`EVIDENCE_CLIPS_VERSION=3`、`GROUP_TOL_S=0.35`、`_normalize_time_ranges(ranges, duration)`（浮点化、有限性检查、按时长裁剪、丢弃倒置/空/短于 0.05 s 区间、排序、相同起止 ±0.02 s 去重、2 位小数）；每条证据 `clip.member_id`（`E1…`，本次结果内唯一）；`groups[].members[]` 保留 `id/scope/side/side_label/title/detail/start/end/time_ranges/has_time_ranges/anchor`；`clip.group_label` 为「同切片 N 条证据」，`evidence_clips.note` 说明同切片集合只复用切片与聚合旁注。**后端 `members`/`evidence_count` 保留全部原始证据、不在后端去重**，跨模块去重只在 `static/app.js::evDedupeAnnMembers`（按 `side + detail` 归纳并保留 `merged_ids`）。改结构时同步 `TECHNICAL_REPORT.md` §5.22 与 `tests/test_evidence_clips.py`。
- **结果页交互（不要改回按组播放）**：v1.19 已彻底移除顶部 `.ev-group-*` 共享组面板、`.ev-group-jump` 跳转按钮和 `.ev-clip-player` 内联播放器；每条证据渲染 `.ev-clip` 条，点击打开 `#ev-float-win` 悬浮窗（`ensureFloat/openClipFloat/closeEvFloatWin`），旁注 `#evFloatAnnList` 列出同切片全部疑点与反证并随播放进度用 `global_t = clip.start + media.currentTime` ±0.05 s 命中 `time_ranges` 高亮 `is-hit`；时间胶囊 `.ev-ann-point` 可 seek。改前端时同步 `static/styles.css`（`.ev-float-*`、`.ev-ann*`）与 `app.py` 打印报告「同切片证据索引」文案，并用真实浏览器点击验收（纯 DOM `.click()` 会被自动播放策略拦截）。
- 端点只允许 `video/audio/poster`，校验 job_id 与时间范围（0.2–30 s），切片缓存在 `data/jobs/<id>/clips/`；删除任务会连同切片一起删除。不要将切片写入仓库或 `dist` 源码包。远程算力任务由主软件在该端点按本地原文件按需生成切片，悬浮窗旁注逻辑与本地任务一致。

### v1.14 美颜/磨皮滤镜干扰评估维护提醒

`core/beauty.py`（纯 numpy，供 CI 单测直接导入）+ `core/vision.py::_extract_beauty_features`：

- 逐帧在 Haar 最大人脸框内做 YCrCb 肤色掩膜（内缩 3%、中央 15–85%×12–92%、Y>55、133<Cr<180、80<Cb<135、gray>40、开运算+腐蚀、有效肤色像素 ≥300），统一缩放到 256 px 宽；`grad_ratio = 皮肤 Sobel(幅值/4) 梯度中位 / max(1, 人脸 p95)`，`flat_frac = 皮肤中梯度 < max(1.2, 0.03×p95) 的占比`；单帧 `100×(0.60×clip((0.22−grad_ratio)/0.12)+0.40×clip((flat_frac−0.08)/0.17))`，全片取有效帧中位；有效帧 <3 判不可用。
- 阈值：`≥60` 美颜/磨皮滤镜疑似、`35–59` 可能有轻度美颜/平滑、`<35` 未见明显美颜/磨皮特征。门控规则集中在 `resolve_face_clue(p_ai_v, p_face_v, beauty_suspected)`：只有美颜不疑似且 `p_face_v≥50%`、`p_ai_v<50%` 才输出 `face_ai_clue`；美颜疑似时 `face_ai_review_confounded=True`，不生成局部 AI 人脸线索，`core/scoring.py` 跳过该条 `for_ai`，`model_agree` 不计 face 分支。**不得写成美颜相机识别/换脸鉴定/能证明或排除 AI 人脸**；全画面 AI 概率与音频概率均不因该指数改变。
- 改公式或阈值须同步 `tests/test_vision_beauty.py`（6 项），并至少用以下便携样本的既有采样帧 + `face_box` 复核：`50377901ecd2`（96.8，降级）、`0b740`/`03eb355b4102`（60.6，刚好过阈值）、`f5f5cda2745f`（78.2，原判决不变）、`191a7ef36b30`（仅 1 帧 → 不可用）。已有一只高/低样本见 `TECHNICAL_REPORT.md` §5.17；注意 OpenCV 读中文路径必须 `np.fromfile + cv2.imdecode`（`vision.py` 内部用 PIL 帧，无此问题）。
- 若未来在 CI 之外直接新增 `core/vision.py` 单测，注意模块顶层导入 PIL/Torch/OpenCV，不能放进仅装 numpy/scipy 的 CI；纯逻辑测试只导入 `core/beauty.py`。

### v1.15 同曲鉴定维护提醒

`core/same_song.py`（纯 numpy/scipy；`compare_takes` 主入口）+ `app.py` 同曲线程/端点 + `static/app.js` 同曲页面：

- 信号流程：`trim_silence`（相对峰值约 −34 dB，首尾各留 0.15 s）→ F0 归一化自相关（100 fps，hop=160/win=1024，65–1000 Hz，能量门限 `max(0.0012, p95*0.035)`，peak≥0.48）→ 10 fps 12 维音级 chroma（F0 映射，浊音帧 <8% 回退频谱 chroma）→ 12 个循环移调搜索最佳 + Sakoe-Chiba 带宽 DTW（零向量帧：双侧静音 cost=0、单侧静音 cost=1）→ 路径反推 A→B/B→A 时间映射 → 将 B 的 100 fps F0/RMS/起音包络与 50 fps MFCC 映射到 A 轴逐帧比较。
- 权重与公式在 `compare_takes` 内固定：pitch 0.32 / timing 0.28 / timbre 0.20 / dynamics 0.12 / waveform 0.08；缺失分项按可用权重重归一。判定顺序与阈值：SHA-256 相同→`duplicate_file`；chroma 内容 <62% / 时长比不在 0.45–2.2 / 浊音重叠 <1 s→`different_song`/`length_mismatch`/`insufficient_overlap`；波形最大相关 ≥0.975→`near_duplicate`；overall≥85 且 pitch≥88、timing≥82、timbre≥80、dynamics≥82→`suspicious_reproduction`；overall≥65→`similar_but_not_extreme`（有变化且 ≥78/≥85/≥78→`cross_context_high_similarity`）；否则 `natural_variation(_context)`。**这些阈值不是在真实标注集上校准的最终值**，改动须同步 `tests/test_same_song.py` 并重测合成 5 样本（`a/dup/template/human/other.wav`）与一段真实样本。
- 情境条件键与语义：`same_device/same_environment/same_processing` 的 `true`=相同、`false`=不同；`body_state_changed/emotion_changed/long_gap` 的 `true`=有变化。前端 `SAME_COND_META.changedValue` 决定「不同/有变化」选项发送的值，**不要改回简单按 true/false 映射**（否则选「不同」会被后端当成相同）。后端 `_assess_conditions` 输出 changed/same/unknown；低一致度在有变化时不得解释为「更像真人」，跨情境高度一致才提示重点复核。
- 窗口：5 s / 步长 2.5 s；`_local_window_metrics` 中 MFCC 为 50 fps，mask 必须按 `MFCC_FS` 独立插值，不能复用 100 fps 的 F0 mask；窗口时间已加回首尾静音偏移，前端 `.same-win` 的 `data-win-a/data-win-b` 驱动 `sameMediaA/B` 同步 seek 与播放。
- 人声分离回退：`_same_song_thread` 先算混音 RMS；Demucs 不可用或人声过弱（`v_rms < max(0.0015, 0.02*mix_rms)`）则用混音并写 `stems[which].used="mix_fallback"`；只要有回退，必须在 `verdict.detail` 与 `limitations[0]` 标明属于「弱旁证」（相同伴奏会抬高一致度），`limits.stem_fallback=True`。
- 浏览器视频播放：只有 `.mp4/.mov/.m4v/.webm` 且 `video_codec` 为 h264/vp8/vp9/av1 时 `browser_video=True` 用 `<video>`；HEVC 等退回 MP3 试听，避免黑屏无声。每轨最多比较前 6 分钟（上传保存完整原文件，但输入/Demucs 截前 365 s、`compare_takes max_seconds=360`）；单文件检测的 `data/jobs` 历史不受影响。
- **定位声明**：同曲鉴定不是 AI 概率，也不进入 `/api/jobs` 单文件检测流程；前端不得把它写成「AI 实锤」。`duplicate_file`/`near_duplicate` 只证明同源录音，不能证明是否 AI。

### v1.16 / v1.17 旁证模块维护提醒

- **v1.16 预备动作—协同发音**：`core/preparation.py` 纯 numpy，从 `av_sync.py` 的 15 fps 网格读取 F1/F2/MIDI/db/gap/iaper/jawOpen/lipw；不要声称能识别翘舌/平舌或追踪舌尖，478 点不含舌头。改阈值同步 `tests/test_preparation.py`（9 项）。
- **v1.17 多声源旁证**：`core/multivoice.py`（纯 numpy/scipy/librosa，`analyze_multivoice` / `multivoice_unavailable`）。① 同时双声重叠必须用**最低显著谱峰**作主基频（不要换回 YIN/自相关，否则五度/八度和声会锁到共同次谐波）；残差谐波网格必须是四分之一半音 `2**(k/48)`（误用 1/4 半音 `2**(k/4)` 会漏检五度/二度）；排除 2–8 倍整数泛音（向上 0.65 / 向下 1.25 半音），累计双声 <`dual_strong_min_seconds`（0.85 s）封顶 63，防短碎片判强；事件统计中位数只对 `is_dual` 帧计算（不要把桥接的零值帧算进去）。② 极速换声仅检出时整体封顶 63，不单独判强；MFCC 聚类不是说话人识别。③ `scoring.py` 顶层多声源 `for_ai` 在事件数 >1 时逐可疑片段立案（每条只带一个 `time_ranges`），这样 `evidence_clips.py` 才能给每个片段生成独立切片；`evidence_clips.py` 的 `_SCOPE_LABELS` 与 `_iter_evidence_lists` 已注册 `multivoice`。④ 改公式/阈值须同步 `tests/test_multivoice.py`（9 项）并重跑 12 个历史样本（11 个应保持 38 natural；`fa2c2f47281e` 为 63 weak 两段局部双声，累计 0.66 s）；**不得把双人合唱、和声、约德尔、口技等正常演唱写成 AI 实锤**，前端与报告必须保留边界说明，且本模块不改综合概率。

### v1.18 算力分离维护提醒

新增模块：`voice_trace_compute.py`（独立 CLI：`download/check/info/analyze/serve`）、`core/compute_config.py`（设置与掩码）、`core/compute_client.py`（远程客户端/结果改写）、`core/compute_node.py`（无界面节点 FastAPI）、`core/same_song_runner.py`（无界面同曲执行器）、`scripts/build_compute_kit.py`（套件打包）、`compute_kit/`（三个 `.bat` 与套件说明）、`tests/test_compute_node.py`（11 项）；完整 API 文档在 [`COMPUTE_NODE.md`](COMPUTE_NODE.md)。维护时注意：

- **不要改变本机模式的检测算法与阈值**：远程文件任务节点侧调用 `process_file`，同曲节点侧调用 `run_same_song_compare`（复制主软件 `_same_song_thread` 的截 `SAME_TRIM_SECONDS = MAX_COMPARE_SECONDS + 5`、Demucs 回退混音标弱旁证、`compare_takes` 逻辑）；若以后改主软件同曲流程，必须同步 `core/same_song_runner.py` 与 `tests/test_compute_node.py`/`tests/test_same_song.py`。
- **设置优先级**：环境变量 `VOICETRACE_COMPUTE_MODE/API_URL/API_KEY` > `data/compute_settings.json` > `local`；环境变量设置某字段即锁定该字段，界面/接口不可改；`public_settings()` 绝不返回 Key 明文；`update_settings` 远程模式必须 URL+Key；`normalize_api_url` 只允许 http/https，拒绝账号密码、query、fragment、非法端口，允许路径前缀。改校验时同步 `ComputeConfigTests`。
- **节点安全**：除 `/healthz` 外所有接口 `Depends(auth)`（Bearer）；不要开启 `/docs`、`/openapi.json` 或 CORS `*`；健康里的 `vision` 等状态不要泄露节点本机路径；任务 ID 正则 `[a-f0-9]{6,20}`；产物下载只允许 `SUPPORTED_ARTIFACTS` 三类；文件名经 `_safe_name/_safe_ext` 处理；上传超限 413、排队满 503、运行中删除 409、空文件/非法 conditions 400。`_vision_status` 已脱敏为 available/loaded/errors/device/models 布尔，勿改回直接返回 manager.status()。
- **单卡串行与清理**：GPU 执行由 `BoundedSemaphore(1)` 串行（默认排队上限 8，`VOICETRACE_COMPUTE_MAX_QUEUE=0` 不限）；数据目录 `VOICETRACE_COMPUTE_DATA_DIR` 默认 `data/compute_node`，`jobs/<id>/source.*` 保存上传、`result.json` 支持重启恢复；`VOICETRACE_COMPUTE_RETENTION_HOURS` 默认 24（0 关闭）。`DELETE` 运行/排队中返回 409。主软件取回成功后调用 `DELETE` 并写 `compute.outputs_deleted_on_node`（真实结果）。
- **主软件集成点**：`app.py` 的 `/api/compute/settings`、`/api/compute/test` 在 `PUBLIC_MODE` 下返回 403；`/api/compute/test` 只在测试 URL 与已保存 URL 完全一致且未填新 Key 时复用已保存 Key，且只返回脱敏摘要；`/api/health` 远程态返回 `device="remote_api"`、`compute_mode="remote"` 与 `compute.remote`（带 TTL 4.5 s 缓存，`_remote_probe_summary`），不阻塞健康检查；`_job_thread` 远程调用 `run_remote_file_job` 后仍需 `_ensure_playback`（本地生成 MP3）；`_same_song_thread` 远程取回结果后**必须**在本地 `_ensure_same_playback` A/B 并用本地 `probe_media` 覆盖 `result.files`，否则本地播放/媒体端点会失效；远程证据切片不需要节点传文件——主软件 `/api/jobs/{id}/evidence-clip` 本来就按需从本地原文件用 FFmpeg 生成，URL 由 `rewrite_remote_result` 改写成本地 job_id 即可。
- **实时麦克风**：远程模式 `WS /ws/mic` 接受后立即发送 `{"type":"error","message":"当前为远程算力模式：实时麦克风仍需本机算力，请上传文件检测，或在「算力设置」切回本机算力。"}` 并 `close(4009)`；前端 `openMic` 也会拦截。不要声称远程模式支持麦克风。
- **前端 `#/compute`**：`state.computeModeDraft` 保存当前选择的本机/远程草稿；`renderComputeSettings` 在 fetch 设置后 `await refreshHealth()` 再渲染（避免直接打开页面时误显示「尚未连接」）；`refreshHealth` 远程分支更新胶囊（远程算力 · 显卡 / 远程节点模型未就绪 / 远程算力未连接）后直接 return，不读本机 `h.models`；`procMeta` 初始文案与结果页耗时 KPI 均需有远程分支；`computeNodeStatusHtml` 远程读 `computeInfo().remote`。改 UI 后 `node --check static/app.js`，并实际打开 `#/compute` 验证远程/本机两种态。
- **算力套件打包**：`python scripts/build_compute_kit.py` 只依赖标准库，输出目录与 zip 名读取 `core/config.py` 的 `APP_VERSION`（当前 `dist/VoiceTrace-v1.41.0-compute-kit/`、`.zip` 与 `.sha256`（含 `core/mechanical_feel.py`、`core/accent_tone.py`、`core/breath_capacity.py`、`core/consonant_posture.py`、`core/mic_posture.py`、`core/high_jump_posture.py`、`core/stage_effort.py` 与 `core/same_song_mix.py`））；不得把 `models/`、`app.py`、`static/`、`data/` 打入套件；`scripts/setup_windows.ps1 -LauncherName "启动算力节点.bat"` 复用主安装脚本但不建主快捷方式；三个 `.bat` 在 `compute_kit/` 维护并确保 CRLF。普通用户手册在 `compute_kit/README.md` 与 `docs/COMPUTE_NODE.md`，改动 API/按钮名称时需同步。
- **v1.35 Windows 单文件安装器 / 启动器**：源码在 `scripts/setup_client.cs`（安装引擎 + CLI）、`setup_doctor.cs`（环境体检与校验）、`setup_client_ui.cs`（WinForms 向导/托盘通知/安装流程）、`client_launcher.cs`（已安装目录的启动器 + 托盘通知）；执行 `pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/build_setup_client.ps1` 用系统 `csc.exe`（.NET Framework 4.x）编译为 `dist\VoiceTrace-Setup.exe` 并写 `.sha256`（需 `System.Management`、`System.Windows.Forms`、`System.Drawing`、`System.IO.Compression*` 引用）。`--detect --report` 仅体检；`--auto-install --max-phase venv` 可快速验证安装前半段；完整流程依赖 `dist\VoiceTrace-OneClick-Setup.zip`。Web 端通知在 `static/app.js` 的 `pushNotification` / `initNotifications` / `refreshHealth`（服务断开横幅 `#serviceBanner`），改动时保持 `node --check static/app.js` 通过。
- **CI 依赖**：`tests/test_compute_node.py` 会 `import requests`、`fastapi` 并在后台线程启动 `uvicorn.Server`（本地无 `httpx`，不要改用 FastAPI `TestClient`）；`ci.yml` 与 `release.yml` 已补 `fastapi requests uvicorn python-multipart`，且 `compileall` 包含 `voice_trace_compute.py`；`release.yml` 额外执行 `scripts/build_compute_kit.py` 并把 compute-kit zip 与 `.sha256` 一并附加到 GitHub Release。
- **发布后**：`tests/test_compute_node.py` 的伪 runner 会在 stderr 打印一条预期失败堆栈（测试 `FAIL` 任务），不是测试失败；全套应为 **167 项通过**（v1.29 新增 `tests/test_interaction_record.py` 10 项与 `tests/test_benchmark.py` 6 项，不依赖 GPU；v1.28 新增 `tests/test_mechanical_feel.py` 9 项，torchcrepe 与回退 librosa.pyin 两条 F0 路径均应通过；v1.27 新增 `test_stage_effort.py` 5 项；v1.26 新增 `test_mic_posture.py` 5 项、`test_high_jump_posture.py` 3 项、`test_same_song_mix.py::TestAlignedVocalIdentity` 2 项，共 10 项；v1.25 新增 `tests/test_accent_tone.py` 8 项；v1.24 新增 `tests/test_breath_capacity.py` 11 项共 119 项；v1.19 新增 `test_member_annotations_keep_detail_and_precise_time_ranges`；v1.20 为纯前端页面，仍为 87 项；v1.21 新增 `tests/test_technique_state.py` 4 项与 `tests/test_speech_song.py` 4 项，共 95 项；v1.22 新增 `tests/test_same_song_mix.py` 5 项，共 100 项；v1.23 新增 `tests/test_consonant_posture.py` 8 项，共 108 项；v1.24 新增 `tests/test_breath_capacity.py` 11 项，共 119 项；v1.18 时为 86 项）。真机验证建议临时把 `data/compute_settings.json` 切到远程，验证后删除/恢复（仓库不含该文件），并停止 8765/8766 临时进程。

### v1.20 互动辨假页面维护提醒

纯前端页面，不涉及后端接口、模型权重与综合概率；所有内容在 `static/app.js` 的「互动辨假（v1.20 新增）」区块（位于技术原理页之前），样式在 `static/styles.css` 的「互动辨假（v1.20）」区块，入口为 `static/index.html` 主导航 `data-nav="interact"`：

- **路由**：`parseHash()` 把 `/interact` 解析为 `{name:'interact'}`；`route()` 调用 `setActiveNav('interact')` 与 `renderInteract()`；科普页底部 CTA 的 `去互动辨假` 链接到 `#/interact`。新增/改名页面时同步 `static/index.html`、注释与导航测试。
- **数据常量**（都在 `static/app.js`，改文案直接改常量，不要散落到字符串模板）：
  - `INTERACT_TIERS`：四档技术路线对照表（预录/虚拟歌姬、预生成+驱动、实时克隆/换声+驱动、端到端实时生成），每档含 `arch/can/tell/tests/misread`；**价格不等于架构，不点名品牌**。
  - `INTERACT_LAYERS`：6 层 × 共 20 项测试（`l0` 3 项、`l1` 3 项、`l2` 3 项、`l3` 4 项、`l4` 4 项、`l5` 3 项），每项含 `id/name/summary/say/watch/human/tell/misread/next`；`interactTid()` 把 `t01…` 显示为 `T01…`。
  - `INTERACT_DEEP`：6 个高频破绽专题（改词、改调、破音、战术性停顿、嘴型门控、遮挡/换麦）；`INTERACT_BRANCHES`：12 行「你看到的反应 / 更可能也可能是什么 / 下一步怎么做」。
  - **定位红线**：只把互动定位为「疑点线索 / 哪里值得取证」，不输出真人或假唱判决；必须保留「不能单独证明声音是 AI 合成」「预录真人原唱对口型也是假唱」「高配 AI 也可能通过互动」「不能作为公开指控、网暴或骚扰依据」等边界文案。不得写成「一项异常=AI」「全部通过=真人」。
- **记录器逻辑**（`bindInteract()` / `syncInteractSummary()` / `copyInteractRecordText()`）：
  - 20 个 `select[data-interact-state]` + `#interactNote` 备注，key 为 `localStorage` 的 `vt_interact_record_v1`（结构 `{states:{t01:'done'|'normal'|'unknown'|'abnormal',…}, note}`）；`readInteractRecord()` 读取时必须容错损坏 JSON 并过滤非法值，`writeInteractRecord()` 写入失败（隐私模式/配额）应静默降级不阻断页面。
  - l0 选项为 `未记录/已记录`，l1–l5 为 `未测/正常·像真人/待复核/发现异常`。
  - 收敛提示：`tested=0` → 未记录；`abnormal=0` → 未发现异常（<10 项提示补齐，≥10 项提示全部通过不证明真人）；仅 1 个非 l0 层异常 → 单层可能是链路/听错/紧张/设备/遮挡；跨 2 个独立层 → `mid`，提示补齐第 2–4 层对照；跨 ≥3 个独立层且涉及 `l2/l3/l4` → `high`（值得取证复核）；其他（如跨层但未涉及核心层）不升级。**tone 只有 low/mid/high 三档，不是分数或概率**。
  - 复制文本含逐层 20 项、异常项、备注与免责声明；`navigator.clipboard.writeText` 失败时降级到隐藏 textarea + `execCommand('copy')`；清空按钮同时清 DOM、localStorage 并重置提示。`#interactOpenAll` / `#interactCloseAll` 直接切换所有 `.interact-test` 的 `open`。
- **响应式与验收**：窄屏下 `#interact-layers` 的 `.section-head` 使用 `.interact-layers-head`（允许换行），按钮组 `.interact-section-actions` 不得固定 100% 宽度，否则窄屏会横向溢出；宽表放在 `.guide-table-scroll` 内横向滚动。改动后至少运行 `node --check static/app.js`，并用真实浏览器（至少一个 509×585 窄视口）检查：6 层/20 项/6 专题/12 行/4 规则/6 误读数量、`<details>` 单开/全部展开/收起、记录器 0/1/2/3 层状态切换、刷新后 localStorage 恢复、复制反馈、清空、`#/guide → #/interact → #/` 路由回归、`documentElement.scrollWidth === clientWidth`。
- **不新增 Python 测试（v1.20）**：本页为纯前端；全套当时仍为 87 项。若未来把互动记录接入后端任务/导出文件格式，再在 `tests/` 增加对应纯逻辑测试并同步 `TECHNICAL_REPORT.md` §5.23。

### v1.21 技巧—口颌状态与唱—说声学差异维护提醒

- **`core/technique_state.py`**（视频旁证，由 `core/av_sync.py` 在 `preparation` 后调用并写入 `metrics["technique_state"]`，同时作为 `av_sync.technique_state` 返回）：输入为 15 fps 对齐网格上的口颌/面部 blendshape、基频/响度/质心/浊音/噪声概率与 `noise_floor_db`；设计红线是「只用可见口颌/面部作代理、看不到喉部与声带、只作旁证、不改 AV 五分量与综合概率」。调整阈值时同步 `tests/test_technique_state.py`（合成自然/失配、近静止通道防噪声放大、高音吃力闸门）与 `TECHNICAL_REPORT.md` §5.24/§10；结果页 `techniqueBlock()` 在 `avBlock` 内 `${prepBlock}` 之后，事件行视频切片 scope 为 `technique_state`。
- **`core/speech_song.py`**（音频旁证，`core/pipeline.py` 的文件路径 multivoice 后与麦克风路径均调用）：0.5 s 块自动分候选唱段/说段，比较 `room_mismatch` 0.40 / `timbre_mismatch` 0.35 / `loudness_gap` 0.25（缺失自适应归一）。**防误报闸门不可删**：`room_s` 仅在组内存在足够低能量停顿帧时估计，`room_gate = room_s >= 54.0`，仅 `room_gate and families_high >= 2`（分项 `score ≥57`）允许 `weak/suspicious`，否则封顶（room_gate ≤55，无 room ≤54）；`metrics` 保留 `room_gate/flag_ok/raw_weighted_score`。改阈值同步 `tests/test_speech_song.py` 与 `TECHNICAL_REPORT.md` §5.24；结果页 `speechSongBlock()` 的每个 `regions[]` 行按视频/纯音频生成 `evidence-clip` 切片，scope 为 `speech_song`。
- **证据链与测试**：两项分别通过 `core/scoring.py` 的 `av` 分支（`technique_state`）与顶层 `speech_song` 分支接入 `for_ai/for_real/time_ranges/source_key`，并由 `core/evidence_clips.py` 的 `_SCOPE_LABELS` 与 `_iter_evidence_lists` 汇总切片；`app.py::_aux_block_html` 的 `tech_html/ss_html` 负责打印报告。全套 95 项通过（`test_technique_state.py` 4 + `test_speech_song.py` 4 为本版新增）。

### v1.22 同曲分轨拼合、逐窗人声切片与全站单播放维护提醒

- **`core/same_song_mix.py`**（只读现有同曲中间文件，不跑模型、不改分）：读取 `workdir/a|b/vocals_44k_mono.wav` 与 `trim.wav`（回退源文件），按 `result["metrics"]["offset_a"/"offset_b"]` 有效起点对齐；伴奏 = 原曲 − 人声；`_overlay_pair` 各自 RMS 归一再相加、`_difference_pair` 归一后相减（B 反相）；写出 `compare/{key}.mp3`（`SAME_MIX_TRACK_ORDER` = `mix_both, vocals_both, accomp_both, vocal_diff, a_vocals, b_vocals, a_accomp, b_accomp`（v1.22 初始 8 轨；v1.26 扩为 11 轨并前置对齐轨，见下文 v1.26 说明），`SAME_MIX_ARTIFACT_NAMES` 为对应 `{key}.mp3` 白名单）。`vocal_difference_stats()` 在最多 30 s 有效人声上降采样 16 kHz、±120 ms FFT 互相关，阈值 `0.975/0.90/0.72` → `near_identical/very_similar/similar/different`。**红线**：只作人工听审/波形级旁证，写入 `result["stem_audio"]`，不得并入同曲五维分数、复现一致度/判定或单文件综合概率；`duplicate_file`/单侧分离失败时只保留可用轨道并写清原因；改公式/阈值同步 `tests/test_same_song_mix.py` 与 `TECHNICAL_REPORT.md` §5.25/§10 第 18 条。
- **流水线与远程节点**：`app.py` 本机同曲线程在 `stems` 后、写 `result.json` 前调用 `build_same_song_mix(...)`（进度 `stage: stem_mix` 90/92%），新增 `GET /api/same-song/{id}/compare/{track}`；`core/same_song_runner.py` 节点侧在写结果前调用同一函数；`core/compute_node.py` 同曲产物白名单返回 `workdir/compare/` 中存在的 MP3 并新增 `GET /api/v1/compute/same-song/{id}/artifacts/{name}`（Bearer + 白名单）；`core/compute_client.py::download_same_artifact` 流式下载。主软件远程同曲线程从 `status_payload["artifact_names"]` 下载后把 `stem_audio.tracks[*].url` 改写为本地 `/api/same-song/{local_id}/compare/{key}`；没有可用节点分轨则本地调用 `build_same_song_mix` 降级。改节点产物名时同步 `SAME_MIX_ARTIFACT_NAMES`、`tests/test_compute_node.py` 与 `docs/COMPUTE_NODE.md`。
- **前端全站单播放协调器**：`static/app.js` 顶部（state 后）的 `vtExclusivePlayback()` / `vtAttachPlaybackCoordinator()`（`startApp()` 开头调用，`document` 捕获阶段监听 `play`）汇总页面 `audio/video` 与 `vtDetachedMedia`（时间轴 `new Audio(ctx.audioSrc)` 必须 `vtRegisterDetachedMedia`、离开页面 `vtUnregisterDetachedMedia`）；**只有两个同步组例外**：同曲 A/B 原曲或视频对 `data-vt-sync-group="same-ab"` 与 A/B 分轨对 `"same-track-ab"`，组内并发、两组之间及其它与所有媒体互斥；新增任何媒体播放器必须纳入协调器（`#demoAudio` 抢播时同时 `resetDemoButtons()` 与清 `state.demoAudioId`），否则会出现叠音。`openClipFloat` 原有的暂停所有媒体逻辑保留。
- **同曲新面板与切片**：`sameStemPanelHtml(r)` 渲染 `#sameStemSection`（`#sameMixAudio` + `.same-mix-chip`、人声一致性卡 `.same-ident.tone-*`、A/B 分轨标签 `.same-track-tab[data-side][data-kind]` + `#sameTrackA/B/#sameTrackPlayBoth/#sameTrackPauseBoth/#sameTrackBackBoth`）；窗口卡片 `.same-win` 必须带 `data-win-a/a-end/b/b-end`（`playVocalSlice()` 直接读卡片 dataset，漏写会从 0 秒起播被误判为切片失效）；`playVocalSlice()` 切到 `vocals`、等待 `loadedmetadata`、设 `currentTime` 为窗起点、同步 `play()`，`sliceGuardUntil`（600 ms）防止 `load()` 触发的 `pause` 事件误清状态，`timeupdate` 到窗末（`end − 0.03`）+ 定时器兜底自动停并更新 `.same-win.is-active`。改交互后按 `browser-operator` 用真实点击验证：原曲 A/B 成对、切拼合模式续播且暂停 A/B、分轨对照对与 A/B 对互斥、两个窗口人声切片定位与自动停止、单文件结果页悬浮窗/时间轴双向互斥。
### v1.23 辅音口型—声学失配维护提醒

- **`core/consonant_posture.py`**（视频旁证，由 `core/av_sync.py` 在 `technique_state` 后调用并写入 `metrics["consonant_posture"]`，同时作为 `av_sync.consonant_posture` 返回）：输入为 15 fps 网格（`t_grid/fps/gap/lipw/jawopen/bs_pucker/tissue_ratio/cavity_ratio`）与 100 Hz 音频（`t/db/voiced/flat/cent/onset/hf_ratio`，新增 `hf_ratio` 3–8 kHz 与 `low_ratio` 80–1200 Hz 由 `_extract_audio_features` 提供）及 `noise_floor_db/audio_source`。阈值集中在 `CONSONANT_POSTURE_THRESHOLDS`（`CONSONANT_POSTURE_VERSION = 1`），**改阈值/权重/门槛必须同步 `tests/test_consonant_posture.py`、`static/app.js` 技术原理页文案、`TECHNICAL_REPORT.md` §5.26 与结果页复制文本**。设计红线：只作旁证、不改 AV 五分量/综合概率；478 点无舌头关键点，舌音只是中性唇短时收窄的可见代理，文档不得写成能识别平翘舌/看见舌头；候选事件必须限制在持续演唱中（两侧 0.32 s 浊音 ≥45%、响度高于 `max(底噪+8, −42 dB)`），句尾闭口、换气、间奏不参与；强/弱疑点必须同时满足次数、时长、失配率与指数门槛（否则封顶 55/63.5），避免把单次偶发或后处理削弱误报成疑点。
- **评分与归一**：唇 0.40 / 齿 0.35 / 舌 0.25；每类 ≥2 次可评估才生成分量，可用类别重新归一到 1.00，仅单类可用时权重 1 并乘 0.85；每类 `raw = 50 + 40×clip((失配率−0.35)/0.55, −1, 1)`，`conf = min(1, N/6)`，`score = 50 + (raw−50)×conf`；相对局部基线收窄候选的阈值（0.74×/0.022/基线≥0.055/回弹 ±0.28 s）和展唇峰值 ±1 帧规则不可静默删除，否则真实视频可评估事件会降到 2–3 次而普遍「不适用」。
- **接入与展示**：`core/av_sync.py` 仅在 `available and applicable` 时写 `metrics["consonant_posture"]` 并追加「辅音口型—声学失配」metrics 卡（避免 `score is None` 格式化异常）；`core/scoring.py` 的 av 分支 `for_ai` 前 2 条 ×0.58×strength、`for_real` 前 1 条 ×0.38×strength，`source_key="consonant_posture"` 并带 `time_ranges`，limitations 追加边界；`core/evidence_clips.py` 的 `_SCOPE_LABELS` 与 `_iter_evidence_lists` 的 av 子块加入 `("consonant_posture", av.get("consonant_posture"))`；`static/app.js` 的 `consonantBlock` 插在 `${techniqueBlock}` 后、顶部 chip 与复制结论文本同步；`static/app.js` 科普页 `GUIDE_EYE_CUES` 新增「看 · 辅音体态」，技术原理页在 CALIBRATION V1.9 前新增 v1.23 面板；`app.py::_aux_block_html` 的 `cons_html` 输出辅助块与最多 16 条事件表（视频切片链接 `/api/jobs/{job_id}/evidence-clip?kind=video&start=..&end=..`，模板 `{cons_html}` 位于 `{tech_html}` 后）。
- **回归口径**：10 段历史真人视频缓存特征中 7 段适用（4–14 次事件，指数 30.4–41.5，均「较匹配/自然」，失配率 0–22%），3 段 2–3 次事件不适用；历史任务 `9f1a2b89314a` 完整 `analyze_av_sync` 约 7.7 s，5 次事件（唇 2 匹配 / 齿 1 失配 / 舌 2 匹配）→ natural 41.5。以上只是工程回归，不是准确率；目前没有确认 AI 阳性样本能验证强/弱门槛，文档与界面不得写「准确识别齿音」或「失配=AI」。
- **`core/breath_capacity.py`**（视频/音频旁证，由 `core/av_sync.py` 在 `consonant_posture` 后调用并写入 `metrics["breath_capacity"]`，同时作为 `av_sync.breath_capacity` 返回）：输入为 `A`（`t/db/voiced/midi/flat/cent/noise_floor_db` 等 100 Hz 特征）、`rows`（15 fps 人脸行，使用 `gap/bs_jaw`）与 `meta`，参数 `audio_source`、`duration_s`。阈值集中在 `BREATH_CAPACITY_THRESHOLDS`（`BREATH_CAPACITY_VERSION = 1`），**改阈值/权重/门槛必须同步 `tests/test_breath_capacity.py`、`static/app.js` 技术原理页文案、`TECHNICAL_REPORT.md` §5.27 与结果页复制文本**。设计红线：只作旁证、不改 AV 五分量/声画置信度/综合概率；仅在 `available and applicable` 时写入/展示；口周张开只是代理，文档不得写成肺活量或胸腹呼吸测量；片段开头超长段因无前文不归责；支撑比与常模只是保守旁证；无 AI 阳性样本前不得宣称准确率。
- **接入与展示（v1.24）**：`core/av_sync.py` 仅在 `available and applicable` 时写 `metrics["breath_capacity"]` 并追加「气口—长句长音」metrics 卡（`duration_s=analyze_s`，不可用/不适用返回 score=None，不能进入格式化）；`core/scoring.py` 的 av 分支 `for_ai` 前 3 条 ×0.64×strength、`for_real` 前 1 条 ×0.40×strength，`source_key="breath_capacity"` 并带 `time_ranges`，limitations 追加 v1.24 边界；`core/evidence_clips.py` 的 `_SCOPE_LABELS` 与 `_iter_evidence_lists` 的 av 子块加入 `("breath_capacity", av.get("breath_capacity"))`；`static/app.js` 的 `breathBlock` 插在 `${consonantBlock}` 后、顶部 chip 与复制结论文本同步；科普页 `GUIDE_EYE_CUES` 新增第 15 条「看 · 气口与超长音」，技术原理页在 v1.23 面板前新增 v1.24 面板；`app.py` 的 `breath_html` 输出辅助块与最多 16 条事件表（切片 kind 按视频/音频自动选择，模板 `{breath_html}` 位于 `{cons_html}` 后）。
- **回归口径（v1.24）**：16 个历史视频任务缓存按音频去重为 12 段唯一真人视频，最长连续演唱 2.57–7.11 s、最长同音单音 1.1–3.3 s，全部 `applicable=False`；历史任务 `24087f542c30` 重跑完整流水线 55.5 s，模块可用但不适用（最长连续 3.97 s），AV 分与综合概率不变；合成场景验证 25 s 连续同音 strong、14 s 短停顿 weak、充分深吸气 neutral 与正常短句不适用。以上只是工程回归，不是准确率；没有确认 AI 阳性样本前不得宣称准确率。

- **`core/accent_tone.py`（v1.25，音频/视频人声/实时麦克风旁证，由 `core/pipeline.py` 在 `speech_song` 后调用并写入顶层 `accent_tone`，实时麦克风 `quick_mic_result` 同步）**：输入 16 kHz 单声道音频、`content_type`、`source`（`vocals`/`mix`/`mic`）与 `source` 标识；阈值集中在 `ACCENT_TONE_THRESHOLDS`（`ACCENT_TONE_VERSION = 1`），**改阈值/权重/门槛必须同步 `tests/test_accent_tone.py`、`static/app.js` 技术原理页、`TECHNICAL_REPORT.md` §5.28、README 与结果页复制文本**。设计红线：不识别口音/方言/情绪/歌词；只作旁证，不改 AV 五分量、声画置信度、综合 AI 概率与同曲判定；仅在 `available and applicable` 时展示/计分；前 60 秒；无确认 AI 模仿口音/语气阳性样本前不得宣称准确率；低分不能反推真人。
  - **算法要点**：0.50 s 窗 / 0.25 s 步进；有效浊音窗要求窗内浊音 ≥50%、活跃 ≥60%、有效浊音帧 ≥15（活跃帧仅在 `p10(rms) < 0.20×rms92` 时启用 `db > p10+6 dB`，否则 `active=gate`，防止稳态/连续合成音全部失活）；至少 4 个有效窗、累计浊音 ≥2.0 s；F0 先做 150 ms 盒式平滑压 4–8 Hz 颤音。`P = 0.40×c01((f0_span_st−1.2)/4.0)+0.35×c01((db_span_db−2.5)/8.0)+0.25×c01((bright_span_oct−0.20)/0.90)`；有效共振峰对 ≥6 时 `A = 0.50×c01((spd_med−12)/55)+0.30×c01((fast_ratio−0.10)/0.65)+0.20×c01((onset_rate−0.6)/4.0)`，否则回退 `0.30×onset+0.20×c01(std(hf_ratio)/0.08)`；脱耦窗 `(P≥0.70)&(A≤0.35)` 且 P90 ≥0.55 才计；`dec_weak_s=0.8/dec_strong_s=2.0`，ratio 0.15/0.25/0.40；高动态窗 `db_span≥5.0`（≥3 个），`effort` 脱耦 `bright_span<0.12` 或 `<0.25 且 |ρ|<0.30`，`eff_weak_s=0.7/eff_strong_s=2.0`，ratio 0.18/0.30/0.45。分项各从 50 起（时长 +24/16/9/3、占比 +12/8/4、附加 +4/2，反证扣分，clamp 5–95）；`raw=0.60×S1+0.40×S2`（单层 ×0.85）；`conf=clip(0.66+0.18×min(1,n/24)+(0.10 if 共振峰比例≥0.50), 0.66, 0.92)`；`score=50+(raw−50)×conf`；强门槛 `raw≥64` 且（`dec_s≥2.0` 或 `eff_s≥2.0`），弱门槛 `raw≥56` 且（`dec_s≥0.8` 或 `eff_s≥0.7`），否则封顶 55/63.5；`score≤42.5` 且有反证为自然模式；事件按 0.25 s 合并最多 12 条。
  - **接入与展示（v1.25）**：`core/pipeline.py` 在 `speech_song` 后新增「4b-5 口音—语气拟态一致性」并写主结果 `base["accent_tone"]`，`quick_mic_result` 同步；`core/scoring.py` 新增 `for_ai[:2]` ×0.54×strength、`for_real[:1]` ×0.38×strength（`source_key="accent_tone"`，带 `time_ranges`）与 limitations；`core/evidence_clips.py` 新增 `_SCOPE_LABELS["accent_tone"]` 与顶层遍历；`static/app.js` 新增 `accentToneBlock` 插在 `${speechSongBlock}` 后、顶部 chip、复制结论、科普页第 16 条「看 · 口音与语气拟态」、技术原理页 v1.25 面板；`app.py` 新增 `accent_html` 辅助块与最多 12 条事件表（切片 kind 按视频/音频自动选择，模板 `{accent_html}` 位于 `{ss_html}` 后）。
- **回归口径（v1.25）**：21 段历史唯一人声缓存（`data/jobs/*/vocals_44k_mono.wav` 去重）全部 `natural`/`normal`（score 41.9–46.3，脱耦 0–0.25 s，effort 脱耦 0–0.5 s）；合成场景：表层韵律滤镜 73.2、仅响度包络 81.3 单层强、自然咬字 45.6、稳态长音/短音频不适用。以上只是工程回归，不是准确率；没有确认 AI 模仿口音/语气阳性样本前不得宣称准确率。单测新增 `tests/test_accent_tone.py` 8 项，全套 127 项。
- **`core/mic_posture.py`（v1.26，视频旁证，由 `core/av_sync.py` 在 `breath_capacity` 后调用并写入 `av["mic_posture"]`、`metrics["mic_posture"]`）**：阈值在 `MIC_POSTURE_THRESHOLDS`，人工清单在 `MANUAL_MIC_CUES`。不识别麦克风品牌/型号/类型；`hold_g=(rows.ok<0.5) | gap/iaper 缺失` 在活跃演唱帧占比 `hold_proxy_ratio`；`face_coverage<0.35` 或 `hold_proxy_ratio<0.18` 不适用并保留 metrics；近讲支持 `support=100×s_ratio×(0.65+0.35×s_floor)`，`s_ratio=clip(((10log10((low+0.01)/(hf+0.005)))+2)/14,0,1)`、`s_floor=clip(((db−底噪)−10)/16,0,1)`；`score_raw=50+(near_mismatch−50)×(0.55+0.45×occ_strength)`、conf 0.86/0.66、`score=50+(raw−50)×conf`；1 s 窗/0.5 s 步生成 `mic_posture_mismatch`（遮挡≥0.22 且支持≤38）与 `mic_posture_matched`（≥0.22 且支持≥58）；强门槛 score≥64 且失配累计≥0.8 s 或遮挡≥0.42，弱门槛≥56 且累计≥0.5 s 或遮挡≥0.18，natural≤42 且 3 段一致。接入：`scoring.py` ×0.58/×0.38 带 `time_ranges` 旁证不改分；`evidence_clips.py` `_SCOPE_LABELS["mic_posture"]` 并遍历；`static/app.js` `micBlock`/chip/复制结论、科普第 17 条、技术页 v1.26；`app.py` `mic_html` 事件表与人工清单。测试 `tests/test_mic_posture.py`（5 项：失配、自然、无遮挡、低人脸覆盖、短输入/结构）。
- **`core/high_jump_posture.py`（v1.26，视频旁证，由 `av_sync.py` 在 `mic_posture` 后调用并写入 `av["high_jump_posture"]`、`metrics["high_jump_posture"]`）**：阈值在 `HIGH_JUMP_POSTURE_THRESHOLDS`。15 fps `gap/iaper/jawOpen` 各稳健 z（原始波动低于底限不参与，全静止返回 0）合成开口度；100 Hz 音高找 0.28 s 内上跳 ≥3.5 半音（≥0.35 s 间隔）、1.2 s 内 ≥4 次音高切换且有声≥55% 的快走句，以及 4–8 Hz 调制 P80≥0.18 持续≥0.55 s 的调制段。高跳：起跳后 0.45 s 内峰值变化≥max(0.10σ,1.6×底限) 且半幅用时≤0.30 s；快字：窗内帧间运动中位≥max(0.055σ,1.6×底限)；微颤：去 0.33 s 趋势残差 std≥0.010σ。权重 0.55/0.20/0.25 归一，单分量 `50+45×clip((fail_rate−0.15)/0.55,−1,1)`，可评事件<3 不适用；`conf=clip(0.66+0.22×min(1,n/12),0.66,0.90)`（混音×0.90），`score=50+(raw−50)×conf`；强/弱门槛与封顶见 `TECHNICAL_REPORT.md` §5.29。接入：`scoring.py` ×0.60/×0.40、`evidence_clips.py` `_SCOPE_LABELS["high_jump_posture"]`、`static/app.js` `highJumpBlock`/chip/复制结论、科普第 18 条、技术页 v1.26；`app.py` `hj_html` 事件表。测试 `tests/test_high_jump_posture.py`（3 项：自然全过、平嘴失败 strong、无事件不适用）。真实视频 `data/jobs/24087f542c30/source.mp4` 回归可评 7 事件（高跳 1/3 失败、快字 0/2、微颤 0/2）→ normal 51.9；`mic_posture` 人脸覆盖 99.6%、遮挡代理 0 → 不适用。
- **同曲鉴定 v1.26（`core/same_song.py`、`core/same_song_mix.py`）**：上限 6 分钟；`align_and_compare_vocals` 用 10 fps 音级+MFCC `librosa.sequence.dtw(metric="cosine", backtrack=True)` 粗对齐 → 100 fps ±150 ms 斜率惩罚细对齐 → ±250 ms 残差修正，输出 `wave_corr/pitch_corr/pitch_resid_p90_cents/pitch_abs_median_cents/time_scale_ratio/aligned/residual_correction_ms`；`classify_vocal_identity` 新增音高轨迹 `contour_ultra/contour_strong` 分支，`IDENTITY_THRESHOLDS` 不变。11 轨 `SAME_MIX_TRACK_ORDER` 新增 `vocals_aligned_both`（默认主听）/`vocals_aligned_diff`/`b_vocals_aligned`。前端 `SAME_MIX_MAIN_KEYS` 默认对齐拼合、同轴切 A/B，identity 用新字段；`tests/test_same_song_mix.py` 更新旧字段并新增 `TestAlignedVocalIdentity`（相同、2% 加速同源、移调、不同旋律）。v1.26 全套 **137 项**单测通过（v1.26 新增 mic 5 + high_jump 3 + same-song 2 = 10 项，127+10）。
- **`core/mechanical_feel.py`（v1.28，音频旁证，由 `core/pipeline.py` 在 `accent_tone` 后调用并写入顶层 `mechanical_feel`，实时麦克风 `finalize_quick_from_array` 同步写入 `mic_mf`）**：阈值在 `MECHANICAL_FEEL_THRESHOLDS`（版本 `MECHANICAL_FEEL_VERSION=1`），导出 `analyze_mechanical_feel` / `mechanical_feel_unavailable`。只分析前 60 秒、16 kHz 单声道；有效浊音 ≥2.0 s 且 ≥30 帧才适用。三分量：① `vocoder_texture`（权重 0.40）——2–7 kHz 四阶 Butterworth 带通，10 ms 浊音帧、512 点窗按当前基频周期做分数延迟归一化自相关得逐帧 HF-HNR 中位；同步取 2–7 kHz 谱平坦度中位。`hnr_cue=clip((HNR−4.5)/(9.5−4.5),0,1)`，`flat_cue=clip((0.016−平坦度)/(0.016−0.008),0,1)`，`tex_cue=0.55×hnr_cue+0.45×flat_cue`，`comp1=clip(50+42×tex_cue,5,95)`；自然反向扣分 HNR≤4.5 dB 且平坦度≥0.018 扣 7、仅一项满足扣 3。帧级事件要求 (HNR≥6 dB 且平坦度≤0.016) 或 (HNR≥4.5 dB 且平坦度≤0.010)，且 `tex_cue≥0.25`。② `pitch_vibrato_rigidity`（0.34）——0.8 s 窗/0.4 s 步，浊音占比≥0.92、相邻 10 ms 帧最大跳变≤1.2 半音；先对 F0 做 7 帧（70 ms）滑动平均压低追踪抖动，线性去趋势后做 4–8 Hz 正弦拟合，得频带能量占比、纯度与深度。颤音窗=`band_ratio≥0.45 且 depth_st≥0.10 半音`，平直窗=`band_ratio<0.25`。固定 LFO 线索：颤音窗 ≥4，覆盖率 0.55→0.90 与纯度 0.72→0.82 各映射 0–1 后相乘；平直零微扰线索：平直窗 ≥3，残差中位 12→4 音分与残差≤12 音分窗占比 0.30→0.80 各映射 0–1 后相乘；`pitch_cue=max(vib_cue,flat_cue)`，`comp2=clip(50+42×pitch_cue,5,95)`；自然反向扣分：平直残差中位≥20 音分扣 5，或颤音纯度≤0.70 扣 3。事件 `synthetic_vibrato`（纯度 ≥0.78 合并）与 `flat_pitch_micro`（残差 ≤12 音分合并）各最多 8 条。③ `envelope_rigidity`（0.26）——100 ms（1600 采样）RMS 能量、10 ms 帧移；活跃门限 ≥max(0.001, 0.03×P92)，连续 ≥0.50 s 段两端各裁 0.12 s；dB 包络减 31 帧（≈0.31 s）居中滑动均值，残差稳健标准差 `ripple_db=1.4826×MAD`；`env_cue=clip((0.35−中位微起伏)/(0.35−0.10),0,1)`，`comp3=clip(50+42×env_cue,5,95)`；自然反向扣分 ≥0.80 dB 扣 7、≥0.50 dB 扣 4，微起伏≤0.15 dB 的持续段生成 `flat_envelope` 事件。融合：可用分量按剩余权重归一得 `raw`；`conf=clip(0.68+0.14×min(1,有效浊音秒/20)+0.08×min(1,可测长音窗数/20),0.68,0.90)`，仅单分量可用时 `conf×0.88`；`score=50+(raw−50)×conf`。强旁证：`raw≥64` 且（≥两分量≥62 或单分量≥84）、可疑秒数≥1.0 s、有效浊音≥3.0 s；弱疑点：`raw≥56` 且≥一分量≥62、可疑秒数≥0.6 s、有效浊音≥2.5 s；弱疑点封顶 63.5、非疑点封顶 55；自然模式需 `score≤48` 且反向自然证据成立（至少纹理或包络有自然反证；音高分量需有自然反证、不可用或分量分<62）；事件最多 16 条，按类型轮转保留（每类先取最长事件，避免同类型短窗挤占），再按时长/起点排序。接入：`scoring.py` `for_ai[:3]` ×0.58、`for_real[:2]` ×0.40，带 `time_ranges`、`source_key="mechanical_feel"` 与 v1.28 limitations；`evidence_clips.py` `_SCOPE_LABELS["mechanical_feel"]` 并遍历顶层 key；`app.py` `mechanical_html` 辅助块与最多 16 行事件表；`static/app.js` `mechanicalFeelBlock`/chip/复制结论、科普第 20 条、互动辨假提示、技术页 v1.28。测试 `tests/test_mechanical_feel.py` 9 项；合成机器人 83.2/84.2、自然 45.2；28 段真人分离人声全部 natural 44.3–45.2、events=0；真实视频 `24087f542c30` 回归 natural 44.5、events=0，综合概率 55.68% 与 AV 52.5% 不变；torchcrepe 与回退 librosa.pyin 两条 F0 路径下全套 **151 项**均通过（pyin 下合成自然样本 purity 0.735、音高分量 56.2、score 47.9 仍为 natural）。
- **`core/stage_effort.py`（v1.27，视频旁证，由 `core/av_sync.py` 在 `high_jump_posture` 后调用并写入 `av["stage_effort"]`、`metrics["stage_effort"]`）**：阈值在 `STAGE_EFFORT_THRESHOLDS`（版本 `STAGE_EFFORT_VERSION=1`），导出 `analyze_stage_effort` / `stage_effort_unavailable`。三分量：① `motion_breath_stability`（权重 0.45）——2.4 s 窗/0.8 s 步，有效演唱窗（活跃≥1.0 s 且≥40%、人脸覆盖≥60%）；动作 0–100 由 0.18 s 平滑 `cx,cy` 平移速度 P75（0.020→0.180 帧宽/s，42%）、相对窗中位 2D 半径 P90（0.010→0.090，28%）、`roll` P95−P5（0.030→0.220 rad，18%）、`log(face_w_px/中位)` P95−P5（0.015→0.120，12%）合成；稳定度剔除 ±0.30 s 活跃核心内 0.30 s 内音高跳 ≥1.0 半音的换音过渡后，音高/响度各减 0.90 s 居中滑动平均并取残差稳健 SD（MAD×1.4826），音高慢漂移 0.10→0.55 半音（55%）、响度 0.25→1.40 dB（45%）映射 1→0。可疑窗=动作≥56 且稳定度≥72；`sev=clip((M−0.45)/0.40,0,1)×clip((S−0.60)/0.35,0,1)`；`comp1=32+63×[0.60×clip((susp_ratio−0.10)/0.45,0,1)+0.40×max_sev]`，无可疑窗封顶 40；间隔 ≤0.6 s、最短 0.8 s 合并为 `motion_breath_mismatch`（带 suspicious/strong 与运动/稳定度/漂移读数）。② `high_demand_non_retraction`（0.30）——100 Hz 活跃浊音音高分布找高难段（P90−P10≥4 半音、门槛 max(P70, 中位+2.0 半音)、间隙≤0.12 s 合并、单段≥0.25 s、累计≥1.0 s）；高难窗=高难帧≥18%，常规窗≤5%；`comp2=50+45×clip((motion_hi−motion_base−0.05)/0.30,−1,1)`；`motion_hi<0.45` 封顶 45、`<0.55` 封顶 55；`motion_hi≥0.55 且 Δ≥0.05` 记不收敛，逐高音段生成 `high_demand_motion_nonretraction`。③ `high_note_facial_effort`（0.25）——常规基线为非高难持续演唱（≥1.0 s、高难段人脸/表情≥0.8 s）；逐通道稳健 z（相对基线中位，下限眼裂 max(0.10×|中位|,0.003)、表情 0.06–0.08，截断 ±3，0.12 s 平滑）：闭眼 = -z(eye)、eyeSquint、cheekSquint、browDown、browInner、jawOpen；通道可用门槛常规段 P90−P10 眼裂≥0.006、表情≥0.015；需眼裂可用且挤眼/面颊/皱眉至少 2 个可用，否则该分量不适用。`z_eye_effort=mean(闭眼,挤眼,面颊)`；有吃力参与=`z_eye_effort≥0.50 且[闭眼≥0.50 或(挤眼≥0.45 且面颊≥0.35)]`；只皱眉=皱眉≥0.55 且 z_eye_effort<0.25；平脸=max(z_eye_effort,皱眉,下颌)<0.25；只有嘴/眉动而眼周不参与=z_eye_effort<0.25（下颌已动）；其余参与偏弱。只皱眉/平脸/只有嘴张/眼周不参与计可疑；`comp3=50+30×clip((susp_ratio−0.45)/0.55,−1,1)`（20–80；可评估高难<0.8 s 封顶 55），生成 `high_note_effort_missing` / `high_note_brow_only`。融合：可用分量按权重归一，conf=1.0（分离人声）/0.78（混音），`score=50+(raw−50)×conf`；强疑点 `score≥66` 且（可疑窗累计≥1.6 s，或 comp1≥68 且 comp2≥64 / comp3≥68，或 strong 事件且 score≥68）；弱疑点 `score≥56.5` 且（累计≥0.8 s 或 comp2≥62 或 comp3≥62 或 strong 事件）；`score≤43` natural，其余封顶 54.5。接入：`scoring.py` `for_ai[:3]` ×0.58×strength、`for_real[:1]` ×0.38×strength 带 `time_ranges` 与 v1.27 limitations；`evidence_clips.py` `_SCOPE_LABELS["stage_effort"]` 并遍历 AV 子块；`static/app.js` `stageBlock`/chip/复制结论、科普第 19 条、技术页 v1.27；`app.py` `stage_html` 辅助块与最多 20 行事件表。测试 `tests/test_stage_effort.py`（5 项：大幅动作+稳定 strong、动作收敛气息自然、无人脸不适用、单音高分量①、blendshape 退化自动剔除分量③）。真实视频 `data/jobs/24087f542c30` 回归 `normal 48.3`（13 窗仅 1 窗弱可疑，高难段动作 0.529，`upper_channels_usable=1` 不评高音表情，未误报）；全套 **142 项**通过。

- **v1.29 报告/互动/评测模块（不改评分）**：`core/interaction_record.py` 只做规范化与重算（schema `voicetrace.interaction.v1`、`normalize_interaction_record` / `interaction_summary_text` / `render_interaction_markdown`，上限 100 项、备注 6000 字、上传 256 KB，不信任客户端 `summary`）；`app.py` `INTERACTION_RECORD_FILE`、`attach_interaction_record`、`_load_result_from_disk` 自动补挂、`_summarize_job` 的 `has_interaction_record/interaction_abnormal`、`/api/jobs` 可选 `interaction_record` 文件字段、打印报告 `_render_report_html` 附带章节。前端 `static/app.js`：`reportNavHtml`/`initResultInteractions` 滚动目录（监听存 `state._resultCleanup`，`cleanupResultCharts` 清理）、`buildEvidenceMapBlock`/`evGroupToneInfo` 疑点时间轴（`.ev-map-*` 样式在 `static/styles.css` 末尾）、互动 2.0 的 `vt_interact_record_v1` / `vt_interact_pending_attach_v1` 本地存储与 `buildInteractionCardHtml`。`scripts/benchmark.py` 可注入 analyzer（`run_samples`/`compute_metrics`），默认懒加载 `core.pipeline.process_file`；`benchmarks/README.md` 说明清单和指标；新增 `tests/test_interaction_record.py`（10 项）、`tests/test_benchmark.py`（6 项），全套 **167 项**。

## 5. 前端与 API 修改

- 前端是纯原生 JS/CSS/HTML，无打包步骤；修改 `static/app.js` 后执行 `node --check static/app.js`。
- 静态资源通过 `static/index.html` 的 `?v=1.41.0` 做缓存破坏；发版时同步更新版本号。
- API 字段尽量向后兼容；新增字段可加，不要无声删除旧字段（如 `score.consensus_calibration`、`explanations.formula`、`dual_view`）。
- 公开模式相关逻辑在 `app.py`（`VOICETRACE_PUBLIC=1`、访问口令 Cookie、IP 限流、队列、上传大小/时长限制、过期清理）；修改安全默认值需按 `SECURITY.md` 评估。

## 6. 测试与回归

```powershell
# 1) 静态与语法
.\.venv\Scripts\python.exe -m compileall -q app.py core scripts tests voice_trace_compute.py
node --check static\app.js

# 2) 无模型单元测试（CI 运行；当前 179 项（v1.31 含 test_tactical_flaw.py 6 项；v1.30 含 test_accompaniment.py 6 项；v1.29 含 test_interaction_record.py 10 项 + test_benchmark.py 6 项；v1.28 含 test_mechanical_feel.py 9 项及 stage_effort/mic_posture/high_jump_posture 等；早期子集列出如下）：test_calibration.py 7 + test_affect.py 7 + test_physiology.py 7 + test_oral_state.py 8 + test_preparation.py 9 + test_multivoice.py 9 + test_evidence_clips.py 11 + test_vision_beauty.py 6 + test_same_song.py 12 + test_compute_node.py 11 + test_technique_state.py 4 + test_speech_song.py 4 + test_same_song_mix.py 5 + test_consonant_posture.py 8 + test_breath_capacity.py 11，需 numpy/scipy/librosa/fastapi/requests/uvicorn/python-multipart）
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 3) 模型就绪检查与 smoke
.\.venv\Scripts\python.exe scripts\setup_models.py --check
.\.venv\Scripts\python.exe scripts\smoke_models.py

# 4) 单文件流水线冒烟（参数见脚本用法）
.\.venv\Scripts\python.exe scripts\run_pipeline_test.py --help
```

- **不要**把本地 `data/jobs` 的检测记录、视频、模型权重提交到仓库。
- 涉及评分的 PR 必须写明：改动前后同一批样本的结果、是否改变真唱样本、局限与被稀释/误报风险。
- 涉及 UI 的 PR 建议附截图（注意脱敏），并在本地浏览器验证结果页、技术页与打印报告。

## 7. 版本与发布流程

1. 更新 `core/config.py::APP_VERSION`（语义化版本，例如 `1.9.1`）。
2. 更新 `CHANGELOG.md`（新增 `[x.y.z] - 日期`）、`RELEASE_NOTES.md`、`CITATION.cff` 的 `version` / `date-released`、`README.md`/`README_EN.md` 中的当前版本与链接、`ROADMAP.md`、`TECHNICAL_REPORT.md`、`MODELS.md` 标题版本、`static/index.html` 的静态资源 `?v=`、`docker-compose.yml` 镜像 tag、`deploy/README.md` 中的 zip 文件名、`配置清单.md`、`开源与发布指南.md`、`快速上手.txt`。
3. 同步 `static/app.js` 技术页与 `TECHNICAL_REPORT.md` 公式/回归；若改模型或许可，更新 `MODELS.md`、`THIRD_PARTY_NOTICES.md`。
4. 跑通 CI（`ci.yml`）、本地单测与至少一真一假回归；如需便携版，运行 `scripts/build_portable.ps1 -Force`（会读取 `APP_VERSION`）。
5. 提交并打标签：

```powershell
git add -A
git commit -m "release: vX.Y.Z"
git tag -a vX.Y.Z -m "VoiceTrace vX.Y.Z"
git push origin main --tags
```

6. GitHub Actions `release.yml` 会在标签推送后运行测试并生成源码包 Release；也可本地 `git archive --format=zip --prefix=VoiceTrace-vX.Y.Z/ HEAD -o dist/VoiceTrace-vX.Y.Z-open-source.zip` 后手动上传。
7. 发布后按 `开源与发布指南.md` 的「发布后检查清单」自查。

## 8. 常见开发问题

| 现象 | 排查 |
| --- | --- |
| `ModuleNotFoundError: torch` / 依赖缺失 | 确认使用的是 `.venv` 内 Python，且安装了 `requirements.txt` |
| 模型文件缺失 | `python scripts/setup_models.py --check` 看缺哪些，再运行 `setup_models.py` |
| MediaPipe 报错 | 确认已 `pip install --target tools/mp_libs mediapipe==1.5.0`，且未与主环境 opencv 混装 |
| 显存不足 | 关闭占显存的程序；仅音频 8 GB 起，视频全功能 12 GB 起、16 GB 推荐（见 `配置清单.md`） |
| 端口占用 | 改 `VOICETRACE_PORT` 或 `--port`；`停止声鉴.bat` 结束 8765 监听进程 |
| 前端改了不生效 | 更新 `static/index.html` 的 `?v=` 或强制刷新（Ctrl+F5） |
| 单元测试导入失败 | 确认从仓库根目录运行，且已安装 `numpy` 与 CPU 版 `torch`（测试只导入 `core.scoring`/`core.config`） |

## 9. 许可提醒（提交前必读）

- 代码/文档以 MIT 贡献与分发；**不需要 CLA**，建议 `git commit -s` 做 DCO 签名。
- 不要提交权重、`data/`、`.cache/`、`.venv/`、`tools/ffmpeg/`、`tools/mp_libs/`。
- 新增模型前核对 `MODELS.md`；不要引入与 MIT 冲突的代码，不要把非商用权重打包进 Release。
- 对评分/阈值的修改必须保留「统计性取证、非司法鉴定」与局限说明，不夸大准确率。