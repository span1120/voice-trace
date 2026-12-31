# v1.47.0 实时检测增强：GPU 短窗人声分离 + 无人声门控 + 多窗稳定 / 报警迟滞

## 背景

用户用 76 秒样本（含 AI 演唱段与真唱段）测试「悬浮窗监听应用声音」时发现：AI 段有时低于 60%，真唱段有时高于 60%。原实时链路只把原始混音直接送 AASIST4 + Spectra，每 1.5 秒一个 4.04 秒窗口，没有分离伴奏、没有间奏/无人声门控、没有多窗稳定与报警迟滞。

## 方案

1. **GPU 实时短窗人声分离**（`core/singing.py`）
   - `live_separation_ready(device)`：Demucs 可用且设备为 CUDA / MPS 才启用；CPU 直接关闭，保持低延迟。
   - `warm_live_separator(device)`：会话开始时后台预加载 Demucs，只允许加速器、不回退 CPU。
   - `separate_vocals_live(context_16k, target_samples, device)`：取最近最多 10 秒（默认 8 秒）上下文，16 kHz → 44.1 kHz 单声道复制立体声，固定随机种子 20261225 做 Demucs `htdemucs` 分离，再下采样回 16 kHz，只返回末尾 4.0375 秒目标窗人声。
   - 实时会话中分离失败或加载失败：本次会话禁用分离、回退原始混音，发送一次非致命 `mic_error`，不阻塞快速码表。

2. **无人声 / 间奏门控**（`core/live_enhance.py`）
   - `assess_vocal_activity(window, kind, rms)`：RMS < 0.006（环境过静）、分类器 `active=False`、非 singing/speech、或 speech 25 分回退且 `voiced_seconds < 0.15` 判为无效。
   - 无效窗口不送分离与模型、不入表、不记分；有历史分数时保持上次结论并通知前端 `active:false, hold:true`。

3. **多窗稳定 + 迟滞**（`LiveScoreStabilizer`）
   - 只用活跃窗口：1 窗直通；2 窗取均值；≥3 窗取最近 3 窗中位数。
   - 报警开启：稳定分 ≥ 60 且至少 2 个有效窗；报警保持：稳定分 ∈ [50, 60) 维持原状态；稳定分 < 50 解除。
   - 首窗无历史时 `p_ai=0, hold=false`；reset 清空全部状态。

4. **接入三端**
   - 极速版 `lite_app.py::ws_mic` 与完整版 `app.py::ws_mic` 均维护 8 秒 `context_ring`、`LiveScoreStabilizer`、会话级 `live_sep_enabled` 与 `warm_task`；`mic_ready` 增加实时分离与稳定参数。
   - 极速版新增 `_evaluate_live_window(..., context, sep_device, use_separation)`；完整版新增 `_evaluate_live_window_full(...)`。
   - 前端 `static/float.js`、`static/lite.js`、`static/app.js` 显示稳定分、`人声分离 / 混音复核`、分离耗时、稳定窗数、无人声保持；警报状态跟随后端 `alarm`；悬浮窗无人声保持时不增加已复核窗数。

## 验证

- 单元测试：`tests/test_live_enhance.py` 8 项 + `tests/test_lite_app.py` 新增 1 项；全套 **279 项**通过。
- 语法：`python -m py_compile core\singing.py core\live_enhance.py lite_app.py app.py` 与 `node --check static\{app,lite,float}.js` 通过。
- GPU：RTX 5060 Ti，8 秒短窗 Demucs 约 0.35–0.4 秒/窗；冷启动预热约 0.8–1.7 秒；整段 76.2 秒分离约 4 秒。
- WebSocket 实测（极速版 `/ws/mic`，28–40 秒样本）：`live_separation=true, device=cuda, context=8s, stabilize=3`；首窗 91.19%（分离 1.79 秒冷启动），次窗 0.97% 且识别为说话。
- 76 秒样本离线模拟：AI 演唱段（22.5–38.5 秒）窗口分 70.9–97.8，3 窗稳定分持续 ≥70 并报警；36–49 秒旁白段保持低分；真唱/非 AI 区间单窗尖峰被中位数与 2 窗报警门槛压低。

## 边界

- 实时分离是因果短窗近似，无未来音频，不能完全等同于全曲 Demucs + SOFIA + 双视角交叉取证；正式结论仍以完整报告为准。
- 模型权重、校准函数、50% 真假分界与既有阈值均未改动。
