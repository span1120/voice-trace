"""声鉴 VoiceTrace — 全局配置与模型元数据。"""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "models"
DATA_DIR = ROOT / "data"
JOBS_DIR = DATA_DIR / "jobs"
DEMOS_DIR = DATA_DIR / "demos"
STATIC_DIR = ROOT / "static"
CACHE_DIR = ROOT / ".cache"

FFMPEG_CANDIDATES = [
    ROOT / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe",
    ROOT / "tools" / "ffmpeg" / "bin" / "ffmpeg",
    ROOT / "tools" / "ffmpeg" / "ffmpeg",
]

APP_NAME = "声鉴 VoiceTrace"
APP_VERSION = "1.46.0"
HOST = os.environ.get("VOICETRACE_HOST", "127.0.0.1")
PORT = int(os.environ.get("VOICETRACE_PORT", "8765"))

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default

# 部署模式：本地默认关闭；VOICETRACE_PUBLIC=1 时开启公开体验版默认值
PUBLIC_MODE = os.environ.get("VOICETRACE_PUBLIC", "").strip().lower() in ("1", "true", "yes", "on")
ACCESS_CODE = os.environ.get("VOICETRACE_ACCESS_CODE", "").strip()
TRUST_PROXY = os.environ.get("VOICETRACE_TRUST_PROXY", "").strip().lower() in ("1", "true", "yes", "on")
COOKIE_SECURE = os.environ.get("VOICETRACE_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes", "on")
# 每个 IP 每小时可提交的检测任务数；0=不限（本地默认 0，公开模式默认 4）
RATE_PER_HOUR = _env_int("VOICETRACE_RATE_PER_HOUR", 4 if PUBLIC_MODE else 0)
# 同时排队/运行的任务上限；0=不限（全局仍串行占用 GPU，保证不爆显存）
MAX_QUEUE = _env_int("VOICETRACE_MAX_QUEUE", 3 if PUBLIC_MODE else 0)
# 历史任务自动清理小时数；0=不自动清理（本地默认 0，公开模式默认 24）
RETENTION_HOURS = _env_int("VOICETRACE_RETENTION_HOURS", 24 if PUBLIC_MODE else 0)
# 公开模式默认单文件 120 MB、最长 10 分钟；本地默认 600 MB、30 分钟
MAX_UPLOAD_MB = _env_int("VOICETRACE_MAX_UPLOAD_MB", 120 if PUBLIC_MODE else 600)
MAX_UPLOAD_BYTES = max(1, MAX_UPLOAD_MB) * 1024 * 1024

# 模型路径
AASIST4_DIR = MODELS_DIR / "AASIST4"
SPECTRA_DIR = MODELS_DIR / "Spectra-AASIST3"
AST_SPOOF_DIR = MODELS_DIR / "AST-ASVspoof5"
AUDIOSET_DIR = MODELS_DIR / "AST-AudioSet"
WAVLM_SV_DIR = MODELS_DIR / "wavlm-base-plus-sv"
SOFIA_DIR = MODELS_DIR / "SOFIA"
# 整曲 AI 音乐生成检测（独立第三视角，仅歌曲路径；与说话人/歌声深伪模型互补）
AST_MUSIC_DIR = MODELS_DIR / "AI-Music-Detection-AST60s"

# 整曲 AI 音乐生成视角的保守校准参数（1.5.0）
# - 模型以 60 s 音频为训练输入，短片段补零到 60 s；<12 s 时长度不足，不参与也不进分。
# - 权重 0.10、logit 调整上限 ±0.40：避免单个整曲模型压倒三个语音/歌声模型的逐窗证据。
# - 模型在第三方 ArtifactBench 2026-09 上 F1 0.840、AI 召回 83.1%、真实音乐误报 28.9%，
#   因此只能在 ≥70% 时作为支持 AI 的旁证、≤30% 时作为反向旁证，30–70% 视为不确定；
#   本机回归：3 首真唱 0.0–0.3%，已确认 AI 整曲 97.7–100%；AI 翻唱/换声样本（ea22aced 94.77% AI 人声）仅 2.4%，
#   说明它检测的是“整曲是否由 AI 生成音乐”，不是“人声是否 AI”，两者冲突时保留为“可能 AI 人声 + 人类伴奏”。
MUSIC_GEN = {
    "weight": 0.10,
    "clip_lo": 0.01,
    "clip_hi": 0.99,
    "logit_cap": 0.40,
    "min_duration_s": 12.0,
    "ai_min": 0.70,
    "real_max": 0.30,
    "window_s": 60,
    "hop_s": 30,
}

