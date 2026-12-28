# 声鉴 VoiceTrace v1.35.0 升级方案：轻量 EXE 客户端安装器 + 全链路运行环境自检 + 完成/异常/断连通知

- 版本：v1.35.0（2026-12-28）
- 定位：把 v1.32 的「一键整合安装包 + 批处理安装」升级为**一个约 250 KB 的 Windows 单 exe 客户端安装器**：既能选择安装目录、自动检测硬件并推荐安装方案、自动补齐缺失运行环境、逐项下载/部署/校验，并在安装完成后直接充当日常启动器；同时新增**安装/计算完成通知、异常通知、服务断开通知**。
- 兼容边界：不修改任何模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定；既有检测口径（AI 假唱准确率最高约 98%、真人检测率一般不超过 60%、清唱 ≠ 真唱、战术破绽 ≠ 真唱）保持不变。

## 1. 目标与用户流程

### 1.1 普通用户：下载一个 exe，无脑等待安装完成

1. 从 Gitee / GitHub 的 `v1.35.0` 发行版下载 `VoiceTrace-Setup.exe`（约 250 KB，另附 `.sha256`）。
2. 双击打开安装向导：自动读取 CPU / 内存 / 显卡 / 显存 / 各磁盘剩余空间 / 是否已有旧安装 / Python 3.12 是否存在，并给出推荐安装目录与推荐方案。
3. 用户可修改安装目录，选择方案：
   - **完整本地版（full）**：音频 + 视频画面 AI 检测（需要 NVIDIA 显卡，推荐 ≥12 GB 显存，16 GB 内存，安装后约 22 GB）。
   - **仅音频轻量版（audio）**：不下载画面 AI 模型，适合仅测音频或显存较小的电脑。
4. 点击「开始安装」，安装引擎按阶段执行并显示每一步状态、进度与日志：
   1. **检测运行环境并自动补齐**（preflight）
   2. 准备一键安装包（优先本地同目录，其次 Gitee / GitHub 多源）
   3. 解压程序与基础资源（源码、网页界面、SOFIA / MediaPipe 小模型）
   4. 写入客户端启动器 `声鉴VoiceTrace.exe`
   5. 准备 Python 3.12（已有则复用，缺失自动从国内镜像静默安装并校验）
   6. 创建独立虚拟环境 `.venv`
   7. 安装并**校验** Python 依赖（PyTorch / FastAPI 等；导入自检失败自动重跑一次修复）
   8. 准备并**校验** FFmpeg
   9. 逐组下载并**校验**模型：core → extra → music →（full）vision → SOFIA / MediaPipe
   10. 创建快捷方式与**最终全量自检**
   11. 启动客户端
5. 安装完成后弹出托盘气泡 + 提示音，并显示「安装完成」；之后双击同一个 `VoiceTrace-Setup.exe` 或桌面快捷方式即进入启动器，由 `声鉴VoiceTrace.exe` 负责拉起与守护本机服务。
6. 安装失败或服务异常时同样弹出通知；再次双击安装器可断点继续，不会重复下载已完成内容。

### 1.2 日常使用：同一个 exe 即启动窗口

- 同目录下存在 `app.py`、`VERSION`、`core/` 且未传入安装器参数时，`VoiceTrace-Setup.exe` 自动进入**启动器模式**（界面标题「声鉴 VoiceTrace」）。
- 启动器检查本机引擎：已有健康服务则直接复用；否则用内置 `.venv` 或便携版 `runtime` 隐藏启动 Uvicorn，轮询 `/api/health`，就绪后自动打开浏览器并弹出「声鉴 VoiceTrace 已就绪」托盘通知。
- 窗口提供「打开检测台 / 停止并退出 / 查看日志 / 打开目录」；关闭窗口会停止由它启动或占用了端口的本机声鉴服务，避免网页仍可访问。
- 托盘常驻图标（双击可唤回窗口）；若检测引擎停止，2 次健康检查失败后弹出「声鉴 VoiceTrace 服务已断开」通知；启动失败弹出「启动异常」通知。

## 2. 环境体检与自动补齐（EnvironmentDoctor）

新增 `scripts/setup_doctor.cs`，作为安装引擎第一步 `preflight` 执行：

