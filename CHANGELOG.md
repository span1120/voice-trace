# 更新日志（Changelog）

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循语义化版本。完整公式、阈值与回归细节见 [`TECHNICAL_REPORT.md`](TECHNICAL_REPORT.md)。

## [1.55.0-android] — 2027-01-02

### 安卓端 v1.55：实时检测改为按一次只测未来 15 秒 + 悬浮窗圆形默认 / 快捷检测 / 持续震动 / 闪退防御（versionCode 15500 / versionName 1.55.0-android）

- **实时检测 = 单次 15 秒**：`CaptureService` 采集线程启动后自动 `startInterval()` 开 15 秒窗口；窗口满（`windowEnded=true`）后采集线程退出并释放麦克风，但保留前台服务、WebSocket 与悬浮窗用于出结果和再次检测；`startInterval()` 复位 `windowEnded`，模型线程在 `windowEnded` 时不再推送旧结果。窗口内继续实时推送 `mic_window`（悬浮窗/APP 显示实时 AI 值 + 剩余秒数），结束时广播 `interval_state done`（p_ai / verdict / alarm），保存 `声鉴检测_yyyyMMdd_HHmmss.wav`（任务名「15 秒检测 · clip」，档案 kind 仍为 `interval`）；通知栏「15 秒检测中」/「本次 15 秒检测：xx.x%」。
- **再次检测**：新增 `CaptureService.startNewDetection()`——录制中/分析中拒绝；采集线程存活直接开新 15 秒窗口；线程已退出则重启采集；系统播放内录需要重新授权时返回 `need_auth`，APP 走完整授权流程。`toggleIntervalFromOverlay()` 重写为：录制中→取消、分析中→提示等待、否则开新检测。
- **悬浮窗并入检测并默认圆形**：`OverlaySettings` 默认 `SHAPE_CIRCLE` 并升级 schema=2 迁移旧偏好；`OverlayDialView` 录制中圆环显示实时 AI 值与「检测中 · Ns」、结果标签「检测结果」、失败「检测失败」；快捷条改为 5 格「检测/取消/分析中/再测 · 设置 · 收起 · 回APP · 关闭」（去掉暂停格，`quickRects = Array(5)`，`MODE_QUICK` 宽度 300dp）。
- **报警持续震动**：`updateAlarmVibration(alarm, autoStopMs)` 改为循环震动；窗口内由模型结果驱动，15 秒结果 done 且 ≥70% 时持续震动并设 60 秒兜底停止；新增 `stopAlarmVibration()` / `stopAlarmFromUi()`，取消、暂停、停止、新检测开始、APP 关闭结果弹层/再测/关闭悬浮窗时立即停震。
- **修复与防御**：APP 点「开始检测」自动打开悬浮窗（页面开关可关闭，`launchOverlay` 未检测时提示先开始检测）；录音档案与检测入口点击无响应修复（WebView 统一 `requestNewDetection()`、`btnInterval` 移除改为静态提示）；`MainActivity` 新增桥接 `startDetection()` / `stopAlarm()`；`VTApp.installCrashLogger()` 把未捕获异常写入 `getExternalFilesDir(null)/vt_crash.log`；`OverlayDialView` 显式圆周计算与异常保护，降低悬浮窗识别后闪退风险。
- **前端**：`live.html` 标题「声鉴 VoiceTrace · 15 秒检测」、主按钮「开始检测（15 秒）」、来源说明「每次点开始只检测未来 15 秒」、自动悬浮窗行「开始检测后自动打开悬浮窗」、原「区间测假」按钮改为静态提示卡「每按一次 只测未来 15 秒」；`android_live.js` 新增 `requestNewDetection()` / `isDetecting()` / `resetNativeAlarm()` / `finishDetectionResult()`，`heroTextState` 与 `tick()` 支持 recording/analyzing/result 三态，按钮文案「开始检测（15 秒）/停止检测/重新检测（15 秒）/继续识别」，底部弹层改「15 秒检测 · 检测中/分析中/结果」「再测一次（15 秒）」，档案标签「15 秒检测 xx%」；`android.css` 同步。
- **版本**：`build.gradle.kts` 与 `AppUpdater.kt` 升级至 `1.55.0-android` / `15500`；`live.html` / `analyze.html` / `same.html` / `models.html` / `android_live.js` 版本引用同步。
- **验证**：`gradle assembleDebug -x lint` 编译通过；`node --check static/android_live.js` 通过；CDP 390×844 移动视口 mock 预览 8 张（待机 / 检测中 / 分析中 / 结果高 / 结果低 / 主页面结果报警 / 主页面结果未报警 / 档案标签，见 `design/安卓v1.55.0预览/`）。原生悬浮窗、持续震动、真机闪退修复与系统内录再授权未在真机实测。

## [1.54.0-android] — 2027-01-02

### 安卓端 v1.54：修复真机反馈问题 + 区间测假 + 悬浮窗暂停/整页报警（versionCode 15400 / versionName 1.54.0-android）

- **图标全铺满**：新增 Android 8+ 自适应图标（`mipmap-anydpi-v26/ic_launcher.xml`、`ic_launcher_round.xml`、`drawable/ic_launcher_foreground.png`、`colors.xml` 深海军蓝背景）与 mdpi–xxxhdpi 各密度方形 / 圆形 PNG；去掉旧图标白色圆角外底，Manifest 补 `roundIcon`。
- **悬浮窗设置闪退（防御性修复）**：`OverlaySettingsView.kt` 移除 `androidx.appcompat.widget.SwitchCompat` 改用原生 `android.widget.Switch` + tint；把 `thresholdHint` 的创建提前到 `thresholdSeek` 之前，消除 `lateinit` 初始化顺序隐患；`OverlayDialView.openSettings()` 全程 `try/catch`，失败回退紧凑卡片并 toast；进入设置模式先构造面板再隐藏码表，延后窗口尺寸调整。
- **去掉悬浮窗后多余圆角矩形**：窗口改为 `PixelFormat.TRANSPARENT`、`dimAmount = 0f`、`windowAnimations = 0`；`OverlayDialView` 与 `GaugeView` 显式透明背景；`onAttachedToWindow` 用 `post{}` 延后 `applyWindowSize`，避免 attach 期间 OEM WindowManager 重绘默认背景底板。
- **悬浮窗暂停 / 继续**：快捷条扩为 5 格（暂停/继续 · 设置 · 收起 · 回 APP · 关闭），`CaptureController.setPaused/togglePaused`、`CaptureService.setPaused` 暂停时保留采集读流但丢弃音频、清环形缓存、重置稳定器、`modelEpoch++` 作废旧推理；码表显示「暂停 / 已暂停 · 点按继续」；WebView `live.html` 按钮同步变为「继续实时检测」，`mic_paused` / `pause/resume/toggle_pause` WS 控制互通。
- **报警整页变红**：`renderHero` 在报警/高危时给 `body.live-body` 加 `alarm` 类；`android.css` 新增整页深红 + 扫描线故障主题（背景、品牌、主卡片白字白波、来源卡、按钮、区间入口、底部导航全部转红）；悬浮窗报警改为强红渐变底 + 白字 / 白波 / 白青故障条；回落 60% 以下恢复。
- **更快、更稳的实时检测（识别慢 / 漏报 / 长时闪退排查）**：`WsSession.kt` 重写为非阻塞有界队列（64 帧）+ 专用写线程，采集线程不再被 WebSocket 写阻塞；`CaptureService` 用 `activeGen` 隔离旧采集线程；模型改为最新 4.04 秒窗口、每 0.25 秒尝试提交（`totalSamples - lastModelSubmitAt >= 4000`），单推理不排队；`ModelEngine.scoreWindow(wave, includeSofia=false)` 实时链路跳过 SOFIA；`LiveSuspicion.ACTIVE_RMS` 0.006→0.0035；`LiveScoreStabilizer` 重写为 2 窗近因加权（0.72/0.28）、连续 2 窗 ≥70 确认、单窗高分未确认时读数最高 69.9%、确认后最新窗 <60 或稳定分 <60 立即回落、去掉峰值保持。长时检测本身不会导致闪退，原闪退风险主要来自采集线程阻塞与反复启停的线程竞态。
- **新增「区间测假」**：原生 `CaptureService.startInterval()` 在音频线程缓冲接下来 15 秒（240000 样本 @16 kHz）→ 写 `声鉴区间_yyyyMMdd_HHmmss.wav` 到录音档案 → `AnalysisJobs.start(..., maxWindows=5, includeSofia=false)` 分析 → 结果旁注 `<wav>.json`（`kind=interval / interval_pct / verdict`）供档案列表显示；`WaveIO.writeWav16` 写 16-bit 单声道 WAV；暂停 / 停采 / 切源 / 关弹层自动取消。WebView 新增「区间测假 · 15 秒」入口与底部弹层：圆环倒计时、进度条、转圈分析进度、结果大数字 / 分级 / 再测一次 / 查看完整报告 / 完成；档案新增「区间测假 78.1% · 可疑偏高」chip。
- **版本**：`build.gradle.kts` 与 `AppUpdater.kt` 升级到 `1.54.0-android` / `15400`；`analyze.html`、`same.html`、`models.html`、`live.html`、`android_live.js` 版本引用同步；`AnalysisJobs` / `SameSongJobs` edition 统一读取 `AppUpdater.VERSION_NAME`。
- **验证**：`:app:assembleDebug` 编译通过；`node --check static/android_live.js` 通过；CDP 移动端 390×844 视口 mock 截图验证正常 28% / 预警 62% / 报警整页红 88% / 暂停 / 区间录制 / 分析 / 结果 / 录音档案（新功能预览见 `design/安卓v1.54.0预览/`）。原生悬浮窗与设置面板未在真机实测，首次真机请按 README 自检顺序验证。
## [1.53.2-android] — 2027-01-02

### 安卓端界面与悬浮窗重做：白瓷轻卡 + 胶囊 / 圆形 + 设置交互（versionCode 15302 / versionName 1.53.2-android）

- **原生悬浮窗重做为「白瓷轻卡」**：`OverlayDialView.kt` 重写为 `FrameLayout` 承载 + 内部 `GaugeView` 自绘；白瓷浅色卡片、细描边、装饰声波线条、大号百分比与判决；正常为青绿，接近报警线转为琥珀预警，达到报警线（默认 70%）整卡切换为**红白故障风**（红色横纹底纹、红色数字、故障抖动），≥80% 进入高危加强脉动；回落到报警线 −10%（默认 60%）以下解除。
- **胶囊 / 圆形两种形态**：默认胶囊（约 170×56 dp），双击切换圆形（约 104 dp）；「小 / 中 / 大」三档尺寸（系数 0.86 / 1.0 / 1.16），整体比旧版（220×96 dp）更小。
- **手势交互**：单击展开快捷条（设置 / 收起 / 回 APP / 关闭）；双击切换形状；拖动移动并抬手贴边；长按 480 ms 打开设置面板；锁定位置后禁止拖动；单击判定延迟 270 ms 以区分双击。
- **设置面板（`OverlaySettingsView.kt` + `OverlaySettings.kt`）**：纯原生构建，分「外观 / 交互 / 报警」三组——形状、尺寸、透明度 40–100%、锁定位置、点击穿透、震动提醒、报警线 60–85%、恢复默认；即时生效并写入 SharedPreferences `vt_overlay_prefs`；点击穿透开启时提示「回到声鉴 APP 点悬浮窗可恢复交互」，`MainActivity.launchOverlay()` 在悬浮窗已存在时调用 `CaptureService.restoreOverlayInteraction()` 恢复。
- **震动提醒**：新进入报警时触发一次 45 ms 震动（新增 `android.permission.VIBRATE`），可在设置关闭。
- **APP 整体界面重做为同一套白瓷浅色简约风**：新增独立实时页 `assets/www/live.html` + `static/android_live.js`，不再复用桌面 `float.html`：顶部品牌铭牌 + 版本角标，大数字主卡（SVG 声波曲线、报警线刻度、正常 / 预警 / 报警 / 高危视觉切换），监听来源（手机麦克风 / 系统播放声音二选一），开始 / 停止检测、悬浮窗、录制、存前 3 分、录音档案入口，当前声型与本次复核统计；保留 `/ws/mic`、WAV 上传、前 3 分钟滚动缓存、录音档案弹层、版本与更新角标轮询。`static/android.css` 全量重写并同步覆盖 `analyze.html` / `same.html` / `models.html` 全部样式；主题改为浅色 `Theme.AppCompat.Light.NoActionBar`，状态栏深色图标，WebView 背景 `#F4F6F4`。版本号、更新接口与桌面 / 其他端逻辑不变。
- **验证**：`:app:compileDebugKotlin` 通过；本地 mock 服务 + 无头 Chrome 500×900 验证实时页正常 / 报警配色、预警过渡与录音档案弹层，以及文件鉴定、同曲鉴定、模型页新配色无加载错误（无头环境截图分数未收敛为 rAF 帧数限制，非逻辑问题）；原生悬浮窗与设置面板未在真机 / 模拟器实测，首次真机安装请按「开始检测 → 悬浮窗 → 单击 / 双击 / 长按 / 拖动 → 设置各项 → 点击穿透恢复」自检。

## [1.53.1-android] — 2026-12-31

### 安卓端应用自更新（versionCode 15301 / versionName 1.53.1-android）

- **自动检查**：启动约 8 秒后及每 6 小时自动检查 GitHub Releases 中带 Android APK 附件的最高版本；实时页左下角新增版本/更新入口与「新」角标，模型页顶部新增「版本与更新」面板（检查更新、下载更新、安装更新、取消下载、打开发布页）。
- **下载与校验**：原生 `AppUpdater.kt` 单线程下载 APK 到应用私有目录，实时回显进度，可取消；强制校验 SHA-256（优先 GitHub `digest: sha256:...`，否则读取同名 `.apk.sha256` 附件），缺校验值拒绝自动下载；校验失败自动删除临时文件；下载前检查存储空间。
- **安装**：`MainActivity.installUpdateApk()` 调起系统安装器；Android 8+ 首次需在系统设置允许「安装未知应用」，返回 APP 后自动继续；Manifest 新增 `REQUEST_INSTALL_PACKAGES`；同 Debug 签名覆盖安装并保留数据，新版本首次启动自动删除旧更新包。
- **接口**：`GET /api/update/status`、`POST /api/update/check?force=1|0`、`POST /api/update/download`、`POST /api/update/cancel`、`POST /api/update/install`；`NativeBridge.getCapabilities()` 返回 `1.53.1-android` / `15301`，新增 `openExternal(url)`。
- **发布说明**：自动更新要求 GitHub Release 附件包含 `VoiceTrace-Android-v*.apk` 与同名 `.apk.sha256`；若发布页只有桌面端文件，安卓端会提示「尚未提供 Android APK 附件」，不提供下载按钮。
- 其余端（Windows / macOS / Linux v1.53.0）的自动更新逻辑不变。

## [1.53.0-android] — 2026-12-31

### 安卓端（v1.53.0-android）

- **数值口径与桌面 v1.53 对齐**：实时主码表只显示端侧双旗舰模型融合分，不再把快速声学可疑度当作 AI 概率显示；接入 0.75 秒复核步长（每次取最新 4.04 秒窗口，推理慢时自动跳过排队）、三窗近因加权 0.70/0.20/0.10 稳定器、3 窗 2 高确认、峰值保持、70% 报警 / 60% 解除 / 80% 高危。
- **三个模型全部内置**：APK 集成 AASIST4、Spectra-AASIST3、SOFIA 三个 INT8 模型（APK 约 1.21 GB）；首次启动自动复制到应用私有目录，模型页显示自动部署进度并轮询状态，无需手动导入；保留「修复/更新模型包」入口。
- **悬浮窗入口**：实时页右下角增加常驻「悬浮窗」按钮（保留顶部「悬浮码表」按钮），未开始检测时给出引导提示；悬浮码表报警线同步为 ≥70% 黄三角、≥80% 红色脉动、回落到 60% 以下解除。
- **文件鉴定/模型页文案**：报警线同步 70%，模型页标明全内置与自动部署；新增 `LiveScoreStabilizer.kt`；Android 版本号升级至 versionCode 15300 / versionName 1.53.0-android。
- **边界说明**：安卓使用 INT8 量化模型且无桌面实时 Demucs 人声分离，与桌面为同一量纲/口径但非逐位一致。

## [1.53.0] — 2026-12-31

### 修复

- **实时检测：报警线统一提高到 70%、加快读数与 AI 段确认，并保持真唱段尾不误报**（`core/live_enhance.py`、`app.py`、`lite_app.py`、`static/float.*`、`static/lite.*`、`static/app.js`、`static/index.html`）：
  - **报警阈值 70% / 解除 60%**：`LIVE_ALARM_ON_PCT=70`、`LIVE_ALARM_OFF_PCT=60`；`/ws/mic` 的 `mic_ready` 下发 `alarm_on_pct / alarm_off_pct / alarm_recent_windows / singing_confirm_windows`，悬浮窗、极速版、完整版的刻度红线、数值颜色、等级文案、徽标、提示与帮助全部由后端阈值同步。已确认报警的读数峰值保持，直到最新原始窗 <60% 或稳定分 <60% 才解除；连续 2 窗无人声仍清空。
  - **读数更快**：双旗舰复核步长 `1.5 s → 0.75 s`；稳定分近因权重 `(0.55, 0.30, 0.15) → (0.70, 0.20, 0.10)`，读数更跟最新一窗。普通说话 / 未知 / AI 段起唱上下文取消“连续高分批次锁死到 10 窗”，改为「最近 3 个有效窗至少 2 窗原始分 ≥70、当前窗 ≥70、稳定分 ≥70」即确认，允许中间夹一个低分窗，通常在第 2–3 个高分窗（约 0.75–1.5 秒后）报警。
  - **AI 段不再被长锁拖到漏报，真唱段尾仍拦住**：歌声上下文（连续高分批次第一窗之前 6 个有效窗出现过 `singing`）不再要求旧版连续 10 窗（约 15 秒），改为连续 7 窗 ≥70 且稳定分 ≥70 才确认。原因是 0.75 秒步长下同一段 4 秒重叠高分会被计入更多窗：本机实测长真唱高潮句尾连续 5 窗 `82.51 / 89.75 / 89.87 / 83.90 / 91.09` 均为 pending、读数保持 0.33–0.35% 不报警；持续 AI 歌声仍能在约 5 秒内确认（此前 10 窗约 15 秒）。
  - **首个数值不再被冷加载拖慢**：`run_model_window` 等待 Demucs 实时预加载最多 0.8 秒，冷加载慢时第一窗先用原始混音复核、后台继续预热，后续窗自动切回人声分离；极速版改为在应用 lifespan 启动时即后台预加载双旗舰并加防重复启动保护（此前 `on_event("startup")` 在自定义 lifespan 下未执行，首次实时窗口等待模型加载约 12–14 秒）。
  - **实时轨迹留存便于定位**：`append_live_trace()` 将每个有效/无人声/pending/已确认窗口的 `p_window / p_ai / alarm / pending / kind / latency_ms / separated` 写入安装目录 `data/live_debug/YYYYMMDD.jsonl`（仅数值与声型，不含音频或文字；自动清理 7 天前文件），用于复盘漏报或误报。
  - 三端实时文案由「1.5 秒/次」「约 4 秒出结果」更新为「0.75 秒/次」「约 5–6 秒出首个结果（4 秒采集 + 1–2 秒推理）」。

### 测试

- `tests/test_live_enhance.py` 共 19 项通过：新增连续 6 窗歌声上下文仍 pending、第 7 窗确认、真实真唱段尾 5 个强高分窗全部 pending 的回归测试；全套单测与 `node --check` 通过。
- 本机 `D:\VoiceTrace` v1.53.0 真实 `/ws/mic` 全片重放（同一段 76.23 s 样本，GPU 混合模式，`hop=0.75`）：
  - **完整版**：76 秒内完成 93 个窗口；首窗推理 1.98 秒（首结果约 6 秒可见），后续单窗约 0.53–0.55 秒。AI 段 idx27 原始 75.70%、idx28 原始 70.02% 均 pending，读数保持 0.24%；idx29 原始 79.40% 确认 77.15% 并报警，idx30 原始 92.58% 读数 87.69%，idx31–38 保持 95–98%。长真唱段尾 idx74–77 原始 `83.73 / 89.87 / 83.90 / 91.09` 全部 pending，读数保持 0.35%、不报警；idx78 回落到 69.03% 后仍 0.35%。
  - **极速版**：预热修复后同样 93 个窗口、首窗推理 1.82 秒；AI 段 idx27 原始 85.88% pending，idx28 原始 88.26% 确认 85.52% 并报警，idx29–35 读数 93–97%。长真唱段尾 idx73–77 原始 `82.51 / 89.75 / 89.87 / 83.90 / 91.09` 全部 pending，读数保持 0.33%、不报警。
  - 边界：首个结果仍需凑满 4 秒音频并完成 1–2 秒双旗舰推理，物理上无法“开口即出分”；之后每 0.75 秒更新一窗。持续低于 70% 的 AI 片段只落在 50–70% 留意区间、不报警；本次不改任何模型权重、融合权重或校准函数。

## [1.52.0] — 2026-12-31

### 修复

- **实时检测：真唱段尾不再“延时 3–4 秒再爆高”（极速版、完整版、悬浮窗共用）**（`core/live_enhance.py`）：
  - 原因：v1.51 在歌声上下文里禁止了单窗 ≥88% 快速确认，但仍保留“连续 4 窗 ≥60% 就确认”。真实播放时 4 秒窗随播放相位不同，真唱高潮句尾常连续 4–7 窗高分（如 `70→93→60→80…`），于是第 4 窗（约 3–4 秒后）仍会把主码表抬过 60——用户感受到的正是“只是把爆出的数值延后了三四秒”。
  - 新增「歌声段迟发高分批次锁」：在连续高分批次的第一窗冻结歌声上下文——若此前 6 个有效窗里出现过 `singing`，就把整段连续高分批次锁住，直到原始分回落到 <60% 才解锁；锁住期间单窗强证据与 4 窗连续命中都不能确认，码表保持候选前低读数，不报警、不跳高。
  - 只在批次第一窗冻结上下文，不把批次内部出现的 `singing` 算进来：极速版真实链路里 AI 段第一高分窗曾被声型分类器标成 `singing`（72.39%），仍能在第二高分窗正常确认，不会把正常 AI 段起始误锁成真唱段尾。
  - 锁住期间只有连续 10 个有效窗（约 15 秒）都 ≥60% 的长程高证据，才确认“歌声段中确实插入了持续 AI 歌唱”，避免无限期漏掉歌声中的长段 AI。
  - 正常从说话/聊天切换到 AI 歌唱不受影响：此前 6 窗没有 `singing`，仍在第二个高分窗立即确认；刚开始采集就处于 AI 歌唱（前 2 个有效窗）也仍可快速确认。
  - 本机实测（同一段 76.23 s 样本，v1.52.0 修正版真实 `/ws/mic` 全片重放）：
    - 完整版：AI 段 idx15 原始 70.02% pending、读数保持 0.32% → idx16 原始 92.58% 确认 75.71% 并报警 → idx17 读数 92.18% → idx18 96.13%；长真唱段尾 idx38–40 原始 60.02% / 69.15% / 93.18% 全部 pending，读数保持 0.35%、不报警，idx41 原始 56.89% 解锁后仍为 0.35%。
    - 极速版：AI 段 idx5 原始 65.63% pending、读数保持 0.45% → idx6 原始 88.26% 确认 68.5% 并报警 → idx7 读数 89.93% → idx8 95.16%；长真唱段尾 idx29–31 原始 89.75% / 83.9% / 69.03% 全部 pending，读数保持 0.36%、不报警，idx32 原始 18.31% 后仍为 0.36%。
    - 在完整版真实轨迹第 38 窗后追加模拟真唱段尾 4 / 6 / 8 / 9 个连续高分窗（含 92.96、88+、91+ 等强证据），读数均保持 0.35%、不报警；追加到第 10 窗才按长程高证据确认。
  - 只改实时多窗稳定/报警策略，不改任何模型权重、融合权重、校准函数或 50% 真假分界；原始单窗分 `p_window` 仍照常回传与留存。

### 测试

- `tests/test_live_enhance.py` 新增/改写 3 项测试（歌声段连续 4–7 窗高分不确认；连续 10 窗长程高分才确认；说话后进入 AI 歌唱时第一高分窗被标成 singing 仍在第二高分窗确认），共 17 项通过；全套 301 项单测与 `node --check` 通过。

## [1.51.0] — 2026-12-31

### 修复

- **实时检测：彻底压住长真唱段尾的高分误抬（极速版、完整版、悬浮窗共用）**（`core/live_enhance.py`、`lite_app.py`、`app.py`）：
  - 原因：v1.50 的强证据快速确认允许「当前窗 ≥88% 且最近两窗 ≥60%」立即把主码表抬过 60，但完整版实时链路在 49–64.5 s 长真唱段尾出现 `70.09% → 92.96% → 60.18%` 的连续三窗高值（极速版为 `89.19% → 80.23% → 73.54%`），形态与 AI 段起始 `73.57% → 91.89%` 几乎相同；结果完整版在 60.21–64.25 s 把主码表从 47.41% 抬到 80.68% 并报警，下一窗仍保持 80.68%，随后才回落。
  - 新增「歌声段内强证据降级」：`LiveScoreStabilizer.update(..., kind_name=...)` 记录最近 3 个有效窗的声型标签；若此前 3 窗中出现过 `singing`，当前窗即使 ≥88% 也不能凭单窗强证据快速确认，必须走连续 4 窗 ≥60% 的持续确认（真实持续高分仍可确认）。完整版与极速版 `/ws/mic` 均把声型传入稳定器。AI 段开始时前 3 窗均为说话，仍可在第二个高分窗快速确认，不牺牲 AI 段响应速度。
  - 新增「未确认候选回落夹紧」：未确认的中高分候选（`pending`）在低分窗到来时，旧高分仍在滑动窗内可能把稳定分短暂顶过 60%；现在未确认期间读数不得高于进入候选前的低基线，避免真唱段尾结束后出现 60.25% 之类的短促反跳。
  - 用用户同一段 76.23 s 样本（0–22.5 s 说话、22.5–32 s AI 唱歌、32–38 s 短真唱、38–49 s 说话、49–64.5 s 长真唱、64.5–76 s 说话）在本机真实 `/ws/mic` 链路完整重放验证：
    - 完整版：AI 段 idx15 原始 73.57%（pending，读数保持 0.33%）→ idx16 原始 91.89% 确认 76.66% 并报警 → idx17 92.49% → idx18 95.86%；长真唱段尾 idx39–41 原始 70.09% / 92.96% / 60.18% 全部只标记 pending，主码表保持 0.35%、不报警，idx42 低分窗 10.78% 后仍为 0.35%。
    - 极速版：AI 段 idx7 原始 65.8%（pending，0.4%）→ idx8 原始 88.3% 确认 68.64% 并报警 → idx10 95.22%；长真唱段尾 idx31–33 原始 89.2% / 80.2% / 73.5% 全部只标记 pending，主码表保持 0.37%、不报警，idx34 低分窗 12.8% 后仍为 0.37%。
    - 49 个干净实时窗离线复算同步通过：AI 段仍 73.8→90.7→96.3；长真唱段尾保持低值、不报警。只改实时多窗稳定/报警策略，不改任何模型权重、融合权重、校准函数或 50% 真假分界；原始单窗分 `p_window` 仍照常回传与留存。

### 测试

- `tests/test_live_enhance.py` 新增 2 项测试（歌声段内连续三窗高值不确认且低分窗不反跳；歌声段内连续 4 窗 ≥60% 仍会确认），共 15 项通过；全套单测与 `node --check` 通过。

## [1.50.0] — 2026-12-31

### 修复

- **实时检测：抑制段尾/换段时的高分漂移（极速版、完整版、悬浮窗共用）**（`core/live_enhance.py`、`lite_app.py`、`app.py`）：
  - 新增「高分防突击（burst guard）」稳定策略并在极速版 / 完整版 `/ws/mic` 显式开启：单窗原始分 ≥ 88% 视为强证据，可在连续 2 窗 ≥ 60% 时立即确认高分；60%–88% 的中高分必须连续 4 个原始窗都 ≥ 60% 才允许确认；未确认的中高分窗不写入主码表（`p_ai` 保持进入候选前的读数，事件新增 `pending` 标记），避免真实歌声段尾连续 3 个中等高分窗（约 82.7 / 80.7 / 72.2）把码表冲过 60%。
  - 高分确认后进入「峰值保持」Episode：只要最新原始窗仍 ≥ 50% 且稳定分 ≥ 50%，主码表只上不下；最新原始窗 < 50% 或稳定分 < 50% 才解除并回落。AI 段尾刚混入下一段导致单窗原始分从 98% 掉到 67.6% 时，读数不再提前从 96% 掉到 74%，而是保持到真正低分窗到来再回落。
  - 用用户同一段 76.23 s 样本（0–22.5 s 说话、22.5–32 s AI 唱歌、32–38 s 短真唱、38–49 s 说话、49–64.5 s 长真唱、64.5–76 s 说话）的 49 个干净实时窗复算：AI 段确认后主码表 73.8 → 90.7 → 96.3，并在段尾保持 96.3 直到 36–40 s 低分窗降到 34.0；长真唱段尾原 59.5 → 75.7 → 76.3 的抬升被拦为保持 31.5，全程不报警。只改实时多窗稳定/报警策略，不改任何模型权重、融合权重、校准函数或 50% 真假分界；原始单窗分 `p_window` 仍照常回传与留存，便于复核。
- **悬浮窗边缘不再出现锯齿**（`scripts/float_window.cs`）：Windows 11 上改用 DWM 原生窗口圆角（`DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND`）并去掉系统描边（`DWMWA_BORDER_COLOR = DWMWA_COLOR_NONE`），删除原先用 GDI+ `GraphicsPath` + Win32 `Region` 做逐像素硬裁剪的做法；同时移除 `CS_DROPSHADOW`，避免旧式逐像素阴影露出方角。DWM 不可用的旧系统自动回退到原 Region 方案。实测 Win11 25H2 圆角外沿像素由 000000 → 010102 → 020305 → 030508 → 04060A → 04070B 平滑过渡，旧版为 000000 直接跳到 04070B 的硬阶梯。

### 测试

- `tests/test_live_enhance.py` 新增 4 项 burst guard 测试（3 窗中等高分不抬表；强证据 AI 段确认与峰值保持；中等高分需连续 4 窗；单强窗不确认）；全套 **297 项** 单测通过，`node --check static/{app,lite,float}.js` 通过。
- 本机重编 `声鉴VoiceTrace.exe` 并截图核对 Win11 圆角抗锯齿；临时探针已清理。

## [1.49.0] — 2026-12-31

### 新增

- **悬浮窗显示当前算力并随时切换 CPU / 显卡 / 混合**（`static/float.html`、`static/float.css`、`static/float.js`、`core/compute_device.py`、`core/device_prefs.py`）：悬浮窗底栏 `.micro-dock` 左侧保留实时状态，右侧新增「计算」胶囊（如「混合 · RTX 5070 Ti」「CPU」「显卡 · RTX 5070 Ti」）。点击打开「SYSTEM BAY · 系统舱」，三选一即可切换：
  - **混合（默认）**：双旗舰模型与实时人声分离优先使用显卡（CUDA / Apple MPS），音频采集、预处理、特征由 CPU 完成；显卡不可用或加载失败自动回退 CPU。
  - **显卡**：强制 GPU，加速器不可用时选项置灰并说明原因。
  - **CPU**：全部本地 CPU 计算，兼容性最好。
  切换时先停止当前实时连接，进入模型锁内切换设备并预加载 AASIST4 / Spectra（失败自动回退 CPU 并保存为 CPU 并提示），随后自动重连继续检测并保留真唱/假唱计数；实时文件任务期间切换会先让检测暂停再恢复。偏好保存到 `data/device_settings.json`（兼容读取旧 `data/lite_settings.json`）。