# 官方/作者给出的判决阈值（bona fide logit，越高越像真人）
AASIST4_THRESHOLD = -0.8046875
SPECTRA_THRESHOLD = -1.0625009
# 概率校准温度：p(AI)=sigmoid((threshold-score)/T)
AASIST4_T = 1.05
SPECTRA_T = 1.10

# 核心音频参数
SR = 16000
WIN_SAMPLES = 64600          # 4.0375 s，AASIST4 / Spectra / SOFIA 共用窗口长度
ENCODER_MAX_SAMPLES = 64200  # AASIST4 实际送入 encoder 的长度
HOP_SECONDS = 1.0            # 离线时间轴滑窗步长（4.04 s 窗、1 s 步长；相邻窗口重叠约 75%）
MAX_WINDOWS = 180            # 超长音频最多取 180 个窗口（均匀抽样）
MIN_DURATION = 0.8           # 秒，低于此值拒绝
MAX_DURATION = _env_int("VOICETRACE_MAX_DURATION_SEC", 600 if PUBLIC_MODE else 1800)  # 秒；公开模式默认 10 分钟，本地 30 分钟

# 模型元数据（用于前端展示与白皮书）
MODEL_CARDS = {
    "aasist4": {
        "name": "AASIST4",
        "org": "lab260 × BitmanagerAI",
        "release": "2026-12",
        "params": "581 M",
        "backbone": "W2V-BERT 2.0（24 层 Conformer，25 层可学习加权）",
        "head": "MLP 桥接 + ConvNeXt 编码器 + 8 分支异构图注意力（AASIST）",
        "training": "约 26,000 小时、42 个语料库、40+ 种语言（20,848 h 伪造 + 5,374 h 真实）",
        "benchmark": "15 个公开测试集汇总 EER 4.05%，均值 EER 2.15%；ASVspoof 2019 LA 0.05%，In-the-Wild 0.98%，ADD 2022 8.09%，ASVspoof 5 10.34%",
        "license": "CC BY-NC 4.0（仅限非商业用途）",
        "paper": "arXiv:2612.23279",
        "role": "primary",
        "role_label": "主模型 · 语音伪造检测",
    },
    "spectra": {
        "name": "Spectra-AASIST3",
        "org": "lab260 × BitmanagerAI",
        "release": "2026-12",
        "params": "319 M",
        "backbone": "XLS-R 300M（wav2vec 2.0，多语言自监督）",
        "head": "MLP 桥接 + KAN-AASIST（Kolmogorov–Arnold 网络 + 4 分支图注意力）",
        "training": "AASIST4 同一套 26,000 小时混合语料，独立骨干与分类头",
        "benchmark": "同一 15 测试集汇总 EER 7.70%；In-the-Wild 0.96%，ASVspoof 2019 LA 0.72%，ASVspoof 5 13.82%",
        "license": "CC BY-NC 4.0（仅限非商业用途）",
        "paper": "arXiv:2612.23279",
        "role": "secondary",
        "role_label": "独立复核 · 不同骨干架构",
    },
    "ast_spoof": {
        "name": "AST-ASVspoof5",
        "org": "MIT AST / MattyB95",
        "release": "2024",
        "params": "86 M",
        "backbone": "Audio Spectrogram Transformer（AudioSet 预训练，频谱图块 Transformer）",
        "head": "二分类 [Bonafide, Spoof]",
        "training": "ASVspoof 5 语音子集",
        "benchmark": "作者验证集 Accuracy 83.3%，F1 0.889（英语语音、域内结果，跨域泛化有限）",
        "license": "BSD-3-Clause",
        "paper": "Hugging Face model card",
        "role": "rejected",
        "role_label": "候选淘汰 · 域外输出反转，不参与评分",
    },
    "sofia": {
        "name": "SOFIA-RawNet2",
        "org": "中央音乐学院 / 南科大 / 复旦（SOFIA）",
        "release": "2026-06",
        "params": "RawNet2 编码器 + 轻量融合头",
        "backbone": "RawNet2 波形编码器（在 MUSIC8K 合成歌曲上训练）",
        "head": "投影 + 融合分类器（真实歌曲 vs AI 合成歌曲）",
        "training": "MUSIC8K（Suno v5/v5.5、Mureka、ACE-Step、MiniMax 等）及真实歌曲；输入为人声分离轨",
        "benchmark": "论文 Table 2：MUSIC8K-O F1 82.5，MoM 78.4，SONICS 56.5（单分支，弱于多专家版）",
        "license": "研究代码/权重（见 SOFIA 仓库）",
        "paper": "arXiv:2606.16612",
        "role": "singing",
        "role_label": "歌声专项 · AI 合成歌曲人声",
    },
    "audioset": {
        "name": "AST-AudioSet",
        "org": "MIT / Google",
        "release": "2021",
        "params": "87 M",
        "backbone": "Audio Spectrogram Transformer",
        "head": "527 类 AudioSet 多标签",
        "training": "AudioSet（200 万+ 视频/音频片段）",
        "benchmark": "AudioSet mAP 0.485（用于内容路由，不参与真伪打分）",
        "license": "BSD-3-Clause",
        "paper": "arXiv:2104.01778",
        "role": "router",
        "role_label": "内容理解 · 自动识别人声 / 歌声 / 音乐",
    },
    "wavlm_sv": {
        "name": "WavLM-Base-Plus-SV",
        "org": "Microsoft",
        "release": "2022",
        "params": "95 M",
        "backbone": "WavLM Base+（掩码语音建模 + 去噪预训练）",
        "head": "X-Vector 说话人嵌入",
        "training": "多语种说话人识别数据",
        "benchmark": "用于提取片段级说话人向量，检测音色漂移与拼接切换（非真伪分类器）",
        "license": "MIT",
        "paper": "arXiv:2110.13900",
        "role": "speaker",
        "role_label": "说话人一致性 · 拼接辅助取证",
    },
    "ast_music": {
        "name": "AST-Music-60s",
        "org": "AI-Music-Detection / SleepyJesse（Hugging Face）",
        "release": "2024-12",
        "params": "90.8 M",
        "backbone": "Audio Spectrogram Transformer（AudioSet 预训练，60 s 整曲频谱图）",
        "head": "二分类 [human, ai_generated]",
        "training": "SleepyJesse/ai_music_large（约 1.36 万首 AI 生成 / 人类音乐；Suno、Udio 等）",
        "benchmark": "第三方 ArtifactBench 2026-09：F1 0.840、AI 召回 83.1%、真实音乐误报 28.9%；本机 3 首真唱 0.0–0.3%、确认 AI 整曲 97.7–100%",
        "license": "模型卡未声明许可证（基座 AST 为 BSD-3-Clause；再分发前需向作者确认）",
        "paper": "Hugging Face model card（AI-Music-Detection/ai_music_detection_large_60s）",
        "role": "music_gen",
        "role_label": "整曲 AI 生成 · 音乐生成指纹（辅助）",
    },
}

