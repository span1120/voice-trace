# 声鉴 VoiceTrace v1.36.0 升级方案：实时听诊支持跳线 / 虚拟声卡 + 录音保存与可视化剪辑另存为

- 版本：v1.36.0（2026-12-29）
- 定位：把 v1.34 在「录音鉴定」里已经验证过的设备选择、虚拟通道与保真采集能力，完整复用到「实时声纹听诊」；同时为「实时检测」和「录音鉴定」两条采集路径补齐 **保存录音 WAV、可视化波形剪辑 / 裁剪另存为 WAV、裁剪片段一键载入检测台** 的完整闭环。
- 兼容边界：不修改任何模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定；既有「清唱 ≠ 真唱」「战术性破绽 ≠ 真唱」「廉价 AI 机械感」等边界口径保持不变。

## 1. 背景与要解决的问题

1. **实时听诊只能使用系统默认麦克风**：用户可能已经把直播声卡、调音台、AI 翻唱软件或播放器输出路由到 VB-CABLE / VoiceMeeter / OBS / 立体声混音等「跳线 / 虚拟通道」，旧版实时听诊无法选择输入设备，也无法关闭浏览器自带的降噪 / 回声消除 / 自动增益，导致虚拟通道声音被二次处理。
2. **采集完成后只有用来打分的音频**：实时听诊的实时结果是内存中的滑窗分数，用户想保留本次检测的原始录音、或只截取最有价值的 10–30 秒另存为证据文件时没有入口；录音鉴定的录音虽然已编码为 WAV，但同样没有「保存」和「裁剪」入口。
3. **录音剪辑缺少统一编辑器**：需要直观看到波形、拖动起止点、试听选区、另存为新 WAV，并且**不能破坏原始录音和已有检测报告**；裁剪后既能下载文件，也希望能直接载入检测台复用已有取证流程。
4. **采集链路细节**：浏览器在等待麦克风授权期间用户可能关闭弹窗，授权完成后不能继续在后台偷偷采集；WAV 剪辑如果经过浏览器默认音频上下文，可能被静默重采样到 44.1 kHz，应尽量保持原录音采样率。

## 2. 实时听诊：实体麦克风 / 虚拟声卡 / 跳线通道

### 2.1 输入设备列表（`#micModal`）

- 新增「音频输入设备 / 虚拟通道（支持跳线实时检测）」下拉、`刷新设备` 按钮、设备提示与 RMS 电平条。
- 复用 v1.34 的 `refreshAudioDeviceSelect()` 设备枚举与去重逻辑，过滤 `audioinput`；本地持久化上次选择（`vt_mic_device_v1`），监听 `navigator.mediaDevices.devicechange` 在设备插拔时自动刷新。
- 自动识别并标注「虚拟通道 / 跳线」：`stereo mix`、`立体声混音`、`what u hear`、`loopback`、`virtual`、`cable`、`voicemeeter`、`OBS`、`blackhole`、`soundflower`、`跳线`、`虚拟`、`内录`、`混音` 等常见标签；发现虚拟设备时提示优先选择对应通道进行实时听诊。
- 「保真原声模式」复选框默认开启（`micRawMode`）：开启时向 `getUserMedia` 传入 `echoCancellation:false / noiseSuppression:false / autoGainControl:false`，适合检测电脑内部播放、直播或 AI 翻唱软件输出；关闭时使用浏览器默认处理。
- 设备约束优先使用 `deviceId:{exact}`；若设备失效则自动回退到默认输入设备，并通过可操作中文错误提示用户刷新设备或检查权限。

### 2.2 实时推理与本地原始 PCM 并行

- 保持原有 `/ws/mic` 实时推理协议不变：Web Audio 以 48 kHz（回退设备/浏览器默认采样率）采集，按需重采样为 16 kHz Float32 帧发送给后端，每 2 秒滑动 4 秒窗口给出实时分数与完整报告。
- 新增本地原始 PCM 缓存：在 `ScriptProcessor` 回调中同步复制采集块（采样率 `m.sampleRate`，单声道）到 `m.chunks`，累计采样数用于计时与 WAV 编码；同时计算 RMS 驱动 `#micLevelBar` 电平条。
- 停止采集（`stopMic`）时：
  1. 断开处理器与媒体轨道、关闭 AudioContext、发送 `{"type":"stop"}` 触发后端完整报告；
  2. 用 `encodeWav16()` 将本地 PCM 编码为 16-bit PCM 单声道 WAV，命名为 `声鉴实时录音_<YYYYMMDD_HHMMSS>.wav`；
  3. 立即在弹窗内显示「保存录音 WAV」「剪辑 / 裁剪另存为」按钮；报告生成后跳转结果页，并在结果页保留「本次实时录音文件」面板。