- **悬浮窗显示当前版本，支持检查更新与一键更新并重启**：右侧「版本」胶囊显示当前 `v1.49.0`，有新版时亮「新 vX」徽标；点击打开系统舱的「版本与更新」区，可「检查更新」→「一键更新到 vX」：先让检测空出服务，调用既有 `/api/update/apply` 下载校验并安装，面板内显示进度条与状态，随后自动重启服务并刷新悬浮窗到新版本；安装形态不支持应用内覆盖（源码 / 便携）时按钮变为「打开发布页」。
- **完整版与极速版统一算力接口**：新增 `GET /api/compute`、`POST /api/compute`（接受 `device` 或 `mode`：`hybrid` / `cpu` / `gpu`，也兼容 `auto`/`自动`/`混合`）；`/api/health` 新增 `device_pref` 与 `compute_label`；极速版原 `/api/lite/device` 保留并共用同一套逻辑，`static/lite.js` 的设备下拉同步为混合 / 显卡 / CPU。完整版处于远程算力模式时 `GET /api/compute` 返回远程状态，`POST` 返回 409 提示先切回本机算力。

- **修复在线更新白名单遗漏极速版入口**（`core/updater.py`）：`collect_update_files` 此前未包含 `lite_app.py` 与 `requirements-lite.txt`，导致在线更新 / 一键更新不会覆盖极速版后端文件，极速版停留在旧 `lite_app.py`；现已加入白名单并补充回归测试，保证 v1.49 起极速版的算力接口和后续更新随包生效。

### 测试

- 新增 `tests/test_compute_device.py`（13 项）：偏好归一与持久化、计算标签、混合/显卡/CPU 切换、显卡不可用报错、GPU 加载失败自动回退 CPU 并保存、`/api/compute` 读写与错误码。
- `tests/test_updater.py` 白名单与覆盖测试新增 `lite_app.py` / `requirements-lite.txt` 断言。
- 全套单元测试与 `node --check static/{app,lite,float}.js` 通过。

### 边界

- 本次不改任何模型权重、校准函数或 50% 真假分界；「混合」是自动调度策略，不是把单个模型拆到两块设备上执行；切换只影响后续推理，不会改写历史检测结果。

## [1.48.0] — 2026-12-31

### 修复

- **首窗前的声学初筛不再冒充 AI 分数**（`static/float.js`、`static/lite.js`、`static/app.js`）：v1.47 及以前在声音接入后的前约 4 秒（首窗模型未出）把 0.75 秒声学初筛指数直接显示为 AI 倾向并参与 60% 报警；真实说话在初筛里经常 70–98，导致「第一次播放评分很高，重测又变低」。现在首窗到齐前主表盘/悬浮窗只显示输入电平与「分析中…」（大数字为 `--`），不亮红、不报警；双旗舰模型结果到达后才显示百分比。
- **稳定分改为近因加权 + 段尾快速回落**（`core/live_enhance.py`）：3 窗稳定分由中位数改为最新 0.55 / 上一窗 0.30 / 再上一窗 0.15 加权；开报警要求最近连续 2 个原始窗 ≥60（防单个尖峰），最新原始窗 <50 或稳定分 <50 立即解除。AI 段结束/切到说话时不会再多拖 1–2 个窗口才下降。
- **连续无人声清空旧分**（`core/live_enhance.py` + 三端前端）：第 1 个无人声窗短暂保持上次结论，连续 2 个无人声窗立即解除报警、清空旧高分并回到「分析中/等待人声」，不再把旧高分一直挂在表盘上。
- **文案同步**：实时接口错误提示、状态栏、图表提示与极速版页面说明改为「约 4 秒后双旗舰模型给出首个 AI 倾向结果，之后每 1.5 秒更新；声学初筛只作电平/曲线参考，不是 AI 概率」。

### 测试

- `tests/test_live_enhance.py` 更新并扩充为 9 项：近因加权数值、单个尖峰不报警、50–60 迟滞、连续两窗无人声清空与重新开始、分离降级等。
- 全套单元测试与 `node --check static/{app,lite,float}.js` 通过。

### 边界

- 这次修复的是「首窗初筛误显示」和「段尾/静音拖尾」，不改任何模型权重、校准函数或 50% 真假分界。真实歌曲高潮段（如高音长音/强混响）在 4 秒实时窗上仍可能被 AASIST4 + Spectra 打出高分；完整版 18 秒对照报告因叠加 SOFIA/整曲模型并对整段取平均可回落到 31%，实时短窗无法做到同样的上下文平滑，只能作为现场预警，正式结论以完整报告与人工复核为准。

## [1.47.0] — 2026-12-31

### 新增

- **实时检测增强（极速版 / 完整版 / 悬浮窗共用 `/ws/mic`；不改任何已有模型权重、校准函数或 50% 真假分界）**：
  - **GPU 实时短窗人声分离**：`core/singing.py` 新增 `live_separation_ready / warm_live_separator / separate_vocals_live`，在 CUDA / MPS 上先预热 Demucs `htdemucs`，每窗用最近 8 秒上下文分离人声，只取末尾 4.0375 秒目标窗送 AASIST4 + Spectra；固定随机种子避免同一窗结果漂移；仅加速器启用（CPU 保持低延迟、不跑实时 Demucs），加载或推理失败自动回退原始混音并发送一次非致命 `mic_error`，不阻塞快速码表。
  - **无人声 / 间奏门控与保持**：新增 `core/live_enhance.py`，`assess_vocal_activity` 将环境过静、分类器回退的 25 分非浊音噪声/无清晰人声窗口判为无效；无效窗口不再打 0 分拉低码表，悬浮窗/极速版/完整版实时界面保持上一次有效结论并显示「当前无人声（原因）· 保持上次结论」。
  - **多窗稳定与报警迟滞**：活跃窗口用最近 3 个有效窗中位数（1 窗直通、2 窗均值、3 窗中位数）输出稳定可疑度；≥60% 报警需稳定分 ≥60 且至少积累 2 个有效窗，报警后稳定分回落到 50–60% 保持报警，低于 50% 才解除，减少真唱段单窗尖峰误报和 AI 段边界抖动。
  - **三端界面同步**：`static/float.js`、`static/lite.js`、`static/app.js` 展示稳定分、`人声分离 / 混音复核`、分离耗时与稳定窗数，`mic_ready` 下发 `live_separation / live_separation_device / separation_context_seconds / stabilize_windows / alarm_on_pct / alarm_off_pct`；无人声保持时不再计入已复核窗数，首次无人声时显示等待有效人声而非保持 0%。

### 测试

- 新增 `tests/test_live_enhance.py` 8 项（3 窗中位数与报警至少 2 窗、50–60 迟滞、无人声保持/无历史不计分、reset、声乐活动门控、分离成功/异常降级、CPU 禁用与拒绝）与 `tests/test_lite_app.py` 实时分离元数据集成断言；全套 **279 项**单测通过；`py_compile` 与 `node --check static/{app,lite,float}.js` 通过。
- GPU 实测：RTX 5060 Ti 上 Demucs 8 秒短窗分离约 0.35–0.4 秒/窗（冷启动预热约 0.8–1.7 秒）；真实 `/ws/mic` 极速版链路模拟 28–40 秒样本，`mic_ready.live_separation=true`，首窗稳定分 91.19%（人声分离 1.79 秒冷启动）、次窗 0.97% 并正确自动识别为说话段；用户 76 秒样本离线模拟中，AI 演唱段窗口分由原 36–60% 提升到 70–98%，稳定分连续 ≥70% 并持续报警，旁白/非 AI 区间保持低分且不被单窗尖峰直接拉响。
- 边界：实时短窗分离是因果上下文（无未来音频）的近似，不能完全等同完整报告的全曲 Demucs + SOFIA + 双视角交叉取证；分离结果仍受伴奏、混响、重叠人声与 GPU 性能影响；实时码表用于现场预警，正式结论仍以完整报告与人工复核为准。

## [1.46.0] — 2026-12-31

### 新增

- **完整 macOS 版（Apple Silicon / arm64，macOS 14.2+）**：新增 SwiftUI + AppKit 原生应用壳 `mac/`（`VoiceTrace.app`），一个应用内可安装、共存并切换「极速轻量版」（端口 8766）与「完整版」（端口 8765），全部功能与 Windows 版一致：实时码表、上传音频 / 视频文件鉴定（视频仅检测声音；完整版另含画面与声画链路）、麦克风 / 虚拟跳线 / 本机应用声音输入、在线更新等。
- **macOS 原生交互**：主窗口由 WKWebView 承载；关闭主窗口（红色叉号）不退出进程，隐藏窗口并常驻菜单栏波形图标（左键显示 / 隐藏，右键菜单：显示主窗口、悬浮码表、切换 / 安装版本、打开数据目录、退出）；支持文件选择、麦克风权限、下载文件到 Downloads、外链用默认浏览器打开。
- **原生悬浮码表**：Swift `NSPanel` 承载 `/float?embed=1&form=case`，全空间置顶、可拖动 / 置顶 / 调整尺寸 / 最小化 / 关闭；通过 `voicetrace://float` URL Scheme 从网页端「悬浮窗模式」唤起；`static/float.js` 新增 WKWebView 桥接。
- **macOS 系统音频按应用捕获**：新增 `core/mac_audio.py` 与原生助手 `VoiceTraceAudioHelper.app`，基于 macOS 14.2+ Core Audio Process Tap（`CATapDescription(stereoMixdownOfProcesses:)` + 私有聚合设备）采集指定应用（含子进程树）输出到扬声器的声音，无需 BlackHole 等虚拟声卡；`core/app_audio.py` 在 darwin 上委托给该实现，应用列表与实时采集沿用 Windows 版一致的前端体验。
- **跨平台推理设备**：新增 `core/device.py`（auto / gpu / cuda / mps / cpu 统一解析与 `gpu_info` / `memory_info` / `empty_cache`）；`core/models.py`、`lite_app.py`、`static/lite.js` 支持 Apple Silicon MPS（界面「计算」下拉在 Mac 上为「自动（显卡优先）/ CPU」，`device_label` 显示 MPS 显卡）；`core/singing.py`（Demucs）、`core/pitch.py`（torchcrepe）、`core/vision.py`（Smaug 与画面模型）支持 MPS 并自动回退 CPU；`core/__init__.py` 设置 `PYTORCH_ENABLE_MPS_FALLBACK=1`。
- **FFmpeg 与启动器跨平台**：`core/config.py` / `core/audio_io.py` 增加 `tools/ffmpeg/ffmpeg`、`VOICETRACE_FFMPEG` 与 `imageio_ffmpeg` 回退；`core/float_launcher.py` 在 macOS 应用壳下通过 `voicetrace://float` 唤起原生悬浮窗，否则回退浏览器小窗。
- **macOS 在线更新**：`core/updater.py` 新增 `mac_app` 安装模式；更新完成后写入 `data/_restart_after_update.sh` 停止旧 uvicorn，由 Swift 应用壳自动重启检测引擎并刷新页面（源码模式用 nohup 重启）。
- **首次安装引导与打包分发**：新增 `scripts/mac_bootstrap.py`（用内置独立 Python 3.12 运行时创建 `.venv`、安装极速版 / 完整版依赖、提取静态 FFmpeg、下载并用 `setup_models.py` 校验模型、写入 `data/mac_app.json`）；`mac/Resources/Info.plist`、`AudioHelper-Info.plist`、`scripts/build_macos_app.sh`（编译、组装 `.app`、生成 `.icns`、内嵌 Python 运行时与 `backend-src.tar.gz`、ad-hoc 签名、生成 DMG / ZIP 与 sha256）；新增 `.github/workflows/macos-release.yml` 并在 `ci.yml` 增加 `macos-build` 编译检查 job。
- **文档**：新增 [`docs/MACOS.md`](docs/MACOS.md)（系统要求、安装、权限、MPS、目录、更新、构建、签名公证与排错）。

### 测试

- Windows 本地：全套单元测试 **270 项通过**；`python -m compileall -q app.py lite_app.py core scripts tests`、`node --check static/{app,lite,float}.js` 通过。
- Swift 主壳与 Core Audio 音频助手：由 GitHub Actions `macos-15-intel` 交叉编译 arm64 验证，并完成 `VoiceTrace.app / DMG / ZIP` 完整试打包；真机 TCC 授权、MPS 推理与实机交互需按 `docs/MACOS.md` 清单在 Apple Silicon Mac 上复核。

## [1.45.0] — 2026-12-31

### 新增

- **极速轻量版在线更新 / 自动更新 / 一键更新**：`lite_app.py` 接入 `core/updater.py`，新增 `GET /api/update/status`、`POST /api/update/check`、`POST /api/update/apply`、`POST /api/update/settings`；启动后 10 秒后台检查 Gitee / GitHub 最新 Release，每 6 小时复查；安装版默认开启自动更新，在空闲时自动下载源码包、校验 SHA-256、按白名单覆盖程序文件（保留 models / data / runtime / .venv，带备份与失败回滚）并自动重启。
- **极速版更新界面（`static/lite.html / lite.js / lite.css`）**：顶栏新增版本号 /「发现 vX.Y.Z」按钮（有新版本时高亮提示）；点击打开更新弹层，显示当前版本、最新版本、发行说明、打开发行页、自动更新开关与「立即更新并自动重启」按钮；更新过程显示下载 / 解压 / 安装 / 重启阶段进度遮罩，新版本启动后自动刷新页面；后端检测到新版本已运行时页面也会自动刷新。
- **忙碌保护**：极速版有实时检测连接或文件上传鉴定任务进行中时，`POST /api/update/apply` 返回 409 并提示先停止，不会打断检测；完整版 `_system_idle_for_update` 同步把正在运行的实时麦克风连接（`MIC_CONNS`）计为忙碌。

### 修复

- **更新重启助手适配极速版**：`core/updater.py` 新增 `detect_profile(root)`；`schedule_restart_helper` 传递 `-AppModule lite_app:app`（极速版 profile）或 `app:app`（完整版），重启脚本兜底启动改用 `$AppModule`、同时检查 `lite_app:app` 进程，并在兜底启动前写入 `VOICETRACE_PORT`，避免极速版更新后错误回退到完整版入口；`LITE_PORT` 默认与启动器一致为 8766。
- **GitHub API 限流回退**：未登录调用 GitHub API 触发限流（HTTP 403）时，`_fetch_release("github")` 自动改走公开 `releases/latest` 页面跳转识别最新版本 tag，并按 GitHub Release 附件命名规则推导 `VoiceTrace-<tag>-open-source.zip` 与 `.sha256` 下载地址，避免自动更新因 API 限额完全不可用。
- **修复 `.sha256` 附件校验未生效**：`expected_sha_for_source` 对同源 `.sha256` 附件改为返回附件 URL 与 `sha256-asset` 标注，`apply_update` 会下载校验文本并强制比对 SHA-256；此前返回空哈希导致仅有 `.sha256` 附件（无 digest / 正文哈希）的更新包跳过校验，现已修正并通过单元测试与本地升级验收（`hash_verified=True`）。

### 测试

- 新增 `tests/test_lite_update.py` 6 项（状态 / 检查委派、一键应用传递端口与版本、忙碌 409、错误映射 400、设置委派、空闲判定覆盖上传任务与实时检测）。
- `tests/test_updater.py` 扩充到 14 项（新增安装配置识别、重启脚本 `AppModule` 参数、GitHub API 限流时公开页回退与附件 URL 推导、极速版重启模块测试）。
- `node --check static/lite.js`、`py_compile lite_app.py app.py core/updater.py` 通过；全套单元测试 270 项通过；无头浏览器实测旧版极速版：顶栏显示「发现 v1.45.0」→ 更新弹层显示当前/最新版本与发行说明 → 点击「立即更新并自动重启」→ 更新遮罩 → 重启后页面自动刷新为 v1.45.0；同时验证默认自动更新开关下，旧版本启动后空闲时自动完成升级并重启。

## [1.44.0] — 2026-12-31

### 新增

- **直接监听应用声音（无需虚拟声卡 / 跳线）**：新增 `core/app_audio.py`（纯 ctypes 调用 Windows Core Audio + `ActivateAudioInterfaceAsync(VAD\Process_Loopback)`，不新增第三方依赖），可枚举默认输出设备上的音频会话应用与可见窗口应用（标注「正在发声 / 空闲 / 应用窗口」），并按 PID（含子进程树）把指定应用发到扬声器的声音实时重采样为 16 kHz 单声道 Float32 流；目标应用暂时无声时按实时速度补静音，退出时明确报「被监听的应用程序已退出」。
- **三端输入源统一改为二选一**：极速版实时页（`static/lite.*`）、完整版实时检测与录音后鉴定弹窗（`static/app.*`）、悬浮窗输入源面板（`static/float.*`）的「声音输入 / 麦克风 / 虚拟跳线」下拉与列表全部新增「应用声音（直接监听该应用，无需虚拟跳线）」分组；选择应用时跳过浏览器 `getUserMedia`，不占用麦克风、不需要 VB-CABLE / VoiceMeeter / OBS 虚拟声卡；选麦克风 / 虚拟跳线时行为完全不变，两者同一时刻只用其一，运行中直接切换会自动停旧起新；应用退出后给出提示并可刷新重选。
- **后端接口**：`app.py` 与 `lite_app.py` 新增 `GET /api/audio/apps`（`supported / reason / apps[{pid,name,exe,title,label,state,active,has_session}]`）与 `WS /ws/app-audio?pid=<pid>`（先发 `app_audio_ready`，随后二进制 Float32 16 kHz 单声道块；失败发 `app_audio_error`）；前端收到 PCM 后仍转发到原 `/ws/mic`，实时打分、切片、真假表单、完整版报告与录音 WAV 载入流程不变。
- **极速版上传按需歌曲复核**：`core/lite_review.py`、`core/dual_view.py` 接入极速版上传检测，检测到歌曲或双模型分歧较大时自动追加 Demucs 人声分离 + SOFIA + 双视角交叉取证，实时码表仍保持极速；安装器极速版模型组同步为 `core / lite_review / sofia / demucs`。

### 测试

- `tests/test_app_audio.py` 新增 10 项（系统支持判断、下拉值解析、应用列表合并去重/过滤、进程检查）；`tests.test_app_audio tests.test_lite_app tests.test_lite_review tests.test_float_clips tests.test_live_recording_api` 共 38 项通过。
- Windows 进程回环实测：独立进程播放 440 Hz 音频，`/ws/app-audio` 收到 35 块共 35840 样本、主频 440.4 Hz；两个进程同时播放 440 Hz / 880 Hz 时只抓到目标进程的 440 Hz；无头 Chrome 实测极速版实时页、完整版实时检测、完整版录音后鉴定（载入 2.9 秒 WAV）、悬浮窗（CASE-05）选择应用后均能正常计时、出分与停止；目标进程退出时悬浮窗提示「被监听的应用程序已退出」。
- 修复悬浮窗 `setupAppAudio` 的 WebSocket 协议前缀缺冒号与 `mic_ready` 先到导致按钮停在「正在接入…」的问题。

## [1.43.0] — 2026-12-30

### 新增

- **极速轻量版视频上传（只检测声音）**：`static/lite.html/js/css` 上传页支持音频与视频文件（mp4 / mov / mkv / webm / avi / flv / wmv / m4v / ts / 3gp / mpg / mpeg），单文件上限提升到 2 GB；视频由 FFmpeg 只抽取音轨（`-vn`）检测、不分析画面，选中视频后显示「视频只提取声音检测」，报告标题改为「音视频检测报告」并标注「视频仅检测声音」，最长分析前 10 分钟；后端任务阶段提示与无法提取声音 / 静音视频的错误文案同步更新。
- **极速轻量版 CPU / 显卡计算选择**：顶栏新增「计算」下拉（`自动（显卡优先）` / `CPU` / `显卡 · <型号>`），`core/models.py` 的 `ModelManager` 新增 CUDA 可用性与显存探测、`set_device()` 切换（清空模型缓存并释放显存）、`active_device_label()`，`status()` 增加显卡硬件字段。`lite_app.py` 新增 `GET /api/lite/device`、`POST /api/lite/device`（`auto` / `cpu` / `cuda`），切换在模型锁内重新加载并预热 AASIST4 + Spectra，CUDA 预热失败自动回退 CPU 并给出提示；选择持久化到 `data/lite_settings.json`，启动时自动应用；实时检测与文件报告共用同一选择。`/api/health` 与 `/api/lite/status` 增加 `device / device_pref / device_label / gpu_hardware / gpu_vram_mb / cuda_available / device_options` 等字段。
- **安卓端 v1.43.0（离线 C 方案）**：新增 `android/` 原生 Kotlin 工程（包名 `com.voicetrace.android`，minSdk 26 / target 35，arm64-v8a / x86_64），APK 内置 SOFIA INT8，端侧支持 AASIST4 + Spectra-AASIST3 INT8 双旗舰导入；实时检测支持「手机麦克风 / 获取本设备发出到扬声器的声音（AudioPlaybackCapture）」二选一，含故障音波、指针码表、≥60% 报警与 ≥80% 高危红态；支持透明空背景原生悬浮码表、最近 3 分钟滚动缓存、录制起止、录音档案与导出、端侧音视频文件鉴定、同曲复现一致度（DSP 轻量流程）、模型导入页与 WebView 本地服务。详见 [`android/README.md`](android/README.md)。
- **设计提案归档**：`design/表盘设计提案/` 收录实时码表、悬浮窗形态与配色探索稿，供界面演进参考。

### 修复

- **启动器健康检查误报**：`scripts/client_launcher.cs`、`scripts/portable_launcher.cs` 新增 `IsHealthOk` / `IsHealthAlive`，同时兼容 `"ok":true` 与 `"status":"ok"`，修复极速版引擎已就绪但启动器一直显示「等待超过 240 秒引擎仍未就绪」的问题；`lite_app.py` 的 `/api/health` 补上 `"ok": True`，`tests/test_lite_app.py` 增加健康契约断言（12 项通过）。
- **设备切换后顶栏版本号**：切换计算设备后重新拉取 `/api/lite/status`，修复顶栏出现 `vundefined` 的问题。

### 测试

- 测试 MP4（10 秒、640×360 色块 + AAC 音轨）经 `POST /api/lite/analyze` 实测：显卡模式 2.39 秒出报告（`engine.device=cuda`、7 窗），CPU 模式 10.04 秒出报告（`engine.device=cpu`），两者 AI 倾向一致（21.3%）。
- `POST /api/lite/device` 实测切 CPU → 切 `auto`（显卡）正常并写入 `lite_settings.json`，非法设备值返回 400；重启极速版服务后按保存的 `auto` 自动用 CUDA 加载双旗舰。
- 无头 Chrome 实测顶栏设备下拉（自动 / CPU / 显卡·RTX 5060 Ti）、切换 toast、HTML 报告渲染，以及选择视频文件（显示「▶ 视频只提取声音检测」）→ 开始鉴定 → 出报告的完整页面流程。
- 安卓端：Gradle `assembleDebug` 构建成功并产出 APK；前端经 390×844 CDP 模拟完成待机 / 运行 / 输入源 / 播放内录 / 档案 / 警报 / 录制 / 文件鉴定 / 同曲 / 模型页截图回归；暂无真机 / 模拟器实测。

---

## [1.42.0] — 2026-12-30

### 新增

- **拟物未来机器实时检测悬浮窗（`static/float.html/css/js`、`scripts/float_window.cs`、`scripts/float_host/`）**：默认形态为 **CASE-05 战术声鉴匣**（520 × 720），同一套 DOM 与检测逻辑另提供 TOWER 立式声鉴塔（480 × 768）、TOWER 横控台（760 × 500）、ORBIT-09 环舱（600 × 600）；支持形态旋转并记住选择、置顶原生 WebView2 窗口、拖动 / 最小化 / 关闭 / 缩放；缺少 WebView2 或非本机访问时回退浏览器独立小窗（560 × 800）。
- **实时可疑度、故障音波与 60% 报警**：复用 `/ws/mic` 快通道（约 0.5 s 起每 0.25 s）与双旗舰异步复核（4.04 s 窗、每 1.5 s），提供 0–100 指针码表（20 格刻度、60% 黄色刻度线、即时白指针）；屏幕音波只绘制当前实时音频最近 6144 采样（约 0.384 s）并叠加故障撕裂带、像素错位与垂直丢帧缝；≥ 60% 转入报警态（机身轮廓红光、整体配色向红偏移、黄色三角感叹号徽章），≥ 80% 为高危红态，不使用整屏红罩或与机器无关的外框。
- **录制 / 存前 3 分钟与录音档案舱**：实时检测时前端维护 16 kHz / 单声道 / 16-bit 最近 180 s 环形缓存（2,880,000 采样）；计时旁「录制」按钮开始 / 结束录制并存入档案，「存前3分」一键保存当前缓存最近音频；档案舱支持列表（文件名 / 时长 / 大小 / 时间）、逐条试听 / 停止、打开保存目录、刷新，以及「音频鉴定」自动跳转网页版并提交该录音（完整版 `/?clip=<名称>`、极速版 `/lite?clip=<名称>`）。
- **双版本接口与入口**：完整版 `app.py` 与极速版 `lite_app.py` 同步新增 `GET /float`、`POST /api/float/launch`、`GET/POST /api/float/clips`、`GET /api/float/clips/{filename}`、`POST /api/float/clips/open`；后端只接受 16 kHz 单声道 16-bit WAV、时长 ≤ 180 s（+2 s 容差）、≤ 8 MB，文件名消毒、自动重名 `_2` 并拒绝路径穿越。完整版 `/ws/mic` 新增约每 1.5 s 一次的 `mic_kind`（唱歌 / 说话 / 待识别，仅展示）；`/float` 在开启访问口令时页面放行、API 仍受保护。
- **安装器、启动器与快捷方式**：完整版 / 极速版页面顶部新增「悬浮窗」按钮；启动器新增「悬浮窗模式」按钮与 `--float --port=<端口>` 命令行模式；`VoiceTrace-Setup.exe` 与便携版启动器编译纳入 `scripts/float_window.cs` 及 WebView2 引用；安装器额外创建桌面快捷方式「声鉴实时检测悬浮窗.lnk」。

### 测试

- 新增 `tests/test_float_clips.py` 5 项：保存 / 列表 / 重名、179 s 接受与 183 s 拒绝、非法格式与超限拒绝、文件名消毒与路径穿越拒绝、按保存时间倒序。
- 真实接口实测 179 s / 181 s WAV 接受、183 s 返回 400；录制停止上传 21 s、存前 3 分钟上传 36 s 均成功入档并清空。
- 原生宿主编译并真实启动验证 520 × 720 窗口与 CASE-05 待机态；嵌入态警报 / 录制 / 待机 / 输入源 / 档案舱截图核对无溢出；默认访问进入 CASE。

### 边界

- 不修改任何已有模型权重、校准函数、阈值、AV 五分量、综合 AI 概率与同曲判定；悬浮窗实时分数只作快筛与现场辅助，正式结论仍以完整版多维取证报告为准。
- 原生 WebView2 窗口仅 Windows 安装版 / 便携版提供，其余情况回退浏览器独立小窗；故障风撕裂与丢帧仅视觉表现，不改变保存的 WAV 原始音频。

## [1.41.0] — 2026-12-30

### 新增

- **极速轻量版实时检测边算边录（`lite_app.py`、`core/lite_kind.py`、`static/lite.html/css/js`）**：实时检测时每 1.5 秒复核一个 4.0375 秒窗口，有效人声自动保存为 16-bit / 16 kHz / 单声道 WAV 切片（约 32 KB/秒）；按完整版 50% 融合 AI 倾向分界自动归入**真唱表单**（`< 50%`）或**假唱表单**（`≥ 50%`），保存切片并非展示，静音或有效人声不足的窗口不入表；表单行显示时间、自动识别的「唱歌 / 说话」标签、AI 倾向与模型分，可点击「▶ 收听」逐条回放或下载 WAV；切片 HTTP 仅允许 `w_0000.wav` 白名单与 12 位十六进制会话目录，旧切片按 30 次 / 72 小时自动清理。
- **自动识别唱歌 / 说话（`core/lite_kind.py`）**：纯 numpy 轻量声学启发式（约 5 ms/4 秒窗，不引入新模型或 librosa/scipy），综合浊音占比、长音持续、长浊音占比、音节起音率与包络起伏，输出「唱歌 / 说话 / 未检测到有效人声」与置信度；实时页顶部徽标每 1.5 秒刷新，真假表单每一行与最近复核窗口同步标注。仅作展示标签，不参与 AI 倾向评分。
- **随时关闭检测并保留最后一段**：关闭检测时先停采集、再等模型完成当前窗，并把停止前尚未复核的新增声音补成一窗（不足 4 秒且 ≥1.2 秒时循环补齐并标「补窗」），随后返回本次时长与真唱 / 假唱汇总；单次检测 15 分钟上限自动收尾并保存切片；再次点击「开始检测」会新建会话，旧切片保留；新增「清空表单」「■ 停止播放」。
- **检测率口径与完整版对齐**：实时单窗直接复用完整版同款 AASIST4（0.72）+ Spectra-AASIST3（0.28）校准 logit 融合；轻量版上传报告的整段聚合从「逐窗融合概率算术平均」改为与完整版 `_view_summary` 一致的「逐窗融合对数几率均值再过 sigmoid」，不修改模型权重、校准函数或阈值。
- **降低门槛与减少卡顿**：应用启动时后台预加载双旗舰；CPU 模式按核数限制 PyTorch 线程（≤2 核 1 线程，其余 `min(4, 核数-1)`）；前端 canvas 尺寸未变时不重复重建；每张表单最多保留最近 400 行 DOM；新增页面顶部与页脚提示「轻量版不支持视频鉴定，可下载完整版测试」并提供双平台链接。
- **测试与安装器自检**：`tests/test_lite_app.py` 扩至 12 项（分界、WAV 往返、唱歌/说话识别、logit 均值聚合等）；安装器 `profile=lite` 最终自检新增核对 `core\lite_kind.py`；静态资源加 `?v=1.41.0` 缓存破坏。

### 边界

- 「假唱表单」只是 `< 50% / ≥ 50%` 的快速分栏；30–50% 属完整版「证据不足」区间，仍保存在真唱表单并在行内提示「证据不足 / 需要人工复核」，不能当作定论。
- 唱歌/说话标签是启发式展示提示：说唱、念白、戏腔、耳语、伴奏过响或多人对话可能判错，不参与 AI 倾向评分。
- 切片为相邻重叠的 4 秒窗口，不是逐字时间轴切分；轻量版不含视频鉴定、人声分离、修音、同曲鉴定与完整版多维旁证。
- 不修改任何已有模型权重、校准函数、阈值、AV 五分量、综合 AI 概率与同曲判定。

## [1.40.0] — 2026-12-30

### 新增