| 检查项 | 做法 | 缺失时处理 |
| --- | --- | --- |
| 操作系统 | 读取注册表 `CurrentVersion`，要求 64 位 Windows 10 / 11（Build ≥ 10240） | 不满足则终止并说明原因；旧 Build 给警告 |
| PowerShell | 运行 `powershell.exe` 查询版本，要求 ≥ 5.1 | 缺失或过旧给出明确错误，提示更新 Windows |
| .NET Framework | 读取 `NDP\v4\Full` Release 值，仅记录状态 | 本 exe 本身运行在 .NET Framework 4.x 上，能启动即满足 |
| VC++ 2015–2022 x64 运行库 | 检查 `msvcp140.dll` / `vcruntime140.dll` / `vcruntime140_1.dll` | 自动下载 `vc_redist.x64.exe`（多源回退），管理员下静默安装；非管理员通过 `runas` 请求提权后重试；仍失败则记录警告并继续，后续依赖导入自检兜底 |
| 安装目录可写 | 创建并删除探针文件；若存在旧安装则先尝试停止安装目录下的旧 `声鉴VoiceTrace.exe` 与旧 `.venv` 进程 | 不可写则终止，提示换目录或管理员运行 |
| 端口占用 | 探测 8765 是否被占用 | 仅提示（启动器有端口检测逻辑），不误杀其他程序 |
| 网络与源可用性 | 并发 HEAD/GET 探测 Gitee、GitHub、清华 PyPI、阿里云 PyPI、HuggingFace 镜像 | 记录可用性汇总；全部不可用仍继续，由后续阶段重试并报具体阶段错误 |
| 临时目录与 pip 缓存 | 创建 `data\.tmp`、`data\.pip-cache`，把子进程 `TEMP/TMP/PIP_CACHE_DIR` 指向安装盘 | 避免占满空间较小的 C 盘 |

后续各阶段结束后均自动验证（不是只调用脚本就认为成功）：

- Python 阶段后：`FindPython312Exe()` 校验实际可执行文件。
- venv 阶段后：运行 `.venv\Scripts\python.exe` 查询版本，确认 3.12.x。
- 依赖阶段后：真实 `import torch / torchvision / torchaudio / transformers / demucs / fastapi / uvicorn / librosa / soundfile / imageio_ffmpeg / torchcrepe / cv2 / PIL / scipy / timm / sentence_transformers` 并读取 `torch.cuda.is_available()`；失败自动重跑一次依赖安装修复；CUDA 不可用时明确提示将使用 CPU 模式。
- FFmpeg 阶段后：运行 `tools\ffmpeg\bin\ffmpeg.exe -version` 校验可执行性。
- 每个模型组下载后：运行 `scripts\setup_models.py <groups> --check` 校验文件完整性与校验和（core / extra / music / vision / sofia + mediapipe）。
- 收尾阶段 `finish`：核对核心文件清单 → 复验 Python / FFmpeg → 复验依赖导入与 CUDA → **一次性复验全部所选模型组** → 写入 `data\install_info.txt` → 创建桌面快捷方式 → 清理 `data\.tmp` → 汇报全量自检结论。

## 3. 单 exe 双模式与安装引擎

### 3.1 文件构成

- `scripts/setup_client.cs`：安装器入口 `VoiceTraceSetup.Program`、命令行参数、硬件检测、方案推荐、安装引擎 `InstallerEngine`、报告/日志、安装向导主窗口与启动器入口分派。
- `scripts/setup_doctor.cs`：`EnvironmentDoctor` 环境体检、VC++ 自动补齐与各阶段校验辅助。
- `scripts/setup_client_ui.cs`：WinForms 深色安装向导、部署清单 `StepRow`、进度条、日志窗与托盘通知。
- `scripts/client_launcher.cs`：日常启动器界面、引擎启动与健康监控、托盘通知、退出停服。
- `scripts/build_setup_client.ps1`：读取 `core/config.py` 的 `APP_VERSION` 替换占位符，合并以上 4 个源文件用 .NET Framework 4 的 `csc.exe` 编译为 `dist\VoiceTrace-Setup.exe`，生成 `.sha256` 并默认执行 `--detect` 冒烟。
- CI（`.github/workflows/release.yml`）在 `windows-latest` 上做同等编译并上传 `VoiceTrace-Setup.exe` + `.sha256` 到 GitHub Release，使每次发版都有可复现的轻量安装器资产。

### 3.2 命令行参数（便于自动化与企业部署）

| 参数 | 说明 |
| --- | --- |
| `--detect [--report <file>]` | 只检测硬件与推荐方案，写检测报告 |
| `--install` / `--auto-install` | 直接进入安装；`--auto-install` 跳过向导并自动开始 |
| `--install-dir=<path>` | 指定安装目录 |
| `--profile=full\|audio` | 指定完整版 / 仅音频版 |
| `--source=<path\|url>` | 使用本地或指定地址的一键安装包 |
| `--max-phase=<id>` | 测试用：执行到指定阶段后停止并标记成功 |
| `--auto-exit` | 安装结束后自动退出（仍会停留约 2.4 秒展示完成/失败通知） |
| `--no-shortcut` / `--no-launch` / `--no-browser` | 关闭快捷方式 / 自动启动 / 自动打开浏览器 |
| `--report <file>` / `--log-file <file>` | 写安装报告与完整日志 |

