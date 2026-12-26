"""口腔状态—发声开口一致性旁证（Oral Opening vs Vocal Demand）。

科学假设（可反驳）：
- 洪亮、明亮、音高较高的发声需要更大的口腔/下颌开口与更充分的口腔内空间；
  若音轨持续呈现高响度/高明亮度/高音，画面里的内唇开口面积、内唇间距与下颌张开度
  却长期很小（嘴几乎不张、内口腔没有打开），则提示「口腔状态没有按发声需要打开」，
  例如舌体拱起遮挡内口腔、或画面口型与音轨不同源（对口型/预录）。
- MediaPipe Face Landmarker 478 点**不包含舌头关键点**，本模块不能直接看见舌头，
  也不能做构音诊断；只能从内唇轮廓围成的可见开口面积（iaper）、内唇间距（gap / IOD）
  与下颌张开 blendshape（jawOpen）近似「可见开口度」，再与声学需求对照。

证据边界：
- 手持麦克风/手部遮挡下唇与下巴、侧脸、低头、胡须/口罩、美颜滤镜、低分辨率、
  15 fps 抽帧都会让开口度被低估；
- 轻声、假声/头声、哼鸣、鼻音、闭口音（m/b/p）、说唱、伴奏/和声串入人声轨、
  整体音画偏移、镜头切换都可能造成假失配或漏检；
- 只作可解释旁证，不直接改写综合 AI 概率，也不单独定性。
"""
from __future__ import annotations

import math
import time
from typing import Any

import numpy as np
from scipy.stats import spearmanr

ORAL_THRESHOLDS: dict[str, float] = {
    "demand_quantile": 0.70,      # 声学需求前 30% 视为“洪亮/高亮/高音需求帧”
    "active_floor_offset_db": 6.0,
    "active_floor_abs_db": -36.0,
    "closed_gap": 0.035,          # 内唇间距 / 眼距 < 0.035 视为嘴几乎未张开
    "closed_gap_no_blend": 0.030,
    "closed_jaw_open": 0.18,      # jawOpen blendshape < 0.18 视为下颌几乎未打开
    "closed_jaw_no_blend": 0.12,
    "closed_iaper_pct": 35.0,     # 内唇开口面积低于本人有声帧的 35 分位
    "merge_gap_s": 0.12,
    "event_min_s": 0.20,
    "mismatch_min_s": 0.50,
    "extreme_gap": 0.020,
    "extreme_jaw": 0.080,
    "extreme_min_s": 0.40,
    "weak_ratio": 0.18,
    "strong_ratio": 0.30,
    "severe_ratio": 0.45,
    "weak_score": 56.0,
    "strong_score": 62.0,
}

# 权重（0–100 失配倾向，50=中性）
W_OPEN_RESPONSE = 0.60
W_OPEN_COUPLING = 0.40


def oral_unavailable(reason: str, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "unavailable",
        "label": "口腔状态：不可用",
        "tone": "neutral",
        "headline": "口腔状态—发声开口一致性分析不可用",
        "summary": reason,
        "score": None,
        "components": [],
        "metrics": {},
        "metrics_cards": [],
        "events": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": [reason]},
        "elapsed_seconds": round(elapsed, 2),
    }


def _zscore_active(x: np.ndarray, active: np.ndarray) -> np.ndarray:
    out = np.full(len(x), np.nan, dtype=float)
    v = x[active]
    if v.size == 0 or not np.isfinite(v).any():
        return out
    m = float(np.nanmean(v))
    s = float(np.nanstd(v))
    out[active] = (v - m) / (s + 1e-9)
    out[~active & np.isfinite(x)] = (x[~active & np.isfinite(x)] - m) / (s + 1e-9)
    return out


