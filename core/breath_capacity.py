"""气口—超长句/超长音生理一致性旁证（视频+音频，旁证不改综合概率）。

回应的现象：有些 AI 假唱/合成演唱会出现超出常见人类生理范围的连续演唱——长时间
不换气的超长乐句、持续很久的单一长音，或画面显示「刚换了一口气 / 气口短促且浅」
但音轨仍接着一段很长的连续发声。本模块把三件事分开测量，再用视频可见口型做交叉
核对：

1) 音频连续段：在能量门限与浊音掩码上找连续演唱段（可桥接 ≤60 ms 的辅音闭口），
   并在连续段内用平滑音高找「同一音高持续」的长音。常见通俗/流行演唱的乐句多在
   数秒到十秒左右；正常成年人的肺活量与可控呼气量存在巨大个体差异，经过训练的
   歌手可以唱出十几秒甚至更长的单音/乐句，因此本模块绝不把阈值当作「人类不可能」
   的生理定律，只把**远超常模**的段落标为可疑旁证并提示回放核对。
2) 气口与支撑：看超长段之前有没有可换气的停顿（音频非活跃/非浊音间隙），以及该
   停顿/可见吸气相对于随后连续段是否过短、过浅，计算「支撑比」= 连续段时长 /
   气口时长。这里的「支撑比」只是声画联合的保守代理，不是肺活量或呼吸流量测量。
3) 视频气口对应：MediaPipe 478 点没有人脸胸腹/肩部关键点，只能看口周张开（内唇
   间距 + 下颌 open blendshape）的短时变化。画面在音频停顿处出现张口吸气口型，
   视为可见吸气；若音频有明显吸气声但画面口型基本闭合，或持续长音中画面出现
   深吸气式张口而音频毫不中断，记为「气口不对应」弱疑点。

本模块只作旁证，不改变 AV 五分量、声画置信度、综合 AI 概率与同曲判定；不能单独
定性 AI 假唱，也不能用单一阈值否定高水平歌手。任何可疑事件都应回放原始视频/音频
切片核对，并优先使用无损伤的原文件与更长片段。
"""
from __future__ import annotations

import logging
import math
import time
from typing import Any

import numpy as np
from scipy.ndimage import median_filter

log = logging.getLogger("voicetrace.breath_capacity")

BREATH_CAPACITY_VERSION = 1

# 公开阈值（供文档/测试/校准引用）；改动必须同步 tests/test_breath_capacity.py 与文档。
BREATH_CAPACITY_THRESHOLDS: dict[str, float] = {
    # 分量权重（可用分量按比例重新归一）
    "long_run_weight": 0.45,
    "breath_support_weight": 0.35,
    "visual_consistency_weight": 0.20,
    # 连续演唱/活跃掩码
    "active_above_noise_db": 6.0,
    "active_floor_db": -42.0,
    "run_bridge_s": 0.06,
    "run_max_internal_gap_s": 0.08,
    "run_min_active_frac": 0.80,
    # 进入本旁证评估的最低时长
    "eval_run_s": 10.0,
    "eval_note_s": 8.0,
    # 长句/长音起疑与升级阈值
    "phrase_suspect_s": 12.0,
    "phrase_mid_s": 20.0,
    "phrase_extreme_s": 30.0,
    "note_suspect_s": 10.0,
    "note_mid_s": 16.0,
    "note_extreme_s": 24.0,
    # 单音识别（音高单位为半音；允许常见颤音幅度）
    "note_smooth_s": 0.31,
    "note_step_frames": 5,
    "note_pitch_range_st": 2.2,
    "note_pitch_dev_st": 1.6,
    "note_min_pitch_coverage": 0.60,
    # 前气口
    "pre_gap_max_s": 1.5,
    "no_gap_s": 0.10,
    "short_gap_s": 0.30,
    "brief_pause_s": 0.42,
    "breath_like_min_gap_s": 0.08,
    "breath_like_max_gap_s": 1.20,
    "breath_like_flat_min": 0.045,
    "breath_like_cent_min": 1800.0,
    "breath_like_above_noise_db": 6.0,
    "breath_like_floor_db": -46.0,
    # 视频口型代理
    "video_min_valid_frames": 6,
    "video_min_coverage": 0.30,
    "visual_jaw_weight": 0.55,
    "visual_baseline_pre_s": 1.0,
    "visual_baseline_margin_s": 0.12,
    "visual_window_pre_pad_s": 0.10,
    "visual_window_post_pad_s": 0.18,
    "visual_after_baseline_start_s": 0.40,
    "visual_after_baseline_end_s": 1.00,
    "visual_min_baseline_frames": 4,
    "visual_breath_min_exc": 1.20,
    "visual_breath_min_halfwidth_s": 0.08,
    "visual_breath_ratio_min": 1.15,
    "visual_deep_exc": 2.00,
    "visual_deep_halfwidth_s": 0.30,
    "visual_deep_ratio": 1.25,
    "visual_short_halfwidth_s": 0.22,
    "visual_short_exc": 1.80,
    "visual_short_ratio": 1.25,
    "visual_absent_baseline_gap_max": 0.15,
    "visual_absent_peak_margin": 1.25,
    # 持续长音内的「疑似张口吸气但音频不断」严格条件
    "gasp_min_exc": 2.80,
    "gasp_min_gap_ratio": 1.60,
    "gasp_min_peak_gap": 0.15,
    "gasp_context_s": 0.65,
    "gasp_exclude_s": 0.18,
    "gasp_min_halfwidth_s": 0.08,
    "gasp_max_halfwidth_s": 0.45,
    "gasp_audio_context_s": 0.20,
    "gasp_audio_active_min": 0.90,
    "gasp_audio_dip_db_max": 2.0,
    "gasp_merge_s": 0.80,
    "gasp_max_per_note": 5,
    # 支撑比与计分
    "support_ratio_neutral": 35.0,
    "support_ratio_strong": 100.0,
    "single_modality_shrink": 0.85,
    "weak_score": 56.0,
    "strong_score": 64.0,
    "normal_cap": 42.0,
    "neutral_cap": 55.0,
    "weak_cap": 63.5,
    "strong_gate_points": 3,
    "min_strong_run_s": 14.0,
    "min_strong_note_s": 12.0,
    "min_weak_run_s": 12.0,
    "min_weak_note_s": 10.0,
}

_DEFAULT_CAVEAT = (
    "本模块仅作旁证，不进入 AV 五分量、声画置信度、综合 AI 概率与同曲判定，不能单独定性 AI 假唱；"
    "所有可疑长句/长音/气口事件必须回放原始视频与音频切片人工核对。"
)


def _default_caveats() -> list[str]:
    return [
        "人类肺活量与可控呼气量个体差异很大：经过训练的歌手、特殊呼吸技巧或录音拼接/剪辑可能唱出十几秒乃至更长的乐句/单音；"
        "本模块阈值只表示「远超常见常模、建议重点复核」，不是「人类不可能」的生理定律。",
        "声画联合分析只读取前 60 秒（或文件时长）：片段开头没有前文，无法判断进入片段前是否已经换气；超长段落在片段边界被截断、"
        "整曲超过 60 秒时，必须看完整原文件与更长视频。",
        "人声分离、降噪、压缩、混响与伴奏/和声串入会掩盖或伪造气口；持续伴奏/和声可能把本来有停顿的片段填成连续有声，"
        "反之气声被降噪削弱也不等于真人没有换气。",
        "视频只把口周张开/下颌运动作为可见吸气代理：没有胸腹、肩部关键点，鼻子吸气、侧脸、低头、麦克风遮挡、口罩、低分辨率、"
        "15 fps 抽帧与美颜都会漏检；不能据此测量肺活量、吸气量或真实呼吸流量。",
        "本模块尚无确认的 AI 阳性样本校准强/弱门槛；支撑比只是连续段时长与气口时长的比值，不是呼吸生理测量；"
        "只作旁证，不进入综合评分，请回放切片并优先使用无损伤原始文件核对。",
    ]


