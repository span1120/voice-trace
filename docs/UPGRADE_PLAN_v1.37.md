# 声鉴 VoiceTrace v1.37.0 升级方案：安装器多线程下载与并发部署提速

日期：2026-12-29  
范围：只改 Windows 安装器 / 下载与部署链路，不改任何模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定，不改检测台前端功能。

## 1. 目标

普通用户首次安装最耗时的是三件事：下载约 76 MB 安装包、安装约 5 GB Python 依赖、下载约 5.64 GiB（39 个文件）检测模型。旧链路每一段都偏串行：

1. `setup_client.cs` 只用一条连接串行尝试 Gitee / GitHub，安装包下载不支持分块并发。
2. 模型阶段按 `core → extra → music → vision → sofia → mediapipe` 逐组执行，组内一次只下一个文件。
3. `setup_windows.ps1` 依赖阶段直接 `pip install -r requirements.txt`，下载并行度有限。

v1.37.0 在不破坏断点续传、镜像回退、SHA-256 / 压缩包校验、进度显示、取消与失败恢复的前提下，让「能并行的下载与部署」并行起来。

## 2. 具体改动

### 2.1 安装包下载：并发探测 + HTTP Range 多线程分段

文件：`scripts/setup_client.cs`

- 启动时设置 `ServicePointManager.DefaultConnectionLimit = 32`（.NET Framework 默认每主机仅 2 个并发连接，否则分段并发会排队）。
- `ProbeUrls` / `ProbeOne`：对 Gitee v1.37.0 → GitHub v1.37.0 → Gitee latest → GitHub latest 并发探测可用性和是否支持 HTTP Range（`bytes=0-0`），总等待约 4.5 秒；**保留原 URL 优先级**，只把明确不可用的源排到后面兜底。
- `DownloadOnceFast`：当探测可用、支持 Range 且文件 ≥ 4 MB 时走 `DownloadSegmented`：
  - 8 MB 分块、默认 6 线程（环境变量 `VOICETRACE_DL_WORKERS` 可设 1–16）；
  - 每块独立落盘到 `<part>.vtdl/00000.part`，`meta.txt` 记录 URL / 总大小 / 分块大小；重跑时复用已完成分块实现真断点续传；
  - 手动跟随 301/302/303/307/308 重定向（最多 6 跳，每跳保留 Range 头），兼容 GitHub 跳转签名 CDN；
  - 每块 25 秒硬超时 watchdog + 最多 3 次重试；严格校验 206、`Content-Range` 与字节数；
  - 源不支持 Range（返回 200 或 416）、或分段失败时清理分块并自动回退原单连接下载（保留原 `.part` Range 续传）。
- 下载完成的远端 SHA-256 校验（下载 `.sha256` 可得时）、ZIP 合法性校验、版本校验、原子替换流程保持不变；校验失败会清理 `.part` 与分块目录。
- **现实边界**：Gitee 发行版附件当前不支持 Range（探测返回 200），默认仍优先 Gitee，因此国内默认路径会安全回退单连接；GitHub 等支持 Range 的源会启用多线程分段。当前网络环境下 GitHub 并发连接可能被限速，所以不能保证每个网络都快，但不会比旧版更慢或更容易失败。

### 2.2 模型部署：六组合并 + 多文件并行 + 全局聚合进度

文件：`scripts/setup_client.cs`、`scripts/setup_models.py`、`scripts/fast_download.py`

