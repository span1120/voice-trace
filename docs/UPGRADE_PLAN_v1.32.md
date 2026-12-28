# 声鉴 VoiceTrace v1.32 升级方案：Windows 一键整合安装包与可靠下载链路

> 制定/落地日期：2026-12-28 ｜ 基线：v1.31.0（`f0f9319` 后续文档 `2b65a19`）｜ 目标版本：v1.32.0
> 本版只改安装、下载与分发，不改模型权重、评分公式、阈值、综合概率、AV 五分量与同曲判定。

## 1. 问题背景

用户把 GitHub 开源地址交给 AI 助手，让助手把「声鉴 VoiceTrace」安装到 D 盘并在桌面创建快捷方式，结果长时间卡在"下载失败，好像是镜像的问题"。排查旧版安装链路发现以下真实故障点：

1. `scripts/fast_download.py` 预解析 12 个线程 URL 时按镜像列表轮询（`hf-mirror.net`、`aifasthub.com`、`hf-mirror.com`、`huggingface.co`），任一镜像返回非 200（如官方站在国内不可达、镜像偶发 404/503、签名链接过期）就立刻抛异常中断整个大文件下载。
2. 分块失败后只留在 `.part` 预分配文件中，重跑从头开始；没有本地清单校验，`setup_models.py` 只要看到目标文件存在且大于 0 字节就跳过，可能把截断文件当完整文件。
3. `scripts/setup_models.py` 的 `sofia()` 先 `missing.append(...)` 再下载，即使成功下载也不从 `missing` 移除，主程序仍返回退出码 1，安装器因此报"环境或模型未安装完整"。
4. SOFIA RawNet2 `epoch_49.pth` 硬编码 `raw.githubusercontent.com`，MediaPipe 模型直连 `storage.googleapis.com`，部分国内网络不可达。
5. FFmpeg 依赖 `gyan.dev` 单一下载；Python 3.12 依赖 `python.org` / winget；pip 仅清华 + 官方两源。
6. 旧版 `oneclick_windows.ps1` 固定安装到"脚本所在目录"，不自动放到 D 盘；用户/AI 助手把源码下载到 C 盘临时目录时会占用 C 盘且与"D 盘安装"要求不符。
7. 没有供普通用户或 AI 助手直接下载的"一次说清楚"的整合安装包；README 虽有一键安装说明，但对 AI 助手不够简短明确。

## 2. 本轮目标

- 提供约 76 MB 的 `VoiceTrace-OneClick-Setup.zip`：内含完整源码、批处理入口、安装脚本、下载器与 77 MB 的 SOFIA/MediaPipe 必需小模型；解压后双击 `安装到D盘并创建快捷方式.bat` 即可，含给 AI 助手的最短指令。
- 默认自动安装到 `D:\VoiceTrace`（无 D 盘或空间不足时回退），自动创建桌面快捷方式，在线安装同样生成关闭即停服的 `声鉴VoiceTrace.exe`。
- 重写下载器：多镜像并发探测 + 8 MB 分块并发落盘 + 块级续传 + 签名过期自动重解析 + 总大小/本地清单校验。
- 修复小模型缺失判断；SOFIA/MediaPipe 优先从发行版 `VoiceTrace-Bootstrap-Assets.zip`（Gitee 优先）获取，消除 raw.githubusercontent / Google Storage 单点。
- Python / pip / FFmpeg 全部多源回退；FFmpeg 直接复用 `imageio-ffmpeg==0.8.2` 自带静态二进制，去掉 gyan.dev 依赖。
- 更新 GitHub Actions，打 tag 后自动下载上游小模型、构建并上传安装包、引导资源包、源码包、算力套件与全部 `.sha256`；Gitee 发行版同步上传。
- 保持公开口径：不改动模型权重与评分，所有版本号、文档与测试同步。

## 3. 明确不做

- 不上传约 11.8 GB 的完整离线便携版作为平台附件：GitHub Release 单附件上限 2 GB、Gitee 单个附件 100 MB / 单仓库限制也无法容纳；完整离线便携版仍通过本地文件夹拷贝/网盘分享，或由本轮安装器联网安装。整合包选择"源码 + 必需小模型 + 可靠多源下载器"而非分卷大包，避免依赖用户手动合并几十个分卷。
- 不引入需要登录/付费的国内网盘或第三方上传服务；所有官方下载入口仍在 Gitee/GitHub。
- 不改任何检测算法、模型、阈值与 UI 业务逻辑。
- 不自动收集用户硬件/文件信息；安装日志仅输出到本机终端。

## 4. 变更清单

