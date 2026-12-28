# 第三方组件与模型许可说明

本仓库（代码、前端、脚本与文档）采用根目录 `LICENSE` 中的 **MIT License**。
但本工具运行时依赖的模型权重、模型源码与外部二进制**不属于本仓库代码**；v1.32 起发行版附带的 `VoiceTrace-OneClick-Setup.zip` / `VoiceTrace-Bootstrap-Assets.zip` 只重分发 5 个小文件（SOFIA 的 `model.py`、`model_config_RawNet.yaml`、`sofia_rawnet.pt`、`epoch_49.pth` 与 MediaPipe `face_landmarker.task`），它们各自遵循上游许可，其余大模型在安装时下载、不随包分发。`models/`、`.cache/`、`tools/ffmpeg/`、`tools/mp_libs/`、`data/` 均已写入 `.gitignore`，请勿把权重、用户上传文件、演示媒体或第三方源码提交进仓库。

> 更完整的模型体积、下载路径、商用替换建议与可复现性边界见 **[`MODELS.md`](MODELS.md)**。下面是编写时的许可摘要，便于使用者了解限制，不构成法律意见。实际许可以各上游仓库页面与随附 LICENSE 为准；商用前请逐项核对或联系对应作者。

## 核心模型

| 组件 | 用途 | 上游 | 许可 / 限制 |
| --- | --- | --- | --- |
| AASIST4（W2V-BERT 2.0 + AASIST） | 语音/歌声 AI 主判别 | https://huggingface.co/lab260/AASIST4 | **CC BY-NC 4.0（仅限非商业用途）** |
| Spectra-AASIST3（XLS-R 300M + KAN-AASIST） | 独立骨干复核 | https://huggingface.co/lab260/Spectra-AASIST3 | **CC BY-NC 4.0（仅限非商业用途）** |
| SOFIA-RawNet2 / RawNet2 `epoch_49.pth` | 歌声专项辅助 | https://github.com/homura23/SOFIA | 研究代码/权重，遵循上游仓库许可；商用前需取得作者授权 |
| AST-ASVspoof5 | 审计对照（默认不参与评分） | https://huggingface.co/MattyB95/AST-ASVspoof5-Synthetic-Voice-Detection | BSD-3-Clause（以模型卡为准） |
| AST-AudioSet | 内容路由（语音/歌声/音乐） | https://huggingface.co/MIT/ast-finetuned-audioset-10-10-0.4593 | BSD-3-Clause（以模型卡为准） |
| WavLM-Base-Plus-SV | 说话人一致性辅助取证 | https://huggingface.co/microsoft/wavlm-base-plus-sv | MIT |
| AST-Music-60s（`ai_music_detection_large_60s`） | v1.5 整曲 AI 音乐生成检测（独立第三视角，10% 权重） | https://huggingface.co/AI-Music-Detection/ai_music_detection_large_60s | **模型卡未声明许可证**（基座 AST 为 BSD-3-Clause）；仅作本机研究/评估下载，再分发前需向作者确认 |

## 画面与声画模型

| 组件 | 用途 | 上游 | 许可 / 限制 |
| --- | --- | --- | --- |
| Smaug AI Image Detector | 逐帧画面 AI 主判别 | https://huggingface.co/abacusai/Smaug-AI-Image-Detector | Apache-2.0 |
| CommunityForensics DeepfakeDet-ViT | 逐帧画面 AI 独立复核 | https://huggingface.co/buildborderless/CommunityForensics-DeepfakeDet-ViT | MIT |
| MediaPipe Face Landmarker 1.5.0 + `face_landmarker.task` | 声画跨模态口型/表情追踪 | https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker | Apache-2.0 |

## 音频处理与工具库

| 组件 | 用途 | 许可 / 说明 |
| --- | --- | --- |
| Demucs（htdemucs） | 人声/伴奏分离 | MIT（Facebook Research）；模型权重首次使用时由 Demucs 官方渠道下载 |
| CREPE / torchcrepe | 修音检测的 F0 轨迹提取 | MIT 系（以 PyPI / 上游仓库为准） |
| FFmpeg / imageio-ffmpeg | 音视频解码 | LGPL/GPL（取决于构建）；v1.32 起安装脚本通过 pip 安装 `imageio-ffmpeg==0.8.2` 并优先复用其自带静态 FFmpeg 二进制，或回退下载 FFmpeg ZIP；本仓库源码不打包 FFmpeg 二进制，分发二进制时需遵守对应许可 |
| Python 依赖（`requirements.txt`） | 推理与 Web 服务 | 各 PyPI 包各自许可（PyTorch BSD-3、FastAPI MIT、Transformers Apache-2.0 等，以上游为准） |

## 重要限制

1. **非商业使用**：AASIST4 与 Spectra-AASIST3 权重明确为 CC BY-NC 4.0；SOFIA 为研究用途；AST-Music-60s 模型卡未声明许可证（再分发前需确认）。若要把本项目用于收费检测、商业产品、带广告/付费墙的在线服务或企业生产环境，必须替换为可商用模型或取得上游作者授权。
2. **不包含用户数据**：`data/` 下的检测记录、上传视频和示例媒体不随仓库分发；仓库内文档中的实测数字来自开发时的小样本工程校准，不代表对所有数据的准确率承诺。
3. **不是司法鉴定**：本工具输出的是统计性取证概率，不能单独作为法律、人事或处罚依据。