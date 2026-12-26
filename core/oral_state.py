"""口腔状态—发声开口一致性旁证（Oral Opening vs Vocal Demand）。

科学假设（可反驳）：
- 洪亮、明亮、音高较高的发声需要更大的口腔/下颌开口与更充分的口腔内空间；
  若音轨持续呈现高响度/高明亮度/高音，画面里的内唇开口面积、内唇间距与下颌张开度
  却长期很小（嘴几乎不张、内口腔没有打开），则提示「口腔状态没有按发声需要打开」，
  例如舌体拱起遮挡内口腔、或画面口型与音轨不同源（对口型/预录）。
- MediaPipe Face Landmarker 478 点**不包含舌头关键点**，本模块不能直接看见舌头，
  也不能做构音诊断；v1.12 先用内唇轮廓面积（iaper）、内唇间距（gap / IOD）与下颌张开
  blendshape（jawOpen）近似「嘴唇是否张开」；v1.13 再在内唇轮廓内做像素级可见空腔检查
  （相对脸颊肤色的暗腔比例 vs 亮色舌体/牙齿等组织填充比例）：嘴唇已经明显张开，但内唇
  区域几乎被亮色组织填满、看不到应有的暗腔，同时声音仍持续洪亮/明亮/偏高，则提示
  「唇开而有效口腔空腔不足」（例如舌体拱起或后缩堵住大部分内口腔，或挤嗓子/口型不同源）。

证据边界：
- 像素级空腔比例只能读取摄像头前侧可见区域，不能看舌头后部、软腭或咽腔，也不能证明
  一定是「舌头堵住」——牙齿、唇缘、滤镜、灯光、手持麦/手指遮挡都可能影响读数；
- 手持麦克风/手部遮挡下唇与下巴、侧脸、低头、胡须/口罩、美颜滤镜、低分辨率、
  15 fps 抽帧都会让开口度或空腔读数失真；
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
    # v1.13 内唇像素级可见空腔（相对脸颊肤色亮度；由 av_sync 的 _mouth_visual_features 计算）
    "cavity_dark_rel": 0.45,          # HSV V / 肤色亮度 V < 0.45 视为暗腔像素
    "cavity_wide_gap": 0.085,         # 内唇间距/眼距 ≥0.085 视为“嘴唇已明显张开”
    "cavity_wide_iaper": 0.012,       # 内唇面积/脸宽² ≥0.012 视为“嘴唇已明显张开”
    "cavity_dark_max": 0.15,          # 张口帧内暗腔像素比例 <15% 视为“可见空腔不足”
    "cavity_tissue_min": 0.55,        # 亮色组织（舌/牙齿等，相对亮度 ≥0.55）比例 ≥55%
    "cavity_block_min_s": 0.50,       # 至少持续 0.5 s 才计分
    "cavity_block_weak_frac": 0.18,   # 占全部高需求帧比例 ≥18% 进入弱疑点
    "cavity_block_strong_frac": 0.30, # ≥30% 可判强疑点（还需综合分 ≥62）
    "cavity_block_severe_frac": 0.45, # ≥45% 直接加满 30 分
    "cavity_min_eval_frames": 10,     # 高需求且明显张口的帧至少 10 帧（≥2/3 s）才启用评分
    "cavity_block_weak_score": 56.0,
    "cavity_block_strong_score": 62.0,
}

# 权重（0–100 失配倾向，50=中性）
# 动态从像素评估到可见空腔时：开口响应 35% + 开口耦合 20% + 可见空腔 45%；
# 嘴几乎不张、没有足够的“明显张口”帧时回退旧版权重 60% + 40%。
W_OPEN_RESPONSE = 0.35
W_OPEN_COUPLING = 0.20
W_CAVITY_BLOCK = 0.45
W_OPEN_RESPONSE_LEGACY = 0.60
W_OPEN_COUPLING_LEGACY = 0.40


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
    cavity_ratio: np.ndarray | None = None,
    tissue_ratio: np.ndarray | None = None,
    elapsed: float = 0.0,
) -> dict[str, Any]:
    """在统一时间网格上评估「洪亮/高亮发声需求」与「可见内口腔开口度」是否匹配。

    参数（均为同一时间网格、等长数组）：
    - db_g: 人声 RMS 能量（dBFS）；cent_g: 谱质心（Hz）；midi_g: 基频（MIDI，无效为 NaN）
    - voiced_g: 浊音/有声掩码；gap: 内唇间距/眼距；iaper: 内唇轮廓面积/脸宽²
    - jaw_open: MediaPipe jawOpen blendshape（无 blendshape 时可为 None 或含 NaN）
    - cavity_ratio / tissue_ratio: v1.13 内唇轮廓内像素级可见暗腔比例与亮色组织填充比例
      （av_sync._mouth_visual_features 计算；旧数据或纯几何调用可省略）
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
    cav = np.full(n, np.nan, dtype=float) if cavity_ratio is None else np.asarray(cavity_ratio, dtype=float)
    tis = np.full(n, np.nan, dtype=float) if tissue_ratio is None else np.asarray(tissue_ratio, dtype=float)
    if len(cav) != n:
        cav = np.full(n, np.nan, dtype=float)
    if len(tis) != n:
        tis = np.full(n, np.nan, dtype=float)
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

    # 4b) v1.13 像素级可见空腔：嘴唇已明显张开，但内唇轮廓内被亮色组织填满、没有应有的暗腔
    finite_cav = active & np.isfinite(cav) & np.isfinite(tis)
    wide_ok = finite_cav & (gap >= th["cavity_wide_gap"]) & (iaper >= th["cavity_wide_iaper"])
    wide_high = high & wide_ok
    blocked = wide_ok & (cav < th["cavity_dark_max"]) & (tis >= th["cavity_tissue_min"])
    blocked_high = high & blocked
    cavity_eval_n = int(wide_high.sum())
    has_cavity_eval = bool(cavity_eval_n >= max(th["cavity_min_eval_frames"], int(round(0.35 * fps))))
    blocked_high_n = int(blocked_high.sum())
    blocked_s = float(blocked_high_n / fps)
    blocked_frac_high = float(blocked_high_n / high_n)
    blocked_frac_wide = float(blocked_high_n / max(1, cavity_eval_n))
    blocked_wide_n = int((wide_ok & blocked).sum())
    blocked_wide_frac_all = float(blocked_wide_n / max(1, int(wide_ok.sum())))

    blocked_runs = _runs(blocked_high, fps, th["merge_gap_s"], th["event_min_s"])
    blocked_events: list[dict[str, Any]] = []
    for a, b in blocked_runs:
        seg = slice(a, b)
        blocked_events.append({
            "kind": "cavity_blocked",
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
            "mean_cavity_ratio": round(float(np.nanmean(cav[seg])), 4),
            "mean_tissue_ratio": round(float(np.nanmean(tis[seg])), 4),
        })
    blocked_spans: list[list[float]] = []
    for e in sorted(blocked_events, key=lambda e: e["start"]):
        if blocked_spans and e["start"] <= blocked_spans[-1][1] + 0.25:
            blocked_spans[-1][1] = max(blocked_spans[-1][1], e["end"])
        else:
            blocked_spans.append([e["start"], e["end"]])
    for e in events:
        e.setdefault("kind", "closed")
    events = sorted(events + blocked_events, key=lambda e: e["duration"], reverse=True)
    blocked_txt = "、".join(f"{a:.1f}–{b:.1f} s" for a, b in blocked_spans[:4]) or "无"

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

    med_cav_wide = _safe_med(cav, wide_high)
    med_tis_wide = _safe_med(tis, wide_high)
    med_cav_blocked = _safe_med(cav, blocked_high)
    med_tis_blocked = _safe_med(tis, blocked_high)
    med_gap_blocked = _safe_med(gap, blocked_high)
    med_iaper_blocked = _safe_med(iaper, blocked_high)
    med_db_blocked = _safe_med(db, blocked_high)
    med_cent_blocked = _safe_pct(cent, blocked_high, 50.0)
    med_midi_blocked = _safe_pct(midi, blocked_high, 50.0)

    # 5c) v1.13 张口但可见空腔不足（0–100 失配倾向）
    cavity_block = 50.0
    if has_cavity_eval and blocked_s >= th["cavity_block_min_s"]:
        if blocked_frac_high >= th["cavity_block_severe_frac"]:
            cavity_block += 30.0
        elif blocked_frac_high >= th["cavity_block_strong_frac"]:
            cavity_block += 22.0
        elif blocked_frac_high >= th["cavity_block_weak_frac"]:
            cavity_block += 12.0
        elif blocked_frac_high >= 0.08:
            cavity_block += 4.0
        if blocked_s >= 0.8 and med_cav_blocked is not None and med_cav_blocked < 0.08:
            cavity_block += 6.0
        if blocked_s >= 0.8 and med_gap_blocked is not None and med_gap_blocked >= 0.13:
            cavity_block += 4.0
    # 高需求张口帧的暗腔充足、几乎没有被填充的帧 → 保守回调（仅当不足累计 <0.5 s）
    if has_cavity_eval and cavity_eval_n >= 15 and blocked_s < th["cavity_block_min_s"]:
        if blocked_frac_wide <= 0.08:
            cavity_block -= 10.0
        elif blocked_frac_wide <= 0.18:
            cavity_block -= 5.0
    cavity_block = float(np.clip(cavity_block, 5.0, 95.0))

    legacy_score = float(np.clip(
        W_OPEN_RESPONSE_LEGACY * open_resp + W_OPEN_COUPLING_LEGACY * coupling, 5.0, 95.0
    ))
    has_cavity_component = bool(has_cavity_eval and cavity_block >= th["cavity_block_weak_score"])
    if has_cavity_component:
        w_ar, w_cp, w_cav = W_OPEN_RESPONSE, W_OPEN_COUPLING, W_CAVITY_BLOCK
        score_weighted = w_ar * open_resp + w_cp * coupling + w_cav * cavity_block
        score = float(np.clip(max(score_weighted, legacy_score), 5.0, 95.0))
    else:
        w_ar, w_cp, w_cav = W_OPEN_RESPONSE_LEGACY, W_OPEN_COUPLING_LEGACY, 0.0
        score = legacy_score

    closed_route_active = bool(
        legacy_score >= th["weak_score"] and total_mismatch_s >= th["mismatch_min_s"] and ratio >= 0.10
    )
    closed_strong = bool(
        legacy_score >= th["strong_score"] and total_mismatch_s >= th["mismatch_min_s"] and ratio >= 0.10
    )
    cavity_route_weak = bool(
        has_cavity_eval and blocked_s >= th["cavity_block_min_s"]
        and blocked_frac_high >= th["cavity_block_weak_frac"]
        and cavity_block >= th["cavity_block_weak_score"]
        and score >= th["weak_score"]
    )
    cavity_route_strong = bool(
        has_cavity_eval and blocked_s >= th["cavity_block_min_s"]
        and blocked_frac_high >= th["cavity_block_strong_frac"]
        and cavity_block >= th["cavity_block_strong_score"]
        and score >= th["strong_score"]
    )

    # 6) 状态、标题与摘要
    span_txt = "、".join(f"{a:.1f}–{b:.1f} s" for a, b in spans[:4]) or "无"
    overall_span_txt = (
        span_txt if blocked_txt == "无"
        else (blocked_txt if span_txt == "无" else f"{span_txt}；{blocked_txt}")
    )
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
    if has_cavity_eval:
        cavity_sentence = (
            f" 进一步对 {cavity_eval_n} 个高需求且嘴唇明显张开的帧（内唇间距 ≥{th['cavity_wide_gap']:.3f} 眼距、"
            f"内唇开口面积 ≥{th['cavity_wide_iaper']:.3f}）做内唇区域像素级检查：暗腔像素比例中位 "
            f"{'—' if med_cav_wide is None else f'{med_cav_wide * 100:.0f}%'}（<{th['cavity_dark_max'] * 100:.0f}% 视为空腔不足），"
            f"亮色组织（舌体/牙齿等）填充中位 {'—' if med_tis_wide is None else f'{med_tis_wide * 100:.0f}%'}；"
            f"其中 {blocked_high_n} 帧（占全部高需求帧 {blocked_frac_high * 100:.1f}%，约 {blocked_s:.2f} s）"
            f"同时满足暗腔 <{th['cavity_dark_max'] * 100:.0f}% 且组织填充 ≥{th['cavity_tissue_min'] * 100:.0f}%，"
            f"对应区间：{blocked_txt}。"
        )
        if blocked_s >= th["cavity_block_min_s"]:
            cavity_sentence += (
                f"这些张口却看不到应有暗腔的帧里，人声中位 {med_db_blocked} dB、"
                f"{'—' if med_cent_blocked is None else f'{med_cent_blocked:.0f}'} Hz、"
                f"MIDI {'—' if med_midi_blocked is None else f'{med_midi_blocked:.1f}'}，"
                "提示嘴唇虽已张开，但有效共鸣空间没有随之打开（如舌体拱起/后缩占据口腔、挤嗓子，或口型与音轨不同源）；"
                "像素亮度只是前侧可见区域的近似，不等于直接看见舌头。"
            )
    else:
        cavity_sentence = (
            " 像素级可见空腔未启用：高需求帧中缺少足够的“嘴唇明显张开”画面"
            f"（需 ≥{max(th['cavity_min_eval_frames'], int(round(0.35 * fps)))} 帧同时满足内唇间距≥{th['cavity_wide_gap']:.3f}、"
            f"内唇面积≥{th['cavity_wide_iaper']:.3f}；本次 {cavity_eval_n} 帧），可能嘴几乎未张、脸小/侧脸、手持麦遮挡或旧任务未重算。"
        )
    summary = (
        mismatch_note + cavity_sentence
        + f" 高需求帧口腔开口相对其余帧的变化 Δz={delta_open:+.2f}；需求—开口 Spearman ρ="
        + ("—" if rho is None else f"{rho:+.2f}（p={p_val:.2g}，n={n_corr}）")
        + f"；可疑区间：{overall_span_txt}。"
        + " 内唇开口与下颌张开是可见开口的近似；像素级空腔只读取内唇轮廓内前侧可见区域，不能直接追踪舌头或做构音诊断；手持麦/手遮挡、牙齿、红唇、美颜滤镜、灯光、侧脸与 15 fps 抽帧都可能造成偏差，须回放切片人工复核。"
    )

    if cavity_route_strong:
        verdict, label, tone = "suspicious", "张口但内口腔可见空腔不足", "ai"
        headline = "嘴唇明显张开，但可见内口腔空腔不足（张口帧被亮色组织占据，仍发出洪亮/高亮声音）"
    elif closed_strong:
        verdict, label, tone = "suspicious", "口腔开放度与洪亮发声不匹配", "ai"
        headline = "洪亮/高亮发声时内口腔开口持续不足（可能舌体遮挡或口型与音轨不同源）"
    elif cavity_route_weak:
        verdict, label, tone = "weak", "张口但可见内口腔空腔不足（弱疑点）", "ai_soft"
        headline = "部分高需求张口帧可见内口腔空腔偏少（弱旁证）"
    elif closed_route_active:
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
    cav_hl = (
        f"高需求张口帧中 {blocked_frac_high * 100:.1f}% 可见空腔不足（约 {blocked_s:.2f} s）"
        if blocked_s >= th["cavity_block_min_s"] and cavity_route_weak
        else (
            f"高需求张口帧可见暗腔比例中位 {'—' if med_cav_wide is None else f'{med_cav_wide * 100:.0f}%'}，"
            f"未见持续空腔不足（被填充 {blocked_frac_high * 100:.1f}%）"
            if has_cavity_eval
            else "缺少足够的高需求明显张口帧，未评估像素级空腔"
        )
    )
    cav_detail = (
        f"在嘴唇明显张开的帧（内唇间距/眼距 ≥{th['cavity_wide_gap']:.3f} 且内唇轮廓面积/脸宽² ≥{th['cavity_wide_iaper']:.3f}）内，"
        "以同帧脸颊/鼻尖肤色亮度的中位数为分母，统计内唇轮廓内的暗腔像素（相对亮度 <0.45）与亮色组织像素"
        f"（相对亮度 ≥0.55，如舌体、牙齿、唇缘）占比。“可见空腔不足”需同时满足暗腔 <{th['cavity_dark_max'] * 100:.0f}% 且"
        f"亮色组织 ≥{th['cavity_tissue_min'] * 100:.0f}%，且仅统计发声需求前 30% 的高需求帧。"
        f"本次满足张口条件的帧 {cavity_eval_n} 个（占高需求帧 {cavity_eval_n / high_n * 100:.0f}%）；"
        f"其中 {blocked_high_n} 帧（占全部高需求帧 {blocked_frac_high * 100:.1f}%，占张口帧 {blocked_frac_wide * 100:.1f}%，约 {blocked_s:.2f} s）"
        f"可见空腔不足；张口帧暗腔比例中位 {'—' if med_cav_wide is None else f'{med_cav_wide * 100:.1f}%'}、"
        f"亮色组织中位 {'—' if med_tis_wide is None else f'{med_tis_wide * 100:.1f}%'}；"
        f"不足帧里暗腔中位 {'—' if med_cav_blocked is None else f'{med_cav_blocked * 100:.1f}%'}、"
        f"组织填充中位 {'—' if med_tis_blocked is None else f'{med_tis_blocked * 100:.1f}%'}、"
        f"内唇间距中位 {'—' if med_gap_blocked is None else med_gap_blocked} 眼距、人声中位 {'—' if med_db_blocked is None else med_db_blocked} dB / "
        f"{'—' if med_cent_blocked is None else f'{med_cent_blocked:.0f}'} Hz / MIDI {'—' if med_midi_blocked is None else f'{med_midi_blocked:.1f}'}，"
        f"可疑区间：{blocked_txt}。"
        "嘴唇张开到这种程度时，洪亮/明亮的声音通常需要可见暗腔（打开的内口腔）随之增大；"
        "若张口帧几乎被亮色组织填满，说明舌体可能拱起/后缩占据口腔（或挤嗓子），有效共鸣空间并未打开，"
        "与同期发出的亮音/气声不相称；也可能来自口型与音轨不同源。"
        "该指标是内唇轮廓内可见像素亮度的近似，不是舌头关键点追踪或构音诊断；"
        "手持麦/手指/牙齿/红唇/美颜滤镜/暗光/侧脸都可能改变读数，须回放切片核对。"
    )

    components = [
        {
            "key": "oral_high_demand_open", "name": "洪亮发声时的口腔开口响应",
            "weight": w_ar, "score": round(open_resp, 1),
            "weighted": round(open_resp * w_ar, 2),
            "level": ("ai" if open_resp >= 58 else ("real" if open_resp <= 42 else "neutral")),
            "headline": resp_hl, "detail": resp_detail,
        },
        {
            "key": "oral_opening_coupling", "name": "开口度随发声需求的变化",
            "weight": w_cp, "score": round(coupling, 1),
            "weighted": round(coupling * w_cp, 2),
            "level": ("ai" if coupling >= 58 else ("real" if coupling <= 42 else "neutral")),
            "headline": cpl_hl, "detail": cpl_detail,
        },
    ]
    if has_cavity_component:
        components.append({
            "key": "oral_visible_cavity", "name": "张口时的可见内口腔空腔（暗腔 vs 舌/牙齿填充）",
            "weight": w_cav, "score": round(cavity_block, 1),
            "weighted": round(cavity_block * w_cav, 2),
            "level": ("ai" if cavity_block >= 58 else ("real" if cavity_block <= 42 else "neutral")),
            "headline": cav_hl, "detail": cav_detail,
        })

    # 7) 证据与时间范围
    peak_idx = int(np.nanargmax(demand)) if np.isfinite(demand).any() else 0
    tp_peak = float(t[peak_idx])
    peak_range = [round(max(float(t[0]), tp_peak - 2.0), 2), round(min(float(t[-1]), tp_peak + 5.0), 2)]

    closed_ranges = [[round(a, 2), round(b, 2)] for a, b in spans[:6]]
    if not closed_ranges and frames_bad > 0:
        loose = _runs(mismatch_high, fps, th["merge_gap_s"], 0.05)
        closed_ranges = [[round(float(t[a]), 2), round(float(t[min(b, n - 1)]), 2)] for a, b in loose[:6]]
    blocked_ranges = [[round(a, 2), round(b, 2)] for a, b in blocked_spans[:6]]
    if not blocked_ranges and blocked_high_n > 0:
        loose_b = _runs(blocked_high, fps, th["merge_gap_s"], 0.05)
        blocked_ranges = [[round(float(t[a]), 2), round(float(t[min(b, n - 1)]), 2)] for a, b in loose_b[:6]]
    # 顶层时间范围：闭合失配 + 张口空腔不足，按时间排序；具体证据各自带精确区间
    time_ranges = sorted(closed_ranges + blocked_ranges, key=lambda ab: ab[0])[:8]
    if not time_ranges and n:
        time_ranges = [peak_range]
    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    if closed_route_active:
        _st = min(0.90, 0.50 + ratio + (0.10 if extreme_s >= th["extreme_min_s"] else 0.0))
        for_ai.append({
            "key": "oral_high_demand_closed",
            "title": f"洪亮/高亮发声时口腔开口不足（高需求帧 {ratio * 100:.0f}% 嘴几乎未张开，累计约 {total_mismatch_s:.1f} s）",
            "detail": resp_detail + " " + cpl_detail + f" 可疑区间：{span_txt}。",
            "strength": round(_st, 2),
            "time_ranges": closed_ranges or [peak_range],
        })
        if coupling >= 58:
            for_ai.append({
                "key": "oral_coupling_weak",
                "title": f"口腔开口未随发声需求增大（Δz={delta_open:+.2f}，ρ={'—' if rho is None else f'{rho:+.2f}'}）",
                "detail": cpl_detail,
                "strength": round(min(0.80, abs(coupling - 50) / 50.0), 2),
                "time_ranges": closed_ranges or [peak_range],
            })
    if cavity_route_weak:
        _st_cav = 0.50 + 0.42 * blocked_frac_high + (0.05 if (med_cav_blocked is not None and med_cav_blocked < 0.08) else 0.0)
        for_ai.append({
            "key": "oral_visible_cavity_blocked",
            "title": (
                f"嘴唇张开但可见内口腔空腔不足（高需求帧 {blocked_frac_high * 100:.0f}% 张口却暗腔 <{th['cavity_dark_max'] * 100:.0f}%，"
                f"累计约 {blocked_s:.1f} s，仍发出洪亮/高亮声音）"
            ),
            "detail": cav_detail + " " + summary,
            "strength": round(min(0.92, _st_cav), 2),
            "time_ranges": blocked_ranges or [peak_range],
        })
    if score <= 44 and not closed_route_active and not cavity_route_weak:
        good_cav_txt = ""
        if has_cavity_eval and med_cav_wide is not None:
            good_cav_txt = (
                f" 高需求且明显张口的帧里，可见暗腔比例中位 {med_cav_wide * 100:.0f}%、"
                f"亮色组织填充中位 {'—' if med_tis_wide is None else f'{med_tis_wide * 100:.0f}%'}，"
                "张口时可见口腔空腔随之打开，未见“张口却被组织填满”的征象。"
            )
        for_real.append({
            "key": "oral_open_response_natural",
            "title": f"洪亮/高亮发声时口腔开口随之增大（Δz={delta_open:+.2f}，高需求失配 {ratio * 100:.1f}%）",
            "detail": resp_detail + " " + cpl_detail + good_cav_txt,
            "strength": round(min(0.45, 0.25 + max(0.0, delta_open) * 0.1), 2),
            "time_ranges": [peak_range],
        })
    for_ai.sort(key=lambda x: x.get("strength", 0), reverse=True)
    for_real.sort(key=lambda x: x.get("strength", 0), reverse=True)

    caveats = [
        "MediaPipe Face Landmarker 478 点不包含舌头关键点：本模块不能直接看见舌头或做构音诊断。"
        "v1.12 的「可见开口度」由内唇轮廓面积、内唇间距与下颌张开 blendshape（jawOpen）近似；"
        "v1.13 新增的内唇像素级可见空腔只统计内唇轮廓内的暗腔像素（相对脸颊肤色亮度 <0.45）与亮色组织像素"
        "（≥0.55），只能读取镜头前侧可见区域，不能看舌根、软腭或咽腔，也不能直接证明「舌头堵住」——"
        "牙齿、唇缘、红唇、食物、手持麦/手指遮挡都可能让读数偏高或偏低。",
        "手持麦克风/手部遮挡下唇与下巴、侧脸、低头、胡须/口罩、美颜滤镜/磨皮、曝光与白平衡、低分辨率、"
        "15 fps 抽帧都会改变开口度或内唇亮度读数，造成「嘴没张开」或「张口却无暗腔」的假失配；"
        "必须先看原始视频是否有遮挡、灯光是否过暗/过曝。",
        "轻声、假声/头声、哼鸣、鼻音、闭口音（m/b/p）、快速咬字、说唱、方言、对前半句口型、镜头切换、"
        "伴奏/和声串入人声轨与整体音画偏移，都可能造成假失配或漏检；片段太短（有效配对 < 2.5 s）或"
        "高需求帧中明显张口不足（<10 帧）时不给像素空腔结论。",
        "“张口但可见空腔不足”的常见解释是舌体拱起/后缩占据口腔、挤嗓子导致有效共鸣空间没打开，"
        "但也可能是口型与音轨不同源（对不上口型）；该模块只把画面线索与同期声学需求并列呈现，"
        "不能区分「真实演唱但挤嗓子/口腔未打开」与「AI 假唱/配音」，须结合人审与其他声学证据。",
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
        # v1.13 可见空腔指标
        "visible_cavity_available": has_cavity_eval,
        "visible_cavity_eval_frames": cavity_eval_n,
        "visible_cavity_eval_pct_of_high": round(cavity_eval_n / high_n * 100.0, 1),
        "visible_cavity_wide_frames_all": int(wide_ok.sum()),
        "visible_cavity_blocked_frames": blocked_high_n,
        "visible_cavity_blocked_pct": round(blocked_frac_high * 100.0, 1),
        "visible_cavity_blocked_wide_pct": round(blocked_frac_wide * 100.0, 1),
        "visible_cavity_blocked_seconds": round(blocked_s, 2),
        "visible_cavity_median_wide_high": med_cav_wide,
        "tissue_fill_median_wide_high": med_tis_wide,
        "visible_cavity_median_blocked": med_cav_blocked,
        "tissue_fill_median_blocked": med_tis_blocked,
        "cavity_blocked_median_gap": med_gap_blocked,
        "cavity_blocked_median_iaper": med_iaper_blocked,
        "cavity_blocked_median_db": med_db_blocked,
        "cavity_blocked_median_centroid_hz": med_cent_blocked,
        "cavity_blocked_median_midi": med_midi_blocked,
        "cavity_block_score": round(cavity_block, 1),
        "visible_cavity_component_used": has_cavity_component,
        "score_weight_mode": ("with_visible_cavity" if has_cavity_component else "legacy_geometry"),
        "score_weights": {"open_response": w_ar, "coupling": w_cp, "visible_cavity": w_cav},
        "event_count": len(events),
        "blocked_event_count": len(blocked_events),
        "events": events[:10],
        "score_components": {
            "open_response": round(open_resp, 1),
            "coupling": round(coupling, 1),
            "visible_cavity": (round(cavity_block, 1) if has_cavity_component else None),
        },
    }
    if has_cavity_eval and blocked_s >= th["cavity_block_min_s"]:
        cav_card_value = f"{blocked_frac_high * 100:.1f}% · 约 {blocked_s:.2f} s"
        cav_card_hint = (
            f"高需求帧中嘴唇已明显张开、但内唇区域暗腔 <{th['cavity_dark_max'] * 100:.0f}% 且亮色组织 ≥{th['cavity_tissue_min'] * 100:.0f}% "
            f"的占比与时长；张口帧暗腔中位 {'—' if med_cav_wide is None else f'{med_cav_wide * 100:.0f}%'}、"
            f"组织填充中位 {'—' if med_tis_wide is None else f'{med_tis_wide * 100:.0f}%'}"
        )
    elif has_cavity_eval:
        cav_card_value = f"0.0% · 张口帧 {cavity_eval_n} 个"
        cav_card_hint = (
            f"高需求且明显张口的帧中未见持续空腔不足；张口帧暗腔中位 "
            f"{'—' if med_cav_wide is None else f'{med_cav_wide * 100:.0f}%'}、"
            f"组织填充中位 {'—' if med_tis_wide is None else f'{med_tis_wide * 100:.0f}%'}"
        )
    else:
        cav_card_value = "未启用"
        cav_card_hint = (
            f"高需求帧中缺少足够的明显张口画面（需 ≥10 帧且内唇间距 ≥{th['cavity_wide_gap']:.3f}、"
            f"内唇面积 ≥{th['cavity_wide_iaper']:.3f}；本次 {cavity_eval_n} 帧），回退几何开口评估"
        )
    metrics_cards = [
        {"label": "高需求帧口腔开口不足",
         "value": f"{ratio * 100:.1f}% · 约 {total_mismatch_s:.2f} s",
         "hint": f"洪亮/高亮需求前 30% 有声帧中，嘴几乎未张开的占比（判定需 ≥{th['weak_ratio'] * 100:.0f}% 且 ≥{th['mismatch_min_s']:.1f} s）"},
        {"label": "张口但可见空腔不足",
         "value": cav_card_value,
         "hint": cav_card_hint},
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
        {"label": "可疑时间段", "value": span_txt if blocked_txt == "无" else (blocked_txt if span_txt == "无" else f"{span_txt}；{blocked_txt}"),
         "hint": f"共 {len(events)} 个满足最小持续时长的事件（闭合失配与张口空腔不足）；点击下方证据切片回放核对"},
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
        "events": events[:10],
        "cavity_events": blocked_events[:8],
        "time_ranges": time_ranges,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "elapsed_seconds": round(time.time() - t0, 2),
    }