- 本地 WAV 生成失败不阻断报告生成；实时通道异常时如果已采集到本地录音，仍提示用户保存或剪辑。
- **竞态保护**：`startMic()` 与 `startRecorder()` 在 `await getUserMedia` 返回后检查弹窗/会话是否已关闭；若用户已关闭弹窗则立即停止媒体轨道并返回，避免授权挂起结束后在隐藏状态继续录音。

### 2.3 后端实时录音下载接口（`app.py`）

```http
GET /api/jobs/{job_id}/recording.wav
GET /api/jobs/{job_id}/recording.wav?download=1
```

- 仅对 `result.content.live == true` 的实时任务返回任务目录下的 `source.wav`；非实时任务返回 404「该任务没有实时录音文件」；文件不存在返回 404；非法 `job_id` 返回 400。
- `download=1` 时使用 `FileResponse(..., filename="VoiceTrace-live-recording.wav")` 返回附件头，否则内联返回 `audio/wav`。
- 同一会话内前端优先使用本地采集的 48 kHz 完整 WAV；刷新页面或从历史记录重新打开结果时，回退到服务器保存的 16 kHz 单声道 `source.wav`（实时推理用的原始音轨），保证任何时候都能取回录音。

## 3. 录音鉴定的保存与裁剪入口

- `stopRecorder()` 生成录音 `File` 时标记 `_vtIsRecording = true`；首页已载入录音的卡片新增两个按钮：
  - **保存录音 WAV**：下载现场录制的原始 WAV；
  - **剪辑 / 裁剪另存为**：打开统一录音剪辑器。
- 首页 dropzone 的点击处理改为忽略按钮点击，避免点击工具按钮误触发文件选择；上传普通非录音文件不显示这两个按钮。
- 裁剪并载入检测台后，首页载入新的 WAV 文件并标记来源说明（`由「原名」裁剪 · 时长`），用户仍按原流程选择内容类型后点击「开始取证分析」。

## 4. 可视化录音剪辑器（`#audioEditModal`）

### 4.1 功能

- **文件信息**：名称、来源标签、时长、采样率、声道数、文件大小。
- **波形与选区**：Canvas 绘制归一化峰值波形（1600 桶）；绿色选区覆盖高亮；左右手柄可拖动，支持范围滑块与精确到 0.1 秒的数字输入；最短选区 0.1 秒；自动限制起点/终点不越界、不交叉。
- **试听选区**：从起点播放到终点自动暂停；也可使用原生 `<audio controls>` 自由播放并显示播放指针。
- **保存完整录音**：直接下载原始完整 WAV，不重新编码、不修改原文件。
- **裁剪另存为 WAV**：按选区从解码后的 PCM 中截取样本，重新编码 16-bit PCM WAV 并下载；默认文件名 `<原名>_裁剪_<起点>s-<终点>s.wav`，支持用户改名与非法字符清理。
- **裁剪并载入检测台**：生成裁剪 WAV 的 `File` 并自动回到首页载入检测台，显示裁剪徽标与本地试听。
- **采样率保持**：读取 WAV 文件头（RIFF/WAVE 的 fmt 采样率），用 `new AudioContext({ sampleRate: targetSr })` 解码，避免默认上下文把 16 kHz 实时录音或 48 kHz 现场录音静默重采样为 44.1 kHz；非 WAV 或无法创建对应上下文时回退默认上下文。
- 打开剪辑器不会改动原录音、原文件对象或已有检测报告；关闭时释放 Object URL、暂停并清空播放器、取消动画帧。

### 4.2 两个入口复用同一编辑器

- 实时检测弹窗（采集结束后）→「剪辑 / 裁剪另存为」→ 传入本地 48 kHz WAV Blob；
- 实时检测结果页「本次实时录音文件」→「剪辑 / 裁剪另存为」→ 同会话优先本地 WAV，否则请求 `/api/jobs/{id}/recording.wav`；
- 录音鉴定载入首页 →「剪辑 / 裁剪另存为」→ 传入现场录音文件。

## 5. 界面与文案

- 实时弹窗标题改为「麦克风 / 虚拟声卡实时听诊」，说明支持实体麦克风、立体声混音、VB-CABLE / VoiceMeeter / OBS 等虚拟通道与跳线，并说明本次录音可保存 WAV 或剪辑另存为。
- 首页实时听诊侧卡文案补充虚拟通道 / 跳线与录音保存、裁剪说明。
- 新增录音剪辑弹层样式（`.ae-card`、波形框、选区手柄、播放指针、时间/滑块行、文件名与按钮组、`mic-device-row`、`mic-options-row`、`mic-level`、`mic-file-actions`、`drop-rec-tools`、`live-rec-file-panel`），并适配 560px 窄屏。
- 静态资源查询串升级 `?v=1.36.0`。