# 融合权重（语音 / 歌声），缺失模型时自动归一化
# 说明：2024 年的 AST-ASVspoof5 在本地实测中对中文 edge-tts 与 LibriSpeech 出现域外输出反转
# （真实语音→Spoof 99.99%，合成语音→Spoof 0.02%），为保证不把错误投票带入结论，默认不参与融合；
# 其代码与权重保留仅用于审计与对照实验。主力为两套 2026-12 旗舰模型（W2V-BERT 2.0 与 XLS-R 骨干）。
FUSION_WEIGHTS = {
    "speech": {"aasist4": 0.72, "spectra": 0.28},
    # 1.2.0：SOFIA 单分支在公开歌声基准 SONICS 的 F1 仅 56.5（接近随机），权重 0.32 过高会系统性把歌曲分数拉向 50%；
    # 下调至 0.15，腾出的权重给 AASIST4 / Spectra，并在歌曲路径启用双视角交叉取证（见 DUAL_VIEW_GATE）。
    "song": {"aasist4": 0.52, "spectra": 0.33, "sofia": 0.15},
}
# 双视角交叉取证门槛：原始混音与分离人声两个视角各自的融合概率都 ≥55% 时，才按逐模型 logit 包络合并
DUAL_VIEW_GATE = 0.55
# 1.3.0：双视角未过门槛时的冲突仲裁
# - 单视角一致（人声轨 AASIST4 与 Spectra 两个独立骨干一致、人声融合 ≥75%、混音未被判死）：
#   保留「分离人声轨」结果（如 AI 人声 + 真实伴奏导致混音被稀释）。
# - 其余情况一律不做单视角定罪，改为混音 0.65 / 人声 0.35 的保守 logit 加权折中：
#   原始混音未经分离、没有 Demucs 伪影；分离人声轨只是辅助证据，出现分歧时以混音视角为主。
# 1.4.1 校准：用户确认的 AI 假唱 144228（24 s、48 kb/s AAC 单声道）呈「人声轨强 AI 79.0%
# [AASIST4 88.2% 18/21 窗、Spectra 68.3% 15/21 窗] + 原始混音被真实伴奏/低码率稀释到 24.4%」。
# 原 70/70/33 门槛只差 1.7/8.6 个百分点就把它压回 43.2% 折中；因此将 Spectra 放宽至 65%、
# 混音下限放宽至 20%，同时新增逐窗覆盖护栏（AASIST4 ≥75% 窗、Spectra ≥60% 窗高于 50%），
# AASIST4 仍要求 ≥70%、人声融合仍要求 ≥75%，避免把单窗口偶发高分或纯分离伪影当成证据。
# 回归：真实演唱 115205（人声 50.3%）与 095615（人声 53.6%、Spectra 21.0%）均不触发；
# 既有单视角样本 095818 / 043905 / cf0013 均满足覆盖护栏，结果不变。
DUAL_VIEW_CONFLICT_WEIGHTS = {"vocals": 0.35, "mix": 0.65}
SINGLE_VIEW_CONSENSUS = {
    "vocals_fused_min": 0.75,
    "aasist4_min": 0.70,
    "spectra_min": 0.65,
    "mix_fused_min": 0.20,
    "aasist4_window_min": 0.75,
    "spectra_window_min": 0.60,
}
# 1.4.1 修订：当 Spectra 在分离人声轨上没有过 65%（例如被伴奏/混响/低码率拖到 50% 出头），
# 但主模型 AASIST4 极强、歌声专项 SOFIA 在「人声轨 + 原始混音」两个视角都支持 AI、
# Spectra 本身也未反对（≥45%）且混音融合仍偏 AI（≥45%）时，不应按 65/35 折中把分数压低：
# 这是「主模型 + 歌声专项」两个独立骨干的单视角一致证据，但原始混音仍弱，故只做保守 blend
# （人声 75% / 混音 25% 逐窗 logit 折中），而不是直接采用人声轨 100%。
# 校准样本（用户确认 AI 假唱）0b740d5e：人声 89.77（AASIST4 98.03 20/20窗、Spectra 53.78 13/20窗、
# SOFIA 64.58 16/20窗），混音 52.25（AASIST4 54.81、Spectra 44.41、SOFIA 60.47）→ 触发，
# 保守折中 83.9%；若直接 65/35 折中只有 69.4%。
# 回归护栏（真实演唱）：115205（人声 50.3%，AASIST4 52.4%）与 095615（人声 53.6%，AASIST4 74.3%，
# SOFIA 54.6%）均不触发；既有 envelope / single-view 样本不受影响；便携版另两例待确认样本
# 5898a18（人声 76.6%、SOFIA 53.4%、混音 42.0%）与 7501968（人声 61.6%）亦不触发。
SINGING_CONSENSUS = {
    "vocals_fused_min": 0.80,
    "aasist4_min": 0.82,
    "spectra_min": 0.45,
    "sofia_min": 0.58,
    "sofia_mix_min": 0.52,
    "mix_fused_min": 0.45,
    "aasist4_window_min": 0.80,
    "sofia_window_min": 0.60,
    "min_view_gap_pct": 15.0,
    "score_blend_vocals": 0.75,
}