def breath_capacity_unavailable(reason: str, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "not_applicable",
        "label": "证据不足",
        "tone": "neutral",
        "headline": "气口—长句长音生理一致性证据不足",
        "summary": reason,
        "score": None,
        "components": [],
        "events": [],
        "mismatch_events": [],
        "matched_events": [],
        "metrics": {},
        "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": _default_caveats()},
        "elapsed_seconds": round(float(elapsed), 2),
    }


# --------------------------------------------------------------------------- #
# 数值小工具
# --------------------------------------------------------------------------- #
def _finite_arr(x: Any, n: int | None = None) -> np.ndarray:
    a = np.asarray(x, dtype=float).reshape(-1)
    if n is not None:
        if a.size < n:
            a = np.pad(a, (0, n - a.size), constant_values=np.nan)
        elif a.size > n:
            a = a[:n]
    return a


def _finite_med(a: np.ndarray, default: float = float("nan")) -> float:
    v = a[np.isfinite(a)]
    return float(np.median(v)) if v.size else float(default)


def _finite_mean(a: np.ndarray, default: float = float("nan")) -> float:
    v = a[np.isfinite(a)]
    return float(np.mean(v)) if v.size else float(default)


def _zscore(a: np.ndarray) -> np.ndarray:
    a = np.asarray(a, dtype=float)
    v = a[np.isfinite(a)]
    if not v.size:
        return np.zeros_like(a)
    mu = float(np.mean(v))
    sd = float(np.std(v))
    if sd < 1e-9:
        return np.zeros_like(a)
    return np.clip((a - mu) / sd, -6.0, 6.0)


def _active_runs(active: np.ndarray, hop_s: float, T: dict[str, float]) -> list[dict[str, Any]]:
    """返回活跃连续段（可桥接 base_bridge 内的小闭口）；桥接后仍需满足覆盖率。"""
    n = int(active.size)
    if n == 0:
        return []
    raw: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if not active[i]:
            i += 1
            continue
        j = i + 1
        while j < n and active[j]:
            j += 1
        raw.append((i, j))
        i = j
    if not raw:
        return []
    bridge_frames = int(round(float(T["run_bridge_s"]) / max(hop_s, 1e-4)))
    max_gap_frames = int(round(float(T["run_max_internal_gap_s"]) / max(hop_s, 1e-4)))
    merged: list[tuple[int, int]] = [raw[0]]
    for a, b in raw[1:]:
        pa, pb = merged[-1]
        gap = a - pb
        if gap <= bridge_frames and gap <= max_gap_frames:
            merged[-1] = (pa, b)
        else:
            merged.append((a, b))
    min_frac = float(T["run_min_active_frac"])
    out: list[dict[str, Any]] = []
    for a, b in merged:
        dur = (b - a) * hop_s
        if dur <= 0:
            continue
        frac = float(active[a:b].mean()) if b > a else 0.0
        if frac < min_frac:
            continue
        out.append({
            "i0": a, "i1": b, "start": a * hop_s, "end": b * hop_s,
            "duration_s": round(dur, 3), "active_frac": round(frac, 3),
        })
    return out


def _sustained_notes(
    active: np.ndarray,
    midi: np.ndarray,
    hop_s: float,
    runs: list[dict[str, Any]],
    T: dict[str, float],
) -> list[dict[str, Any]]:
    """在活跃连续段内找音高平稳的持续单音（20 Hz 抽样，允许常见颤音）。"""
    n = int(midi.size)
    if n == 0:
        return []
    step = max(1, int(T["note_step_frames"]))
    smooth_n = max(3, int(round(float(T["note_smooth_s"]) / (hop_s * step))))
    if smooth_n % 2 == 0:
        smooth_n += 1
    p_range = float(T["note_pitch_range_st"])
    p_dev = float(T["note_pitch_dev_st"])
    min_cov = float(T["note_min_pitch_coverage"])
    notes: list[dict[str, Any]] = []
    for r in runs:
        i0, i1 = int(r["i0"]), int(r["i1"])
        if (i1 - i0) * hop_s < float(T["eval_note_s"]) - 1e-6:
            continue
        idx = np.arange(i0, i1, step, dtype=int)
        if idx.size < 8:
            continue
        m = np.asarray(midi[idx], dtype=float)
        valid = np.isfinite(m)
        cov = float(valid.mean())
        if cov < min_cov:
            continue
        if valid.sum() >= 4:
            m = np.interp(np.arange(m.size), np.flatnonzero(valid), m[valid])
        else:
            continue
        try:
            ms = median_filter(m, size=smooth_n, mode="nearest")
        except Exception:
            ms = m
        # 两指针滑窗：平滑后音高跨度与偏离中位数都不超过阈值
        best_len = 0
        best_a = 0
        best_b = 0
        a = 0
        for b in range(1, ms.size + 1):
            while a < b:
                seg = ms[a:b]
                if seg.size < 2:
                    break
                lo, hi = np.percentile(seg, [5, 95])
                med = float(np.median(seg))
                dev = float(np.max(np.abs(seg - med)))
                if (hi - lo) <= p_range and dev <= p_dev:
                    break
                a += 1
            if b - a > best_len:
                best_len = b - a
                best_a, best_b = a, b
        if best_len <= 0:
            continue
        dur = float((idx[best_b - 1] - idx[best_a]) * hop_s + step * hop_s)
        if dur < float(T["eval_note_s"]) - 1e-6:
            continue
        seg = ms[best_a:best_b]
        lo, hi = np.percentile(seg, [5, 95])
        notes.append({
            "type": "long_note",
            "i0": int(idx[best_a]),
            "i1": int(min(i1, idx[best_b - 1] + step)),
            "start": round(float(idx[best_a] * hop_s), 3),
            "end": round(float(min(i1, idx[best_b - 1] + step) * hop_s), 3),
            "duration_s": round(dur, 3),
            "pitch_range_st": round(float(hi - lo), 2),
            "pitch_median_midi": round(float(np.median(seg)), 2),
            "pitch_coverage": round(cov, 3),
            "parent_run_start": round(float(r["start"]), 3),
            "parent_run_end": round(float(r["end"]), 3),
        })
    notes.sort(key=lambda d: -float(d["duration_s"]))
    return notes


# --------------------------------------------------------------------------- #
# 视频口型代理
# --------------------------------------------------------------------------- #
def _prepare_video_openness(rows: list[dict[str, Any]] | None) -> dict[str, Any]:
    """提取口周张开代理：内唇间距 gap + 0.55×下颌 open。"""
    if not rows:
        return {"ok": False, "reason": "无视频人脸时序"}
    tv: list[float] = []
    gap: list[float] = []
    jaw: list[float] = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("ok"):
            continue
        t = r.get("t")
        g = r.get("gap")
        if t is None or g is None:
            continue
        try:
            tf = float(t)
            gf = float(g)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(tf) and math.isfinite(gf)) or gf <= 0.0:
            continue
        j = r.get("bs_jaw")
        try:
            jf = float(j) if j is not None else float("nan")
        except (TypeError, ValueError):
            jf = float("nan")
        tv.append(tf)
        gap.append(gf)
        jaw.append(jf)
    if len(tv) < int(BREATH_CAPACITY_THRESHOLDS["video_min_valid_frames"]):
        return {"ok": False, "reason": "有效人脸帧不足"}
    order = np.argsort(np.asarray(tv))
    t_arr = np.asarray(tv, dtype=float)[order]
    gap_arr = np.asarray(gap, dtype=float)[order]
    jaw_arr = np.asarray(jaw, dtype=float)[order]
    # 去重时间（同一时间只保留首帧）
    uniq = np.concatenate([[True], np.diff(t_arr) > 1e-4])
    t_arr, gap_arr, jaw_arr = t_arr[uniq], gap_arr[uniq], jaw_arr[uniq]
    gap_z = _zscore(gap_arr)
    jaw_ok = np.isfinite(jaw_arr) & (jaw_arr >= 0.0)
    jaw_z = _zscore(np.where(jaw_ok, jaw_arr, 0.0)) if jaw_ok.sum() >= 4 else np.zeros_like(gap_arr)
    openness = gap_z + float(BREATH_CAPACITY_THRESHOLDS["visual_jaw_weight"]) * jaw_z
    dt = float(np.median(np.diff(t_arr))) if t_arr.size >= 2 else 1.0 / 15.0
    dt = max(0.02, min(0.15, dt))
    return {
        "ok": True,
        "t": t_arr,
        "gap": gap_arr,
        "openness": openness,
        "dt": dt,
        "n": int(t_arr.size),
        "t_min": float(t_arr[0]),
        "t_max": float(t_arr[-1]),
        "reason": "",
    }


