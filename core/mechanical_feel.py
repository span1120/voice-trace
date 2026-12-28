"""廉价 AI 假唱的声学机械感旁证（音频，旁证不改综合概率，v1.28）。

回应的现象：不少廉价 AI 假唱 / 歌声合成 / 实时声码器，人声机械感很重，
普通听众也能听出「电子味」「金属味」「机器人味」。本模块把这种直觉拆成
三条可解释的声学线索，而不是只给主观结论：

1) 声码器式谐波纹理（40%）：2–7 kHz 高频段的谐波周期性（HF-HNR）异常高、
   同时 2–7 kHz 谱平坦度异常低——声音过于「纯」「干净」，缺少真人气声、
   摩擦噪声、声门不规则性与高频微扰，像声码器/纯谐波合成器直接拼出的音。
2) 音高/颤音机械规整（34%）：颤音在几乎所有可测长音上持续出现，且近乎
   单一频率、单一深度的正弦 LFO（拟合纯度异常高）；或者平直长音去除线性
   趋势后的音高微扰异常小（几音分以内）。真人颤音会有速率、深度、相位和
   周期性的自然漂移，平直音也会有声门下压与肌肉控制带来的微扰。
3) 力度/包络机械规整（26%）：持续发声段的 100 ms 级能量包络在 0.3 s 高
   通后仍「死平」，缺少真人呼吸、声带振动与共鸣带来的 1–3 Hz 微起伏。

三项都只作可解释旁证：不改变 AV 五分量、声画置信度、综合 AI 概率与同曲
五维评分；高级神经声码器可以加入气声、颤音漂移与力度微动态来伪装，真人
录音也可能因强降噪、压缩/限制器、修音、后期或分离人声而显得过于规整。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import numpy as np

log = logging.getLogger("voicetrace.mechanical_feel")

MECHANICAL_FEEL_VERSION = 1

# 公开阈值（供文档/测试/校准引用）；改动必须同步 tests/test_mechanical_feel.py 与文档。
MECHANICAL_FEEL_THRESHOLDS: dict[str, float] = {
    # 三分量权重（不可用分量按剩余权重归一，部分可用时置信度收缩）
    "vocoder_texture_weight": 0.40,
    "pitch_vibrato_weight": 0.34,
    "envelope_weight": 0.26,
    # 范围与帧参数（10 ms 帧）
    "max_analyze_s": 60.0,
    "min_audio_s": 3.0,
    "frame_hop_s": 0.01,
    "min_voiced_s": 2.0,
    "min_voiced_frames": 30,
    # 高频谐波纹理
    "hnr_band_low_hz": 2000.0,
    "hnr_band_high_hz": 7000.0,
    "hnr_frame_len": 512,
    "hf_flat_low_hz": 2000.0,
    "hf_flat_high_hz": 7000.0,
    # 高频 HNR 中位数：实测 28 段真人分离人声 -12–+4 dB，合成声码器 9–11 dB
    "hf_hnr_start_db": 4.5,
    "hf_hnr_full_db": 9.5,
    # 高频谱平坦度中位数：真人 0.021–0.18，纯谐波合成 0.0003–0.007
    "hf_flat_start": 0.016,
    "hf_flat_full": 0.008,
    # 帧级纹理事件门槛
    "tex_frame_hnr_high_db": 6.0,
    "tex_frame_hnr_mid_db": 4.5,
    "tex_frame_flat_loose": 0.016,
    "tex_frame_flat_strict": 0.010,
    # 音高 / 颤音规整
    "pitch_window_s": 0.80,
    "pitch_window_step_s": 0.40,
    "pitch_min_voiced_frac": 0.92,
    "pitch_max_frame_jump_st": 1.20,
    "pitch_smooth_frames": 7,
    "vibrato_band_low_hz": 4.0,
    "vibrato_band_high_hz": 8.0,
    "vibrato_min_band_ratio": 0.45,
    "vibrato_min_depth_st": 0.10,
    "flat_max_band_ratio": 0.25,
    "vibrato_min_windows": 4,
    "vibrato_coverage_start": 0.55,
    "vibrato_coverage_full": 0.90,
    "vibrato_purity_start": 0.72,
    "vibrato_purity_full": 0.82,
    "vibrato_event_purity": 0.78,
    "flat_min_windows": 3,
    "flat_resid_full_cents": 4.0,
    "flat_resid_start_cents": 12.0,
    "flat_resid_event_cents": 12.0,
    "flat_counter_cents": 20.0,
    # 力度 / 包络规整（100 ms 能量，31 帧≈0.31 s 高通）
    "env_frame_len": 1600,
    "env_smooth_frames": 31,
    "env_min_segment_s": 0.50,
    "env_trim_s": 0.12,
    "env_min_valid_frames": 30,
    "env_ripple_full_db": 0.10,
    "env_ripple_start_db": 0.35,
    "env_ripple_event_db": 0.15,
    "env_counter_high_db": 0.80,
    "env_counter_mid_db": 0.50,
    # 评分与判决门槛
    "weak_score": 56.0,
    "strong_score": 64.0,
    "component_cue_score": 62.0,
    "component_extreme_score": 84.0,
    "strong_seconds": 1.0,
    "weak_seconds": 0.6,
    "weak_cap": 55.0,
    "strong_cap": 63.5,
    "natural_cap": 48.0,
}


def mechanical_feel_unavailable(reason: str, *, content_type: str = "song", source: str = "mix", elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "unavailable",
        "label": "不适用",
        "tone": "neutral",
        "headline": "声学机械感（廉价 AI 特征）检查不可用",
        "summary": reason,
        "score": None,
        "score_raw": None,
        "confidence": 0.0,
        "source": source,
        "content_type": content_type,
        "components": [],
        "events": [],
        "metrics": {},
        "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": _default_caveats()},
        "elapsed_seconds": round(float(elapsed), 2),
    }


def _not_applicable(reason: str, *, source: str, content_type: str, metrics: dict[str, Any] | None = None,
                    cards: list[dict[str, str]] | None = None, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": True,
        "applicable": False,
        "verdict": "not_applicable",
        "label": "不适用（证据不足）",
        "tone": "neutral",
        "headline": "声学机械感（廉价 AI 特征）本片段不适用",
        "summary": reason,
        "score": None,
        "score_raw": None,
        "confidence": 0.0,
        "source": source,
        "content_type": content_type,
        "components": [],
        "events": [],
        "metrics": metrics or {},
        "metrics_cards": cards or [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": _default_caveats()},
        "elapsed_seconds": round(float(elapsed), 2),
    }


def _clip(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _clip01(x: float) -> float:
    return float(max(0.0, min(1.0, x)))


def _pct(a: Any, q: float) -> float:
    arr = np.asarray(a, dtype=float)
    arr = arr[np.isfinite(arr)]
    if arr.size == 0:
        return 0.0
    return float(np.percentile(arr, q))


def _merge_ranges(ranges: list[tuple[float, float]], join_gap_s: float = 0.16) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(ranges):
        if b <= a:
            continue
        if out and a <= out[-1][1] + join_gap_s:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([float(a), float(b)])
    return [(round(a, 2), round(b, 2)) for a, b in out]


def _top_ranges(ranges: list[tuple[float, float]], k: int) -> list[list[float]]:
    ordered = sorted(ranges, key=lambda ab: (-(ab[1] - ab[0]), ab[0]))[:k]
    return [[round(float(a), 2), round(float(b), 2)] for a, b in ordered]


def _frame_mask_to_ranges(mask: np.ndarray, hop_s: float, *, min_len: int = 3, join_gap_s: float = 0.12) -> list[tuple[float, float]]:
    n = len(mask)
    raw: list[tuple[float, float]] = []
    i = 0
    while i < n:
        if not mask[i]:
            i += 1
            continue
        j = i
        while j < n and mask[j]:
            j += 1
        if j - i >= min_len:
            raw.append((i * hop_s, j * hop_s))
        i = j
    return _merge_ranges(raw, join_gap_s=join_gap_s)


def _union_seconds(ranges: list[tuple[float, float]]) -> float:
    merged = _merge_ranges(ranges, join_gap_s=0.0)
    return float(sum(b - a for a, b in merged))


def _select_balanced_events(events: list[dict[str, Any]], limit: int = 16) -> list[dict[str, Any]]:
    """按事件类型轮转保留，避免同类型的大量短窗把其他类型全部挤出 16 条上限。"""
    groups: dict[str, list[dict[str, Any]]] = {}
    for e in events:
        groups.setdefault(str(e.get("type") or ""), []).append(e)
    if not groups:
        return []
    for g in groups.values():
        g.sort(key=lambda e: (-float(e.get("duration_s") or 0.0), float(e.get("start") or 0.0)))
    type_order = sorted(groups, key=lambda t: (-float(groups[t][0].get("duration_s") or 0.0), t))
    picked: list[dict[str, Any]] = []
    idx = {t: 0 for t in type_order}
    while len(picked) < limit:
        progressed = False
        for t in type_order:
            if len(picked) >= limit:
                break
            if idx[t] < len(groups[t]):
                picked.append(groups[t][idx[t]])
                idx[t] += 1
                progressed = True
        if not progressed:
            break
    picked.sort(key=lambda e: (-float(e.get("duration_s") or 0.0), float(e.get("start") or 0.0)))
    return picked


def _band_hnr_frame(sig: np.ndarray, center: int, lag: float, half: int) -> float | None:
    """单帧高频段归一化自相关 HNR（dB），用分数延迟线性插值避免高频相位量化误差。"""
    win = int(half * 2)
    if center - half < 0 or center + half > len(sig):
        return None
    if lag < 24.0 or lag > half - 20.0:
        return None
    fr = np.asarray(sig[center - half:center + half], dtype=np.float64)
    if fr.size != win:
        return None
    fr = fr - float(np.mean(fr))
    L = int(win - int(np.ceil(lag)))
    if L < 120:
        return None
    w = np.hanning(win)
    sw = np.sqrt(w)
    x = np.arange(L, dtype=np.float64)
    pos = x + lag
    b0 = np.floor(pos).astype(int)
    frac = pos - b0
    b1 = np.minimum(b0 + 1, win - 1)
    shifted = fr[b0] * (1.0 - frac) + fr[b1] * frac
    a = fr[:L] * sw[:L]
    b = shifted * sw[:L]
    den = float(np.sqrt(float(np.sum(a * a)) * float(np.sum(b * b))))
    if den <= 1e-12:
        return None
    r = float(np.sum(a * b) / den)
    r = min(0.999, max(0.001, r))
    return float(10.0 * np.log10(r / (1.0 - r)))


def _pitch_window_metrics(m: np.ndarray) -> dict[str, float]:
    """对 0.8 s 平滑音高序列做线性去趋势、4–8 Hz 能量占比、正弦拟合纯度与残差。"""
    nn = len(m)
    t = np.arange(nn, dtype=np.float64) / 100.0
    coef = np.polyfit(t, m, 1)
    x = m - np.polyval(coef, t)
    total_std = float(np.std(x))
    if total_std <= 1e-9:
        return {"rate_hz": 0.0, "depth_st": 0.0, "band_ratio": 0.0, "purity": 0.0, "resid_cents": 0.0}
    ww = np.hanning(nn)
    X = np.fft.rfft(x * ww)
    freqs = np.fft.rfftfreq(nn, 0.01)
    power = np.abs(X) ** 2
    band_mask = (freqs >= 4.0) & (freqs <= 8.0)
    total_mask = (freqs >= 2.0) & (freqs <= 15.0)
    band_power = float(np.sum(power[band_mask]))
    total_power = float(np.sum(power[total_mask])) + 1e-12
    band_ratio = band_power / total_power
    band_freqs = freqs[band_mask]
    if band_freqs.size == 0 or band_power <= 1e-12:
        return {"rate_hz": 0.0, "depth_st": 0.0, "band_ratio": float(band_ratio), "purity": 0.0, "resid_cents": float(total_std * 100.0)}
    k = int(np.argmax(power[band_mask]))
    rate = float(band_freqs[k])
    c = np.cos(2.0 * np.pi * rate * t)
    s = np.sin(2.0 * np.pi * rate * t)
    A = np.column_stack([c, s, np.ones(nn)])
    beta, _, _, _ = np.linalg.lstsq(A, x, rcond=None)
    depth = float(np.hypot(beta[0], beta[1]))
    fit = A @ beta
    resid = x - fit
    purity = 1.0 - float(np.sum(resid * resid)) / (float(np.sum(x * x)) + 1e-12)
    return {
        "rate_hz": rate,
        "depth_st": depth,
        "band_ratio": float(band_ratio),
        "purity": float(max(0.0, min(1.0, purity))),
        "resid_cents": float(total_std * 100.0),
    }


def analyze_mechanical_feel(audio16k: np.ndarray, sr: int = 16000, *, content_type: str = "song", source: str = "mix") -> dict[str, Any]:
    """分析廉价 AI 常见的声码器/机械规整声学特征。只作旁证，不改综合概率。"""
    t0 = time.time()
    T = MECHANICAL_FEEL_THRESHOLDS
    y = np.asarray(audio16k, dtype=np.float32).reshape(-1)
    if y.size == 0 or not np.all(np.isfinite(y)):
        y = np.nan_to_num(y, nan=0.0, posinf=0.0, neginf=0.0)
    try:
        dur_raw = len(y) / float(sr)
        if sr != 16000:
            import librosa
            y = librosa.resample(y, orig_sr=int(sr), target_sr=16000)
            sr = 16000
    except Exception as e:  # noqa: BLE001
        return mechanical_feel_unavailable(f"音频重采样失败：{type(e).__name__}: {e}", content_type=content_type, source=source, elapsed=time.time() - t0)

    sr = 16000
    hop = int(round(T["frame_hop_s"] * sr))
    max_len = int(T["max_analyze_s"] * sr)
    y = np.asarray(y[:max_len], dtype=np.float32)
    dur = len(y) / float(sr)
    if dur < float(T["min_audio_s"]):
        return _not_applicable(
            f"有效音频仅 {dur:.2f} s（不足 {T['min_audio_s']:.0f} s），无法统计机械感的谐波纹理、颤音规整度与包络微起伏。",
            source=source, content_type=content_type, elapsed=time.time() - t0,
        )

    try:
        import librosa
        from scipy.signal import butter, sosfiltfilt
    except Exception as e:  # noqa: BLE001
        return mechanical_feel_unavailable(f"音频特征依赖不可用：{type(e).__name__}: {e}", content_type=content_type, source=source, elapsed=time.time() - t0)

    try:
        from .pitch import _track_f0
        f0, pd, f0_backend = _track_f0(y, sr)
    except Exception as e:  # noqa: BLE001
        return mechanical_feel_unavailable(f"F0 提取失败：{type(e).__name__}: {e}", content_type=content_type, source=source, elapsed=time.time() - t0)
    # 与 accent_tone 相同：pyin 分支 f0 有限即视为浊音（vprob 在快速大跨度起伏时会误低）。
    if f0_backend == "librosa.pyin":
        pd = np.where(np.isfinite(f0), 1.0, 0.0)

    try:
        rms = librosa.feature.rms(y=y, frame_length=400, hop_length=hop, center=True)[0]
        db = 20.0 * np.log10(np.maximum(rms, 1e-6))
        S = np.abs(librosa.stft(y, n_fft=1024, hop_length=hop, center=True)) ** 2
        freqs = librosa.fft_frequencies(sr=sr, n_fft=1024)
        n = int(min(len(rms), len(db), len(f0), len(pd), S.shape[1]))
        if n < 60:
            return _not_applicable("有效音频帧不足，无法统计机械感特征。", source=source, content_type=content_type, elapsed=time.time() - t0)
        rms = np.asarray(rms[:n], dtype=float)
        db = np.asarray(db[:n], dtype=float)
        f0 = np.asarray(f0[:n], dtype=float)
        pd = np.asarray(pd[:n], dtype=float)
        power = np.asarray(S[:, :n], dtype=float)
        if not np.all(np.isfinite(power)):
            power = np.nan_to_num(power, nan=0.0, posinf=0.0, neginf=0.0)
        eps = 1e-12
        hf_mask = (freqs >= float(T["hf_flat_low_hz"])) & (freqs <= float(T["hf_flat_high_hz"]))
        hf_power = power[hf_mask]
        hf_flat = np.exp(np.mean(np.log(hf_power + eps), axis=0)) / np.maximum(np.mean(hf_power + eps, axis=0), eps)
        rms92 = float(np.percentile(rms, 92)) if n else 0.0
        gate = rms >= max(0.002, 0.03 * rms92)
        midi = np.full(n, np.nan)
        ok_f0 = np.isfinite(f0) & (f0 > 0)
        midi[ok_f0] = 69.0 + 12.0 * np.log2(f0[ok_f0] / 440.0)
        voiced = (pd >= 0.35) & np.isfinite(midi) & gate & (midi > 30.0) & (midi < 105.0)
    except Exception as e:  # noqa: BLE001
        return mechanical_feel_unavailable(f"音频声学特征提取失败：{type(e).__name__}: {e}", content_type=content_type, source=source, elapsed=time.time() - t0)

    voiced_s = float(voiced.sum()) * hop / sr
    if voiced_s < float(T["min_voiced_s"]) or int(voiced.sum()) < int(T["min_voiced_frames"]):
        return _not_applicable(
            f"有效浊音仅 {voiced_s:.2f} s（需 ≥{T['min_voiced_s']:.0f} s），无法检验廉价 AI 的机械感声学特征。",
            source=source, content_type=content_type,
            metrics={"analysis_seconds": round(dur, 2), "voiced_seconds": round(voiced_s, 2)},
            elapsed=time.time() - t0,
        )

    # ---------------- 分量 1：声码器式高频谐波纹理 ----------------
    hnr_frame = np.full(n, np.nan, dtype=float)
    try:
        with np.errstate(over="ignore", invalid="ignore"):
            y64 = np.asarray(y, dtype=np.float64)
            hiss = np.sqrt(float(np.mean(y64 * y64)))
        if hiss > 1e-8:
            sos = butter(4, [float(T["hnr_band_low_hz"]), float(T["hnr_band_high_hz"])], btype="band", fs=sr, output="sos")
            y_hf = sosfiltfilt(sos, y64)
            half = int(T["hnr_frame_len"]) // 2
            for i in np.where(voiced)[0]:
                if not np.isfinite(f0[i]) or f0[i] <= 0:
                    continue
                h = _band_hnr_frame(y_hf, int(i) * hop, float(sr) / float(f0[i]), half)
                if h is not None and np.isfinite(h):
                    hnr_frame[i] = h
    except Exception as e:  # noqa: BLE001
        log.info("mechanical_feel HF-HNR failed: %s", e)
    hnr_valid = voiced & np.isfinite(hnr_frame)
    hnr_n = int(hnr_valid.sum())
    hnr_med = float(np.median(hnr_frame[hnr_valid])) if hnr_n else None
    hnr_iqr = float(np.percentile(hnr_frame[hnr_valid], 75) - np.percentile(hnr_frame[hnr_valid], 25)) if hnr_n >= 4 else None
    hnr_p10 = float(np.percentile(hnr_frame[hnr_valid], 10)) if hnr_n >= 4 else None
    hf_flat_med = float(np.median(hf_flat[voiced])) if int(voiced.sum()) else None
    hf_flat_p10 = float(np.percentile(hf_flat[voiced], 10)) if int(voiced.sum()) >= 4 else None

    tex_available = bool(hnr_n >= 20 and hnr_med is not None and hf_flat_med is not None)
    tex_score: float | None = None
    tex_cue = 0.0
    tex_counter = 0.0
    tex_counter_note = ""
    tex_flags = np.zeros(n, dtype=bool)
    if tex_available:
        hnr_cue = _clip01((float(hnr_med) - T["hf_hnr_start_db"]) / max(1e-6, T["hf_hnr_full_db"] - T["hf_hnr_start_db"]))
        flat_cue = _clip01((T["hf_flat_start"] - float(hf_flat_med)) / max(1e-6, T["hf_flat_start"] - T["hf_flat_full"]))
        tex_cue = 0.55 * hnr_cue + 0.45 * flat_cue
        raw1 = 50.0 + 42.0 * tex_cue
        if hnr_med <= 4.5 and hf_flat_med >= 0.018:
            raw1 -= 7.0
            tex_counter = 7.0
            tex_counter_note = f"高频 HNR 中位 {hnr_med:.1f} dB、2–7 kHz 平坦度中位 {hf_flat_med:.3f}，仍有较明显气声/摩擦噪声与不规则纹理"
        elif hnr_med <= 4.5:
            raw1 -= 3.0
            tex_counter = 3.0
            tex_counter_note = f"高频 HNR 中位 {hnr_med:.1f} dB，高频周期性不强，未见声码器式过纯谐波"
        elif hf_flat_med >= 0.018:
            raw1 -= 3.0
            tex_counter = 3.0
            tex_counter_note = f"2–7 kHz 平坦度中位 {hf_flat_med:.3f}，高频气声/噪声成分仍充足"
        tex_score = float(_clip(raw1, 5.0, 95.0))
        tex_flags = (
            voiced & np.isfinite(hnr_frame) & np.isfinite(hf_flat)
            & (
                ((hnr_frame >= T["tex_frame_hnr_high_db"]) & (hf_flat <= T["tex_frame_flat_loose"]))
                | ((hnr_frame >= T["tex_frame_hnr_mid_db"]) & (hf_flat <= T["tex_frame_flat_strict"]))
            )
        )

    # ---------------- 分量 2：音高 / 颤音机械规整 ----------------
    idx_v = np.where(voiced)[0]
    midi_f = np.interp(np.arange(n), idx_v, midi[idx_v])
    sm_frames = max(1, int(T["pitch_smooth_frames"]))
    pad = sm_frames // 2
    midi_sm = np.convolve(np.pad(midi_f, (pad, pad), mode="edge"), np.ones(sm_frames) / sm_frames, mode="valid")[:n]

    win = int(round(T["pitch_window_s"] / T["frame_hop_s"]))
    step = int(round(T["pitch_window_step_s"] / T["frame_hop_s"]))
    p_windows: list[dict[str, Any]] = []
    for s in range(0, n - win + 1, step):
        sl = slice(s, s + win)
        if float(voiced[sl].mean()) < float(T["pitch_min_voiced_frac"]):
            continue
        if not bool(np.all(np.isfinite(midi[sl]))):
            continue
        mraw = midi[sl]
        if float(np.max(np.abs(np.diff(mraw)))) > float(T["pitch_max_frame_jump_st"]):
            continue
        wm = _pitch_window_metrics(midi_sm[sl])
        kind = "other"
        if wm["band_ratio"] >= T["vibrato_min_band_ratio"] and wm["depth_st"] >= T["vibrato_min_depth_st"]:
            kind = "vibrato"
        elif wm["band_ratio"] < T["flat_max_band_ratio"]:
            kind = "flat"
        p_windows.append({
            "start": round(s * T["frame_hop_s"], 2),
            "end": round((s + win) * T["frame_hop_s"], 2),
            "kind": kind,
            **wm,
        })

    vib_windows = [w for w in p_windows if w["kind"] == "vibrato"]
    flat_windows = [w for w in p_windows if w["kind"] == "flat"]
    eligible_n = len(p_windows)
    vib_n = len(vib_windows)
    flat_n = len(flat_windows)
    vib_coverage = (vib_n / eligible_n) if eligible_n else 0.0
    vib_purity = float(np.median([w["purity"] for w in vib_windows])) if vib_windows else None
    vib_depth_med = float(np.median([w["depth_st"] for w in vib_windows])) if vib_windows else None
    vib_rate_med = float(np.median([w["rate_hz"] for w in vib_windows])) if vib_windows else None
    vib_rate_iqr = float(np.percentile([w["rate_hz"] for w in vib_windows], 75) - np.percentile([w["rate_hz"] for w in vib_windows], 25)) if vib_n >= 4 else None
    vib_depth_cv = float(np.std([w["depth_st"] for w in vib_windows]) / (np.mean([w["depth_st"] for w in vib_windows]) + 1e-9)) if vib_n >= 4 else None
    flat_resid_med = float(np.median([w["resid_cents"] for w in flat_windows])) if flat_windows else None
    flat_resid_p10 = float(np.percentile([w["resid_cents"] for w in flat_windows], 10)) if flat_n >= 4 else None

    pitch_available = bool(vib_n >= 2 or flat_n >= 2)
    pitch_score: float | None = None
    pitch_cue = 0.0
    pitch_counter = 0.0
    pitch_counter_note = ""
    vib_cue = 0.0
    flat_cue = 0.0
    if pitch_available:
        if vib_n >= int(T["vibrato_min_windows"]) and vib_purity is not None:
            cov_cue = _clip01((vib_coverage - T["vibrato_coverage_start"]) / max(1e-6, T["vibrato_coverage_full"] - T["vibrato_coverage_start"]))
            pur_cue = _clip01((vib_purity - T["vibrato_purity_start"]) / max(1e-6, T["vibrato_purity_full"] - T["vibrato_purity_start"]))
            vib_cue = cov_cue * pur_cue
        if flat_n >= int(T["flat_min_windows"]) and flat_resid_med is not None:
            resid_cue = _clip01((T["flat_resid_start_cents"] - flat_resid_med) / max(1e-6, T["flat_resid_start_cents"] - T["flat_resid_full_cents"]))
            flat_ratio = float(np.mean([w["resid_cents"] <= T["flat_resid_event_cents"] for w in flat_windows]))
            ratio_cue = _clip01((flat_ratio - 0.30) / 0.50)
            flat_cue = resid_cue * ratio_cue
        pitch_cue = max(vib_cue, flat_cue)
        raw2 = 50.0 + 42.0 * pitch_cue
        if flat_n >= 2 and flat_resid_med is not None and flat_resid_med >= T["flat_counter_cents"]:
            raw2 -= 5.0
            pitch_counter = 5.0
            pitch_counter_note = f"平直长音音高微扰中位 {flat_resid_med:.0f} 音分，存在自然的肌肉/气息微起伏"
        elif vib_n >= 2 and vib_purity is not None and vib_purity <= 0.70:
            raw2 -= 3.0
            pitch_counter = 3.0
            pitch_counter_note = f"颤音正弦拟合纯度中位仅 {vib_purity:.2f}，速率/深度/相位呈自然漂移"
        pitch_score = float(_clip(raw2, 5.0, 95.0))

    # ---------------- 分量 3：力度 / 包络机械规整 ----------------
    env_rms = librosa.feature.rms(y=y, frame_length=int(T["env_frame_len"]), hop_length=hop, center=True)[0]
    env_n = int(min(len(env_rms), n))
    env_rms = np.asarray(env_rms[:env_n], dtype=float)
    env_db = 20.0 * np.log10(np.maximum(env_rms, 1e-6))
    env_rms_p92 = float(np.percentile(env_rms, 92)) if env_n else 0.0
    env_gate = env_rms >= max(0.001, 0.03 * env_rms_p92)
    env_segments: list[tuple[int, int]] = []
    i = 0
    min_seg = int(round(T["env_min_segment_s"] / T["frame_hop_s"]))
    while i < env_n:
        if not env_gate[i]:
            i += 1
            continue
        j = i
        while j < env_n and env_gate[j]:
            j += 1
        if j - i >= min_seg:
            env_segments.append((i, j))
        i = j
    env_sm = max(1, int(T["env_smooth_frames"]))
    pad_e = env_sm // 2
    if env_n > 0:
        env_base = np.convolve(np.pad(env_db, (pad_e, pad_e), mode="edge"), np.ones(env_sm) / env_sm, mode="valid")[:env_n]
        env_res = env_db - env_base
    else:
        env_res = np.zeros(0, dtype=float)
    env_rows: list[dict[str, float]] = []
    trim_frames = int(round(T["env_trim_s"] / T["frame_hop_s"]))
    for a, b in env_segments:
        m0 = min(trim_frames, (b - a) // 4)
        aa = slice(a + m0, b - m0)
        rr = env_res[aa]
        rr = rr[np.isfinite(rr)]
        if rr.size < int(T["env_min_valid_frames"]):
            continue
        ripple = float(1.4826 * np.median(np.abs(rr - np.median(rr))))
        env_rows.append({
            "start": round(a * T["frame_hop_s"], 2),
            "end": round(b * T["frame_hop_s"], 2),
            "ripple_db": ripple,
        })
    env_med = float(np.median([r["ripple_db"] for r in env_rows])) if env_rows else None
    env_min = float(np.min([r["ripple_db"] for r in env_rows])) if env_rows else None

    env_available = bool(env_rows)
    env_score: float | None = None
    env_cue = 0.0
    env_counter = 0.0
    env_counter_note = ""
    if env_available and env_med is not None:
        env_cue = _clip01((T["env_ripple_start_db"] - env_med) / max(1e-6, T["env_ripple_start_db"] - T["env_ripple_full_db"]))
        raw3 = 50.0 + 42.0 * env_cue
        if env_med >= T["env_counter_high_db"]:
            raw3 -= 7.0
            env_counter = 7.0
            env_counter_note = f"持续发声段存在自然力度微起伏（中位 {env_med:.2f} dB），并非死平包络"
        elif env_med >= T["env_counter_mid_db"]:
            raw3 -= 4.0
            env_counter = 4.0
            env_counter_note = f"持续发声段有可见力度微起伏（中位 {env_med:.2f} dB）"
        env_score = float(_clip(raw3, 5.0, 95.0))

    # ---------------- 合并分量 ----------------
    comp_values: list[tuple[str, str, float, float | None, bool]] = [
        ("vocoder_texture", "声码器式高频谐波纹理", float(T["vocoder_texture_weight"]), tex_score, tex_available),
        ("pitch_vibrato_rigidity", "音高 / 颤音机械规整", float(T["pitch_vibrato_weight"]), pitch_score, pitch_available),
        ("envelope_rigidity", "力度 / 包络机械规整", float(T["envelope_weight"]), env_score, env_available),
    ]
    avail = [(k, nm, w, sc) for k, nm, w, sc, ok in comp_values if ok and sc is not None]
    if not avail:
        return _not_applicable(
            "浊音足够，但长音/稳定窗与持续段都不足，无法评估颤音、音高或包络机械感。",
            source=source, content_type=content_type,
            metrics={"analysis_seconds": round(dur, 2), "voiced_seconds": round(voiced_s, 2), "pitch_windows": eligible_n},
            elapsed=time.time() - t0,
        )
    wsum = sum(w for _, _, w, _ in avail)
    raw_total = sum((w / wsum) * sc for _, _, w, sc in avail)
    partial = len(avail) < 2
    conf = 0.68 + 0.14 * min(1.0, voiced_s / 20.0) + 0.08 * min(1.0, eligible_n / 20.0)
    conf = float(_clip(conf, 0.68, 0.90))
    if partial:
        conf *= 0.88
    score = 50.0 + (raw_total - 50.0) * conf

    comp_objs: list[dict[str, Any]] = []
    for key, name, w0, sc, ok in comp_values:
        if not ok or sc is None:
            continue
        w = w0 / wsum
        if key == "vocoder_texture":
            head = (
                f"高频谐波过度规则、气声/噪声纹理偏少（HF-HNR {hnr_med:.1f} dB，平坦度 {hf_flat_med:.3f}）"
                if (tex_cue >= 0.25 and hnr_med is not None and hf_flat_med is not None)
                else "高频谐波纹理处在常见范围"
            )
            detail = (
                f"2–7 kHz 高频段相关性中位 {hnr_med:.1f} dB（IQR {hnr_iqr:.1f} dB）；"
                f"2–7 kHz 谱平坦度中位 {hf_flat_med:.3f}（P10 {hf_flat_p10:.3f}）。"
                if (hnr_med is not None and hnr_iqr is not None and hf_flat_med is not None and hf_flat_p10 is not None)
                else (tex_counter_note or "统计高频段谐波周期性与谱平坦度。")
            ) + "测量的是声学纹理，不直接判断音乐风格或录音设备。"
        elif key == "pitch_vibrato_rigidity":
            if vib_cue >= 0.25 and vib_purity is not None:
                head = f"颤音近乎固定正弦 LFO（覆盖 {vib_coverage * 100:.0f}% 可测窗，纯度 {vib_purity:.2f}）"
            elif flat_cue >= 0.25 and flat_resid_med is not None:
                head = f"平直长音音高微扰异常小（中位 {flat_resid_med:.1f} 音分）"
            else:
                head = "未见固定正弦颤音或零微扰平直音"
            parts: list[str] = []
            if vib_n:
                parts.append(f"颤音窗 {vib_n}/{eligible_n}（覆盖 {vib_coverage * 100:.0f}%），纯度中位 {vib_purity:.2f}，速率中位 {vib_rate_med:.1f} Hz，深度中位 {vib_depth_med:.2f} 半音")
            if flat_n and flat_resid_med is not None:
                parts.append(f"平直窗 {flat_n} 个，去趋势残差中位 {flat_resid_med:.1f} 音分")
            detail = "；".join(parts) + "。使用 70 ms 平滑音高以压低 F0 追踪噪声，再对 0.8 s 窗做 4–8 Hz 正弦拟合。"
        else:
            head = (
                f"持续段力度包络死平（中位微起伏 {env_med:.2f} dB）"
                if (env_cue >= 0.25 and env_med is not None)
                else "持续段存在自然力度微起伏"
            )
            detail = (
                f"有效持续段 {len(env_rows)} 段；100 ms 能量包络去掉 0.31 s 慢趋势后，"
                f"稳健微起伏中位 {env_med:.2f} dB（最小 {env_min:.2f} dB）。"
                if (env_med is not None and env_min is not None)
                else "没有足够长的持续发声段用于包络微起伏统计。"
            ) + "只测 100 ms 级力度包络，不是呼吸或声带生理测量。"
        comp_objs.append({
            "key": key, "name": name, "weight": round(w, 3),
            "score": round(float(sc), 1), "weighted": round(float(w * sc), 1),
            "headline": head, "detail": detail,
        })

    # ---------------- 事件区间 ----------------
    events: list[dict[str, Any]] = []
    if tex_available and tex_cue >= 0.25:
        for a, b in _frame_mask_to_ranges(tex_flags, T["frame_hop_s"], min_len=4, join_gap_s=0.12):
            fa, fb = int(round(a / T["frame_hop_s"])), int(round(b / T["frame_hop_s"]))
            sel = voiced[fa:min(fb, n)] & np.isfinite(hnr_frame[fa:min(fb, n)])
            ev_hnr = float(np.median(hnr_frame[fa:min(fb, n)][sel])) if int(sel.sum()) else None
            ev_flat = float(np.median(hf_flat[fa:min(fb, n)][sel])) if int(sel.sum()) else None
            events.append({
                "type": "vocoder_texture",
                "label": "声码器式过纯高频纹理",
                "start": round(a, 2), "end": round(b, 2), "duration_s": round(b - a, 2), "time_range": [round(a, 2), round(b, 2)],
                "hf_hnr_db": round(ev_hnr, 2) if ev_hnr is not None else None,
                "hf_flatness": round(ev_flat, 4) if ev_flat is not None else None,
                "detail": (
                    f"该段高频 HNR 中位 {ev_hnr:.1f} dB、2–7 kHz 平坦度 {ev_flat:.3f}：谐波周期性过强且缺少气声/摩擦噪声，呈声码器式过纯纹理。"
                    if (ev_hnr is not None and ev_flat is not None) else "该段高频谐波纹理异常规整。"
                ),
            })
    if pitch_available and vib_cue >= 0.25:
        vranges = _merge_ranges([(w["start"], w["end"]) for w in vib_windows if w["purity"] >= T["vibrato_event_purity"]], join_gap_s=0.10)
        for a, b in vranges[:8]:
            sel = [w for w in vib_windows if w["start"] >= a - 1e-6 and w["end"] <= b + 1e-6]
            if not sel:
                continue
            ev_pur = float(np.median([w["purity"] for w in sel]))
            ev_dep = float(np.median([w["depth_st"] for w in sel]))
            events.append({
                "type": "synthetic_vibrato",
                "label": "连续固定正弦颤音",
                "start": a, "end": b, "duration_s": round(b - a, 2), "time_range": [a, b],
                "purity": round(ev_pur, 3), "depth_st": round(ev_dep, 3),
                "detail": f"该段颤音近乎单一频率/深度的正弦 LFO（拟合纯度 {ev_pur:.2f}，深度 {ev_dep:.2f} 半音），缺少真人颤音的自然漂移。",
            })
    if pitch_available and flat_cue >= 0.25:
        franges = _merge_ranges([(w["start"], w["end"]) for w in flat_windows if w["resid_cents"] <= T["flat_resid_event_cents"]], join_gap_s=0.10)
        for a, b in franges[:8]:
            sel = [w for w in flat_windows if w["start"] >= a - 1e-6 and w["end"] <= b + 1e-6]
            if not sel:
                continue
            ev_res = float(np.median([w["resid_cents"] for w in sel]))
            events.append({
                "type": "flat_pitch_micro",
                "label": "平直长音音高零微扰",
                "start": a, "end": b, "duration_s": round(b - a, 2), "time_range": [a, b],
                "resid_cents": round(ev_res, 1),
                "detail": f"该段平直音高去趋势残差中位仅 {ev_res:.1f} 音分，接近量化噪声底，缺少真人声门下压与肌肉控制带来的细微音高波动。",
            })
    if env_available and env_cue >= 0.25:
        for r in env_rows:
            if r["ripple_db"] > T["env_ripple_event_db"]:
                continue
            events.append({
                "type": "flat_envelope",
                "label": "持续段力度包络死平",
                "start": r["start"], "end": r["end"], "duration_s": round(r["end"] - r["start"], 2),
                "time_range": [r["start"], r["end"]],
                "ripple_db": round(r["ripple_db"], 3),
                "detail": f"该持续段 100 ms 能量包络微起伏仅 {r['ripple_db']:.2f} dB，缺少呼吸与共鸣带来的 1–3 Hz 力度微动态。",
            })
    events = _select_balanced_events(events, limit=16)
    event_ranges = [(float(e["start"]), float(e["end"])) for e in events]
    mech_seconds = _union_seconds(event_ranges)

    # ---------------- 判决 ----------------
    comp_scores = [float(sc) for _, _, _, sc in avail]
    cue_scores = [s for s in comp_scores if s >= T["component_cue_score"]]
    n_cues = len(cue_scores)
    max_cue = max(comp_scores) if comp_scores else 50.0
    strong_gate = (
        raw_total >= T["strong_score"]
        and (n_cues >= 2 or max_cue >= T["component_extreme_score"])
        and mech_seconds >= T["strong_seconds"]
        and voiced_s >= 3.0
    )
    weak_gate = (
        raw_total >= T["weak_score"]
        and n_cues >= 1
        and mech_seconds >= T["weak_seconds"]
        and voiced_s >= 2.5
    )
    if strong_gate:
        verdict = "suspicious"
        tone = "ai"
        label = "廉价 AI 声学机械感（强旁证）"
        headline = "人声呈声码器式机械规整：高频过于纯净、颤音/音高或力度包络缺少自然微扰"
    elif weak_gate:
        verdict = "weak"
        tone = "ai_soft"
        label = "声学机械感弱疑点"
        headline = "局部出现声码器式规整（过纯高频/固定颤音/包络死平），需结合其他维度"
        score = min(score, T["strong_cap"])
    else:
        if score > T["weak_cap"]:
            score = min(score, T["weak_cap"])
        natural_counter_ok = (tex_counter > 0 or env_counter > 0) and (
            pitch_counter > 0 or not pitch_available
            or (pitch_score is not None and pitch_score < T["component_cue_score"])
        )
        if score <= T["natural_cap"] and natural_counter_ok:
            verdict = "natural"
            tone = "real"
            label = "未见明显声学机械感（自然纹理）"
            headline = "高频气声纹理、音高微扰与持续段力度微起伏均在自然范围，未检出廉价 AI 的声码器机械感"
        else:
            verdict = "normal"
            tone = "neutral"
            label = "声学机械感处于常见范围"
            headline = "未检出足够强的声码器式机械感，但高级 AI 也可以做得自然"
    score = float(_clip(score, 5.0, 95.0))

    # ---------------- 证据条目 ----------------
    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    if tex_available and tex_score is not None and tex_score >= T["component_cue_score"] and tex_cue >= 0.25:
        tex_ranges = _frame_mask_to_ranges(tex_flags, T["frame_hop_s"], min_len=4, join_gap_s=0.12)
        detail = (
            f"有效浊音 {voiced_s:.1f} s 中，高频 HNR 中位 {hnr_med:.1f} dB（IQR {hnr_iqr:.1f} dB）、"
            f"2–7 kHz 平坦度中位 {hf_flat_med:.3f}：周期性过强而气声/摩擦噪声过少，接近声码器/纯谐波合成的「过纯」高频纹理。"
            if (hnr_med is not None and hnr_iqr is not None and hf_flat_med is not None) else ""
        )
        for_ai.append({
            "key": "vocoder_texture", "title": f"高频谐波纹理过纯、缺少气声噪声（{hnr_med:.1f} dB / {hf_flat_med:.3f}）",
            "detail": detail, "time_ranges": _top_ranges(tex_ranges, 3),
            "strength": round(float(_clip(0.30 + 0.55 * tex_cue, 0.25, 0.95)), 2),
        })
    if pitch_available and pitch_score is not None and pitch_score >= T["component_cue_score"]:
        p_ranges: list[tuple[float, float]] = []
        if vib_cue >= 0.25:
            p_ranges += [(w["start"], w["end"]) for w in vib_windows if w["purity"] >= T["vibrato_event_purity"]]
            detail = (
                f"可测长音窗 {eligible_n} 个中 {vib_n} 个呈 4–8 Hz 颤音（覆盖 {vib_coverage * 100:.0f}%），"
                f"正弦拟合纯度中位 {vib_purity:.2f}、速率中位 {vib_rate_med:.2f} Hz、深度中位 {vib_depth_med:.2f} 半音；"
                "几乎每个长音都带近乎同一频率/深度的正弦颤音，更像固定 LFO 而非真人颤音的自然漂移。"
            )
            for_ai.append({
                "key": "synthetic_vibrato", "title": f"颤音近乎固定正弦 LFO（覆盖 {vib_coverage * 100:.0f}%，纯度 {vib_purity:.2f}）",
                "detail": detail, "time_ranges": _top_ranges(_merge_ranges(p_ranges, 0.10), 3),
                "strength": round(float(_clip(0.30 + 0.55 * vib_cue, 0.25, 0.95)), 2),
            })
        elif flat_cue >= 0.25 and flat_resid_med is not None:
            p_ranges += [(w["start"], w["end"]) for w in flat_windows if w["resid_cents"] <= T["flat_resid_event_cents"]]
            for_ai.append({
                "key": "flat_pitch_micro", "title": f"平直长音音高微扰异常小（中位 {flat_resid_med:.1f} 音分）",
                "detail": (
                    f"平直长音窗 {flat_n} 个，音高去线性趋势后的残差中位仅 {flat_resid_med:.1f} 音分（接近 F0 追踪量化底噪）；"
                    "真人平直长音通常仍有肌肉控制、声门下压与气息造成的细微音高漂移。"
                ),
                "time_ranges": _top_ranges(_merge_ranges(p_ranges, 0.10), 3),
                "strength": round(float(_clip(0.30 + 0.55 * flat_cue, 0.25, 0.95)), 2),
            })
    if env_available and env_score is not None and env_score >= T["component_cue_score"] and env_cue >= 0.25 and env_med is not None:
        env_ranges = [(r["start"], r["end"]) for r in env_rows if r["ripple_db"] <= T["env_ripple_event_db"]]
        for_ai.append({
            "key": "flat_envelope", "title": f"持续段力度包络死平（微起伏中位 {env_med:.2f} dB）",
            "detail": (
                f"有效持续段 {len(env_rows)} 段，100 ms 能量包络去掉 0.31 s 慢趋势后的稳健微起伏中位仅 {env_med:.2f} dB；"
                "真人持续发声会因呼吸、声带振动与共鸣产生 1–3 Hz 的细微力度波动，死平包络更像固定增益的合成声。"
            ),
            "time_ranges": _top_ranges(env_ranges, 3),
            "strength": round(float(_clip(0.30 + 0.55 * env_cue, 0.25, 0.95)), 2),
        })
    if tex_counter > 0:
        for_real.append({
            "key": "natural_hf_texture", "title": "高频声学纹理仍有自然气声/噪声",
            "detail": tex_counter_note + "；强降噪/EQ 也可能制造过纯高频，未见机械纹理不能反推真人。",
            "time_ranges": [], "strength": round(float(_clip(0.35 + 0.04 * tex_counter, 0.25, 0.8)), 2),
        })
    if pitch_counter > 0:
        for_real.append({
            "key": "natural_pitch_micro", "title": "音高/颤音伴有自然微扰与漂移",
            "detail": pitch_counter_note + "；修音（音高校正）也可能压低微扰，需结合修音维度看。",
            "time_ranges": [], "strength": round(float(_clip(0.35 + 0.04 * pitch_counter, 0.25, 0.8)), 2),
        })
    if env_counter > 0:
        for_real.append({
            "key": "natural_envelope", "title": "持续段力度包络有自然微起伏",
            "detail": env_counter_note + "；压缩/限制器会压低微动态，需对照原始未处理音频。",
            "time_ranges": [], "strength": round(float(_clip(0.35 + 0.04 * env_counter, 0.25, 0.8)), 2),
        })

    # ---------------- 指标与卡片 ----------------
    metrics: dict[str, Any] = {
        "analysis_seconds": round(dur, 2),
        "source": source,
        "content_type": content_type,
        "voiced_seconds": round(voiced_s, 2),
        "hf_hnr_median_db": round(hnr_med, 2) if hnr_med is not None else None,
        "hf_hnr_iqr_db": round(hnr_iqr, 2) if hnr_iqr is not None else None,
        "hf_hnr_p10_db": round(hnr_p10, 2) if hnr_p10 is not None else None,
        "hf_flatness_median": round(hf_flat_med, 5) if hf_flat_med is not None else None,
        "hf_flatness_p10": round(hf_flat_p10, 5) if hf_flat_p10 is not None else None,
        "pitch_examined_windows": eligible_n,
        "vibrato_windows": vib_n,
        "vibrato_coverage": round(vib_coverage, 3),
        "vibrato_purity_median": round(vib_purity, 3) if vib_purity is not None else None,
        "vibrato_rate_median_hz": round(vib_rate_med, 2) if vib_rate_med is not None else None,
        "vibrato_rate_iqr_hz": round(vib_rate_iqr, 2) if vib_rate_iqr is not None else None,
        "vibrato_depth_median_st": round(vib_depth_med, 3) if vib_depth_med is not None else None,
        "vibrato_depth_cv": round(vib_depth_cv, 3) if vib_depth_cv is not None else None,
        "flat_pitch_windows": flat_n,
        "flat_pitch_resid_median_cents": round(flat_resid_med, 2) if flat_resid_med is not None else None,
        "flat_pitch_resid_p10_cents": round(flat_resid_p10, 2) if flat_resid_p10 is not None else None,
        "envelope_segments": len(env_rows),
        "envelope_ripple_median_db": round(env_med, 3) if env_med is not None else None,
        "envelope_ripple_min_db": round(env_min, 3) if env_min is not None else None,
        "component_scores": {
            "vocoder_texture": round(tex_score, 1) if tex_score is not None else None,
            "pitch_vibrato_rigidity": round(pitch_score, 1) if pitch_score is not None else None,
            "envelope_rigidity": round(env_score, 1) if env_score is not None else None,
        },
        "partial_components": bool(partial),
        "suspicious_seconds": round(mech_seconds, 2),
        "score_raw": round(float(raw_total), 1),
        "confidence": round(conf, 3),
        "f0_backend": f0_backend,
    }

    cards: list[dict[str, str]] = [
        {"label": "高频谐波纹理", "value": (f"HF-HNR {hnr_med:.1f} dB · 平坦度 {hf_flat_med:.3f}" if (hnr_med is not None and hf_flat_med is not None) else "证据不足"),
         "hint": "2–7 kHz 频段：谐波周期性越强(HNR高)、平坦度越低，声音越「纯」；声码器常 ≥5 dB 且 ≤0.016，真人分离人声实测多为 -12–+4 dB、0.02–0.18"},
        {"label": "颤音正弦规整度", "value": (f"{vib_n}/{eligible_n} 窗 · 纯度 {vib_purity:.2f}" if (vib_purity is not None and vib_n) else "未检出足够颤音窗"),
         "hint": "0.8 s 窗、4–8 Hz 颤音正弦拟合纯度（70 ms 平滑音高）；覆盖率高且纯度 ≥0.78–0.82 提示固定 LFO"},
        {"label": "平直音高微扰", "value": (f"{flat_n} 窗 · 残差 {flat_resid_med:.1f} 音分" if flat_resid_med is not None else "无平直长音窗"),
         "hint": "去线性趋势后的残差中位 ≤12 音分接近量化底噪；真人实测 36–97 音分；F0 追踪 dither 约 ±20 音分，已用 70 ms 平滑压低"},
        {"label": "持续段力度微起伏", "value": (f"{len(env_rows)} 段 · 中位 {env_med:.2f} dB" if env_med is not None else "无足够长持续段"),
         "hint": "100 ms 能量包络去掉 0.31 s 慢趋势后的稳健波动；≤0.10 dB 为死平，真人分离人声实测 0.91–2.88 dB"},
        {"label": "声学机械感旁证", "value": f"指数 {score:.0f}/100 · {label}",
         "hint": "≥64 且至少两分量≥62（或单分量≥84）并满足时长门槛为强旁证；56–63.5 且至少一分量≥62 为弱疑点；只作旁证，不改综合 AI 概率"},
    ]

    def _fmt_opt(v: float | None, digits: int, unit: str = "") -> str:
        return f"{v:.{digits}f}{unit}" if v is not None else "—"

    summary = (
        f"已分析前 {dur:.1f} s：有效浊音 {voiced_s:.1f} s；高频 HNR 中位 "
        f"{_fmt_opt(hnr_med, 1, ' dB')}、2–7 kHz 平坦度中位 {_fmt_opt(hf_flat_med, 3)}；"
        f"颤音窗 {vib_n}/{eligible_n}（覆盖 {vib_coverage * 100:.0f}%，纯度 {_fmt_opt(vib_purity, 2)}）；"
        f"平直窗 {flat_n} 个，残差 {_fmt_opt(flat_resid_med, 1, ' 音分')}；"
        f"持续段力度微起伏中位 {_fmt_opt(env_med, 2, ' dB')}；"
        f"综合旁证指数 {score:.0f}/100（{label}）。本模块只检查廉价 AI 常见的声码器式过纯谐波、固定正弦颤音、零微扰平直音"
        "与死平力度包络，只作旁证，不改综合 AI 概率；高级 AI 可以刻意加入气声与微动态来伪装。"
    )

    return {
        "available": True,
        "applicable": True,
        "verdict": verdict,
        "label": label,
        "tone": tone,
        "headline": headline,
        "summary": summary,
        "score": round(float(score), 1),
        "score_raw": round(float(raw_total), 1),
        "confidence": round(float(conf), 3),
        "source": source,
        "content_type": content_type,
        "components": comp_objs,
        "events": events,
        "metrics": metrics,
        "metrics_cards": cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": _default_caveats()},
        "elapsed_seconds": round(time.time() - t0, 2),
    }


def _default_caveats() -> list[str]:
    return [
        "本模块只检查「声码器式过纯高频纹理」「颤音/平直音高过度规整」「持续段力度包络死平」三类声学机械感线索；没有检出机械感不能证明是真唱，更不能排除带气声、颤音漂移和动态微扰的高级 AI 歌声。",
        "廉价 AI 的机械感通常容易分辨，但高级神经声码器/歌声克隆可以模拟呼吸噪声、颤音变化与力度动态；本模块对高级 AI 的灵敏度会下降，需结合其他维度综合判断。",
        "真人录音也可能出现类似机械感：强降噪/去齿音、压缩/限制器、自动修音、EQ、过采样/量化、MIDI 音源或合成器、双轨叠加、低码率与 Demucs 分离人声都会改变高频纹理、颤音或力度微动态；必须对照原始未剪辑文件。",
        "高频 HNR 与谱平坦度为 2–7 kHz 频段的相关性/谱形统计，不是临床声门测量；F0 追踪（torchcrepe）的 ±20 音分 dither 会抬高平直音残差，本模块用 70 ms 平滑压低，但极短/弱音或气声唱法的平直窗可能不足。",
        "包络微起伏以 100 ms 能量去 0.31 s 慢趋势后统计持续段，仅分析前 60 秒；说唱、快速咬字、大量停顿或短音多时，持续段可能不可用，置信度会自动收缩。",
        "本模块只作可解释旁证：不改写 AV 五分量、声画置信度、综合 AI 概率、同曲五维评分与任何判决阈值；所有可疑区间必须回放原文件切片人工核对。",
    ]