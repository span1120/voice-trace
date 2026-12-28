# 声鉴 VoiceTrace v1.34.0 升级方案与实施记录

> 版本基线：v1.33.0（真假切换分段 + 双版本独立复检）→ v1.34.0（录音后鉴定 + 虚拟麦克风通道 + 检测更新/自动更新）
> **本版不改动任何模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定。** 新增的是采集入口、设备选择与安装版更新机制。

## 1. 需求与目标

1. **录音后鉴定**：除了原有的「实时麦克风听诊」，新增一条更可控的取证流程——
   点击「录音鉴定」→ 选择本机麦克风或跳线/虚拟麦克风通道 → 点击「开始录制」→ 点击「结束录制」→ 页面自动生成无损 WAV 并载入检测台 → 用户自行选择内容类型（自动识别 / 语音 / 歌曲）→ 点击「开始取证分析」，后续流水线与上传文件完全一致。
2. **虚拟通道接入**：支持立体声混音、VB-CABLE、VoiceMeeter、OBS 虚拟声卡等暴露为系统音频输入设备的通道，用于录制电脑内部播放、直播或 AI 翻唱软件输出；选择虚拟通道时提示保持「保真原声模式」，避免浏览器回声消除/降噪/自动增益破坏取证音质。
3. **检测更新与自动更新**：便携版、在线安装版检测到 Gitee / GitHub 有新发行版时可一键更新并自动重启；后台在启动后与每 6 小时自动检查，只在系统空闲时安装。保留模型、检测记录、运行环境与用户数据；源码开发目录（含 `.git`）只检查不覆盖；公开体验版不检查更新。

## 2. 设计约束与边界

- 录音鉴定走标准 `/api/jobs` 上传路径，因此**远程算力节点同样可用**；实时 `/ws/mic` 听诊仍仅支持本机算力。
- 录音文件格式固定为 16-bit PCM 单声道 WAV（48 kHz，AudioContext 不支持时回退默认采样率），无损保存；「保真原声模式」默认开启，关闭后才启用浏览器回声消除 / 降噪 / AGC（适合普通语音通话，不建议用于证据提交）。
- 录音时长上限 15 分钟；短于 1 秒的录音拒绝并提示；权限未授权时列出设备名称前提示先允许麦克风权限。
- 更新采用「合并式源码包（open-source.zip）」白名单覆盖：
  - 仅覆盖 `app.py`、`voice_trace_compute.py`、`VERSION`、文档、bat/ps1 脚本与 `core/`、`static/`、`scripts/`、`docs/`、`compute_kit/`、`deploy/`。
  - **绝不触碰** `data/`、`models/`、`tools/`、`runtime/`、`.venv/`、`.cache/`、`.git/`、`dist/`、`portable.json`、`tests/`。
  - 下载优先 Gitee，失败回退 GitHub；优先使用发行版正文表格 SHA-256、GitHub asset digest 或同源 `.sha256` 附件；有哈希强制校验，无哈希时至少做压缩包结构与目标版本号校验。
  - 解压防目录穿越、绝对路径、盘符、符号链接与 zip 炸弹；覆盖前备份到 `data/.update_backup_v<version>`，逐文件 `.vtnew` 原子替换，任一步失败自动回滚。
  - 自动重启助手为纯 ASCII 的 PowerShell 脚本：等待 2.3 秒 → 找到并结束占用端口的旧 `uvicorn app:app` → 等待端口释放 → 若父进程是 `声鉴VoiceTrace.exe` 启动器则重启启动器，否则直接用所选 Python 拉起 uvicorn；前端轮询 `/api/health` 直到新版本就绪后刷新页面。
- 自动更新开关：便携版/在线安装版默认开启且可切换；git 源码目录不覆盖、开关禁用；公开体验版不显示更新 UI。
- 环境变量 `VOICETRACE_DISABLE_UPDATE=1` 可完全禁用更新检查（适合离线机房/受控部署）。

