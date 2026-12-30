# 声鉴 VoiceTrace v1.41.0 · 极速轻量版实时记录、真假表单与唱歌/说话标签

> 目标：在 v1.40.0「极速轻量版」实时码表基础上，满足普通用户「边检测边把有效声音录下来、自动分进真唱 / 假唱两张表单、点一下即可回听、随时开始或关闭、自动识别唱歌还是说话」的需求；同时尽量保持与完整版一致的检测口径，并在低配 CPU 电脑上尽量不卡顿。轻量版仍然不支持视频鉴定，页面和页脚明确提示可下载完整版测试。

## 1. 本版新增能力

| 能力 | 说明 |
| --- | --- |
| **实时边算边录** | 双旗舰每 1.5 秒复核一个 4.0375 秒窗口；只有被判定为「有效人声」的窗口才保存为 16-bit PCM / 16 kHz / 单声道 WAV（约 129 KB / 4 秒，约 32 KB/秒）；静音或有效人声不足的窗口不入表。 |
| **真唱 / 假唱两张表单** | 按完整版融合 AI 倾向 50% 分界：`p_ai < 50%` → 真唱表单；`p_ai ≥ 50%` → 假唱表单；30–50% 属完整版「证据不足」区间，仍保存在真唱表单并在行内提示「证据不足 / 需要人工复核」。 |
| **点一下收听切片** | 每行显示时间范围、自动识别的「唱歌 / 说话」标签、融合 AI 倾向与双模型分、`▶ 收听`、`下载`；底部播放条显示正在播放的表单、时间、类型和 AI 倾向，支持 `■ 停止播放`；同一时刻只允许一个切片播放。 |
| **随时开始 / 关闭检测** | 关闭时先停止采集，再等待当前复核完成，并把停止前尚未复核的新增声音补成一窗（≥0.75 s 才补；不足 4 秒且总时长 ≥1.2 秒时循环补齐并标注「补窗」）；返回本次录制时长与真唱 / 假唱 / 有效切片汇总。 |
| **自动识别唱歌 / 说话** | 新增 `core/lite_kind.py`，纯 numpy 约 5 ms/4 秒窗，不引入 librosa / scipy / 新模型；顶部「当前类型」徽标每 1.5 秒刷新，表单每一行与「最近复核窗口」同步显示标签。仅作展示提示，不参与 AI 倾向评分。 |
| **明确视频边界** | 顶部提示条与页脚均写明「轻量版不支持视频鉴定」，附 Gitee / GitHub 完整版下载链接；报告与页面注明轻量版不含人声分离、修音、画面与同曲鉴定。 |

## 2. 检测口径（不改模型权重、校准函数与阈值）

### 2.1 实时单窗与真假分组

- 实时窗口：`WIN_SAMPLES = 64600`（4.0375 s @ 16 kHz），调度步进 1.5 秒（相邻窗口有重叠）。
- 单窗评分：直接复用完整版 `/ws/mic` 相同口径：
  - AASIST4 校准概率 `p_a`，权重 0.72；
  - Spectra-AASIST3 校准概率 `p_s`，权重 0.28；
  - 融合对数几率：`logit = 0.72 * logit(p_a) + 0.28 * logit(p_s)`，`p_ai = sigmoid(logit) × 100`。
- 分组：`p_ai >= 50.0` → `fake`（假唱表单），否则 → `real`（真唱表单）。
- 档位沿用 `_verdict_for`：≥70 高度倾向 AI / 合成；≥50 可疑偏高；≥30 证据不足 / 需人工复核；<30 更倾向真实录音。

### 2.2 上传报告整段聚合修正

v1.40 的轻量版上传报告把逐窗融合概率做**算术平均**；本版改为与完整版 `_view_summary` 一致的**对数几率均值再过 sigmoid**：

\[
p_{\text{整段}} = \sigma\!\left(\frac{1}{N}\sum_{i=1}^{N}\operatorname{logit}\!\left(\operatorname{clip}(p_i, 10^{-4}, 1-10^{-4})\right)\right)
\]

