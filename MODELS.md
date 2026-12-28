# 模型清单与许可说明（v1.33.0）

> 本文件是 `THIRD_PARTY_NOTICES.md` 的补充，面向使用者、二次开发者与商业授权评估。
> 本文是工程整理，不构成法律意见；实际许可以各上游仓库页面、模型卡与随附 LICENSE 为准。

## 0. 一句话结论

- **仓库里的代码、脚本、前端与文档**：MIT License（见根目录 `LICENSE`），任何人都可以 fork、修改、再分发、升级，甚至用于商业项目——**但前提是你自行解决模型权重与第三方组件的许可**。
- **大型模型权重不进入 Git 仓库，也不在源码 zip 里**：`models/` 已被 `.gitignore` 忽略；安装脚本从上游地址/多镜像下载到本机。v1.32 起发行版另附 `VoiceTrace-OneClick-Setup.zip` 与 `VoiceTrace-Bootstrap-Assets.zip`，只内置 SOFIA 4 个文件（`model.py`、`model_config_RawNet.yaml`、`sofia_rawnet.pt`、`epoch_49.pth`）与 MediaPipe `face_landmarker.task` 这 5 个小文件，不包含数 GB 的 AASIST4 / Spectra / Demucs 等大模型；这些小文件的来源与许可见下表。
- **当前默认模型组合只能用于非商业/研究场景**：AASIST4、Spectra-AASIST3 是 CC BY-NC 4.0；SOFIA 为研究代码/权重；AST-Music-60s 模型卡未声明许可证。收费检测、企业生产、广告/付费墙在线服务需要先替换模型或取得上游作者书面授权。
- **v1.16 预备动作—协同发音不新增任何模型权重**：纯 numpy 复用 `av_sync.py` 已有的 MediaPipe 478 点口型/下颌/唇宽序列与 12 阶 LPC F1/F2、CREPE/音高、响度序列；仅增加 CPU 计算，不改变显存门槛与上游许可范围。
- **v1.17 多声源旁证不新增任何模型权重**：`core/multivoice.py` 只用 numpy/scipy/librosa 做 STFT 残差谐波、YIN 基频、MFCC 与确定性 2-means 聚类，仅增加少量 CPU 计算，不改变显存门槛与上游许可范围。
- **v1.20 互动辨假科普页不新增任何模型权重**：内容为纯前端知识库与本地浏览器记录器（`static/app.js` / `static/styles.css`），不运行新的模型推理、不改变综合概率、阈值与显存门槛。
- **v1.21 技巧—口颌状态与唱—说声学差异不新增任何模型权重**：`core/technique_state.py` 复用 `av_sync.py` 已有的 MediaPipe 478 点口颌/面部 blendshape 与音高/响度/质心/浊音序列；`core/speech_song.py` 复用音频重采样与 numpy/scipy/librosa 特征（MFCC/谱质心/RMS/基频）；两项只增加 CPU 计算，不改变显存门槛、上游许可范围、综合概率与阈值。
- **v1.22 同曲分轨拼合、逐窗人声切片与全站单播放不新增任何模型权重**：`core/same_song_mix.py` 只复用同曲流程已有的 Demucs `htdemucs` 分离结果（`vocals_44k_mono.wav`）与原曲 `trim.wav`，用 numpy/scipy/soundfile 做对齐、相加、相减与 FFT 互相关，再由现有 FFmpeg 的 `libmp3lame` 编码 MP3；只增加少量 CPU 计算，不改变显存门槛、上游许可范围、综合概率、同曲五维分数与阈值。
- **v1.32 安装器与整合包不新增任何模型权重、不改变模型调用方式**：只改下载/安装链路；`VoiceTrace-OneClick-Setup.zip` 与 `VoiceTrace-Bootstrap-Assets.zip` 打包的 SOFIA 4 文件与 MediaPipe 模型字节数严格校验，上游来源、许可与研究用途边界与之前完全一致；`imageio-ffmpeg==0.8.2` 作为 pip 依赖安装（其自带 FFmpeg 静态二进制，LGPL/GPL 条款见该 wheel 与 `THIRD_PARTY_NOTICES.md`）。
- **v1.31 战术性破绽边界修正不新增任何模型权重、不改变模型调用方式**：`core/tactical_flaw.py` 只对解释文本做规则分级（把局部破音/走音/沙哑/喘气/小瑕疵/战术停顿/自然抖动等易被 AI 战术模仿的 `for_real` 条目标为 `tactical_prone`、强度 ≤0.08、不作真唱反证、不计分），并同步结果页/打印报告/互动辨假文案；不调用新模型、不改变显存门槛、上游许可范围、AV 五分量、综合概率、同曲五维分数与阈值。
- **v1.30 清唱边界修正与体验/界面优化不新增任何模型权重、不改变模型调用方式**：`core/singing.py` 新增 Demucs 伴奏能量代理（仅提示、不计分）与 Demucs 显式 float32 加载修复；前端/报告仅展示提示。
- **v1.29 报告目录、疑点时间轴、互动辨假 2.0 与可复现评测不新增任何模型权重、不改变模型调用方式**：纯前端/后端流程与评测脚本（`app.py`、`core/interaction_record.py`、`scripts/benchmark.py`、`static/app.js`、`static/styles.css`），不改变显存门槛、上游许可范围、模型评分公式、AV 五分量、综合概率、同曲五维分数与阈值。
- **v1.28 廉价 AI 声学机械感旁证不新增任何模型权重**：`core/mechanical_feel.py` 只用 numpy/scipy/librosa 在 16 kHz 单声道音频上计算 2–7 kHz 带通 HF-HNR 与谱平坦度、音高/颤音正弦拟合纯度与残差、100 ms 能量包络微起伏；不调用新模型、不改变显存门槛、上游许可范围、AV 五分量、综合概率、同曲五维分数与阈值。
- **v1.27 舞台动作—气息稳定性与高音表情旁证不新增任何模型权重**：`core/stage_effort.py` 只用 numpy 复用 `av_sync.py` 已有的 MediaPipe 478 点人脸框中心/倾角/脸宽/眼裂/表情 blendshape 与 100 Hz 音高/响度序列，纯 CPU 计算；不调用新模型、不改变显存门槛、上游许可范围、AV 五分量、综合概率、同曲五维分数与阈值。
- **v1.26 同曲整段双干声自动对齐拼合、麦克风持握—近讲一致性、高跳跃音/快字口型响应不新增任何模型权重**：`core/mic_posture.py`、`core/high_jump_posture.py` 纯 numpy 复用 MediaPipe 478 点口颌序列与 100 Hz 音频特征；`core/same_song_mix.py` 复用同曲 Demucs 分离干声，仅新增 `librosa.sequence.dtw` 粗对齐、numpy 细对齐/重采样与互相关计算；只增加 CPU 计算，不改变显存门槛、上游许可范围、AV 五分量、综合概率、同曲五维分数与阈值。
- **v1.25 口音—语气拟态一致性旁证不新增任何模型权重**：`core/accent_tone.py` 只用 numpy/scipy/librosa 计算音高/响度/谱质心/共振峰（LPC F1/F2）/起音与频段能量特征，纯 CPU 计算；不调用新模型，不识别口音/情绪/歌词，不改变显存门槛、上游许可范围、AV 五分量、综合概率、同曲五维分数与阈值。
- **v1.24 气口—长句长音生理一致性旁证不新增任何模型权重**：`core/breath_capacity.py` 只复用 `av_sync.py` 已有的 100 Hz 音频 `db/voiced/midi` 等特征与 15 fps 人脸网格 `gap/bs_jaw`（口周张开＋下颌开合代理），纯 numpy CPU 计算；不改变显存门槛、上游许可范围、AV 五分量、综合概率、同曲五维分数与阈值。
- **v1.23 辅音口型—声学失配旁证不新增任何模型权重**：`core/consonant_posture.py` 只复用 `av_sync.py` 已有的 MediaPipe 478 点口型/唇宽/唇形 blendshape、内唇像素组织/暗腔比例与 100 Hz 音频特征（`core/av_sync.py` 仅新增 3–8 kHz `hf_ratio` 与 80–1200 Hz `low_ratio` 两个频段能量比），纯 numpy CPU 计算；不改变显存门槛、上游许可范围、AV 五分量、综合概率、同曲五维分数与阈值。
- **不要把权重、用户上传的音频/视频、检测记录提交到仓库或 Release 附件**。