## 3. 实施内容

### 3.1 录音鉴定前端（`static/index.html` / `static/app.js` / `static/styles.css`）

- 顶栏新增「录音鉴定」按钮；首页主操作区与侧卡同步提供入口；首页首屏文案版本号改为动态读取 `/api/health`。
- 新增录音弹窗：
  - 输入设备下拉（`enumerateDevices()` 过滤 `audioinput`），自动识别「立体声混音 / VB-Audio / CABLE / VoiceMeeter / OBS / 虚拟声卡 / 跳线」并标注「虚拟通道/跳线」与顶部提示条；支持刷新设备与 `devicechange` 自动刷新。
  - 「保真原声模式」默认勾选（关闭浏览器 `echoCancellation / noiseSuppression / autoGainControl`），采集 `channelCount: 1`。
  - 实时计时（`mm:ss`）与 RMS 电平条；「开始录制」→「结束录制并载入检测台」；最长 15 分钟自动结束；<1 秒拒绝；错误给出可操作的文字提示。
  - 使用 `AudioContext` → `ScriptProcessorNode(4096)` 收集 Float32 样本 → 自实现 16-bit PCM WAV 编码 → 生成 `声鉴录音_YYYYMMDD_HHMMSS.wav` 的 `File`。
  - 结束后自动关闭弹窗、切到自动识别模式、载入检测台（显示「现场录音已载入 · 时长 · 设备」徽标、文件大小与 `<audio>` 本地试听），滚动并高亮内容类型选择区，由用户手动选择类型后点击「开始取证分析」。
- 卸载/关闭录音时停止所有 MediaStreamTrack 并关闭 AudioContext，避免麦克风占用残留。

### 3.2 更新器（新增 `core/updater.py`）

- `detect_install_mode(root)`：`public` / `portable`（`portable.json` 或 exe + `runtime/python/python.exe`）/ `installed`（exe + `.venv` 或 app.py）/ `source_git`（`.git`）/ `source`（app.py + venv）/ `unknown`；返回 `can_apply`、`auto_update_default`、`restart` 与中文提示。
- `check_for_update()`：Gitee `/releases/latest`（失败回退 `/releases?page=1&per_page=1`）+ GitHub `/releases/latest`，各自短超时；选最高非预发布版本；解析附件与 SHA-256；10 分钟缓存 + `data/update_state.json` 持久化上次结果；网络失败返回 stale 缓存与错误说明。
- `apply_update()`：并发锁、进度持久化（`data/update_progress.json`：checking / downloading / verifying / extracting / installing / restarting / done / error）、下载（200 MB 上限、流式进度）、哈希校验、安全解压、结构/版本校验、白名单覆盖、备份与失败回滚、状态落盘与重启调度。
- 后台线程 `start_auto_update_loop()`：启动 6 秒后检查一次，之后每 6 小时检查；仅当 `can_apply`、`auto_update` 开启且系统空闲（无运行中/排队检测任务与分段复检）时自动安装并重启；由 `app.py` lifespan 启动与停止。
- `schedule_restart_helper()`：Windows 下写 UTF-8 BOM 的 `data/_restart_after_update.ps1` 并以 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP` 隐藏启动（PowerShell 在 `DETACHED_PROCESS` 下会直接退出不执行脚本，已规避）。

### 3.3 更新 API 与前端

- 新增 API：
  - `GET /api/update/status`：当前版本、最新版本、安装形态、设置、进度、上次更新结果；重启后若 `last_applied == 当前版本` 自动归一为 `done`。
  - `POST /api/update/check`：强制检查更新。
  - `POST /api/update/apply`：手动一键更新并重启；非空闲返回 409，公开版 403，不可覆盖模式返回 400 与中文指引（git 目录提示 `git pull`）。
  - `POST /api/update/settings`：切换 `auto_update`（仅可覆盖安装形态可改）。
- 前端：
  - 顶栏版本徽标/更新按钮 `#updateChip`：显示当前版本，发现新版本时变红点提示「发现 vX」，更新中显示百分比。
  - 新版本提示条 `#updateBanner`：可「立即更新并重启」「查看更新方法」或「稍后」。
  - 更新弹窗 `#updateModal`：当前/最新版本、发行说明、发行页链接、重新检查、一键更新、自动更新开关与安装形态说明。
  - 更新进度/重启/错误遮罩 `#updateOverlay`：进度条与日志；重启阶段轮询 `/api/health` 直到版本匹配后自动刷新；失败显示原因并可关闭。
  - 启动时与每 5 秒轮询 `/api/update/status`；按安装模式自动隐藏公开版更新入口。

