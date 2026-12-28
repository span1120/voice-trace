"""口音—语气拟态一致性旁证（音频，旁证不改综合概率，v1.25）。

回应的现象：高级 AI 假唱/歌声克隆不仅能改音色，还能模仿口音、方言腔调和
情绪语气。因此「听起来有口音、有语气」绝不能当作真人证据；但同时，表层
腔调若只是叠在一条平滑人声轨上的「口音/语气滤镜」，它往往只在音高、响度、
明亮度这些宏观韵律上做功，而缺少底层咬字构音与发声力度的联动。

本模块不识别口音、方言、情绪或歌词，只测两类声学耦合：

1) 韵律—构音耦合（60%）：把 0.5 s 窗内的平滑音高跨度、响度跨度与谱质心
   亮度跨度合成为「表层韵律起伏 P」（0–1）；把 LPC 共振峰移动速度、快速
   共振峰过渡比例与起音密度合成为「构音细节 A」（0–1）。若高韵律窗大段
   同时出现 P 高而 A 很扁，提示「腔调很足、咬字构音却没跟上」。
2) 响度—发声力度耦合（40%）：真人把一句唱得更用力/更激动时，通常不只是
   音量变大，还伴随声门下压、声门闭合与共鸣变化（音色/明亮度随响度联动）。
   若响度跨度很大，但亮度跨度几乎为零、响度—亮度相关也很弱，更像后级
   增益/自动化包络在「演语气」。

两项都只作可解释旁证，不改变 AV 五分量、声画置信度、综合 AI 概率与同曲
判定；高级模型也能把构音与韵律耦合做对，真人也有气声/长音/压缩/EQ 等
反例，任何疑点都需回放原文件切片人工核对。
"""
from __future__ import annotations

import logging
import math
import time
from typing import Any

import numpy as np

log = logging.getLogger("voicetrace.accent_tone")

ACCENT_TONE_VERSION = 1

# 公开阈值（供文档/测试/校准引用）；改动必须同步 tests/test_accent_tone.py 与文档。
ACCENT_TONE_THRESHOLDS: dict[str, float] = {
    # 分量权重（单层可用时按 100% 归一，同时置信度 ×0.85）
    "prosody_articulation_weight": 0.60,
    "prosody_effort_weight": 0.40,
    # 范围与帧移（10 ms 帧）
    "max_analyze_s": 60.0,
    "min_audio_s": 3.0,
    "frame_hop_s": 0.01,
    "window_s": 0.50,
    "window_step_s": 0.25,
    "min_valid_windows": 4,
    "min_voiced_s": 2.0,
    # 有效窗门槛
    "min_window_voiced_frac": 0.50,
    "min_window_active_frac": 0.60,
    "min_window_voiced_frames": 15,
    "active_above_noise_db": 6.0,
    # 表层韵律 P 归一化
    "p_f0_start_st": 1.2,
    "p_f0_full_st": 4.0,
    "p_db_start_db": 2.5,
    "p_db_full_db": 8.0,
    "p_bright_start_oct": 0.20,
    "p_bright_full_oct": 0.90,
    # 构音细节 A 归一化
    "a_formant_start_hz": 12.0,
    "a_formant_full_hz": 55.0,
    "a_fast_step_hz": 25.0,
    "a_fast_start_frac": 0.10,
    "a_fast_full_frac": 0.65,
    "a_onset_start_rate": 0.6,
    "a_onset_full_rate": 4.0,
    "a_min_formant_pairs": 6,
    # 韵律—构音脱耦
    "high_prosody": 0.70,
    "low_articulation": 0.35,
    "compare_high_prosody": 0.60,
    "compare_low_prosody": 0.35,
    "min_prosody_p90": 0.55,
    "coupled_delta_by_id": 0.06,
    "coupled_delta_by_sig": 0.10,
    "coupled_dec_ratio_cap": 0.10,
    # 响度—发声力度脱耦
    "high_db_span": 5.0,
    "bright_low_oct": 0.25,
    "bright_very_low_oct": 0.12,
    "bright_corr_abs_max": 0.30,
    "coupled_effort_abs_rho": 0.30,
    "coupled_effort_bright_oct": 0.50,
    # 时长/占比门槛
    "dec_weak_s": 0.80,
    "dec_strong_s": 2.00,
    "eff_weak_s": 0.70,
    "eff_strong_s": 2.00,
    "dec_ratio_mid": 0.15,
    "dec_ratio_high": 0.25,
    "dec_ratio_extreme": 0.40,
    "eff_ratio_mid": 0.18,
    "eff_ratio_high": 0.30,
    "eff_ratio_extreme": 0.45,
    "min_high_dyn_windows": 3,
    # 评分与门槛
    "weak_score": 56.0,
    "strong_score": 64.0,
    "weak_cap": 55.0,
    "strong_cap": 63.5,
    "natural_cap": 42.0,
    "normal_score_floor": 50.0,
}


