# 更新日志（Changelog）

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，版本号遵循语义化版本。完整公式、阈值与回归细节见 [`TECHNICAL_REPORT.md`](TECHNICAL_REPORT.md)。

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