## 1. 参与评分的模型

| 模型 | 目录（下载后本机路径） | 体积（约） | 作用 / 权重 | 上游地址 | 许可 | 商用前要做什么 |
| --- | --- | ---: | --- | --- | --- | --- |
| AASIST4（W2V-BERT 2.0 + AASIST） | `models/AASIST4/` | 2.43 GB | 主模型；歌曲 52%、语音 65% | <https://huggingface.co/lab260/AASIST4> | **CC BY-NC 4.0（仅非商业）** | 取得授权或替换为可商用语音伪造检测模型 |
| Spectra-AASIST3（XLS-R 300M + KAN-AASIST） | `models/Spectra-AASIST3/`（含 `_xlsr/`） | 1.22 GB | 独立骨干复核；歌曲 33%、语音 25% | <https://huggingface.co/lab260/Spectra-AASIST3> | **CC BY-NC 4.0（仅非商业）** | 同上 |
| SOFIA-RawNet2（含 RawNet2 `epoch_49.pth`） | `models/SOFIA/` | 73 MB | 歌声专项；歌曲 15% | <https://github.com/homura23/SOFIA> | 研究代码/权重（以上游仓库为准） | 需向作者确认或替换 |
| AST-Music-60s（`ai_music_detection_large_60s`） | `models/AI-Music-Detection-AST60s/` | 346 MB | 整曲 AI 音乐生成辅助视角；logit 权重 0.10、上限 ±0.40 | <https://huggingface.co/AI-Music-Detection/ai_music_detection_large_60s> | **模型卡未声明许可证**（基座 AST 为 BSD-3-Clause） | 再分发或商用前必须向作者确认许可 |
| Smaug AI Image Detector | `models/Smaug-AI-Image-Detector/` | 868 MB | 视频画面 AI 主判别（0.80） | <https://huggingface.co/abacusai/Smaug-AI-Image-Detector> | 模型卡标注 Apache-2.0 | 保留许可与署名；核对模型卡当前条款 |
| CommunityForensics DeepfakeDet-ViT | `models/CommunityForensics-DeepfakeDet-ViT/` | 83 MB | 视频画面 AI 独立复核（0.20） | <https://huggingface.co/buildborderless/CommunityForensics-DeepfakeDet-ViT> | MIT | 保留版权与许可声明 |

