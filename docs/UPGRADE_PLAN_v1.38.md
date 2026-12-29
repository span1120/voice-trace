# 声鉴 VoiceTrace v1.38.0 — Windows 安装器自动容错与自愈（不涉及检测算法）

> 日期：2026-12-29　版本：1.38.0　范围：只改安装器 / 环境体检 / 安装脚本，不改模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定。

## 1. 目标

普通用户首次安装 VoiceTrace 时，常见失败往往不是程序本身，而是：网络抖动或代理导致安装包/模型下不完整、旧版启动器占用文件、以前留下的损坏 `.venv`、32 位 Python、被破坏的 FFmpeg、磁盘空间不足、桌面快捷方式被安全软件/受控文件夹拦截、自动启动失败被误判为安装失败。v1.38 让安装器在报错前**先自动清理、修复并重试**，重试仍失败时给出普通用户可执行的诊断建议。

## 2. 常见错误与自动处理

| 常见错误场景 | 自动处理（v1.38） | 仍失败时的提示 |
|---|---|---|
| 下载安装包时网络抖动 / 限速 / 首个镜像失败 | 每个源最多探测并尝试 **2 轮**；网络类失败保留 `.part` / `.vtdl` 分片自动续传；对同目录损坏的 `VoiceTrace-OneClick-Setup.zip` 自动跳过，改走缓存/网络源；完整大小残留分片先校验复用；常规方式全失败后自动用 Windows 自带 `curl.exe` 兜底重下 | 建议检查网络、关闭失效代理/VPN 后点「重试」，已下分片保留 |
| 安装包缓存/解压数据损坏（SHA-256、ZIP 结构、CRC） | 自动删除损坏缓存/分片；解压出现 CRC/中央目录/无效数据错误时自动重新准备安装包后再解压 | 提示检查杀毒软件隔离区，点重试会重新下载 |
| 旧版启动器仍在运行，目标 exe 无法覆盖 | 体检阶段自动结束安装目录内的旧启动器/引擎进程；写入启动器最多重试 3 次，每次失败先停旧进程再覆盖；文件占用类错误自动清理只读属性再试 | 提示关闭声鉴窗口后重试 |
| 以前留下的 `.venv` 损坏、来自其它目录、Python 版本或位数不符 | 安装脚本与安装器都会检测：自动停止占用该 venv 的进程、删除损坏 `.venv` 并重建（创建失败自动清理再试 1 次）；若连 64 位 Python 3.12 都不存在，先自动补齐 Python 再重建 | 提示检查杀毒软件是否拦截 python.exe，点重试继续 |
| Python 3.12 是 32 位 / 微软商店空壳 / 缺少 venv 或 ensurepip | 体检与脚本改为探测 `sys.version_info[:2]==(3,12)` + `struct.calcsize('P')==8` + `import venv, ensurepip`；优先固定 64 位安装路径与注册表路径，再查 `py`、`python`；静默安装失败自动执行一次 `/repair`，最后仍可走 winget | 提示手动安装 64 位 Python 3.12（勾选 Add python.exe to PATH）后重试 |
| 虚拟环境缺少 pip | deps 阶段自动执行 `python -m ensurepip --upgrade` 修复；修复失败提示点重试重建 `.venv` | 建议查看日志或重试 |
| 依赖下载/安装瞬断或导入自检未通过 | 失败步骤自动清理临时文件、缓存并重跑 deps（最多 2 次）；如 VC++ 运行库文件缺失，先再次多源补齐 VC++ 再重试依赖；导入失败错误会打印具体缺失模块 | 给出依赖/网络/杀毒软件相关建议；VC++ 问题给官方运行库下载地址 |
| FFmpeg 文件存在但损坏无法运行 | `Test-FfmpegExe` 实际运行 `ffmpeg -version` 验证；损坏则自动删除，优先复用 `imageio-ffmpeg` 内置版本，否则多源下载；下载后同样验证 | 提示点重试会自动重新准备或手动放置 ffmpeg.exe |
| 模型下载部分失败 | `models` 步骤自动最多重跑 3 轮（保留已完成文件与 `.vtdl` 分块续传），每次清理 `*.tmp` / `*.assembling` 临时文件后重试 | 网络/磁盘相关建议，重试自动补齐缺失模型 |
| 磁盘空间不足（C 盘默认空间小等） | 体检阶段在 UI 预检之外新增引擎级检查：全新安装需约 22 GB（仅音频 18 GB）、已有安装/修复需约 3 GB；空间不够先自动清理可安全删除的 `data\.tmp`、`data\.uv-cache`、`data\.pip-cache`、旧版本安装包缓存；运行中遇到空间不足也会先清理再重试 | 明确指出所需与剩余空间，建议清理磁盘或改到 `D:\VoiceTrace` 后重试，已下载内容保留续传 |
| 桌面快捷方式被拦截 / 权限不足 | 依次尝试用户桌面 → 公共桌面 → 开始菜单；全部失败不阻断安装 | 提示可直接双击安装目录中的 `声鉴VoiceTrace.exe` |
| 安装全部完成但自动启动失败 | 不再把安装判为失败：保留「立即启动」按钮与桌面图标，日志给出原因 | 点「立即启动」即可 |
| 校验或系统类不可自动修复错误（系统太旧、路径过长、权限拒绝、杀毒拦截等） | 不盲目重试；自动归类并给出明确的可执行建议（清理磁盘/换短路径/管理员运行/检查隔离区/安装运行库等），写入安装日志与安装报告 `error.advice` | 在界面底部、托盘通知与报告中显示建议 |

