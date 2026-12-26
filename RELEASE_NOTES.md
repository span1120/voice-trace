本地优先、可解释的多模态 AI 假唱 / 修音 / 画面 AI 检测工具。只要文件带音轨就能检测；有视频画面时同时分析画面 AI、声画一致性与神态—歌声情绪一致性。

## 本版重点（v1.10.0）

- 新增「神态—歌声情绪一致性」旁证：MediaPipe 52 项表情 blendshape + 嘴角几何判断持续笑意/紧绷，对照由音区与音色明暗构成的声学情绪代理，并检验控制张口度后的笑意—歌声动态同步；仅进入旁证证据链，不改综合概率，不做情绪读心。
- 保留 v1.9「歌曲跨源强一致证据下限」（86% / 74% 两档）与真唱护栏；结果页、打印报告、技术页展示公式、实测指标与局限。
- 路线图新增长期愿景「参考音频库与对照听审」：授权参考库 → 指纹/embedding 检索与 DTW 对齐 → 原唱/上传/AI 翻唱多轨 A/B 同步听审 → 十万条级分桶校准；写明授权红线与「与原唱一致≠自动 AI」边界。
- 14 项不依赖 GPU/权重的纯逻辑单元测试（跨源校准 7 项 + 神态—歌声情绪 7 项）；CI 依赖增加 scipy。

## 下载与安装

- **源码下载**：本页底部自动提供 `Source code (zip)` / `Source code (tar.gz)`，即标签 `v1.10.0`（提交 `295972b`）的完整源码；也可运行：

  ```bash
  git clone --branch v1.10.0 https://github.com/span1120/voice-trace.git
  ```

- 国内镜像：<https://gitee.com/span98/voice-trace>
- 解压后，Windows + NVIDIA 显卡用户双击 `一键安装并启动.bat`（自动装 Python、依赖、FFmpeg 与模型）；硬件门槛见 `配置清单.md`（仅音频显存 8 GB 起；视频全功能 12 GB 起、推荐 16 GB；内存 16 GB；约 25–30 GB 磁盘）。RTX 2060 8 GB 可跑音频检测，视频全功能不保证。
- 源码运行与公开部署：见 `README.md` 与 `deploy/README.md`（`VOICETRACE_PUBLIC=1` 公开模式：访问口令、限流、24 小时清理）。

## 校验

- 本发行版附件提供 `VoiceTrace-v1.10.0-open-source.zip`（约 0.55 MB）与 `VoiceTrace-v1.10.0-open-source.zip.sha256`；附件由 GitHub Actions 从标签 `v1.10.0` 重新打包上传，**校验值以随附 `.sha256` 文件为准**。
- PowerShell 校验：`Get-FileHash -Algorithm SHA256 .\VoiceTrace-v1.10.0-open-source.zip`（与 `.sha256` 文件内容对比）
- 也可解压后运行 `python -m unittest discover -s tests -v` 验证（14 项，无需 GPU 与权重）。

## 许可与边界（重要）

- 代码、文档、脚本：MIT，可自由修改、再分发、升级（欢迎 Issue / PR / fork）。
- 本仓库与发行版只含源码，不含模型权重与用户媒体；权重由安装脚本从上游下载，遵循上游许可。
- AASIST4、Spectra-AASIST3 为 CC BY-NC 4.0（仅非商业）；SOFIA 为研究用途；AST-Music-60s 模型卡未声明许可。商用前必须替换或取得授权，详见 `MODELS.md`。
- 检测结果是统计性取证参考，不是司法鉴定结论；请勿用来对他人进行无依据的公开指控。