> 权重下载后合计约 **5.0 GB**；再加上 MediaPipe 模型、Demucs 缓存与 Python/CUDA 依赖，首次安装约需 25–30 GB 磁盘。

## 2. 辅助模型与运行时组件（不进入综合概率）

| 组件 | 本机路径 / 来源 | 体积（约） | 用途 | 许可 | 说明 |
| --- | --- | ---: | --- | --- | --- |
| AST-AudioSet | `models/AST-AudioSet/` | 330 MB | 内容路由：说话 / 演唱 / 音乐 | BSD-3-Clause | 不投真伪票 |
| WavLM-Base-Plus-SV | `models/wavlm-base-plus-sv/` | 386 MB | 说话人一致性辅助取证 | MIT | 不投真伪票 |
| AST-ASVspoof5 | `models/AST-ASVspoof5/` | 329 MB | 早期对照候选，**当前不参与评分** | BSD-3-Clause（以模型卡为准） | 可不下；旧安装脚本仍会下载 |
| MediaPipe Face Landmarker 1.5.0 + `face_landmarker.task` | `models/mediapipe/` + `tools/mp_libs/` | 约 4 MB 模型 + 独立运行库 | 声画跨模态口型/表情关键点 | Apache-2.0 | 模型来自 Google Storage |
| Demucs `htdemucs` | `.cache/demucs_repo/` + 首次运行下载的权重 | 约 80 MB | 歌曲人声/伴奏分离 | MIT | 权重由 Demucs 官方渠道获取 |
| CREPE / torchcrepe | Python 包 + 首次下载权重 | 约 2–5 MB | 修音检测的 F0 轨迹 | MIT 系 | 以 PyPI/上游仓库为准 |
| FFmpeg | `tools/ffmpeg/bin/ffmpeg.exe` | 约 200 MB | 音视频解码与重采样 | LGPL/GPL（取决于构建） | 仓库不打包二进制；分发二进制时自行遵守其许可 |
| Python 依赖 | `requirements.txt` | 约 9 GB（含 CUDA 版 PyTorch） | 推理与 Web 服务 | 各包自身许可 | PyTorch BSD-3、FastAPI MIT、Transformers Apache-2.0 等 |

