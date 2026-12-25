"""声学取证：频谱天花板、谐波纹理、微韵律、瞬态/接缝、元数据、质量评估。

说明：这些手工声学特征只作为「可解释的旁证」——它们帮助说明模型为什么给出某个判断，
但不单独决定最终结论。每项都给出实测值、AI/真实倾向得分（0–100，50 为中性）与科学局限。
"""
from __future__ import annotations

import math
import re
from typing import Any

import numpy as np

from .config import (
    AI_TOOL_KEYWORDS,
    CAPTURE_KEYWORDS,
    MAX_DURATION,
    TRANSCODE_KEYWORDS,
)

EPS = 1e-10


def _db(x: float | np.ndarray, ref: float = 1.0) -> Any:
    return 20.0 * np.log10(np.maximum(np.abs(x) / ref, 1e-9))


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64)) + 1e-18))


def frame_rms_db(audio: np.ndarray, frame: int = 400, hop: int = 160) -> np.ndarray:
    n = len(audio)
    if n < frame:
        audio = np.pad(audio, (0, frame - n))
        n = frame
    n_frames = 1 + (n - frame) // hop
    # 向量化分帧
    idx = np.arange(frame)[None, :] + hop * np.arange(n_frames)[:, None]
    frames = audio[idx].astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    return 20 * np.log10(rms + 1e-9)


def active_mask_from_rms(rms_db: np.ndarray) -> np.ndarray:
    if len(rms_db) == 0:
        return np.zeros(0, dtype=bool)
    p95 = float(np.percentile(rms_db, 95))
    thr = max(p95 - 28.0, -56.0)
    mask = rms_db > thr
    if mask.mean() < 0.06:
        mask = rms_db > float(np.percentile(rms_db, 55))
    return mask


def estimate_f0_hnr(audio: np.ndarray, sr: int = 16000, fmin: float = 60.0, fmax: float = 900.0) -> dict[str, Any]:
    """自相关法逐帧估计 F0 与 HNR（40 ms 窗，20 ms 步长）。"""
    win, hop = 640, 320
    n = len(audio)
    if n < win:
        audio = np.pad(audio, (0, win - n))
        n = win
    n_frames = 1 + (n - win) // hop
    idx = np.arange(win)[None, :] + hop * np.arange(n_frames)[:, None]
    frames = audio[idx].astype(np.float64)
    frames = frames - frames.mean(axis=1, keepdims=True)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    rms_db = 20 * np.log10(rms + 1e-9)
    active = active_mask_from_rms(rms_db)

    window = np.hanning(win)
    nfft = 2048
    spec = np.fft.rfft(frames * window[None, :], n=nfft, axis=1)
    ac = np.fft.irfft(np.abs(spec) ** 2, n=nfft, axis=1)[:, :win]
    ac0 = ac[:, :1] + 1e-12
    acn = ac / ac0
    lag_min = max(1, int(sr / fmax))
    lag_max = min(win - 2, int(sr / fmin))
    seg = acn[:, lag_min:lag_max + 1]
    peak_idx = np.argmax(seg, axis=1) + lag_min
    peak_val = np.max(seg, axis=1)
    # 抛物线插值细化峰位
    f0 = np.zeros(n_frames, dtype=np.float64)
    hnr = np.full(n_frames, np.nan, dtype=np.float64)
    for i in range(n_frames):
        k = int(peak_idx[i])
        r = float(peak_val[i])
        if k <= 1 or k >= win - 2:
            continue
        y0, y1, y2 = acn[i, k - 1], acn[i, k], acn[i, k + 1]
        denom = (y0 - 2 * y1 + y2)
        delta = 0.5 * (y0 - y2) / denom if abs(denom) > 1e-9 else 0.0
        delta = float(np.clip(delta, -0.5, 0.5))
        lag = k + delta
        f0[i] = sr / lag
        if 0.05 < r < 0.995:
            hnr[i] = 10 * np.log10(max(r, 1e-3) / max(1 - r, 1e-3))
    voiced = active & (peak_val > 0.42) & (f0 >= fmin) & (f0 <= fmax) & np.isfinite(hnr)
    return {
        "f0": f0, "hnr": hnr, "voiced": voiced, "rms": rms, "rms_db": rms_db,
        "active": active, "hop": hop, "win": win,
    }


def _band_mean(f: np.ndarray, Pdb: np.ndarray, f1: float, f2: float) -> float | None:
    m = (f >= f1) & (f < f2)
    if not np.any(m):
        return None
    return float(np.mean(Pdb[m]))