- **极速轻量版（`lite_app.py`、`static/lite.html`、`static/lite.css`、`static/lite.js`）**：面向「只想快速听一下像不像 AI」的独立轻量应用，只保留两项能力——① **实时声音码表**：麦克风 / 立体声混音 / VB-CABLE / VoiceMeeter / OBS 等虚拟跳线输入，0.5 s 起每 0.25 s 刷新 `core/live_suspicion.py` 的 0–100 声学可疑度（纯 numpy，CPU 毫秒级），4.0375 s 窗后 AASIST4 + Spectra 双旗舰每 1.5 s 后台复核并接管主表盘；② **上传音频报告**：≤200 MB 文件，后台分析前 600 秒、最多 16 个 4.04 s 窗，输出整段 AI 概率、档位、双模型分、逐窗表、快速初筛曲线、可疑窗口与局限声明的可打印浅色 HTML 报告。独立前端（深空取证实验室风格）+ 独立 WS `/ws/mic` 协议；轻量版不导入完整版流水线。
- **安装器第三方案「极速轻量版」（`scripts/setup_client.cs`、`scripts/setup_client_ui.cs`、`scripts/setup_windows.ps1`、`scripts/setup_doctor.cs`、`scripts/client_launcher.cs`）**：安装方案下拉新增「极速轻量版（仅实时声音码表 + 音频文件报告，约 8 GB，CPU 可用）」；无 NVIDIA 显卡或显存 < 8 GB 默认推荐轻量版，也可手动切换；磁盘不足自动推荐更轻方案；已有完整版/音频优先版时默认另装到同盘 `VoiceTraceLite` 目录不覆盖原安装。新增 `requirements-lite.txt`（Windows CPU 版 torch 2.9.1 + torchaudio + transformers + fastapi + uvicorn + soundfile + imageio-ffmpeg + requests 等），`setup_windows.ps1 -Profile lite` 使用该清单与轻量导入探针并跳过 MediaPipe；模型只下载 `core` 组（AASIST4 + Spectra，约 3.4 GB）；启动器读取 `data/install_info.txt` 的 `profile=lite` 启动 `uvicorn lite_app:app`，标题/通知显示「声鉴 VoiceTrace 极速版」，默认端口 8766 可与完整版 8765 并存，桌面快捷方式为「声鉴 VoiceTrace 极速版」。`build_oneclick_package.py` 纳入 `lite_app.py` 与 `requirements-lite.txt`。
- **测试与验证**：新增 `tests/test_lite_app.py` 8 项；干净 CPU venv（仅轻量依赖，约 688 MB，36 s 安装）实测 `ai_aria.mp3` 97.95%（与 GPU 一致）、`real_libri_0.wav` 0.77%；Chrome 虚拟麦克风端到端 AI 假麦 99% / 真唱 1%；安装器真实静默安装与启动器启动验证见 [`docs/UPGRADE_PLAN_v1.40.md`](docs/UPGRADE_PLAN_v1.40.md)。

### 修复

- **全新 .venv 依赖阶段被探针 stderr 中断**：Windows PowerShell 5.1 的 `$ErrorActionPreference='Stop'` 下，尚未安装依赖的 `.venv` 执行 `& $venvPy -c $depProbe 2>$null` 失败会产生 NativeCommandError 直接终止整个 deps 阶段；`setup_windows.ps1` 新增 `Invoke-QuietProbe`（临时降级 stderr 为普通输出并返回退出码）统一执行导入/pip/ensurepip 探针。
- **轻量依赖缺少 `requests`**：`scripts/setup_models.py` → `fast_download.py` 依赖 `requests`；已加入 `requirements-lite.txt` 与轻量导入探针（`setup_windows.ps1`、`setup_doctor.cs`）。

### 边界

- 极速轻量版不包含视频画面 AI、声画一致性、人声分离/修音/同曲鉴定、全部旁证模块、实时检测后的完整六维报告与 WAV 保存/剪辑；快速初筛是弱声学线索、不等同于双旗舰 AI 概率，不能替代完整版取证。
- 不修改任何已有模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定。

## [1.39.0] — 2026-12-29

### 新增

- **实时声音可疑度引擎（`core/live_suspicion.py`）**：0.75 s 滑窗 / 0.25 s 步进的轻量声学初筛，4 分量（高频阻尼 44%、频谱纯化 26%、周期过稳 20%、微韵律过稳 10%）加权得到 0–100 快速可疑度；无浊音时周期/微韵律不参与并按剩余权重归一化；静音（RMS < 0.006）归零；提供 5 档中文等级标签。
- **实时 WebSocket 快通道 + 后台旗舰复核（`app.py` `/ws/mic`）**：约 0.5 s 起每 0.25 s 发送 `mic_fast`（EMA 平滑）；4.0375 s 窗口就绪后 AASIST4 + Spectra-AASIST3 在后台线程每 1.5 s 异步复核并发送 `mic_window`（含 `fast_pct`），以模型分主导主表盘；`model_busy` 防并发、`send_lock` 串行发送、stop/reset/断开取消任务；模型非致命错误 `fatal:false` 不终止快通道；`mic_ready` 增加速度模式字段；`mic_result` 仍附 `window_events`。
- **码表式实时界面（`static/index.html`、`static/styles.css`、`static/app.js`）**：指针速度码表（五色刻度、弹簧阻尼、已激活弧带、光晕、高值抖动、粒子火花、红色脉冲告警）、实时数字与等级、会话时长/刷新次数/延迟、双旗舰分条、可疑度轨迹图（快速彩线 + 模型菱形点）；模式徽标区分「速度优先 · 声学快速初筛」与「双旗舰复核 · 模型主导」；保留设备选择/跳线、保真原声、本地 WAV 保存与波形剪辑另存为、结果跳转和通知。
- **测试**：新增 `tests/test_live_suspicion.py` 8 项，全套 **225 项**单测通过。

### 边界

- 快速可疑度只是 0.5–4 秒的弱声学初筛，不等同于双旗舰模型 AI 概率；界面、文档与结果说明均明确标注，4 秒后由模型接管主表盘，停止后正式结论仍以完整多维取证报告为准。
- 不修改任何离线模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定；远程算力模式仍不支持实时麦克风。完整方案与验证记录见 [`docs/UPGRADE_PLAN_v1.39.md`](docs/UPGRADE_PLAN_v1.39.md)。

## [1.38.0] — 2026-12-29

### 新增

- **安装器步骤级自动容错与自愈（`scripts/setup_client.cs`、`scripts/setup_doctor.cs`、`scripts/setup_client_ui.cs`）**：
  - 安装引擎增加自动重试循环：`download / extract / copy / python / venv / deps / ffmpeg / models / finish` 失败时自动清理、修复并重试（按步骤 1–2 次，`models` 最多 3 轮），界面与日志显示自动恢复过程。
  - 下载：每个源最多两轮探测重试；完整大小缓存先校验复用；网络失败保留 `.part` / `.vtdl` 续传；损坏缓存/分片自动清理；同目录损坏安装包自动跳过；新增 Windows 自带 `curl.exe` 兜底下载；解压损坏自动重新准备安装包。
  - 覆盖：旧版启动器占用时自动结束目标目录旧进程，写入启动器最多重试 3 次。
  - 环境：`FindPython312Exe` 严格校验 64 位 Python 3.12 + `venv`/`ensurepip`，新增注册表路径探测；`VerifyVenvPython` 校验虚拟环境路径、位数与 Python 版本；VC++ 运行库下载每源重试两轮。
  - 磁盘：新增 `GetFreeBytes` / `CleanupForDiskSpace` / `EnsureDiskSpace`，引擎预检全新安装 22/18 GB、已有安装/修复约 3 GB，不足先清理 `data\.tmp`、`data\.uv-cache`、`data\.pip-cache` 与旧版本安装包缓存。
  - 收尾：桌面快捷方式三级回退（用户桌面 → 公共桌面 → 开始菜单）且不阻断安装；自动启动失败不再判安装失败。
  - 诊断：新增 `RecoveryAdvice.ForMessage`，将错误归类为磁盘、权限、文件占用、系统、路径过长、VC++、安装包、网络、模型、Python/venv、FFmpeg、快捷方式等可执行建议，写入界面、通知与安装报告 `error.advice`。
  - `RunPhase` 错误附带脚本最后一行输出，便于定位与给出建议。
- **安装脚本自愈（`scripts/setup_windows.ps1`）**：
  - 新增 `Test-Python312Exe` / `Test-Python312Kind`，优先固定 64 位路径与注册表已知路径；Python 静默安装后仍不可用自动执行一次 `/repair`。
  - 新增 `Test-VenvHealthy` / `Remove-BrokenVenv`：检测并自动删除重建损坏/路径不一致/位数不符的 `.venv`，创建失败自动清理再试 1 次；`.venv` 损坏且缺少 Python 时自动先安装 Python。
  - deps 阶段自动 `ensurepip --upgrade` 修复缺少 pip 的虚拟环境；FFmpeg 阶段新增 `Test-FfmpegExe` 实际运行校验，损坏文件自动删除并复用依赖内置版本或重新下载。

### 测试与边界

- 实测通过：坏 `.venv` 自动重建；旧启动器占用自动停止并覆盖；损坏 FFmpeg 自动重装；不可用下载源自动两轮重试 + curl 兜底 + 诊断建议；deps 阶段冒烟。PowerShell 5.1 解析器 0 个语法错误。
- 不修改任何模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定；系统过旧、组策略禁用 PowerShell、杀毒软件强隔离、用户拒绝 UAC 等系统级问题只能提示无法自动修复；`VOICETRACE_SKIP_SPACE_CHECK=1` 仅用于自动化测试跳过磁盘预检。完整方案与验证记录见 [`docs/UPGRADE_PLAN_v1.38.md`](docs/UPGRADE_PLAN_v1.38.md)。

## [1.37.0] — 2026-12-29

### 新增

- **安装器多线程分段下载安装包（`scripts/setup_client.cs`）**：
  - 启动时把 .NET Framework 默认每主机 2 个并发连接提高到 32，并并发探测 Gitee / GitHub 下载源可用性与是否支持 HTTP Range（保留原优先级，探测总等待约 4.5 秒）。
  - 对支持 Range 且 ≥ 4 MB 的源启用 8 MB 分块、默认 6 线程并发下载（`VOICETRACE_DL_WORKERS` 1–16 可调）；分块独立落盘到 `.part.vtdl`，支持断点续传、301/302/307/308 重定向（每跳保留 Range 头）、单块 25 秒 watchdog 与最多 3 次重试，严格校验 206 / `Content-Range` / 字节数。
  - 源不支持 Range（如当前 Gitee 附件返回 200）或分段失败时，自动回退单连接下载（保留 `.part` 续传）；远端 SHA-256、ZIP 合法性、版本校验与原子替换保持原逻辑。
- **模型并行部署与聚合进度（`scripts/setup_client.cs`、`scripts/setup_models.py`、`scripts/fast_download.py`）**：
  - 原 6 个串行模型步骤合并为单个 `models` 步骤「并行下载并校验全部检测模型」：安装步骤由 14 步（仅音频 13 步）精简为 11 步（仅音频 10 步）。
  - Hugging Face 模型多文件线程池并行（默认 4 个文件同时下载，`VOICETRACE_FILE_WORKERS` 1–8），大权重优先启动；每文件内部分块线程按总连接预算 24 自动分配（默认 6，环境变量可覆盖），引导资源 SOFIA / MediaPipe 与模型下载并行执行。
  - `fast_download.py` 新增 `VT_PROGRESS <done> <total> <files_done> <files_total>` 全局聚合进度；安装器解析后显示「多线程并行下载模型：X / Y MB（Z%）· 已就绪 a/b 个文件」，进度单调不回退；完成后仍逐组 `--check` 精确校验。
  - `setup_models.py` 的 `-ModelGroups` 支持逗号拆分，修复 PowerShell 整串传参时只选中首组的问题。
- **依赖优先用 uv 并行下载安装（`scripts/setup_windows.ps1`）**：
  - 新增 `Invoke-UvDeps`：优先 PATH 或 `.venv\Scripts\uv.exe`，缺失时自动 `pip install uv`；设置 `UV_CONCURRENT_DOWNLOADS=16`、`UV_HTTP_TIMEOUT=120`，按多 PyPI 镜像执行 `uv pip install --python <venvPython> -r requirements.txt`，并继续用 `depProbe` 真实 import 自检。
  - uv 不可用、失败或自检不通过时自动回退原 pip 多镜像流程；MediaPipe 仍用 pip 安装；已就绪时跳过 deps 阶段。

### 修复

- **Windows PowerShell 5.1 脚本编码**：`scripts/setup_windows.ps1`、`scripts/oneclick_windows.ps1`、`scripts/build_setup_client.ps1` 补齐 UTF-8 BOM（无 BOM 时 PowerShell 5.1 按 ANSI 解码，中文字符串会破坏语法）；`build_oneclick_package.py` 打包时强制为 `.ps1` 补 BOM； PowerShell 5.1 解析器验证 0 个语法错误。
- 安装器下载源探测总等待由 7.5 秒缩短到约 4.5 秒，减少开始下载前的空等。

### 测试与边界

- `tests/test_fast_download.py` 7 项通过，新增聚合进度与多文件并行下载 2 项测试；全套 **217 项** 单测通过。
- 本地 Range + 302 重定向服务器端到端验证分段下载成功；默认源 Gitee 不支持 Range 时自动回退单连接并成功下载约 75.7 MB；全部模型就绪时聚合进度输出 `VT_PROGRESS 6058368732 6058368732 39 39`；uv deps 路径实测通过。
- 不修改任何模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定。Gitee 附件当前不支持 Range，国内默认路径的安装包仍单连接下载，但模型多文件并行与依赖 uv 并行仍生效；GitHub 等支持 Range 的源会启用分段并发，实际速度受网络对并发连接的限制。完整方案与验证记录见 [`docs/UPGRADE_PLAN_v1.37.md`](docs/UPGRADE_PLAN_v1.37.md)。

## [1.36.0] — 2026-12-29

### 新增

- **实时听诊支持实体麦克风 / 虚拟声卡 / 跳线通道（`static/index.html`、`static/app.js`、`static/styles.css`）**：
  - 实时听诊弹窗新增「音频输入设备 / 虚拟通道」下拉、`刷新设备`、设备提示与 RMS 电平条；复用录音鉴定的设备枚举/去重逻辑（`refreshAudioDeviceSelect` / `refreshMicDevices` / `requestAudioInputStream`），过滤 `audioinput`，持久化上次选择（`vt_mic_device_v1`），监听 `devicechange` 自动刷新。
  - 自动识别并标注「立体声混音 / Stereo Mix / VB-CABLE / VoiceMeeter / OBS / loopback / virtual / 跳线 / 虚拟 / 内录 / 混音」等虚拟输入通道，并提示优先选择对应通道；「保真原声模式」默认开启（关闭 `echoCancellation / noiseSuppression / autoGainControl`），适合采集电脑内部播放、直播或 AI 翻唱软件输出；虚拟设备约束失效时回退默认输入。
  - `ScriptProcessor` 回调在向 `/ws/mic` 发送 16 kHz 重采样帧的同时，把采集到的原始 PCM 块保存在本地，累计采样数并更新电平条。
- **实时检测与录音鉴定都支持保存录音 WAV**：
  - 实时听诊点击「停止并生成完整报告」时，用 `encodeWav16()` 把本地原始 PCM 编码为 16-bit PCM 单声道 WAV（采集采样率），在弹窗内立即提供「保存录音 WAV」「剪辑 / 裁剪另存为」按钮；即使实时通道异常或本地 WAV 生成失败，已采集的录音仍可保存/剪辑，且不阻断报告生成。
  - 实时结果页新增「本次实时录音文件」面板（`content.live == true` 时显示），提供「保存录音 WAV」「剪辑 / 裁剪另存为」；同会话优先使用本地 48 kHz 完整录音，刷新页面或从历史打开时回退到服务器保存的 16 kHz `source.wav`。
  - 新增 `GET /api/jobs/{job_id}/recording.wav`（`app.py`）：仅实时任务可取回 `source.wav`；`download=1` 返回 `VoiceTrace-live-recording.wav` 附件，非实时 404、缺文件 404、非法 job_id 400。
  - 录音鉴定生成的录音 `File` 标记 `_vtIsRecording = true`，首页载入卡片新增「保存录音 WAV」「剪辑 / 裁剪另存为」按钮；dropzone 点击忽略按钮，避免误触选文件。
- **可视化录音剪辑 / 裁剪另存为编辑器（`#audioEditModal`、`static/app.js`）**：
  - 打开后显示文件名、来源、时长、采样率、声道与大小；Canvas 峰值波形（1600 桶）、绿色选区、左右拖动手柄、播放指针、起止秒数滑块与 0.1 s 数字输入、选区时长标签；支持「试听选区」（播到终点自动暂停）与原生播放器。
  - 支持「保存完整录音」（原样下载）、「裁剪另存为 WAV」（16-bit PCM，默认文件名 `<原名>_裁剪_<起点>s-<终点>s.wav`，可改名）、「裁剪并载入检测台」（生成裁剪 `File` 自动回首页载入，显示裁剪来源徽标与本地试听）；最短选区 0.1 秒，原始录音与已有报告不被修改。
  - 读取 WAV 头采样率并用对应采样率的 `AudioContext` 解码，避免默认上下文把 16 kHz / 48 kHz 录音静默重采样到 44.1 kHz，裁剪输出保持原始采样率与声道数；关闭时释放 Object URL、暂停播放器并取消动画帧。
  - 首页录音鉴定、实时弹窗、实时结果页三处入口复用同一编辑器与同一 WAV 编码函数。
- **竞态与健壮性**：`startMic()` / `startRecorder()` 在 `await requestAudioInputStream()` 返回后检查弹窗是否关闭或会话是否被替换；若用户已关闭弹窗则立即停止媒体轨道，避免授权挂起结束后在隐藏状态继续采集。
- **测试与文档**：新增 `tests/test_live_recording_api.py` 4 项（实时任务下载头、内联返回、非实时 404、缺文件/非法 job_id 400）；全套 **215 项** 单测通过；新增 `docs/UPGRADE_PLAN_v1.36.md`，同步 README / 技术报告 / 配置清单 / 快速上手 / 发行说明等版本与说明。

### 边界与验证

- 不修改任何模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定；「清唱 ≠ 真唱」「战术性破绽 ≠ 真唱」等边界口径不变。
- 实测：模拟 `/ws/mic` 发送 6.5 s 16 kHz 双正弦波得到实时任务 `content.live=true`，`GET /api/jobs/{id}/recording.wav?download=1` 返回 200 / `audio/wav` / 208,044 字节 / 附件头；浏览器验证首页模拟 3 s 48 kHz 录音载入→出现保存/剪辑按钮→改起止点→裁剪并载入检测台；实时结果页打开剪辑器显示 6.5 s / 16000 Hz / 单声道，裁剪 WAV 保持 16000 Hz 单声道；模拟三个输入设备验证虚拟通道标注/提示与保真约束 `channelCount:1, echoCancellation:false, noiseSuppression:false, autoGainControl:false, deviceId:{exact:'cable1'}`；`node --check static/app.js`、`python -m compileall -q app.py core` 与全套 215 项单测通过。
- 边界：实时 `/ws/mic` 仍需本机算力；服务器 `source.wav` 为 16 kHz 单声道，同会话本地 WAV 为采集采样率（通常 48 kHz）；虚拟通道名称依赖声卡驱动与 Windows 声音设置；编辑器中直接关闭实时弹窗会丢弃未完成的实时采集（需先停止并生成报告）。

## [1.35.0] — 2026-12-28

### 新增

- **轻量单文件安装器 / 启动器 `VoiceTrace-Setup.exe`（`scripts/setup_client.cs`、`setup_doctor.cs`、`setup_client_ui.cs`、`client_launcher.cs`、`build_setup_client.ps1`）**：
  - 单个约 250 KB 的 Windows 单文件 exe，既是安装向导也是日常启动器：双击显示硬件检测、推荐方案、安装目录选择与安装进度；在已安装目录中运行则直接进入启动器窗口（启动引擎、等待 `/api/health` 就绪、打开检测台、关闭窗口即停服）。
  - **环境体检与自动补齐（`EnvironmentDoctor.Preflight`）**：检测 Windows 10/11 64 位、PowerShell 5.1、.NET Framework、VC++ 2015–2022 x64 运行库（缺失时自动从微软/Microsoft 多源下载静默安装）、目录可写性、旧版 `声鉴VoiceTrace.exe` / 8765 端口占用、Python 3.12（缺失时安装或复用）、CPU/内存/显卡与显存/各盘空间、Gitee/GitHub/镜像网络可用性；按硬件给出推荐安装目录、方案（full 音频+画面 / audio 仅音频）与预计占用。
  - **15 阶段安装流程**（audio 为 14 阶段）：preflight 环境体检与修复 → 准备一键安装包（优先本地 `VoiceTrace-OneClick-Setup.zip`，回退 Gitee/GitHub 下载）→ 解压源码与 SOFIA/MediaPipe 小模型 → 写入启动器与客户端 → 安装/复用 Python 3.12 → 创建 `.venv` → 安装依赖并真实 `import` 自检（失败自动重跑一次；检测 CUDA 是否可用，不可用仅警告并说明 CPU 较慢）→ 校验 FFmpeg → 按 core/extra/music/[vision]/sofia/mediapipe 分组下载模型并逐组 `--check` → 最终全量自检（核心文件清单、Python/FFmpeg、依赖导入、全部所选模型、VC++ 复核）→ 写 `data\install_info.txt`、建桌面/开始菜单快捷方式、清理临时文件 → 自动启动。临时目录与 pip 缓存指向安装盘 `data\.tmp` / `data\.pip-cache`，避免占满系统盘。
  - 支持 CLI：`--detect --report <file>`（仅硬件体检并输出报告）、`--install`、`--auto-install`、`--auto-exit`、`--no-shortcut`、`--no-launch`、`--no-browser`、`--install-dir=<path>`、`--profile=auto|full|audio`、`--source=<path|url>`、`--max-phase=<id>`、`--report`、`--log-file`；退出码 0 成功、2 用户取消、3 失败。
- **安装 / 启动 / 运行全链路通知**：
  - 安装向导：新增托盘图标与气泡+提示音，安装完成通知「声鉴 VoiceTrace 安装完成」，失败通知「声鉴 VoiceTrace 安装失败」并附原因；`--auto-exit` 延迟至 2400 ms 以便看到气泡；所有退出路径释放托盘。
  - 启动器：引擎首次就绪弹「声鉴 VoiceTrace 已就绪」；启动失败弹「声鉴 VoiceTrace 启动异常」；后台服务健康检查连续 2 次失败弹「声鉴 VoiceTrace 服务已断开」；托盘点击/双击唤回窗口或打开检测台。
  - Web 前端（`static/app.js`、`static/index.html`、`static/styles.css`）：新增顶栏**通知中心铃铛**（未读红点、面板、全部已读、清空、本地持久化最多 40 条、同类 12 秒去重）、toast + WebAudio 提示音 + 后台标签页闪烁、首次提交任务时请求一次浏览器系统通知授权；覆盖文件/视频/样例鉴定完成、同曲鉴定完成、真假切换双版本复检完成（含部分版本失败/轮询异常）、实时麦克风报告完成、提交失败、运行失败、语音/麦克风异常。新增 **服务断开横幅**：本地 `/api/health` 连续 2 次失败（约 10 秒）显示「本地检测服务已断开」并推送通知+提示音，恢复后自动隐藏并推送恢复通知；远程算力节点 `/api/health` 连续失败同样提示。
- **CI 与打包**：`.github/workflows/release.yml` 新增 Windows 构建 `VoiceTrace-Setup.exe` 步骤并生成 `.sha256` 随 Release 上传；`scripts/build_oneclick_package.py` 自动纳入新增 `.cs` 源文件。

### 边界与验证

- 不修改任何模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定；仅新增安装、运行与通知能力。
- 本机实测：`VoiceTrace-Setup.exe --detect --report` 输出 CPU/GPU/磁盘与推荐 `D:\VoiceTrace` / full / 22GB / Python 3.12 复用；在全新目录 `D:\VoiceTrace_Test135b` 执行 `--auto-install --max-phase venv --source dist\VoiceTrace-OneClick-Setup.zip` 退出码 0，preflight 显示 Windows 11 64 位 / PowerShell 5.1 / VC++ 正常 / 目录可写 / 网络源均通过，download/extract/copy/python/venv 全部完成；启动器在便携版目录 `--no-browser --port=8771` 2 秒内 `/api/health` ready，正常关闭窗口后端口释放（`service_still_up_after_close=False`）；Web 通知中心完成通知/未读计数/服务断开约 10 秒横幅/重启恢复横幅隐藏均通过浏览器实测，`node --check static/app.js` 通过。
- 完整安装流程（deps/ffmpeg/全部模型下载/finish）需按真实网络环境首次完整安装时最终确认；VC++ 自动安装需要管理员权限或用户确认；无 NVIDIA 显卡时安装器仍可完成但会提示 CPU 极慢，不建议普通用户选择；安装器不提供自动卸载程序，卸载请删除所选安装目录与桌面快捷方式。

## [1.34.0] — 2026-12-28

### 新增

- **录音后鉴定（`static/app.js`、`static/index.html`、`static/styles.css`）**：新增「录音鉴定」弹窗与一套可审阅的采集流程——选择输入设备 → 点击「开始录制」→ 点击「结束录制并载入检测台」→ 自动生成 16-bit PCM 单声道 WAV（48 kHz，默认 48 kHz、AudioContext 不支持时回退默认采样率）→ 自动载入首页并显示录音徽标、文件信息与本地试听 → 用户自行选择内容类型（自动识别 / 语音 / 歌曲）→ 点击「开始取证分析」，后续走标准 `/api/jobs` 流水线（远程算力节点同样可用）。
- **麦克风与跳线/虚拟通道选择**：`enumerateDevices()` 过滤音频输入并自动识别「立体声混音 / VB-Audio / CABLE / VoiceMeeter / OBS / 虚拟声卡 / 跳线」并标注「虚拟通道/跳线」与提示，支持手动刷新与 `devicechange` 自动刷新；「保真原声模式」默认开启（关闭 `echoCancellation / noiseSuppression / autoGainControl`），适合录制电脑内部播放、直播或 AI 翻唱软件输出；支持计时、RMS 电平条、最长 15 分钟自动结束、<1 秒拒绝与可操作错误提示；关闭时释放媒体轨道与 AudioContext。原有实时 `/ws/mic` 麦克风听诊保留。
- **检测更新与自动更新（`core/updater.py`、`app.py`）**：
  - 自动识别安装形态：`portable`（便携版）/`installed`（在线安装版）可自动覆盖更新并默认开启自动更新；`source_git`（含 `.git` 源码目录）只检查不覆盖；`source` 可覆盖；`public` 公开体验版不检查。`VOICETRACE_DISABLE_UPDATE=1` 可禁用。
  - 依次检查 Gitee（`/releases/latest`，失败回退 releases 列表）与 GitHub 最新非预发布版本，解析更新说明、发行页与附件哈希（GitHub digest / 同源 `.sha256` / Gitee 正文 SHA-256 表格）；10 分钟内存缓存 + `data/update_state.json` 持久化，网络失败回退上次缓存并标注 stale。
  - 一键更新：优先 Gitee 下载 `open-source.zip`，失败回退 GitHub；流式下载带进度与 200 MB 上限；有哈希强制校验，无哈希做压缩包结构与目标版本号校验；安全解压防目录穿越/绝对路径/盘符/符号链接/zip 炸弹；按白名单覆盖程序文件（`app.py`、`voice_trace_compute.py`、`VERSION`、文档、bat/ps1 与 `core/static/scripts/docs/compute_kit/deploy`），**绝不触碰 `data/models/tools/runtime/.venv/.cache/.git/dist/portable.json/tests`**；覆盖前备份到 `data/.update_backup_v<ver>` 并逐文件原子替换，失败自动回滚。
  - 自动重启助手：生成 `data/_restart_after_update.ps1`，等待旧进程退出、结束占用端口的旧 `uvicorn app:app`，便携版/安装版重启 `声鉴VoiceTrace.exe` 启动器，否则直接拉起 Python 服务；后台自动更新线程启动 6 秒后检查一次、每 6 小时检查，且仅当系统无运行中任务时安装并重启。
  - 新增 API：`GET /api/update/status`、`POST /api/update/check`、`POST /api/update/apply`（非空闲 409、公开版 403、不可覆盖模式 400）、`POST /api/update/settings`。
- **更新界面**：顶栏版本徽标 `#updateChip`（可点击、有新版本红点提示）、新版本提示条 `#updateBanner`（立即更新并重启 / 查看更新方法 / 稍后）、更新弹窗 `#updateModal`（当前/最新版本、更新说明、发行页链接、重新检查、自动更新开关与安装形态提示）、更新进度/重启/失败遮罩 `#updateOverlay`（进度条、日志、重启后轮询 `/api/health` 直到版本匹配自动刷新、失败原因可关闭）；公开版隐藏更新入口。
- **启动器与打包**：`scripts/portable_launcher.cs` 新增按 `VERSION` → `portable.json` → `core/config.py` 读取版本号并显示在窗口副标题；关闭窗口时再次调用 `StopExistingEngine()` 清理自动重启后的残留引擎；新增根目录 `VERSION` 文件（`1.34.0`），便携版与一键整合包构建脚本同步复制；`static/index.html` 资源查询串升级 `?v=1.34.0`；首页 hero 版本文案改为动态读取。
- **测试**：新增 `tests/test_updater.py` 11 项（版本规范化/比较、发行版解析与哈希来源、安装模式、设置开关权限、安全解压与路径穿越/符号链接拒绝、白名单覆盖与受保护目录、失败回滚、`apply_update` 哈希不匹配拒绝与成功安装、重启助手启动标志与参数）。

### 边界与验证

- 不修改任何模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定。
- 浏览器实测注入模拟 440 Hz 音源与 USB 电容麦 / 立体声混音 / VB-CABLE 三个设备：虚拟通道标注与提示、录制计时/电平、结束生成约 10.2 秒 / 960 KB 可播放 WAV 并自动载入、选择类型提交任务与结果返回均通过；更新弹窗、提示条、进度/失败遮罩通过模拟状态验证，`POST /api/update/apply` 在 git 源码目录返回 400 中文指引，重启助手在模拟端口上成功结束旧 uvicorn 并拉起新版本进程。
- 「录音后鉴定」支持远程算力（整文件上传），实时 `/ws/mic` 仍仅本机；虚拟通道名称取决于声卡驱动与 Windows 声音设置；WAV 为单声道 16-bit（48 kHz 回退默认），若需原始多声道/更高位深请用系统录音或声卡内录软件保存后上传。
- 真实便携版/安装版的完整升级链路需在 v1.34.0 正式发布后由旧版本首次在线升级时最终确认；跨越依赖大版本升级仍需按发行说明重新运行安装/引导脚本。

## [1.33.0] — 2026-12-28

### 新增

- **真假切换分段审阅（`core/segment_review.py`）**：针对有些 AI 假唱会在同一场演出中与真人真唱来回切换，新增 `result["segment_review"]`（版本 1），只读取既有 4.04 s 重叠窗 / 1 s 步长时间轴，投影到 1 Hz 序列后用带滞回的状态机划分「假唱候选段 / 真唱候选段 / 不确定段」。判定 `mixed=True` 需同时满足：两类候选段均 ≥8 s、单段 ≥6 s、平均概率差 ≥20 个百分点、高疑段峰值 ≥68% 且低疑段谷值 ≤32%，且至少交替一次；输出分段表、切换事件（边界不确定约 ±2 s）、每段 ≤10 s 的悬浮窗预览切片（链接父任务 `evidence-clip`）、各段统计与完整局限。**不修改整片 P(AI)、置信度、判决、主证据链、AV 五分量或同曲判定。**
- **真唱候选版 / 假唱候选版双版本独立复检（`app.py`）**：
  - 仅对 `mixed=True` 的父任务提供 `POST /api/jobs/{id}/segment-review/run`、`GET /api/jobs/{id}/segment-review`。后台线程 `_segment_worker` 按原时间顺序分别截取并拼接同类候选段（视频：trim/atrim + concat 输出 H.264/AAC MP4；音频：atrim + concat 输出 44.1 kHz 立体声 WAV），各自建立独立子任务目录并用完整 `process_file`（或远程算力 `run_remote_file_job`）重跑检测，产出各自独立 `result.json`、完整报告页与证据切片。
  - 子结果写入 `segment_version_of`（父任务、版本键、来源片段、±2 s 边界说明）；父结果每个版本写入 `view`（子任务 P(AI)、置信度、判决、摘要、最多 5 条高亮与子任务完整 `evidence_clips`、独立报告/JSON 链接），父 `result.json` 原子持久化并带 Windows 并发读占用重试。
  - 私有部署（非 `PUBLIC_MODE`）在整片检测完成后自动后台启动双版本；公开体验版默认不自动跑，可显式点击生成。运行中版本返回实时进度；服务重启或线程异常后的遗留 `queued/building/running` 明确标为中断错误并可一键重跑。历史任务列表隐藏子任务，删除父任务级联删除所有子版本及切片目录；`force=true` 可清理旧版本重新生成，运行中返回 409。
  - 打印报告 `_render_report_html` 新增「真假切换分段审阅（v1.33）」与「双版本独立复检」章节，含分段表、切换事件、各版本独立结论、证据切片下载链接、独立报告链接与局限。