## 3. 下载与核验

```powershell
# 检查本机模型是否齐全（不下载）
.\.venv\Scripts\python.exe scripts\setup_models.py --check

# 下载缺失的模型（可重复运行，支持断点续传；国内默认走 hf-mirror.com）
.\.venv\Scripts\python.exe scripts\setup_models.py

# 只下载某组：core / extra / vision / music / sofia / mediapipe
.\.venv\Scripts\python.exe scripts\setup_models.py core
```

- 下载脚本：`scripts/setup_models.py` + `scripts/fast_download.py` + `scripts/fetch_rawnet.py`。
- 可用环境变量：`HF_ENDPOINT`、`VOICETRACE_HF_MIRRORS`、`SOFIA_RAW_BASE`（见 `deploy/README.md` 与 `.env.example`）。
- **可复现性边界**：当前下载器默认从上游 `main` 分支取文件，未锁定 commit / revision；上游更新可能改变文件内容。需要严格复现时，请自行固定 revision 或在本地留存 `models/` 清单与校验和（见 `ROADMAP.md`）。

## 4. 如果要做商业版 / 商用部署

1. **先不要分发当前权重**：把 `models/` 留在本地或改为用户自行下载也不等于自动获得商用许可；CC BY-NC 4.0 限制的是商业使用本身。
2. **替换非商用模型**：AASIST4、Spectra-AASIST3、SOFIA、AST-Music-60s 需要替换为许可明确允许商用的模型，或取得上游作者书面授权。代码侧模型入口集中在 `core/models.py`、`core/singing.py`、`core/config.py`、`core/scoring.py`。
3. **保留可商用组件声明**：Smaug（Apache-2.0）、CommunityForensics（MIT）、MediaPipe（Apache-2.0）、WavLM（MIT）、Demucs（MIT）等按各自条款保留 NOTICE / 许可文本。
4. **公开部署同样受限**：带广告、付费墙、企业内生产使用的在线服务也属于商业使用；公益/研究演示可继续使用当前模型，但请保留非商业说明。
5. **不要删除限制说明**：二次分发或 fork 时，请保留 `LICENSE`、`THIRD_PARTY_NOTICES.md` 与本文件，避免下游误以为权重可商用。

## 5. 模型与论文来源

- AASIST4 / Spectra-AASIST3：`arXiv:2612.23279`，Hugging Face `lab260/AASIST4`、`lab260/Spectra-AASIST3`。
- SOFIA：`arXiv:2606.16612`，GitHub `homura23/SOFIA`（MUSIC8K 合成歌曲检测）。
- AST-Music-60s：Hugging Face `AI-Music-Detection/ai_music_detection_large_60s`；第三方 ArtifactBench 2026-09 报告 F1 0.840、真实音乐误报 28.9%。
- 其他模型与文献见 `TECHNICAL_REPORT.md` 第 11 节与 `THIRD_PARTY_NOTICES.md`。