- 安装步骤从 14 步（仅音频 13 步）精简为 **11 步（仅音频 10 步）**：`preflight → download → extract → copy → python → venv → deps → ffmpeg → models → finish → launch`；原 `model_core` / `model_extra` / `model_music` / `model_vision` / `model_small` 合并为单个 `models` 步骤「并行下载并校验全部检测模型」。
- `setup_models.py::hf_models`：收集所有选中组的模型文件任务，优先启动大权重（`model.safetensors` / `pytorch_model.bin`），用线程池**同时下载 4 个文件**（`VOICETRACE_FILE_WORKERS`，1–8）；每个文件内部分块线程默认按总连接预算 24 自动分配（2–10，默认 6，可用 `VOICETRACE_DL_WORKERS` 覆盖）。即约 **4 文件 × 6 分块 ≈ 24 并发连接**。
- 引导资源（SOFIA / MediaPipe 等 `VoiceTrace-Bootstrap-Assets.zip`）放到后台线程与 Hugging Face 模型下载并行，最后合并缺失项并统一 `verify_local`。
- `fast_download.py` 新增全局聚合进度器：每 0.4 秒（文件完成时强制）输出 `VT_PROGRESS <done_bytes> <total_bytes> <files_done> <files_total>`；`fetch(..., workers=)` 允许按文件指定分块线程数；保留原有多镜像探测、8 MB 分块并发、每块独立落盘与重试、`.download_manifest.json` 尺寸校验。
- 安装器 `HandlePhaseLine` 解析 `VT_PROGRESS`，进度条和详情显示「多线程并行下载模型：X / Y MB（Z%）· 已就绪 a/b 个文件」，并保证总进度单调不回退；完成后仍用 `setup_models.py --check` 核对全部组与精确文件大小。
- `setup_models.py` 的 `-ModelGroups` 支持逗号拆分（修复 PowerShell 把 `core,extra,...` 作为单个字符串传入时只选到第一组的问题）；`BOOTSTRAP_ZIP_URLS` 同步为 v1.37.0。

### 2.3 依赖部署：优先 uv 并行安装，失败回退 pip

文件：`scripts/setup_windows.ps1`

- 新增 `Invoke-UvDeps`：优先使用 PATH 中的 `uv` 或 `.venv\Scripts\uv.exe`；没有则先 `pip install uv`（清华 / 阿里 / 中科大镜像回退）自动补齐到 `.venv\Scripts\uv.exe`。
- 设置 `UV_CONCURRENT_DOWNLOADS=16`、`UV_HTTP_TIMEOUT=120`、`UV_NO_PROGRESS=1`，缓存放在安装盘 `data\.uv-cache`，按多 PyPI 镜像依次执行 `uv pip install --python <venvPython> --index-url <mirror> -r requirements.txt`。
- uv 安装后执行与 pip 路径相同的 `depProbe` 真实 import 自检；uv 不可用、安装失败或自检不通过时，自动回退原 pip 流程（升级 pip + 多镜像 `pip install --prefer-binary -r requirements.txt`）。
- MediaPipe 的 `--target tools\mp_libs` 仍使用 pip；已安装就绪（`depsReady`）时跳过整个 deps 阶段。

### 2.4 关键修复：Windows PowerShell 5.1 脚本编码

- 发现 `scripts/setup_windows.ps1`、`scripts/oneclick_windows.ps1`、`scripts/build_setup_client.ps1` 缺少 UTF-8 BOM：Windows PowerShell 5.1 会按系统 ANSI 代码页解码无 BOM 的 UTF-8 脚本，中文字符串可能吞掉闭合引号导致**语法解析失败**（安装器在 `python` 阶段报 `setup_windows.ps1` 语法错误）。v1.37.0 为这三个脚本补上 UTF-8 BOM，并用 PowerShell 5.1 解析器验证 0 个语法错误。
- `scripts/build_oneclick_package.py` 打包时强制为所有 `.ps1` 补 UTF-8 BOM，防止后续编辑或 CI 构建再次丢失 BOM。

### 2.5 其他小改进

- 下载源探测总等待从 7.5 秒降到约 4.5 秒，减少开始下载前的等待。
- 进度条百分比与详情文本都使用单调钳制后的进度，避免多文件并行时数字来回跳。
- 升版本号到 `1.37.0` 并同步文档、发行包与双平台 Release。

## 3. 验证记录