- **结果页交互（`static/app.js` + `static/styles.css`）**：
  - 新增「真假切换分段：真唱与假唱候选分开独立鉴定」模块与报告目录条目「真假切换 / 分段审阅」；展示分段色带（真唱候选绿 / 假唱候选红 / 不确定灰，点击候选色块直接悬浮窗试听或看预览）、切换点时间芯片、统计卡、分段明细表与每段 ±2 s 边界不确定性。
  - 两张独立版本卡片展示后台进度条（等待、拼接、排队、独立复检、完成/失败）、独立结论与 P(AI)、置信度、摘要与高亮证据；**每个版本自己的证据切片**各自独立悬浮窗播放/观看，右侧旁注使用该版本自己的 `evidence_clips.groups`（用 `live::` / `ai::` 前缀避免与父报告 G1/G2 冲突），不会混用父任务的时间窗与注释。
  - 每 1.5 s 轮询局部替换分段模块而不整页重绘；「重新生成两版」带确认；子版本独立报告页顶部显示来源横幅与「返回父报告」入口，并不再嵌套下一层分段模块；非混合任务显示紧凑「未检出明确真假切换」说明。
- **测试**：新增 `tests/test_segment_review.py` 12 项（交替切换、滞回、短尖峰忽略、低对比差与中性波动不拆、短素材不可用、预览切片位于段内、纯音频无视频 URL、不确定性字段与边界文案）；新增 `tests/test_segment_api.py` 4 项（真实 FFmpeg 音频拼接、空片段拒绝、双版本独立生成/独立分组/隐藏子任务、重启遗留状态识别）。

### 修复与边界

- 修复 `_start_segment_review` 未把父任务加入 `_SEGMENT_ACTIVE` 导致重复启动、运行中子版本被误判为服务重启中断的问题；修复 Windows 并发读取 `result.json` 时 `os.replace` 可能抛 `WinError 32` 的后台持久化失败（30 次短退避重试）；修复工作线程异常后子版本卡在 `building` 的状态收尾。
- 该模块是统计性定位与复核入口：4.04 s 窗叠加 1 s 步长使切换边界仅能定位到约 ±2 s；低疑段不等于已证实真人真唱（高风险 AI 可规避、清唱不等于真唱），高疑段也不等于司法认定；拼接结果在拼接口可能有窗边界、节奏与混响跳变，不等同连续现场原声；所有子版本切片时间以子版本内部时间为准。整片 P(AI)、置信度、判决、主证据链、模型权重、阈值、AV 五分量与同曲判定保持不变。

## [1.32.0] — 2026-12-28

### 新增

- **Windows 一键整合安装包**：新增 `scripts/build_oneclick_package.py`，生成约 76 MB 的 `VoiceTrace-OneClick-Setup.zip`（完整源码 + `安装到D盘并创建快捷方式.bat` + `安装说明.txt` + SOFIA / MediaPipe 必需小模型 + 多镜像下载器）；新增 `安装到D盘并创建快捷方式.bat`、`scripts/oneclick_readme.txt`。GitHub Actions 与 Gitee 发行版同步发布。
- **自动安装到 D 盘并保持关闭即停服**：`scripts/oneclick_windows.ps1` 新增 `-InstallDir`（默认存在 D 盘且可用空间 ≥20 GB 时安装到 `D:\VoiceTrace`）、`-NoLaunch`、`-NoShortcut`；先把源码复制到目标目录（保留已有 `.venv` / `models` / `tools` / `.cache`，并复制整合包自带的 SOFIA / MediaPipe 小模型），再调用安装脚本；在线安装同样编译 `声鉴VoiceTrace.exe` 并让桌面快捷方式指向该 exe。`scripts/portable_launcher.cs` 同时支持便携版 `runtime\python\python.exe` 与在线版 `.venv\Scripts\python.exe`。
- **模型下载器重写（`scripts/fast_download.py`）**：
  - 并发探测 `hf-mirror.com`、`hf-mirror.net`、`aifasthub.com`、`huggingface.co` 等镜像，只使用返回 200/206 的可用源；任一镜像故障、重定向过期、忽略 Range 或返回异常都不再中断整次下载。
  - 大文件按 8 MB 分块并发，每块写入 `.vtdl/NNNNN.part`，断网重跑只补缺块；拼装后校验总大小再原子替换目标文件。
  - 新增 `models/.download_manifest.json` 记录已确认文件大小，重跑可直接校验跳过，并识别大小不符的截断/损坏旧文件重新下载。
  - 新增多 URL 断点续传通用函数 `fetch_url`，供引导资源包、SOFIA 与 RawNet 权重使用。
- **小模型引导资源包与缺失判断修复**：新增 `scripts/build_bootstrap_assets.py` 生成 `VoiceTrace-Bootstrap-Assets.zip`（SOFIA 4 个文件 + MediaPipe 模型，约 72 MB）；`scripts/setup_models.py` 优先从 Gitee/GitHub 发行版获取，避免直连 `raw.githubusercontent.com` 与 `storage.googleapis.com`；修复 SOFIA 文件下载完成后仍被计入 `missing` 导致脚本错误返回 1 的问题；下载结束统一做本地真实核对；保留 `sofia()` / `mediapipe()` 兼容旧调用；`scripts/fetch_rawnet.py` 改用引导包 + 多 URL 断点续传。
- **Python / pip / FFmpeg 多源回退（`scripts/setup_windows.ps1`）**：Python 3.12 安装包依次尝试华为云镜像、淘宝 npmmirror、python.org 并校验数字签名，失败再回退 winget；pip 依次尝试清华、阿里云、中科大、官方 PyPI；新增 `imageio-ffmpeg==0.8.2` 依赖并优先复用其自带静态 `ffmpeg.exe`，不再依赖 `gyan.dev` 单一下载；安装完成后自检依赖与模型。
- **测试**：新增 `tests/test_fast_download.py` 5 项（不访问外网）：Content-Range 解析、分块范围覆盖、坏镜像回退与清单跳过、截断旧文件重下、多 URL 断点续传；全套 **184 项** Python 单测通过。

### 边界

- 本版仅改安装/下载链路与分发方式，不修改任何模型权重、综合概率融合公式、评分阈值、AV 五分量与同曲五维/判定；在线网页版仍暂不提供。

## [1.31.0] — 2026-12-28

### 新增

- **战术性破绽边界修正（不改任何模型权重、评分公式、阈值、AV 五分量、综合概率与同曲判定）**：针对“有些 AI 假唱会故意漏出破音、走音、沙哑、喘息、笑场、微小瑕疵或战术性停顿，用来伪装真人”。
  - 新增 `core/tactical_flaw.py`：定义 `TACTICAL_FLAW_BOUNDARY`（`available/True`、`label="战术性破绽 ≠ 真唱"`、不参与评分的 `proof_note` 与规则文案）；`is_tactical_flaw_prone(title, detail)` 用正则识别局部破音/走音/沙哑/瑕疵/小失误/笑场/喘气/自然抖动/轻微不稳及“故意破音/改错”等表述，并排除含“不能作为/不等于/并非…证据/请勿把”的否定边界句；`mark_tactical_prone(item)` 将命中条目设 `tactical_prone=True`、写 `tactical_note`、把排序强度上限压到 `0.08`，不改任何概率或评分。
  - `annotate_tactical_flaw_result(result)` 遍历顶层 `explanations.for_real`、各辅助模块 `explanations.for_real`、画面 `against_ai` 与修音 `against`，标记 `tactical_prone` 条目；顶层 `for_real` 重排为非战术条目在前；结果 JSON 新增 `tactical_flaw`（`applies`、`prone_count`、`prone_items[:12]`、`scoring_impact="none"` 等）；纯音乐 `applies=False`。
  - `split_tactical_observations(items)` 把真人侧线索拆为核心线索与易被战术模仿的观察，供打印报告和前端分区。
  - `core/scoring.py`：`build_explanations.add()` 写入 `for_real` 前调用 `mark_tactical_prone`，并拆出 `core_real` / `prone_real`；AI 高疑、AI 疑似、不确定与真人倾向三类摘要均不把 `tactical_prone` 条目计入真唱反证，有观察项时追加“另有 N 条局部破音/小瑕疵/自然表象观察：属于容易被 AI 战术模仿的破绽，只作观察记录，不计入真唱反证”；非纯音乐 `limitations` 统一追加“战术性破绽不是真唱证据”及完整规则；`finalize_result` 在 `build_explanations` 后调用 `annotate_tactical_flaw_result`。
  - `core/evidence_clips.py`：`_side_label(side, tactical_prone=False)` 对观察项返回“观察（易被战术模仿）”，对 `for_real` 返回“支持真人侧线索”；证据记录与组内成员携带 `tactical_prone` / `tactical_note`，切片 URL 仍保留可回放。
- **结果页、打印报告与互动辨假联动**：
  - `app.py::_render_report_html` 将 `for_real` 拆为真人侧核心线索与观察项；核心线索标题改为“支持「真人 / 自然演唱」的线索（旁证，非定性）”，观察项集中到“易被 AI 战术模仿的局部破绽（观察，不计作真唱证据）”；报告新增琥珀色战术性破绽提示卡并声明不参与评分。
  - `static/app.js`：证据链真人侧理由只取非 `tactical_prone` 条目（前 8 条），观察条目单独展示（前 6 条）并加“观察 · 易被战术模仿”标记与 `tactical_note`；结果页新增 `tacticalHtml` 琥珀提示横幅与右栏 `.tactical-obs-box` 观察区；优先复核只用核心真人侧线索；时间轴将 `tactical_prone` 单列为中性观察色，证据块计数显示“疑/真/观”，图例说明绿=真人侧线索且局部破绽不计作证据；悬浮窗旁注保留 `tacticalProne/tacticalNote` 并加虚线观察标记；首页新增“战术性破绽 ≠ 真唱”提示；听看页 `GUIDE_MYTHS` 增至 8 条“八个常见误判”；技术页新增边界特别提醒；互动辨假 T10、破音卡与 `INTERACT_DEEP` 新增“高频 07 · 战术性破绽”专题卡（破绽前后 3–5 秒生理链/恢复成本、换任务是否复现、是否同位置模板重复且秒回完美参数），新增两条分支，误读增至 8 条“AI 只会唱得完美，不可能有破音和小瑕疵”，记录器状态改“正常 / 未见异常”。
  - `static/styles.css`：新增 `.tactical-alert`、`.reason-tactical-chip`、`.reason.is-tactical-observation`、`.reason-tactical-note`、`.tactical-obs-box/head`、`.ev-ann.is-tactical-observation`、`.ev-map-dot.tone-neutral`。
- **文档与版本**：`core/config.py` 升 `1.31.0`，`static/index.html` 资源查询串同步 `?v=1.31.0`；新增 `docs/UPGRADE_PLAN_v1.31.md`。

### 验证

- 新增 `tests/test_tactical_flaw.py` 6 项（边界文案；命中局部破绽；不命中统计/否定/空文本；只标 `for_real` 且强度 ≤0.08、模块同步与重排；纯音乐 `applies=False`；`build_explanations` 摘要不把战术条目计入真人侧证据且 `limitations` 含边界）。全套 **179 项** Python 单测通过；`node --check static/app.js`、`py_compile` 通过。
- 真实 GPU 端到端：缓存视频 `data/jobs/24087f542c30/source.mp4`（18.6 s 歌曲）任务 `9ebe4d2cb789` 完成，综合 `P(AI)=55.68%` 与 v1.30 基线一致；`tactical_flaw.available=true`、`prone_count=0`（该样本无局部破绽文本，属正常）、`explanations.limitations` 含“战术性破绽不是真唱证据”；打印报告注入“尾音轻微破音后自然恢复”验证提示卡与观察区分区生效。
- 边界：`is_tactical_flaw_prone` 是解释文本分级规则，不是声学破音检测器，不自动判断破音是否 AI 故意演；只将易被战术模仿的观察项降级为不计分旁证，模型权重、评分公式、阈值、AV 五分量、综合概率与同曲判定全部不变。

## [1.30.0] — 2026-12-28

### 新增

- **清唱 / 无伴奏边界全链路修正（不改任何评分）**：针对“有些 AI 支持清唱、可去除伴奏，所以清唱不等于真唱”。
  - `core/singing.py` 新增 `estimate_accompaniment_ratio(mix, vocals)`：在 Demucs 分离后用均方能量估计伴奏占比 `ratio = clip(1 − var(vocals)/var(mix), 0, 1)`；静音/过短/非有限值返回 `None`。`separate_vocals` 返回新增 `accompaniment_ratio`。
  - 新增 `summarize_accompaniment(ratio)`：`≤0.10` 为“疑似无伴奏 / 清唱”，`0.10–0.22` 为“伴奏能量偏弱（可能清唱 / 轻伴奏）”（两者 `likely_vocal_only=true`），`>0.22` 为“检测到伴奏能量”；所有档位均附“清唱/无伴奏只说明缺少伴奏掩蔽，不等于真唱：部分 AI 可以直接生成干声、去除伴奏或重新渲染人声”的边界说明。`None` 为“无法估计伴奏占比”。
  - `core/pipeline.py` 在歌曲路径成功分离人声后写入 `result.content.accompaniment` 并发出一条“伴奏能量估计 X%（仅提示，不计分）”进度；不写入模型分数、不改 `score / verdict / confidence / av_score / same_song`。
  - `core/scoring.py` 歌曲局限统一加入“无伴奏不是真唱反证”；检测到 `likely_vocal_only` 时追加清唱/无伴奏提示，明确仅依据 Demucs 能量估计、不参与评分或判决；低分区文案改为“也可能是清唱但同样可能来自能输出干声或去除伴奏的 AI”。`core/pitch.py` 修音局限与复核建议同步改为不要把 AI 生成或去伴奏后的清唱当真人证据。
  - 结果页（`static/app.js` + `static/styles.css`）：当 `content.accompaniment.available && likely_vocal_only` 时在 verdict hero 后显示琥珀色 `.acapella-alert` 横幅，显示伴奏能量估计、不等于真唱与不参与评分；旧任务无该字段不显示、不报错。打印报告新增同主题提示卡，报告页脚增加清唱边界说明。
  - 全站口径同步：首页、听看辨别、互动辨假、技术原理页增加“清唱 / 无伴奏 ≠ 真唱”提示；`GUIDE_MYTHS` 与互动页常见误读各新增“清唱、没有伴奏像/就是真人”（误判/误读总数改为 7）；互动辨假 T05 改为“请他不带伴奏清唱一句（不能直接当真人证据）”，重写 brief/watch/human/ai/caution，明确 AI 可输出干声或去除伴奏，清唱完美/不完美都不能单独定性。
  - **顺带修复**：`_get_demucs()` 加载时临时固定 `torch.float32` 并显式把模型转为 float32，修复其他模型加载器改动全局默认 dtype 后 Demucs 报 `float vs BFloat16` 导致“人声分离不可用”、歌曲走混音路径且伴奏提示丢失的问题。
- **结果页阅读体验**：
  - 新增「优先复核 / 先看这几条」区块（`quickReviewHtml`）：取 `reasonsAi` 前 3 条 + `reasonsReal` 首条，展示编号、立场 chip、切片时间、标题、详情，并提供「悬浮窗回放」（触发对应切片按钮打开悬浮窗）与「在证据链中查看 ↓」（滚动到对应证据并闪烁高亮）。
  - `#reportNav` 底部新增阅读进度条 `#reportProgress`，随 `scrollY / (scrollHeight − innerHeight)` 更新；当前目录项维护 `aria-current="page"`，横向滚动时自动把活动项居中。
  - 结果页导出 JSON、打印/存 PDF、复制结论、检测新文件等按钮补 `title` / `aria-label`，窄屏隐藏文字后仍可访问。
- **全局界面与交互细节**：
  - 新增 `.skip-link`（跳到主内容）、`#backToTop`（滚动超过 560 px 显示，平滑回顶并把焦点交回当前导航项）；顶栏滚动后加 `is-scrolled` 阴影态；导航维护 `aria-current`。
  - 互动辨假记录器新增筛选条（全部 / 只看未测 / 只看异常 / 只看待复核）与空态提示；筛选状态与自动保存/清空/导入联动，隐藏空分组。
  - `:focus-visible` 焦点环、`prefers-reduced-motion` 降动效、`@media print` 隐藏应用外壳/悬浮按钮/跳过链接；静态资源升级到 `?v=1.30.0`，首页 eyebrow 为 `v1.30`。
- **升级方案文档**：新增 `docs/UPGRADE_PLAN_v1.30.md`。

### 测试与验证

- 新增 `tests/test_accompaniment.py` 6 项（能量比 0/0.9、静音与空输入、`summarize_accompaniment` 三档阈值与边界、`None`）；全套 **173 项** Python 单测通过；`node --check static/app.js` 与 `py_compile` 通过。
- 真实 GPU 端到端（缓存视频 `data/jobs/24087f542c30/source.mp4` 18.6 s 歌曲）：人声分离成功，综合 `P(AI)=55.68%` 与 v1.29 基线一致；`content.accompaniment={"available":true,"level":"vocal_only_suspected","accompaniment_ratio_pct":6.1,...}` 落库；`explanations.limitations` 包含清唱/无伴奏提示与“不参与评分或判决”；此前一次未修复时该样本因 Demucs dtype 报错回退混音得到 46.14%，修复后恢复 55.68%。
- 浏览器验收：首页新增清唱提示与 `#backToTop` 出现；结果页（旧任务 `4ce382c0b763`）优先复核 4 项、悬浮窗回放打开切片 `00:10.0–00:15.6`；新任务 `cd8302262d43` 展示清唱横幅（伴奏能量约 6.1%）与页脚边界；互动页筛选与 T05 文案、常见误读提示正常。

### 边界

- 清唱/无伴奏提示仅依据 Demucs 分离能量代理，不是音乐检测或音源识别，受分离误差、混响、和声、重编码影响；**只作说明，不参与评分、置信度、判决，清唱/无伴奏不等于真唱，也不能作为公开指控或网暴依据**。
- 本轮不修改任何模型权重、评分公式、AV 五分量、综合概率阈值、同曲鉴定五维与判决；低显存分阶段加载、模型下载校验、同曲独立打印报告、在线网页版、数据库对比法等仍保留路线图。

## [1.29.0] — 2026-12-28

### 新增

- **报告可读性与导航（纯前端 + 打印报告）**：结果页新增吸顶报告目录 `#reportNav`（总览 / 互动记录 / 疑点时间轴 / 证据链 / 决策明细 / 模型曲线 / 声学专项 / 画面与声画 / 多模型 / 多维取证 / 频谱与元数据 / 逐窗表），点击平滑滚动并随滚动自动高亮当前章节，离开结果页自动清理监听与悬浮窗。
- **疑点时间轴总览**：结果页新增「整首哪里最值得先听」时间轴面板——上轨为模型融合 `P(AI) ≥ 78%` 的连续高疑时段（4.04 s 窗、重叠合并、最大间隙 0.25 s），下轨为 `evidence_clips.groups` 去重后的证据切片，自动分层避让重叠；按成员立场着色为疑点/反证/混合/中性；每个证据块本身是 `.ev-clip-btn` 按钮，点击直接复用右下角悬浮窗播放器并旁注该组全部疑点/反证。无高疑段或无切片时给出空态说明；最多展示最早 24 组（其余在证据链查看）。
- **互动辨假 2.0（`#/interact` + `core/interaction_record.py` + `/api/jobs` + 打印报告）**：
  - 记录器头部新增四格统计（已测 / 记录异常 / 待复核 / 完成层数）与分级判读提示；新增「下载 Markdown」「备份 JSON」「导入备份」「复制记录」「清空重记」「带到检测台并附带记录」「只上传原文件去检测」。
  - 记录自动保存 `localStorage`（`vt_interact_record_v1`，含 `created_at/updated_at`）；「带到检测台」写入 `vt_interact_pending_attach_v1` 并回到首页显示待附带卡片（可移除），上传时作为可选文件字段 `interaction_record` 一并提交。
  - 后端 `normalize_interaction_record`（schema `voicetrace.interaction.v1`，最多 100 项、备注最多 6000 字符、状态白名单、上传上限 256 KB）**不信任客户端伪造的 `summary`**，全部统计按 `items` 重算；非法 JSON/超限/格式错误返回 400 并清理本次任务目录；任务结果写入 `result["interaction_record"]` 并回写 `result.json`，旧任务由 `_load_result_from_disk` 自动补挂；`/api/jobs` 列表摘要增加 `has_interaction_record` / `interaction_abnormal`。
  - 打印报告新增「互动辨假记录（附带 · 仅作线索，不计分）」章节：统计、分级提示、逐层表、异常项、观察备注与免责声明；结果页同步显示附带互动记录卡片，复制结论附带互动记录摘要。互动记录始终只作线索，不改任何模型分数或判决阈值。
- **可复现评测脚本（`scripts/benchmark.py` + `benchmarks/README.md`）**：支持 `--manifest labels.json` 或 `--root DIR --labels labels.csv`（`path,label[,group]`，`label ∈ ai|real`），逐样本调用 `core.pipeline.process_file` 完整流水线（独立工作目录，默认清理、`--keep-workdirs` 保留）；输出 JSON 与 Markdown（阈值 50% / 65% 混淆矩阵、准确率、AI 召回、真人特异度、平衡准确率、ROC AUC、Brier、均值、逐样本表、误判/失败清单；少于 20 条可评分样本醒目标注「探索性小样本，没有统计效力」）。不内置第三方数据，不以脚本替代对外口径。
- **首页与流程文案收敛**：Hero 文案更新为「双旗舰 + 二十余项可解释旁证 + 视频声画 + 证据切片 + 时间轴 + 互动记录附带」，版本标 `v1.29`；首页 8 阶段流水线修复重复 `07`：解码元数据 → 内容理解路由 → 人声分离 → 多模型滑窗 → 声学与生理旁证 → 画面与声画旁证 → 证据切片与疑点时间轴 → 证据融合与论证。
- **升级方案文档**：新增 `docs/UPGRADE_PLAN_v1.29.md`（现状审计、短板优先级、v1.29 范围、明确不做项、验证计划与路线图）。

### 测试与验证

- 新增 `tests/test_interaction_record.py` 10 项（规范化重算、忽略伪造 summary、l0 异常不计异常层、跨层 tone/verdict、未知状态归一、畸形输入、截断幂等、Markdown、空 dict）与 `tests/test_benchmark.py` 6 项（阈值/AUC/Brier、错误与无法评分排除、空分数、manifest/CSV、假 analyzer、保留工作目录、Markdown）；全套 **167 项**通过，`node --check static/app.js` 与 `py_compile` 通过。
- 真实 API/GPU 端到端：上传缓存视频 `data/jobs/24087f542c30/source.mp4` 并附带 4 项互动记录（伪造 `summary={tested:999,abnormal:0,completed_layers:6}`）→ 任务完成，结果内 `interaction_record.summary` 正确重算为 `tested=4, abnormal=2, completed_layers=3, abnormal_layers=2`；`/api/jobs` 摘要 `has_interaction_record=true, interaction_abnormal=2`；打印报告包含附带章节、备注、异常项与「仅作线索，不计分」。
- `scripts/benchmark.py --manifest` 默认真实流水线单样本冒烟：缓存视频 `24087f542c30/source.mp4`（标 `ai`）输出 `P(AI)=55.68%`、`verdict_key=inconclusive`、46.2 s 内完成分析（总耗时 67.15 s 含模型加载），Markdown 醒目标注「可评分样本少于 20 条，没有统计效力」；该样本在 50% 阈值命中、65% 阈值未命中，仅验证脚本可运行，不作准确率声明。
- 浏览器验收：结果页目录锚点滚动与高亮、疑点时间轴 7 组证据块（高疑段 0 段空态）、点击证据块打开 `#ev-float-win` 悬浮窗并显示 1 条同片注释；互动页统计、自动保存、Markdown/JSON 导出、清空后导入恢复、复制、带到检测台、首页待附带卡片与移除全部通过。

### 边界

- 本轮为界面/流程/评测工具升级，**不修改任何模型权重、评分公式、AV 五分量、综合概率阈值、同曲鉴定五维与判决阈值**；互动记录与时间轴条形均只作线索/入口，不构成概率高低或公开指控依据。
- 低显存分阶段加载/显存释放、模型下载固定 revision/SHA-256/镜像健康检查、同曲鉴定独立打印报告、在线社区版、数据库对比/参考音频库、插件后端/leaderboard 等仍保留在路线图，未在 v1.29.0 实现。

## [1.28.0] — 2026-12-28

### 新增

- **廉价 AI 声学机械感旁证（音频，`core/mechanical_feel.py` → 流水线/实时麦克风 `mechanical_feel`，只作旁证不改分）**：针对「廉价的 AI 假唱，人声机械感比较重，是比较好分辨的」。把听感上的电子味、金属味、机器人味拆成三条可解释声学线索，纯 numpy/librosa 计算，不新增模型权重，只分析前 60 秒、16 kHz 单声道，有效浊音 ≥2.0 s / ≥30 帧才适用。三个分量：
  - **① 声码器式高频谐波纹理（权重 0.40，`vocoder_texture`）**：2–7 kHz 四阶 Butterworth 带通，在 10 ms 浊音帧上用 512 点窗按当前基频周期做分数延迟归一化自相关，取逐帧 HF-HNR（dB）中位数；同时计算 2–7 kHz 谱平坦度中位数。`hnr_cue = clip((HNR−4.5)/(9.5−4.5),0,1)`，`flat_cue = clip((0.016−平坦度)/(0.016−0.008),0,1)`，`tex_cue = 0.55×hnr_cue + 0.45×flat_cue`，`comp1 = clip(50+42×tex_cue,5,95)`；自然反向扣分 HNR≤4.5 dB 且平坦度≥0.018 扣 7、仅一项满足扣 3。帧级事件要求（HNR≥6 dB 且平坦度≤0.016）或（HNR≥4.5 dB 且平坦度≤0.010），且 `tex_cue≥0.25`。历史校准：28 段真人分离人声 HNR 中位 −12–+4 dB、平坦度 0.021–0.18；合成声码器机器人 9.3–10.0 dB、0.0003–0.0066。
  - **② 音高 / 颤音机械规整（权重 0.34，`pitch_vibrato_rigidity`）**：0.8 s 窗 / 0.4 s 步；窗内浊音占比 ≥0.92 且相邻 10 ms 帧最大音高跳变 ≤1.2 半音；F0 先做 7 帧（70 ms）滑动平均压低 torchcrepe 追踪抖动，再线性去趋势并做 4–8 Hz 正弦拟合，得到频带能量占比、拟合纯度与深度。颤音窗 = `band_ratio≥0.45 且 depth_st≥0.10 半音`，平直窗 = `band_ratio<0.25`。固定振动 LFO 线索：颤音窗 ≥4，覆盖率 0.55→0.90 与纯度 0.72→0.82 各映射 0–1 后相乘；平直零微扰线索：平直窗 ≥3，残差中位 12→4 音分与残差≤12 音分窗占比 0.30→0.80 各映射 0–1 后相乘；`pitch_cue=max(vib_cue,flat_cue)`，`comp2 = clip(50+42×pitch_cue,5,95)`。自然反向扣分：平直残差中位 ≥20 音分扣 5，或颤音纯度 ≤0.70 扣 3。事件 `synthetic_vibrato`（纯度 ≥0.78 合并）与 `flat_pitch_micro`（残差 ≤12 音分合并）各最多 8 条。
  - **③ 力度 / 包络机械规整（权重 0.26，`envelope_rigidity`）**：100 ms（1600 采样）RMS 能量、10 ms 帧移；活跃门限 `≥max(0.001, 0.03×P92)`，取连续 ≥0.50 s 段并两端各裁 0.12 s；dB 包络减去 31 帧（≈0.31 s）居中滑动均值，残差稳健标准差即 `ripple_db`（`1.4826×MAD`）。`env_cue = clip((0.35−中位微起伏)/(0.35−0.10),0,1)`，`comp3 = clip(50+42×env_cue,5,95)`。自然反向扣分：微起伏 ≥0.80 dB 扣 7、≥0.50 dB 扣 4；微起伏 ≤0.15 dB 的持续段生成 `flat_envelope` 事件。历史校准：真人 0.91–2.88 dB，合成机器人 0.031–0.093 dB。
  - **融合与门槛**：可用分量按剩余权重归一得 `raw`；`conf = clip(0.68 + 0.14×min(1, 有效浊音秒/20) + 0.08×min(1, 可测长音窗数/20), 0.68, 0.90)`，仅单分量可用时 `conf×0.88`；`score = 50 + (raw−50)×conf`。强旁证：`raw≥64` 且（至少两个分量 ≥62，或单分量 ≥84）、可疑秒数 ≥1.0 s、有效浊音 ≥3.0 s；弱疑点：`raw≥56` 且至少一分量 ≥62、可疑秒数 ≥0.6 s、有效浊音 ≥2.5 s；弱疑点封顶 63.5、非疑点封顶 55；自然模式需 `score≤48` 且反向自然证据成立（至少纹理或包络有自然反证；音高分量需有自然反证、不可用或分量分 <62）。事件最多 16 条，先按事件类型轮转保留（每类先取最长事件，避免同类型大量短窗挤占其他已检出线索），再按时长/起点排序。
  - **边界**：只测声学纹理/音高颤音/力度包络，不是呼吸或声带生理测量；**高级神经声码器可以加入气声、颤音漂移与力度微动态来伪装，未检出不能反推真人**；强降噪、去齿音、压缩/限制器、修音、EQ、低码率、MIDI/合成器与 Demucs 分离人声也可能制造过纯纹理、规整颤音或死平包络；说唱、短音与大量停顿会让分量不可用并收缩置信度。只作旁证，不改写 AV 五分量、声画置信度、综合 AI 概率、同曲五维评分与任何判决阈值，所有疑点需回放切片核对。
- **接入与展示**：`core/pipeline.py` 在 `accent_tone` 后接入主流程与实时麦克风；`core/scoring.py` 增加证据链（`for_ai` 前 3 条 ×0.58，`for_real` 前 2 条 ×0.40，`source_key="mechanical_feel"`）与 v1.28 局限；`core/evidence_clips.py` 新增「廉价 AI 声学机械感」scope 并遍历顶层 `mechanical_feel`；`app.py` 打印报告新增 `mechanical_html` 辅助块与最多 16 行「声学机械感事件表」（带切片链接）；`static/app.js` 结果页新增 `mechanicalFeelBlock` 面板（三分量条、指标卡、事件表含切片链接、`for_ai`/`for_real`、局限）、顶部「声学机械感」chip、复制结论；科普页新增第 20 条「听 · 廉价 AI 机械感」；互动辨假页新增「先听一层机械感」提示；技术原理页新增 v1.28 完整公式/阈值/校准/边界；顶栏版本号 v1.28。

### 测试与验证