退出码：0 成功，2 安装失败，3 用户取消，其他非零为参数/检测失败。

## 4. 完成 / 异常 / 服务断开通知体系

用户明确要求：**「当计算完成，那么要通知的形式告诉用户，若出现了异常或服务断了，也要通知用户」**。v1.35 在三个层面实现：

### 4.1 安装器（WinForms + NotifyIcon）

- 托盘图标常驻；安装成功（非测试阶段）弹出「声鉴 VoiceTrace 安装完成」气泡 + 提示音；安装失败弹出「声鉴 VoiceTrace 安装失败」气泡 + 提示音，并提示可查看日志后重试断点续装。
- 自动退出模式延长退出延迟到 2.4 秒，确保完成/失败气泡至少展示一次。

### 4.2 启动器（WinForms + NotifyIcon）

- 引擎就绪：弹出「声鉴 VoiceTrace 已就绪」气泡 + 提示音（已运行则提示可直接使用）。
- 启动失败（缺少运行环境、端口被占、引擎提前退出、等待超时）：弹出「声鉴 VoiceTrace 启动异常」气泡 + 提示音。
- 运行中服务断开（`WatchHealth` 连续 2 次健康检查失败）：弹出「声鉴 VoiceTrace 服务已断开」气泡 + 提示音，同时窗口状态变为「引擎已停止」。
- 双击托盘或点击气泡可唤回启动器窗口；关闭窗口/气泡点击换浏览器打开检测台。

### 4.3 主软件 Web 前端（v1.35 统一通知中心）

- 顶栏新增**通知铃铛**：未读红点（>9 显示 9+），面板展示历史通知（localStorage 持久化，最多 40 条，跨刷新保留）；每条通知含类型图标、标题、时间、正文；点击未读条目可跳到对应报告/同曲结果并标为已读；支持「全部已读」「清空」。
- **本页即时提醒**：右下角 toast、WebAudio 提示音（完成=上行双音，异常/服务=下行警示双音）、页面隐藏在后台时闪烁标签页标题。
- **浏览器系统通知**：首次点击开始鉴定/同曲比对/分段复检/实时麦克风等用户手势时请求 `Notification` 权限（只自动询问一次，不反复骚扰）；授权后，页面在后台（切换标签页或最小化）时任务完成、异常、服务断开弹出系统通知；未授权/被拒/不支持时面板内给出明确说明，仍保留本页提醒与提示音。
- **服务连接横幅**：`refreshHealth` 每 5 秒轮询；连续 2 次失败（约 10 秒）在顶部显示「本地检测服务已断开」横幅，附「立即重试」按钮，并推送服务断开通知；恢复后自动收起横幅并推送「本地检测服务已恢复连接」通知。远程算力模式下节点不可用 / 模型未就绪同样在连续 2 次探测失败后显示警示横幅与「远程算力连接异常」通知，恢复后通知。
- 已接入的通知触发点：
  - 文件 / 视频 / 样例检测：提交失败 →「提交鉴定失败」；后台完成 →「鉴定完成：<结论标签>」（含文件名、AI 概率、结论摘要，点击回到报告）；运行失败 →「鉴定失败」。
  - 同曲鉴定：提交失败、任务失败、后台完成（点击回到同曲结果页）。
  - 真假切换双版本独立复检：启动失败、部分版本生成失败、双版本全部完成。
  - 实时麦克风：实时检测异常、完整取证报告生成完成。
  - 本地服务断开 / 恢复、远程算力连接异常 / 恢复。
- 服务断开横幅与完成/异常通知互不遮挡；通知面板适配窄屏，打印样式自动隐藏。

## 5. 关键实现细节与可靠性