### 3.4 启动器与打包

- `scripts/portable_launcher.cs`：新增 `ReadDisplayVersion()`（依次读取 `VERSION` → `portable.json` → `core/config.py`），窗口副标题动态显示版本；关闭窗口时在停止自有服务后再次调用 `StopExistingEngine()`，防止自动重启后残留孤儿引擎。
- `scripts/build_portable.ps1` 与 `scripts/build_oneclick_package.py` 复制清单新增根目录 `VERSION`；新增 `VERSION` 文件（`1.34.0`）。
- `core/config.py` `APP_VERSION = "1.34.0"`；`static/index.html` 资源查询串升级 `?v=1.34.0`。

## 4. 测试与验收

- 新增 `tests/test_updater.py` 11 项（不联网、不修改真实安装目录）：版本规范化与比较、发行版解析与哈希来源、安装模式识别、设置开关权限、安全解压（wrapper/扁平、路径穿越、绝对路径、符号链接拒绝）、白名单覆盖与受保护目录、失败回滚、`apply_update` 哈希不匹配拒绝与成功安装、重启助手启动参数/标志检查。
- 全量 Python 单测与语法检查（`node --check static/app.js`、`py_compile app.py core/updater.py`）通过。
- 浏览器验收：
  - 在无物理麦克风环境注入模拟 `AudioContext` 440 Hz 音源与三个输入设备（USB 电容麦、立体声混音、VB-CABLE CABLE Output），验证下拉列表正确标注「虚拟通道/跳线」与提示条；开始录制计时与电平正常；结束录制自动生成约 10.2 秒 / 960 KB 可播放 WAV，弹窗关闭并自动载入检测台，显示录音徽标与本地试听；切换内容类型后可提交 `/api/jobs`，任务与结果正常返回。
  - 验证更新弹窗在 `source_git` 模式下显示「当前已是最新版本」「源码开发目录 · 不自动覆盖」；注入模拟新版本状态验证顶栏徽标、提示条与「立即更新并自动重启」按钮；验证进度遮罩与失败遮罩的标题、日志、关闭按钮；`POST /api/update/apply` 在 git 目录返回 400 中文指引；真实启动模拟端口上的 uvicorn 进程调用 `schedule_restart_helper`，确认旧进程被结束、新进程被拉起且响应新版本。
- 已知边界：
  - 自动更新端到端在真实便携版/安装版上的「旧版 → 下载新版源码包 → 覆盖 → 重启 → 新版本」需在新版发布后首次真实升级时最终确认（发布前已验证核心逻辑与重启助手）。
  - 远端算力模式支持录音后鉴定（整文件上传），不支持实时 `/ws/mic`。
  - 虚拟通道的可用名称取决于声卡驱动与 Windows 音频设置（需在「声音设置 → 输入」启用「立体声混音」或安装 VB-CABLE / VoiceMeeter / OBS 虚拟声卡）。
  - WAV 为单声道 16-bit（48 kHz 回退默认），满足取证分析与试听；如需原始多声道/更高位深请使用系统录音或声卡内录软件保存后上传。
  - 更新只覆盖程序文件，不修改本地模型、数据与运行环境；跨越依赖大版本升级时仍需按发行说明重新运行安装/引导脚本。