- 新增 `tests/test_mechanical_feel.py` 9 项纯 numpy 合成测试（版本/阈值、不可用、短音频、静音、固定正弦颤音机器人强疑点、平直音高机器人强疑点、自然合成对照、结构卡片、部分分量不崩）；全套 **151 项** Python 单测通过（原有 142 项 + 本轮 9 项），并在 `torchcrepe` 与回退 `librosa.pyin` 两条 F0 路径下各复跑全套 151 项均通过（pyin 下 `ROBOT_VIB` 84.2 / 纯度 0.857、`ROBOT_FLAT` 84.2、`NATURAL` natural 47.9 / 纯度 0.735、音高分量 56.2、events=0；三类事件均保留）。
- 合成样本：`ROBOT_VIB` → suspicious 83.2 / raw 90.7 / conf 0.814（HF-HNR 9.44 dB、平坦度 0.00657、颤音 14/14 覆盖 100% 纯度 0.812、微起伏 0.093 dB、三分量 91.7/88.6/92.0、16 事件）；`ROBOT_FLAT` → suspicious 84.2 / raw 92.0（HF-HNR 10.04 dB、平坦度 0.00026、平直窗 4、残差 2.44 音分、微起伏 0.031 dB）；`NATURAL` → natural 45.2 / raw 44.4（HF-HNR −2.21 dB、平坦度 0.476、微起伏 1.238 dB、events=0）。
- 历史 28 段缓存真人分离人声（14.2–50.1 s）全部 `natural`（score 44.3–45.2，events=0）。真实视频 `data/jobs/24087f542c30/source.mp4`（18.6 s）完整流水线回归：综合 AI 概率 55.68%、AV 52.5%、声画置信度不变；`mechanical_feel` → natural 44.5（HF-HNR −0.3 dB、平坦度 0.067、微起伏 1.01 dB、events=0），无异常事件进入证据链；`node --check static/app.js` 与 `py_compile` 通过。

### 边界

- 本模块不新增模型权重，不改模型、AV 五分量、声画置信度、综合 AI 概率与同曲五维/判定，不能单独定性；阈值来自真人分离人声与合成声码器样本的小样本工程校准，尚无确认 AI 阳性直播样本校准强/弱门槛。只分析前 60 秒；高级 AI 可伪装得自然，未检出不能证明真人；强降噪/压缩/修音/低码率/合成器也可制造类似规整；所有疑点必须回放切片人工复核。

## [1.27.0] — 2026-12-28

### 新增

- **舞台动作—气息稳定性与高音表情旁证（视频 + 音频，`core/stage_effort.py` → `av_sync.stage_effort`，只作旁证不改分）**：针对三条现场观察线索——「动作浮夸、大幅度、频繁多动，气息/音高/响度却异常平稳」「高位头声/高音区时真人通常紧闭双眼、眼周与面颊参与吃力，假唱只是装样子：平脸无表情、只皱眉而眼周不协同、或只有嘴张」「正常歌手会尽量少动减少气息失误，高难段却不收敛动作」。纯 numpy 复用 MediaPipe 478 点人脸框/倾角/眼裂/表情 blendshape 与 100 Hz 音高/响度，不新增模型权重。三个分量：
  - **① 大幅动作 × 气息异常稳定（权重 0.45，`motion_breath_stability`）**：2.4 s 窗 / 0.8 s 步，仅统计有效演唱窗（活跃 ≥1.0 s 且占比 ≥40%、人脸覆盖 ≥60%）。动作强度 0–100 由 0.18 s 平滑后头部中心平移速度 P75（0.020→0.180 帧宽/s，42%）、相对窗中位 2D 半径 P90（0.010→0.090，28%）、`roll` P95−P5（0.030→0.220 rad，18%）、`log(face_w_px/中位)` P95−P5（0.015→0.120，12%）合成；气息稳定度剔除音高跳 ≥1.0 半音换音过渡前后 0.30 s 后，对音高与响度各减 0.90 s 居中滑动平均，取残差稳健标准差（MAD×1.4826）：音高慢漂移 0.10→0.55 半音、响度 0.25→1.40 dB 各映射 1→0（55%/45%）。可疑窗 = 动作 ≥56 且稳定度 ≥72；单窗严重度 `clip((M−0.45)/0.40,0,1)×clip((S−0.60)/0.35,0,1)`；`comp1 = 32 + 63×[0.60×clip((susp_ratio−0.10)/0.45,0,1) + 0.40×max_sev]`，无可疑窗封顶 40；间隔 ≤0.6 s、时长 ≥0.8 s 合并为 `motion_breath_mismatch` 事件（带运动/稳定度/漂移读数与切片）。
  - **② 高难段动作不收敛（权重 0.30，`high_demand_non_retraction`）**：用活跃浊音音高分布自动定义高难/高音段（P90−P10 ≥4 半音；门槛 `max(P70, 中位+2.0 半音)`，间隙 ≤0.12 s 合并、单段 ≥0.25 s、累计 ≥1.0 s）；高难窗 = 高难帧占比 ≥18%，常规窗 ≤5%。`comp2 = 50 + 45×clip((motion_hi − motion_base − 0.05)/0.30, −1, 1)`；`motion_hi<0.45` 封顶 45、`<0.55` 封顶 55；`motion_hi≥0.55` 且 Δ≥0.05 记不收敛，逐高音段运动 ≥0.55 且高于基线 ≥0.05 生成 `high_demand_motion_nonretraction` 事件。
  - **③ 高音区眉眼—面颊—口颌多通道协同（权重 0.25，`high_note_facial_effort`）**：以「非高难段且持续演唱」为个人常规基线（基线 ≥1.0 s、高难段人脸/表情 ≥0.8 s），逐通道相对基线中位做稳健 z（下限：眼裂 `max(0.10×|中位|, 0.003)`、表情通道 0.06–0.08；截断 ±3；0.12 s 平滑）：闭眼 `z(eye)` 取负（正=眼裂变小）、`eyeSquint`、`cheekSquint`、`browDown`、`browInner`、`jawOpen`。通道可用门槛：常规段 P90−P10 眼裂 ≥0.006、表情通道 ≥0.015；眼裂可用且挤眼/面颊/皱眉至少 2 个可用才评估（避免磨皮/侧脸/关键点退化被当证据）。`z_eye_effort = mean(闭眼, 挤眼, 面颊)`；有吃力参与 = `z_eye_effort≥0.50` 且 [闭眼 ≥0.50 或（挤眼 ≥0.45 且面颊 ≥0.35）]；只皱眉 = 皱眉 ≥0.55 且 `z_eye_effort<0.25`；平脸 = `max(z_eye_effort, 皱眉, 下颌)<0.25`；只有嘴/眉动而眼周不参与 = `z_eye_effort<0.25`（下颌已动）；其余为参与偏弱。只皱眉/平脸/只有嘴张/眼周不参与计可疑；`comp3 = 50 + 30×clip((susp_ratio−0.45)/0.55, −1, 1)`（范围 20–80；可评估高难段 <0.8 s 封顶 55），逐高难段生成 `high_note_effort_missing` / `high_note_brow_only` 事件。
  - **融合与门槛**：可用分量按权重重新归一，分离人声 `conf=1.0`、混音 `conf=0.78`，`score = 50 + (raw−50)×conf`。强疑点：`score≥66` 且（可疑窗累计 ≥1.6 s，或 `comp1≥68` 且 `comp2≥64`/`comp3≥68`，或存在 strong 事件且 `score≥68`）；弱疑点：`score≥56.5` 且（可疑窗累计 ≥0.8 s 或 `comp2≥62` 或 `comp3≥62` 或存在 strong 事件）；`score≤43` →「动作收敛、气息支撑一致（旁证）」，其余封顶 54.5。附 7 条局限（无人体姿态模型、音高/响度慢漂移不是肺活量测量、训练有素歌手/舞者/耳返/压缩修音、高音区不识别真声假声头声、美颜磨皮、表情个体差异、看不到舌/声带/喉位）。
- **接入与展示**：`core/av_sync.py` 在 `high_jump_posture` 后调用并写入 `metrics["stage_effort"]`、指标卡与顶层 `stage_effort`；`core/scoring.py` 增加证据链（`for_ai` 前 3 条 ×0.58×strength、`for_real` 前 1 条 ×0.38×strength，带 `time_ranges`）与 v1.27 局限；`core/evidence_clips.py` 新增「舞台动作—气息稳定性与高音表情」scope 并自动生成切片；`app.py` 打印报告新增 `stage_html` 辅助块与最多 20 行事件表（带切片链接）；`static/app.js` 结果页新增 `stageBlock` 面板（三分量条、指标卡、事件表、`for_ai`/`for_real`、7 条 caveats）、顶部 chip、复制结论，科普页新增第 19 条「看 · 动作与高音表情」，技术原理页新增 v1.27 完整公式/边界说明。

### 测试与验证

- 新增 `tests/test_stage_effort.py` 5 项纯 numpy 合成测试（大幅动作+气息超稳 strong、动作收敛气息自然、无人脸不适用、单音高变化仅分量①、blendshape 退化自动剔除分量③却仍保留指标卡）；全套 **142 项**单测通过（原有 137 项 + 本轮 5 项，纯 numpy 合成，无需 GPU/权重）。
- 真实缓存视频 `data/jobs/24087f542c30`（18.6 s 竖屏、分离人声轨）完整回归：`stage_effort` → **normal 48.3**（13 个有效分析窗仅 1 窗弱可疑，高难段动作 0.529 未达 0.55 门槛；挤眼通道可用、面颊/皱眉退化，`upper_channels_usable=1` 触发眉眼多通道不可评估、不评分，未误报），无异常事件进入证据链，AV 五分量、综合 AI 概率与同曲分数不变。
- `node --check static/app.js`、Python `py_compile` 通过。

### 边界

- 本模块为可解释旁证，不新增模型权重，不改模型、AV 五分量、声画置信度、综合 AI 概率与同曲五维/判定，不能单独定性；阈值来自工程设计与合成场景校准，尚无确认 AI 阳性样本校准强/弱门槛。头动只是上半身/镜头动作代理，看不到肩部/躯干/全身舞蹈；摄像头晃动、裁切、变焦、美颜/磨皮、训练有素歌手/舞者/耳返/强压缩修音、个体表情差异都会造成误判或漏检；音高/响度慢漂移不是肺活量测量；高音区不识别真声/假声/头声，478 点看不到舌头/声带/喉位。所有疑点必须回放原视频切片人工复核。

## [1.26.0] — 2026-12-28

### 新增

- **同曲鉴定：双干声整段自动对齐、时间伸缩拼合与同源判定升级（`core/same_song.py`、`core/same_song_mix.py`）**：
  - 比较上限由 4 分钟放宽到 **6 分钟**（`MAX_COMPARE_SECONDS=360.0`、`MAX_CHROMA_FRAMES=4000`、`MAX_PITCH_FRAMES=40000`），`metrics["dtw"]` 保留粗对齐 `warp_ta/warp_tb`。
  - 粗对齐改为 **10 fps 音级 + MFCC 联合特征**（自动整体移调搜索，零静音帧用常数单位向量避免 cosine NaN）跑 `librosa.sequence.dtw(metric="cosine", global_constraints=False, backtrack=True)`；失败回退硬半音音级 DTW 或 `compare_takes_dtw`。
  - 细对齐改为 **100 fps 带斜率惩罚的带状动态规划**：粗映射 ±150 ms 带、步长 ≤3 帧、跳步罚 0.12、斜率罚 `0.05×(局部速度−1.0)²`、相对粗映射偏移罚 0.0025/帧；再用 1 s 块/0.25 s 步、±250 ms 宽搜（相关阈 0.65、峰值 98% 内取离 0 最近、3 点中值滤波）估计残差时移并做平滑；B 干声按连续映射时间伸缩到 A 时间轴（不改音高）。
  - 试听轨增至 11 条：`SAME_MIX_TRACK_ORDER` 新增/调整 `vocals_aligned_both`（对齐双干声拼合，默认主听）、`vocals_aligned_diff`（对齐反相差异）、`b_vocals_aligned`（B 干声对齐到 A 时间轴，同秒 A/B 切换）；若全局相关 <−0.25 先翻正 B；旧 `vocals_both/vocal_diff/mix_both` 等保留回退。
  - 身份判定新增**音高轨迹分支**：`contour_ultra`（`pitch_corr≥0.993`、扣整体移调后残余 P90≤8 音分、重叠≥2 s）可判 `near_identical`（音高轨迹同源级强旁证），`contour_strong`（`pitch_corr≥0.985`、残余 P90≤15 音分）可判 `very_similar`；保留波形相关 0.95/0.82/0.62 与绝对音高差 25/60/120 音分档位；输出 `wave_corr/pitch_corr/pitch_resid_p90_cents/pitch_abs_median_cents/time_scale_ratio/aligned/residual_correction_ms` 等字段。仍只作整段听审旁证、不单独定性 AI。
  - 合成验证：完全同源 `wave_corr≈0.9996, residual_db≈−28.8, near_identical`；2% 加速 +34 音分同源 `pitch_corr≈0.999, pitch_resid_p90≈1.9 → near_identical（音高轨迹同源级）`；移调 +2 半音 `different_pitch`；不同旋律 `different/different_pitch`；0.25 s 前导静音延迟同源可粗对齐并判 `near_identical`。
- **麦克风类型—持握姿态—近讲声学一致性旁证（视频，`core/mic_posture.py` → `av_sync.mic_posture`，只作旁证不改分）**：不识别麦克风品牌/型号、不自动判断电容/动圈麦、不新增模型。持续演唱活跃帧（`voiced` 且 `db≥max(底噪+6,−42)`）中以 `rows.ok=0` 或内唇 `gap/iaper` 缺失作为「像手持麦/手挡下脸贴嘴」遮挡代理 `hold_proxy_ratio`；≥0.18 才适用（耳麦/领夹麦/远放不适用）。音频近讲支持 `support=100×s_ratio×(0.65+0.35×s_floor)`，其中 `s_ratio=clip(((10log10((low+0.01)/(hf+0.005)))+2)/14,0,1)`（80–1200 Hz vs 3–8 kHz）、`s_floor=clip(((db−noise_floor)−10)/16,0,1)`。综合 `score_raw=50+(near_mismatch−50)×(0.55+0.45×occ_strength)`，`occ_strength=clip((hold−0.18)/(0.42−0.18),0,1)`；人声来源 conf=0.86、混音 0.66；`score=50+(raw−50)×conf`。1 s 窗/0.5 s 步，遮挡≥0.22 且支持≤38 记失配窗、≥0.22 且支持≥58 记一致窗，合并 ≥0.8 s 才强、≥0.5 s 才弱；≥64 且（累计失配 ≥0.8 s 或遮挡 ≥0.42）强疑点，≥56 且（累计 ≥0.5 s 或遮挡 ≥0.18）弱疑点，≤42 且 3 段支持 ≥58 → natural，其余封顶 55/63.5。输出 6 条人工持握/指向核对清单（底座大振膜电容麦应固定底座正对嘴、不应整只拿起手持/握网罩/反用；动圈麦近贴网罩正对嘴 2–8 cm；耳麦/领夹麦不适用等）与逐窗事件切片。
- **高跳跃音/快字—口型响应速度与微颤旁证（视频，`core/high_jump_posture.py` → `av_sync.high_jump_posture`，只作旁证不改分）**：15 fps 口颌 `gap/iaper/jawOpen` 稳健 z 合成可见开口度（原始波动低于测量底限的通道不参与，避免把静止噪声放大；全部静止返回 0）。100 Hz 音高轨迹找：① **高跳跃音**——0.28 s 内上跳 ≥3.5 半音（间隔 ≥0.35 s），要求起跳前 0.40 s 到起跳后 0.45 s 口颌峰值变化 ≥max(0.10σ, 1.6×底限) 且半幅变化用时 ≤0.30 s，否则「口型响应慢/平」；② **快字/快走句**——1.2 s 窗内相邻 0.10 s 音高切换 ≥1 半音、合并 0.18 s 内重复后 ≥4 次且有声占比 ≥55%，口颌帧间运动中位需 ≥max(0.055σ/帧, 1.6×底限)；③ **持续调制微颤**——0.75 s 窗/0.25 s 步，音频 0.25 s 趋势残差调制 `sqrt(clip(res_midi,0)²+(res_db/6)²)` P80≥0.18 且 ≥0.55 s，画面口颌去 0.33 s 趋势残差 std <0.010σ 记缺可见微颤。权重 0.55/0.20/0.25（可用者归一），单分量 `50+45×clip((fail_rate−0.15)/0.55,−1,1)`；可评事件 <3 不适用；conf=clip(0.66+0.22×min(1,事件数/12),0.66,0.90)（混音 ×0.90）；强疑点需 ≥64、失败 ≥3、失败率 ≥50% 且高跳失败率 ≥40%，弱疑点 ≥56、失败 ≥2、失败率 ≥30% 且高跳失败率 ≥25%，其余封顶 55/63.5；≤42 且过半通过为 natural。
- **接入与展示**：`core/av_sync.py` 在气口模块后调用并写入 `metrics`、`metrics_cards`、顶层 `mic_posture` 与 `high_jump_posture`；`core/scoring.py` 增加两条旁证证据链（`source_key="mic_posture"/"high_jump_posture"`，权重 0.58/0.60，带 `time_ranges`）与 2 条 limitations，不改分；`core/evidence_clips.py` 新增两个 scope 并自动生成可回放切片；`static/app.js` 结果页新增 `micBlock`/`highJumpBlock` 面板、两条顶部 chip、复制结论，同曲页适配 11 轨默认 `vocals_aligned_both`、A/B 同轴切换、新 identity 字段与 6 分钟文案；科普页新增第 17/18 条观察法；技术原理页新增同曲 v1.26 对齐拼合说明与两条旁证完整公式/阈值/局限；`app.py` 打印报告新增 `mic_html`/`hj_html` 辅助块、事件表与切片链接。

### 测试与验证

- 新增 `tests/test_mic_posture.py`（5 项）、`tests/test_high_jump_posture.py`（3 项）、`tests/test_same_song_mix.py` 新增 `TestAlignedVocalIdentity`（2 项）并更新旧字段；全套 **137 项**单测通过（原有 127 项 + 本轮 10 项，纯 numpy 合成，无需 GPU/权重）。
- 缓存真实视频样本（`data/jobs/24087f542c30/source.mp4`）跑通 `analyze_av_sync`：`high_jump_posture` 可评 7 事件（高跳 3 次失败 1 次、快走句 2 段失败 0、调制段 2 段失败 0）→ normal 51.9；`mic_posture` 人脸覆盖率 99.6%、无遮挡代理 → 不适用，未误报。
- `node --check static/app.js`、Python `py_compile` 通过。

### 边界

- 三个模块均为可解释旁证，不新增模型权重，不改模型、AV 五分量、声画置信度、综合 AI 概率与同曲五维/判定，不单独定性；同曲对齐受版本/段落差异、变速、分离残留与响应敏感影响，低波形相关不能反推真人（用音高轨迹分支兜底）；麦克风持握不识别型号、侧脸/低头/手挡脸会触发遮挡代理、耳麦/领夹麦不适用；高跳跃/快字受闭口音、假声、克制唱法、15 fps 抽帧、遮挡、美颜磨皮与整体音画偏移影响，478 点看不到舌头/声带。所有疑点须回放切片并对照人工清单核对。

## [1.25.0] — 2026-12-28

### 新增

- **口音—语气拟态一致性旁证（`core/accent_tone.py` → 流水线/实时麦克风 `accent_tone`；音频，只作旁证，不改 AV 五分量、声画置信度、综合 AI 概率与同曲判定）**：针对「高级的 AI 假唱还可以模仿口音和语气」。不把“有口音、有语气”当作真人证据，不识别口音/方言/情绪/歌词，只测表层韵律是否有底层咬字构音与发声力度支撑。
  - **① 韵律—构音耦合（60%）**：16 kHz 单声道，50 ms 步进 / 0.50 s 窗（步进 0.25 s），只统计有效浊音窗（浊音 ≥50%、活跃 ≥60%、有效浊音帧 ≥15），3–60 s，最少 4 个有效窗、2.0 s 浊音；F0 先做 150 ms 盒式平滑压制 4–8 Hz 常见颤音。窗内 P10–P90：音高跨度 `f0_span_st`、响度跨度 `db_span_db`、明亮度 `log2(谱质心 Hz)` 中位跨度 `bright_span_oct`；**表层韵律** `P = 0.40×c01((f0_span_st−1.2)/4.0) + 0.35×c01((db_span_db−2.5)/8.0) + 0.25×c01((bright_span_oct−0.20)/0.90)`；**底层构音**（有效共振峰对 ≥6）`A = 0.50×c01((spd_med−12)/55) + 0.30×c01((fast_ratio−0.10)/0.65) + 0.20×c01((onset_rate−0.6)/4.0)`，其中 spd 为相邻有效 voiced 帧 `sqrt(ΔF1²+ΔF2²)` 截断 0–300 Hz、`fast_ratio=spd>25 Hz` 比例、onset 为 5 帧平滑起始峰（prominence ≥ max(0.05, 0.35×std)、distance=10）；无共振峰对时回退 `A = 0.30×onset + 0.20×c01(std(hf_ratio)/0.08)`。**脱耦窗** `(P ≥ 0.70) & (A ≤ 0.35)`，且 P90 ≥0.55 才给分；累计脱耦秒数 `dec_s`、占有效窗比例 `dec_ratio`，≥0.8 s 且 ≥15% 允许弱疑点、≥2.0 s 且 ≥25% 才允许强疑点（比例 ≥40% 加分）。反证：A 中位 ≥0.65 且脱耦占比 ≤5% 减 8；脱耦窗相对其余窗 A 明显提升（ΔA ≥0.10 减 8 / ≥0.06 减 4 且占比 ≤10%）。
  - **② 响度—发声力度耦合（40%）**：高动态窗 `db_span_db ≥ 5.0`（至少 3 个）；脱耦窗 = `bright_span_oct < 0.12` 或 `bright_span_oct < 0.25 且 |ρ(响度跨度, 明亮度跨度)| < 0.30`；累计 `eff_s`、占比 `eff_ratio`，≥0.7 s 且 ≥18% 允许弱疑点、≥2.0 s 且 ≥30% 才允许强疑点（比例 ≥45% 加分）。反证：高动态窗中位 |ρ| ≥0.40 且明亮度跨度 ≥0.50 oct 减 10；≥0.25 且 ≥0.50 减 6。
  - **评分与门槛**：两分项各从 50 起（时长 +24/16/9/3、占比 +12/8/4、附加 +4/2，反证扣分，clamp 5–95）；`raw = 0.60×S1 + 0.40×S2`；单层可用时权重归一 ×0.85；`conf = clip(0.66+0.18×min(1, 有效窗数/24)+(0.10 if 共振峰可用比例 ≥0.50), 0.66, 0.92)`；`score = 50+(raw−50)×conf`。强疑点需 raw ≥64 且（dec_s ≥2.0 或 eff_s ≥2.0）；弱疑点需 raw ≥56 且（dec_s ≥0.8 或 eff_s ≥0.7）；未过 weak 封顶 55、未过 strong 封顶 63.5；`score ≤42.5` 且有反证为「未发现拟态脱耦（自然模式）」，其余常见。脱耦窗合并最多 12 条事件（`prosody_articulation_decoupling` / `effort_timbre_decoupling`），带 `time_range` 进入证据链、悬浮窗旁注与切片。
- **接入与展示**：`core/pipeline.py` 在 `speech_song` 后接入「4b-5 口音—语气拟态一致性」并写入主结果 `accent_tone`，实时麦克风 `quick_mic_result` 同步接入；`core/scoring.py` 新增证据链（`for_ai[:2]` 权重 `0.54×strength`、`for_real[:1]` 权重 `0.38×strength`，`source_key="accent_tone"`，带 `time_ranges`）与 limitations；`core/evidence_clips.py` 新增 scope「口音—语气拟态一致性」并遍历；`static/app.js` 结果页新增 `accentToneBlock`（分数 Hero、两分量条、指标卡、事件表与切片链接、`for_ai`/`for_real`/局限）、顶部「口音语气拟态」chip 与复制结论；科普页新增第 16 条「看 · 口音与语气拟态」、技术原理页新增 v1.25 完整方法/公式/校准说明；`app.py` 打印报告新增 `accent_html` 辅助块与最多 12 条事件表（切片 kind 自动按视频/音频选择）。

### 测试与验证

- 新增 `tests/test_accent_tone.py`（8 项，纯 numpy 合成，无需 GPU/权重）：表层韵律滤镜（固定 F1/F2、无辅音、F0 ±5.5 半音 / 响度 ±8.5 dB，14 s）→ `suspicious` 73.2；仅响度包络演语气（F0=220 固定、响度 ±6.5 dB，12 s）→ 单层强疑点 81.3；时变 F1/F2 + 60 个辅音簇 + 自然起伏对照 → `normal` 45.6；稳态长音 8 s 与 1.5 s 短音频不适用；并覆盖版本/权重、不可用结构、事件与限制字段、JSON 可序列化。
- 历史样本工程回归（仅工程回归，不是准确率声明）：从 `data/jobs/*/vocals_44k_mono.wav` 去重 21 段唯一人声，全部 `natural`/`normal`（score 41.9–46.3，脱耦 0–0.25 s，effort 脱耦 0–0.5 s，无 strong/weak），历史真人/AI 样本均未被抬高误报。

### 边界

- 不新增模型权重，不改模型、融合公式、AV 五分量、评分阈值、综合 AI 概率与同曲判定；只作旁证。不识别口音/方言/情绪/歌词，不判断“像不像某地人”；只分析前 60 秒。阈值来自历史真人样本与合成场景的保守工程校准，尚无确认 AI 模仿口音/语气阳性样本；训练有素的歌手、气声/长音/说唱/耳语、强压缩/EQ/混响、人声分离/降噪与低码率都会影响读数，高级 AI 也可能把口音、语气、咬字一起模仿好而不触发脱耦。低分不能证明真人，高分也必须回放切片核对。

## [1.24.0] — 2026-12-26

### 新增

- **气口—长句长音生理一致性旁证（`core/breath_capacity.py` → `av_sync.breath_capacity`；视频/音频均可；只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率）**：针对「AI 假唱无气口、超长一句话/超长单音已超出常见人类生理常模，且视频气口与音频停顿不对应或短促到撑不起随后超长音」。
  - **连续段与超长候选**：活跃帧 = 浊音占比 >0.5 且响度高于 `max(底噪+6 dB, −42 dB)`；桥接 ≤60 ms 闭合间隙，段内间隙 ≤80 ms、活跃占比 ≥80%。**超长连续乐句** ≥12 s 起疑、≥20 s 明显、≥30 s 极端；**持续单音** ≥10 s 起疑、≥16 s 明显、≥24 s 极端（20 Hz 步长、0.31 s 平滑后音高 5–95% 跨度 ≤2.2 半音且最大偏离中位 ≤1.6 半音，保留 4–8 Hz 常见颤音）。没有 ≥10 s 连续段/≥8 s 单音且画面失配 <2 次时返回「不适用」，不显示也不计分。
  - **气口支撑**：超长段前 1.5 s 内寻找停顿/非浊音换气窗口。前气口 <0.10 s 记「无换气窗口」；0.10–0.30 s 记「停顿/气口过短」；0.30–0.42 s 仅在段 ≥14 s 时记「短停顿」；有视频时用 `openness = z(gap)+0.55×z(jawOpen)` 找可见吸气（幅度 ≥1.2σ、半宽 ≥0.08 s、内唇间距 ≥1.15 倍基线；深长吸气 ≥2.0σ、半宽 ≥0.30 s、≥1.25 倍；短浅 = 半宽 ≤0.22 s 或 <1.8σ 或 <1.25 倍）。支撑比 = 连续段时长 ÷ max(前气口时长, 0.12 s) 或 ÷ max(可见吸气半宽, 0.12 s)，35:1 起算偏紧、100:1 明显吃紧；支撑充分（深长可见吸气）给反证，片段从 0 s 起唱不归责于无气口。
  - **画面气口—音频对应**：① `audio_breath_no_visual`：音频检出吸气噪声但画面口型基本闭合（clear_absent）；② `visual_gasp_audio_continuous`：持续长音内局部张口峰 ≥2.8σ、内唇间距 ≥1.6 倍基线、峰 gap ≥0.15、半宽 0.08–0.45 s，同期音频仍持续活跃且能量无 >2.0 dB 凹陷（相邻 ≤0.8 s 合并，每段最多 5 次）。
  - **评分与门槛**：三分量超长句/长音 45%、气口支撑 35%、画面气口对应 20%（不可用分量自动归一；无视频置信度 ×0.85）；基础置信度 0.72 + 0.16（有可视分量）+ 时长/事件增益，clamp 0.72–1.0，`score = 50 + (raw−50)×conf`。≥64 且达独立门槛为强疑点，≥56 且达弱门槛为弱疑点，≤42 为正常，其余封顶 55/63.5；完整 5 条局限（前 60 秒、个体差异/剪辑、分离降噪掩盖、口周非肺活量、无 AI 阳性样本校准）。
- **接入与展示**：`core/av_sync.py` 在 `consonant_posture` 后调用并写入 `metrics["breath_capacity"]`、追加「气口—长句长音」metrics 卡与顶层 `breath_capacity`；`core/scoring.py` 接入 `for_ai`（前 3 条 ×0.64×strength）、`for_real`（前 1 条 ×0.40×strength）与 limitations（`source_key="breath_capacity"`，均带 `time_ranges`）；`core/evidence_clips.py` 新增 scope 标签与遍历，所有事件自动进入可回放切片与悬浮窗旁注；`static/app.js` 结果区新增「气口—长句长音生理一致性」面板（三分量条、指标卡、事件表与切片链接、for_ai/for_real/局限）、顶部 chip 与复制结论；科普页新增第 15 条「看 · 气口与超长音」、技术原理页新增 v1.24 完整方法与校准说明；`app.py` 打印报告新增辅助块与最多 16 条事件表（含切片链接）。

### 测试与验证

- 新增 `tests/test_breath_capacity.py`（11 项，纯 numpy 合成，不需要 GPU/模型权重/FFmpeg）：正常短句不适用、25 s 连续+短气口强疑点、14 s 后接 0.2 s 短停顿弱疑点、颤音保留/换旋律不算长音、充分深长吸气不标支撑可疑、持续长音内 2 次画面 gasp、音频吸气噪声+闭口 mismatch、片段 0 s 起唱不归责、纯音频 25 s 强且置信度降低、不可用/无生理定律表述、版本阈值暴露与 JSON 可序列化；全套 **119 项** Python 单测通过（约 8.4 s，无需 GPU/权重）；`python -m compileall -q core app.py` 与 `node --check static/app.js` 通过。
- 真实样本工程回归（仅工程回归，不是准确率声明）：抽 16 个历史视频任务的缓存特征、按音频去重后 12 段唯一真人视频，最长连续演唱 2.57–7.11 s、最长单音 1.1–3.3 s，全部 `applicable=False`（无误报、不计分）；对历史任务 `24087f542c30` 重跑完整流水线 55.5 s，`av_sync.breath_capacity` 可用但不适用（最长连续 3.97 s），AV 分与综合概率不变。合成场景：25 s 连续同音+浅气口 strong ~77.9、14 s 短停顿 weak ~63.0、充分深吸气 neutral ~56.0 等。

### 边界

- 本版不新增模型权重，不修改模型、融合公式、AV 五分量权重、评分阈值、综合 AI 概率与同曲判定；新模块只进入证据链与可回放切片。仅分析声画前 60 秒；肺活量个体差异大，训练有素歌手、特殊呼吸技巧、录音剪辑/拼接可突破常模；片段开头无前文不归责无气口；伴奏/和声串入、人声分离/降噪/混响、鼻吸、侧脸/遮挡/低分辨率/15 fps 抽帧/美颜滤镜会影响口型代理；口周张开不能测量胸腹呼吸或肺活量，支撑比不是呼吸生理测量；尚无确认 AI 阳性样本校准强/弱门槛。低分不能证明真人，高分也必须回放切片人工核对。

## [1.23.0] — 2026-12-26

### 新增