这样低概率与高概率窗口不会被算术平均过度拉平，口径与完整版一致；不改变单窗模型、权重、校准函数或任何阈值。原 v1.40 测试中的固定 88.0% 样例仍为 88.0%。

### 2.3 唱歌 / 说话轻量识别（仅展示）

- 输入：最近 ≤4 秒 16 kHz 单声道（尾窗不足 4 秒时用现有片段）。
- 帧设置：40 ms 帧 / 20 ms 步进 / 1024 点 FFT；浊音判定自相关峰 ≥0.48，音高范围 65–800 Hz。
- 五项特征与权重（`score` 0–100，≥50 判唱歌）：

| 特征 | 权重 | 直觉 |
| --- | --- | --- |
| `voiced_ratio` 浊音帧占比 | 1.15 | 唱歌持续发声比例更高 |
| `envelope_mod` 包络起伏（音节/换气） | 0.95 | 说话音节起落更密，持续长音包络更平滑 |
| `sustained_run` 最长连续浊音时长 | 0.75 | 唱歌长音/乐句更长 |
| `onset_rate` 起音速率 | 0.75 | 说话音节切换更频繁，起音更密 |
| `long_voiced_share` 长浊音占比（≥0.5 s） | 0.45 | 唱歌长音更多 |

- 输出 `kind`：`singing`（唱歌）/ `speech`（说话）/ `unknown`（未检测到有效人声），并附 `confidence`、`score`、`features` 与原因说明。
- **边界**：说唱、念白、戏腔、耳语、伴奏过响、多人对话等会降低准确度；该标签只用于展示，不进入 `p_ai` 或任何判决。

## 3. 实时录制、会话与切片接口

### 3.1 WebSocket 协议增量（`WS /ws/mic`）

| 消息 | 变化 |
| --- | --- |
| `mic_ready` | 新增 `session_id`（12 位十六进制）、`fake_threshold_pct=50.0`、`max_seconds=900`、`model_hop_seconds=1.5`。 |
| `mic_kind` | **新增**：约每 1.5 秒一次 `{type, t, active, kind, label, confidence, score}`，用于刷新「当前类型」徽标。 |
| `mic_window` | 新增 `session_id`、`partial`（是否补窗）、`kind`（公开字段）与 `record`；`record` 非空表示已保存切片：`id, session_id, group(real/fake), kind, kind_label, kind_confidence, kind_score, url, start, end, window_end, duration_s, partial, p_ai, models, verdict_key, verdict_label, recorded_at`。 |
| `mic_error` | 15 分钟上限时带 `limit:true` 并自动收尾，随后发 `mic_stopped(reason=limit)`。 |
| `mic_stopped` | 停止后发 `{reason:"user"|"limit", session_id, summary:{duration_s, real, fake, total, ignored}, counts:{real, fake, total}}`，随后服务端关闭连接。 |
| 客户端 `{"type":"stop"}` | 触发 `finish_session("user")`：等当前模型任务（最多 45 s），按需补尾窗，发 `mic_stopped` 后断开。 |
| 客户端 `{"type":"reset"}` | 取消当前任务并生成新 `session_id` 与目录，清空计数，回 `mic_reset`。 |

### 3.2 切片存储与访问

- 目录：`DATA_DIR/lite_live/<session_id>/w_<idx>.wav`（16-bit PCM / 16 kHz / 单声道）。
- HTTP：`GET /api/lite/live/{session_id}/clips/{filename}`；仅接受 12 位十六进制 `session_id` 与 `w_0000.wav` 命名的文件，响应 `audio/wav`、`Cache-Control: no-store`。
- 清理：启动与每次新建会话时清理超过 72 小时或最近 30 次之外的旧会话目录，只动 `lite_live` 下自己生成的目录。
- 前端下载名：`真唱_00m00s-00m04s_<session>_<idx>.wav` / `假唱_...`。

## 4. 降低门槛与减少卡顿

