声鉴 VoiceTrace · Windows 一键整合安装包（v{{APP_VERSION}}）
============================================================

这是给普通用户和 AI 助手准备的 Windows 一键安装包。包内已经附带：
- 完整源码与网页界面；
- SOFIA / MediaPipe 等小体积必需模型文件（约 77 MB）；
- 多镜像、断点续传的模型下载器；
- 自动安装到 D:\VoiceTrace、创建桌面快捷方式并启动的脚本。

更省事的方式（v1.37 起并发提速）
--------------------
如果发行版同时提供约 250 KB 的 VoiceTrace-Setup.exe，优先直接下载并双击它：会自动体检本机、
补齐缺失的 VC++ 运行库等环境、推荐方案并选择安装目录、多文件并发下载并校验模型（支持分段的源还会多线程分段下载安装包），装完自动启动；
以后同一个 exe 就是日常启动器，并在安装完成/失败、引擎就绪/异常/服务断开时通知你。v1.40 起安装器提供三种方案：
完整本地版、本地音频优先版、极速轻量版（只保留实时声音码表 + 上传音频报告，约 8 GB 磁盘、CPU 可用，
无 NVIDIA 显卡默认推荐）。本压缩包保留为免下载安装器或离线分发的手动备选。

推荐用法
--------
1. 把整个压缩包解压到任意文件夹（不要在压缩包里直接双击）；
2. 双击「安装到D盘并创建快捷方式.bat」；
3. 按提示等待完成。脚本会自动：
   - 检查 NVIDIA 显卡和磁盘空间；
   - 没装 Python 3.12 时自动从国内镜像安装；
   - 创建 .venv 并优先用 uv 从清华/阿里/中科大等 PyPI 镜像并行安装依赖（失败回退 pip）；
   - 复用依赖内置的 FFmpeg；
   - 自动探测可用 Hugging Face 镜像，多文件并行 + 分块并发下载模型（默认 4 文件 × 每文件 6 分块线程，约 6 GB，断点续传）；
   - 把程序安装到 D:\VoiceTrace，并创建桌面「声鉴 VoiceTrace」快捷方式；
   - 启动程序并打开浏览器 http://127.0.0.1:8765 。
4. 以后每次使用：双击桌面「声鉴 VoiceTrace」图标；关闭启动窗口即停止本机服务。

如果中途断网/关机
----------------
重新双击「安装到D盘并创建快捷方式.bat」即可续传；已经下载好的依赖、模型和分块不会重复下载。
如果脚本提示模型下载失败，请检查网络后重试，或设置环境变量切换镜像：
  set VOICETRACE_HF_MIRRORS=https://hf-mirror.com,https://aifasthub.com

给 AI 助手/自动化工具的最短指令
------------------------------
下载并解压 VoiceTrace-OneClick-Setup.zip 后，直接运行：
  安装到D盘并创建快捷方式.bat
如需只安装不立即启动，可运行：
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\oneclick_windows.ps1 -InstallDir "D:\VoiceTrace" -NoLaunch

自定义安装盘
------------
默认安装到 D:\VoiceTrace。若 D 盘不存在或空间不足，请用命令行指定其它目录：
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\oneclick_windows.ps1 -InstallDir "E:\VoiceTrace"

硬件前提
--------
- Windows 10/11 64 位；
- NVIDIA 显卡：仅音频检测至少 8 GB 显存；视频全功能建议 12 GB 显存以上、推荐 16 GB；
- 16 GB 内存（推荐 32 GB）；
- 目标盘预留约 25–30 GB 可用空间；首次安装需联网下载约 10 GB 依赖与模型。

更多说明见 README.md、配置清单.md、快速上手.txt。