## 3. 实现位置

- `scripts/setup_client.cs`
  - 安装引擎 `Run()` 增加分步骤自动重试循环（`MaxAttemptsFor` / `CanAutoRecover` / `PrepareAutoRecovery`），状态栏显示「自动恢复（1/1）：… · 正在修复后重试」，日志标注 `↻ 自动恢复` 与 `诊断建议`；新增 `ErrorAdvice`。
  - `download` 步骤：两轮源重试、完整分片先校验复用、同目录损坏包自动跳过、`curl.exe` 兜底下载（`DownloadWithCurl`）、损坏判定清理分片。
  - `copy` 步骤内部最多 3 次重试，失败先调用 `StopTargetProcesses`。
  - `DoDeps` 去掉旧的一次性重跑，改为抛给统一自动恢复循环，并在失败时自动补齐 VC++。
  - `DoFinish` 快捷方式三级回退；`DoLaunch` 启动失败降级为提示不判失败。
  - `RunPhase` 错误信息带最后一行脚本输出，便于诊断建议命中。
- `scripts/setup_doctor.cs`
  - `IsPython312` / `FindPython312Exe`：64 位 + venv/ensurepip 校验，新增注册表与多路径探测；`VerifyVenvPython` 校验虚拟环境路径与位数。
  - `EnsureVcRuntime` 每个源两轮重试。
  - 新增 `GetFreeBytes`、`CleanupForDiskSpace`（只清可安全重建缓存，不碰模型/.venv/源码/当前版本安装包）、`EnsureDiskSpace`。
  - 新增 `RecoveryAdvice.ForMessage` 错误分类建议（磁盘、权限、占用、系统、VC++、安装包、网络、模型、Python/venv、FFmpeg、快捷方式等）。
- `scripts/setup_windows.ps1`
  - `Test-Python312Exe` / `Test-Python312Kind` / `Get-Python312Kind`：64 位探测；静默安装后不可用自动 `/repair` 再试。
  - `Test-VenvHealthy` / `Remove-BrokenVenv`：检测并自动重建损坏 `.venv`，创建失败自动清理再试 1 次；python 阶段在 `.venv` 损坏且无可用 Python 时不再跳过安装。
  - deps 阶段自动 `ensurepip` 修复缺少 pip 的 venv；ffmpeg 阶段增加 `Test-FfmpegExe` 实际运行校验与损坏自动重装。
- `scripts/setup_client_ui.cs`：失败提示、托盘通知与安装报告加入 `error.advice`，文案改为「安装未完成（已自动修复重试）」。
- 版本与文档：版本号同步 1.38.0，更新 README / README_EN / RELEASE_NOTES / CHANGELOG / ROADMAP / TECHNICAL_REPORT / 配置清单等。