def _runs(mask: np.ndarray, fps: float, merge_gap_s: float, min_s: float) -> list[tuple[int, int]]:
    """把布尔序列转成 (start_idx, end_idx_exclusive) 连续段，合并小间隙并过滤过短段。"""
    idx = np.flatnonzero(mask)
    if idx.size == 0:
        return []
    max_gap = max(1, int(round(merge_gap_s * fps)))
    min_len = max(1, int(round(min_s * fps)))
    runs: list[list[int]] = []
    s = p = int(idx[0])
    for i in idx[1:]:
        i = int(i)
        if i - p <= max_gap + 1:
            p = i
        else:
            runs.append([s, p + 1])
            s = p = i
    runs.append([s, p + 1])
    return [(a, b) for a, b in runs if (b - a) >= min_len]


def _safe_med(x: np.ndarray, mask: np.ndarray) -> float | None:
    v = x[mask & np.isfinite(x)]
    return round(float(np.median(v)), 4) if v.size else None


def _safe_pct(x: np.ndarray, mask: np.ndarray, p: float) -> float | None:
    v = x[mask & np.isfinite(x)]
    return round(float(np.percentile(v, p)), 4) if v.size else None


def analyze_oral_state(
    t: np.ndarray,
    fps: float,
    db_g: np.ndarray,
    cent_g: np.ndarray,
    midi_g: np.ndarray,
    voiced_g: np.ndarray,
    gap: np.ndarray,
    iaper: np.ndarray,
    jaw_open: np.ndarray | None,
    noise_floor_db: float,
    *,
    elapsed: float = 0.0,
) -> dict[str, Any]:
    """在统一时间网格上评估「洪亮/高亮发声需求」与「可见内口腔开口度」是否匹配。

    参数（均为同一时间网格、等长数组）：
    - db_g: 人声 RMS 能量（dBFS）；cent_g: 谱质心（Hz）；midi_g: 基频（MIDI，无效为 NaN）
    - voiced_g: 浊音/有声掩码；gap: 内唇间距/眼距；iaper: 内唇轮廓面积/脸宽²
    - jaw_open: MediaPipe jawOpen blendshape（无 blendshape 时可为 None 或含 NaN）
    """
    t0 = time.time()
    th = ORAL_THRESHOLDS
    t = np.asarray(t, dtype=float)
    n = len(t)
    fps = float(max(1.0, fps))
    db = np.asarray(db_g, dtype=float)
    cent = np.asarray(cent_g, dtype=float)
    midi = np.asarray(midi_g, dtype=float)
    voiced = np.asarray(voiced_g, dtype=bool)
    gap = np.asarray(gap, dtype=float)
    iaper = np.asarray(iaper, dtype=float)
    jaw = np.full(n, np.nan, dtype=float) if jaw_open is None else np.asarray(jaw_open, dtype=float)
    if n < 8:
        return oral_unavailable("有效时间网格过短，无法评估口腔状态。", time.time() - t0)
    has_jaw = bool(np.isfinite(jaw).sum() >= max(8, int(0.5 * fps)))
    mouth_ok = np.isfinite(gap) & np.isfinite(iaper)
    active = (
        voiced & mouth_ok & np.isfinite(db) & np.isfinite(cent) & np.isfinite(midi)
        & (db > float(noise_floor_db) + th["active_floor_offset_db"])
        & (db > th["active_floor_abs_db"])
    )
    min_active = max(30, int(round(2.5 * fps)))
    if int(active.sum()) < min_active:
        return oral_unavailable(
            f"有效有声且人脸可见的配对帧不足（{int(active.sum())} 帧，需要 ≥{min_active} 帧），无法评估口腔状态。",
            time.time() - t0,
        )

    # 1) 声学“发声需求”：响度 45% + 明亮度（log2 谱质心）30% + 音高 25%，只在有声帧内标准化
    bright = np.log2(np.maximum(cent, 50.0))
    z_db = _zscore_active(db, active)
    z_br = _zscore_active(bright, active)
    z_midi = _zscore_active(midi, active)
    demand = 0.45 * z_db + 0.30 * z_br + 0.25 * z_midi
    demand[~np.isfinite(demand)] = np.nan
    d_vals = demand[active]
    d_p70 = float(np.percentile(d_vals, th["demand_quantile"] * 100.0))
    db_p65 = float(np.percentile(db[active], 65.0))
    br_p65 = float(np.percentile(bright[active], 65.0))
    pick = (z_db >= 0.35) | (z_br >= 0.35) | (z_midi >= 0.35)
    high = active & (demand >= d_p70) & pick
    if int(high.sum()) < max(20, int(round(1.2 * fps))):
        high = active & (demand >= d_p70)
    low = active & ~high

    # 2) 可见内口腔开口度：内唇间距、内唇开口面积、下颌张开（若可用）
    z_gap = _zscore_active(gap, active)
    z_ia = _zscore_active(iaper, active)
    if has_jaw:
        # jawOpen 可能只在部分帧有值；缺失时用 0 会低估，因此对该分量按 0.20 低权重回退到 gap/iaper
        jaw_active = active & np.isfinite(jaw)
        z_jaw = _zscore_active(jaw, jaw_active)
        oral_open = np.nanmean(np.vstack([z_gap, z_ia, z_jaw]), axis=0)
    else:
        jaw_active = np.zeros(n, dtype=bool)
        z_jaw = np.full(n, np.nan)
        oral_open = np.nanmean(np.vstack([z_gap, z_ia]), axis=0)

    open_hi = float(np.nanmedian(oral_open[high])) if np.isfinite(oral_open[high]).any() else 0.0
    open_lo = float(np.nanmedian(oral_open[low])) if np.isfinite(oral_open[low]).any() else 0.0
    delta_open = open_hi - open_lo
    rho, p_val, n_corr = None, None, 0
    okc = active & np.isfinite(oral_open) & np.isfinite(demand)
    if int(okc.sum()) >= 30 and float(np.nanstd(oral_open[okc])) > 1e-6 and float(np.nanstd(demand[okc])) > 1e-6:
        res = spearmanr(demand[okc], oral_open[okc])
        rho, p_val = float(res.statistic), float(res.pvalue)
        n_corr = int(okc.sum())

    # 3) 高需求帧中“嘴几乎未张开”的判定
    iaper_p35 = float(np.percentile(iaper[active], th["closed_iaper_pct"]))
    gap_thr = th["closed_gap"] if has_jaw else th["closed_gap_no_blend"]
    if has_jaw:
        jaw_closed = np.where(np.isfinite(jaw), jaw < th["closed_jaw_open"], gap < th["closed_gap_no_blend"])
    else:
        jaw_closed = gap < th["closed_gap_no_blend"]
    nearly_closed = mouth_ok & (gap < gap_thr) & jaw_closed & (iaper < iaper_p35)
    # 仅在“高需求帧”上统计口腔闭合失配
    mismatch_high = high & nearly_closed

    # 4) 可疑事件：高需求且嘴几乎未张开
    bad_runs = _runs(mismatch_high, fps, th["merge_gap_s"], th["event_min_s"])
    events: list[dict[str, Any]] = []
    for a, b in bad_runs:
        seg = slice(a, b)
        events.append({
            "start": round(float(t[a]), 2),
            "end": round(float(t[min(b, n - 1)]), 2),
            "duration": round(float((b - a) / fps), 2),
            "frames": int(b - a),
            "mean_db": round(float(np.nanmean(db[seg])), 1),
            "mean_centroid_hz": round(float(np.nanmean(cent[seg])), 0),
            "mean_midi": round(float(np.nanmean(midi[seg])), 1),
            "mean_gap": round(float(np.nanmean(gap[seg])), 4),
            "mean_iaper": round(float(np.nanmean(iaper[seg])), 5),
            "mean_jaw_open": round(float(np.nanmean(jaw[seg])), 3) if has_jaw else None,
        })
    events.sort(key=lambda e: e["duration"], reverse=True)
    # 合并重叠/相邻事件（允许 0.25 s 间隔）用于时间范围与时长统计
    spans: list[list[float]] = []
    for e in sorted(events, key=lambda e: e["start"]):
        if spans and e["start"] <= spans[-1][1] + 0.25:
            spans[-1][1] = max(spans[-1][1], e["end"])
        else:
            spans.append([e["start"], e["end"]])
    total_mismatch_s = float(int(mismatch_high.sum()) / fps)
    events_s = float(sum(max(0.0, b - a) for a, b in spans))
    frames_bad = int(mismatch_high.sum())
    high_n = max(1, int(high.sum()))
    ratio = float(frames_bad / high_n)
    # 极端闭合：gap < 0.02 且 jawOpen 很小（或不可用时仅 gap）
    if has_jaw:
        extreme_closed = mismatch_high & (gap < th["extreme_gap"]) & np.where(np.isfinite(jaw), jaw < th["extreme_jaw"], True)
    else:
        extreme_closed = mismatch_high & (gap < th["extreme_gap"])
    extreme_s = float(extreme_closed.sum() / fps)

    # 5) 分量与评分
    # 5a) 洪亮/高亮发声时开口响应（0–100 失配倾向）
    open_resp = 50.0
    if total_mismatch_s >= th["mismatch_min_s"]:
        if ratio >= th["severe_ratio"]:
            open_resp += 28.0
        elif ratio >= th["strong_ratio"]:
            open_resp += 20.0
        elif ratio >= th["weak_ratio"]:
            open_resp += 10.0
        elif ratio >= 0.10:
            open_resp += 4.0
        if extreme_s >= th["extreme_min_s"] and ratio >= 0.10:
            open_resp += 6.0
    # 若高需求时开口度明显大于其余帧，则说明整体有随发声张口的响应，保守回调
    healthy_response = (delta_open >= 0.15 and ratio <= 0.12) or (delta_open >= 0.25 and ratio <= 0.22)
    if healthy_response:
        open_resp -= 12.0 if ratio <= 0.08 else 7.0
    open_resp = float(np.clip(open_resp, 5.0, 95.0))

    # 5b) 开口度—发声需求耦合（0–100 失配倾向）
    coupling = 50.0
    if rho is not None and p_val is not None:
        if rho <= -0.10 and p_val < 0.05:
            coupling += 16.0
        elif rho <= 0.05 and total_mismatch_s >= th["mismatch_min_s"] and delta_open <= 0.05:
            coupling += 10.0
        elif rho >= 0.30 and p_val < 0.01:
            coupling -= 12.0
        elif rho >= 0.15 and p_val < 0.05:
            coupling -= 6.0
    if total_mismatch_s >= 0.4 and delta_open <= 0.05:
        coupling += 6.0
    coupling = float(np.clip(coupling, 5.0, 95.0))

    score = float(np.clip(W_OPEN_RESPONSE * open_resp + W_OPEN_COUPLING * coupling, 5.0, 95.0))

    # 6) 状态、标题与摘要
    span_txt = "、".join(f"{a:.1f}–{b:.1f} s" for a, b in spans[:4]) or "无"
    med_db_hi = _safe_med(db, high)
    med_cent_hi = _safe_pct(cent, high, 50.0)
    med_midi_hi = _safe_pct(midi, high, 50.0)
    med_gap_hi = _safe_med(gap, high)
    med_iaper_hi = _safe_pct(iaper, high, 50.0)
    med_jaw_hi = _safe_med(jaw, high) if has_jaw else None
    med_gap_all = _safe_pct(gap, active, 50.0)
    med_gap_p75 = _safe_pct(gap, active, 75.0)

    if total_mismatch_s < th["mismatch_min_s"] or ratio < 0.10:
        mismatch_note = (
            f"高需求帧 {high_n} 个（占有效有声帧 {high_n / max(1, int(active.sum())) * 100:.0f}%）中，"
            f"口型几乎未张开仅 {frames_bad} 帧（{ratio * 100:.1f}%，约 {total_mismatch_s:.2f} s），未达到持续失配阈值。"
        )
    else:
        mismatch_note = (
            f"高需求帧 {high_n} 个（响度、明亮度、音高合成需求前 30%）中，有 {frames_bad} 个"
            f"（{ratio * 100:.1f}%，累计约 {total_mismatch_s:.2f} s）画面内唇间距 < {gap_thr:.3f} 眼距、"
            f"{'下颌张开度 < ' + format(th['closed_jaw_open'], '.2f') + '、' if has_jaw else ''}"
            f"内唇开口面积低于本人有声帧第 35 百分位；与此同时这些帧人声仍达到中位 {med_db_hi} dB、"
            f"{med_cent_hi:.0f} Hz、MIDI {med_midi_hi:.1f}。"
        )
    summary = (
        mismatch_note
        + f" 高需求帧口腔开口相对其余帧的变化 Δz={delta_open:+.2f}；需求—开口 Spearman ρ="
        + ("—" if rho is None else f"{rho:+.2f}（p={p_val:.2g}，n={n_corr}）")
        + f"；可疑区间：{span_txt}。"
        + " 内唇开口与下颌张开只是可见开口的近似（MediaPipe 478 点不含舌头关键点）；舌体拱起遮挡内口腔会表现为开口不足，但手持麦遮挡、闭口音、假声/头声等也会造成假失配，须回放切片人工复核。"
    )

    if score >= th["strong_score"] and ratio >= 0.10:
        verdict, label, tone = "suspicious", "口腔开放度与洪亮发声不匹配", "ai"
        headline = "洪亮/高亮发声时内口腔开口持续不足（可能舌体遮挡或口型与音轨不同源）"
    elif score >= th["weak_score"] and total_mismatch_s >= th["mismatch_min_s"]:
        verdict, label, tone = "weak", "口腔—发声开口弱疑点", "ai_soft"
        headline = "部分洪亮/高亮发声时内口腔开口偏小（弱旁证）"
    elif score <= 44:
        verdict, label, tone = "natural", "口腔开口与发声需求较匹配", "real"
        headline = "洪亮/高亮发声时口腔开口随之增大，较符合真实发声状态"
    else:
        verdict, label, tone = "normal", "口腔—发声开口处于常见范围", "neutral"
        headline = "口腔开口与发声需求的关系处于常见范围"

    resp_hl = (
        f"高需求帧中 {ratio * 100:.1f}% 嘴几乎未张开（{total_mismatch_s:.2f} s）"
        if total_mismatch_s >= th["mismatch_min_s"] and ratio >= 0.10
        else "高需求帧中未见持续的口腔闭合失配"
    )
    resp_detail = (
        f"洪亮/高亮需求定义为 0.45×响度z + 0.30×明亮度(log2 谱质心)z + 0.25×音高z 的前 30% 有声帧；"
        f"“嘴几乎未张开”定义为内唇间距/眼距 < {gap_thr:.3f}"
        + (f"、jawOpen < {th['closed_jaw_open']:.2f}" if has_jaw else "")
        + f" 且内唇开口面积低于本人有声帧第 35 百分位（{iaper_p35:.5f}）。"
        f"{mismatch_note}"
        "该指标只看可见开口度，不直接追踪舌头；可疑区间已给出时间范围，可回放证据切片复核。"
    )
    if healthy_response:
        resp_detail += " 由于高需求时开口度整体明显大于其余帧，按保守规则回调评分，避免把个别闭口音/换气帧当成失配。"
    cpl_hl = (
        f"口腔开口随发声需求变化：Δz={delta_open:+.2f}，ρ={rho:+.2f}" if rho is not None
        else f"高需求 vs 其余帧开口差 Δz={delta_open:+.2f}"
    )
    cpl_detail = (
        f"把内唇开口面积、内唇间距"
        + ("与下颌张开度" if has_jaw else "")
        + f" 标准化合成为可见开口度；高需求帧中位 z={open_hi:+.2f}，其余有声帧 z={open_lo:+.2f}，"
        f"Δz={delta_open:+.2f}。与发声需求的 Spearman ρ="
        + ("—" if rho is None else f"{rho:+.2f}（p={p_val:.2g}，n={n_corr}）")
        + "。真实演唱中响度/亮度/音高上升通常伴随更充分张口；若高需求时开口不增反降，"
        "提示口腔没有按发声需求打开。"
    )

    components = [
        {
            "key": "oral_high_demand_open", "name": "洪亮发声时的口腔开口响应",
            "weight": W_OPEN_RESPONSE, "score": round(open_resp, 1),
            "weighted": round(open_resp * W_OPEN_RESPONSE, 2),
            "level": ("ai" if open_resp >= 58 else ("real" if open_resp <= 42 else "neutral")),
            "headline": resp_hl, "detail": resp_detail,
        },
        {
            "key": "oral_opening_coupling", "name": "开口度随发声需求的变化",
            "weight": W_OPEN_COUPLING, "score": round(coupling, 1),
            "weighted": round(coupling * W_OPEN_COUPLING, 2),
            "level": ("ai" if coupling >= 58 else ("real" if coupling <= 42 else "neutral")),
            "headline": cpl_hl, "detail": cpl_detail,
        },
    ]

    # 7) 证据与时间范围
    peak_idx = int(np.nanargmax(demand)) if np.isfinite(demand).any() else 0
    tp_peak = float(t[peak_idx])
    peak_range = [round(max(float(t[0]), tp_peak - 2.0), 2), round(min(float(t[-1]), tp_peak + 5.0), 2)]

    time_ranges = [[round(a, 2), round(b, 2)] for a, b in spans[:6]]
    if not time_ranges and frames_bad > 0:
        loose = _runs(mismatch_high, fps, th["merge_gap_s"], 0.05)
        time_ranges = [[round(float(t[a]), 2), round(float(t[min(b, n - 1)]), 2)] for a, b in loose[:6]]
    if not time_ranges and n:
        time_ranges = [peak_range]
    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    if score >= th["weak_score"] and total_mismatch_s >= th["mismatch_min_s"] and ratio >= 0.10:
        _st = min(0.90, 0.50 + ratio + (0.10 if extreme_s >= th["extreme_min_s"] else 0.0))
        for_ai.append({
            "key": "oral_high_demand_closed",
            "title": f"洪亮/高亮发声时口腔开口不足（高需求帧 {ratio * 100:.0f}% 嘴几乎未张开，累计约 {total_mismatch_s:.1f} s）",
            "detail": resp_detail + " " + cpl_detail + f" 可疑区间：{span_txt}。",
            "strength": round(_st, 2),
            "time_ranges": time_ranges,
        })
        if coupling >= 58:
            for_ai.append({
                "key": "oral_coupling_weak",
                "title": f"口腔开口未随发声需求增大（Δz={delta_open:+.2f}，ρ={'—' if rho is None else f'{rho:+.2f}'}）",
                "detail": cpl_detail,
                "strength": round(min(0.80, abs(coupling - 50) / 50.0), 2),
                "time_ranges": time_ranges,
            })
    elif score <= 44:
        for_real.append({
            "key": "oral_open_response_natural",
            "title": f"洪亮/高亮发声时口腔开口随之增大（Δz={delta_open:+.2f}，高需求失配 {ratio * 100:.1f}%）",
            "detail": resp_detail + " " + cpl_detail,
            "strength": round(min(0.45, 0.25 + max(0.0, delta_open) * 0.1), 2),
            "time_ranges": [peak_range],
        })
    for_ai.sort(key=lambda x: x.get("strength", 0), reverse=True)
    for_real.sort(key=lambda x: x.get("strength", 0), reverse=True)

    caveats = [
        "MediaPipe Face Landmarker 478 点不包含舌头关键点：本模块不能直接看见舌头或做构音诊断，"
        "「内口腔开口度」由内唇轮廓面积、内唇间距与下颌张开 blendshape（jawOpen）近似；"
        "舌体拱起遮挡内口腔会表现为可见开口不足，但反过来开口不足也可能来自遮挡、闭口音或抽帧。",
        "手持麦克风/手部遮挡下唇与下巴、侧脸、低头、胡须/口罩、美颜滤镜、低分辨率、15 fps 抽帧都会低估开口度，"
        "导致「嘴没张开」的假失配；必须先看原始视频是否遮挡。",
        "轻声、假声/头声、哼鸣、鼻音、闭口音（m/b/p）、快速咬字、说唱、方言、对前半句口型、镜头切换、"
        "伴奏/和声串入人声轨与整体音画偏移，都可能造成假失配或漏检；片段太短（有效配对 < 2.5 s）时不给结论。",
        "本模块只作可解释旁证，不改写 AV 五分量、声画置信度与综合 AI 概率，也不单独定性 AI 假唱；"
        "请回放对应时间区间的视频/音频切片，结合口型遮挡、发声状态与人工听审复核。",
    ]

    metrics = {
        "active_frames": int(active.sum()),
        "high_demand_frames": high_n,
        "high_demand_pct": round(high_n / max(1, int(active.sum())) * 100.0, 1),
        "mismatch_frames": frames_bad,
        "mismatch_pct": round(ratio * 100.0, 1),
        "mismatch_seconds": round(total_mismatch_s, 2),
        "events_seconds": round(events_s, 2),
        "extreme_closed_seconds": round(extreme_s, 2),
        "open_high_z": round(open_hi, 3),
        "open_low_z": round(open_lo, 3),
        "open_delta_z": round(delta_open, 3),
        "demand_open_rho": (round(rho, 3) if rho is not None else None),
        "demand_open_p": (p_val if p_val is not None else None),
        "demand_open_n": n_corr,
        "high_demand_median_db": med_db_hi,
        "high_demand_median_centroid_hz": med_cent_hi,
        "high_demand_median_midi": med_midi_hi,
        "high_demand_median_gap": med_gap_hi,
        "high_demand_median_iaper": med_iaper_hi,
        "high_demand_median_jaw_open": med_jaw_hi,
        "all_voiced_median_gap": med_gap_all,
        "all_voiced_gap_p75": med_gap_p75,
        "closed_gap_threshold": gap_thr,
        "closed_iaper_threshold": round(iaper_p35, 5),
        "jaw_blendshape_available": has_jaw,
        "event_count": len(events),
        "events": events[:8],
        "score_components": {"open_response": round(open_resp, 1), "coupling": round(coupling, 1)},
    }
    metrics_cards = [
        {"label": "高需求帧口腔开口不足",
         "value": f"{ratio * 100:.1f}% · 约 {total_mismatch_s:.2f} s",
         "hint": f"洪亮/高亮需求前 30% 有声帧中，嘴几乎未张开的占比（判定需 ≥{th['weak_ratio'] * 100:.0f}% 且 ≥{th['mismatch_min_s']:.1f} s）"},
        {"label": "高需求 vs 其余帧开口",
         "value": f"Δz={delta_open:+.2f}（{open_hi:+.2f} vs {open_lo:+.2f}）",
         "hint": f"内唇间距 + 内唇开口面积{' + 下颌张开' if has_jaw else ''} 标准化合成；正值=洪亮发声时张得更大"},
        {"label": "发声需求—开口相关",
         "value": ("证据不足" if rho is None else f"ρ={rho:+.2f}（p={p_val:.2g}）"),
         "hint": f"Spearman n={n_corr}；负值=声音越洪亮/明亮/高，口型反而越收"},
        {"label": "高需求帧声学中位",
         "value": f"{med_db_hi} dB · {med_cent_hi:.0f} Hz · MIDI {med_midi_hi:.1f}",
         "hint": f"高需求帧内唇间距中位 {med_gap_hi} 眼距 · 内唇开口面积中位 {med_iaper_hi}"
                + (f" · jawOpen 中位 {med_jaw_hi}" if has_jaw else " · 无 blendshape，仅用几何开口"),
         },
        {"label": "可疑时间段", "value": span_txt,
         "hint": f"共 {len(events)} 个满足最小持续时长的事件；点击下方证据切片回放核对"},
    ]

    return {
        "available": True,
        "applicable": True,
        "verdict": verdict,
        "label": label,
        "tone": tone,
        "headline": headline,
        "summary": summary,
        "score": round(score, 1),
        "components": components,
        "metrics": metrics,
        "metrics_cards": metrics_cards,
        "events": events[:8],
        "time_ranges": time_ranges,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "elapsed_seconds": round(time.time() - t0, 2),
    }