- **齿音/唇音/舌音口型—声学失配旁证（`core/consonant_posture.py` → `av_sync.consonant_posture`；可见人脸视频；只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率）**：针对「画面出现齿音、唇音、舌音等辅音所需的发声体态/口型状态，但同期音频里没有对应声学体现」。
  - **候选口型事件（15 fps 人脸网格）**：在持续演唱段落中找 1–6 帧（约 0.04–0.44 s）的短时口型收窄：绝对窄口（`gap ≤ narrow_thr = clip(0.55×本人中位 gap, 0.042, 0.082)`）或相对本人局部张口基线（±0.42 s、排除 ±0.075 s，基线 ≥0.055）的短时明显收窄（≤0.74×基线且下降 ≥0.022），1 帧空隙可桥接；事件前后 ±0.28 s 必须有张口回弹，min gap 相对上下文基线下降 ≥max(0.018, 0.22×基线)；事件两侧约 0.32 s 均需浊音占比 ≥45% 且中位响度高于 `max(底噪+8 dB, −42 dB)`，句尾闭口、换气、间奏不参与。
  - **可见口型代理分类**：① 唇音（b/p/m/f 代理）——min gap ≤ `close_thr = clip(0.35×中位 gap, 0.022, 0.045)`，短时闭唇/唇齿接近；② 齿音（z/c/s/zh/ch/sh 代理）——在事件帧 ±1 帧内取唇宽/眼距峰值，要求相对本人中位与稳健尺度（MAD，下限 0.05）的 `z ≥ 0.65` 且相对 ±0.28 s 上下文唇宽变化 ≥0.035；圆唇（`bs_pucker ≥ max(0.45, 本人中位+0.18)`）默认排除，展唇极强（z≥1.20 且 Δ≥0.060）才可越过；像素可用（有效帧 ≥12%）时要求内唇轮廓亮色组织均值 ≥30% 或暗腔 ≤35%（且非暗腔 >55% 又无亮组织），像素缺失时只接受强展唇几何（z≥0.85 且 Δ≥0.055）；③ 舌音可见口型代理（d/t/n/l/r 代理）——非闭唇、非展唇、非圆唇的中性唇短时收窄；**MediaPipe 478 点没有舌头关键点，不能识别翘舌/平舌、看不到舌尖，不是唇语或语音识别**。
  - **通用辅音声学标记（100 Hz 原始帧）**：`core/av_sync.py::_extract_audio_features` 新增 `hf_ratio`（3–8 kHz 能量占比）与 `low_ratio`（80–1200 Hz 占比）。每类口型事件附近（−0.03 s 至 +0.06 s）相对 ±0.55 s 基线（排除事件窗）检查：能量凹陷 ≥3 dB（或事件均值下降 ≥2 dB 且非浊音占比 ≥15%）、起音峰值 z≥2.6（且伴随能量凹陷 ≥0.8 dB / 谱质心比 ≥1.12 / 高频占比跳升 ≥0.05）、高频擦音（3–8 kHz 占比 ≥22%，或跳升 ≥0.10 且 ≥1.8×基线并 ≥12%）、非浊音噪声（非浊音占比 ≥18% 且谱平坦度跳升 ≥0.025 / 谱质心比 ≥1.18 / 高频跳升 ≥0.06）。唇音/舌音代理接受以上任一标记；**齿音只接受擦音/非浊音噪声或带高频/质心变化的爆破（塞擦音），单纯能量凹陷不算**。无任一对应标记即记为失配事件，带 `time_range` 并进入证据切片。
  - **评分与门槛**：逐类 `raw = 50 + 40×clip((失配率−0.35)/0.55, −1, +1)`，`conf = min(1, N/6)`，`score = 50 + (raw−50)×conf`；每类 ≥2 次可评估才生成分量，可用类别按 0.40/0.35/0.25 重新归一（仅单类可用时权重为 1 并乘 0.85 单模态收缩），总可评估 <4 次返回「不适用」。失配 ≥3 次且 ≥0.30 s 才允许弱疑点（否则封顶 55），≥5 次、失配率 ≥55% 且 ≥0.50 s 才允许强疑点（否则封顶 63.5）；≥64 且达强门槛为「辅音体态—声学明显失配」，≥56 且达弱门槛为弱疑点，≤42 且失配率 ≤25% 为「较匹配」，其余常见范围。
- **接入与展示**：`core/av_sync.py` 在 `technique_state` 后调用并写入 `metrics["consonant_posture"]`、追加「辅音口型—声学失配」metrics 卡与顶层 `consonant_posture`；`core/scoring.py` 接入 `for_ai`（前 2 条 ×0.58×strength）与 `for_real`（前 1 条 ×0.38×strength）及 limitations（均带 `source_key="consonant_posture"` 与 `time_ranges`）；`core/evidence_clips.py` 新增 scope 标签与遍历，失配/匹配事件自动生成可回放视频切片；`static/app.js` 在声画结果区新增「辅音口型—声学失配」面板（分量条、指标卡、事件表与切片链接、for_ai/for_real/局限）、顶部 chip 与复制结论文本；`static/app.js` 听看辨别科普页新增第 14 条「看 · 辅音体态」、技术原理页新增 v1.23 完整方法与校准说明；`app.py` 打印报告新增辅助块与最多 16 条事件表（含切片链接）。

### 测试与验证

- 新增 `tests/test_consonant_posture.py`（8 项，纯 numpy 合成口型/音频，不需要 GPU、模型权重或 FFmpeg）：自然对照（唇/齿/舌 8 次均有对应声学标记）、平滑元音下全部失配并达强疑点、暗腔展唇不算齿音、圆唇不算舌音代理、静音上下文不评估、短输入/全 NaN/不可用助手、相对局部基线收窄（未闭到绝对窄阈值）可检出且仅达弱疑点、阈值权重和为 1 且 JSON 可序列化；全套 **108 项** Python 单测通过（约 8 s，无需 GPU/权重）；`python -m compileall -q core app.py` 与 `node --check static/app.js` 通过。
- 真实样本工程回归（仅工程回归，不是准确率声明）：在 10 段历史有脸真人演唱视频的缓存特征上评估，7 段达到门槛（4–14 次可评估事件），失配指数 30.4–41.5，全部为「较匹配/自然」，失配率 0–22%，未触发弱/强疑点；其余 3 段仅检出 2–3 次动作返回「不适用」。对历史任务 `9f1a2b89314a` 重跑完整 `analyze_av_sync`（约 7.7 s）：`available=True/applicable=True/natural 41.5`，5 次事件（唇音 2 全匹配、齿音 1 失配、舌音代理 2 全匹配），未改变 AV 分与综合概率。

### 边界

- 本版不新增模型权重，不修改模型、融合公式、AV 五分量权重、评分阈值、综合 AI 概率与同曲判定；新模块只进入证据链与可回放切片。MediaPipe 478 点不含舌头关键点：不能识别平翘舌、看不到舌尖或真正舌位，「舌音」只是中性唇短时收窄的可见代理；15 fps 抽帧只能捕获持续 ≥1 帧（约 67 ms）的动作；手持麦/手指遮挡、侧脸低头、胡须/口罩、美颜磨皮、低分辨率、Demucs 人声分离、降噪、去齿音（de-esser）、压缩、混响、展唇元音/微笑、抿唇、刻意对口型与无声默唱都可能造成漏检或误报。内唇像素亮度只读前侧可见区域，受牙齿/牙套、红唇、光线与滤镜影响。失配时可能是口型在演咬字，也可能只是音频后处理削弱了辅音声学标记；**没有失配不等于自然，失配也不等于 AI**，必须回放切片人工核对。当前仅用真人历史样本做过保守性回归，尚无确认的阳性 AI 样本校准强/弱疑点门槛。

## [1.22.0] — 2026-12-26

### 新增

- **同曲鉴定「拼合试听 · 人声/伴奏分轨」（`core/same_song_mix.py`；人工听审/波形级旁证，不改同曲五维分数与单文件综合概率）**：复用同曲流程已有 Demucs `htdemucs` 人声分离（`vocals_44k_mono.wav`）与原曲 `trim.wav`，按 `metrics.offset_a/offset_b` 有效演唱起点对齐，生成 8 条 MP3 产物——4 条拼合轨 `mix_both`（原曲拼合）、`vocals_both`（人声拼合）、`accomp_both`（伴奏拼合，伴奏 = 原曲 − 人声）、`vocal_diff`（B 人声反相后与 A 相叠）与 A/B 单轨 `a_vocals/b_vocals/a_accomp/b_accomp`（原曲单轨复用 `/audio/a|b`）；`_overlay_pair` 各自 RMS 归一后相加，`_difference_pair` 归一后相减，`soundfile` 写 PCM16 WAV 后由 FFmpeg `libmp3lame -q:a 4` 转 MP3。单段分离失败时保留 `mix_both` 与成功侧单轨、不生成跨段拼合/反相与一致性读数；`duplicate_file` 路径不生成跨段对比。
- **人声一致性读数（`vocal_difference_stats()`）**：截取两侧有效演唱起点起最多 30 s 有效人声降采样到 16 kHz，FFT 互相关在 ±120 ms 内搜索最佳时移，输出归一化最大相关 `max_corr`、`best_lag_ms`、反相残留 `residual_db`；参考分档 ≥0.975 `near_identical`「几乎一模一样（同录音级）」、≥0.90 `very_similar`「高度相似（疑似同模板）」、≥0.72 `similar`「较相似」、否则 `different`「差异明显」。只作听审旁证：低相似不能反推真人（AI 换模型/参数/随机种子），高相似也受分离误差、伴奏残留、重编码、响度归一与轻微时移影响；不能当作司法级消音鉴定。
- **结果页新面板与逐窗「▶ 人声切片」**：`renderSameResult` 新增 `#sameStemSection`——单播放器 `#sameMixAudio` 切换 4 种拼合模式（保留当前时间，播放中切换则续播）；`stem_audio.vocal_identity` 人声一致性卡（最大相关%、反相残留 dB、分档与阈值说明）；A/B 两列分轨标签页（人声/原曲/伴奏）配 `#sameTrackA/B`、同步播放/暂停/回到开头按钮与提示；每个 5 s 窗 / 2.5 s 步长窗口卡片新增「▶ 人声切片」按钮（`.same-win-vocal`），点击后 A/B 同时切到「人声」并从该窗对应时间同步播放，到窗末自动暂停并清除高亮（`sliceGuardUntil` 防止切换分轨触发的 `pause` 事件误清切片）；复制结论文本增加人声一致性旁证行；原窗口主体点击行为保留（原曲/视频同步跳转）。
- **全站单播放互斥（`static/app.js`）**：新增 `vtExclusivePlayback` / `vtAttachPlaybackCoordinator`，在 `document` 捕获阶段监听所有 `play` 事件，把页面 `audio/video` 与时间轴 detached `new Audio`（已注册/注销）统一协调：除同曲 A/B 原曲或视频对（`data-vt-sync-group="same-ab"`）与 A/B 分轨对照对（`"same-track-ab"`）两个同步组内部允许并发外，任意时刻只允许一个播放器或切片发声；两个同步组之间、与拼合播放器、证据悬浮窗、时间轴音频、示例音频之间均互斥；抢播 `#demoAudio` 时同时重置示例按钮并清空状态。
- **接口与远程算力**：`app.py` 本机同曲线程调用 `build_same_song_mix` 并写 `result["stem_audio"]`，新增 `GET /api/same-song/{id}/compare/{track}`（白名单、ID 正则校验）；`core/same_song_runner.py`（节点）同样生成并写入；`core/compute_node.py` 同曲产物白名单返回 `compare/*.mp3` 并新增 `GET /api/v1/compute/same-song/{id}/artifacts/{name}`；`core/compute_client.py` 新增 `download_same_artifact`，主软件远程分支下载分轨并把 URL 改写为本地 `/api/same-song/{local_id}/compare/{key}`，节点无可用分轨时本地降级生成；进度增加 `stage: stem_mix`。

### 测试与验证

- 新增 `tests/test_same_song_mix.py`（5 项）：完全相同人声 `near_identical`、30 ms 延迟可对齐且反相残留低、不同人声 `different`、完整生成 8 轨及元数据、单段 fallback 只保留 `mix_both` + 成功侧单轨且 identity 不可用；全套 **100 项** Python 单测通过（约 8 s，无需 GPU/权重）；`compileall` 与 `node --check static/app.js` 通过。
- RTX 5060 Ti 真实 Demucs 同曲任务 `555520d4c8d4`（A 12 s；B 加 0.8 s 静音 + 同源 0.1–11.9 s + atempo=1.02 + equalizer + volume −1.5 dB）：8 轨全部可用，`vocal_identity` 最大相关 53.6% / 最佳时移 55.3 ms / 反相残留 −0.37 dB / `different`；8 个 compare URL 均 HTTP 200 `audio/mpeg`，非法 key 400。内置浏览器真实点击验收：原曲 A/B 成对同步；切到人声反相差异播放时原曲 A/B 自动暂停；两个窗口「人声切片」分别从 7.37/7.99 s 起播并在窗末自动暂停（第二个短窗到文件末尾停止）；分轨对照对与原始 A/B 对互斥；单文件结果页悬浮窗视频播放时启动时间轴使悬浮窗暂停，启动新悬浮窗切片使时间轴停住且按钮图标复位。

### 边界

- 本版不新增模型权重，不修改模型、融合公式、阈值、单文件综合概率与同曲鉴定判定；分轨拼合/人声一致性/人声切片只是人工听审线索，不能单独定性或作为公开指控依据；分档阈值来自合成变体与 1 个真实变体的工程校准，尚需真实多场景大样本校准。
## [1.21.0] — 2026-12-26

### 新增

- **歌唱技巧—口颌/面部状态旁证（`core/technique_state.py`，仅视频；不改综合概率）**：把「不同唱法对应不同口颌/面部状态」做成可解释、可回放切片的独立旁证。强颤音（4–8 Hz 音高/响度调制）段检查口唇与下颌是否存在同频可见微抖；高音用力段（音高、响度/明亮度偏高）检查口颌张开与面部吃力 blendshape（皱眉、挤眼、面颊收紧等）相对基线的增量。两项按可用性自适应归一（`vibrato_visual` 0.40 / `high_note_effort` 0.60）；对近静止通道设置噪声底限，防止把抽帧噪声放大成高 z；高音需满足口颌张开或面部吃力增量阈值。结果页「技巧—口颌状态」展示每段颤音/高音事件与切片链接，打印报告同步输出；MediaPipe 478 点看不到喉部与声带，只用可见口颌/面部作代理，只作旁证、不改 AV 五分量与综合概率。
- **唱—说声学差异旁证（`core/speech_song.py`，音频路径 + 实时麦克风路径；不改综合概率）**：用 0.5 s 块自动分出候选唱段与说段，比较混响尾音/房间底噪、MFCC 音色分布/谱质心、响度三层声学差异（权重 0.40 / 0.35 / 0.25，缺失自适应归一），并逐段绑定视频/音频证据切片。仅在存在足够低能量停顿帧时才估计底噪/尾音，避免把持续长音当底噪；设防误报闸门：只有混响/底噪断层可测（`room_s≥54`）且至少两类分项偏高（`≥57`）才允许弱/强疑点，否则封顶保持中性。结果页「唱—说声学差异」展示候选唱段/说段、组件读数、疑点/反证与切片链接；打印报告同步输出。
- **接入流水线与证据链**：`core/av_sync.py` 在 `preparation` 后调用 `analyze_technique_state` 并写入 `metrics["technique_state"]`；`core/pipeline.py` 文件路径与麦克风路径均调用 `analyze_speech_song`；`core/scoring.py` 新增 `technique_state`（av 分支）与 `speech_song`（顶层）for_ai/for_real 解释与 limitations；`core/evidence_clips.py` 新增「技巧—口颌状态」「唱—说声学差异」scope 标签与遍历；`static/app.js` 新增 `techniqueBlock`、`speechSongBlock`、顶部 chips 与复制文案指数；`app.py` 打印报告新增两块辅助结果。
- **入口与适配**：结果页新增「唱—说声学差异」与「技巧—口颌」chips；两条新旁证均明确注明只作疑点、不单独定性、不改综合概率；窄屏与桌面布局沿用既有响应式规则。

### 测试

- 新增 `tests/test_technique_state.py`（4 项）与 `tests/test_speech_song.py`（4 项），覆盖合成「自然/失配」对照、近静止通道防放大、高音吃力闸门、唱说防误报闸门、短音频不可用；全套 **95 项** Python 单测通过（无需 GPU/权重）。
- `compileall -q app.py core scripts tests voice_trace_compute.py` 与 `node --check static/app.js` 通过。
- 历史真实短视频任务 `9f1a2b89314a`（15.5 s）工程回归：`technique_state available=True applicable=True normal 49.2`（for_ai 5 / for_real 2，未误报）；`speech_song available=True applicable=True natural 34.6`（候选唱段 10.2 s / 说段 6.0 s，尾音/底噪不可测被闸门封顶，未误报）。以上均为工程验证与小样本校准，不是准确率声明。

### 文档、版本与边界

- 版本号升至 **1.21.0**（`core/config.py`、`CITATION.cff`、`docker-compose.yml`、`MODELS.md`、`static/index.html` 的 `?v=1.21.0` 与 `static/app.js` 回退版本）；`README.md` / `README_EN.md` / `CHANGELOG.md` / `RELEASE_NOTES.md` / `ROADMAP.md` / `TECHNICAL_REPORT.md` §5.24 与 §10 / `docs/DEVELOPMENT.md` / `docs/COMPUTE_NODE.md` / `配置清单.md` / `开源与发布指南.md` / `快速上手.txt` / `scripts/portable_readme.txt` / `compute_kit/README.md` / `deploy/README.md` 同步更新。
- **不改动**：单文件与同曲检测的模型权重、综合概率融合公式、各维度阈值、同曲鉴定判定与算力节点协议；两项新旁证只进入证据链、结果页、报告与切片追溯，不改融合概率。在线网页版仍暂不提供。

## [1.20.0] — 2026-12-26

### 新增

- **「互动辨假」页面（`#/interact`，主导航第 4 项「互动辨假」；`static/app.js` 的 `renderInteract()`、`static/styles.css`）**：面向普通听众的系统化现场互动指南，核心思路是「一次只改一个变量，先轻后重，六层漏斗逐层问出真假」。
  - **六层互动漏斗（`INTERACT_LAYERS`，20 项测试 T01–T20）**：`l0` 先立基线（保存原文件/链路、认清技术链、不互动观察 30 秒）；`l1` 轻互动（说非歌词话、无伴奏清唱、招手/喝水打断）；`l2` 改内容（改词、改调/换起音、战术性停顿）；`l3` 破生理（破音/喊唱/真假声切换、笑咳叹气、闭口哼鸣/遮嘴/侧脸嘴型门控、麦距/转身/走动）；`l4` 加负荷（即兴填词、变拍/变风格/和声、边唱边动、同句反复/隔时再点）；`l5` 留证据（多机位/原回放/时间戳、原文件送检测台、同曲鉴定）。每项含「照着说 / 看什么 / 真人常见 / 常见破绽 / 别误判 / 下一步」。
  - **四档技术路线对照（`INTERACT_TIERS`）**：低价位/入门（预录或虚拟歌姬对口型）、中价位（预生成歌声 + 人脸/嘴型驱动）、中高价位（实时歌声克隆/换声/强修音 + 驱动）、高价位（端到端实时生成），列「典型架构 / 大致能做到 / 最先露出的破绽 / 对应测试 / 不要误判」；明确价格不等于架构、不点名品牌。
  - **六个高频破绽专题（`INTERACT_DEEP`）**：改词、改调、破音、战术性停顿（同毫秒全停）、嘴型门控（闭口哼鸣/遮嘴/侧脸）、遮挡与换麦，均拆解「背后机制 / 具体怎么做 / 真实现场 / 常见破绽 / 不要误判 / 对应记录项」。
  - **应对分支表（`INTERACT_BRANCHES`，12 行）**：覆盖拒绝互动、不会即兴、笑场重来、清嗓找起音、改词卡住、只改字幕、改调后伴奏变人声不变、一停全停、闭嘴/遮嘴就断声、拿远麦声音不变、破音身体与声音脱节、全部互动完美通过。
  - **四条原则、四层收敛规则与六个常见误读**：单次异常=观察点；同机制重复 2 次=稳定线索；跨 3 个独立层异常=强线索；全部完美/多层正常不证明真人。页面明确边界：互动法更擅长识别假唱/对口型/实时驱动，不能单独证明声音一定是 AI 合成；预录真人原唱对口型也是假唱，真唱也可能实时修音/变声，最终须回到原文件、检测台与同曲鉴定。
- **逐层记录器（`#interact-recorder`）**：按 6 层列出 20 项下拉记录（`未测 / 正常·像真人 / 待复核 / 异常`，l0 为 `未记录 / 已记录`）、时间点与画面备注、进度条与已测/异常/待复核计数；本地浏览器 `localStorage` 键 `vt_interact_record_v1` 自动保存，刷新后保留；支持「复制记录」（生成含逐项状态、异常项与声明的中文文本，失败时降级 `execCommand('copy')`）、「清空重记」、「展开全部 / 收起全部」。
  - **收敛提示**：0 异常只提示继续补齐且不证明真人；单层异常提示可能是链路延迟/听错/紧张/设备/遮挡，需重复并进入下一层；跨 2 个独立层提示补齐第 2–4 层对照；跨 ≥3 个独立层且涉及第 2/3/4 层才升级为「值得取证复核」，并始终提示不能仅凭互动记录公开指控。
- **页面入口与响应式**：`static/index.html` 主导航新增「互动辨假」；`parseHash()` 增加 `/interact` 路由，`route()` 绑定 `renderInteract()`；科普页底部新增「去互动辨假」按钮；桌面/窄屏断点适配；修复窄屏下记录器标题区与按钮组横向溢出（`.interact-layers-head` / `.interact-section-actions`）。

### 文档、版本与测试

- 版本号升至 **1.20.0**（`core/config.py`、`CITATION.cff`、`docker-compose.yml`、`MODELS.md`、`static/index.html` 的 `?v=1.20.0` 与 `static/app.js` 回退版本）；`README.md` / `README_EN.md` / `CHANGELOG.md` / `RELEASE_NOTES.md` / `ROADMAP.md` / `TECHNICAL_REPORT.md` §5.23 / `docs/DEVELOPMENT.md` / `docs/COMPUTE_NODE.md` / `配置清单.md` / `开源与发布指南.md` / `快速上手.txt` / `scripts/portable_readme.txt` / `compute_kit/README.md` / `deploy/README.md` 同步更新。
- **不改动**：单文件与同曲检测的模型权重、综合概率融合公式、各维度阈值、同曲鉴定判定与算力节点协议；本版是纯前端知识库与本地记录器，不新增 Python 推理逻辑。在线网页版仍暂不提供。
- **测试**：全套 **87 项** Python 单测通过（无需 GPU/权重）；`node --check static/app.js`、`.venv\Scripts\python.exe -m compileall -q app.py core` 通过。
- **真实浏览器验收（内置浏览器 509×585 窄视口，本地 8767 测试服务）**：确认 6 层/20 项/6 专题/12 行分支表/4 条规则/6 个误读全部渲染；20 项 `<details>` 可展开（T12 显示 6 行结构化说明）；「展开全部 / 收起全部」20/20→0/20；记录器在 0 异常、单层异常、2 层异常、3 层异常（含 l2/l3/l4）下提示与颜色按规则切换；备注与选项刷新后从 `localStorage` 恢复；复制按钮出现「互动记录已复制」反馈；清空后恢复「还没有记录」；`#/guide → 去互动辨假 → #/interact`、`#/` 首页与导航 7 项无回归；窄屏 `documentElement.scrollWidth == clientWidth`（494）无横向溢出。便携版同步到引擎 1.20.0（保持历史 `data\jobs` 不动）。

## [1.19.0] — 2026-12-26

### 变更

- **证据切片播放改为「悬浮窗独立播放 + 同切片疑点/反证旁注」（`static/app.js`、`static/styles.css`）**：结果页取消 v1.13 的「证据切片归纳」共享组播放器面板与「播放本组切片」跳转按钮；每条证据都渲染自己的「▶ 悬浮窗播放视频 / ▶ 悬浮窗播放音频 / ♪ 只听音频 / 下载切片」入口，并在切片条上提示同切片注释条数（跨模块重复归纳后）。点击任意证据的播放按钮，在视口右下角打开固定悬浮窗（窄屏自动变为底部抽屉），左侧播放该 5–15 s 原切片，右侧同步列出同一切片时间窗内的全部疑点与反证。
  - **悬浮窗交互**：视频任务播放带原画面+原声的 MP4，纯音频任务播放 MP3；视频加载失败自动降级为音频切片并提示；打开新切片或切换视频/音频时复用同一悬浮窗、暂停页面其他播放器；Esc 或「关闭」暂停并移除；不锁定页面滚动，可边看证据边播放。
  - **同切片注释旁注**：`groups[].members` 携带完整 `scope / side / side_label / title / detail / time_ranges / anchor`；前端按 `side + detail` 归纳跨模块重复（示例 `24087f542c30` 的 28 条原始证据归纳为 20 条独立注释，已合并 8 条重复），并在顶部显示归纳说明；每条注释显示来源 scope、立场色标（红=支持疑似 AI、琥珀=支持修音、绿=支持真实/不支持修音、蓝灰=其他旁证）、标题、完整 detail 与精确时间范围按钮；点击的证据标「你点的证据」并自动滚动到可见位置。
  - **播放同步高亮**：播放器 `timeupdate / seeked / loadedmetadata / play / pause` 时计算 `global_time = clip.start + media.currentTime`，命中任一 `time_ranges`（±0.05 s 容差）的注释卡片自动标记「正在命中」并高亮；状态栏实时显示 `当前播放 mm:ss.s / 总时长` 与「当前时刻命中 N 条注释」。点击时间点按钮或注释卡片可让播放器跳到对应秒并播放；无独立时间范围的成员明确标注「无独立时间点 · 按时间轴高疑窗回放」。
  - **移除旧交互**：删除 `.ev-clip-groups*` / `.ev-group-*` 样式与 `.ev-clip-player` 内联播放容器；结果页不再出现按组播放器与组跳转按钮。
- **证据切片后端元数据升级为 v3（`core/evidence_clips.py`）**：`EVIDENCE_CLIPS_VERSION = 3`；每条证据 `clip` 新增 `member_id`（`E1…`）；`groups[].members[]` 新增 `id`、`detail`、清洗后的 `time_ranges`（`_normalize_time_ranges`：转浮点、有限性校验、按时长裁剪、丢弃空/倒置区间、排序去重、保留 2 位小数）、`has_time_ranges` 与 `anchor`（`evidence`/`fallback`）；`clip.group_label` 改为「同切片 N 条证据」。起止各差 ≤0.35 s 的切片仍共用切片文件并归入同一集合（G1/G2…），但语义改为复用与旁注聚合，不再作为播放单位；旧任务打开时由 `_load_result_from_disk` 自动重挂 v3 元数据。
- **打印报告同步（`app.py`）**：`_clip_ref_html` 改为「同切片共 N 条疑点/反证」；共享区间表格改为「同切片证据索引（同一时间窗的疑点/反证注释）」，说明分组只用于复用与聚合注释、结果页为悬浮窗独立播放，静态报告保留每条证据自身链接与索引。
- **文档与版本**：`README.md` / `README_EN.md` / `ROADMAP.md` / `TECHNICAL_REPORT.md` / `docs/DEVELOPMENT.md` / `docs/COMPUTE_NODE.md` / `配置清单.md` / `开源与发布指南.md` / `快速上手.txt` / `scripts/portable_readme.txt` 同步到 v1.19.0；`core/config.py`、`CITATION.cff`、`docker-compose.yml`、`MODELS.md`、`static/index.html`（`?v=1.19.0`）更新版本号。

### 测试与验证

- `tests/test_evidence_clips.py` 新增 `test_member_annotations_keep_detail_and_precise_time_ranges`（校验完整 detail、清洗后的精确 `time_ranges`、唯一 id 与 `clip.member_id`），该文件 11 项通过；全部 **87 项**单测通过（无需 GPU/权重）；`node --check static/app.js` 通过。
- 真实浏览器验证历史任务 `24087f542c30`（结果页自动重挂 v3）：旧共享组面板消失；点击视频证据真实鼠标事件后悬浮窗自动播放（`readyState=4`、`currentTime` 持续前进）；`G2` 28 条成员归纳为 20 条注释（合并 8 条重复）；`G1` 口腔状态证据显示精确时间点 `10.9s–17.9s`，播放进入该区间时状态栏显示「当前时刻命中 1 条注释」且对应卡片高亮；点击时间点可跳转；切换「只听音频」后悬浮窗内仅保留 1 个 audio 元素并播放；Esc 可暂停并关闭悬浮窗。
- 打印报告 `GET /api/jobs/24087f542c30/report.html` 返回 200，含「同切片证据索引」「悬浮窗独立播放」新文案，无旧「共享切片只保留一份」标题。
- 便携版同步到引擎 1.19.0（保持历史 `data\jobs` 不动）；未改动任何模型权重、概率融合公式与评分阈值。

## [1.18.0] — 2026-12-26

### 新增

