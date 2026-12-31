# 声鉴 VoiceTrace · macOS 版（Apple Silicon）

v1.46.0 起提供完整的 macOS 原生应用，极速轻量版与完整版全部功能都可用：

- 实时可疑度码表（麦克风；本机应用声音捕获；虚拟跳线 / 虚拟声卡）
- 上传音频 / 视频文件鉴定（视频文件仅检测声音；完整版另含视频画面与声画链路）
- 原生置顶悬浮码表（CASE-05 战术声鉴匣等形态，可拖动 / 置顶 / 最小化 / 关闭）
- 关闭主窗口不退进程，常驻菜单栏（可切换极速版 / 完整版、打开悬浮码表、退出）
- 在线更新 / 一键更新（更新源码后由应用壳自动重启检测引擎）
- 首次安装向导（应用内自动下载 Python 依赖与模型权重）

## 系统要求

- Apple Silicon（M1 / M2 / M3 / M4 等 arm64）Mac
- macOS 14.2 Sonoma 或更新版本（`Core Audio Process Tap` 按应用捕获系统声音从 14.2 开始提供）
- 首次安装需联网下载约 4 GB（极速版）/ 6 GB（完整版）的依赖与模型权重
- 建议可用磁盘空间：极速版 ≥ 10 GB，完整版 ≥ 14 GB；统一内存建议 8 GB 以上（16 GB 更流畅）

> 不提供 Intel（x86_64）版本；PyTorch 官方 macOS wheel 自 2.3 起不再发布 x86_64 版本，因此本版本只面向 Apple Silicon。

## 安装与首次使用

1. 从 GitHub Release（`v1.46.0` 及以上）下载 `VoiceTrace-vX.Y.Z-macOS-arm64.dmg`（或 `.zip`），把 `VoiceTrace.app` 拖入「应用程序」。
2. 首次启动：在「应用程序」里右键 `VoiceTrace` → 打开。
   当前构建为 ad-hoc 签名、未做 Apple 公证，若下载后提示「已损坏，无法打开」，请在终端执行：
   ```bash
   xattr -dr com.apple.quarantine /Applications/VoiceTrace.app
   ```
3. 首次打开会出现版本选择页：选择「极速轻量版」或「完整版」→ 点「安装」→ 等待安装日志完成 → 自动启动。两个版本分别安装在：
   - `~/Library/Application Support/VoiceTrace/lite`（极速版，端口 8766）
   - `~/Library/Application Support/VoiceTrace/full`（完整版，端口 8765）
   两者互相独立、可共存，在菜单栏波形图标右键即可切换或安装另一个版本。
4. 关闭主窗口（红色叉号）后应用仍驻留在菜单栏波形图标；左键图标显示 / 隐藏主窗口，右键打开菜单（显示主窗口、悬浮码表、切换版本、打开数据目录、退出）。

## 推理设备（Apple Metal / MPS 与 CPU）

- 默认 `auto`：优先使用 Apple Silicon 的 MPS（Metal）加速，算子不支持时由 PyTorch 自动回退 CPU（已设置 `PYTORCH_ENABLE_MPS_FALLBACK=1`）。
- 极速版顶栏「计算」下拉可选择「自动（显卡优先）」或「CPU」；选择「显卡」时在 Mac 上使用 MPS，加载或预热失败会自动回退 CPU 并提示。
- 完整版默认同样为 MPS 优先 / CPU 回退；需要强制 CPU 调试时可在启动检测引擎前设置环境变量 `VOICETRACE_DEVICE=cpu`。
- Demucs 人声分离、torchcrepe 基频与视频画面模型（Smaug 等）均支持 MPS，失败会自动回退 CPU 重试。

## 音频输入说明

### 麦克风 / 虚拟跳线
使用 WKWebView 的标准麦克风采集，首次点击开始时 macOS 会弹出麦克风权限请求（使用说明来自应用 Info.plist 的 `NSMicrophoneUsageDescription`）。如果使用了 BlackHole 等虚拟声卡作为系统输入，也可在下拉中选择。

### 监听某个应用发出的声音（含本机播放）
macOS 版不再依赖 Windows 的进程回环接口，而是通过应用包内置的 `VoiceTraceAudioHelper.app` 调用 **Core Audio Process Tap（macOS 14.2+）**：