def accent_tone_unavailable(reason: str, *, content_type: str = "song", source: str = "mix", elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "unavailable",
        "label": "不适用",
        "tone": "neutral",
        "headline": "口音—语气拟态一致性检查不可用",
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
        "headline": "口音—语气拟态一致性本片段不适用",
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


def analyze_accent_tone(audio16k: np.ndarray, sr: int = 16000, *, content_type: str = "song", source: str = "mix") -> dict[str, Any]:
    """分析口音—语气拟态的表层韵律与底层构音/发声是否耦合。仅旁证，不改综合概率。"""
    t0 = time.time()
    T = ACCENT_TONE_THRESHOLDS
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
        return accent_tone_unavailable(f"音频重采样失败：{type(e).__name__}: {e}", content_type=content_type, source=source, elapsed=time.time() - t0)

    sr = 16000
    hop = int(round(T["frame_hop_s"] * sr))
    max_len = int(T["max_analyze_s"] * sr)
    y = np.asarray(y[:max_len], dtype=np.float32)
    dur = len(y) / float(sr)
    if dur < float(T["min_audio_s"]):
        return _not_applicable(
            f"有效音频仅 {dur:.2f} s（不足 {T['min_audio_s']:.0f} s），无法统计口音/语气韵律与构音耦合。",
            source=source, content_type=content_type, elapsed=time.time() - t0,
        )

    try:
        import librosa
        from scipy.signal import find_peaks
    except Exception as e:  # noqa: BLE001
        return accent_tone_unavailable(f"音频特征依赖不可用：{type(e).__name__}: {e}", content_type=content_type, source=source, elapsed=time.time() - t0)

    try:
        from .pitch import _track_f0
        f0, pd, f0_backend = _track_f0(y, sr)
    except Exception as e:  # noqa: BLE001
        return accent_tone_unavailable(f"F0 提取失败：{type(e).__name__}: {e}", content_type=content_type, source=source, elapsed=time.time() - t0)
    # librosa.pyin 的 voiced flag 已完成 HMM 平滑并以 fill_na=np.nan 写入 f0；其 vprob
    # 在声线快速大跨度起伏时会降到 0.35 以下（但 f0 仍准确）。若再按 vprob 阈值二次
    # 过滤，会把大部分真实发声帧误判为清音，导致 Linux/无 torchcrepe 环境与 GPU 环境
    # 结果不一致。因此 pyin 分支以「f0 有限」作为浊音依据；torchcrepe 仍用 pd 阈值。
    if f0_backend == "librosa.pyin":
        pd = np.where(np.isfinite(f0), 1.0, 0.0)

    f1 = f2 = None
    formant_error = None
    try:
        from .av_sync import _lpc_formants
        f1, f2 = _lpc_formants(y, sr, hop=hop, win=400, order=12)
    except Exception as e:  # noqa: BLE001
        formant_error = f"{type(e).__name__}: {e}"

    try:
        rms = librosa.feature.rms(y=y, frame_length=400, hop_length=hop, center=True)[0]
        db = 20.0 * np.log10(np.maximum(rms, 1e-6))
        if not np.all(np.isfinite(db)) or float(np.max(db) - np.min(db)) < 0.5:
            raise ValueError("音频能量近乎恒定或静音")
        S = np.abs(librosa.stft(y, n_fft=512, hop_length=hop, center=True))
        freqs = librosa.fft_frequencies(sr=sr, n_fft=512)
        power = S * S
        cent = (S * freqs[:, None]).sum(axis=0) / np.maximum(S.sum(axis=0), 1e-9)
        band_pow = power[freqs >= 80].sum(axis=0) + 1e-12
        hf_ratio = power[freqs >= 3000].sum(axis=0) / band_pow
        onset = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    except Exception as e:  # noqa: BLE001
        return accent_tone_unavailable(f"音频声学特征提取失败：{type(e).__name__}: {e}", content_type=content_type, source=source, elapsed=time.time() - t0)

    n = int(min(len(db), len(cent), len(hf_ratio), len(onset), len(f0), len(pd), len(f1) if f1 is not None else len(db), len(f2) if f2 is not None else len(db)))
    if n < 40:
        return _not_applicable("有效音频帧不足，无法分窗分析。", source=source, content_type=content_type, elapsed=time.time() - t0)

    db = np.asarray(db[:n], dtype=float)
    rms = np.asarray(rms[:n], dtype=float)
    cent = np.asarray(cent[:n], dtype=float)
    hf_ratio = np.asarray(hf_ratio[:n], dtype=float)
    onset = np.asarray(onset[:n], dtype=float)
    f0 = np.asarray(f0[:n], dtype=float)
    pd = np.asarray(pd[:n], dtype=float)
    if f1 is not None and f2 is not None:
        f1 = np.asarray(f1[:n], dtype=float)
        f2 = np.asarray(f2[:n], dtype=float)
    else:
        f1 = np.full(n, np.nan)
        f2 = np.full(n, np.nan)

    midi = np.full(n, np.nan)
    ok_f0 = np.isfinite(f0) & (f0 > 0)
    midi[ok_f0] = 69.0 + 12.0 * np.log2(f0[ok_f0] / 440.0)
    noise_floor = float(np.percentile(db, 10))
    rms92 = float(np.percentile(rms, 92)) if n else 0.0
    gate = rms >= max(0.002, 0.03 * rms92)
    voiced = (pd >= 0.35) & np.isfinite(midi) & gate & (midi > 30.0) & (midi < 105.0)
    # 只有素材里确实存在明显低能量停顿（p10 < 0.20×p92）时，才把 p10 当作底噪并加 +6 dB 活跃门限；
    # 否则全程持续发声（如稳态长音/合成对照）里的 p10 只是演唱自身的弱段，不能当底噪。
    has_pause_floor = float(np.percentile(rms, 10)) < 0.20 * rms92
    if has_pause_floor and float(np.percentile(db, 90) - noise_floor) > float(T["active_above_noise_db"]):
        active = gate & (db > noise_floor + float(T["active_above_noise_db"]))
    else:
        active = gate
    voiced_s = float(voiced.sum()) * hop / sr
    if voiced_s < float(T["min_voiced_s"]) or int(voiced.sum()) < 30:
        return _not_applicable(
            f"有效浊音仅 {voiced_s:.2f} s（需 ≥{T['min_voiced_s']:.0f} s），无法检验口音/语气拟态的构音与发声支撑。",
            source=source, content_type=content_type,
            metrics={"analysis_seconds": round(dur, 2), "voiced_seconds": round(voiced_s, 2)},
            elapsed=time.time() - t0,
        )

    # 平滑音高（150 ms 盒式平滑）压制 4–8 Hz 常见颤音，只保留较慢的语气/腔调起伏。
    idx = np.where(voiced)[0]
    midi_f = np.interp(np.arange(n), idx, midi[idx])
    smooth_frames = 15
    pad = smooth_frames // 2
    midi_sm = np.convolve(np.pad(midi_f, (pad, pad), mode="edge"), np.ones(smooth_frames) / smooth_frames, mode="valid")[:n]

    bright = np.log2(np.maximum(cent, 50.0))
    # 构音细节：有效共振峰帧之间的相邻跳变
    formant_valid = voiced & np.isfinite(f1) & np.isfinite(f2) & (f1 > 220.0) & (f1 < 1100.0) & (f2 > 700.0) & (f2 < 2800.0)
    spd = np.full(n, np.nan)
    if n >= 2:
        pair = formant_valid[:-1] & formant_valid[1:]
        d1 = np.diff(f1)
        d2 = np.diff(f2)
        if np.any(pair):
            spd[:-1][pair] = np.clip(np.sqrt(d1[pair] ** 2 + d2[pair] ** 2), 0.0, 300.0)

    # 起音/咬字事件峰（平滑后找显著峰）
    onset_s = np.convolve(np.pad(onset, (2, 2), mode="edge"), np.ones(5) / 5.0, mode="valid")[:n]
    prom = max(0.05, float(np.std(onset_s)) * 0.35)
    peaks, _ = find_peaks(onset_s, prominence=prom, distance=10)

    win = int(round(T["window_s"] / T["frame_hop_s"]))
    step = int(round(T["window_step_s"] / T["frame_hop_s"]))
    rows: list[dict[str, Any]] = []
    for s in range(0, n - win + 1, step):
        sl = slice(s, s + win)
        v = voiced[sl]
        act = active[sl]
        if float(v.mean()) < float(T["min_window_voiced_frac"]) or float(act.mean()) < float(T["min_window_active_frac"]):
            continue
        if int(v.sum()) < int(T["min_window_voiced_frames"]):
            continue
        f0_span = _pct(midi_sm[sl][v], 95) - _pct(midi_sm[sl][v], 5)
        db_span = _pct(db[sl][act], 90) - _pct(db[sl][act], 10)
        bright_span = _pct(bright[sl][act], 90) - _pct(bright[sl][act], 10)
        p_pros = (
            0.40 * _clip01((f0_span - T["p_f0_start_st"]) / T["p_f0_full_st"])
            + 0.35 * _clip01((db_span - T["p_db_start_db"]) / T["p_db_full_db"])
            + 0.25 * _clip01((bright_span - T["p_bright_start_oct"]) / T["p_bright_full_oct"])
        )
        sv = spd[sl]
        sv = sv[np.isfinite(sv)]
        formant_ok = len(sv) >= int(T["a_min_formant_pairs"])
        n_on = int(np.sum((peaks >= s) & (peaks < s + win)))
        onset_rate = float(n_on) / max(1e-6, float(T["window_s"]))
        if formant_ok:
            spd_med = float(np.median(sv))
            fast_ratio = float(np.mean(sv > float(T["a_fast_step_hz"])))
            a_detail = (
                0.50 * _clip01((spd_med - T["a_formant_start_hz"]) / T["a_formant_full_hz"])
                + 0.30 * _clip01((fast_ratio - T["a_fast_start_frac"]) / T["a_fast_full_frac"])
                + 0.20 * _clip01((onset_rate - T["a_onset_start_rate"]) / T["a_onset_full_rate"])
            )
        else:
            spd_med = None
            fast_ratio = None
            hf_std = float(np.std(hf_ratio[sl]))
            a_detail = (
                0.30 * _clip01((onset_rate - T["a_onset_start_rate"]) / T["a_onset_full_rate"])
                + 0.20 * _clip01(hf_std / 0.08)
            )
        # 响度—亮度相关（仅高动态窗使用）
        if int(act.sum()) >= 20 and float(np.std(db[sl][act])) > 1e-6 and float(np.std(bright[sl][act])) > 1e-6:
            rho = float(np.corrcoef(db[sl][act], bright[sl][act])[0, 1])
        else:
            rho = 0.0
        rows.append({
            "start": round(s * T["frame_hop_s"], 2),
            "end": round((s + win) * T["frame_hop_s"], 2),
            "t": round((s + win / 2.0) * T["frame_hop_s"], 2),
            "prosody": float(p_pros), "articulation": float(a_detail),
            "f0_span_st": float(f0_span), "db_span_db": float(db_span), "bright_span_oct": float(bright_span),
            "formant_ok": bool(formant_ok), "spd_med": spd_med, "fast_ratio": fast_ratio,
            "onset_rate": onset_rate, "rho_db_bright": rho,
        })

    if len(rows) < int(T["min_valid_windows"]):
        return _not_applicable(
            f"有效演唱窗仅 {len(rows)} 个（需 ≥{int(T['min_valid_windows'])} 个 0.5 s 窗），无法检验口音/语气拟态耦合。",
            source=source, content_type=content_type,
            metrics={"analysis_seconds": round(dur, 2), "valid_windows": len(rows), "voiced_seconds": round(voiced_s, 2)},
            elapsed=time.time() - t0,
        )

    n_rows = len(rows)
    valid_s = n_rows * float(T["window_step_s"])
    formant_ratio = float(np.mean([1.0 if r["formant_ok"] else 0.0 for r in rows]))
    P = np.array([r["prosody"] for r in rows], dtype=float)
    A = np.array([r["articulation"] for r in rows], dtype=float)
    DBSPAN = np.array([r["db_span_db"] for r in rows], dtype=float)
    BRSPAN = np.array([r["bright_span_oct"] for r in rows], dtype=float)
    RHO = np.array([r["rho_db_bright"] for r in rows], dtype=float)
    p_med = _pct(P, 50); p90 = _pct(P, 90)
    a_med = _pct(A, 50); a_low = _pct(A, 10)
    hp = P >= T["compare_high_prosody"]
    lp = P <= T["compare_low_prosody"]
    a_hi = _pct(A[hp], 50) if int(hp.sum()) >= 2 else None
    a_lo = _pct(A[lp], 50) if int(lp.sum()) >= 2 else None
    delta_a = (a_hi - a_lo) if (a_hi is not None and a_lo is not None) else None
    high_p_s = float(hp.sum()) * float(T["window_step_s"])

    dec_flags = (P >= T["high_prosody"]) & (A <= T["low_articulation"])
    dec_n = int(dec_flags.sum())
    dec_s = dec_n * float(T["window_step_s"])
    dec_ratio = dec_s / max(valid_s, 1e-6)

    hd_flags = DBSPAN >= T["high_db_span"]
    hd_n = int(hd_flags.sum())
    hd_s = hd_n * float(T["window_step_s"])
    effort_dec_flags = hd_flags & (
        (BRSPAN < T["bright_very_low_oct"])
        | ((BRSPAN < T["bright_low_oct"]) & (np.abs(RHO) < T["bright_corr_abs_max"]))
    )
    eff_n = int(effort_dec_flags.sum())
    eff_s = eff_n * float(T["window_step_s"])
    eff_ratio = eff_s / max(hd_s, 1e-6)
    med_abs_rho_hd = float(np.median(np.abs(RHO[hd_flags]))) if hd_n else None
    med_brspan_hd = float(np.median(BRSPAN[hd_flags])) if hd_n else None
    dec_P_med = float(np.median(P[dec_flags])) if dec_n else None
    dec_A_med = float(np.median(A[dec_flags])) if dec_n else None
    eff_dbspan_med = float(np.median(DBSPAN[effort_dec_flags])) if eff_n else None
    eff_brspan_med = float(np.median(BRSPAN[effort_dec_flags])) if eff_n else None
    eff_abs_rho_med = float(np.median(np.abs(RHO[effort_dec_flags]))) if eff_n else None

    # ---------------- 分量 1：韵律—构音耦合 ----------------
    s1_available = bool(p90 >= T["min_prosody_p90"])
    s1 = None
    s1_counter = False
    s1_counter_note = ""
    if s1_available:
        raw1 = 50.0
        if dec_s >= 2.50:
            raw1 += 24.0
        elif dec_s >= 1.50:
            raw1 += 16.0
        elif dec_s >= 0.80:
            raw1 += 9.0
        elif dec_s >= 0.40:
            raw1 += 3.0
        if dec_ratio >= T["dec_ratio_extreme"]:
            raw1 += 12.0
        elif dec_ratio >= T["dec_ratio_high"]:
            raw1 += 8.0
        elif dec_ratio >= T["dec_ratio_mid"]:
            raw1 += 4.0
        if dec_n and dec_P_med is not None and dec_A_med is not None:
            gap_med = float(dec_P_med - dec_A_med)
            if gap_med >= 0.45:
                raw1 += 4.0
            elif gap_med >= 0.35:
                raw1 += 2.0
        if a_med >= 0.65 and dec_ratio <= 0.05:
            raw1 -= 8.0
            s1_counter = True
            s1_counter_note = f"整体构音细节充足（中位 A={a_med:.2f}），未见成片「腔调足但咬字扁」"
        elif delta_a is not None and delta_a >= T["coupled_delta_by_sig"] and dec_ratio <= T["coupled_dec_ratio_cap"]:
            raw1 -= 8.0
            s1_counter = True
            s1_counter_note = f"语气越强咬字构音也同步增加（高韵律窗 A={a_hi:.2f} vs 低韵律窗 {a_lo:.2f}）"
        elif delta_a is not None and delta_a >= T["coupled_delta_by_id"] and dec_ratio <= T["coupled_dec_ratio_cap"]:
            raw1 -= 4.0
            s1_counter = True
            s1_counter_note = f"高韵律窗构音细节略高于低韵律窗（{a_hi:.2f} vs {a_lo:.2f}）"
        s1 = float(_clip(raw1, 5.0, 95.0))

    # ---------------- 分量 2：响度—发声力度耦合 ----------------
    s2_available = bool(hd_n >= int(T["min_high_dyn_windows"]))
    s2 = None
    s2_counter = False
    s2_counter_note = ""
    if s2_available:
        raw2 = 50.0
        if eff_s >= 2.00:
            raw2 += 24.0
        elif eff_s >= 1.20:
            raw2 += 16.0
        elif eff_s >= 0.70:
            raw2 += 9.0
        elif eff_s >= 0.35:
            raw2 += 3.0
        if eff_ratio >= T["eff_ratio_extreme"]:
            raw2 += 12.0
        elif eff_ratio >= T["eff_ratio_high"]:
            raw2 += 8.0
        elif eff_ratio >= T["eff_ratio_mid"]:
            raw2 += 4.0
        if eff_n and eff_dbspan_med is not None and eff_brspan_med is not None and eff_brspan_med < 0.08 and eff_dbspan_med >= 8.0:
            raw2 += 4.0
        if med_abs_rho_hd is not None and med_brspan_hd is not None and med_abs_rho_hd >= 0.40 and med_brspan_hd >= T["coupled_effort_bright_oct"]:
            raw2 -= 10.0
            s2_counter = True
            s2_counter_note = f"响度起伏伴随明显明亮度变化（中位亮度跨度 {med_brspan_hd:.2f} 倍频程，|r|={med_abs_rho_hd:.2f}）"
        elif med_abs_rho_hd is not None and med_brspan_hd is not None and med_abs_rho_hd >= 0.25 and med_brspan_hd >= T["coupled_effort_bright_oct"]:
            raw2 -= 6.0
            s2_counter = True
            s2_counter_note = f"响度与明亮度大体联动（中位亮度跨度 {med_brspan_hd:.2f} 倍频程，|r|={med_abs_rho_hd:.2f}）"
        s2 = float(_clip(raw2, 5.0, 95.0))

    if not s1_available and not s2_available:
        return _not_applicable(
            "表层韵律起伏不足（P90 < 0.55）且没有足够的响度动态窗（≥5 dB 少于 3 窗），接近平稳长音，无法检验口音/语气拟态耦合。",
            source=source, content_type=content_type,
            metrics={
                "analysis_seconds": round(dur, 2), "valid_windows": n_rows, "valid_seconds": round(valid_s, 2),
                "voiced_seconds": round(voiced_s, 2), "prosody_median": round(p_med, 3), "prosody_p90": round(p90, 3),
                "articulation_median": round(a_med, 3), "high_dynamic_windows": hd_n,
            },
            elapsed=time.time() - t0,
        )

    single_layer = not (s1_available and s2_available)
    if s1_available and s2_available:
        raw_total = 0.60 * float(s1) + 0.40 * float(s2)
    elif s1_available:
        raw_total = float(s1)
    else:
        raw_total = float(s2)

    conf = 0.66 + 0.18 * min(1.0, n_rows / 24.0) + (0.10 if formant_ratio >= 0.50 else 0.0)
    conf = float(_clip(conf, 0.66, 0.92))
    if single_layer:
        conf *= 0.85
    score = 50.0 + (raw_total - 50.0) * conf

    strong_gate = (raw_total >= T["strong_score"]) and (dec_s >= T["dec_strong_s"] or eff_s >= T["eff_strong_s"])
    weak_gate = (raw_total >= T["weak_score"]) and (dec_s >= T["dec_weak_s"] or eff_s >= T["eff_weak_s"])
    if strong_gate:
        verdict = "suspicious"
        tone = "ai"
        label = "口音—语气拟态脱耦（强旁证）"
        headline = "表层口音/语气腔调起伏很足，但底层咬字构音与发声力度没有同步跟上"
    elif weak_gate:
        verdict = "weak"
        tone = "ai_soft"
        label = "口音—语气拟态弱疑点"
        headline = "表层韵律与底层构音/发声出现局部脱耦，可能只是口音/语气滤镜"
        score = min(score, T["strong_cap"])
    else:
        if raw_total >= T["weak_score"]:
            score = min(score, T["weak_cap"])
        elif score > T["weak_cap"]:
            score = min(score, T["weak_cap"])
        if score <= T["natural_cap"] + 0.5 and (s1_counter or s2_counter):
            verdict = "natural"
            tone = "real"
            label = "未发现拟态脱耦（自然模式）"
            headline = "表层韵律起伏与咬字构音/发声力度大体同步，未检出成片脱耦"
        else:
            verdict = "normal"
            tone = "neutral"
            label = "口音—语气拟态处于常见范围"
            headline = "未检出足够强的口音—语气拟态脱耦，但不等同于真人"
    score = float(_clip(score, 5.0, 95.0))

    # ---------------- 合并事件与切片范围 ----------------
    events: list[dict[str, Any]] = []
    dec_ranges = _merge_flag_ranges(rows, dec_flags)
    eff_ranges = _merge_flag_ranges(rows, effort_dec_flags)
    dec_event_p = [r["prosody"] for r, f in zip(rows, dec_flags) if f]
    dec_event_a = [r["articulation"] for r, f in zip(rows, dec_flags) if f]
    eff_event_db = [r["db_span_db"] for r, f in zip(rows, effort_dec_flags) if f]
    eff_event_br = [r["bright_span_oct"] for r, f in zip(rows, effort_dec_flags) if f]
    dec_ev_p_med = float(np.median(dec_event_p)) if dec_event_p else None
    dec_ev_a_med = float(np.median(dec_event_a)) if dec_event_a else None
    eff_ev_db_med = float(np.median(eff_event_db)) if eff_event_db else None
    eff_ev_br_med = float(np.median(eff_event_br)) if eff_event_br else None
    for a, b in dec_ranges:
        events.append({
            "type": "prosody_articulation_decoupling",
            "label": "强语气起伏—咬字构音扁",
            "start": a, "end": b, "duration_s": round(b - a, 2), "time_range": [a, b],
            "prosody_median": round(dec_ev_p_med, 2) if dec_ev_p_med is not None else None,
            "articulation_median": round(dec_ev_a_med, 2) if dec_ev_a_med is not None else None,
            "detail": (
                f"该段表层韵律强烈（P 中位 {dec_ev_p_med:.2f}），但构音细节仅 {dec_ev_a_med:.2f}：音高/响度/明亮度大起大落，"
                "共振峰移动与起音密度却偏低，像腔调叠在一条平滑人声上。"
            ) if (dec_ev_p_med is not None and dec_ev_a_med is not None) else "",
        })
    for a, b in eff_ranges:
        events.append({
            "type": "effort_timbre_decoupling",
            "label": "响度大起伏—音色不随动",
            "start": a, "end": b, "duration_s": round(b - a, 2), "time_range": [a, b],
            "db_span_median": round(eff_ev_db_med, 1) if eff_ev_db_med is not None else None,
            "bright_span_median": round(eff_ev_br_med, 2) if eff_ev_br_med is not None else None,
            "detail": (
                f"该段响度跨度中位 {eff_ev_db_med:.1f} dB，但明亮度跨度仅 {eff_ev_br_med:.2f} 倍频程："
                "更像后级增益/音量包络在「演语气」，而非声门下压与共鸣带出的力度。"
            ) if (eff_ev_db_med is not None and eff_ev_br_med is not None) else "",
        })
    events.sort(key=lambda e: (-float(e.get("duration_s") or 0.0), float(e.get("start") or 0.0)))
    events = events[:12]

    # ---------------- 证据条目 ----------------
    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    if s1_available and float(s1) >= T["weak_score"] and dec_s >= T["dec_weak_s"]:
        gap_txt = ""
        if dec_P_med is not None and dec_A_med is not None:
            gap_txt = f"脱耦窗 P 中位 {dec_P_med:.2f} / A 中位 {dec_A_med:.2f}；"
        compare_txt = f"高韵律窗 A 中位 {a_hi:.2f}，低韵律窗 {a_lo:.2f}；" if (a_hi is not None and a_lo is not None) else ""
        for_ai.append({
            "key": "prosody_articulation_decoupling",
            "title": f"强韵律起伏缺少底层咬字构音支撑（累计 {dec_s:.1f} s）",
            "detail": (
                f"有效分析 {valid_s:.1f} s 中，{dec_s:.1f} s（{dec_ratio * 100:.0f}%）同时满足表层韵律 P≥{T['high_prosody']:.2f} "
                f"而构音细节 A≤{T['low_articulation']:.2f}；{gap_txt}{compare_txt}"
                "提示口音/语气可能只是叠在平滑人声轨上的宏观韵律表演，而不是由咬字动作自然带出。"
            ),
            "time_ranges": _top_ranges(dec_ranges, 3),
            "strength": round(float(_clip(0.30 + max(0.0, float(s1) - 50.0) / 50.0 + 0.10 * min(1.0, dec_ratio / 0.30), 0.25, 0.95)), 2),
        })
    if s2_available and float(s2) >= T["weak_score"] and eff_s >= T["eff_weak_s"]:
        eff_txt = ""
        if eff_brspan_med is not None and eff_abs_rho_med is not None and eff_dbspan_med is not None:
            eff_txt = f"脱耦窗响度跨度中位 {eff_dbspan_med:.1f} dB，亮度跨度仅 {eff_brspan_med:.2f} 倍频程，|r| 中位 {eff_abs_rho_med:.2f}；"
        for_ai.append({
            "key": "effort_timbre_decoupling",
            "title": f"响度大幅起伏但音色明亮度未联动（累计 {eff_s:.1f} s）",
            "detail": (
                f"高动态窗共 {hd_s:.1f} s，其中 {eff_s:.1f} s（{eff_ratio * 100:.0f}%）响度跨度 ≥{T['high_db_span']:.0f} dB，"
                f"但明亮度跨度很小且响度—亮度相关弱；{eff_txt}"
                "更像后级增益/自动化包络在造语气，而不是声门下压、声门闭合与共鸣变化带出的发声力度。"
            ),
            "time_ranges": _top_ranges(eff_ranges, 3),
            "strength": round(float(_clip(0.30 + max(0.0, float(s2) - 50.0) / 50.0 + 0.10 * min(1.0, eff_ratio / 0.30), 0.25, 0.95)), 2),
        })
    if s1_counter and delta_a is not None and delta_a >= T["coupled_delta_by_id"] and dec_ratio <= T["coupled_dec_ratio_cap"]:
        for_real.append({
            "key": "prosody_articulation_coupled",
            "title": "语气起伏与咬字构音同步变化",
            "detail": f"高韵律窗构音细节中位 {a_hi:.2f}，低韵律窗 {a_lo:.2f}（+{delta_a:.2f}）；未出现成片「腔调足但咬字扁」的脱耦。",
            "time_ranges": [],
            "strength": round(float(_clip(0.35 + max(0.0, 50.0 - float(s1)) / 40.0, 0.25, 0.8)), 2),
        })
    if s2_counter and dec_s < T["dec_weak_s"]:
        for_real.append({
            "key": "effort_timbre_coupled",
            "title": "响度起伏与发声明亮度联动",
            "detail": s2_counter_note + "；响度与发声力度大体同步，但压缩/EQ 也可能制造类似联动，不能反推真人。",
            "time_ranges": [],
            "strength": round(float(_clip(0.35 + max(0.0, 50.0 - float(s2)) / 40.0, 0.25, 0.8)), 2),
        })

    # ---------------- 指标与卡片 ----------------
    metrics: dict[str, Any] = {
        "analysis_seconds": round(dur, 2),
        "source": source,
        "content_type": content_type,
        "valid_windows": n_rows,
        "valid_seconds": round(valid_s, 2),
        "voiced_seconds": round(voiced_s, 2),
        "formant_window_ratio": round(formant_ratio, 3),
        "prosody_median": round(p_med, 3),
        "prosody_p90": round(p90, 3),
        "articulation_median": round(a_med, 3),
        "articulation_p10": round(a_low, 3),
        "articulation_high_prosody_median": round(a_hi, 3) if a_hi is not None else None,
        "articulation_low_prosody_median": round(a_lo, 3) if a_lo is not None else None,
        "articulation_delta": round(delta_a, 3) if delta_a is not None else None,
        "high_prosody_seconds": round(high_p_s, 2),
        "decoupled_windows": dec_n,
        "decoupled_seconds": round(dec_s, 2),
        "decoupled_ratio": round(dec_ratio, 3),
        "decoupled_prosody_median": round(dec_P_med, 3) if dec_P_med is not None else None,
        "decoupled_articulation_median": round(dec_A_med, 3) if dec_A_med is not None else None,
        "high_dynamic_windows": hd_n,
        "high_dynamic_seconds": round(hd_s, 2),
        "effort_decoupled_windows": eff_n,
        "effort_decoupled_seconds": round(eff_s, 2),
        "effort_decoupled_ratio": round(eff_ratio, 3),
        "median_abs_db_bright_rho_high_dyn": round(med_abs_rho_hd, 3) if med_abs_rho_hd is not None else None,
        "median_bright_span_high_dyn_oct": round(med_brspan_hd, 3) if med_brspan_hd is not None else None,
        "effort_decoupled_db_span_median": round(eff_dbspan_med, 2) if eff_dbspan_med is not None else None,
        "effort_decoupled_bright_span_median": round(eff_brspan_med, 3) if eff_brspan_med is not None else None,
        "effort_decoupled_abs_rho_median": round(eff_abs_rho_med, 3) if eff_abs_rho_med is not None else None,
        "component_scores": {"prosody_articulation": round(float(s1), 1) if s1 is not None else None,
                             "prosody_effort": round(float(s2), 1) if s2 is not None else None},
        "single_layer": bool(single_layer),
        "score_raw": round(float(raw_total), 1),
        "confidence": round(conf, 3),
        "formant_error": formant_error,
    }

    components: list[dict[str, Any]] = []
    if s1_available:
        w1 = 0.60 if not single_layer else 1.0
        if dec_n:
            c1_head = f"发现 {dec_n} 窗（{dec_s:.2f} s）强语气起伏而咬字构音扁"
            c1_detail = (
                f"P≥{T['high_prosody']:.2f} 且 A≤{T['low_articulation']:.2f}；占有效窗 {dec_ratio * 100:.0f}%；"
                f"脱耦窗 P 中位 {dec_P_med:.2f} / A 中位 {dec_A_med:.2f}。"
            ) if (dec_P_med is not None and dec_A_med is not None) else ""
        else:
            c1_head = "未发现成片「腔调足但咬字构音扁」的脱耦"
            c1_detail = (
                f"整体构音细节中位 A={a_med:.2f}；高韵律窗 {a_hi:.2f} vs 低韵律窗 {a_lo:.2f}。"
                if (a_hi is not None and a_lo is not None)
                else f"整体构音细节中位 A={a_med:.2f}。"
            )
        components.append({
            "key": "prosody_articulation", "name": "韵律—构音耦合", "weight": w1,
            "score": round(float(s1), 1), "weighted": round(w1 * float(s1), 1),
            "headline": c1_head, "detail": c1_detail + "测量的是声学耦合，不识别口音/情绪/歌词。",
        })
    if s2_available:
        w2 = 0.40 if not single_layer else 1.0
        if eff_n:
            c2_head = f"发现 {eff_n} 窗（{eff_s:.2f} s）响度大起伏而音色亮度不随动"
            c2_detail = (
                f"高动态窗 {hd_s:.1f} s 中占 {eff_ratio * 100:.0f}%；"
                f"脱耦窗响度跨度中位 {eff_dbspan_med:.1f} dB，亮度跨度仅 {eff_brspan_med:.2f} 倍频程。"
            ) if (eff_dbspan_med is not None and eff_brspan_med is not None) else ""
        else:
            c2_head = "响度起伏与明亮度/发声力度大体联动"
            c2_detail = (
                f"高动态窗 {hd_s:.1f} s：中位亮度跨度 {med_brspan_hd:.2f} 倍频程，响度—亮度 |r| 中位 {med_abs_rho_hd:.2f}。"
                if (med_brspan_hd is not None and med_abs_rho_hd is not None)
                else ""
            )
        components.append({
            "key": "prosody_effort", "name": "响度—发声力度耦合", "weight": w2,
            "score": round(float(s2), 1), "weighted": round(w2 * float(s2), 1),
            "headline": c2_head, "detail": c2_detail + "只作发声力度代理，不是声带或肺功能测量。",
        })

    cards: list[dict[str, str]] = [
        {"label": "有效演唱窗", "value": f"{n_rows} 窗 / {valid_s:.1f} s",
         "hint": "0.5 s 窗、0.25 s 步长；浊音≥50%、活跃≥60%；仅分析前 60 秒，重叠窗累计时长不等于视频时长"},
        {"label": "表层韵律起伏 P", "value": f"中位 {p_med:.2f} · P90 {p90:.2f}",
         "hint": "0.40×平滑音高跨度 + 0.35×响度跨度 + 0.25×谱质心明亮度跨度（0–1）；不识别口音或情绪"},
        {"label": "韵律—构音脱耦", "value": f"{dec_s:.2f} s · {dec_ratio * 100:.0f}%（{dec_n} 窗）",
         "hint": f"P≥{T['high_prosody']:.2f} 且构音 A≤{T['low_articulation']:.2f}；构音 = 共振峰移动速度 50% + 快速过渡 30% + 起音密度 20%"},
        {"label": "响度—音色联动", "value": (f"脱耦 {eff_s:.2f} s / 高动态 {hd_s:.1f} s" if hd_n else "无 ≥5 dB 高动态窗"),
         "hint": "高动态窗（响度跨度≥5 dB）中亮度跨度<0.12 倍频程，或亮度<0.25 且 |r|<0.30；只作力度代理"},
        {"label": "口音—语气拟态旁证", "value": f"指数 {score:.0f}/100 · {label}",
         "hint": "≥64 且满足独立时长门槛为强疑点；56–63.5 且满足时长门槛为弱疑点；只作旁证，不改综合 AI 概率"},
    ]

    summary = (
        f"已分析前 {dur:.1f} s：有效演唱窗 {n_rows} 个（步长累计 {valid_s:.1f} s），"
        f"表层韵律 P 中位 {p_med:.2f} / P90 {p90:.2f}，构音细节 A 中位 {a_med:.2f}；"
        f"韵律—构音脱耦累计 {dec_s:.2f} s（{dec_ratio * 100:.0f}%），"
        f"响度—音色脱耦 {eff_s:.2f} s / 高动态 {hd_s:.1f} s（{eff_ratio * 100:.0f}%）；"
        f"综合旁证指数 {score:.0f}/100（{label}）。高级 AI 可模仿口音和语气，本模块不识别口音/情绪/歌词，"
        "只检查表层韵律是否有底层咬字构音与发声力度支撑；只作旁证，不改综合 AI 概率。"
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
        "components": components,
        "events": events,
        "metrics": metrics,
        "metrics_cards": cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": _default_caveats()},
        "elapsed_seconds": round(time.time() - t0, 2),
    }


def _default_caveats() -> list[str]:
    return [
        "本模块不识别口音、方言、情绪、语气词或歌词，只计算「表层韵律起伏」与「共振峰/起音构音细节」「响度—明亮度联动」的声学耦合；没有检出脱耦不能证明是真唱，更不能证明没有 AI 模仿口音或语气。",
        "高级歌声克隆模型可以把构音与韵律一起模仿好；反过来，气声唱法、长音为主的抒情慢歌、说唱/念白、刻意保持统一音色、强压缩/限制器、EQ/响度自动化与混音后期，也会让真人呈现低构音细节或弱响度—音色联动。",
        "Demucs 分离人声、降噪、去齿音、混响、低码率、伴奏/和声串入与 16 kHz 分析带宽都会削弱辅音/共振峰/明亮度动态；分离人声轨上的结果需对照原始混音与未剪辑原文件。",
        "有效窗按 0.5 s 窗、0.25 s 步长重叠统计，报告的「有效秒数/脱耦秒数」是重叠窗累计的步长估计，不等于原视频连续时长；仅分析前 60 秒。",
        "共振峰由 LPC 从 16 kHz 人声估计，不是核磁/超声构音测量；起音峰是频谱通量代理，不能区分咬字、伴奏瞬态与修音伪影。",
        "本模块只作可解释旁证：不改写 AV 五分量、声画置信度、综合 AI 概率、同曲五维评分与任何判决阈值；所有可疑区间必须回放原文件切片人工核对。",
    ]


def _merge_flag_ranges(rows: list[dict[str, Any]], flags: np.ndarray, *, join_gap_s: float = 0.26) -> list[tuple[float, float]]:
    """把重叠窗标志合并成连续区间（秒）。"""
    ranges: list[list[float]] = []
    for r, ok in zip(rows, flags):
        if not ok:
            continue
        a = float(r["start"])
        b = float(r["end"])
        if ranges and a <= ranges[-1][1] + join_gap_s:
            ranges[-1][1] = max(ranges[-1][1], b)
        else:
            ranges.append([a, b])
    return [(round(a, 2), round(b, 2)) for a, b in ranges]


def _top_ranges(ranges: list[tuple[float, float]], k: int) -> list[list[float]]:
    ordered = sorted(ranges, key=lambda ab: (-(ab[1] - ab[0]), ab[0]))[:k]
    return [[round(float(a), 2), round(float(b), 2)] for a, b in ordered]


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