- **独立算力套件（不启动主软件本体即可下载模型 / 离线检测 / 提供算力）**：新增 `voice_trace_compute.py`（根目录 CLI，子命令 `download` / `check` / `info` / `serve` / `analyze`）、`scripts/build_compute_kit.py`（纯标准库打包 `dist/VoiceTrace-v1.18.0-compute-kit/`、`.zip` 与 `.sha256`，不含 `models/`、`app.py`、`static/`）与 `compute_kit/` 模板（`仅下载模型.bat`、`一键部署算力节点.bat`、`启动算力节点.bat`、`README.md`、`使用说明.txt`）。`download` 只建轻量下载环境（仅 `requests`）把权重断点续传到 `models/`；`analyze` 不启 Web 服务直接跑完整流水线并打印结论/综合概率/耗时；`serve` 启动无界面算力节点。`scripts/setup_windows.ps1` 新增 `-LauncherName` 参数供套件生成 `启动算力节点.bat`（不建桌面主软件快捷方式）。
- **无界面算力节点 API（`core/compute_node.py`）**：`create_node_app` FastAPI 应用，`/healthz` 免鉴权，其余全部 `Authorization: Bearer`（Key 解析优先级：显式 `--api-key` > `VOICETRACE_COMPUTE_KEY` > `data/compute_node_key.txt` 持久化 > 自动生成 `vtc_` 前缀，文件权限收紧）；不暴露 `/docs`、`/openapi.json`；健康接口不泄露节点本机路径。单卡串行（`BoundedSemaphore(1)`）+ 排队上限（默认 8，满返回 503）+ 上传上限（默认 600 MB，超限 413）+ 保留清理（默认 24 h，`VOICETRACE_COMPUTE_RETENTION_HOURS=0` 关闭）。路由：`GET /api/v1/compute/health`；`POST /api/v1/compute/jobs`（`file`、`mode=auto|speech|song`）、`GET /api/v1/compute/jobs/{id}`（状态/事件/`artifact_names`）、`GET .../result`、`GET .../artifacts/{name}`（白名单 `spectrogram.png`、`visual_contact.png`、`av_sync.png`）、`DELETE .../jobs/{id}`（运行/排队中 409）；同曲 `POST /api/v1/compute/same-song`（`file_a`、`file_b`、`conditions` JSON）、`GET/DELETE /api/v1/compute/same-song/{id}`、`GET .../result`。重启后可从磁盘 `result.json` 恢复状态、结果与产物；支持 `DELETE` 主动清理。
- **无界面同曲鉴定执行器（`core/same_song_runner.py`）**：与主软件同算法——前 4 分钟（`SAME_TRIM_SECONDS=245.0`）输入、最多比较 240 s、相同 SHA-256 短路 `duplicate_file`、Demucs 人声分离失败或人声过弱回退混音并追加弱旁证说明、`compare_takes` 输出完整同曲结果；不生成主软件本地试听 MP3（由主软件取回后本地生成）。
- **主软件算力设置与远程客户端（`core/compute_config.py`、`core/compute_client.py`）**：
  - 设置保存于 `data/compute_settings.json`（`mode/api_url/api_key/version/updated_at`，原子写、权限收紧）；`public_settings()` 只返回掩码 `has_key/key_hint` 不返回明文；环境变量 `VOICETRACE_COMPUTE_MODE` / `VOICETRACE_COMPUTE_API_URL` / `VOICETRACE_COMPUTE_API_KEY` 优先级更高并锁定对应字段；`normalize_api_url` 仅允许 `http/https`，拒绝内嵌账号密码、query、fragment 与非法端口，允许路径前缀；`remote` 模式要求可达地址与 Key；`clear_key` 清 Key。
  - `RemoteComputeClient`（`requests.Session`、Bearer、禁止重定向、401/403/404/413/429/503 中文错误、可选 `VOICETRACE_COMPUTE_JOB_TIMEOUT` 默认 7200 s）封装健康检查、文件任务提交/轮询/结果/产物下载/删除、同曲任务提交/轮询/结果/删除；`rewrite_remote_result` / `rewrite_remote_same_result` 递归把远程 ID 与 `/api/jobs/...`、`/api/same-song/...` URL 改写成本地任务；`run_remote_file_job` 上传 → 中继进度 → 按 `artifact_names` 下载图像 → 改写结果 → 本地存在才设置 `spectrogram_url`/`audio_url` → 写 `engine.compute_backend="remote"`、`engine.compute_node` 与顶层 `compute`（`backend/api_url/node_name/remote_job_id/artifact_names/remote_elapsed_seconds/outputs_deleted_on_node`）。
  - 主软件 `app.py` 接入：lifespan 远程模式跳过本机预热；`/api/public-config` 增 `compute_mode` 与远程隐私文案；`/api/health` 远程态返回 `device="remote_api"`、`compute_mode="remote"` 与带 4.5 s 缓存的 `compute.remote` 摘要；`/api/warmup` 远程不加载本机模型；新增 `GET/POST /api/compute/settings` 与 `POST /api/compute/test`（公开模式 403；测试复用已保存 Key 仅当 URL 完全一致且未填新 Key；失败也 HTTP 200 `{ok:false, detail}`；成功返回脱敏节点摘要）；`_job_thread` 远程模式委派远程文件检测，`_same_song_thread` 远程模式委派同曲鉴定并在本地生成 A/B 试听与覆盖 `files` 媒体信息；`ws_mic` 远程模式明确拒绝并提示切回本机或上传文件。远程文件任务仍由主软件本地按需生成证据切片（`/api/jobs/{id}/evidence-clip`），历史、回放、归纳去重与打印报告保持可用。
- **前端算力设置页（`static/app.js` / `styles.css` / `index.html`）**：导航新增「算力设置」（`#/compute`）；模式切换（本机 / 远程算力 API）、地址与 Key 表单、环境变量锁定只读提示、清除 Key、测试连接、保存设置、刷新、节点状态卡（节点名/显卡/版本/模型加载/排队/延迟/保留时间）、套件下载与 4 步接入指南、公开模式只读提示；顶部状态胶囊与首页隐私/处理中/结果耗时 KPI 随远程态切换（远程显示节点名与显卡）；远程模式点击麦克风直接提示不可用；直接打开 `#/compute` 先等待一次健康检查再渲染，避免误显示「尚未连接」。
- **文档**：新增 `docs/COMPUTE_NODE.md`（完整 API 表、字段、curl 与 Python 示例、环境变量、Windows/Linux 部署、HTTPS 反向代理、安全隐私、限制、实测与 FAQ）；同步更新 `README.md` / `README_EN.md` / `RELEASE_NOTES.md` / `ROADMAP.md` / `TECHNICAL_REPORT.md` §5.21 与局限 / `docs/DEVELOPMENT.md` / `配置清单.md` / `开源与发布指南.md` / `快速上手.txt` / `.env.example` / `deploy/README.md` / `compute_kit/README.md` / `compute_kit/使用说明.txt`；`CITATION.cff`、`docker-compose.yml`、`MODELS.md`、`core/config.py`、`static/index.html` 静态资源 query 升至 `1.18.0`。
- **CI / 发版**：`.github/workflows/ci.yml` 与 `release.yml` 补装 `fastapi requests uvicorn python-multipart`（供算力节点单测与导入），`compileall` 包含 `voice_trace_compute.py`；`release.yml` 增加 `scripts/build_compute_kit.py` 并在 GitHub Release 上传 `VoiceTrace-v1.18.0-compute-kit.zip` 与 `.sha256`。

### 测试与工程实测（仅工程验证，不是准确率声明）

- 新增 `tests/test_compute_node.py` 11 项（配置 URL 校验/远程必填/掩码/清 Key/环境变量锁定、结果与同曲 ID 改写、真实 uvicorn 节点 HTTP：鉴权、文件任务生命周期与产物白名单、空文件与失败任务、排队上限 503 与运行中删除 409、同曲 API 与非法 conditions、`RemoteComputeClient` 端到端交互），全套 **86 项**通过（无需 GPU/权重）；`compileall app.py core scripts tests voice_trace_compute.py` 与 `node --check static/app.js` 通过。
- 真实节点（RTX 5060 Ti 16 GB，`voice_trace_compute.py serve --host 127.0.0.1 --port 8766` 独立进程）+ 主软件（8765，临时切到远程设置）：
  - 节点健康：预热后 `ready=true`、`models.loaded=[aasist4, ast_music, audioset, spectra, wavlm_sv]`、显存约 5.2 GB、`vision` 已脱敏；主软件 `/api/health` 显示 `device=remote_api`、`compute_mode=remote`、`compute.remote.ok=true`、延迟约 5–30 ms；`POST /api/compute/test` 返回节点名/显卡/版本，设置接口只返回掩码。
  - 远程文件检测：`42e8930fc1b0/source.mp4`（737,920 B）在主软件提交，远程耗时 20.45 s，最终 `P(AI)=75.42%` 与历史本机一致；`spectrogram.png` 200（533,658 B）、`audio` MP3 200、证据切片 MP4 200（385,176 B）与 MP3 200（48,584 B）；4 组切片 URL 改写为本机任务路径；`compute.backend=remote`、`outputs_deleted_on_node=true`，节点任务目录已清空。
  - 远程同曲鉴定：原视频 A 与截取变速 WAV B（SHA 不同）远程 1.72 s 返回 `natural_variation_context`（复现一致度 44.7），A/B 媒体端点均 200；同文件重复上传短路 `duplicate_file`；节点临时任务已清理。
  - 独立 CLI：`info`、`check`（全部就绪）正常；`analyze` 不启 Web 完成同一 0.74 MB 样本（35.64 s，`P(AI)=75.42%`），工作目录生成 `result.json`、`spectrogram.png`、`visual_contact.png`、`av_sync.png` 与 `frames/`。
  - 前端：内置浏览器打开 `#/compute` 验证远程状态卡、节点指标、指南与服务胶囊；测后删除临时 `data/compute_settings.json`、测试任务目录并停止 8765/8766 进程。
  - 套件：`scripts/build_compute_kit.py` 生成 41 个文件，`VoiceTrace-v1.18.0-compute-kit.zip` 324,567 字节（SHA-256 见发行说明/`.sha256`）；压缩包不含模型、`app.py`、`static/`。

### 边界

- **远程模式不支持实时麦克风**（`WS /ws/mic` 返回明确错误并关闭）；远程节点只做离线文件检测与同曲鉴定。
- **节点无 TLS、只有 Bearer Key 鉴权**：仅适用于可信局域网/工作室；公网必须套 HTTPS 反向代理或隧道并保持 Key 保密；节点管理员技术上可见上传原文件；主软件远程模式隐私文案明确写「原文件会发送到你配置的节点」，不再声称「不上传云端」。
- 远程文件任务的证据切片在**主软件本地**按需从原文件生成（节点只返回结果与三类图像），首次回放需要本机 FFmpeg；远程同曲试听 MP3 在主软件本地生成。远程节点故障/Key 错误/超限/繁忙时任务失败并给出中文提示，已有历史不受影响；切回本机模式需重新预热本机模型。
- 单文件检测的模型权重、综合概率融合公式与其他维度阈值与 v1.17 相同；**在线网页版仍暂不提供**（`deploy/` 仅为未来社区共建储备，欢迎朋友加入完善在线版）；独立算力套件不是在线服务。
- 节点部署同样受模型许可约束（AASIST4 / Spectra 为 CC BY-NC 4.0、SOFIA 研究用途等，不能未授权商用）；仅可上传你有权处理的文件。

## [1.17.0] — 2026-12-26

### 新增

- **多声源旁证：同时双声重叠 / 无气口极速双音色交替（`core/multivoice.py` → `multivoice`，音频独立旁证，不改概率）**：回应用户「双人合唱的歌，AI 有可能将两个人的声音同时唱出来；正常人做不到同时发出两个人的声音，也做不到两个人的声音在极短间距来切换还没有气口」。入口 `analyze_multivoice(audio, sr=16000, *, content_type="music", source="unknown", face_visible_hint=None, thresholds=None)`，纯 numpy/scipy/librosa，不新增模型/权重；分析上限 60 s，有效浊音需 ≥2.5 s，16 kHz 单声道。
- **分项 A 同时双声重叠（权重 60%）**：STFT n_fft=2048、hop=160；主基频取 70–1000 Hz **最低显著谱峰**（避免 200+300 Hz 五度/八度和声被自相关锁到共同次谐波 100 Hz）；扣除主基频前 12 次整数泛音（掩码带宽 max(2 bins, 0.025×f_h)），对 70–1000 Hz 四分之一半音网格 `f_k=f_min·2^(k/48)` 做残差谐波和（最多 8 个谐波，权重 0.85^(h−1)，跳过被掩码谐波）。候选要求 |音程|≥2 半音、排除与主基频成 2–8 倍整数泛音关系（向上容差 0.65 半音、向下 1.25 半音，防气泡音/次谐波误报）、至少 2 个残差谐波 > 残差中位×2.5、残差谐波占比 share≥0.28、显著度 ≥ 主基频显著度×0.20 且 > 残差中位×3；连续段 ≥0.30 s（允许 80 ms 空隙桥接、帧占比 ≥0.45）计一段。累计双声 <0.85 s 的短碎片只给弱疑点、分数封顶 63。
- **分项 B 无气口极速双音色交替（权重 40%）**：RMS（1024/160）活跃帧 = `db>max(-42, peak-38) & flat<0.35`；MFCC 13 维（n_fft=512、hop=160、48 mel、fmin 60、fmax=min(7600, sr/2−100)）7 帧平滑；YIN f0；连续浊音内部非浊音 ≤4 帧（40 ms）桥接、最少 1.4 s；2.4 s 局部滑窗、0.8 s 步进，逐窗 z-score 后 SVD 第一主成分 20/80 分位初始化做确定性 2-means（20 次迭代），要求簇距 d≥1.25、簇内离散 ≤0.72；3 帧多数滤波后 RLE，单段 0.12–0.60 s、连续 ≥4 短段（≥3 次切换）且 2.2 s 内最多切换 ≥3 次；重叠候选合并后在合并区间重新聚类细化，要求内部最长非浊音间隙 ≤50 ms；输出切换次数、2.2 s 峰值切换数、单段中位 ms、d、簇内离散、同音高匹配 MFCC 距离与两簇中位音高差。仅检出极速换声时综合分向 50 收缩并封顶 63，不单独判强。
- **评分、档位与输出**：两项均未检出 38/100「未见双声重叠或极速换声」；双声 `dual_score=56+38×ev`（累计秒/1.0 占 0.50、最长段/0.8 占 0.20、(段数−1)/2 占 0.15、最大残差谐波占比/0.35 占 0.15），累计 <0.85 s 封顶 63；极速换声 `switch_score=56+38×ev_sw`，单独出现封顶 63；两项均存在 `0.60×dual+0.40×switch`；≥64 且存在双声 → `suspicious`「疑似多声源（双声重叠/极速换声·弱旁证）」，≥58 → `weak`「多声源迹象（弱疑点）」，≤42 → `natural`，其余 `normal`。输出 `available/applicable/verdict/label/tone/headline/summary/score/components/metrics/metrics_cards/events/time_ranges/explanations{for_ai,for_real,caveats}`；每事件含 `kind/onset/end/time_range/label/detail` 及读数（主/次基频、音程、残差谐波占比；切换次数、峰值、中位段长、簇距、内部最长间隙等）。`face_visible_hint` 仅表示是否持续检出主要人脸，不能判断单人/多人或排除画外和声。
- **接入**：`core/pipeline.py` 主流程在 prosody 后、av_sync 前调用并写入 `multivoice`（异常记入 `model_errors` 并回退）；实时麦克风 `finalize_quick_from_array` 同步接入；`core/scoring.py` 在顶层证据栏加入多声源 `for_ai`（双声 0.62×强度、极速换声 0.54×强度；多事件时**逐可疑片段立案**，各自绑定独立 `time_ranges` 与切片）与 `for_real`（0.38×强度），并追加多声源专项局限；`core/evidence_clips.py` 增加 `multivoice` scope 与遍历范围，多声源事件切片自动进入归纳组；**不进入综合概率、AV 五分量与其他维度阈值**。
- **前端、报告与科普**：结果页新增「多声源旁证」面板（指数 chip、两分量、4 张指标卡、事件表、逐事件切片链接、支持/反证与专项局限）；顶部 chips、复制结论、打印报告（新增多声源可疑片段表与切片下载链接）同步；技术原理页新增 v1.17 公式/阈值/失灵条件表与流程图节点；科普页新增第 7 条听觉线索「听 · 双声」并更新为 7 条听觉线索 / 7 条视觉线索与 13 条自查清单；首页概览步骤 05 补「多声源」。
- **测试与回归（仅工程验证，不是准确率声明）**：新增 `tests/test_multivoice.py` 9 项（独唱不误报、三度双声触发、五度双声触发、八度按设计排除、无气口极速交替触发、有换气间隙不触发、慢交替不触发、22.05 kHz 重采样、结构与 JSON 序列化）全部通过；全套 **75 项**通过，`node --check static/app.js` 与 `compileall app.py core tests` 通过。合成验证：220 Hz 独唱 38 natural；220+277 Hz 三度双声 87.8 suspicious（3.91 s）；220+330 Hz 五度双声 87.8；220+440 Hz 八度按设计 38 natural；0.19 s 同基频异共振峰交替 → 极速换声综合 63.0 weak；0.19 s 交替但段间 120 ms 停顿 → 0 换声 38 natural；0.9 s 慢交替 → 0 换声 38 natural。历史人声样本 12 个：11 个（`42e8930fc1b0`、`ead213891697`、`ec8767104a2b`、`9d690fd5764a`、`52cde0a02a02`、`2146affaafe2`、`50377901ecd2`、`615239300495`、`a97bf37c32f2`、`f5f5cda2745f`、`737b8ca6440b`）均为 38 natural、0 双声/0 换声；`fa2c2f47281e` 在 8.96–9.26 s（0.30 s）与 17.59–17.95 s（0.36 s）检出两段局部双声，累计 0.66 s，封顶后 63.0 weak「多声源迹象（弱疑点）」。本地 8765 完整流水线复测：`42e8930fc1b0` 多声源 38 natural，综合 P(AI) 75.42% 与 v1.16 一致；`fa2c2f47281e` 多声源 63 weak、两段事件在顶层逐片段立案并分别绑定切片（G2/G3），综合 P(AI) 43.23%（证据混杂）不受多声源旁证影响；前端结果页/科普页/技术页与打印报告（事件切片链接）均已验证。
- **边界**：真实双人合唱、重唱、和声伴唱、叠唱/双轨叠录、和声效果器、合唱团与背景人声会正常触发同时双声重叠；同度齐唱、八度叠唱与过弱第二声线会漏检；约德尔/真假声快切、口技/Beatbox、花腔、角色音、哭腔/笑腔颤音、快速咬字可误报极速换声；MFCC 不是说话人识别，不能证明是两个人。阈值是小样本工程设定，尚未用真实双人合唱/约德尔/更多 AI 双声样本系统评估；本模块只作旁证，必须回放事件切片核对画面人数、气口、现场与原始分轨。
- **版本与文档**：版本号同步到 `1.17.0`（`core/config.py`、`CITATION.cff`、`docker-compose.yml`、`MODELS.md`、`static/index.html` 静态资源 query）；同步更新 `README.md`/`README_EN.md`/`RELEASE_NOTES.md`/`ROADMAP.md`/`TECHNICAL_REPORT.md`/`docs/DEVELOPMENT.md`/`配置清单.md`/`开源与发布指南.md`/`快速上手.txt`。单文件检测模型权重、综合概率融合公式与其他维度阈值不变。

## [1.16.0] — 2026-12-26

### 新增

- **预备动作—协同发音（`core/preparation.py` → `av_sync.preparation`，仅可见人脸视频，独立旁证，不改概率）**：回应用户「有些动作神态或发音状态是给后面的音高做准备的；如翘舌转平舌不可能瞬切，真人会提前做舌位/口型预备，不会唱的人常缺少这种预备」。复用 `av_sync.py` 现有 15 fps 网格与 F1/F2/MIDI/db/gap/iaper/jawOpen/lipw，不新增模型/权重。有效帧 = 浊音 + 口颌特征有限 + 响度高于噪底 6 dB 且 > −36 dB，至少 `max(30, 2.5×fps)` 帧。可见口颌开合 `mouth = z(gap)+z(iaper)+[z(jawOpen) 若在有效帧 ≥55% 可用]`，唇宽 `lip_spread = z(lipw)`。每个候选要求目标后可见变化 ≥0.30 z 才评估，避免对几乎不动的口型硬判。
- **音高跃迁前口颌预备（55%）**：MIDI 3 帧平滑；比较 `[t-0.45,t-0.12]` s 与 `[t+0.12,t+0.36]` s 中位差 ≥2.0 半音、起音后 0.06–0.36 s 保持 ≥55% 幅度、0.55 s 非极大值抑制；视觉基线 `[t_on-0.62,t_on-0.40]` s、目标后 `[t_on+0.08,t_on+0.36]` s、预备窗 `[t_on-0.38,t_on-0.02]` s；预备窗峰值达到目标增益 ≥20% 且首次越过 25% 目标变化早于声学目标 0.04–0.40 s → `passed`，`lead_ms=(t_on−t_cross)×1000`。
- **元音/音色转换前唇形预动（45%）**：F1/F2 有效帧 ≥45% active；比较 `[tc-0.45,tc-0.22]` s 与 `[tc+0.18,tc+0.42]` s 中位差，F1 ≥90 Hz（归一 140 Hz）或 F2 ≥150 Hz（归一 220 Hz，需 lipw 可用），按较大标准化变化取主维并 0.55 s NMS；F1 映射 `mouth×sign(dF1)`，F2 映射 `lip_spread×sign(dF2)`；视觉基线 `[tc-0.55,tc-0.30]` s、目标后 `[tc+0.18,tc+0.42]` s、预备窗 `[tc-0.28,tc-0.02]` s；预备窗峰值 ≥20% 目标增益且首次越过 25% 早于 `tc` 0.04–0.30 s 判提前。
- **计分、档位与输出**：每类 ≥3 次可评估事件才出分；单类 `raw = 50 + 40×clip((0.55−pass_rate)/0.55,−1,1)`，`conf = min(1,N/5)`，`score = 50+(raw−50)×conf`；两类可用时 `0.55×音高 + 0.45×元音`，仅一类时权重归一为 1 并乘 0.85 单模态收缩。判定：`score≥64` 且至少一项 ≥64 → `suspicious`「预备动作不足（弱旁证）」；`≥58` → `weak`「预备动作偏少（弱疑点）」；`≤42` → `natural`「预备动作与目标方向匹配」；其余 `normal`「预备动作处于常见范围」。输出 `available/applicable/verdict/label/tone/headline/summary/score/components/metrics/metrics_cards/events/time_ranges/explanations{for_ai,for_real,caveats}`；4 张 metrics card：音高跃迁前口颌预备、元音/音色转换前唇形预动、目标特异性预备率、未预备事件；事件 `time_range` 进入证据切片，可回放目标前 0.2–0.4 s 至目标后核对。
- **接入**：`core/av_sync.py` 在口腔状态之后调用并异常回退 `unavailable`，`metrics["preparation"]` 写指标，`metrics_cards` 增加「预备动作—协同发音」摘要卡，返回新增 `preparation` 字段；`core/scoring.py` 把 `for_ai` 前 2 条按 0.60×强度、`for_real` 前 1 条按 0.40×强度加入顶层证据与局限；`core/evidence_clips.py` 增加 `preparation` 范围（`_SCOPE_LABELS`/`_iter_evidence_lists`）自动绑定切片；`anticipation` 旧分量说明指向 v1.16 目标特异性预备。**不进入 AV 五分量、声画置信度与综合概率**。
- **前端与报告**：结果页 AV 区新增「预备动作—协同发音」面板（指数 chip、说明、分项进度条、4 张指标卡、事件表：声学目标/目标时刻与切片/预备判定/目标后可见变化 z/目标前完成幅度/首次越线提前量、for_ai/for_real 与专项局限），顶部 chips 与复制结论/打印报告新增本项；技术原理页新增 v1.16 说明与公式/失灵条件表；科普页新增第 13 条视觉线索「看 · 预备」并更新引导为 7 条视觉线索；首页概览步骤 06 补「预备动作」。
- **测试与实测回归（仅工程验证，不是准确率声明）**：新增 `tests/test_preparation.py` 9 项（自然音高预备、缺失音高预备触发可疑、自然元音预备、缺失元音预备、F2 唇宽路径、无 jaw 回退、平坦信号 unavailable、无人脸 unavailable、结构/权重/JSON 可序列化）；全套 **66 项**通过，`node --check static/app.js` 通过。4 个历史有脸视频样本完整 AV 实测：`42e8930fc1b0` 40.1「匹配」提前起势 3/4（仅元音启用，单模态收缩）；`ead213891697`（db66）39.9「匹配」5/7；`ec8767104a2b` 53.1「常见」3/6（元音中位提前 266 ms）；`9d690fd5764a` 53.1「常见」3/6；均未达弱疑点，AV 五分量与综合概率不受影响。本地 8765 服务完整流水线（含 Demucs 分离与画面检测）重跑 `42e8930fc1b0`：`preparation=40.5`「与目标方向匹配」（音高 1/3、元音 5/5），综合 P(AI) 75.4%、AV 36.4，8 条事件表、证据切片、前端面板、复制结论/打印报告与科普/技术页均验证通过且无控制台错误。
- **边界**：MediaPipe 478 点不含舌头关键点，**不能识别翘舌/平舌或直接追踪舌尖**，只用可见口颌开合/唇宽 + F1/F2/音高作代理；不会唱歌的真人初学、紧张、轻声/假声/头声、闭口音、慢歌长音、遮挡、侧脸、美颜滤镜、15 fps 抽帧与整体音画偏移都会造成缺失或误判；AI 歌声/高拟真对口型也可能学会协同发音，有预备不能反证真人；分数低不能证明口型一定自然，分数高不能单独定性 AI 假唱。
- **版本与文档**：版本号同步到 `1.16.0`（`core/config.py`、`CITATION.cff`、`docker-compose.yml`、`MODELS.md`、`static/index.html` 静态资源 query）；同步更新 `README.md`/`README_EN.md`/`RELEASE_NOTES.md`/`ROADMAP.md`/`TECHNICAL_REPORT.md` §5.19 与已知局限 12/`docs/DEVELOPMENT.md`/`配置清单.md`/`开源与发布指南.md`/`快速上手.txt`。单文件检测模型权重、综合概率融合公式与其他维度阈值不变。

## [1.15.0] — 2026-12-26

### 新增

- **同曲鉴定（`core/same_song.py`，独立旁证模块，不是 AI 概率）**：回应「AI 不知疲倦、可以用同一模板反复复现；真人每唱一遍都会不同」与「情绪、疲惫、嗓子状态、环境、设备更换都会导致两次发挥明显不同」。上传两段不同时期的同一首歌（音频/带音轨视频），先各自用 Demucs（htdemucs）分离人声；先用 F0 归一化自相关（100 fps，65–1000 Hz，能量门限 `max(0.0012, p95×0.035)`，peak≥0.48）追踪基频，映射为 10 fps、12 维音级 chroma 旋律骨架（浊音帧不足 8% 时回退频谱 chroma），12 个循环移调搜索最佳调性 + Sakoe-Chiba 带宽 DTW（零向量帧：双侧静音 cost=0、单侧静音 cost=1）确认是否同曲/同段落（门槛 62%，允许不同调、轻微变速与剪辑）；再由 A→B 时间映射把 B 段 F0/RMS/起音包络（100 fps）与 MFCC（50 fps）逐帧映射到 A 轴比较。
- **五维复现一致度（0–100）**：音高 32%（`d_eff=0.7×|音高中位偏差|+0.3×P90`，先扣全局移调；`100×exp(−(d_eff/34)^1.45)`）+ 节奏/起音 28%（起音峰中位残差指数 55% + 起音包络相关 20% + 发声/停顿一致率 25%）+ 音色/共鸣 20%（13 维 CMVN-MFCC 中位欧氏距离 `d`，`100×exp(−(d/1.55)^1.35)`，另给谱质心差八度）+ 语气/动态 12%（`65%×100×exp(−(ΔdB/3.2)^1.4)+35%×100×max(0,RMS包络相关)`，各段按 75 分位归一）+ 波形细节 8%（±2 s 搜索最大归一化相关，`100×clip((r−0.35)/(0.97−0.35),0,1)`）；缺失模型自动按可用分项重归一。
- **判定顺序与阈值**：① SHA-256 相同 → `duplicate_file`（同一份文件，score=100，不输出分项/窗口）；② 内容相似度 <62%、时长比不在 0.45–2.2 或浊音重叠 <1 s → `different_song` / `length_mismatch` / `insufficient_overlap`；③ 波形最大相关 ≥0.975 → `near_duplicate`（几乎同一段录音：复制/重编码/同源导出）；④ 综合 ≥85 且音高 ≥88、节奏 ≥82、音色 ≥80、动态 ≥82 → `suspicious_reproduction`（填了条件变化则 label 为「跨情境仍高度一致 · 疑似同一模板/同源生成（强旁证）」）；⑤ 综合 ≥65 → `similar_but_not_extreme`；条件有变化且综合 ≥78、音高 ≥85、节奏 ≥78 → `cross_context_high_similarity`（tone=mixed）；⑥ 其余 → `natural_variation`（有变化时 `natural_variation_context`「差异明显 · 条件变化可部分解释，不能反推真人」）。
- **情境条件差异 6 轴（`conditions`，选填，不改原始分数，只进入解释）**：`same_device`（true=相同，false=换了设备）、`same_environment`（true=相同，false=换环境）、`same_processing`（true=基本一致，false=修音/混音变了）、`body_state_changed`（true=疲劳/感冒/咽喉不适等变化）、`emotion_changed`（true=情绪/演绎意图明显变化）、`long_gap`（true=相隔较久）。未填项保持未知、不当作相同；返回 `changed_labels/same_labels/unknown_labels/changed_count/same_count/any_changed/cross_context_suspicious`。核心逻辑：**有变化时出现低一致度不能反推真人，仍高度一致更值得复核**。`observed_difference_clues` 自动报告：谱质心中位差 ≥0.12 八度、响度 P90 差 ≥2.5 dB 或 RMS 包络相关 <0.80、起音中位残差 ≥30 ms、音高 P90 ≥25 音分。
- **局部窗口**：5 s 窗 / 2.5 s 步长，最多约 95 个窗口；每个窗口含 `a_start/a_end/b_start/b_end/local_similarity/pitch_dev_cents/mfcc_distance/rms_diff_db/frames/is_suspicious`（局部 50% 音高 + 30% 音色 + 20% 动态，按可用重归一；≥85 标 hot）；窗口时间已加回首尾静音偏移，可直接 seek 原始文件。
- **后端（`app.py`）**：新增 `SAME_SONG_DIR=data/same_song`、独立状态/事件与 `SAME_LOCK`；GPU 串行锁 `_JOB_SLOT` 与队列上限 `_active_job_count` 合并单文件与同曲任务；过期清理同时覆盖 `data/same_song`；`_same_song_thread` 每轨先解码混音算 `mix_rms`，再 Demucs 分离；若人声 RMS < `max(0.0015, 0.02×mix_rms)` 或分离失败，回退混音并发出提示（`stems[which].used="mix_fallback"`），结果追加「弱旁证」说明、`limits.stem_fallback=True` 并在局限首条标注；每轨截取前 245 s 输入、最多比较 240 s。新接口：`POST /api/same-song`（`file_a`/`file_b` + 选填 `conditions`；单文件 ≤ `MAX_UPLOAD_BYTES`，空文件 400，条件非对象/非布尔 400）、`GET /api/same-song/{id}`、`GET /api/same-song/{id}/result`、`GET /api/same-song/{id}/media/{a|b}`（视频且浏览器兼容编码/封装直接返回原视频，否则返回 MP3 试听）、`GET /api/same-song/{id}/audio/{a|b}`；`/api/health` 增加 `same_song{available,version:1,max_seconds:240}`；访问口令中间件自动覆盖。
- **前端（`static/index.html` / `app.js` / `styles.css`）**：导航新增「同曲鉴定」（`#/same`）；新增科普 hero、双文件槽（点击/键盘/拖拽/更换/移除/跨重渲染保留，音频或带音轨视频、至少 3 s、文件大小校验）、6 项条件下拉、开始/处理中页（进度条 + 事件日志 + 阶段百分比 4→8→10/35→36/62→68→88→100）、结果页（判定卡、大号复现一致度与 65/85 刻度、同曲匹配 chips 与回退警告、A/B 对照播放器 + 同步播放/暂停/回到开头、情境条件面板与差异线索、5 个分项卡及公式/指标、局部窗口网格、证据解读、方法与局限、免责声明、复制结论/导出 JSON/重新比对）。视频在 mp4/mov/m4v/webm + H.264/VP8/VP9/AV1 时直接 `<video>` 原视频，HEVC 等自动退回 MP3 试听（避免黑屏无声）。结果页支持 `#/same-job/<id>` / `#/same-result/<id>` 路由与 1 s 轮询。
- **测试**：新增 `tests/test_same_song.py` 12 项（SHA-256 重复文件短路、同音频 near_duplicate、allpass g=0.85 模板复现 suspicious≥85、类人变体非 suspicious、不同旋律 different_song、+3 半音仍同曲、过短抛 SameSongError、波形时移相关、条件全变化/全一致/未知项不视为相同、JSON 可序列化）；全套 **57 项**通过，`node --check static/app.js` 通过，`compileall app.py core tests` 通过。

### 回归（仅工程验证，不是准确率声明）