| 文件 | 变更 |
| --- | --- |
| `scripts/fast_download.py` | 重写为 v1.32：并发探测可用镜像（首个成功后再收集 1.2 s 快速镜像，避免等待慢镜像）；8 MB 分块并发，逐块写入 `.vtdl/NNNNN.part`；每 3 次失败重新解析镜像；总大小与清单校验；`fetch_url` 多 URL 断点续传；`models/.download_manifest.json` |
| `scripts/setup_models.py` | 修复 `sofia()` 成功仍报缺失；新增 `VoiceTrace-Bootstrap-Assets.zip` 优先获取与精确大小校验；`verify_local()` 最终本地复核；保留 `sofia()`/`mediapipe()` 兼容旧调用；HF 文件在下载模式下总是走 `fetch()`（清单可跳过或远端校验） |
| `scripts/fetch_rawnet.py` | 改为引导资源包 + 多 URL 断点续传，不再硬编码单一 GitHub raw |
| `scripts/setup_windows.ps1` | Python 3.12 华为云/淘宝 npm/python.org 三源 + 数字签名校验 + winget 回退；pip 清华/阿里/中科大/官方四源；优先复用 `imageio-ffmpeg` 的 ffmpeg.exe；安装后依赖自检；编译 `声鉴VoiceTrace.exe` 并让快捷方式指向 exe |
| `scripts/oneclick_windows.ps1` | 新增 `-InstallDir`（默认 D 盘 `D:\VoiceTrace`）、`-NoLaunch`、`-NoShortcut`；源码迁移到目标目录并保留已有安装缓存；单独复制整合包自带小模型；启动优先用 exe |
| `scripts/portable_launcher.cs` | Python 解释器路径同时支持便携版 `runtime\python\python.exe` 与在线版 `.venv\Scripts\python.exe`；文案版本号使用 `{{APP_VERSION}}` |
| `安装到D盘并创建快捷方式.bat` | 新增显式 D 盘安装入口 |
| `scripts/oneclick_readme.txt` | 整合包内 `安装说明.txt` 模板（普通用户步骤 + AI 助手最短指令 + 自定义目录 + 硬件前提） |
| `scripts/build_oneclick_package.py` | 新增整合安装包构建脚本（校验资产大小、打包、生成 `.sha256`） |
| `scripts/build_bootstrap_assets.py` | 新增引导资源包构建脚本 |
| `scripts/setup_models.py` 常量 | `BOOTSTRAP_ZIP_URLS`：Gitee `v1.32.0` 优先、GitHub 版本 tag、GitHub latest 回退 |
| `.github/workflows/release.yml` | 新增下载上游小模型、构建并上传 `VoiceTrace-OneClick-Setup.zip`、`VoiceTrace-Bootstrap-Assets.zip` 及 `.sha256` |
| `requirements.txt` | 新增 `imageio-ffmpeg==0.8.2` |
| `tests/test_fast_download.py` | 新增 5 项离线回归测试 |
| `README.md`、`README_EN.md`、`RELEASE_NOTES.md`、`CHANGELOG.md`、`ROADMAP.md`、`TECHNICAL_REPORT.md`、`配置清单.md`、`快速上手.txt`、`开源与发布指南.md`、`MODELS.md` 等 | 版本号与安装说明同步 |

## 5. 验证与验收

- `tests/test_fast_download.py` 5 项通过：Content-Range 解析、分块覆盖、坏镜像自动回退与本地清单跳过、截断旧文件重下、多 URL 续传。
- 全套 Python 单测（184 项）通过，`python -m compileall`、`node --check static/app.js` 通过；PowerShell 5.1/7 解析器检查 `setup_windows.ps1` 与 `oneclick_windows.ps1` 无语法错误。
- 真实 HF 镜像探测：`hf-mirror.net` / `aifasthub.com` / `hf-mirror.com` 可用，官方 `huggingface.co` 不可达时不再阻塞；小文件真实下载成功。
- 本机端到端验证：用整合包解压 → `安装到D盘并创建快捷方式.bat` 安装到测试目录，校验 D 盘自动安装、源码与小模型复制、依赖/模型跳过或校验、`声鉴VoiceTrace.exe` 编译、桌面快捷方式创建、`-NoLaunch` 正常退出；删除旧服务后启动器可用（测试环境按现有 GPU 条件验证）。
- 发行包校验：`VoiceTrace-OneClick-Setup.zip` 约 76 MB、Gitee 单附件 100 MB 限制内；`VoiceTrace-Bootstrap-Assets.zip` 约 72 MB；压缩包内必需文件逐一核对，CSV/SHA-256 与实际上传附件一致。

## 6. 风险与边界

- 依赖与 6 GB 模型首次安装仍需联网；安装器虽支持断点续传与多源切换，但极端断网、系统代理异常、杀毒软件拦截或磁盘权限问题仍需用户按提示处理。
- 整合包是"可靠在线安装器 + 必需小模型"，不是 11.8 GB 离线全量包；如需要完全离线安装，可在已安装机器上用 `scripts\build_portable.ps1` 重建便携版后拷贝整个文件夹。
- `oneclick_windows.ps1` 默认 D 盘策略仅在 D 盘就绪且可用 ≥20 GB 时启用；无 D 盘或空间不足时回退源码目录并打印明确提示，用户可用 `-InstallDir` 指定其它盘。
- `imageio-ffmpeg` 自带二进制版本由依赖 wheel 锁定；若未来版本升级改变路径/文件名，有 `ffmpeg-release-essentials.zip` 多源回退。
- Windows 未签名 exe/bat 可能触发 SmartScreen 提示；这是开源本地软件常规现象，README 与安装说明会提示"更多信息 → 仍要运行"，不提供绕过系统安全策略的脚本。