def _video_breath_before_run(
    vid: dict[str, Any],
    pre_gap_start: float,
    run_start: float,
    T: dict[str, float],
) -> dict[str, Any]:
    """检查连续段开始前（音频停顿窗口内）是否有可见张口吸气口型。"""
    base_none = {
        "evaluated": False, "present": False, "deep": False, "short_shallow": False,
        "clear_absent": False, "peak_exc": None, "half_width_s": None,
        "peak_gap_ratio": None, "peak_gap": None, "base_gap": None,
        "peak_time": None, "note": "窗口内有效人脸帧不足",
    }
    if not vid.get("ok"):
        base_none["note"] = str(vid.get("reason") or "无视频人脸时序")
        return base_none
    tv = vid["t"]
    openness = vid["openness"]
    gap = vid["gap"]
    # 无停顿或极短停顿时，也在起唱前 0.35 s 内找可能的快速吸气
    if run_start - pre_gap_start >= 0.08:
        w0 = pre_gap_start - float(T["visual_window_pre_pad_s"])
        w1 = run_start + float(T["visual_window_post_pad_s"])
        b0 = pre_gap_start - float(T["visual_baseline_pre_s"])
        b1 = pre_gap_start - float(T["visual_baseline_margin_s"])
        fallback_b0 = run_start + float(T["visual_after_baseline_start_s"])
        fallback_b1 = run_start + float(T["visual_after_baseline_end_s"])
    else:
        w0 = run_start - 0.35
        w1 = run_start + float(T["visual_window_post_pad_s"])
        b0 = run_start - 1.0
        b1 = run_start - 0.36
        fallback_b0 = run_start + 0.55
        fallback_b1 = run_start + 1.10
    wmask = (tv >= w0) & (tv <= w1)
    bmask = (tv >= b0) & (tv <= b1)
    min_base = int(T["visual_min_baseline_frames"])
    if int(bmask.sum()) < min_base:
        bmask = (tv >= fallback_b0) & (tv <= fallback_b1)
    if int(wmask.sum()) < 2 or int(bmask.sum()) < min_base:
        return base_none
    w_idx = np.flatnonzero(wmask)
    b_idx = np.flatnonzero(bmask)
    w_open = openness[w_idx]
    k_local = int(np.argmax(w_open))
    k = int(w_idx[k_local])
    peak_open = float(openness[k])
    base_open = float(np.median(openness[b_idx]))
    exc = peak_open - base_open
    peak_gap = float(gap[k])
    base_gap = _finite_med(gap[b_idx], 0.08)
    ratio = peak_gap / max(base_gap, 0.03)
    thr = base_open + 0.5 * max(exc, 0.0)
    l = k_local
    r = k_local
    while l > 0 and float(w_open[l - 1]) >= thr:
        l -= 1
    while r < w_open.size - 1 and float(w_open[r + 1]) >= thr:
        r += 1
    hw = max(1, r - l + 1) * float(vid["dt"])
    present = (
        exc >= float(T["visual_breath_min_exc"])
        and hw >= float(T["visual_breath_min_halfwidth_s"])
        and ratio >= float(T["visual_breath_ratio_min"])
    )
    deep = present and (
        exc >= float(T["visual_deep_exc"])
        and hw >= float(T["visual_deep_halfwidth_s"])
        and ratio >= float(T["visual_deep_ratio"])
    )
    short_shallow = present and (
        hw <= float(T["visual_short_halfwidth_s"])
        or exc < float(T["visual_short_exc"])
        or ratio < float(T["visual_short_ratio"])
    )
    # 只有基线闭口、峰值也没明显张开时，才敢说「画面清楚没有张口」
    clear_absent = (
        (not present)
        and base_gap <= float(T["visual_absent_baseline_gap_max"])
        and peak_gap <= max(0.15, float(T["visual_absent_peak_margin"]) * max(base_gap, 0.04))
    )
    return {
        "evaluated": True,
        "present": bool(present),
        "deep": bool(deep),
        "short_shallow": bool(short_shallow),
        "clear_absent": bool(clear_absent),
        "peak_exc": round(float(exc), 2),
        "half_width_s": round(float(hw), 2),
        "peak_gap_ratio": round(float(ratio), 2),
        "peak_gap": round(float(peak_gap), 3),
        "base_gap": round(float(base_gap), 3),
        "peak_time": round(float(tv[k]), 2),
        "note": "",
    }


def _find_visual_gasps_in_note(
    vid: dict[str, Any],
    note_start: float,
    note_end: float,
    A: dict[str, Any],
    active: np.ndarray,
    hop_s: float,
    T: dict[str, float],
) -> list[dict[str, Any]]:
    """在持续单音内找「像张口深吸气但音频毫不中断」的严格口型事件。"""
    if not vid.get("ok"):
        return []
    tv, openness, gap = vid["t"], vid["openness"], vid["gap"]
    lo = note_start + 0.25
    hi = note_end - 0.25
    if hi - lo < 0.8:
        return []
    cand_idx = np.flatnonzero((tv >= lo) & (tv <= hi))
    if cand_idx.size < 5:
        return []
    ctx = float(T["gasp_context_s"])
    excl = float(T["gasp_exclude_s"])
    t_arr = A["t"]
    db = A["db"]
    events: list[dict[str, Any]] = []
    for k in cand_idx:
        k = int(k)
        if k <= 0 or k >= tv.size - 1:
            continue
        if not (openness[k] >= openness[k - 1] and openness[k] >= openness[k + 1]):
            continue
        tk = float(tv[k])
        ctx_mask = (tv >= tk - ctx) & (tv <= tk + ctx) & (np.abs(tv - tk) > excl)
        if int(ctx_mask.sum()) < 4:
            continue
        base_open = float(np.median(openness[ctx_mask]))
        exc = float(openness[k]) - base_open
        if exc < float(T["gasp_min_exc"]):
            continue
        pk_win = (tv >= tk - 0.07) & (tv <= tk + 0.07)
        peak_gap = float(np.max(gap[pk_win])) if int(pk_win.sum()) else float(gap[k])
        base_gap = _finite_med(gap[ctx_mask], 0.08)
        gap_ratio = peak_gap / max(base_gap, 0.04)
        if peak_gap < float(T["gasp_min_peak_gap"]) or gap_ratio < float(T["gasp_min_gap_ratio"]):
            continue
        thr = base_open + 0.5 * exc
        l = k
        r = k
        while l > 0 and float(openness[l - 1]) >= thr and float(tv[k] - tv[l - 1]) <= ctx:
            l -= 1
        while r < tv.size - 1 and float(openness[r + 1]) >= thr and float(tv[r + 1] - tv[k]) <= ctx:
            r += 1
        hw = max(1, r - l + 1) * float(vid["dt"])
        if hw < float(T["gasp_min_halfwidth_s"]) or hw > float(T["gasp_max_halfwidth_s"]):
            continue
        # 音频必须仍然连续、没有明显能量凹陷或停顿
        amask = (t_arr >= tk - 0.20) & (t_arr <= tk + 0.20)
        bmask = (t_arr >= tk - ctx) & (t_arr <= tk + ctx) & (np.abs(t_arr - tk) > 0.18)
        if int(amask.sum()) < 3 or int(bmask.sum()) < 5:
            continue
        if float(active[amask].mean()) < float(T["gasp_audio_active_min"]):
            continue
        base_db = _finite_med(db[bmask], -30.0)
        amin_db = float(np.min(db[amask]))
        if base_db - amin_db > float(T["gasp_audio_dip_db_max"]):
            continue
        events.append({
            "type": "visual_gasp_audio_continuous",
            "time_range": [round(float(tk - 0.12), 3), round(float(tk + 0.12), 3)],
            "peak_time": round(float(tk), 2),
            "peak_exc": round(float(exc), 2),
            "half_width_s": round(float(hw), 2),
            "peak_gap_ratio": round(float(gap_ratio), 2),
            "audio_db_dip": round(float(base_db - amin_db), 2),
            "note_start": round(float(note_start), 2),
            "note_end": round(float(note_end), 2),
            "severity": "weak",
            "detail": (
                f"{tk:.2f} s 处画面口型短时张开（开合幅度 {exc:.1f}σ，半宽 {hw:.2f} s，内唇间距为基线 {gap_ratio:.1f} 倍），"
                "同期音频无停顿、无明显能量凹陷，仍保持连续长音"
            ),
        })
        # 后续同段事件若太近则先保留，统一合并
    # 合并相近事件
    events.sort(key=lambda e: float(e["peak_time"]))
    merged: list[dict[str, Any]] = []
    for e in events:
        if merged and float(e["peak_time"]) - float(merged[-1]["peak_time"]) <= float(T["gasp_merge_s"]):
            if float(e["peak_exc"]) > float(merged[-1]["peak_exc"]):
                merged[-1] = e
        else:
            merged.append(e)
    return merged[:int(T["gasp_max_per_note"])]