## 4. 验证记录（2026-12-29，Windows 11 25H2 Build 26200.7309）

- `scripts/build_setup_client.ps1` 编译成功，`VoiceTrace-Setup.exe` 286,208 字节；PowerShell 5.1 解析 `setup_windows.ps1` 0 个语法错误，三个 `.ps1` 均保留 UTF-8 BOM。
- **坏 `.venv` 自动重建实测**：`D:\Temp\vt_rec_venv` 预置假 `.venv\Scripts\python.exe`，运行安装器 `--auto-install --no-shortcut --no-launch --source dist\VoiceTrace-OneClick-Setup.zip --max-phase venv`，退出码 0；日志显示「检测到已有 .venv 损坏…自动删除并重建」→「虚拟环境 .venv 已创建并通过 64 位 Python 3.12 校验」。
- **旧启动器占用自动停止实测**：`D:\Temp\vt_rec_lock` 中运行目标目录内的 `声鉴VoiceTrace.exe` 后再运行安装器到 `copy` 阶段，退出码 0；日志显示「已自动关闭安装目录内正在运行的旧版/启动器进程：声鉴VoiceTrace.exe (PID …)」，新启动器哈希与 `dist\VoiceTrace-Setup.exe` 一致。
- **损坏 FFmpeg 自动修复实测**：在临时安装目录放置损坏的 `tools\ffmpeg\bin\ffmpeg.exe` 并运行 `setup_windows.ps1 -Phase ffmpeg`，日志显示「检测到损坏的 FFmpeg（无法运行），自动删除并重新准备」→「已复用依赖内置 FFmpeg」→「FFmpeg 已就绪并通过运行校验」，退出码 0。
- **下载失败自动重试/兜底实测**：指向不可用地址 `http://127.0.0.1:1/...` 运行 `--max-phase download`，日志依次出现第一轮失败 → 2 秒后第 2 轮 →「常规下载方式均失败，启用系统 curl 兜底重试」→ 引擎级「自动恢复（1/1）」→ 最终失败并给出「网络或下载源暂时不可用；请检查网络、关闭失效的代理/VPN 后点击重试…」诊断建议，退出码 2。
- **低磁盘 UI 预检**：指向 C 盘临时目录（可用约 7 GB，低于 22 GB 要求）运行 `--auto-install --auto-exit`，被向导目录校验拦截并退出码 2（不进入下载）；引擎级 `EnsureDiskSpace` 做二次兜底与自动清缓存。
- **deps 阶段冒烟**：项目 `.venv` 上运行 `setup_windows.ps1 -Phase deps` 退出码 0（pip 健康检查通过，依赖就绪跳过重装）。
- 全套单元测试：`python -m unittest discover -s tests` 共 **217 项全部通过**（24.8 秒）；`python -m compileall -q app.py core scripts tests voice_trace_compute.py` 与 `node --check static/app.js` 通过。
- 说明：环境变量 `VOICETRACE_SKIP_SPACE_CHECK=1` 仅作为自动化测试/特殊场景跳过磁盘预检的兜底开关，普通用户无需设置。

## 5. 边界与仍然需要人工处理的情况

- 不能自动修复的系统级问题：32 位 Windows / Windows 7 及更早版本、系统缺少 Windows PowerShell 5.1 且被组策略禁用、企业代理强制 TLS 拦截且证书不受信任、杀毒软件直接隔离/删除安装后的文件、用户手动拒绝 UAC / 受控文件夹权限。这些情况会给出明确建议，而不是无限重试。
- 用户显式传入的本地 `--source` 安装包本身损坏时，不会覆盖用户文件；失败后提示检查安装包或改用官方下载。
- 已下载模型权重与虚拟环境不会被自动删除（除明确检测到损坏的 `.venv`、FFmpeg 及缓存/临时文件）；自动清理只针对 `data\.tmp`、`data\.uv-cache`、`data\.pip-cache` 与旧版本安装包缓存。
- 自动重试不会改变模型权重、评分公式、阈值、AV 五分量、综合 AI 概率与同曲判定；安装器仍保留「重试 / 日志」人工兜底入口与安装报告。