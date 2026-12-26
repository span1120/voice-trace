"""演唱技巧—口颌/神态状态一致性（视频旁证，不改综合概率）。

针对两条歌唱生理常识做可解释的代理测量：

1) 颤音（vibrato）不只是音高在 4–8 Hz 摆动：真人在持续强颤音时，下颌/口唇常出现
   与颤音同频的细小抖动，至少不是完全静止。MediaPipe 478 点只能看面部，不能直接
   看喉部/声带，所以本模块用「可见口唇/下颌微抖」作代理：若音频存在持续、明显的
   颤音，而画面口唇与下颌几乎完全静止，则记录为弱疑点；若能看到同步微抖则记为
   同向线索。15 fps 抽帧、稳定器、磨皮、闭口音与喉部主导的颤音都可能削弱可见抖动，
   因此必须结合切片人工复核。
2) 唱高音并明显用力时，真人通常会出现张口/下颌打开、挤眼/皱眉/面中部收紧等「吃力」
   反应；如果音轨处于高音区且响度/明亮度偏高，画面却持续松垮、口型不打开、也看不到
   面中部参与，则提示声音与画面可能不是同一套发声状态。假声/轻声高音、抒情弱唱、
   镜头滤镜与个人表情习惯都可能让这条线索失效，因此只作旁证。

模块只读声画特征，不改 AV 五分量、不改综合 AI 概率；所有可疑事件都带 time_ranges，
可追溯到原视频切片。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import numpy as np
from scipy.signal import butter, sosfiltfilt, hilbert, welch

log = logging.getLogger("voicetrace.technique_state")

_EPS = 1e-9


def technique_unavailable(reason: str, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "not_applicable",
        "label": "证据不足",
        "tone": "neutral",
        "headline": "演唱技巧—口颌状态证据不足",
        "summary": reason,
        "score": None,
        "components": [],
        "events": [],
        "metrics": {},
        "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": [_default_caveat()]},
        "elapsed_seconds": round(float(elapsed), 2),
    }


def _default_caveat() -> str:
    return (
        "技巧—口颌状态只基于 2D 人脸关键点与表情 blendshape，不是喉镜、肌电或构音诊断；"
        "MediaPipe 478 点看不到喉部/声带，不能直接测量喉部抖动。15 fps 抽帧、磨皮美颜、"
        "视频压缩、手持麦/手部遮挡、侧脸、闭口音、假声/轻声高唱与个人演唱习惯都会造成漏检或误判；"
        "仅作旁证，不改 AV 五分量与综合概率，必须回放对应切片核对。"
    )


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def _safe_interp(t_src: np.ndarray, v_src: np.ndarray, t_dst: np.ndarray, max_gap: float = 0.35) -> np.ndarray:
    v = np.asarray(v_src, dtype=float)
    t = np.asarray(t_src, dtype=float)
    ok = np.isfinite(v) & np.isfinite(t)
    out = np.full(len(t_dst), np.nan)
    if ok.sum() < 2:
        return out
    tt, vv = t[ok], v[ok]
    out = np.interp(t_dst, tt, vv, left=np.nan, right=np.nan)
    # 超出 max_gap 的空白不插值，避免把长静音误当成连续音高
    idx_r = np.searchsorted(tt, t_dst)
    idx_l = np.clip(idx_r - 1, 0, len(tt) - 1)
    idx_r = np.clip(idx_r, 0, len(tt) - 1)
    gap = np.abs(tt[idx_r] - tt[idx_l])
    out[(gap > max_gap) | (t_dst < tt[0] - max_gap) | (t_dst > tt[-1] + max_gap)] = np.nan
    return out


def _zscore(x: np.ndarray, ref: np.ndarray | None = None, floor: float = 0.0) -> np.ndarray:
    """用 ref（默认自身有限值）做稳健 z-score，NaN 保留；floor 防止近乎静止的通道被噪声放大。"""
    x = np.asarray(x, dtype=float)
    r = np.asarray(ref if ref is not None else x, dtype=float)
    r = r[np.isfinite(r)]
    if r.size < 3:
        return np.full_like(x, np.nan, dtype=float)
    mu = float(np.median(r))
    mad = float(np.median(np.abs(r - mu))) * 1.4826
    sd = float(np.std(r))
    scale = mad if mad > 1e-4 else sd
    if floor > 0:
        scale = max(scale, float(floor))
    if scale < 1e-6:
        scale = 1.0
    return (x - mu) / scale


def _moving_avg(x: np.ndarray, win: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    win = max(1, int(win))
    if win <= 1 or len(x) == 0:
        return x.copy()
    pad = win // 2
    xp = np.pad(x, (pad, pad), mode="edge")
    # 用 cumsum 做等权中心平滑，避免卷积边缘衰减
    c = np.cumsum(np.insert(xp, 0, 0.0))
    return (c[win:] - c[:-win])[: len(x)] / float(win)


def _residual(x: np.ndarray, fps: float, window_s: float = 0.33) -> np.ndarray:
    """减去局部慢趋势，保留 3–7 Hz 的可见微动；NaN 帧先掩码、输出仍 NaN。"""
    x = np.asarray(x, dtype=float)
    ok = np.isfinite(x)
    if ok.sum() < 5:
        return np.full_like(x, np.nan)
    filled = np.interp(np.arange(len(x)), np.where(ok)[0], x[ok])
    win = max(3, int(round(window_s * fps)) | 1)
    base = _moving_avg(filled, win)
    res = filled - base
    res[~ok] = np.nan
    return res


def _runs(mask: np.ndarray, hop_s: float, bridge_s: float = 0.12, min_dur: float = 0.35) -> list[tuple[int, int]]:
    """布尔序列 → 合并小间隙后的连续区间索引 [i0, i1)。"""
    m = np.asarray(mask, dtype=bool).copy()
    n = len(m)
    if n == 0:
        return []
    bridge = max(0, int(round(bridge_s / max(hop_s, 1e-6))))
    out: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if not m[i]:
            i += 1
            continue
        j = i
        while j < n and m[j]:
            j += 1
        if out and i - out[-1][1] <= bridge:
            out[-1] = (out[-1][0], j)
        else:
            out.append((i, j))
        i = j
    return [(a, b) for a, b in out if (b - a) * hop_s >= min_dur]


def _frac_true(mask: np.ndarray, a: int, b: int) -> float:
    seg = np.asarray(mask[a:b], dtype=float)
    return float(np.nanmean(seg)) if seg.size else 0.0


# --------------------------------------------------------------------------- #
# 1) 颤音检测（音频 100 Hz）与可见微抖
# --------------------------------------------------------------------------- #
def _detect_vibrato_episodes(
    raw_t: np.ndarray,
    raw_midi: np.ndarray,
    raw_voiced: np.ndarray,
    min_depth_st: float = 0.12,
    min_dur_s: float = 0.40,
) -> tuple[list[dict[str, Any]], np.ndarray, np.ndarray]:
    """从 100 Hz F0 轨迹检测 4–8 Hz 持续颤音。返回 (episodes, bp_midi, depth)。"""
    t = np.asarray(raw_t, dtype=float)
    midi = np.asarray(raw_midi, dtype=float)
    voiced = np.asarray(raw_voiced, dtype=bool) & np.isfinite(midi)
    n = len(midi)
    if n < 60 or voiced.sum() < 45:
        return [], np.full(n, np.nan), np.full(n, np.nan)
    hop = float(np.median(np.diff(t))) if n > 2 else 0.01
    if not (0.004 <= hop <= 0.03):
        hop = 0.01
    fs = 1.0 / hop
    # 只在短间隙内插值，让带通滤波连续；含长静音的段用掩码拒绝
    ok = np.isfinite(midi)
    filled = np.interp(np.arange(n), np.where(ok)[0], midi[ok])

    lo, hi = 4.2, min(7.6, fs * 0.42)
    if hi <= lo + 0.4:
        return [], np.full(n, np.nan), np.full(n, np.nan)
    try:
        sos = butter(2, [lo, hi], btype="bandpass", fs=fs, output="sos")
        bp = sosfiltfilt(sos, filled - np.mean(filled[ok]))
    except Exception:  # noqa: BLE001
        return [], np.full(n, np.nan), np.full(n, np.nan)
    env = np.abs(hilbert(bp))
    # 近似峰-峰幅度（半波峰值 * sqrt2 * 2 ≈ peak-to-peak）；用 0.20 s 中值平滑
    win = max(5, int(round(0.20 / hop)) | 1)
    depth = _moving_avg(env * 1.4142, win)
    vfrac_win = max(5, int(round(0.30 / hop)) | 1)
    vfrac = _moving_avg(voiced.astype(float), vfrac_win)

    strong = voiced & (vfrac >= 0.72) & (depth >= min_depth_st) & (depth <= 2.2)
    idx_runs = _runs(strong, hop, bridge_s=0.15, min_dur=min_dur_s)
    episodes: list[dict[str, Any]] = []
    for a, b in idx_runs:
        if _frac_true(voiced, a, b) < 0.72:
            continue
        seg_bp = bp[a:b]
        seg_depth = depth[a:b]
        seg_depth = seg_depth[np.isfinite(seg_depth)]
        if seg_depth.size < 5:
            continue
        med_depth = float(np.median(seg_depth))
        if med_depth < min_depth_st:
            continue
        # 排除音高跳变边缘经带通滤波产生的振铃：要求中段 50% 仍保有大部分带通能量
        nb = len(seg_bp)
        if nb >= 8:
            mid_bp = seg_bp[int(nb * 0.25): int(nb * 0.75)]
            full_rms = float(np.sqrt(np.mean(seg_bp ** 2) + _EPS))
            mid_rms = float(np.sqrt(np.mean(mid_bp ** 2) + _EPS))
            if mid_rms / full_rms < 0.55:
                continue
        # 主频：0.8 s 窗 Welch，限制在 4–8 Hz
        p_hz = 5.5
        try:
            nper = min(len(seg_bp), max(16, int(round(0.8 / hop))))
            fr, pxx = welch(seg_bp, fs=fs, nperseg=nper)
            band = (fr >= 4.0) & (fr <= 8.0)
            if band.any() and np.isfinite(pxx[band]).any():
                p_hz = float(fr[band][int(np.argmax(pxx[band]))])
        except Exception:  # noqa: BLE001
            pass
        episodes.append({
            "start": round(float(t[a]), 2),
            "end": round(float(t[min(b, n) - 1]), 2),
            "duration": round(float((b - a) * hop), 2),
            "rate_hz": round(p_hz, 2),
            "depth_st": round(med_depth, 2),
            "a": int(a),
            "b": int(b),
        })
    # 合并相邻/重叠或被短段桥接的颤音段
    merged: list[dict[str, Any]] = []
    for ep in sorted(episodes, key=lambda e: (e["start"], e["end"])):
        if merged and ep["start"] - merged[-1]["end"] <= 0.22:
            prev = merged[-1]
            prev["end"] = ep["end"]
            prev["duration"] = round(prev["end"] - prev["start"], 2)
            prev["depth_st"] = round(max(prev["depth_st"], ep["depth_st"]), 2)
            prev["rate_hz"] = round(0.5 * (prev["rate_hz"] + ep["rate_hz"]), 2)
        else:
            merged.append(dict(ep))
    merged = [e for e in merged if e["duration"] >= min_dur_s]
    # 优先保留最深/最长的 12 段，避免长视频里事件过载
    merged.sort(key=lambda e: (e["duration"], e["depth_st"]), reverse=True)
    merged = sorted(merged[:12], key=lambda e: e["start"])
    return merged, bp, depth


def _video_tremor_response(
    x: np.ndarray,
    t_grid: np.ndarray,
    fps: float,
    episode: dict[str, Any],
    vibrato_mask: np.ndarray,
) -> dict[str, float] | None:
    """单段颤音期间口唇/下颌残留微动（相对局部非颤音浊音基线）。"""
    x = np.asarray(x, dtype=float)
    ok = np.isfinite(x)
    if ok.sum() < 12 or fps <= 0:
        return None
    res = _residual(x, fps)
    # 用该通道整体幅度（而非残差噪声）做尺度：如果口唇/下颌全程几乎静止，
    # 微动绝对量也会很小，不会因为“只剩噪声”而被误当成可见抖动。
    scale = float(np.nanmedian(np.abs(x[ok] - np.nanmedian(x[ok])))) * 1.4826
    if not np.isfinite(scale) or scale < 1e-5:
        scale = float(np.nanstd(x[ok]))
    if not np.isfinite(scale) or scale < 5e-4:
        return {"vib_rms": 0.0, "base_rms": 0.0, "ratio": 0.0}
    rn = res / scale
    a, b = float(episode["start"]), float(episode["end"])
    in_ep = (t_grid >= a) & (t_grid <= b) & np.isfinite(rn)
    local = (np.abs(t_grid - 0.5 * (a + b)) <= 2.5) & (~vibrato_mask) & np.isfinite(rn)
    if in_ep.sum() < 3:
        return None
    vib_rms = float(np.sqrt(np.mean(rn[in_ep] ** 2)))
    base_rms = float(np.sqrt(np.mean(rn[local] ** 2))) if local.sum() >= 5 else float(np.sqrt(np.mean(rn[ok] ** 2)))
    ratio = vib_rms / max(base_rms, 0.22)
    return {"vib_rms": round(vib_rms, 3), "base_rms": round(base_rms, 3), "ratio": round(ratio, 3)}


def _vibrato_audio_video_r(
    bp_raw: np.ndarray,
    raw_t: np.ndarray,
    t_grid: np.ndarray,
    x: np.ndarray,
    fps: float,
    vib_mask: np.ndarray,
) -> float | None:
    """颤音音高调制波形与口唇/下颌微动残差的零滞后/±0.13 s 最大正相关（描述性）。"""
    if fps <= 0 or vib_mask.sum() < 5:
        return None
    a = _safe_interp(raw_t, bp_raw, t_grid, max_gap=0.25)
    res = _residual(x, fps)
    ok = vib_mask & np.isfinite(a) & np.isfinite(res)
    if ok.sum() < 5:
        return None
    aa = a[ok] - np.mean(a[ok])
    vv = res[ok] - np.mean(res[ok])
    if np.std(aa) < 1e-8 or np.std(vv) < 1e-8:
        return None
    n = len(aa)
    max_k = max(1, int(round(0.13 * fps)))
    best = -1.0
    for k in range(-min(max_k, n - 2), min(max_k, n - 2) + 1):
        if k >= 0:
            r = float(np.corrcoef(aa[: n - k], vv[k:])[0, 1])
        else:
            r = float(np.corrcoef(aa[-k:], vv[: n + k])[0, 1])
        if np.isfinite(r) and r > best:
            best = r
    return round(best, 3) if best > -0.99 else None


# --------------------------------------------------------------------------- #
# 2) 高音用力段 vs 口颌/面部吃力反应
# --------------------------------------------------------------------------- #
def _detect_high_effort_events(
    t_grid: np.ndarray,
    fps: float,
    midi_g: np.ndarray,
    db_g: np.ndarray,
    cent_g: np.ndarray,
    voiced_g: np.ndarray,
    noise_floor_db: float,
) -> list[dict[str, Any]]:
    """高音区 + 响度/明亮度偏高的持续段（可能引发吃力/疲惫表情）。"""
    n = len(t_grid)
    if n < 20 or fps <= 0:
        return []
    active = voiced_g & np.isfinite(midi_g) & np.isfinite(db_g) & np.isfinite(cent_g) & (db_g > noise_floor_db + 4.0)
    if int(active.sum()) < max(20, int(2.5 * fps)):
        return []
    midi_vals = midi_g[active]
    db_vals = db_g[active]
    cent_vals = np.log2(np.maximum(cent_g[active], 50.0))
    p20, p50, p80 = np.percentile(midi_vals, [20, 50, 82])
    pitch_cut = float(max(p80, p50 + 1.5))
    db_med = float(np.median(db_vals))
    cent_med = float(np.median(cent_vals))
    db_z = _zscore(db_g, db_vals)
    cent_z = _zscore(cent_g, np.exp2(cent_vals))
    high = active & (midi_g >= pitch_cut)
    # 音高在高位时，响度或明亮度至少有一项不低于中位，排除明显轻声/假声弱唱
    effort = (db_g >= db_med - 0.5) | (cent_z >= 0.0)
    high = high & effort
    runs = _runs(high, 1.0 / fps, bridge_s=0.15, min_dur=0.35)
    events: list[dict[str, Any]] = []
    for a, b in runs:
        if b - a < max(4, int(0.35 * fps)):
            continue
        sl = slice(a, b)
        m_midi = float(np.nanmedian(midi_g[sl]))
        m_db = float(np.nanmedian(db_g[sl]))
        m_cent = float(np.nanmedian(cent_g[sl]))
        db_pct = float(100.0 * np.mean(db_vals <= m_db))
        cent_pct = float(100.0 * np.mean(cent_vals <= np.log2(max(m_cent, 50.0))))
        eff_z = float(np.nanmedian(db_z[sl]) * 0.6 + np.nanmedian(cent_z[sl]) * 0.4)
        events.append({
            "start": round(float(t_grid[a]), 2),
            "end": round(float(t_grid[min(b, n - 1)]), 2),
            "duration": round(float((b - a) / fps), 2),
            "mean_midi": round(m_midi, 1),
            "max_midi": round(float(np.nanmax(midi_g[sl])), 1),
            "mean_db": round(m_db, 1),
            "mean_centroid_hz": round(m_cent, 0),
            "db_percentile": round(db_pct, 0),
            "centroid_percentile": round(cent_pct, 0),
            "effort_z": round(eff_z, 2),
            "a": int(a),
            "b": int(b),
        })
    events.sort(key=lambda e: (e["duration"], e["effort_z"]), reverse=True)
    return sorted(events[:10], key=lambda e: e["start"])


# --------------------------------------------------------------------------- #
# 主入口
# --------------------------------------------------------------------------- #
def analyze_technique_state(
    t_grid: np.ndarray,
    fps: float,
    raw_t: np.ndarray,
    raw_midi: np.ndarray,
    raw_voiced: np.ndarray,
    lipw: np.ndarray,
    gap: np.ndarray,
    jawopen: np.ndarray,
    bs_jaw: np.ndarray,
    iaper: np.ndarray,
    bs_brow_down: np.ndarray,
    bs_frown: np.ndarray,
    bs_eye_squint: np.ndarray,
    bs_cheek: np.ndarray,
    midi_g: np.ndarray,
    db_g: np.ndarray,
    cent_g: np.ndarray,
    voiced_g: np.ndarray,
    noise_floor_db: float,
) -> dict[str, Any]:
    t0 = time.time()
    t_grid = np.asarray(t_grid, dtype=float)
    fps = float(fps)
    n = len(t_grid)
    if n < 20 or fps <= 0:
        return technique_unavailable("视频过短，无法分析演唱技巧对应的口颌状态。", time.time() - t0)

    vis_ok = (
        np.isfinite(gap).sum() >= 10
        and np.isfinite(jawopen).sum() >= 10
        and np.isfinite(lipw).sum() >= 10
        and np.isfinite(bs_brow_down).sum() >= 5
        and np.isfinite(bs_eye_squint).sum() >= 5
    )
    if not vis_ok:
        return technique_unavailable("有效人脸/口颌关键帧不足，无法评估颤音时的口唇微抖与高音时的吃力状态。", time.time() - t0)

    noise_floor_db = float(noise_floor_db) if np.isfinite(noise_floor_db) else -60.0
    eps, bp_raw, depth_raw = _detect_vibrato_episodes(raw_t, raw_midi, raw_voiced)
    strong_eps = [e for e in eps if e["depth_st"] >= 0.30 and e["duration"] >= 0.40]
    vib_seconds = round(sum(e["duration"] for e in eps), 2)
    strong_seconds = round(sum(e["duration"] for e in strong_eps), 2)

    # 颤音覆盖的网格掩码（用于局部基线排除颤音段）
    vib_mask = np.zeros(n, dtype=bool)
    for e in eps:
        vib_mask |= (t_grid >= e["start"]) & (t_grid <= e["end"])

    # 颤音 → 可见口唇/下颌微抖
    vib_events: list[dict[str, Any]] = []
    vib_pass = 0
    vib_assessable = 0
    v_ratios: list[float] = []
    v_rs: list[float] = []
    if strong_seconds >= 1.2 and len(strong_eps) >= 3:
        for e in strong_eps:
            chans: dict[str, dict[str, float] | None] = {
                "lipw": _video_tremor_response(lipw, t_grid, fps, e, vib_mask),
                "gap": _video_tremor_response(gap, t_grid, fps, e, vib_mask),
                "jawopen": _video_tremor_response(jawopen, t_grid, fps, e, vib_mask),
            }
            valid = {k: v for k, v in chans.items() if v is not None}
            if not valid:
                continue
            ratio_med = float(np.median([v["ratio"] for v in valid.values()]))
            strength = max(float(v["vib_rms"]) for v in valid.values())
            # 可见微抖：相对局部基线明显抬升，且具有不可忽略的绝对微动幅度
            passed = bool(
                (ratio_med >= 1.10 and strength >= 0.10)
                or (max(v["ratio"] for v in valid.values()) >= 1.35 and strength >= 0.12)
            )
            r_val = None
            for ch_arr in (lipw, gap, jawopen):
                rr = _vibrato_audio_video_r(bp_raw, raw_t, t_grid, ch_arr, fps, vib_mask)
                if rr is not None:
                    r_val = rr if r_val is None else max(r_val, rr)
            if r_val is not None:
                v_rs.append(r_val)
            v_ratios.append(ratio_med)
            vib_assessable += 1
            if passed:
                vib_pass += 1
            vib_events.append({
                "kind": "vibrato_low_motion",
                "start": e["start"],
                "end": e["end"],
                "duration": e["duration"],
                "rate_hz": e["rate_hz"],
                "depth_st": e["depth_st"],
                "visual_tremor_ratio": round(ratio_med, 2),
                "visual_tremor_rms": round(strength, 2),
                "audio_video_r": r_val,
                "passed": passed,
                "time_range": [e["start"], e["end"]],
            })

    vib_comp: dict[str, Any] | None = None
    if vib_assessable >= 3:
        pass_rate = vib_pass / max(1, vib_assessable)
        vib_score = float(np.clip(50.0 + (0.5 - pass_rate) * 38.0, 28.0, 74.0))
        if v_ratios and vib_pass == 0 and float(np.median(v_ratios)) <= 0.65:
            vib_score = min(74.0, vib_score + 2.0)
        vib_comp = {
            "key": "vibrato_visual",
            "name": "颤音—口唇/下颌微抖",
            "weight": 0.40,
            "score": round(vib_score, 1),
            "headline": ("可见微抖与颤音较一致" if pass_rate >= 0.55 else
                         "可见微抖偏少" if pass_rate >= 0.25 else "强颤音时口唇/下颌几乎静止"),
            "detail": (
                f"检出 {len(strong_eps)} 段强颤音（共 {strong_seconds:.1f} s，主频中位 "
                f"{np.median([e['rate_hz'] for e in strong_eps]):.1f} Hz，深度中位 "
                f"{np.median([e['depth_st'] for e in strong_eps]):.2f} 半音）；其中 {vib_pass}/{vib_assessable} 段"
                f"可见口唇/下颌微抖（可见微动/局部基线中位比 {np.median(v_ratios):.2f}）。"
                "真人持续颤音时口唇/下颌常有同频微动，但喉部主导、闭口音或 15 fps 抽帧下也可能不明显。"
            ),
        }

    # 高音用力段 → 口颌打开/面部吃力
    high_events_raw = _detect_high_effort_events(t_grid, fps, midi_g, db_g, cent_g, voiced_g, noise_floor_db)
    high_events: list[dict[str, Any]] = []
    high_pass = 0
    high_assessable = 0
    mouth_deltas: list[float] = []
    strain_deltas: list[float] = []

    # 先按全部有效帧构造口颌打开与面部吃力复合 z（视觉尺度）
    gap_z = _zscore(gap, floor=0.035)
    jaw_z = _zscore(jawopen, floor=0.045)
    bs_jaw_z = _zscore(bs_jaw, floor=0.045) if np.isfinite(bs_jaw).sum() >= 10 else np.full(n, np.nan)
    iaper_z = _zscore(iaper, floor=0.04) if np.isfinite(iaper).sum() >= 10 else np.full(n, np.nan)
    mouth_parts = [p for p in (gap_z, jaw_z, bs_jaw_z, iaper_z) if np.isfinite(p).sum() >= 10]
    mouth_state = np.nanmean(np.vstack(mouth_parts), axis=0) if mouth_parts else np.full(n, np.nan)
    strain_parts = [
        p for p in (
            _zscore(bs_brow_down, floor=0.12) if np.isfinite(bs_brow_down).sum() >= 5 else None,
            _zscore(bs_eye_squint, floor=0.12) if np.isfinite(bs_eye_squint).sum() >= 5 else None,
            _zscore(bs_cheek, floor=0.12) if np.isfinite(bs_cheek).sum() >= 5 else None,
            _zscore(bs_frown, floor=0.12) if np.isfinite(bs_frown).sum() >= 5 else None,
        ) if p is not None
    ]
    strain_state = np.nanmean(np.vstack(strain_parts), axis=0) if strain_parts else np.full(n, np.nan)

    if len(high_events_raw) >= 2 and sum(e["duration"] for e in high_events_raw) >= 0.8:
        all_high_mask = np.zeros(n, dtype=bool)
        for he in high_events_raw:
            all_high_mask[he["a"]:he["b"]] = True
        for e in high_events_raw:
            a, b = e["a"], e["b"]
            ep_mask = np.zeros(n, dtype=bool)
            ep_mask[a:b] = True
            # 局部基线：目标段 ±3 s 内、排除全部高音段且有效视觉帧，避免邻近高音段污染基线
            local = (t_grid >= e["start"] - 3.0) & (t_grid <= e["end"] + 3.0) & (~all_high_mask)
            local &= np.isfinite(mouth_state) & np.isfinite(strain_state)
            if local.sum() < 5:
                continue
            in_ok = ep_mask & np.isfinite(mouth_state) & np.isfinite(strain_state)
            if in_ok.sum() < 3:
                continue
            mouth_delta = float(np.nanmedian(mouth_state[in_ok]) - np.nanmedian(mouth_state[local]))
            strain_delta = float(np.nanmedian(strain_state[in_ok]) - np.nanmedian(strain_state[local]))
            passed = bool((mouth_delta >= 0.35) or (strain_delta >= 0.30) or (mouth_delta + strain_delta >= 0.42))
            high_assessable += 1
            mouth_deltas.append(mouth_delta)
            strain_deltas.append(strain_delta)
            if passed:
                high_pass += 1
            high_events.append({
                "kind": "high_note_low_effort_face",
                "start": e["start"],
                "end": e["end"],
                "duration": e["duration"],
                "mean_midi": e["mean_midi"],
                "max_midi": e["max_midi"],
                "mean_db": e["mean_db"],
                "mean_centroid_hz": e["mean_centroid_hz"],
                "db_percentile": e["db_percentile"],
                "centroid_percentile": e["centroid_percentile"],
                "effort_z": e["effort_z"],
                "mouth_delta": round(mouth_delta, 2),
                "strain_delta": round(strain_delta, 2),
                "passed": passed,
                "time_range": [e["start"], e["end"]],
            })

    high_comp: dict[str, Any] | None = None
    if high_assessable >= 2:
        pass_rate = high_pass / max(1, high_assessable)
        high_score = float(np.clip(50.0 + (0.5 - pass_rate) * 40.0, 28.0, 74.0))
        high_comp = {
            "key": "high_note_effort",
            "name": "高音用力—口颌/面部吃力反应",
            "weight": 0.60,
            "score": round(high_score, 1),
            "headline": ("高音时口颌/面部参与明显" if pass_rate >= 0.55 else
                         "高音时吃力反应偏少" if pass_rate >= 0.25 else "高音用力段口颌/面部几乎无反应"),
            "detail": (
                f"检出 {len(high_events_raw)} 段高音用力段（≥{float(np.median([e['mean_midi'] for e in high_events_raw])):.1f} MIDI，"
                f"响度/明亮度偏高），其中 {high_pass}/{high_assessable} 段可见口颌张开或挤眼/皱眉/面中部收紧增加"
                f"（口颌变化中位 {np.median(mouth_deltas):+.2f} z，面部吃力变化中位 {np.median(strain_deltas):+.2f} z）。"
                "真人唱高音用力时通常会出现张口、下颌打开或面中部紧张；假声/轻声高音或表情克制者可不明显。"
            ),
        }

    comps = [c for c in (vib_comp, high_comp) if c is not None]
    if not comps:
        return {
            "available": True,
            "applicable": False,
            "verdict": "not_applicable",
            "label": "未检出可评估技巧段",
            "tone": "neutral",
            "headline": "未检出足够的强颤音或高音用力段",
            "summary": (
                "这段视频里没有同时满足时长的强颤音段（≥1.2 s、至少 3 段）或高音用力段（≥0.8 s、至少 2 段），"
                "无法据此判断技巧与口颌状态是否一致；不影响综合分。"
            ),
            "score": None,
            "components": [],
            "events": [],
            "metrics": {"analyzed_seconds": round(n / fps, 2), "vibrato_seconds": vib_seconds,
                        "high_effort_events": len(high_events_raw)},
            "metrics_cards": [],
            "explanations": {"for_ai": [], "for_real": [], "caveats": [_default_caveat()]},
            "elapsed_seconds": round(time.time() - t0, 2),
        }

    # 可用分量重新归一权重，保持展示权重和严格为 1.00
    wsum = sum(c["weight"] for c in comps)
    for c in comps:
        c["weight"] = round(c["weight"] / wsum, 2)
    diff_w = round(1.0 - sum(c["weight"] for c in comps), 2)
    if diff_w != 0.0 and comps:
        comps[-1]["weight"] = round(comps[-1]["weight"] + diff_w, 2)
    for c in comps:
        c["weighted"] = round(c["score"] * c["weight"], 2)
        c["level"] = "ai" if c["score"] >= 58 else ("real" if c["score"] <= 42 else "neutral")
    score = float(np.clip(sum(c["score"] * c["weight"] for c in comps), 5.0, 95.0))

    if score >= 64:
        verdict, label, tone = "suspicious", "技巧—口颌状态明显失配", "ai"
        headline = "强颤音/高音用力时，口唇与面部状态明显跟不上声音技巧"
    elif score >= 56:
        verdict, label, tone = "weak", "技巧—口颌状态弱疑点", "ai_soft"
        headline = "部分歌唱技巧段的口颌/面部状态与声音不完全匹配"
    elif score <= 42:
        verdict, label, tone = "natural", "技巧—口颌状态较协调", "real"
        headline = "颤音与高音用力段可见相应的口唇/面部反应"
    else:
        verdict, label, tone = "normal", "技巧—口颌状态处于常见范围", "neutral"
        headline = "歌唱技巧与口颌/面部状态未达到明显失配阈值"

    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    failed_vib = [e for e in vib_events if not e["passed"]]
    passed_vib = [e for e in vib_events if e["passed"]]
    failed_high = [e for e in high_events if not e["passed"]]
    passed_high = [e for e in high_events if e["passed"]]

    for e in sorted(failed_vib, key=lambda x: (x["duration"], x["depth_st"]), reverse=True)[:4]:
        for_ai.append({
            "title": "强颤音段口唇/下颌缺少可见微抖",
            "detail": (
                f"{e['start']:.2f}–{e['end']:.2f} s（{e['duration']:.2f} s）：音频颤音 {e['rate_hz']:.1f} Hz、"
                f"深度 {e['depth_st']:.2f} 半音，但可见微动/局部基线仅 {e['visual_tremor_ratio']:.2f}、"
                f"残留 RMS {e['visual_tremor_rms']:.2f} z；喉部主导颤音、闭口音或抽帧会削弱可见抖动。"
            ),
            "strength": round(min(0.95, 0.35 + 0.35 * min(1.0, e["duration"] / 2.0) + 0.2 * min(1.0, e["depth_st"] / 1.2)), 2),
            "key": "vibrato_low_motion",
            "time_ranges": [[e["start"], e["end"]]],
        })
    for e in sorted(failed_high, key=lambda x: (x["duration"], x["effort_z"]), reverse=True)[:4]:
        for_ai.append({
            "title": "高音用力段口颌/面部缺少吃力反应",
            "detail": (
                f"{e['start']:.2f}–{e['end']:.2f} s（{e['duration']:.2f} s）：音高中位 MIDI {e['mean_midi']:.1f}"
                f"（最高 {e['max_midi']:.1f}）、响度 {e['mean_db']:.1f} dB（第 {e['db_percentile']:.0f} 百分位）、"
                f"谱质心 {e['mean_centroid_hz']:.0f} Hz（第 {e['centroid_percentile']:.0f} 百分位）；"
                f"但相对局部基线口颌打开变化 {e['mouth_delta']:+.2f} z、面部吃力变化 {e['strain_delta']:+.2f} z。"
            ),
            "strength": round(min(0.95, 0.36 + 0.35 * min(1.0, e["duration"] / 2.0) + 0.15 * min(1.0, abs(e["mouth_delta"]) / 0.8)), 2),
            "key": "high_note_low_effort_face",
            "time_ranges": [[e["start"], e["end"]]],
        })
    if passed_vib:
        e = max(passed_vib, key=lambda x: x["duration"])
        for_real.append({
            "title": "颤音段可见口唇/下颌微抖（同向线索）",
            "detail": (
                f"{e['start']:.2f}–{e['end']:.2f} s：音频颤音 {e['rate_hz']:.1f} Hz、{e['depth_st']:.2f} 半音，"
                f"口唇/下颌可见微动相对局部基线 {e['visual_tremor_ratio']:.2f} 倍（{len(passed_vib)}/{vib_assessable} 段通过）。"
            ),
            "strength": round(min(0.9, 0.3 + 0.35 * (len(passed_vib) / max(1, vib_assessable))), 2),
            "key": "vibrato_visible_tremor",
            "time_ranges": [[e["start"], e["end"]]],
        })
    if passed_high:
        e = max(passed_high, key=lambda x: (x["duration"], abs(x["mouth_delta"]) + abs(x["strain_delta"])))
        for_real.append({
            "title": "高音用力段口颌/面部参与增加（同向线索）",
            "detail": (
                f"{e['start']:.2f}–{e['end']:.2f} s：音高中位 MIDI {e['mean_midi']:.1f}、响度 {e['mean_db']:.1f} dB，"
                f"口颌打开变化 {e['mouth_delta']:+.2f} z、面部吃力变化 {e['strain_delta']:+.2f} z"
                f"（{len(passed_high)}/{high_assessable} 段通过）。"
            ),
            "strength": round(min(0.9, 0.3 + 0.35 * (len(passed_high) / max(1, high_assessable))), 2),
            "key": "high_note_effort_response",
            "time_ranges": [[e["start"], e["end"]]],
        })
    for_ai.sort(key=lambda x: x.get("strength", 0), reverse=True)
    for_real.sort(key=lambda x: x.get("strength", 0), reverse=True)

    caveats = [
        "MediaPipe 478 点只能追踪脸/下颌/口唇，看不到喉部与声带；所谓「喉部抖动」并未被直接测量，本模块只以口唇/下颌可见微抖与面部吃力反应作代理。",
        "15 fps 抽帧、视频压缩、帧间平滑/美颜会明显衰减 4–8 Hz 的细小抖动；强颤音也可能主要由喉部控制，嘴唇与下颌本来就动得很少。",
        "高音弱唱/假声/头声不一定显得吃力；闭口音、圆唇音、手持麦遮挡、侧脸、紧张或习惯性面无表情都会让口颌/面部反应偏少。",
        "技巧表现因人、因歌、因段落而异；本模块只作旁证，不改 AV 五分量、不改声画调整与综合概率，不能单独定性，需回放切片并与声画同步、咬字、口腔、音轨检测联合核对。",
    ]

    metrics = {
        "analyzed_seconds": round(n / fps, 2),
        "vibrato_episodes": len(eps),
        "strong_vibrato_episodes": len(strong_eps),
        "vibrato_seconds": vib_seconds,
        "strong_vibrato_seconds": strong_seconds,
        "vibrato_rate_hz_median": round(float(np.median([e["rate_hz"] for e in strong_eps])), 2) if strong_eps else None,
        "vibrato_depth_st_median": round(float(np.median([e["depth_st"] for e in strong_eps])), 2) if strong_eps else None,
        "vibrato_visual_assessable": vib_assessable,
        "vibrato_visual_pass": vib_pass,
        "vibrato_visual_pass_rate": round(vib_pass / vib_assessable, 3) if vib_assessable else None,
        "vibrato_visual_tremor_ratio_median": round(float(np.median(v_ratios)), 2) if v_ratios else None,
        "vibrato_visual_audio_r_max": round(max(v_rs), 3) if v_rs else None,
        "high_note_events": len(high_events_raw),
        "high_note_assessable": high_assessable,
        "high_note_pass": high_pass,
        "high_note_pass_rate": round(high_pass / high_assessable, 3) if high_assessable else None,
        "high_note_mouth_delta_median": round(float(np.median(mouth_deltas)), 2) if mouth_deltas else None,
        "high_note_strain_delta_median": round(float(np.median(strain_deltas)), 2) if strain_deltas else None,
    }

    cards: list[dict[str, str]] = []
    if vib_assessable:
        cards.append({
            "label": "颤音—口唇微抖",
            "value": f"{vib_pass}/{vib_assessable} 段可见 · 指数 {vib_comp['score']:.0f}/100" if vib_comp else f"{vib_pass}/{vib_assessable}",
            "hint": f"强颤音 {strong_seconds:.1f} s · {metrics['vibrato_rate_hz_median']} Hz · 深度 {metrics['vibrato_depth_st_median']} 半音；仅以口唇/下颌可见微动为代理，不直接测喉部，仅旁证不改分",
        })
    if high_assessable:
        cards.append({
            "label": "高音用力—面部反应",
            "value": f"{high_pass}/{high_assessable} 段有反应 · 指数 {high_comp['score']:.0f}/100" if high_comp else f"{high_pass}/{high_assessable}",
            "hint": "高音区且响度/明亮度偏高段，口颌打开或挤眼/皱眉/面中部收紧是否比局部基线增加；假声/弱唱可无明显吃力，仅旁证不改分",
        })

    return {
        "available": True,
        "applicable": True,
        "verdict": verdict,
        "label": label,
        "tone": tone,
        "headline": headline,
        "summary": (
            f"检出 {len(strong_eps)} 段强颤音（{strong_seconds:.1f} s）与 {len(high_events_raw)} 段高音用力段（{sum(e['duration'] for e in high_events_raw):.1f} s）；"
            f"口颌/面部反应综合异常指数 {score:.0f}/100（≥64 强疑点，56–63 弱疑点，≤42 较协调）。"
            "只作旁证，不改变综合 AI 概率；请回放可疑片段核对。"
        ),
        "score": round(score, 1),
        "components": comps,
        "events": vib_events[:8] + high_events[:8],
        "vibrato_events": vib_events,
        "high_note_events": high_events,
        "metrics": metrics,
        "metrics_cards": cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "elapsed_seconds": round(time.time() - t0, 2),
    }