- **启动预加载**：FastAPI startup 后台线程预加载 AASIST4 + Spectra，首次实时复核无需等待模型冷加载（模型加载仍受 `MODEL_LOCK` 串行保护）。
- **CPU 线程限制**：`_tune_cpu_runtime()` 在 CPU 模式下将 PyTorch 线程设为：≤2 核 → 1 线程；其余 → `min(4, 核数-1)`，给浏览器/界面留出核心。
- **界面绘制**：`setupCanvas` 在 canvas CSS 尺寸未变时不再重置 `width/height`，避免每帧重建缓冲区；每张表单只保留最近 400 行 DOM；状态徽标更新不触发布局重排。
- **推理串行**：文件任务与实时复核共享 `MODEL_LOCK`，避免 CPU/显存峰值叠加；实时复核忙时跳过该次调度，不影响快速码表。
- **依赖不变**：仍只需 `requirements-lite.txt`（无 librosa/scipy/新模型），下载量与磁盘门槛保持 v1.40 水平（约 4.2 GB 下载，磁盘至少 8 GB）。

## 5. 界面与交互

- 顶部操作区：「开始检测」/「关闭检测」可随时切换；旁边显示「当前类型」徽标（唱歌 / 说话 / 等待人声 / 识别中）与计时。
- 主表盘下方新增「实时录制 · 真唱 / 假唱表单」：
  - 左列「真唱表单」（AI 倾向 <50%，更倾向真实 / 证据不足），右列「假唱表单」（AI 倾向 ≥50%，更倾向 AI / 可疑）；
  - 列：时间、类型、AI 倾向、试听（`▶ 收听` + `下载`）；
  - 行悬停提示包含自动识别置信度、AASIST4 / Spectra 分与完整版档位；
  - 「清空表单」只清空页面列表并停止当前切片播放，不停止正在进行的检测；
  - 底部播放条：当前播放对象、`■ 停止播放`；
  - 980 px 以下两列自动堆叠，打印时隐藏表单。
- 「最近复核窗口」每条新增「唱歌 / 说话」小标签；「最近窗口：双旗舰融合 AI 倾向 xx%（档位） · 自动识别：唱歌/说话」。
- 页面顶部 `.scope-note` 与页脚均提示「轻量版不支持视频鉴定」并给完整版 Gitee / GitHub 链接。
- 提示文案：停止后状态栏显示「已关闭检测（本次录制 X 秒）：真唱表单 A 段 / 假唱表单 B 段。点击表单里的「收听」即可回放切片。」；有效人声不足时提示「有效人声不足，未生成切片」。

## 6. 测试与验证记录（2026-12-30）

### 6.1 单元测试（`tests/test_lite_app.py`）

- `python -m unittest tests.test_lite_app -v` → **12 项全部通过**：
  - 原有 8 项（窗口起点、档位、快速曲线、融合报告、健康检查、文件名清理等）；
  - 新增 `test_live_record_group_uses_50pct_boundary`：49.99 → real，50.0 → fake；
  - 新增 `test_write_wav_pcm16_roundtrip`：16-bit 单声道 WAV 头与样点、削波保护；
  - 新增 `test_kind_classifier_silence_speech_singing`：静音 unknown、脉冲谐波→说话、平滑长音→唱歌；
  - 新增 `test_analysis_result_uses_logit_mean_aggregation`：[90,10,10,10,10] → 17.23%（算术平均 26.0%，证明已改对数几率均值）。
- 全部单测：`python -m unittest discover -s tests` → **237 项全部通过**（v1.40 为 233 项，本轮净增 4 项）；`node --check static/lite.js` 通过；`py_compile lite_app.py core/lite_kind.py` 通过。

### 6.2 真实 WebSocket 实测（GPU 端，端口 8791）