# --------------------------------------------------------------------------- #
# 音频辅助
# --------------------------------------------------------------------------- #
def _audio_breath_like(
    A: dict[str, Any],
    g0: int,
    g1: int,
    run_start: float,
    hop_s: float,
    T: dict[str, float],
) -> bool:
    if g1 <= g0:
        return False
    t = A["t"]
    dur = (g1 - g0) * hop_s
    # 已由上层标出的高质量气口事件
    for ev in (A.get("breath_events") or []):
        try:
            et = float(ev.get("time"))
        except (TypeError, ValueError):
            continue
        if g0 * hop_s - 0.08 <= et <= run_start + 0.05:
            return True
    if dur < float(T["breath_like_min_gap_s"]) or dur > float(T["breath_like_max_gap_s"]):
        return False
    db = A["db"]
    flat = A.get("flat")
    cent = A.get("cent")
    nf = float(A.get("noise_floor_db") or -60.0)
    if flat is None or cent is None:
        return False
    seg_db = _finite_mean(db[g0:g1], -99.0)
    seg_flat = _finite_mean(np.asarray(flat, dtype=float)[g0:g1], 0.0)
    seg_cent = _finite_mean(np.asarray(cent, dtype=float)[g0:g1], 0.0)
    return bool(
        seg_db > max(nf + float(T["breath_like_above_noise_db"]), float(T["breath_like_floor_db"]))
        and seg_flat >= float(T["breath_like_flat_min"])
        and seg_cent >= float(T["breath_like_cent_min"])
    )


def _range_text(a: float, b: float) -> str:
    return f"{a:.2f}–{b:.2f} s"