def _welch_psd(x: np.ndarray, sr: int):
    from scipy.signal import welch
    from scipy.ndimage import uniform_filter1d

    x = np.asarray(x, dtype=np.float64)
    target = sr * 240
    if len(x) > target:
        # 均匀取 6 段 20 秒，兼顾整段
        pieces = []
        for i in range(6):
            s = int(len(x) * i / 6)
            pieces.append(x[s:s + sr * 20])
        x = np.concatenate(pieces)
    nperseg = 8192
    while nperseg > len(x) and nperseg > 512:
        nperseg //= 2
    nperseg = max(512, min(nperseg, 8192, len(x)))
    f, Pxx = welch(x, fs=sr, nperseg=nperseg, noverlap=nperseg // 2, window="hann", scaling="density")
    Pdb = 10 * np.log10(Pxx + 1e-18)
    ref_mask = (f >= 150) & (f <= 4000)
    ref = float(np.percentile(Pdb[ref_mask], 92)) if np.any(ref_mask) else float(np.max(Pdb))
    Pdb_rel = Pdb - ref
    smooth = uniform_filter1d(Pdb_rel, size=max(3, min(11, len(Pdb_rel) // 120 or 3)))
    return f, Pxx, Pdb_rel, smooth


def analyze_spectral_ceiling(fullband: np.ndarray, sr: int, info: dict[str, Any], content_type: str) -> dict[str, Any]:
    # 对歌曲分离轨：fullband 是 44.1 kHz 的人声轨，但若原始文件本身只有 24 kHz，
    # 12 kHz 以上的「悬崖」只是源采样率上限而不是声码器证据，必须按源文件采样率判定是否可测。
    try:
        source_sr = int(info.get("sample_rate") or sr)
    except Exception:
        source_sr = sr
    sr_est = min(int(sr), source_sr) if source_sr > 0 else int(sr)
    nyq = sr_est / 2.0
    nyq_khz = nyq / 1000.0
    codec = (info.get("audio_codec") or "").lower()
    lossy = codec in {"mp3", "aac", "opus", "vorbis", "wma", "ac3", "eac3"}
    try:
        bitrate = float(info.get("audio_bitrate") or 0.0)
    except (TypeError, ValueError):
        bitrate = 0.0
    metrics = [
        {"label": "分析采样率", "value": f"{sr/1000:.1f} kHz", "hint": "FFmpeg 解码后保留的全带采样率"},
        {"label": "奈奎斯特频率", "value": f"{nyq_khz:.2f} kHz", "hint": "有效带宽上限（取源文件与当前分析轨采样率的较小值）"},
    ]
    if source_sr != int(sr):
        metrics.insert(1, {"label": "源文件采样率", "value": f"{source_sr/1000:.1f} kHz", "hint": "原始上传文件的音轨采样率"})
    if sr < 32000 or source_sr < 32000 or nyq_khz < 11.0:
        return {
            "id": "spectral_ceiling",
            "name": "频谱天花板",
            "icon": "spectrum",
            "applicable": False,
            "ai_score": None,
            "level": "na",
            "headline": "源采样率过低，无法评估高频截断",
            "summary": f"源音轨采样率仅 {sr_est/1000:.1f} kHz（奈奎斯特 {nyq_khz:.1f} kHz），超过该频率的信息在文件里本就不存在，因此无法用高频能量判断是否来自低采样率声码器。",
            "metrics": metrics,
            "rationale": "许多语音合成/声码器先在 16–32 kHz 上生成波形，再上采样到 44.1/48 kHz 导出，结果是在 8/11.025/12/16 kHz 处出现「频谱悬崖」。但宽带电话、低码率音频也会天然带限，所以这是一条弱旁证，不能单独定性。",
            "caveats": "需要 ≥ 32 kHz 采样率的源文件才能评估 16 kHz 以上的截断；有损编码本身也会切掉高频。",
            "cutoff_khz": None, "band_scan": [],
        }
    try:
        f, Pxx, Pdb, smooth = _welch_psd(fullband, sr)
    except Exception as e:  # noqa: BLE001
        return {
            "id": "spectral_ceiling", "name": "频谱天花板", "icon": "spectrum", "applicable": False,
            "ai_score": None, "level": "na", "headline": "频谱分析失败",
            "summary": f"频谱估计失败：{e}", "metrics": metrics, "rationale": "", "caveats": "",
            "cutoff_khz": None, "band_scan": [],
        }
    # 99.5% 功率带宽
    total = float(np.sum(Pxx)) + 1e-18
    cum = np.cumsum(Pxx) / total
    f_eff = float(f[min(len(f) - 1, int(np.searchsorted(cum, 0.995)))]) / 1000.0
    metrics.append({"label": "99.5% 功率带宽", "value": f"{f_eff:.2f} kHz", "hint": "集中了 99.5% 信号能量的频带宽度"})
    candidates = [8.0, 11.025, 12.0, 16.0, 20.0, 22.05, 24.0]
    band_scan: list[dict[str, Any]] = []
    best = None
    for fc in candidates:
        entry: dict[str, Any] = {
            "khz": fc, "eligible": False, "low_db": None, "high_db": None,
            "drop_db": None, "high_silent_pct": None, "meets": False,
            "status": "超出有效带宽（需 ≤ 0.72×奈奎斯特）", "selected": False,
        }
        if fc <= nyq_khz * 0.72:  # 上方至少要留出约 25% 的观测带
            entry["eligible"] = True
            low = _band_mean(f, smooth, max(300.0, fc * 900 * 0.80), fc * 1000 * 0.96)
            hi = _band_mean(f, smooth, fc * 1000 * 1.05, min(fc * 1000 * 1.38, nyq * 0.985))
            if low is None or hi is None:
                entry["status"] = "频带数据不足"
            else:
                drop = low - hi
                above = (f > fc * 1000 * 1.03) & (f < nyq * 0.98)
                above_floor_frac = float(np.mean((Pxx[above] < 1e-13) | (Pdb[above] < -78))) if np.any(above) else 0.0
                meets = bool(low > -34 and hi < -40 and drop > 18)
                entry.update({
                    "low_db": round(float(low), 1), "high_db": round(float(hi), 1),
                    "drop_db": round(float(drop), 1), "high_silent_pct": round(above_floor_frac * 100, 0),
                    "meets": meets, "status": "达到断崖判定条件" if meets else "未达阈值",
                })
                if meets and (best is None or drop > best["drop"]):
                    best = {"fc": fc, "drop": float(drop), "low": float(low), "high": float(hi), "above": above_floor_frac}
        band_scan.append(entry)
    if best is not None:
        for entry in band_scan:
            if entry["khz"] == best["fc"]:
                entry["selected"] = True

    if best is not None:
        fc = best["fc"]
        drop = best["drop"]
        above = best["above"]
        high_top = _band_mean(f, smooth, fc * 1000 * 1.5, min(fc * 1000 * 2.0, nyq * 0.985))
        if high_top is None:
            high_top = best["high"]
        metrics.append({"label": "检测到能量断崖", "value": f"{fc:g} kHz", "hint": "断崖两侧能量差最大且符合常见重采样边界"})
        metrics.append({"label": "断崖深度", "value": f"{drop:.1f} dB", "hint": f"断崖下侧 {best['low']:.1f} dB → 上侧 {best['high']:.1f} dB"})
        metrics.append({"label": "高频静默比例", "value": f"{above*100:.0f}%", "hint": "截止频率以上接近数字零能量的频点占比"})
        # 低码率有损编码（典型如 46–64 kb/s AAC 低通到 11–13 kHz）天然会形成高频断崖，
        # 这类断崖与 AI 声码器无关，必须按编码混杂因素处理为中性，不能列为 AI 证据。
        codec_limited = bool(lossy and (
            (fc <= 12.05 and (bitrate <= 0 or bitrate <= 128))
            or (fc <= 16.05 and 0 < bitrate <= 96)
        ))
        if codec_limited:
            bit_txt = f"{bitrate:.0f} kb/s " if bitrate > 0 else ""
            metrics.append({"label": "编码混杂因素", "value": f"有损 {codec.upper()} {bit_txt}".strip(),
                            "hint": "低码率有损编码的原生低通与断崖位置一致，本项按中性处理，不计入 AI 证据"})
            headline = f"{fc:g} kHz 高频截止与 {bit_txt}{codec.upper()} 低码率编码一致"
            summary = (
                f"平均功率谱在约 {fc:g} kHz 之后骤降 {drop:.1f} dB，截止频率以上 {above*100:.0f}% 的频点接近数字零能量。"
                f"但源音轨是 {bit_txt or '有损 '}{codec.upper()} 编码：该码率的有损编码器通常原生把高频低通到 11–13 kHz，"
                "断崖可由编码器直接解释，不能作为 AI 声码器证据。"
            )
            if content_type in ("song", "music"):
                summary += " 当前为歌曲/音乐内容，伴奏与平台转码也会造成同类低通。"
            rationale = (
                "神经声码器确实会在内部采样率奈奎斯特处留下频谱断崖，但 AAC/MP3/Opus 等有损编码器为了节省码率同样会低通；"
                "当断崖频率与编码器典型低通范围一致且码率较低时，这条线索没有鉴别力，必须按中性处理。"
            )
            caveats = "低码率有损编码天然带限；不能凭高频截止判断 AI。"
            return {
                "id": "spectral_ceiling", "name": "频谱天花板", "icon": "spectrum",
                "applicable": True, "ai_score": 42.0, "level": "neutral",
                "headline": headline, "summary": summary, "metrics": metrics,
                "rationale": rationale, "caveats": caveats, "cutoff_khz": fc,
                "cutoff_drop_db": round(drop, 1),
                "band_scan": band_scan,
            }
        score = 46.0 + min(24.0, max(0.0, drop - 18.0) * 0.65)
        if above > 0.85:
            score += 5.0
        if high_top < -70:
            score += 5.0
        if content_type in ("song", "music"):
            # 音乐/歌曲的高频截止可能来自伴奏、混音低通、平台转码或有损编码，鉴别力弱，
            # 统一压到中性区（<55），只作为观察项，不作为 AI 证据。
            score = min(score, 50.0)
        if lossy and fc in (16.0, 20.0, 22.05):
            score -= 5.0
            metrics.append({"label": "编码混杂因素", "value": f"有损 {codec.upper()}", "hint": "有损编码同样可能在 16/20 kHz 处截断，已下调该项线索强度"})
        score = float(np.clip(score, 36, 78))
        level = "ai" if score >= 55 else "neutral"
        if fc in (11.025, 12.0):
            typical = "22.05/24 kHz 声码器上采样"
        elif fc == 16.0:
            typical = "32 kHz 声码器上采样（也可能是宽带语音/有损编码）"
        elif fc in (20.0, 22.05, 24.0):
            typical = "低码率编码或 40–48 kHz 生成管线（线索较弱）"
        else:
            typical = "低采样率生成管线（也可能是电话/窄带录音）"
        headline = f"{fc:g} kHz 处出现 {drop:.0f} dB 高频断崖"
        summary = (
            f"平均功率谱在约 {fc:g} kHz 之后骤降 {drop:.1f} dB，截止频率以上 {above*100:.0f}% 的频点接近数字零能量。"
            f"这常见于{typical}；它说明文件经过带限/重采样，而不是直接证明由 AI 生成。"
        )
        if content_type in ("song", "music"):
            summary += " 当前为歌曲/音乐内容，混音与伴奏编码也会造成高频截止，因此只作为弱线索。"
        rationale = (
            "神经声码器（HiFi-GAN、Vocos、BigVGAN 等）与不少 TTS/歌声合成管线在 16–32 kHz 内部采样率上生成波形，"
            "导出为 44.1/48 kHz 时只是补零/插值上采样，于是功率谱在内部奈奎斯特频率处形成近似阶跃的低通悬崖。"
            "真实麦克风录音即使经有损压缩，也常保留更平缓的高频滚降或编码器噪声底。"
        )
        caveats = "宽带电话（16 kHz）、低码率 MP3/AAC、主动降噪和录音笔低通都会产生类似截断；必须结合模型输出与其他维度交叉判断。"
        return {
            "id": "spectral_ceiling", "name": "频谱天花板", "icon": "spectrum",
            "applicable": True, "ai_score": round(score, 1), "level": level,
            "headline": headline, "summary": summary, "metrics": metrics,
            "rationale": rationale, "caveats": caveats, "cutoff_khz": fc,
            "cutoff_drop_db": round(drop, 1),
            "band_scan": band_scan,
        }

    # 未检测到明显断崖
    top_band = _band_mean(f, smooth, nyq * 0.72, nyq * 0.95)
    top_band = top_band if top_band is not None else -99.0
    metrics.append({"label": "最高频段能量", "value": f"{top_band:.1f} dB", "hint": "相对 0.15–4 kHz 第 92 百分位的能量"})
    if top_band > -52:
        score = 20.0
        level = "real"
        headline = "高频信息连续，未见简单重采样断崖"
        summary = (
            f"全带功率谱平滑延伸到接近奈奎斯特频率（{nyq_khz:.1f} kHz），最高频段仍保留 {top_band:.1f} dB 能量，"
            "未观察到 8/11/12/16 kHz 处典型的声码器式硬截断。这弱反证了「低采样率声码器直接上采样」这一常见 AI 痕迹，但不能排除高采样率生成器或后期加噪。"
        )
    else:
        score = 34.0
        level = "neutral"
        headline = "高频能量偏弱，但无明确断崖"
        summary = (
            f"高频段能量为 {top_band:.1f} dB，整体偏暗或带限，但没有形成规则边界上的陡峭断崖；"
            "可能来自录音设备、降噪、有损编码或较温和的低通，不能据此单独判断。"
        )
    rationale = (
        "若合成器在 16–32 kHz 生成后再上采样，频谱会在内部奈奎斯特频率处形成几十 dB 的阶跃；"
        "现代 44.1/48 kHz 端到端生成器则能填满高频，因此「没有断崖」只降低某类痕迹的可能性，并不等于真人。"
    )
    caveats = "受采样率、编码、麦克风频响与后期处理影响很大；只作为辅助旁证。"
    return {
        "id": "spectral_ceiling", "name": "频谱天花板", "icon": "spectrum",
        "applicable": True, "ai_score": score, "level": level,
        "headline": headline, "summary": summary, "metrics": metrics,
        "rationale": rationale, "caveats": caveats, "cutoff_khz": None,
        "band_scan": band_scan,
    }


def analyze_harmonic_texture(audio16k: np.ndarray, f0data: dict[str, Any], noise_floor_db: float,
                             content_type: str) -> dict[str, Any]:
    import librosa

    hop = f0data["hop"]
    active = f0data["active"]
    voiced = f0data["voiced"]
    hnr = f0data["hnr"]
    try:
        sf = librosa.feature.spectral_flatness(y=audio16k.astype(np.float32), n_fft=1024, hop_length=hop, power=2.0)[0]
        cent = librosa.feature.spectral_centroid(y=audio16k.astype(np.float32), sr=16000, n_fft=1024, hop_length=hop)[0]
        rms = librosa.feature.rms(y=audio16k.astype(np.float32), frame_length=1024, hop_length=hop, center=True)[0]
    except Exception:
        sf = np.array([0.1], dtype=np.float32)
        cent = np.array([1500.0], dtype=np.float32)
        rms = np.array([0.05], dtype=np.float32)
    n = min(len(sf), len(active))
    if n == 0:
        n = 1
    sf_a = sf[:n][active[:n]] if np.any(active[:n]) else sf[:n]
    flat_med = float(np.median(sf_a)) if len(sf_a) else 0.1
    hnr_vals = hnr[voiced]
    hnr_vals = hnr_vals[np.isfinite(hnr_vals)]
    if len(hnr_vals) < 8:
        return {
            "id": "harmonic_texture", "name": "谐波与声源纹理", "icon": "wave",
            "applicable": False, "ai_score": None, "level": "na",
            "headline": "有效浊音段不足，无法评估谐波纹理",
            "summary": "音频中可稳定追踪的浊音帧太少（可能主要是静音、噪声、清辅音或强伴奏），无法可靠计算谐波噪声比与谱平坦度。",
            "metrics": [{"label": "浊音帧数", "value": str(len(hnr_vals)), "hint": "需要至少 8 个稳定浊音帧"}],
            "rationale": "自然嗓音的周期声门脉冲与声道湍流/环境噪声叠加，使谐波峰之间保留一定噪声；过度干净的谐波梳和极低谱平坦度常见于声码器重建。",
            "caveats": "专业录音棚、近讲麦克风、强降噪和歌声都会提高谐波纯度。",
        }
    hnr_med = float(np.median(hnr_vals))
    hnr_iqr = float(np.percentile(hnr_vals, 75) - np.percentile(hnr_vals, 25))
    hnr_std = float(np.std(hnr_vals))
    clean_pts = int(noise_floor_db < -62) + int(flat_med < 0.035) + int(hnr_med > 16.0) + int(hnr_std < 3.0)
    score = 27.0 + 9.0 * clean_pts
    if noise_floor_db < -78 and flat_med < 0.022 and hnr_med > 18:
        score = max(score, 71.0)
    if content_type == "song":
        # 歌声的持续发声与 Demucs 分离伪影会系统性改变 HNR/底噪；向中性 50 收缩而非减分（减分会错误地变成偏真实证据）
        score = 50.0 + (score - 50.0) * 0.3
    score = float(np.clip(score, 18, 74))
    level = "ai" if score >= 55 else ("real" if score <= 38 else "neutral")

    metrics = [
        {"label": "HNR 中位数", "value": f"{hnr_med:.1f} dB", "hint": "谐波噪声比：越高表示周期谐波相对于噪声越纯净"},
        {"label": "HNR 离散度", "value": f"{hnr_std:.1f} dB", "hint": "浊音帧间 HNR 的标准差；自然嗓音随发音变化更大"},
        {"label": "谱平坦度", "value": f"{flat_med:.4f}", "hint": "0=纯音调，1=白噪声；声码器常异常偏低"},
        {"label": "底噪中位水平", "value": f"{noise_floor_db:.1f} dBFS", "hint": "非活动帧 10% 分位；数字静音常见于合成导出"},
        {"label": "浊音帧占比", "value": f"{voiced.mean()*100:.1f}%", "hint": "活跃帧中可稳定追踪基频的比例"},
    ]
    if score >= 55:
        headline = "谐波异常纯净，声源纹理偏“过度规整”"
        summary = (
            f"活跃段 HNR 中位数 {hnr_med:.1f} dB、离散度仅 {hnr_std:.1f} dB，谱平坦度 {flat_med:.4f}，底噪约 {noise_floor_db:.1f} dBFS。"
            f"这种「非常干净、帧间几乎不波动」的谐波梳与数字静音底噪，和声码器重建语音的统计特征相符。"
        )
    elif score <= 38:
        headline = "谐波—噪声结构自然，底噪与波动更像实录"
        summary = (
            f"HNR 中位数 {hnr_med:.1f} dB、帧间离散度 {hnr_std:.1f} dB，谱平坦度 {flat_med:.4f}，底噪约 {noise_floor_db:.1f} dBFS。"
            "谐波纯度与噪声底在自然录音的常见范围内，没有明显「过度干净」的声码器纹理。"
        )
    else:
        headline = "谐波纹理接近中性，未见极端异常"
        summary = (
            f"HNR 中位数 {hnr_med:.1f} dB（离散度 {hnr_std:.1f} dB）、谱平坦度 {flat_med:.4f}、底噪 {noise_floor_db:.1f} dBFS。"
            "这些数值处于自然录音与高保真合成的重叠区，单凭谐波统计不足以区分。"
        )
    if content_type == "song":
        summary += " 歌声的持续发声本就会提高 HNR，因此该项已自动降权。"
    rationale = (
        "声码器逐帧从声学特征重建波形：周期分量由谐波源建模，非周期分量由噪声激励建模，"
        "容易产生谐波峰过分规则、峰间噪声被压低、帧间 HNR 波动变小以及数字静音底噪；真实嗓音受声门抖动、气流湍流、口腔摩擦与房间噪声影响，谐波—噪声比例会持续起伏。"
    )
    caveats = "录音棚近讲、强降噪、高保真专业演唱和部分端到端高采样率生成器都会让该项失灵，故仅作弱旁证。"
    return {
        "id": "harmonic_texture", "name": "谐波与声源纹理", "icon": "wave",
        "applicable": True, "ai_score": round(score, 1), "level": level,
        "headline": headline, "summary": summary, "metrics": metrics,
        "rationale": rationale, "caveats": caveats,
    }


def analyze_prosody(f0data: dict[str, Any], noise_floor_db: float, content_type: str) -> dict[str, Any]:
    f0 = f0data["f0"]
    voiced = f0data["voiced"]
    rms_db = f0data["rms_db"]
    idx = np.where(voiced)[0]
    if len(idx) < 15:
        return {
            "id": "micro_prosody", "name": "微韵律与基频稳定性", "icon": "prosody",
            "applicable": False, "ai_score": None, "level": "na",
            "headline": "浊音段不足，无法评估微韵律",
            "summary": "可追踪的基频帧少于 15 个，无法估计 jitter、shimmer 与语调跨度。",
            "metrics": [{"label": "浊音帧数", "value": str(len(idx)), "hint": "至少需要 15 个连续/可用的浊音帧"}],
            "rationale": "真人发声的基频与幅度存在连续的微扰（jitter / shimmer）和语调起伏；克隆/合成语音常出现过度平滑或过度规则。",
            "caveats": "短音频、耳语、噪声与歌唱颤音都会影响估计。",
        }
    f0v = f0[idx]
    semis = 12.0 * np.log2(f0v / np.median(f0v) + 1e-9)
    # 仅在「相邻且基频连贯」的浊音帧上计算变化率：剔除 >1.5 半音的起音/清浊切换或倍频误判。
    # 注意：这是 10 ms 帧间变化率（包含协同发音与声调滑动），不是逐周期 ANSI jitter/shimmer 测量。
    adj = np.where(np.diff(idx) == 1)[0]
    if len(adj) >= 3:
        d_semi = np.abs(np.diff(semis))
        keep = d_semi[adj] < 1.5
        if keep.sum() >= 3:
            a = adj[keep]
            jitter = float(np.mean(np.abs(f0v[a + 1] - f0v[a]) / (f0v[a] + 1e-9)) * 100.0)
            r_adj = rms_db[idx[a + 1]] - rms_db[idx[a]]
            shimmer = float(np.mean(np.abs(10 ** (r_adj / 20.0) - 1.0)) * 100.0)
        else:
            jitter, shimmer = 0.0, 0.0
    else:
        jitter, shimmer = 0.0, 0.0
    f0_range = float(np.percentile(semis, 90) - np.percentile(semis, 10))
    f0_std = float(np.std(semis))
    median_f0 = float(np.median(f0v))
    # 连续 voiced 段数量与长度
    breaks = np.where(np.diff(idx) > 1)[0]
    n_runs = len(breaks) + 1
    voiced_ratio = float(voiced.mean())

    # 科学校准：只有同时出现「过窄动态 + 极低微扰」才作为弱 AI 线索；
    # 若语调动态宽广且微扰正常，只作为温和的反向（偏真实）线索；其余一律中性 50。
    # 这样可避免把表现力较强的 TTS（如神经 TTS 的宽语调）误判为「自然真人」。
    smooth_pts = int(f0_std < 2.4) + int(f0_range < 6.0) + int(jitter < 1.1) + int(shimmer < 8.0) + int(noise_floor_db < -65)
    if f0_std < 3.2 and f0_range < 7.5 and smooth_pts >= 3:
        score = 54.0 + 4.0 * (smooth_pts - 3)  # 54–62：过平滑的弱 AI 线索
    elif f0_std >= 6.5 and f0_range >= 11.0 and jitter >= 1.4:
        # 宽广语调 + 正常微扰 → 偏真实（最多只压到 36）
        score = 36.0
    else:
        score = 50.0
    if content_type == "song":
        score = 50.0 + (score - 50.0) * 0.4  # 歌唱颤音会系统性抬高 jitter/shimmer，自动降权至中性附近
    score = float(np.clip(score, 30, 66))
    level = "ai" if score >= 55 else ("real" if score <= 38 else "neutral")

    metrics = [
        {"label": "基频中位数", "value": f"{median_f0:.0f} Hz", "hint": "以 40 ms 自相关帧估计"},
        {"label": "语调跨度（P10–P90）", "value": f"{f0_range:.1f} 半音", "hint": "去除说话人绝对音高后的相对起伏"},
        {"label": "基频标准差", "value": f"{f0_std:.2f} 半音", "hint": "语调动态范围的离散度"},
        {"label": "帧间基频变化（jitter 代理）", "value": f"{jitter:.2f}%", "hint": "仅统计相邻且变化 <1.5 半音的浊音帧；含声调滑动，不能与逐周期 jitter 直接对比"},
        {"label": "帧间幅度变化（shimmer 代理）", "value": f"{shimmer:.2f}%", "hint": "相邻浊音帧 10 ms 能量变化，含辅音-元音过渡，仅作描述性指标"},
        {"label": "浊音段数量", "value": f"{n_runs} 段", "hint": "被清音/静音切分的连续浊音段"},
    ]
    if score >= 55:
        headline = "韵律动态过窄、微扰偏低（弱 AI 线索）"
        summary = (
            f"基频中位数 {median_f0:.0f} Hz，P10–P90 语调跨度仅 {f0_range:.1f} 半音（标准差 {f0_std:.2f} 半音），"
            f"帧间基频变化 {jitter:.2f}%、帧间幅度变化 {shimmer:.2f}%，底噪 {noise_floor_db:.1f} dBFS。"
            "语调动态偏窄且微扰偏低，符合部分逐帧回归/扩散声码器“平滑但缺人气”的特征，但该证据较弱，需结合神经模型判断。"
        )
    elif score <= 38:
        headline = "语调动态宽广，韵律更接近自然说话"
        summary = (
            f"语调跨度 {f0_range:.1f} 半音、基频标准差 {f0_std:.2f} 半音，帧间基频变化 {jitter:.2f}%、幅度变化 {shimmer:.2f}%，"
            "动态范围与局部变化保留较好，未观察到被平滑器抹平的迹象；但高表现力神经 TTS 也能复现该特征，只能作为弱反向线索。"
        )
    else:
        headline = "韵律动态处于重叠区，单凭韵律无法区分"
        summary = (
            f"语调跨度 {f0_range:.1f} 半音、基频标准差 {f0_std:.2f} 半音，帧间基频变化 {jitter:.2f}%、帧间幅度变化 {shimmer:.2f}%。"
            "当前神经 TTS 已具备较自然的语调起伏，韵律统计在合成语音与真人之间存在大量重叠，因此本项保持中性、不加减分。"
        )
    if content_type == "song":
        summary += " 歌唱的持续音、颤音与倚音会系统改变帧间变化率，该项已自动降权。"
    rationale = (
        "真人发声的基频由声带振动、气流与神经控制共同调制，天然带有细微抖动与宽广的语调动态；"
        "一些早期或平稳型 TTS 容易在长时基频统计上显得过窄、过平滑，所以「语调跨度 + 基频标准差 + 帧间变化率」"
        "组合可作为弱旁证。但现代扩散/流匹配 TTS 已能高度还原韵律，故该维度只在多项指标同时极端时给分，其余情况保持中性。"
    )
    caveats = "10 ms 帧间 jitter/shimmer 代理包含声调滑动与辅音过渡，数值高于临床逐周期测量；专业播音、歌唱颤音、噪声与低采样率都会影响，仅作指示性旁证。"
    return {
        "id": "micro_prosody", "name": "微韵律与基频稳定性", "icon": "prosody",
        "applicable": True, "ai_score": round(score, 1), "level": level,
        "headline": headline, "summary": summary, "metrics": metrics,
        "rationale": rationale, "caveats": caveats,
    }


def analyze_splice_phase(audio: np.ndarray, content_type: str, stem_used: bool = False) -> dict[str, Any]:
    """检测瞬态点击、底噪跳变等剪辑/拼接痕迹；同时给出相位一致性描述指标。"""
    import librosa

    sr = 16000
    n_fft, hop = 512, 80  # 5 ms
    try:
        S = librosa.stft(audio.astype(np.float32), n_fft=n_fft, hop_length=hop, window="hann", center=True)
        mag = np.abs(S)
        phase = np.angle(S)
    except Exception as e:  # noqa: BLE001
        return {
            "id": "splice_phase", "name": "瞬态、接缝与相位", "icon": "splice", "applicable": False,
            "ai_score": None, "level": "na", "headline": "时频分析失败", "summary": str(e),
            "metrics": [], "rationale": "", "caveats": "",
        }
    n_frames = mag.shape[1]
    times = np.arange(n_frames) * hop / sr
    # 高频带（>5.5 kHz）能量
    freqs = np.arange(mag.shape[0]) * sr / n_fft
    hi = freqs >= 5500
    hi_energy = np.sum(mag[hi] ** 2, axis=0) + 1e-12
    hi_db = 10 * np.log10(hi_energy)
    # 局部中值（±60 ms）
    from scipy.ndimage import median_filter, uniform_filter1d

    k = 25
    hi_med = median_filter(hi_db, size=2 * k + 1, mode="nearest")
    anomaly = hi_db - hi_med
    flux = np.sqrt(np.mean(np.maximum(0.0, np.diff(mag, axis=1)) ** 2, axis=0) + 1e-12)
    flux = np.concatenate([[0.0], flux])
    flux_thr = float(np.percentile(flux, 99.0)) if len(flux) > 10 else 0.0
    click_thr = 15.0 if not (content_type == "song" and not stem_used) else 21.0
    cand = np.where((anomaly > click_thr) & (hi_db > -46.0) & (flux > max(flux_thr, 1e-4)))[0]
    click_times: list[float] = []
    for i in cand:
        t = float(times[i])
        if 0.15 < t < len(audio) / sr - 0.15 and (not click_times or t - click_times[-1] > 0.12):
            click_times.append(round(t, 2))
    click_times = click_times[:12]

    # 底噪/背景跳变：250 ms 窗 10% 分位的 RMS 台阶
    # 关键约束：两侧都必须存在「可测量的真实底噪」（不是数字静音/停顿），跳变需持续 ≥160 ms 且两侧稳定。
    frame_db = frame_rms_db(audio, frame=400, hop=160)
    t_rms = np.arange(len(frame_db)) * 160 / sr
    win_fr = 25  # 250 ms (hop 10ms)
    hop_fr = 10
    floors, floor_t, levels = [], [], []
    for s in range(0, max(1, len(frame_db) - win_fr), hop_fr):
        seg = frame_db[s:s + win_fr]
        if len(seg) < win_fr:
            break
        floors.append(float(np.percentile(seg, 10)))
        levels.append(float(np.percentile(seg, 85)))
        floor_t.append(float(t_rms[s + win_fr // 2]))
    seam_times: list[float] = []
    seam_jumps: list[float] = []
    if len(floors) >= 16:
        floors_a = np.asarray(floors, dtype=np.float64)
        levels_a = np.asarray(levels, dtype=np.float64)
        ft_a = np.asarray(floor_t, dtype=np.float64)
        step = 4  # 相邻窗中心相隔 40 ms，比较间隔约 0.2 s
        min_sep = 0.8
        jump_thr = 9.0 if not (content_type == "song" and not stem_used) else 13.0
        for i in range(3, len(floors_a) - step - 3):
            fa, fb = float(floors_a[i]), float(floors_a[i + step])
            # 两侧底噪都必须落在可测量的真实底噪区间，排除停顿/数字静音造成的假台阶
            if not (-82.0 <= fa <= -34.0 and -82.0 <= fb <= -34.0):
                continue
            # 两侧窗口都必须有正常语音/音乐能量，且声级接近（同一段内容里的底噪切换）
            if levels_a[i] < -42.0 or levels_a[i + step] < -42.0:
                continue
            if abs(float(levels_a[i]) - float(levels_a[i + step])) > 12.0:
                continue
            jump = abs(fb - fa)
            if jump < jump_thr:
                continue
            # 台阶需要持续：跳变前后各约 160 ms 的底噪中位数差仍显著，且各自稳定
            pre = float(np.median(floors_a[i - 3:i + 1]))
            post = float(np.median(floors_a[i + step:i + step + 4]))
            if abs(post - pre) < jump_thr * 0.8:
                continue
            if float(np.std(floors_a[i - 3:i + 1])) > 3.5 or float(np.std(floors_a[i + step:i + step + 4])) > 3.5:
                continue
            t = float(ft_a[i + step])
            if 0.5 < t < len(audio) / sr - 0.5 and (not seam_times or t - seam_times[-1] > min_sep):
                seam_times.append(round(t, 2))
                seam_jumps.append(round(abs(post - pre), 1))
    seam_times = seam_times[:4]
    seam_jumps = seam_jumps[:4]

    # 相位一致性（描述性）：高能时频点相邻帧相位增量的圆统计集中度
    phase_inc = np.angle(S[:, 1:] * np.conj(S[:, :-1]))
    m = mag[:, 1:]
    thresh = np.percentile(m, 92, axis=0, keepdims=True) if m.size else 0
    top = m >= thresh
    if np.any(top):
        vals = phase_inc[top]
        concentration = float(np.abs(np.mean(np.exp(1j * vals))))
    else:
        concentration = 0.0
    phase_incoherence = round((1.0 - concentration) * 100.0, 1)

    # 只有「宽带瞬态点击」与「持续底噪台阶」在 ±150 ms 内同时出现，才认定为硬接缝事件。
    # 单独出现的瞬态多为爆破音/齿音/呼吸，单独的底噪起伏多来自停顿或房间声变化，均不计分。
    splice_events: list[float] = []
    splice_jumps: list[float] = []
    for st, sj in zip(seam_times, seam_jumps):
        near = [ct for ct in click_times if abs(ct - st) <= 0.15]
        if near and (not splice_events or min(abs(c - ct) for ct in near) >= 0.5):
            if not splice_events or st - splice_events[-1] > 0.5:
                splice_events.append(round(st, 2))
                splice_jumps.append(sj)
    n_pairs = len(splice_events)
    # 「未发现接缝」不能算真实证据；只有 ≥2 处「点击+底噪台阶」共定位事件才作为弱 AI 线索
    if content_type == "song" and not stem_used:
        score = 50.0
    elif n_pairs == 0:
        score = 50.0
    elif n_pairs == 1:
        score = 54.0
    else:
        score = float(np.clip(56 + 4 * (n_pairs - 2), 56, 66))
    level = "ai" if score >= 55 else "neutral"
    n_clicks, n_seams = len(click_times), len(seam_times)
    if n_pairs == 0:
        headline = "未发现共定位的硬接缝（瞬态与底噪台阶仅作描述）"
        extra = []
        if n_clicks:
            extra.append(f"{n_clicks} 处孤立高频瞬态（多为爆破音/齿音/呼吸）")
        if n_seams:
            extra.append(f"{n_seams} 处孤立底噪起伏（停顿或房间声变化）")
        summary = (
            "硬拼接的可靠特征是「5 ms 级宽带点击」与「持续 ≥160 ms 的底噪台阶」在同一位置同时出现；"
            "本片未发现这样的共定位事件"
            + (f"（已忽略：{'；'.join(extra)}）" if extra else "")
            + "。这只说明「未留下粗剪痕迹」，不能作为真实录音的证据——渐变过渡、全局生成或后期重混都不会留下接缝。"
        )
    else:
        summary = (
            "时频扫描发现 " + f"{n_pairs} 处「瞬态点击 + 底噪台阶」共定位事件（"
            + "、".join(f"{t:.2f}s / {j:.0f} dB" for t, j in zip(splice_events[:5], splice_jumps[:5])) +
            "）。这些位置强烈提示局部硬剪接、分段替换或后期插入，应结合时间轴上局部窗口 AI 概率骤升重点回放核查。"
        )
        headline = f"检测到 {n_pairs} 处点击与底噪台阶共定位的疑似硬接缝"
        if content_type == "song" and not stem_used:
            summary += " 当前是未分离的歌曲混音，鼓点/打击乐也会触发瞬态，本项保持中性、不计分。"
    if n_pairs >= 2:
        rationale = (
            "真实连续录音的底噪与房间脉冲响应在短时间内保持平稳，波形一阶/二阶差分连续；"
            "硬剪切、拼接或局部替换会在接缝处同时产生 5 ms 级宽带点击（>5.5 kHz 能量尖峰）与 10 dB 以上的持续底噪台阶。"
            "只有两类痕迹在 ±150 ms 内共定位时才计分，因此要求至少 2 处共定位事件才升为弱 AI 线索。"
            "相位方面，我们统计高能时频点相邻帧相位增量的圆集中度作为描述量；它受编解码与混响影响较大，因此不进入分数，只用于辅助观察相位连续性。"
        )
    else:
        rationale = (
            "通过 5 ms 分辨率 STFT 检查 >5.5 kHz 的孤立瞬态能量，并用 250 ms 窗 10% 分位 RMS 检查背景底噪是否发生持续台阶式跳变；"
            "只有两类痕迹在同一位置（±150 ms）共定位时才计为硬接缝事件。爆破音、齿音、呼吸和停顿会造成孤立瞬态或底噪起伏，"
            "因此单独出现的痕迹只做描述、不计分。相位一致性只作为描述指标展示，不单独作为判据。"
        )
    metrics = [
        {"label": "孤立瞬态点击", "value": f"{n_clicks} 处", "hint": "高频能量较邻域中值突增 >15 dB 且谱通量同步尖峰；单独出现不计分"},
        {"label": "底噪台阶/接缝", "value": f"{n_seams} 处", "hint": "前后 250 ms 背景底噪（10% 分位）持续跳变超过阈值；单独出现不计分"},
        {"label": "共定位硬接缝事件", "value": f"{n_pairs} 处", "hint": "点击与底噪台阶在 ±150 ms 内同时出现，才计为剪辑证据"},
        {"label": "相位不一致度", "value": f"{phase_incoherence:.1f}%", "hint": "高能时频点相位增量圆集中度的补数；仅描述，不计分"},
    ]
    if click_times:
        metrics.append({"label": "瞬态位置（描述）", "value": "、".join(f"{t:.2f}s" for t in click_times[:6]), "hint": "按时间排序，可能为爆破音/齿音"})
    if seam_times:
        metrics.append({"label": "底噪起伏位置（描述）", "value": "、".join(f"{t:.2f}s" for t in seam_times[:6]), "hint": "底噪台阶时间点，可能来自停顿或房间声变化"})
    if splice_events:
        metrics.append({"label": "共定位事件位置", "value": "、".join(f"{t:.2f}s" for t in splice_events[:6]), "hint": "同时出现瞬态点击与底噪台阶的位置"})
    return {
        "id": "splice_phase", "name": "瞬态、接缝与相位", "icon": "splice",
        "applicable": True, "ai_score": round(score, 1), "level": level,
        "headline": headline, "summary": summary, "metrics": metrics,
        "rationale": rationale,
        "caveats": "语音爆破音、呼吸声、鼓点与房间反射也会产生瞬态；底噪台阶可能来自自动增益/降噪切换；无接缝只说明没有粗剪辑，不代表一定真实。",
        "events": {"clicks": click_times, "seams": seam_times, "splices": splice_events},
    }


def _keyword_pattern(keyword: str) -> re.Pattern[str]:
    """ASCII 关键词按整词边界匹配，避免 description→descript、audio→udio 之类子串误报。"""
    return re.compile(r"(?<![a-z0-9])" + re.escape(keyword.lower()) + r"(?![a-z0-9])")


def _match_ai_keywords(text: str, keywords: list[str] | None = None) -> list[str]:
    return sorted({kw for kw in (keywords or AI_TOOL_KEYWORDS) if _keyword_pattern(kw).search(text)})


def analyze_provenance(info: dict[str, Any], content_type: str) -> dict[str, Any]:
    tags = info.get("tags") or {}
    # 只匹配标签「值」和文件名，不匹配标签字段名本身：
    # 旧实现把 key=value 拼成文本，导致 WeChat 视频的 description 字段命中 descript、
    # Core Media Audio 的 audio 值命中 udio，把正常文件误报成 AI 工具产出。
    tag_values_text = " | ".join(str(v) for v in tags.values()).lower()
    filename = (info.get("filename") or "").lower()
    text = tag_values_text + " | " + filename
    ai_hits = _match_ai_keywords(text)
    transcode_hits = sorted({k for k in TRANSCODE_KEYWORDS if k in text})
    capture_hits = sorted({k for k in CAPTURE_KEYWORDS if k in text})
    ai_hit_contexts: list[str] = []
    for kw in ai_hits:
        pat = _keyword_pattern(kw)
        for k, v in tags.items():
            if pat.search(str(v).lower()):
                ai_hit_contexts.append(f"{k}={str(v)[:70]}")
        if pat.search(filename):
            ai_hit_contexts.append(f"文件名={info.get('filename', '')}")
    ai_hit_contexts = list(dict.fromkeys(ai_hit_contexts))
    stereo_note = info.get("stereo_identical")
    metrics = [
        {"label": "容器 / 编码", "value": f"{(info.get('format_name') or '未知').split(',')[0]} / {(info.get('audio_codec') or '未知').upper()}", "hint": "由 FFmpeg 解析"},
        {"label": "采样率 / 声道", "value": f"{info.get('sample_rate') or '?'} Hz / {info.get('channels') or '?'} ch", "hint": "容器音轨参数"},
        {"label": "码率", "value": f"{(info.get('audio_bitrate') or info.get('bit_rate') or '?')} kb/s", "hint": "容器/音轨标称码率"},
        {"label": "时长 / 大小", "value": f"{info.get('duration', 0):.2f} s / {(info.get('size_bytes', 0)/1048576):.2f} MB", "hint": "分析文件"},
    ]
    tag_preview = []
    for k, v in tags.items():
        if k in {"encoder", "software", "title", "artist", "album", "comment", "major_brand",
                 "compatible_brands", "creation_time", "handler_name", "copyright", "device", "model"}:
            sv = str(v)[:80]
            tag_preview.append({"key": k, "value": sv})
    metrics.append({"label": "标签字段", "value": f"{len(tag_preview)} 项" if tag_preview else "无", "hint": "容器/ID3/MP4 元数据"})
    if stereo_note:
        metrics.append({"label": "立体声检查", "value": "左右声道近乎相同", "hint": f"相关系数 {info.get('stereo_correlation')}；常见于单声道复制或合成导出"})
    if info.get("is_video"):
        metrics.append({"label": "视频轨", "value": f"{info.get('video_codec') or '?'} {info.get('width') or '?'}×{info.get('height') or '?'}", "hint": "已仅提取音轨分析，未做口型视觉鉴定"})
        metrics.append({"label": "文件类型", "value": "视频容器", "hint": "报告中结论仅针对其音轨"})

    hit_metrics: list[dict[str, Any]] = []
    if ai_hits:
        hit_metrics.append({"label": "命中关键词", "value": ", ".join(ai_hits),
                            "hint": "对标签值与文件名做 ASCII 整词匹配，不匹配标签字段名"})
        if ai_hit_contexts:
            hit_metrics.append({"label": "命中位置", "value": "；".join(ai_hit_contexts[:4])[:160],
                                "hint": "实际出现 AI 工具字样的标签值或文件名片段"})
    if ai_hits:
        score, level = 72.0, "ai"
        headline = "元数据中出现 AI 生成/克隆工具线索"
        summary = f"容器或文件名中出现关键词：{', '.join(ai_hits)}。这是指向 AI 管线的直接来源线索，但元数据可被写入、改写或清除，仍需结合声学与模型证据。"
    elif transcode_hits and capture_hits:
        score, level = 42.0, "neutral"
        headline = "检测到转码工具与采集设备混合标签"
        summary = f"标签同时出现转码（{', '.join(transcode_hits[:3])}）与采集/编码器线索（{', '.join(capture_hits[:3])}），常见于手机拍摄后剪辑导出，来源线索中性。"
    elif transcode_hits:
        score, level = 47.0, "neutral"
        headline = "检测到 FFmpeg/封装转码标签"
        summary = f"标签含 {', '.join(transcode_hits[:3])}，说明文件经过封装或转码导出。FFmpeg 被大量正常软件与平台使用，既可能出现在人工剪辑，也可能出现在 AI 管线，不能单独作为判据。"
    elif capture_hits:
        score, level = 28.0, "real"
        headline = "标签含采集/平台编码线索，未见 AI 工具字样"
        summary = f"标签出现 {', '.join(capture_hits[:4])} 等采集或平台编码线索，未见生成式 AI 工具名。元数据可被伪造，这只是弱反向线索。"
    elif stereo_note:
        score, level = 42.0, "neutral"
        headline = "无生成工具标签；左右声道近乎完全一致"
        summary = "未发现可读的生成工具标签；左右声道高度相同，说明是单声道源复制成双声道（合成导出与单麦录音都可能如此），来源信息不足。"
    else:
        score, level = None, "na"
        headline = "未发现可用的来源元数据线索"
        summary = "文件没有可读的生成工具标签或来源字段；元数据缺失既可能是普通导出，也可能是刻意清除，不能据此判断真伪。"
    rationale = (
        "容器标签（encoder/software/comment/creation_time 等）和文件名有时直接记录生成或剪辑工具；"
        "但标签极易被重封装、平台转码或人为改写，因此只在命中明确 AI 工具名时作为较强的「来源旁证」，其余情况保持中性。"
    )
    caveats = "本条只检查可读标签，不解析 C2PA/JUMBF 内容凭证，也不检查隐写或数字水印；元数据缺失不代表真实。"
    return {
        "id": "provenance", "name": "元数据与来源", "icon": "meta",
        "applicable": True, "ai_score": score, "level": level,
        "headline": headline, "summary": summary, "metrics": metrics + hit_metrics,
        "rationale": rationale, "caveats": caveats,
        "tags_preview": tag_preview[:10],
    }


def analyze_quality(info: dict[str, Any], audio16k: np.ndarray, rms_db: np.ndarray, duration: float, trimmed: bool) -> dict[str, Any]:
    active = active_mask_from_rms(rms_db)
    active_ratio = float(active.mean()) if len(active) else 0.0
    peak = float(np.max(np.abs(audio16k))) if len(audio16k) else 0.0
    rms = _rms(audio16k)
    rms_dbfs = float(20 * np.log10(rms + 1e-9))
    clip_frac = float(np.mean(np.abs(audio16k) > 0.999))
    p95 = float(np.percentile(rms_db, 95)) if len(rms_db) else -90.0
    p10 = float(np.percentile(rms_db, 10)) if len(rms_db) else -90.0
    snr_est = float(np.clip(p95 - p10, 0, 60))
    noise_floor_db = p10
    codec = (info.get("audio_codec") or "").lower()
    lossy = codec in {"mp3", "aac", "opus", "vorbis", "wma", "ac3", "eac3"}
    issues: list[str] = []
    reliability = 100.0
    if duration < 2.0:
        reliability -= 38
        issues.append("有效时长不足 2 秒，统计稳定性差")
    elif duration < 4.0:
        reliability -= 16
        issues.append("时长不足 4 秒，只覆盖约一个模型窗口")
    if active_ratio < 0.12:
        reliability -= 28
        issues.append("有效发声占比很低（大量静音/噪声）")
    elif active_ratio < 0.30:
        reliability -= 10
        issues.append("有效发声占比较低")
    if snr_est < 12:
        reliability -= 20
        issues.append(f"动态范围/信噪估计偏低（约 {snr_est:.0f} dB），噪声可能掩盖伪造痕迹")
    if clip_frac > 0.005:
        reliability -= 12
        issues.append("存在削波失真")
    if lossy:
        reliability -= 6
        issues.append(f"有损编码（{codec.upper()}）会削弱高频与相位线索")
    if info.get("is_video"):
        reliability -= 3
    if trimmed:
        reliability -= 8
        _lim = "10 分钟" if MAX_DURATION <= 600 else ("30 分钟" if MAX_DURATION >= 1800 else f"{MAX_DURATION / 60:.0f} 分钟")
        issues.append(f"文件超过 {_lim}，仅分析了前 {_lim}")
    reliability = float(np.clip(reliability, 15, 98))
    return {
        "duration": round(duration, 3),
        "active_ratio": round(active_ratio, 3),
        "peak": round(peak, 4),
        "rms_dbfs": round(rms_dbfs, 2),
        "peak_dbfs": round(float(20 * np.log10(peak + 1e-9)), 2),
        "clipping_fraction": round(clip_frac, 5),
        "snr_estimate_db": round(snr_est, 1),
        "noise_floor_db": round(noise_floor_db, 1),
        "lossy_codec": lossy,
        "reliability": round(reliability, 1),
        "issues": issues,
    }


def analyze_acoustic_forensics(
    audio16k: np.ndarray,
    fullband: np.ndarray,
    fullband_sr: int,
    info: dict[str, Any],
    content_type: str,
    stem_used: bool = False,
) -> dict[str, Any]:
    """执行除说话人一致性之外的声学取证，返回维度列表与公共统计。"""
    rms_db = frame_rms_db(audio16k, frame=400, hop=160)
    active = active_mask_from_rms(rms_db)
    p10 = float(np.percentile(rms_db, 10)) if len(rms_db) else -90.0
    noise_floor_db = p10
    quality = analyze_quality(info, audio16k, rms_db, len(audio16k) / 16000.0, bool(info.get("trimmed")))
    f0data = estimate_f0_hnr(audio16k)
    dims = [
        analyze_spectral_ceiling(fullband, fullband_sr, info, content_type),
        analyze_harmonic_texture(audio16k, f0data, noise_floor_db, content_type),
        analyze_prosody(f0data, noise_floor_db, content_type),
        analyze_splice_phase(audio16k, content_type, stem_used=stem_used),
        analyze_provenance(info, content_type),
    ]
    return {"dimensions": dims, "quality": quality, "noise_floor_db": noise_floor_db}