| 用例 | 结果 |
| --- | --- |
| 真实歌曲 `test_song_mono.wav` 10 s 实时播放 | `mic_kind` 6 次（1.5 s 起即判 `.singing`），`mic_window` 5 窗全部 `record` 入 `real`，每段 4.04 s / 129,244 B WAV，挂 `stop` 后等尾窗并返回 `mic_stopped(user)`：real=5 / fake=0 / total=5；HTTP 切片可下载、非法路径 404。 |
| AI 中文说话 `data/demos/ai_xiaoxiao.mp3` 10.01 s | `mic_kind` 6 次 `.speech/说话`；3 窗全部入 `fake`（99.0–99.4%），`mic_stopped`：real=0 / fake=3 / total=3。 |
| 2.6 s 真人说话 `short_real.wav`，开始后立即停止 | 停止收尾把 2.6 s 有效人声循环补齐成 4.04 s 评分窗，切片仅保存真实 2.6 s（83,244 B），`partial:true`，入 `real` 1 段。 |
| 3.0 s 纯静音 `silence3.wav` | 复核窗 kind=未检测到有效人声，不保存切片；`mic_stopped`：total=0，ignored=1。 |

### 6.3 浏览器端验收（Chrome 内置浏览器，967×897）

- 唱歌样本（`test_song_mono` 切片循环驱动虚拟麦克风）：点击「开始检测」→ 顶部徽标 1.5 秒显示「当前类型：说话」（开头片段低置信），5 秒后稳定为「唱歌」；40.1 秒后关闭：真唱表单 24 条、假唱 0 条，逐行标注「唱歌」，AI 倾向 26.7–38.4%；`▶ 收听` 弹出播放条「正在播放：真唱表单 · 00:30–00:34 · 唱歌（AI 倾向 29.9%）」；`■ 停止播放` 后播放条隐藏、播放高亮清零；关闭检测后状态栏汇总正确、按钮恢复可再次开始，已录切片全部保留。
- AI 中文说话样本：11.7 秒后关闭：假唱表单 6 条、真唱 0 条，逐行标注「说话」，AI 倾向 99.0–99.3%，顶部「当前类型：说话」；关闭后汇总正确。
- 页面：976/1280 宽度布局正常，两列表单、标签、播放条、顶部与页脚视频边界提示均正常渲染；无 JS 报错。
- 验收中修掉：`window.confirm` 清空确认框在部分自动化环境会阻塞页面，改为直接清空；最终复测点击「清空下方真唱和假唱表单」后，假唱表单由 3 条立即变为 0 条、`表单切片` 计数归 0 并出现空状态行，不弹确认框、不中断检测流程。

## 7. 边界与未改动项

- **不改已有模型权重、校准函数、阈值、AV 五分量、综合 AI 概率与同曲判定**；完整版 `app.py` 与本轮轻量版共享模型定义但未改其代码。
- 实时单窗只保存最近 4.04 秒窗口，不是逐字切分；相邻窗口存在 1.5 秒步进重叠，因此同一段声音可能连续出现在多条切片中，这是实时滑窗的固有特性。
- 「真唱表单」是 `p_ai < 50%` 的快速分栏，不表示司法/平台意义上的「已证实真人」；30–50% 为证据不足区间，已提示人工复核。
- 唱歌/说话为启发式展示提示；说唱、念白、戏腔、耳语、伴奏过响、多人对话可能误判。
- 短于 1.2 秒的录音在停止时不补窗，不保存切片；15 分钟上限自动收尾。
- 轻量版仍不支持视频鉴定；完整版下载入口在页面顶部与页脚。

## 8. 版本与交付

- 版本号：`1.41.0`（`VERSION`、`core/config.py`、`CITATION.cff`、静态资源 `?v=1.41.0`、启动器/安装脚本兜底）。
- 打包：`VoiceTrace-OneClick-Setup.zip` 已包含 `core/lite_kind.py`（整个 `core/` 目录打包）；`setup_client.cs` 的 `profile=lite` 最终自检新增核对 `core\lite_kind.py`。
- 发布：GitHub Actions 由 tag `v1.41.0` 触发，自动跑全部单测、构建源码包 / 算力套件 / 一键整合包 / 引导资源包 / Setup.exe 并创建 Release；Gitee 同步发布 `VoiceTrace-Setup.exe`、`compute-kit`、`open-source` 附件并填写说明。