- **合成样本**：`a.wav` vs `template.wav`（g=0.85 全通）→ `suspicious_reproduction` 97.4（音高 100 / 节奏 95 / 音色 99.9 / 动态 100 / 波形 85.7，因合成音轨 Demucs 输出 RMS 0.0006 远弱于混音 0.2321 触发混音回退，页面明确标弱旁证）；`a.wav` vs `human.wav`（14 音分抖动、45 ms 时值、6% 时长、24 音分颤音、2.2 dB 强度、亮度 1.18、加噪）→ `natural_variation_context` 61.0（音高 57.2 / 节奏 58.9 / 音色 83.6 / 动态 78.9 / 波形 0）；`a.wav` vs `other.wav` → `different_song` 内容 33.4%。
- **真实样本**：`50377901ecd2` 29.39 s 竖屏直播视频与「同段音频 0.985× 变速 + 1.8 kHz +2.5 dB EQ + 0.9× 音量」变体 → 两轨均 Demucs 人声分离，`natural_variation_context` 57.3（内容 96.4%，音高 36.8 / 节奏 65.4 / 音色 82.7 / 动态 88.7 / 波形 0，11 窗 3 hot）；转 H.264 480p 后再测 → 57.9，`browser_video=True`，`/media/a` 返回 `video/mp4`，结果页 `<video>` 与音频播放器点击局部窗口后同步跳转并播放（A/B currentTime≈3.61/3.71 s，paused=false）。
- **条件表单回归**：修正 `same_device/same_environment/same_processing` 的 true=「相同」语义在界面选项值与后端解释间的映射（之前选「不同」会发送 true 被当成相同）；修复后页面选「不同（换了设备）」+「情绪有明显变化」正确显示「条件有变化（2 项）· 录音设备/话筒/声卡、情绪与演绎意图」。修复同曲结果页长门槛 chip 因 `white-space:nowrap` 溢出卡片的问题；负零时移显示为 0。
- 单文件检测的模型权重、综合概率融合公式与其他维度阈值不变；版本号同步到 `1.15.0`。

## [1.14.0] — 2026-12-26

### 新增

- **美颜/磨皮滤镜干扰评估（`core/beauty.py` + `core/vision.py::_extract_beauty_features`）**：回应「有些提示人脸可能有点 AI 痕迹，其实可能是带了美颜效果」。直播/短视频美颜会抹平毛孔、细小阴影和皮肤纹理，使裁剪后的人脸在 Smaug 眼中变成「过于干净、像合成图」，导致 `p_face_ai` 轻易冲到 90%+ 的非特异性高分。新增逐帧像素统计（仅 numpy/OpenCV，不新增模型权重、不增加显存）：Haar 最大人脸框轻微内缩（3%）→ 统一缩放到 256 px 宽 → YCrCb 肤色掩膜（Y>55、133<Cr<180、80<Cb<135，中央 15–85%×12–92% 区域，gray>40，形态学开运算 + 腐蚀，有效肤色像素 ≥300）→ 计算 `grad_ratio = 皮肤 Sobel 梯度中位 / 人脸强边缘 p95` 与 `flat_frac = 皮肤中梯度 < max(1.2, 0.03×p95) 的占比`；单帧分 `score = 100 × (0.60×clip((0.22−grad_ratio)/0.12, 0, 1) + 0.40×clip((flat_frac−0.08)/0.17, 0, 1))`；全片取有效帧中位数。阈值：≥60「美颜/磨皮滤镜疑似」、35–59「可能有轻度美颜/平滑」、<35「未见明显美颜/磨皮特征」；有效人脸帧 <3 时判不可用。
- **「人脸区域复核」门控（`core/beauty.py::resolve_face_clue` + `core/scoring.py`）**：全画面 P(AI)<50% 且 `p_face_ai≥50%` 时，只有**未检出明显美颜/磨皮**才置 `verdict=face_ai_clue` 并进入顶层 AI 证据（权重 0.70）；若美颜疑似 ≥60，保留全画面原判决，新增 `face_ai_review_confounded=True`，不把高人脸复核分当作局部 AI 线索，改为在反证/caveat 中说明「更可能来自美颜/磨皮滤镜」。全画面 P(AI)≥50% 时原判决不变，只标记 confounded 并在 `for_ai` 中不计入额外人脸证据（`core/scoring.py` 跳过该条）。`model_agree` 在 confounded 时不计入 face 分支。**美颜指数不参与画面 AI 概率，也不改写音频 AI 概率**；模型权重、融合公式与其他阈值不变。
- **结果 JSON 扩展**：视觉结果新增顶层 `beauty_filter`（`available/score/label/suspected/level/valid_frames/total_frames/per_frame_score/metrics/thresholds/method/note/reason`）、`face_ai_review_confounded`、`face_ai_clue`；每帧新增 `beauty_score/beauty_grad_ratio/beauty_flat_frac`；`metrics` 新增 `beauty_filter_*` 与 `face_ai_review_confounded`；`components` 新增「美颜/磨皮滤镜疑似（干扰旁证，不参与画面 AI 概率）」；`metrics_cards` 新增美颜评估卡；`faces` 与 `headline/summary/branch` 同步改写。`core/vision.py` 的不可用结果也返回结构化的不可用美颜字段，旧结果 JSON 缺字段时前端/报告自动降级不报错。
- **结果页、打印报告与科普/技术页**：结果页画面区新增「美颜/磨皮滤镜评估」面板（指数、标签、有效帧、皮肤梯度比、平坦皮肤占比、阈值与局限）；confounded 时标签改为中性的「人脸复核偏高 · 疑美颜干扰（不作 AI 线索）」，不再显示红色「人脸区域疑似 AI」；逐帧明细表新增「美颜疑似」列；逐帧图表黄点改称「人脸原始复核 P(AI)」；打印报告新增美颜卡片与「美颜疑似」列；科普页「看 · 画面 AI」与技术原理页补充美颜误报说明、公式、阈值与实测回归。
- **单测**：新增 `tests/test_vision_beauty.py` 6 项（像素分边界、标签阈值、不足 3 帧不可用、中位数聚合、轻度美颜档、门控规则 6 种组合），全套 **45 项**通过（纯 numpy；CI 不依赖 OpenCV/PIL/Torch）。

### 回归（便携版历史样本采样帧，仅工程验证，不是准确率声明）

- **高美颜 + 高人脸复核样本降级为美颜干扰**：`50377901ecd2`（p_ai 1.37%、p_face 98.5%）美颜疑似指数 **96.8**（grad_ratio 0.0956 / flat_frac 0.2415，有效 12/12 帧）→ 不再标 `face_ai_clue`，全画面仍为真实；`615239300495` 0.46%/96.36% → 指数 85.0；`a97bf37c32f2` 8.44%/94.81% → 88.9；`d438a71acbf2` 0.45%/72.88% → 89.8；`08438a3b49b8` 0.77%/57.99% → 95.0；`03eb355b4102`（=52cde0a02a02，0b740）7.09%/96.94% → **60.6**（刚好过阈值，grad_ratio 0.1373 / flat_frac 0.1588）。以上六个样本的 `verdict` 均由 `face_ai_clue` 改为全画面真实，`face_ai_review_confounded=True`。
- **未通过人脸复核但美颜明显的样本只显示干扰提示，不改判决**：`f5f5cda2745f` 0.17%/1.58% → 指数 78.2；`fa2c2f47281e` 10.62%/2.94% → 66.8；`737b8ca6440b` 0.43%/18.48% → 92.1；`2146affaafe2` 1.01%/49.46% → 95.7（`p_face_ai` 未过 50%，不触发 confounded）。以上样本原判决（真实/倾向真实）均未改变。
- **有效人脸帧不足保护**：新样本 `191a7ef36b30` 仅 1 个有效肤色人脸帧（重跑后 face_frames=1）→ 美颜评估 `available=False`，`score=None`，不凭单帧下结论。
- **低美颜对照**：调研阶段无美颜/低平滑样本（如 ea22 0、23840 29）指数明显低于 35；但样本量小、均为直播场景，阈值属于工程启发式，仍需更多标注样本校准。

## [1.13.0] — 2026-12-26

### 新增

- **口腔状态升级：张口时的可见内口腔空腔检测（`core/av_sync.py::_mouth_visual_features` + `core/oral_state.py`）**：解决 v1.12 只检查“嘴有没有张开”、会把“嘴唇已明显张开但舌体/牙齿填满可见口腔”判成“较匹配”的漏检。对每帧内唇 18 点轮廓内的像素，以同帧脸颊/鼻尖肤色亮度中位数为分母计算相对亮度：暗色口腔空腔阈值 `<0.45`，亮色组织（舌面/牙齿/唇缘）`≥0.55`。在“高需求帧且嘴唇明显张开（`gap/IOD≥0.085`、`iaper≥0.012`）”的帧上统计 `cavity_ratio` 与 `tissue_ratio`；当 `cavity_ratio<0.15` 且 `tissue_ratio≥0.55` 记为“张口但可见空腔不足”。累计时长 ≥0.50 s 才启用第三分量（权重 45%）：占高需求张口帧 ≥45% +30、≥30% +22、≥18% +12、≥8% +4；暗腔中位 <8% 且阻塞 ≥0.8 s 再 +6，张口间距中位 ≥0.13 再 +4；张口帧空腔不足 ≤8%/≤18% 且阻塞 <0.5 s 分别回调 10/5 分。仅当第三分量 ≥56 时采用 `0.35×开口响应 + 0.20×需求耦合 + 0.45×可见空腔`，综合分取 `max(加权分, v1.12 旧分)`；否则回退 v1.12 的 60/40 路线，避免历史样本误报。强疑点门槛：阻塞 ≥0.50 s、占高需求帧 ≥30%、第三分量 ≥62 且总分 ≥62；弱疑点门槛：阻塞 ≥0.50 s、占比 ≥18%、第三分量 ≥56 且总分 ≥56。**仍只作可解释旁证，不改写 AV 五分量、声画置信度与综合概率**。
- **口腔空腔的边界声明与可视化**：仍明确说明 MediaPipe 478 点没有舌头关键点，本指标只是“内唇前侧可见区域”的像素近似，不能直接看见舌体、不能做构音诊断；“张口却无暗腔”既可能是舌体拱起/挤嗓子导致共鸣空间没打开，也可能是口型与音轨不同源，必须结合原始视频与人工听审复核。结果页口腔面板新增第三分量、三行分量卡、含“可见暗腔 / 组织填充”列的事件表，以及 4 个空腔事件（`cavity_blocked`）和 6 段合并时间范围；证据标题、打印报告、技术原理页与科普页「看 · 口腔」同步更新。
- **证据切片归纳去重（`core/evidence_clips.py` v2 + 结果页/打印报告）**：同一条证据仍保留独立 `clip`，但把起止时间各相差 ≤0.35 s 的证据聚合为 `G1/G2…` 组，每组只保留一份播放/下载入口。每条 `clip` 新增 `group/group_size/group_label`；顶层 `evidence_clips` 升级为 `version=2`，新增 `groups/group_count/shared_group_count/unique_count/merged_duplicates/note`，组内记录 `members`（scope、side、title、time_ranges）、`fallback_count`（无独立时间范围、统一回退时间轴高疑窗的条数）与代表 URL；共享组优先选“综合解释”成员作为代表。旧任务（无 `evidence_clips` 或版本 <2）在读取结果时自动重新分组，不重新推理。
- **结果页「证据切片归纳」面板**：顶部按组展示 G1/G2… 卡片（时间范围、共用条数、合并的重复播放器数、成员摘要、回退说明、播放视频/只听音频/下载）；下方每条证据改为紧凑引用“切片 Gx · 时间 · N 条证据共用 + ▶ 播放本组切片”，点击跳转到对应组卡片并自动展开播放器。非共享组（仅 1 条证据）仍保留内联播放器。打印报告在证据列表前新增归纳说明，证据条目附组号、共用条数与引用链接。
- **新增/扩充单测**：`tests/test_oral_state.py` 新增 3 项（组织堵塞触发强疑点、暗腔充足保持自然、0.2 s 短堵塞不触发），共 8 项；`tests/test_evidence_clips.py` 扩展为 10 项（v2 分组、共享组代表选择、回退元数据、旧版重挂）。全套单元测试 **39 项**通过，`node --check static/app.js` 通过。

### 回归

- **新样本 `191a7ef36b30`（20.71 s 竖屏直播录屏）**：综合 P(AI)=90.2% 不变；口腔状态 `suspicious`、总分 **62.6**（旧 v1.12 为 40.4“较匹配”）、标签“张口但内口腔可见空腔不足”、headline“嘴唇明显张开，但可见内口腔空腔不足（张口帧被亮色组织占据，仍发出洪亮/高亮声音）”；三分量 38.0（35%）+44.0（20%）+90.0（45%）=62.6；高需求帧 65、其中明显张口 61、张口却被判定空腔不足 55 帧（占全部高需求帧 84.6%，约 3.67 s）；张口帧暗腔中位 8.17%、组织填充中位 85%；空腔不足帧暗腔中位 7.63%、组织填充中位 85.44%；产出 7 个 `cavity_blocked` 事件与 6 段合并时间范围。
- **历史样本防误报回归**：0b740 仍 40.4“较匹配”（暗腔中位 52.8%、组织 33.5%、不足 0%，回退 60/40）；2146 仍 38.0“较匹配”（暗腔 30.2%、不足 1.8%，回退几何）；fa2c 仍 54.8“常见”（张口帧空腔不足 16.5%，但空腔分量 54.0 未达 56 门槛，继续旧权重）；737b 仍 57.2“弱疑点”（高需求明显张口帧 0 个，像素空腔不启用，旧 60/40）。四个样本综合 P(AI) 均未变（87.5 / 84.85 / 43.23 / 51.0）。
- **证据切片归纳实测**：新样本 29 条证据 → 3 组、2 个共享组，合并 26 个重复播放器；G1 00:00.0–00:05.0 共 2 条（综合解释口腔证据 + 口腔模块证据），G2 00:00.5–00:15.5 仅 1 条（多模型同窗一致保留内联播放器），G3 00:11.5–00:18.6 共 26 条（26 条均无独立时间范围，统一回放时间轴高疑窗）；旧任务 `0da1d8b4c8d7` 打开时自动补挂 `version=2`；结果页点击“播放本组切片”可跳到 G1/G3 卡片并展开播放器，G1 视频/音频/关键帧接口与 G3 视频切片实测均返回 200。
- 修复 summary 在“闭合失配为空但张口空腔区间存在”时显示“可疑区间：无”的问题，改用合并后的 `overall_span_txt`。
- 模型权重、综合概率融合公式与其他维度阈值不变；版本号同步到 `1.13.0`。

## [1.12.0] — 2026-12-26

### 新增

- **口腔状态—发声开口一致性旁证**（`core/oral_state.py` + `core/av_sync.py`）：针对「洪亮/明亮/高音持续出现时内口腔本应打开；若舌体拱起遮挡内口腔则音发不出来」，新增两个分量——① 洪亮发声时的口腔开口响应（60%）：在有效有声且人脸可见帧上构造发声需求（0.45×响度z + 0.30×log2谱质心z + 0.25×音高z）并取前 30% 为高需求帧；若其中内唇间距/眼距 < 0.035、jawOpen < 0.18 且内唇开口面积低于本人有声帧第 35 百分位，且持续失配 ≥0.50 s，则按失配占比（≥45% +28、≥30% +20、≥18% +10、≥10% +4）与极端闭合（gap<0.02 且 jawOpen<0.08 ≥0.40 s 再加 6）计分；高需求时开口度明显更大则保守回调 7–12 分；② 开口度随发声需求的变化（40%）：内唇间距 + 内唇开口面积（`iaper`，内唇 18 点轮廓面积/脸宽²）+ jawOpen 合成可见开口度，比较高需求帧与其余有声帧的 Δz，并计算发声需求—开口度 Spearman ρ/p（负相关加 16；显著正相关减 6–12）。综合分 ≥62 明显不匹配、56–61 弱疑点、≤44 较匹配；**只作可解释旁证，不改写 AV 五分量、声画置信度与综合概率**。
- **口腔状态的边界声明**：MediaPipe Face Landmarker 478 点不含舌头关键点，本模块只能以可见开口度近似「内口腔是否打开」，不能直接看见舌头或做构音诊断；手持麦/手部遮挡、侧脸低头、闭口音、轻声/假声/头声、哼鸣、镜头切换、伴奏/和声串入与 15 fps 抽帧均可能造成假失配或漏检。结果页 AV 区新增口腔状态组件/指标卡/事件表/证据，打印报告、技术原理页、科普页新增「看·口腔」条目。
- **每条证据可追溯到视频/音频切片**（`core/evidence_clips.py` + `GET /api/jobs/{job_id}/evidence-clip`）：结果 JSON 中顶层与各辅助模块的每条证据都绑定 `clip`（`start/end/label/video_url/audio_url/poster_url/download_url`）。时间范围优先取证据自带的 `time_ranges`（口腔失配事件、多模型同窗一致窗口、局部可疑段），否则回退时间轴峰值窗口附近；切片长度 5–15 s 并缓存于 `data/jobs/<id>/clips/`。视频任务按需输出**带原画面与原声的 MP4 切片 + 独立 MP3 音频切片 + 关键帧 JPG**；纯音频任务输出 MP3 切片；接口支持 Range 断点播放与 `download=1` 下载。旧任务在读取结果时自动补齐切片元数据。
- **结果页与报告**：每条证据下方新增「证据切片」条（时间范围 + 播放视频切片/只听音频切片 + 下载），点击在证据下方内联播放；打印报告证据列表附切片时间与下载/音频/关键帧链接，并新增口腔状态章节。
- 新增 `tests/test_oral_state.py`（5 项）与 `tests/test_evidence_clips.py`（9 项）纯逻辑单测，全套单元测试 **35 项**通过。

### 回归

- 6 个历史视频样本同口径实测（仅工程校准，不是准确率声明）：0b740 口腔失配 2.6%、Δz=+0.63 → 40.4 较匹配；2146 3.5%、Δz=+1.08 → 38.0 较匹配；f5f5 7.0%、Δz=+1.23 → 38.0 较匹配；737b 高需求帧 29.4% 嘴几乎未张开（约 1.0 s）→ 57.2 弱疑点；ea22 22.2%（约 1.4 s）→ 57.2 弱疑点；fa2c 虽有 24.8% 散在闭合帧但整体 Δz=+0.52、ρ=+0.30 → 54.8 常见，未进入顶层口腔 AI 证据。
- 全流程在 0b740 视频上重跑：综合分 87.5% 不变，口腔状态 40.4，36 个证据条目全部带切片元数据；证据切片接口实测 MP4/MP3/JPG 均 200、Range 请求 206、下载响应头正确。
- 模型权重、综合概率融合公式与其他维度阈值不变；版本号同步到 `1.12.0`。

## [1.11.0] — 2026-12-26

### 新增

- **大动态跨度—音色统一旁证**（`core/physiology.py::assess_dynamic_timbre`）：在浊音帧上统计 p95–p5 的音高跨度（半音）、响度跨度（dB）、明亮度/谱质心跨度（八度）；音高 ≥12 半音、响度 ≥15 dB、明亮度 ≥1.5 八度任一轴记为大动态轴，命中 ≥2 轴（或音高 ≥24 半音极端音区）且低/高音区 MFCC 音色距离 `d≤0.86`（极端音区放宽至 `d≤0.95`）时，音色分量再 +6，并生成「大动态跨度下音色仍高度统一」组合线索（强度 0.68；三轴全中 0.74）。仅作可解释 AI 疑似旁证，**不参与综合概率融合、不输出真实反证**。
- 生理约束卡新增「大动态跨度—音色」指标卡，输出 `loudness_range_db_p95_p5`、`brightness_range_oct_p95_p5`、`dynamic_large_axes`、`dynamic_uniform_timbre` 等字段；结果页/打印报告/技术原理页/科普说明同步更新。
- 新增 `tests/test_physiology.py` 7 项纯逻辑单测，全套单元测试 21 项通过。

### 回归

- 同口径重算 24 个历史片段：仅 4 个不同 AI/疑 AI 样本触发（0b740 生理 72.2→75.2、2146 64.0→67.0、c90b 70.0→73.0、e679 74.0→77.0）；此前弱疑点、正常档及真人与疑似真人样本（b0b1、f5f5 等）均不触发、分数不变。
- 模型权重、综合概率融合公式与其他维度阈值不变；版本号同步到 `1.11.0`。

## [1.10.3] — 2026-12-26

### 变更

- 明确「**在线网页版暂不提供**」：作者暂无云服务器、域名备案与长期运维条件，因此 README（中英文）、快速上手、发行说明、路线图、支持文档、贡献指南与 `deploy/README.md` 均不再把在线版列为当前可用的安装方式，改为说明未来欢迎有云服务资源或后端/运维经验的朋友加入共建；`deploy/`、Docker 与公开模式代码仅作为社区共建技术储备保留。
- 同步更新 `README_EN.md`、`ROADMAP.md`、`SUPPORT.md`、`CONTRIBUTING.md`、`开源与发布指南.md` 中的安装路线说明；版本号同步到 `1.10.3`。
- 检测算法、模型权重与评分阈值不变（同 v1.10.0 检测能力）。

## [1.10.2] — 2026-12-26

### 变更

- 作者寄语、README（中英文）、快速上手与发行说明补充实测背书：开发期用**一百多个 AI 假唱直播与真人真唱直播案例**做过批量对照测试，**全部判断正确**；其中仅 **2 个真人案例在 60% 左右，其余真人案例均未超过 60%**；对已确认 AI 案例的综合判别表现最高约 **98%**（同时保留“内部测试集、非绝对保证”的免责说明）。
- 明确价值立场：**用 AI 假唱冒充真唱、借信息差骗取信任和流量本质上是一种欺骗，是对真正热爱和从事音乐的人典型的劣币驱逐良币**；反对的是欺骗行为本身，不是 AI 技术，也不针对未经核实的个人。
- 检测算法、模型权重与评分阈值不变（同 v1.10.0 检测能力）；版本号同步更新到 `1.10.2`。

## [1.10.1] — 2026-12-26

### 新增与变更

- **作者背书与寄语**：README（中英文）新增「作者的话 · 让真实回归真实」、作者多年音乐/演唱背景说明、开发初衷、给普通听众的听辨建议、欢迎共建邀请与免责声明；同步写入 `快速上手.txt` 与发行说明。
- **品牌图标**：新增透明底品牌应用图标（`static/assets/voicetrace-icon-1024.png`、512/192/180/32 PNG 与多尺寸 `favicon.ico`）；网页顶栏、浏览器 favicon、Apple Touch 图标、桌面快捷方式与便携版启动器 ICO 全部切换为新图标；新增 `scripts/make_brand_icons.py` 可复现生成各尺寸。
- **原文件与时长提示**：在 README、README_EN、快速上手与发行说明中明确提示——上传的音频/录屏应为原始、无损伤、无二次转码/剪辑/特效的文件；视频/音频越长，可分析窗口、声画同步片段和旁证越充分。

### 未改变

- 检测算法、模型权重、融合评分与阈值均与 v1.10.0 相同；本次为文档、图标与界面品牌资源更新。

## [1.10.0] — 2026-12-26

### 新增

- **神态—歌声情绪一致性（`core/affect.py` → `av_sync.affect_congruence`，视频可见人脸时启用，仅旁证不改分）**：
  - 利用 MediaPipe 52 项表情 blendshape（mouthSmile / mouthFrown / browDown）与几何嘴角上移（相对内唇中心、按眼距归一）交叉识别笑意帧；用音区（中位 MIDI）+ 音色明暗（中位谱质心）构造声学情绪代理 `V = 0.55×音区分 + 0.45×明暗分 ∈ [-1,1]`（−1 低沉偏暗 … +1 明亮高扬）。
  - 静态分量（55%）：持续笑意 + 低沉偏暗（如「神态开心、歌声低沉悲伤」）或紧绷/皱眉 + 明亮高扬等保守阈值加分；动态分量（45%）：先对张口度 `mar` 做最小二乘回归剔除「高音张嘴拉平嘴角」的假相关，再将残余笑意与歌声情绪代理各平滑 0.8 s 后算 Spearman ρ。
  - 结果 JSON 新增 `av_sync.affect_congruence`（components / metrics / metrics_cards / explanations）；结果页新增独立面板与 3 张指标卡；打印报告新增对应章节；技术原理页新增公式、阈值、失灵条件与反例说明；顶层证据栏新增「神态—歌声情绪」条目（权重 0.62/0.40，仅排序不改概率）。
  - **不是情绪识别/读心术**，不知道歌词；明确说明营业微笑、反讽/反差演绎、舞台风格、滤镜、遮挡、低分辨率、15 fps 抽帧与人声分离误差都会造成假失配或漏检。
- **路线图长期展望：参考音频库与「对照听审」**（`ROADMAP.md`）：新增 V2–V3 四阶段规划——授权数据规范与参考库（V2.0）、指纹检索与 DTW 对齐（V2.1）、原唱/上传/AI 翻唱多轨 A/B 同步对照听审工作台（V2.2）、大数据分桶校准与生成器归因（V3.0）；同时写明存储/算力量级、「与原唱逐音一致 ≠ 自动等于 AI」的证据边界与版权/授权红线。
- `tests/test_affect.py`：7 个纯逻辑单元测试（静态笑意 vs 低沉、真人边界不误报、动态反向、张口度混杂剔除、笑意配明亮不触发、无 blendshape 回归、无有效人声不适用）；CI/Release 测试依赖增加 `scipy`（仍不下载模型权重、不需 GPU）。

### 变更

- 版本号升级到 `1.10.0`（`core/config.py`、`CITATION.cff`、`docker-compose.yml`、`static/index.html` 缓存参数、`README.md`、`README_EN.md`、`TECHNICAL_REPORT.md`、`MODELS.md`、`配置清单.md`、`快速上手.txt`、`开源与发布指南.md`、`docs/DEVELOPMENT.md`、`SECURITY.md` 同步）。
- 便携版目录名继续沿用 `声鉴VoiceTrace-v1.4.1-便携版` 以兼容旧快捷方式，启动器与文档版本号自动读取 `APP_VERSION`。

### 未改变

- 综合 AI 概率、AV 五分量、声画置信度、修音/画面/音频模型与 v1.9 跨源强一致校准均不变；新模块只进入旁证证据栏，不参与概率融合。

## [1.9.0 开源发布准备] — 2026-12-26

### 新增

- 完整开源社区文件：`MODELS.md`、`GOVERNANCE.md`、`CODE_OF_CONDUCT.md`、`SECURITY.md`、`SUPPORT.md`、`ROADMAP.md`、`CITATION.cff`、`README_EN.md`、`CHANGELOG.md`。
- 开发者文档 `docs/DEVELOPMENT.md`；升级 `CONTRIBUTING.md` 与 `开源与发布指南.md` 到 v1.9.0。
- GitHub 模板：Issue 模板（Bug / 功能 / 模型质量与许可）、PR 模板、`dependabot.yml`、轻量无 GPU CI（`ci.yml`）与标签发布工作流（`release.yml`）。
- 无模型依赖的评分校准单元测试 `tests/test_calibration.py`（覆盖 v1.9 strong / convergent / 真唱护栏 / 边界情况）。
- 修正 `scripts/build_portable.ps1` 版本号硬编码，改为读取 `core/config.py`；同步一键安装与便携版说明中的版本标识。

### 变更

- README 明确「大众三条使用路线」「开源与贡献入口」「模型权重不入库边界」；`配置清单.md`、`快速上手.txt` 更新至 v1.9.0。

### 未改变

- 检测模型、评分公式与综合结果与 `v1.9.0` 一致；未重新训练模型。

## [1.9.0] — 2026-12-25

### 新增

- **歌曲跨源强一致证据下限（`consensus_calibration`）**：修正旧歌曲融合对强 AI 证据的系统性稀释；仅对时长 ≥12 s 的歌曲生效，只保下限、不重复加 logit：
  - `strong` → 86%：AASIST4 分离人声 ≥90% 且 ≥90% 窗口过半；SOFIA 人声 ≥45%；AST-Music ≥90%；
  - `convergent` → 74%：AASIST4 人声 ≥65% 且覆盖 ≥65%；Spectra 人声 ≥50% 且覆盖 ≥50%；SOFIA ≥45%；AST-Music ≥90%。
- 结果页新增校准 chip、融合公式说明与首条校准证据；技术原理页新增 `CALIBRATION V1.9` 板块；打印报告新增校准行。
- JSON 新增 `score.consensus_calibration`（含 `checks` / `thresholds` / `before_pct` / `after_pct` / `applied`），`score.av_adjustment` 的 `p_after_av_pct` 与校准前值保持一致。

### 回归

- 便携 15 个任务全流程重算：4322 64.66→86.0、e0ce 66.95→86.0、67b3 80.22→86.0（strong）；f969 49.69→74.0（convergent）；其余 AI 样本与真唱倾向样本不变。
- 真唱样本 115205 重算 25.89%、095615 重算 21.68%（均倾向真实录音，不触发下限）。

## [1.8.0] — 2026-12-25

### 新增

- **语气与共鸣动力学（`core/prosody.py`）**：0–100 旁证指数 = 0.32·语气反差 + 0.33·短时共鸣跳变候选 + 0.35·高低音换声区音色/亮度锁定；不直接改概率。
- **语气—表情匹配（`av_sync.prosody_expression`）**：复合语气强度 vs 眉眼响应、语气反差 vs 表情幅度匹配；仅可见人脸视频，旁证不改分。
- 结果页、打印报告、技术页与证据栏接入上述两项旁证。

## [1.7.0] — 2026-12-25

### 新增

- **发音/咬字动力学（`articulation`）**：音节节奏连续性、元音空间/共振峰运动、辅音对比度；旁证不改分。
- **录音环境/现场痕迹（`environment`）**：房间尾音衰减、近讲爆破音、动态范围、底噪与工频；弱旁证不改分。
- **表情微动态（`av_sync.expression_dynamics`）**：眨眼自然度、上半脸参与度、上下半脸协同；旁证不改分。

## [1.6.0] — 2026-12-25

### 新增

- 歌曲路径**人声生理约束筛查（`core/physiology.py`）**：跨音区音色统一度、音高—力量/明亮度耦合、换气/气口充分性；仅作可解释旁证。
- 声画一致性扩充为五项，新增「音高—表情/口型耦合」；AV 调整仍保持 logit 权重 0.35、上限 ±0.40。

## [1.5.0] — 2026-12-25

### 新增

- **AST-Music-60s 整曲 AI 音乐生成视角**：`music_gen` 字段、权重 0.10、logit 上限 ±0.40；修复 AAC 过冲导致的 log-Mel 幅度敏感 bug（推理前 `np.clip(audio, -1, 1)`）。
- **跨模型同窗一致**：AASIST4 / Spectra（歌曲再加 SOFIA）同一 4.04 s 滑窗同时 ≥50% 的覆盖率证据。
- 声画 F1 负相关证据与结果卡片；`core/av_sync.py` 能力增强。

## [1.4.1] — 2026-12

### 修复与校准

- 歌曲双视角冲突仲裁校准：主模型 + 歌声专项一致路径（AASIST4 人声 ≥82%、SOFIA 人声 ≥58%、混音 Spectra ≥45% 等）按人声 75% / 混音 25% 折中；其余按原始混音 65% / 人声 35%；修复真实演唱误报与低码率 AAC 场景。
- 便携版中文路径修复、关闭启动窗口时停止端口服务的修复。

## [1.4.0] — 2026-12

### 新增

- **视频画面 AI 检测（`core/vision.py`）**：Smaug + CommunityForensics + 人脸区域复核。
- **声画跨模态一致性（`core/av_sync.py`）**：MediaPipe 478 点口型/表情时序 vs 音节能量、LPC 元音 F1、基频；高置信时保守调整音频分（±0.40 logit）。
- **修音检测（`core/pitch.py`）**：CREPE F0、半音量化、平台、阶梯瞬跳、颤音缺失。
- 公开部署模式（访问口令、限流、队列、上传限制、自动清理）与 Docker/Caddy 一键部署文件。

## [1.2.0] – [1.3.0] — 2026-12

- 歌曲双视角交叉取证（原始混音 vs Demucs 分离人声）；冲突仲裁与单视角门槛；自动内容路由（语音 / 演唱 / 纯音乐）；局部可疑片段时间轴、实时麦克风路径。

## [1.0.0] — 2026-12

- 首个可运行版本：FFmpeg 解码、AASIST4 / Spectra-AASIST3 滑窗推理、六维声学取证、概率校准与融合、FastAPI Web 界面与逐条证据解释。

---

更早的细粒度提交记录可通过 `git log` 查看；本文件只记录用户可感知的能力、校准与兼容性变化。