- 在输入源下拉的「应用声音」分组中选择正在播放的应用（浏览器、音乐 / 视频播放器、直播 / 唱歌软件等），采集其进程树输出到扬声器的声音，不占用麦克风；
- 首次采集时系统会弹出「系统音频录制」权限提示（使用说明来自 `VoiceTraceAudioHelper.app` 内的 `NSAudioCaptureUsageDescription`）。请在「系统设置 → 隐私与安全性 → 屏幕与系统音频录制（或 音频录制）」中允许「声鉴音频助手」；如未弹出或误点拒绝，请在此开启后重新选择应用；
- 应用列表会区分「正在发声」与空闲应用；只有已接入过音频输出的应用才会出现在可监听列表中（先让目标应用播放一下声音再刷新列表）；
- 如果目标应用尚未接入音频输出或创建 Tap 失败，界面会给出具体错误并让你刷新重选。
- 该能力不修改系统输出设备，无需安装 BlackHole / Soundflower 等虚拟驱动。

## 数据与目录

所有运行数据都在 `~/Library/Application Support/VoiceTrace/<lite|full>/`：

| 路径 | 内容 |
| --- | --- |
| `.venv/` | 应用专用 Python 3.12 虚拟环境（由内置独立 Python 运行时创建） |
| `runtime/` | 解压自应用包的内置 Python 3.12 arm64 运行时（仅首次安装需要） |
| `models/` | AASIST4、Spectra-AASIST3、SOFIA、AST 系列、Smaug、MediaPipe 等模型 |
| `.cache/` | Demucs / Hugging Face 缓存 |
| `tools/` | `tools/ffmpeg/bin/ffmpeg` 静态 FFmpeg、`tools/mp_libs` MediaPipe |
| `data/` | 检测任务、设置、日志（`server.out.log` / `server.err.log` / `_restart_after_update.sh`） |
| `VERSION` | 当前程序源码版本（在线更新后更新） |

## 在线更新机制

- 极速版与完整版页面顶栏保留「检查更新 / 发现 vX.Y.Z」与「立即更新并自动重启」；
- macOS 应用壳模式下 `core/updater.py` 识别为 `mac_app`：下载并校验 GitHub / Gitee 开源包后按白名单覆盖 `core / static / scripts / docs / compute_kit / deploy` 与顶层程序文件，不触碰 `models / data / .venv / runtime / .cache`；
- 更新完成后重启助手脚本会停止旧 uvicorn 进程，应用壳检测到检测引擎退出后在 1~2 秒内自动拉起新进程并刷新主窗口页面，无需重新安装 `.app`；
- `.app` 内的 Python 运行时、Swift 壳与音频助手不会通过后端在线更新替换；它们随新的 DMG 发布。应用壳启动时若发现新应用包内源码版本高于数据目录版本（例如覆盖安装了新 DMG），会自动解压内置 `backend-src.tar.gz` 覆盖源码后再启动。

## 从源码构建（仅在 Mac 上）

要求 Xcode Command Line Tools（Swift 5.9+）、Python 3.12（仅脚本工具）、bash、`curl`、`sips`、`iconutil`、`hdiutil`、`codesign`。

```bash
# 在仓库根目录
bash scripts/build_macos_app.sh
# 产物：
# dist/VoiceTrace-vX.Y.Z-macOS-arm64.dmg  (+ .sha256)
# dist/VoiceTrace-vX.Y.Z-macOS-arm64.zip  (+ .sha256)
```

脚本会：

1. `swift build -c release --arch arm64 --package-path mac` 编译 `VoiceTrace` 与 `VoiceTraceAudioHelper`；
2. 组装 `VoiceTrace.app`：`Contents/MacOS/VoiceTrace`、`Contents/Helpers/VoiceTraceAudioHelper.app`、`Contents/Resources/{backend-src.tar.gz, python-runtime.tar.gz, VoiceTrace.icns, VERSION}` 与 `Info.plist`；
3. 下载并内嵌 `python-build-standalone` Python 3.12.16 arm64 运行时（约 23 MB）；
4. 把仓库源码打包为 `backend-src.tar.gz`（不含 `.git / models / data / dist / tests / design / tools / .venv`）；
5. ad-hoc 签名并生成 DMG（含 Applications 快捷方式与首次使用说明）和 ZIP。