## 6. 测试与验收

### 6.1 自动化测试

- 新增 `tests/test_live_recording_api.py` 4 项：实时任务附件下载头、内联返回、非实时任务 404、缺文件/非法 job_id 400。
- 全量回归：`python -m unittest discover -s tests` 共 **215 项通过**（原 211 项 + 新增 4 项）；`node --check static/app.js`、`python -m compileall -q app.py core` 通过。
- 浏览器与接口实测：
  - 模拟 WebSocket 发送 6.5 s 16 kHz Float32 双正弦波到 `/ws/mic`，收到 `mic_result`，`content.live=true`，`GET /api/jobs/{job_id}/recording.wav?download=1` 返回 200、`audio/wav`、208,044 字节、`attachment; filename="VoiceTrace-live-recording.wav"`。
  - 首页用模拟 3 s 48 kHz WAV 载入并标记为现场录音：出现保存/剪辑按钮；打开编辑器改起止点后选区与文件名同步；裁剪并载入检测台后首页显示新文件与裁剪来源。
  - 实时结果页通过结果页按钮打开剪辑器：读取服务器实时录音，meta 显示 6.5 s / 16000 Hz / 单声道 / 203.2 KB；裁剪片段 RIFF 头采样率保持 16000 Hz、单声道（`audioBufferToTrimmedWav` 直接校验），确认采样率补丁生效。
  - 在浏览器中模拟三种输入设备（Realtek 麦克风、VB-Audio Virtual Cable、立体声混音）枚举结果：下拉正确标注「虚拟通道/跳线」，提示发现虚拟通道；`requestAudioInputStream('cable1', true)` 请求约束为 `channelCount:1`、`echoCancellation:false`、`noiseSuppression:false`、`autoGainControl:false`、`deviceId:{exact:'cable1'}`，非保真模式下使用浏览器默认处理。
  - 已定位并确认结果页按钮绑定依赖 `requestAnimationFrame` 中的 `initResultInteractions`（后台标签页 rAF 暂停会延迟绑定），前台正常；手动初始化后点击按钮可打开剪辑器，无脚本错误。

### 6.2 边界

- 实时听诊仍使用本机算力（`/ws/mic` 不支持远程算力）；录音鉴定产生的 WAV 整文件上传，远程算力仍可用。
- 实时任务服务器端 `source.wav` 是为推理保存的 16 kHz 单声道录音；前端同会话本地 WAV 为采集时 48 kHz 单声道，刷新页面后回退服务器版本。采样率取决于输入设备/浏览器 AudioContext。
- 虚拟通道名称依赖声卡驱动与 Windows 声音设置；浏览器只能看到系统暴露的音频输入设备。内置浏览器无音频输入设备时无法完成真实麦克风声学端到端录制，已通过模拟枚举/约束与 WebSocket 实时任务验证；真实设备建议在 Edge / Chrome 的 localhost 或 HTTPS 页面使用。
- 录音剪辑器支持浏览器可解码的音频格式（WAV / MP3 / M4A 等）；输出统一为 16-bit PCM WAV。实时听诊弹窗在采集中直接关闭会释放资源且不保留该段未完成的本地录音（需先点击「停止并生成完整报告」才会编码保存）。
- 不修改任何模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定；清唱不等于真唱、战术性破绽不等于真唱等边界不变。

## 7. 发行产物（2026-12-29 本机构建）

- `dist\VoiceTrace-Setup.exe`：257,536 字节（251.5 KB），SHA-256 `7e67a49c1ea6d4c7675c3a07d2ab73c1968afdac0ff4e6eb442f3938af5232a7`；`--detect` 冒烟输出 `version=1.36.0`。
- `dist\VoiceTrace-OneClick-Setup.zip`：约 75.7 MB（由 `scripts/build_oneclick_package.py` 生成，含本版源码、文档、`VERSION=1.36.0` 与小模型）。
- `dist\VoiceTrace-Bootstrap-Assets.zip`：沿用 v1.35 引导资源（SOFIA 4 文件 + MediaPipe 模型，未改动），SHA-256 `e18963e9125532fab105ddc84393b1a1a86fe4762e748a2f4f4fd95c0c531981`。
- `dist\VoiceTrace-v1.36.0-compute-kit.zip`：由 `scripts/build_compute_kit.py` 生成（纯标准库打包，不含模型与主界面）。
- `dist\声鉴VoiceTrace-v1.4.1-便携版\`：已同步源码与 1.36.0 启动器；便携版运行时在 8776 端口实测 `/api/health` 返回 `version=1.36.0` 且 `static/app.js` 与主仓库一致。
- 各发行包最终 SHA-256 以 `dist\*.sha256` 与 Gitee / GitHub 发行页附件说明为准。