# --------------------------------------------------------------------------- #
# 主分析
# --------------------------------------------------------------------------- #
def analyze_breath_capacity(
    audio_features: dict[str, Any],
    video_rows: list[dict[str, Any]] | None = None,
    video_meta: dict[str, Any] | None = None,
    *,
    audio_source: str = "vocals",
    duration_s: float | None = None,
    thresholds: dict[str, float] | None = None,
) -> dict[str, Any]:
    """分析气口—超长句/长音生理一致性（只作旁证，不改综合概率）。"""
    t0_wall = time.time()
    T = dict(BREATH_CAPACITY_THRESHOLDS)
    if thresholds:
        T.update({k: float(v) for k, v in thresholds.items() if k in T})
    if not isinstance(audio_features, dict):
        return breath_capacity_unavailable("缺少音频特征", time.time() - t0_wall)
    t = _finite_arr(audio_features.get("t"))
    db = _finite_arr(audio_features.get("db"), t.size)
    voiced = _finite_arr(audio_features.get("voiced"), t.size)
    midi = _finite_arr(audio_features.get("midi"), t.size)
    if t.size == 0 or db.size == 0:
        return breath_capacity_unavailable("音频特征为空", time.time() - t0_wall)
    n = int(t.size)
    if n < int(round(2.0 / 0.01)):
        return breath_capacity_unavailable("可分析音频不足 2 秒", time.time() - t0_wall)
    hop_s = float(np.median(np.diff(t[:min(n, 60)]))) if n > 1 else 0.01
    if not math.isfinite(hop_s) or hop_s <= 0:
        hop_s = 0.01
    nf = float(audio_features.get("noise_floor_db") if audio_features.get("noise_floor_db") is not None else -60.0)
    active = (
        np.isfinite(voiced) & (voiced > 0.5)
        & np.isfinite(db)
        & (db > max(nf + float(T["active_above_noise_db"]), float(T["active_floor_db"])))
    )
    analyzed_s = float(duration_s) if duration_s and duration_s > 0 else float(t[-1] + hop_s)
    analyzed_s = min(analyzed_s, float(t[-1] + hop_s)) if analyzed_s > 0 else float(t[-1] + hop_s)

    vid = _prepare_video_openness(video_rows)
    video_available = bool(vid.get("ok"))
    video_coverage = 0.0
    if video_available and analyzed_s > 0:
        # video rows only cover the analyzed span
        valid_dur = float(vid["n"]) * float(vid["dt"])
        video_coverage = min(1.0, valid_dur / analyzed_s)
        if video_coverage < float(T["video_min_coverage"]):
            video_available = False
            vid = {"ok": False, "reason": f"有效人脸覆盖不足（{video_coverage * 100:.0f}%）"}

    runs_all = _active_runs(active, hop_s, T)
    # 保留能跨过最少评估时长的连续段；用于最长值统计
    runs_long = [r for r in runs_all if float(r["duration_s"]) >= float(T["eval_run_s"]) - 1e-6]
    # 音高覆盖不足的连续段仍可作长句；持续单音单独要求覆盖率
    notes_all = _sustained_notes(active, midi, hop_s, runs_all, T)
    notes_eval = [x for x in notes_all if float(x["duration_s"]) >= float(T["eval_note_s"]) - 1e-6]

    longest_run = max(runs_all, key=lambda r: float(r["duration_s"])) if runs_all else None
    longest_note = max(notes_all, key=lambda r: float(r["duration_s"])) if notes_all else None
    longest_run_s = float(longest_run["duration_s"]) if longest_run else 0.0
    longest_note_s = float(longest_note["duration_s"]) if longest_note else 0.0

    # 对每个长连续段做前气口/画面支持分析；同时把包含的持续单音挂上
    def _nearest_run_for_note(nt: dict[str, Any]) -> dict[str, Any] | None:
        ns, ne = float(nt["start"]), float(nt["end"])
        best = None
        best_ov = 0.0
        for r in runs_all:
            ov = max(0.0, min(ne, float(r["end"])) - max(ns, float(r["start"])))
            if ov > best_ov:
                best_ov = ov
                best = r
        return best if best_ov >= 0.6 * max(0.1, ne - ns) else None

    def _support_context(r: dict[str, Any]) -> dict[str, Any]:
        r0, r1 = int(r["i0"]), int(r["i1"])
        dur = float(r["duration_s"])
        run_start = float(r["start"])
        run_end = float(r["end"])
        g0 = r0
        while g0 > 0 and not active[g0 - 1]:
            g0 -= 1
        pre_gap = max(0.0, (r0 - g0) * hop_s)
        has_pre = r0 > 0
        gap_start = g0 * hop_s
        audio_breath = _audio_breath_like(audio_features, g0, r0, run_start, hop_s, T)
        vb = _video_breath_before_run(vid, gap_start, run_start, T) if (video_available and has_pre) else {
            "evaluated": False, "present": False, "deep": False, "short_shallow": False,
            "clear_absent": False, "peak_exc": None, "half_width_s": None,
            "peak_gap_ratio": None, "peak_gap": None, "base_gap": None,
            "peak_time": None, "note": "片段起点或缺少视频",
        }
        support_raw: float | None = None
        status = "unknown_start"
        flags: list[str] = []
        ratio_audio: float | None = None
        ratio_visual: float | None = None
        if has_pre:
            if pre_gap < float(T["no_gap_s"]):
                status = "no_breath_window"
                flags.append("no_breath")
                support_raw = 58.0 + 30.0 * float(np.clip((dur - 10.0) / 16.0, 0.0, 1.0))
            elif pre_gap < float(T["short_gap_s"]):
                status = "short_pause"
                ratio_audio = dur / max(pre_gap, 0.12)
                support_raw = 55.0 + 32.0 * float(np.clip((ratio_audio - 35.0) / 65.0, 0.0, 1.0))
                flags.append("short_pause")
                if vb.get("present") and vb.get("deep"):
                    support_raw -= 4.0
                    flags.append("deep_visual_breath")
            else:
                # 停顿 ≥0.30 s：先看画面可见吸气是否短促/浅
                if vb.get("evaluated") and vb.get("present") and vb.get("short_shallow"):
                    status = "short_visual_breath"
                    ratio_visual = dur / max(float(vb["half_width_s"] or 0.12), 0.12)
                    support_raw = 54.0 + 32.0 * float(np.clip((ratio_visual - 45.0) / 75.0, 0.0, 1.0))
                    flags.append("short_visual_breath")
                elif vb.get("evaluated") and vb.get("present") and vb.get("deep"):
                    status = "supported_visible_breath"
                    ratio_visual = dur / max(float(vb["half_width_s"] or 0.12), 0.12)
                    # 可见吸气足够深长时给低风险分，而不是把支撑分量整个拿掉（避免只算长段而虚高）
                    support_raw = 46.0
                    flags.append("visible_breath")
                elif vb.get("evaluated") and vb.get("present"):
                    status = "moderate_visual_breath"
                    ratio_visual = dur / max(float(vb["half_width_s"] or 0.12), 0.12)
                    support_raw = 44.0 + 12.0 * float(np.clip((ratio_visual - 45.0) / 80.0, 0.0, 1.0))
                    flags.append("visible_breath")
                elif vb.get("evaluated") and not vb.get("present"):
                    status = "pause_no_visible_breath"
                    ratio_audio = dur / max(pre_gap, 0.12)
                    # 有停顿但画面没张口：可能鼻吸/遮挡；只有停顿也很短且段极长才弱提示
                    if pre_gap < float(T["brief_pause_s"]) and dur >= float(T["min_strong_run_s"]):
                        support_raw = 54.0 + 24.0 * float(np.clip((ratio_audio - 40.0) / 60.0, 0.0, 1.0))
                        flags.append("brief_pause")
                    else:
                        support_raw = 44.0
                else:
                    status = "pause_video_unclear"
                    ratio_audio = dur / max(pre_gap, 0.12)
                    if pre_gap < float(T["brief_pause_s"]) and dur >= float(T["min_strong_run_s"]):
                        support_raw = 54.0 + 24.0 * float(np.clip((ratio_audio - 40.0) / 60.0, 0.0, 1.0))
                        flags.append("brief_pause")
                    else:
                        support_raw = 46.0
            if ratio_audio is None and pre_gap > 0:
                ratio_audio = dur / max(pre_gap, 0.12)
        support_suspicious = bool(support_raw is not None and support_raw >= float(T["weak_score"]))
        return {
            "has_pre_context": bool(has_pre),
            "pre_gap_s": round(float(pre_gap), 2),
            "pre_gap_start": round(float(gap_start), 2),
            "audio_breath_like": bool(audio_breath),
            "video_breath": vb,
            "support_status": status,
            "support_raw": round(float(support_raw), 1) if support_raw is not None else None,
            "support_ratio_audio": round(float(ratio_audio), 1) if ratio_audio is not None else None,
            "support_ratio_visual": round(float(ratio_visual), 1) if ratio_visual is not None else None,
            "support_suspicious": support_suspicious,
            "flags": flags,
        }

    run_info: dict[int, dict[str, Any]] = {}
    run_ctx: dict[int, dict[str, Any]] = {}
    for r in runs_long:
        ctx = _support_context(r)
        run_ctx[id(r)] = ctx
        run_ctx[int(r["i0"])] = ctx
        run_info[int(r["i0"])] = ctx

    def _run_ctx_for_note(nt: dict[str, Any]) -> dict[str, Any]:
        pr = _nearest_run_for_note(nt)
        if pr is None:
            return {
                "has_pre_context": False, "pre_gap_s": 0.0, "pre_gap_start": 0.0,
                "audio_breath_like": False, "video_breath": {"evaluated": False, "present": False},
                "support_status": "unknown_start", "support_raw": None,
                "support_ratio_audio": None, "support_ratio_visual": None,
                "support_suspicious": False, "flags": [],
            }
        key = id(pr)
        if key in run_ctx:
            return run_ctx[key]
        ctx = _support_context(pr)
        run_ctx[key] = ctx
        run_ctx[int(pr["i0"])] = ctx
        return ctx

    # 组装长句事件
    run_events: list[dict[str, Any]] = []
    for r in runs_long:
        ctx = run_info.get(int(r["i0"])) or _support_context(r)
        dur = float(r["duration_s"])
        run_events.append({
            "type": "long_phrase",
            "time_range": [round(float(r["start"]), 3), round(float(r["end"]), 3)],
            "duration_s": round(dur, 2),
            "active_frac": r["active_frac"],
            "flags": list(ctx["flags"]),
            "suspicious": bool(ctx["support_suspicious"] or dur >= float(T["phrase_suspect_s"])),
            "support": {
                "pre_gap_s": ctx["pre_gap_s"],
                "pre_gap_start": ctx["pre_gap_start"],
                "has_pre_context": ctx["has_pre_context"],
                "audio_breath_like": ctx["audio_breath_like"],
                "status": ctx["support_status"],
                "support_raw": ctx["support_raw"],
                "support_ratio_audio": ctx["support_ratio_audio"],
                "support_ratio_visual": ctx["support_ratio_visual"],
                "support_suspicious": bool(ctx["support_suspicious"]),
                "video_breath": ctx["video_breath"],
            },
            "detail": (
                f"连续演唱 {dur:.2f} s（{_range_text(float(r['start']), float(r['end']))}），"
                f"前气口 {ctx['pre_gap_s']:.2f} s"
                + (f"；画面可见吸气半宽 {ctx['video_breath'].get('half_width_s')} s、幅度 {ctx['video_breath'].get('peak_exc')}σ"
                   if (ctx["video_breath"] or {}).get("present") else
                   "；未见清晰吸气口型" if (ctx["video_breath"] or {}).get("evaluated") else "；画面口型不可评估")
            ),
        })

    # 组装持续单音事件
    note_events: list[dict[str, Any]] = []
    for nt in notes_eval:
        ctx = _run_ctx_for_note(nt)
        dur = float(nt["duration_s"])
        note_events.append({
            "type": "long_note",
            "time_range": [round(float(nt["start"]), 3), round(float(nt["end"]), 3)],
            "duration_s": round(dur, 2),
            "pitch_range_st": nt["pitch_range_st"],
            "pitch_median_midi": nt["pitch_median_midi"],
            "pitch_coverage": nt["pitch_coverage"],
            "flags": list(ctx["flags"]),
            "suspicious": bool(ctx["support_suspicious"] or dur >= float(T["note_suspect_s"])),
            "support": {
                "pre_gap_s": ctx["pre_gap_s"],
                "pre_gap_start": ctx["pre_gap_start"],
                "has_pre_context": ctx["has_pre_context"],
                "audio_breath_like": ctx["audio_breath_like"],
                "status": ctx["support_status"],
                "support_raw": ctx["support_raw"],
                "support_ratio_audio": ctx["support_ratio_audio"],
                "support_ratio_visual": ctx["support_ratio_visual"],
                "support_suspicious": bool(ctx["support_suspicious"]),
                "video_breath": ctx["video_breath"],
            },
            "detail": (
                f"同一音高（中位 MIDI {nt['pitch_median_midi']:.1f}，波动 {nt['pitch_range_st']:.1f} 半音）"
                f"持续 {dur:.2f} s（{_range_text(float(nt['start']), float(nt['end']))}）"
            ),
        })

    # 画面气口—音频对应：音频吸气声无口型 / 持续长音中疑似张口吸气
    visual_mismatch_events: list[dict[str, Any]] = []
    matched_visible = 0
    for r in runs_long:
        ctx = run_info.get(int(r["i0"]))
        if ctx is None:
            continue
        vb = ctx["video_breath"] or {}
        if ctx.get("has_pre_context") and 0.08 <= float(ctx.get("pre_gap_s") or 0.0) <= 0.70:
            if ctx.get("audio_breath_like") and vb.get("evaluated") and vb.get("clear_absent"):
                p0 = float(ctx.get("pre_gap_start") or 0.0)
                p1 = min(float(r["end"]), float(r["start"]) + 2.0)
                visual_mismatch_events.append({
                    "type": "audio_breath_no_visual",
                    "time_range": [round(p0, 3), round(p1, 3)],
                    "duration_s": round(max(0.1, p1 - p0), 2),
                    "severity": "weak",
                    "flags": ["audio_breath_no_visual"],
                    "detail": (
                        f"{p0:.2f}–{float(r['start']):.2f} s 音频检出吸气噪声，但画面口型基本闭合"
                        f"（基线内唇间距 {vb.get('base_gap')}，峰值 {vb.get('peak_gap')}），气口声画不对应"
                    ),
                })
        if vb.get("present"):
            matched_visible += 1
    # 在持续单音中找「像吸气但声音不断」的口型
    note_gasps = 0
    for nt in notes_all:
        if float(nt["duration_s"]) < float(T["eval_note_s"]) - 1e-6:
            continue
        gasps = _find_visual_gasps_in_note(vid, float(nt["start"]), float(nt["end"]), audio_features, active, hop_s, T)
        for g in gasps:
            g["flags"] = ["visual_gasp_audio_continuous"]
            visual_mismatch_events.append(g)
            note_gasps += 1
    visual_mismatch_events.sort(key=lambda e: float(e["time_range"][0]))

    # 合并长音/长句事件用于 UI 和切片
    long_candidates: list[dict[str, Any]] = []
    long_candidates.extend(run_events)
    long_candidates.extend(note_events)
    long_candidates.sort(key=lambda e: (-float(e.get("duration_s") or 0.0), float(e["time_range"][0])))

    max_run = longest_run_s
    max_note = longest_note_s
    has_eval = bool(runs_long or notes_eval)
    visual_mismatch_count = len(visual_mismatch_events)

    # ---------- 不适用：没有超长段，也没有足够画面失配 ----------
    if not has_eval and visual_mismatch_count < 2:
        metrics = {
            "analyzed_seconds": round(analyzed_s, 2),
            "audio_source": audio_source,
            "video_available": video_available,
            "video_coverage": round(video_coverage, 3),
            "longest_run_s": round(max_run, 2),
            "longest_note_s": round(max_note, 2),
            "long_run_count": len(runs_long),
            "long_note_count": len(notes_eval),
            "visual_mismatch_count": visual_mismatch_count,
            "eval_run_s": float(T["eval_run_s"]),
            "eval_note_s": float(T["eval_note_s"]),
        }
        summary = (
            f"在已分析的前 {analyzed_s:.1f} s 内，未发现 ≥{T['eval_run_s']:.0f} s 的连续演唱段"
            f"或 ≥{T['eval_note_s']:.0f} s 的持续单音（最长连续段 {max_run:.2f} s，最长单音 {max_note:.2f} s）。"
            "本旁证仅在存在超长乐句/长音或明确气口失配时启用；不代表整首未剪辑歌曲也一定没有超长段，"
            "若原文件更长请上传完整视频/音频。"
        )
        return {
            "available": True,
            "applicable": False,
            "verdict": "not_applicable",
            "label": "不适用",
            "tone": "neutral",
            "headline": "未发现超长连续演唱段，气口旁证不适用",
            "summary": summary,
            "score": None,
            "components": [],
            "events": [],
            "mismatch_events": [],
            "matched_events": [],
            "metrics": metrics,
            "metrics_cards": [],
            "explanations": {"for_ai": [], "for_real": [], "caveats": _default_caveats()},
            "elapsed_seconds": round(time.time() - t0_wall, 2),
        }

    # ---------- 三个分量 ----------
    # 1) 超长句/超长音：12 s 连续段或 10 s 单音起疑；均只作偏离常模的保守旁证
    raw_phrase = 54.0 + 38.0 * float(np.clip((max_run - 10.0) / 20.0, 0.0, 1.0))
    raw_note = 54.0 + 38.0 * float(np.clip((max_note - 8.0) / 16.0, 0.0, 1.0))
    # 没有达到起疑时长的项不给高分；若最长段低于评估阈值，退化为中性 50 以下
    if max_run < float(T["phrase_suspect_s"]):
        raw_phrase = min(raw_phrase, 54.0) if max_run >= float(T["eval_run_s"]) else 40.0
    if max_note < float(T["note_suspect_s"]):
        raw_note = min(raw_note, 54.0) if max_note >= float(T["eval_note_s"]) else 40.0
    raw_long = max(raw_phrase, raw_note)

    # 2) 气口—超长段支撑：只看有前文的超长候选（避免片段起点误判）
    support_entries: list[tuple[float, dict[str, Any]]] = []
    for ev in run_events + note_events:
        sup = ev.get("support") or {}
        sraw = sup.get("support_raw")
        if sraw is not None:
            support_entries.append((float(sraw), ev))
    support_raw: float | None = None
    if support_entries:
        support_raw = max(v for v, _ in support_entries)
    # 若只有非长段/起点无前文可评估，则支撑分量不可用
    support_available = support_raw is not None
    # 没有被判定为短促/缺失的候选时，支撑分量给低分（正常/较匹配侧）
    if support_available and support_raw is not None and support_raw < 46.0:
        # keep as is; <50 represents no support problem
        pass

    # 3) 画面对应分量
    visual_available = bool(video_available and (run_events or note_events))
    if visual_mismatch_count >= 3:
        raw_visual = 76.0
    elif visual_mismatch_count == 2:
        raw_visual = 68.0
    elif visual_mismatch_count == 1:
        raw_visual = 58.0
    else:
        raw_visual = 42.0
    # 可见吸气与音频停顿对应，只能作为一个低权重反证，不抬分
    if matched_visible and visual_mismatch_count == 0 and raw_visual > 38.0:
        raw_visual = 38.0

    components: list[dict[str, Any]] = []
    # long component always available if has_eval
    long_available = bool(has_eval)
    if long_available:
        components.append({
            "key": "long_run", "label": "超长句/超长音", "score": round(raw_long, 1),
            "weight": float(T["long_run_weight"]),
            "available": True,
            "summary": f"最长连续演唱 {max_run:.2f} s；最长持续单音 {max_note:.2f} s",
        })
    if support_available:
        components.append({
            "key": "breath_support", "label": "气口—超长段支撑", "score": round(float(support_raw), 1),
            "weight": float(T["breath_support_weight"]),
            "available": True,
            "summary": f"最大支撑风险分 {float(support_raw):.1f}/100（无气口/短促气口/支撑比）",
        })
    if visual_available:
        components.append({
            "key": "visual_consistency", "label": "画面气口—音频对应", "score": round(raw_visual, 1),
            "weight": float(T["visual_consistency_weight"]),
            "available": True,
            "summary": f"可见吸气 {matched_visible} 次；气口声画失配/疑似吸气事件 {visual_mismatch_count} 次",
        })

    # 如果既无长段也无画面失配（只在异常情况下出现），走中性
    weight_sum = sum(float(c["weight"]) for c in components if c["available"])
    if weight_sum <= 0:
        return breath_capacity_unavailable("没有可用的气口/长段分量", time.time() - t0_wall)
    raw_total = sum(float(c["score"]) * float(c["weight"]) for c in components if c["available"]) / weight_sum

    # 置信度：视频可用、时长越极端、独立疑点越多，置信度越高；不足 1 时向 50 收拢
    base_conf = 0.72
    if visual_available:
        base_conf += 0.16
    elif video_available:
        base_conf += 0.06
    base_conf += 0.08 * float(np.clip((max(max_run, max_note) - 10.0) / 22.0, 0.0, 1.0))
    base_conf += 0.04 * float(np.clip((len(runs_long) + len(notes_eval) - 1) / 3.0, 0.0, 1.0))
    conf = float(np.clip(base_conf, 0.72, 1.0))
    if not visual_available:
        conf *= float(T["single_modality_shrink"])
    score = 50.0 + (raw_total - 50.0) * conf

    # 防误报门槛
    weak_ok = bool(
        max_run >= float(T["min_weak_run_s"]) - 1e-6
        or max_note >= float(T["min_weak_note_s"]) - 1e-6
        or visual_mismatch_count >= 2
    )
    gate_points = 0
    if max_run >= float(T["phrase_suspect_s"]):
        gate_points += 1
    if max_run >= float(T["phrase_mid_s"]):
        gate_points += 1
    if max_run >= float(T["phrase_extreme_s"]):
        gate_points += 1
    if max_note >= float(T["note_suspect_s"]):
        gate_points += 1
    if max_note >= float(T["note_mid_s"]):
        gate_points += 1
    if max_note >= float(T["note_extreme_s"]):
        gate_points += 1
    support_flags_count = 0
    for ev in run_events + note_events:
        sup = ev.get("support") or {}
        if sup.get("status") in {"no_breath_window", "short_pause", "short_visual_breath"}:
            support_flags_count += 1
            if (sup.get("support_raw") or 0.0) >= float(T["weak_score"]):
                gate_points += 1
            ra = sup.get("support_ratio_audio")
            rv = sup.get("support_ratio_visual")
            best_ratio = max(float(ra or 0.0), float(rv or 0.0))
            if best_ratio >= 50.0:
                gate_points += 1
            if best_ratio >= float(T["support_ratio_strong"]):
                gate_points += 1
            break
    if visual_mismatch_count >= 1:
        gate_points += 1
    if visual_mismatch_count >= 2:
        gate_points += 1
    strong_ok = bool(
        gate_points >= int(T["strong_gate_points"])
        and (max_run >= float(T["min_strong_run_s"]) or max_note >= float(T["min_strong_note_s"]))
    )

    if not weak_ok:
        score = min(score, float(T["neutral_cap"]))
    elif score >= float(T["strong_score"]) and not strong_ok:
        score = min(score, float(T["weak_cap"]))
    score = float(np.clip(score, 0.0, 100.0))

    if score >= float(T["strong_score"]) and strong_ok:
        verdict, label, tone = "strong", "明显偏离常见生理常模", "red"
        headline = "超长连续演唱/短促气口支撑与常见生理常模明显不符"
    elif score >= float(T["weak_score"]) and weak_ok:
        verdict, label, tone = "weak", "弱疑点", "amber"
        headline = "发现疑似超长乐句/长音或气口支撑不足，建议回放复核"
    elif score <= float(T["normal_cap"]):
        verdict, label, tone = "normal", "较符合常见生理", "green"
        headline = "未发现明显偏离常见生理常模的超长句/长音"
    else:
        verdict, label, tone = "neutral", "证据中性/不足", "neutral"
        headline = "超长句/气口证据处于中性区间，需人工复核"

    # 事件归纳：suspicious 标记与说明
    mismatch_events: list[dict[str, Any]] = []
    matched_events: list[dict[str, Any]] = []
    for ev in run_events:
        sup = ev.get("support") or {}
        if ev.get("suspicious"):
            mismatch_events.append(ev)
        elif sup.get("status") in {"supported_visible_breath", "pause_no_visible_breath", "pause_video_unclear"}:
            matched_events.append(ev)
    for ev in note_events:
        sup = ev.get("support") or {}
        if ev.get("suspicious"):
            mismatch_events.append(ev)
        elif sup.get("status") in {"supported_visible_breath"}:
            matched_events.append(ev)
    mismatch_events.extend(visual_mismatch_events)
    all_events = run_events + note_events + visual_mismatch_events
    all_events.sort(key=lambda e: (float(e["time_range"][0]), 0 if e["type"] == "long_phrase" else 1))

    # ---------- 解释（供评分证据链/报告/前端使用） ----------
    for_ai: list[dict[str, Any]] = []
    # 1) 超长句/长音合并成一条
    if max_run >= float(T["phrase_suspect_s"]) or max_note >= float(T["note_suspect_s"]):
        strongest_ev = max(
            [e for e in run_events + note_events if e["type"] in ("long_phrase", "long_note")] or [],
            key=lambda e: float(e.get("duration_s") or 0.0),
        )
        if strongest_ev["type"] == "long_phrase":
            r0, r1 = strongest_ev["time_range"]
            detail = (
                f"{_range_text(r0, r1)} 出现 {float(strongest_ev['duration_s']):.1f} s 连续演唱段，"
                f"中间没有 ≥{T['no_gap_s']:.2f} s 的停顿"
                + (f"；最长同一音高持续 {max_note:.1f} s" if max_note >= float(T["eval_note_s"]) else "")
                + "。这超出常见流行演唱乐句长度，需回放核对是否真的一口气完成。"
            )
            strength = float(np.clip(0.28 + 0.55 * (max(max_run - 12.0, 0.0) / 18.0) + (0.12 if max_note >= 10 else 0.0), 0.2, 0.90))
            key = "overlong_phrase"
            title = "超长连续乐句超出常见气息常模"
        else:
            r0, r1 = strongest_ev["time_range"]
            detail = (
                f"{_range_text(r0, r1)} 同一音高（中位 MIDI {strongest_ev.get('pitch_median_midi')}，"
                f"波动 {strongest_ev.get('pitch_range_st')} 半音）持续 {float(strongest_ev['duration_s']):.1f} s；"
                "无换气间隙的超长单音超出常见流行演唱气息常模，需回放核对。"
            )
            strength = float(np.clip(0.28 + 0.55 * (max(max_note - 10.0, 0.0) / 14.0) + (0.10 if max_run >= 12 else 0.0), 0.2, 0.90))
            key = "overlong_note"
            title = "超长持续单音超出常见气息常模"
        for_ai.append({
            "key": key, "title": title, "detail": detail,
            "strength": round(strength, 3), "time_ranges": [strongest_ev["time_range"]],
        })
    # 2) 支撑不足
    bad_support = sorted(
        [
            e for e in run_events + note_events
            if (e.get("support") or {}).get("support_suspicious")
        ],
        key=lambda e: -(float((e.get("support") or {}).get("support_raw") or 0.0)),
    )
    if bad_support:
        ev = bad_support[0]
        sup = ev.get("support") or {}
        vb = sup.get("video_breath") or {}
        status_label = {
            "no_breath_window": "段前几乎没有换气停顿",
            "short_pause": "段前停顿/气口过短",
            "short_visual_breath": "画面吸气口型短促/偏浅",
            "pause_video_unclear": "停顿偏短且画面气口不可辨",
            "pause_no_visible_breath": "停顿偏短且未见张口吸气",
        }.get(sup.get("status"), "气口支撑可疑")
        ratio_txt = ""
        if sup.get("support_ratio_audio") is not None:
            ratio_txt += f"音频停顿仅 {sup.get('pre_gap_s')} s，支撑比约 {sup.get('support_ratio_audio')}:1"
        if sup.get("support_ratio_visual") is not None:
            if ratio_txt:
                ratio_txt += "；"
            ratio_txt += f"画面可见吸气半宽 {vb.get('half_width_s')} s，支撑比约 {sup.get('support_ratio_visual')}:1"
        if not ratio_txt:
            ratio_txt = f"段前可换气停顿仅 {sup.get('pre_gap_s')} s"
        detail = (
            f"{_range_text(*ev['time_range'])} {ev['type'].replace('long_phrase', '连续乐句').replace('long_note', '持续单音')}"
            f" 长 {float(ev['duration_s']):.1f} s：{status_label}（{ratio_txt}"
            + (f"，画面吸气幅度 {vb.get('peak_exc')}σ" if vb.get("present") and vb.get("peak_exc") is not None else "")
            + "）。短促气口与随后超长连续发声的支撑关系明显吃紧，需结合画面与音频回放核对。"
        )
        for_ai.append({
            "key": "breath_support_mismatch", "title": "气口缺失/短促，难以支撑随后超长连续发声",
            "detail": detail,
            "strength": round(float(np.clip(0.32 + 0.45 * ((float(sup.get("support_raw") or 55.0) - 55.0) / 35.0), 0.25, 0.88)), 3),
            "time_ranges": [ev["time_range"]],
        })
    # 3) 画面气口失配
    if visual_mismatch_events:
        n_gasp = sum(1 for e in visual_mismatch_events if e["type"] == "visual_gasp_audio_continuous")
        n_audio = sum(1 for e in visual_mismatch_events if e["type"] == "audio_breath_no_visual")
        parts = []
        if n_gasp:
            parts.append(f"{n_gasp} 次持续长音中画面疑似张口吸气但音频毫不中断")
        if n_audio:
            parts.append(f"{n_audio} 次音频有吸气声但画面口型基本闭合")
        ranges = [e["time_range"] for e in visual_mismatch_events[:4]]
        for_ai.append({
            "key": "visual_breath_mismatch",
            "title": "视频气口口型与音频不对应",
            "detail": "；".join(parts) + "。注意：画面口周张开只是吸气代理，鼻吸、遮挡、表情性张口与伴奏掩盖均可能干扰，需回放人工核对。",
            "strength": round(float(np.clip(0.26 + 0.10 * len(visual_mismatch_events), 0.25, 0.70)), 3),
            "time_ranges": ranges,
        })

    for_real: list[dict[str, Any]] = []
    if verdict == "normal" and matched_events:
        ev = matched_events[0]
        sup = ev.get("support") or {}
        vb = sup.get("video_breath") or {}
        if vb.get("present"):
            for_real.append({
                "key": "breath_supported",
                "title": "长句前可见吸气口型并与音频停顿对应",
                "detail": (
                    f"{_range_text(*ev['time_range'])} 连续演唱 {float(ev['duration_s']):.1f} s 前，"
                    f"画面可见张口吸气（半宽 {vb.get('half_width_s')} s、幅度 {vb.get('peak_exc')}σ），"
                    f"音频有 {sup.get('pre_gap_s')} s 停顿；仅作旁证，不证明不是 AI。"
                ),
                "strength": 0.35,
                "time_ranges": [ev["time_range"]],
            })

    # metrics
    support_ratios = []
    for ev in run_events + note_events:
        sup = ev.get("support") or {}
        for k in ("support_ratio_audio", "support_ratio_visual"):
            if sup.get(k) is not None:
                support_ratios.append(float(sup[k]))
    metrics: dict[str, Any] = {
        "analyzed_seconds": round(analyzed_s, 2),
        "audio_source": audio_source,
        "hop_s": round(hop_s, 4),
        "video_available": bool(video_available),
        "video_coverage": round(video_coverage, 3),
        "longest_run_s": round(max_run, 2),
        "longest_run_range": list(longest_run_info_range(longest_run)),
        "long_run_count": len(runs_long),
        "longest_note_s": round(max_note, 2),
        "longest_note_range": (
            [round(float(longest_note["start"]), 2), round(float(longest_note["end"]), 2)]
            if longest_note else []
        ),
        "long_note_count": len(notes_eval),
        "support_suspicious_count": sum(
            1 for e in run_events
            if (e.get("support") or {}).get("support_suspicious")
        ),
        "no_breath_count": sum(
            1 for e in run_events
            if (e.get("support") or {}).get("status") == "no_breath_window"
        ),
        "short_pause_count": sum(
            1 for e in run_events
            if (e.get("support") or {}).get("status") == "short_pause"
        ),
        "short_visual_breath_count": sum(
            1 for e in run_events
            if (e.get("support") or {}).get("status") == "short_visual_breath"
        ),
        "support_ratio_max": round(max(support_ratios), 1) if support_ratios else None,
        "visible_breath_count": matched_visible,
        "audio_breath_like_before_long": sum(
            1 for r in runs_long if (run_info.get(int(r["i0"])) or {}).get("audio_breath_like")
        ),
        "visual_mismatch_count": visual_mismatch_count,
        "visual_gasp_count": note_gasps,
        "gate_points": int(gate_points),
        "weak_gate_ok": bool(weak_ok),
        "strong_gate_ok": bool(strong_ok),
        "score_raw": round(float(raw_total), 1),
        "confidence": round(conf, 3),
    }

    cards: list[dict[str, str]] = []
    cards.append({
        "label": "最长连续演唱",
        "value": f"{max_run:.1f} s · 起疑 {T['phrase_suspect_s']:.0f} s",
        "hint": (
            f"连续活跃浊音（可桥接 ≤{T['run_bridge_s'] * 1000:.0f} ms 闭口）；"
            + (f"最长段位于 {_range_text(float(longest_run['start']), float(longest_run['end']))}；" if longest_run else "")
            + "仅作旁证不改分"
        ),
    })
    cards.append({
        "label": "最长持续单音",
        "value": f"{max_note:.1f} s · 起疑 {T['note_suspect_s']:.0f} s",
        "hint": (
            "同一音高允许常见颤音（平滑后 5–95% 跨度 ≤2.2 半音）；"
            + (f"位于 {_range_text(float(longest_note['start']), float(longest_note['end']))}；" if longest_note else "未发现 ≥8 s 单音；")
            + "仅作旁证不改分"
        ),
    })
    if support_available and support_raw is not None:
        if metrics["support_suspicious_count"] > 0:
            sup_val = f"支撑风险 {float(support_raw):.0f}/100 · 疑似 {metrics['support_suspicious_count']} 段"
        else:
            sup_val = f"未见短促/缺失气口 · 风险 {float(support_raw):.0f}/100"
        cards.append({
            "label": "气口—超长段支撑",
            "value": sup_val,
            "hint": (
                f"支撑比 = 连续段时长 / 前气口时长；最大约 {metrics['support_ratio_max']}:1；"
                "阈值 35:1 起算支持偏紧，100:1 明显吃紧；仅作声画联合代理"
            ),
        })
    else:
        cards.append({
            "label": "气口—超长段支撑",
            "value": "片段边界/前文不足，无法评估",
            "hint": "超长段落在片段开头或缺少可换气前文，不能据此认定无气口",
        })
    if video_available:
        cards.append({
            "label": "画面气口—音频对应",
            "value": f"可见吸气 {matched_visible} 次 · 疑点 {visual_mismatch_count} 次",
            "hint": (
                "可见吸气 = 音频停顿/起唱前口周张开 + 下颌 open 代理；"
                "仅 15 fps 口型，不是胸腹呼吸或肺活量测量；只作旁证"
            ),
        })
    else:
        cards.append({
            "label": "画面气口—音频对应",
            "value": "视频口型不可评估，仅音频侧",
            "hint": str(vid.get("reason") or "无有效视频人脸序列；仅音频评估并降权"),
        })
    cards.append({
        "label": "气口—长句长音总计",
        "value": f"指数 {score:.0f}/100 · {label}",
        "hint": (
            f"≥{T['strong_score']:.0f} 且满足独立门槛为明显偏离；{T['weak_score']:.0f}–{T['weak_cap']:.1f} "
            f"且满足时长/失配门槛为弱疑点；只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率"
        ),
    })

    summary = (
        f"已分析前 {analyzed_s:.1f} s：最长连续演唱 {max_run:.2f} s、最长持续单音 {max_note:.2f} s；"
        f"超长句/长音指数 {raw_long:.0f}/100，气口支撑"
        + (f"风险分 {float(support_raw):.0f}/100" if support_available and support_raw is not None else "不可评估")
        + f"，画面气口疑点 {visual_mismatch_count} 次，综合旁证指数 {score:.0f}/100（{label}）。"
        + "只作旁证，不进入 AV 五分量、声画置信度与综合 AI 概率；请回放对应长句/气口切片人工核对。"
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
        "confidence": round(conf, 3),
        "components": components,
        "events": all_events[:90],
        "mismatch_events": mismatch_events[:60],
        "matched_events": matched_events[:40],
        "metrics": metrics,
        "metrics_cards": cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": _default_caveats()},
        "elapsed_seconds": round(time.time() - t0_wall, 2),
    }


def longest_run_info_range(run: dict[str, Any] | None) -> list[float]:
    """为 metrics 格式化最长连续段范围（独立小函数，避免在 dict 字面量里放复杂表达式）。"""
    if not run:
        return []
    return [round(float(run["start"]), 2), round(float(run["end"]), 2)]