- `tests/test_fast_download.py` 7 项通过，其中新增：
  - `test_aggregate_progress_events`：本地 Range 服务下载并验证 `VT_PROGRESS` 聚合进度；
  - `test_hf_models_parallel_download_and_aggregate`：验证多文件并行日志、文件内容与最终 `VT_PROGRESS 2/2`。
- 本地 Range + 302 重定向测试服务器端到端：`VoiceTrace-Setup.exe --source http://127.0.0.1:18991/redir/VoiceTrace-OneClick-Setup.zip --max-phase download` 成功，日志出现「支持分段并发」「开始多线程分段下载：75.7 MB / 10 块 / 6 线程」「多线程下载完成」。
- 默认源下载：清空缓存后 `--max-phase download` 退出码 0；探测到 Gitee 不支持分段后自动回退单连接，约 37 秒下载完成并通过 ZIP / 版本校验（含探测总耗时 49.5 秒）。
- 全部模型已就绪时 `VOICETRACE_AGG_PROGRESS=1 python -u scripts/setup_models.py core,extra,music,vision,sofia,mediapipe` 退出码 0，最终 `VT_PROGRESS 6058368732 6058368732 39 39`（约 5.64 GiB / 39 个文件），随后「全部模型文件就绪」。
- 依赖阶段：`pwsh -File scripts\setup_windows.ps1 -Phase deps -ForceDeps` 退出码 0，uv 路径输出 `Checked 28 packages` 并通过 `depProbe` 导入自检。
- PowerShell 5.1 解析器：补 BOM 后 `setup_windows.ps1` 解析错误数 0。
- 安装器 `--max-phase venv` 用最终 v1.37.0 OneClick 包实测：exit 0，13.6 秒，`setup_windows.ps1 -Phase python` / `-Phase venv` 在真实 Windows PowerShell 5.1 下解析并执行成功（修复前会在 `python` 阶段报语法错误）；OneClick zip 内 `scripts/setup_windows.ps1` 已验证以 `EF BB BF` 开头。
- 安装器 `--max-phase models` 用最终 v1.37.0 安装器 + 硬链接复用本机已就绪模型的 11 步链路实测：exit 0，78.2 秒（其中 deps 真实 import 自检 64 秒、FFmpeg 2 秒、models 2 秒）；模型阶段完成「并行下载并校验全部检测模型」并输出「全部模型文件就绪」与「模型校验通过：core extra music vision sofia mediapipe」。
- 真实空模型目录启动并行下载 180 秒观察：日志同时出现 4 个模型文件进度（总量 4293416412 字节，4 个文件）与 `VT_PROGRESS ... 0 4` 聚合进度行，确认多文件线程池与聚合进度在编译后的安装器中生效；该次测试因当前镜像速度约 2–4 MB/s 且主动超时终止，未等全部下载完成，已清理临时目录与子进程。
- 全套单元测试 217 项通过；`node --check static/app.js` 与 `python -m compileall -q app.py core scripts tests voice_trace_compute.py` 通过。
- 未做：全新空目录完整下载约 5 GB 依赖 + 6 GB 模型的真实耗时对比（受当前网络与时间限制）；新版模型阶段实际并发下载速度需在真实新机首次安装时观察日志确认。GitHub 在当前网络下不稳定，分段路径已由本地 Range 服务器验证，不把 GitHub 实时下载成功作为发版前提。

## 4. 对用户的意义与使用建议

- 已有旧版本（v1.36 及更早）的自动更新仍照常工作；更新到 v1.37.0 后，安装器与脚本同时升级，后续首次安装或重装会走新的并发链路。
- 国内网络默认仍优先 Gitee；如果 Gitee 附件不支持 Range，安装包下载会回退单连接，但模型阶段的多文件并行与依赖阶段 uv 并行仍生效。若网络能稳定访问 GitHub，安装包分段并发会自动启用。
- 所有下载仍支持断点续传与自动重试；中途关闭窗口后重新运行会接着下载，不会重复下载已完成分块或已就绪模型。