- **安装包获取多源回退**：本地同目录 Zip → Gitee → GitHub；下载走 `fast_download.py` 多镜像分块续传（v1.32 已有）；校验 SHA-256 与文件数。
- **Python 3.12 缺失自动安装**：复用 `setup_windows.ps1 -Phase python` 的国内镜像静默安装逻辑；阶段结束后 `FindPython312Exe()` 再次确认实际路径。
- **依赖自愈**：`deps` 阶段用 `setup_windows.ps1 -Phase deps` 安装；若 `VerifyVenvImports` 失败，自动重跑一次 deps；仍失败则终止并在报告中给出缺失模块名与 stderr 摘要。
- **模型校验**：每个模型组完成后立即执行 `--check`，避免出现「下载了但校验不完整/缺文件」仍被当作成功；收尾再全量复检一遍。
- **旧安装升级**：检测默认 `D:\VoiceTrace` / 其他盘已有安装并复用；安装向导默认选择推荐目录；preflight 会停止安装目录下的旧客户端与旧引擎进程；同目录覆盖源文件、保留 `.venv` / `models` / `data`；写入新的客户端启动器。
- **临时文件**：安装过程临时目录和 pip 缓存放在安装盘 `data\.tmp` 与 `data\.pip-cache`，避免写满 C 盘；收尾清理 `.tmp`。
- **输出与日志**：安装报告（key=value）与完整日志带时间戳、阶段标记、stderr 行、下载进度与校验结论，便于远程排障。
- **构建产物**：`dist\VoiceTrace-Setup.exe` 约 251.5 KB（.NET Framework 4 x86/x64 均可运行，`anycpu`），附 `.sha256`。

## 6. 验证记录（本机实测）

- 环境：Windows 11 25H2 Build 26200.7309 64 位、PowerShell 5.1、Intel Core Ultra 7 265KF 20 核、31.6 GB 内存、NVIDIA RTX 5060 Ti 16 GB、已装 Python 3.12、VC++ 2015–2022 x64 已就绪。
- `--detect --report`：正确输出 CPU/内存/GPU/显存/各磁盘/推荐目录 `D:\VoiceTrace` / 推荐方案 `full` / 需要 22 GB / Python 3.12 可复用。
- 全新目录 `--auto-install --max-phase venv --source dist\VoiceTrace-OneClick-Setup.zip`：preflight→download→extract→copy→python→venv 全部通过，退出码 0，报告与中文日志正常。
- 启动器模式（便携版目录，`--no-browser --port=8771/8772`）：2 秒内拉起健康引擎；正常关闭窗口后服务立即停止（`service_still_up_after_close=False`）。
- Web 通知中心（浏览器实测）：
  - 首页加载后通知铃铛、面板、权限提示正常显示；无控制台脚本错误。
  - 点击样例音频检测 → 完成时铃铛未读红点 +1，面板出现「鉴定完成：高度疑似 AI 合成」及 AI 概率，点击可回到报告。
  - 停止本机 8765 服务约 10 秒后：顶栏状态变为「服务未连接」，顶部出现「本地检测服务已断开」横幅，通知中心新增未读服务断开通知；重启服务后横幅自动收起并新增「本地检测服务已恢复连接」通知。
- 安装向导普通启动冒烟：窗口标题「声鉴 VoiceTrace 安装客户端 v1.35.0」，正常打开与关闭。
- 语法与单元测试：`node --check static/app.js` 通过；`python -m unittest discover -s tests` 共 **211 项全部通过**；`python -m compileall` 通过。
- 发布产物（2026-12-28 重建）：`dist\VoiceTrace-Setup.exe` 257,536 字节，SHA-256 `949b13e000c9dded73985205db342ea2cdc1ffeb08fde54f89b1ceb97cf17da1`；`dist\VoiceTrace-OneClick-Setup.zip` 133 文件 / 75.69 MB，SHA-256 `6912c7adb4bc6fe79a558c7802210e17891cafb5f9e093864d4a8681872ea0dc`；`dist\VoiceTrace-Bootstrap-Assets.zip` 71.76 MB，SHA-256 `e18963e9125532fab105ddc84393b1a1a86fe4762e748a2f4f4fd95c0c531981`；`dist\VoiceTrace-v1.35.0-compute-kit.zip` 519,584 字节，SHA-256 `71afbb88906c671f30b78179b4ab37b45791d6910154520d0a76e993731cff78`。

## 7. 已知边界

1. 轻量 exe 本身不含模型与运行库，首次安装仍需联网下载约 5 GB 依赖 + 约 5–6 GB 模型（取决于方案）；离线环境请使用完整便携版或提前放入 `VoiceTrace-OneClick-Setup.zip`。
2. VC++ 运行库自动安装需要管理员权限；非管理员会弹 UAC 提权或降级为警告，最终由依赖导入自检确认是否可用。
3. Windows 专注助手/勿扰模式可能抑制托盘气泡视觉展示，但提示音、Web 通知中心与服务横幅仍会记录和显示；浏览器系统通知需要用户授权且页面在后台时弹出。
4. 实时麦克风、分段复检等后台轮询依赖页面保持打开（同一标签页内切到后台仍继续）；若关闭标签页或刷新，进行中的轮询会停止，但服务端任务结果仍保存在检测记录中。
5. 启动器关闭时会停止本机声鉴服务（这是「关闭 exe 后不再残留网页服务」的既定设计）；需要长期后台运行请保持启动器窗口开启或使用独立算力节点模式。