# 1.9.0 跨源强一致证据下限（仅歌曲路径、仅作「下限」不重复加分）
# 背景：旧版权重把 Spectra（语音 EER 7.7%、歌声域偏移明显）放在歌曲 33% 权重，SOFIA 单分支占 15%
# （公开 SONICS F1 仅 56.5，接近随机），双视角冲突时又按 混音 65% / 人声 35% 折中；结果部分
# AI 整曲在分离人声上 AASIST4 达 94%–96% 且 100% 窗口过半、AST-Music 达 99.5%–100%，综合仍被
# 压到 49%–67%。这里不再调高所有 AI 分，而是只在「独立来源强一致」时给一个保守下限：
#   strong     ：AASIST4 人声 ≥90% 且 ≥90% 窗口过半；SOFIA 人声 ≥45%（不反对）；AST-Music ≥90% → 下限 86
#   convergent ：AASIST4 人声 ≥65% 且 ≥65% 窗口过半；Spectra 人声 ≥50% 且 ≥50% 窗口过半；
#                SOFIA 人声 ≥45%；AST-Music ≥90% → 下限 74
# 不触发真实护栏：115205 / 095615 / b0b1 / f5f5 / db66 的 AASIST4 人声、Spectra 覆盖或 AST-Music 均不同时满足。
# 阈值来自当前小样本工程校准，属于保守规则下限，不是大规模学习型 stacking；仍要求人工复核。
SONG_CONSENSUS_FLOOR = {
    "min_duration_s": 12.0,
    "strong": {
        "floor_pct": 86.0,
        "aasist_vocals_min": 0.90,
        "aasist_cov_min": 0.90,
        "sofia_vocals_min": 0.45,
        "ast_music_min": 0.90,
    },
    "convergent": {
        "floor_pct": 74.0,
        "aasist_vocals_min": 0.65,
        "aasist_cov_min": 0.65,
        "spectra_vocals_min": 0.50,
        "spectra_cov_min": 0.50,
        "sofia_vocals_min": 0.45,
        "ast_music_min": 0.90,
    },
}

# 元数据关键词线索
AI_TOOL_KEYWORDS = [
    "suno", "udio", "elevenlabs", "so-vits", "sovits", "rvc", "diff-singer", "diffsinger",
    "vocaloid", "synthesizer v", "synthesizerv", "chattts", "gpt-sovits", "fish-speech",
    "cosyvoice", "f5-tts", "openai", "gemini", "sora", "descript", "adobe podcast",
    "krisp", "resemble", "play.ht", "murf", "lovable", "ace-step", "mureka", "heartmula",
    "minimax", "musicgen", "audiogen", "stable audio", "bark", "tortoise", "coqui",
    "ai voice", "aivoice", "voice clone", "voiceclone", "deepfake", "tts",
]
TRANSCODE_KEYWORDS = ["lavf", "lavc", "ffmpeg", "libavformat", "libavcodec"]
CAPTURE_KEYWORDS = ["iphone", "ipad", "android", "samsung", "huawei", "xiaomi", "zoom", "h264", "hevc"]