本地 Mac 开发调试（已安装 Xcode 与 Python 3.12）也可以直接双击运行 `python3 scripts/mac_bootstrap.py --profile lite --app-root /tmp/vt-lite` 体验后端安装流程；但 Swift 壳的安装资源需要按上述脚本打包。

### GitHub Actions 自动构建

- `.github/workflows/ci.yml` 的 `macos-build` job：在 `macos-15-intel` 上交叉编译 arm64 的 Swift 两个目标、校验脚本，并执行一次完整试打包（`VoiceTrace.app` / DMG / ZIP / sha256）；
- `.github/workflows/macos-release.yml`：推送 `v*` 标签时在 `macos-15-intel` 上交叉构建 arm64 DMG / ZIP 并上传到对应的 GitHub Release。
- 说明：2026 年底 GitHub 托管 macOS arm64 runner 容量紧张（`macos-15` / `macos-latest` 长时间排队，`macos-14` 已退役），因此 CI 改用同代 Intel runner 交叉编译 arm64；产物仍是 Apple Silicon（arm64）应用，打包与代码签名流程一致。若 runner 池恢复，可把 `runs-on` 改回 `macos-15` 做原生编译验证。

### 后续正式签名与公证

当前 Release 为 ad-hoc 签名，首次启动需要右键打开或移除隔离属性。若后续需要「双击即装、无安全提示」，请准备 Apple Developer Program 账号并配置：

- Developer ID Application 证书与私钥（导出 `.p12`）及证书密码；
- Apple ID、App 专用密码、Team ID；

在 `scripts/build_macos_app.sh` 的签名步骤替换为 `codesign --force --deep --options runtime --timestamp --sign "Developer ID Application: ..."`，并补充 `xcrun notarytool submit ... --wait` 与 `xcrun stapler staple`。两个嵌套可执行文件（`VoiceTrace` 与 `VoiceTraceAudioHelper.app`）需按由内到外顺序签名；脚本的 `--deep` 仅用于当前 ad-hoc 阶段。

## 已知边界与排错

- CI 运行在 GitHub Actions 的 macOS 15 Intel runner（交叉编译 arm64），当前仓库作者环境为 Windows；Swift 壳与 Core Audio Tap 已在 GitHub Actions 完成编译与 `VoiceTrace.app / DMG / ZIP` 试打包验证，但真机上的 TCC 授权、MPS 推理与全屏悬浮行为需要按以下清单在 Mac 上实测确认。
- 若「监听应用声音」没有声音：核对「系统设置 → 隐私与安全性 → 屏幕与系统音频录制」是否允许「声鉴音频助手」；目标应用是否正在输出声音（先播放再刷新列表）；蓝牙耳机 / 汇聚设备等切换过输出设备时重新选择应用。
- 若检测引擎启动失败：打开菜单栏「打开数据目录」查看 `data/server.err.log`，或在首次安装日志中查看下载失败原因；安装可以重试并复用已下载内容。
- 首次启动 MPS 推理可能比 CUDA 慢（部分算子回退 CPU 或模型首次编译），属正常现象；实时页面有 `device_label` 显示当前实际使用的设备。
- Demucs、torchcrepe、MediaPipe 等第三方库对 MPS 的支持随版本变化，后端已统一做 CPU 回退；如遇异常可先切 CPU 验证是否为 MPS 算子兼容问题。
- 完整版与极速版都要求页面访问 `127.0.0.1`，应用 `Info.plist` 已允许本地网络 HTTP 与麦克风权限；不要使用远程地址打开本地引擎。

## 验证记录

- Windows / Linux CI 与本地：Python `compileall` 通过；单元测试 270 项通过；`node --check static/{app,lite,float}.js` 通过。
- macOS CI（`macos-15-intel` 交叉编译 arm64）：`swift build -c release --arch arm64 --package-path mac` 通过（`VoiceTrace` 与 `VoiceTraceAudioHelper` 两个可执行文件）；`scripts/mac_bootstrap.py` / `core/mac_audio.py` / `core/device.py` 编译通过；`plutil -lint` 通过；`scripts/build_macos_app.sh` 完整试打包通过并生成 `VoiceTrace.app`、DMG、ZIP 与 sha256。
- `macOS Release` 工作流在打 `v1.46.0` 标签后执行实际发布构建并把 DMG / ZIP / sha256 上传到 GitHub Release。
