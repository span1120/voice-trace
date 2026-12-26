"""预备动作—协同发音旁证（Anticipatory Articulation Preparation）。

科学假设（可反驳）：
- 真人演唱快速音高跃迁、响度跃升或元音/辅音快速切换时，运动系统会提前 40–350 ms
  重设构音与呼吸相关肌群：唱更高的音前下颌/口型先打开，圆唇元音前唇宽先收窄，
  开口元音前口型先张开，也就是「为后面的音做准备」的协同发音（coarticulation）。
- 如果音轨里有明确、快速且持续的声学目标变化（如音高跃升 ≥2 个半音、F1/F2 明显改变），
  画面中却只有在目标音响起来之后口型才跟着动，或目标前完全没有方向一致的预动，
  则提示画面口型可能只是「跟着当前声音/节拍做反应」，而不是由同一运动计划驱动。
- 反过来，如果每次快速转换前口颌/唇形都提前进入即将到来的目标方向，则更像真实演唱的
  发声—构音准备；但 AI 歌声模型也可能学会协同发音，因此「有预备」不能证明真人。

证据边界：
- MediaPipe 478 点不含舌头关键点，本模块不能识别翘舌音（zh/ch/sh）与平舌音（z/c/s），
  也不能直接看见舌尖/舌位；只用可见口颌开合（内唇间距 + 内唇面积 + jawOpen）、
  唇宽（lipw，按眼距归一）与声学 F1/F2、音高变化做代理，属于「可见预备动作」而不是
  构音诊断。
- 不会唱歌的人、初学者、轻声/假声/头声、闭口哼鸣、慢歌长音、快速镜头切换都可能
  本来就不做充分预备；所以「没有预备」只提示声画可能不同源或未按真实发声准备，
  不能单独证明 AI 假唱，也不能反推「有预备就是真人」。
- 手持麦/手遮挡、侧脸、低头、美颜滤镜、低分辨率、15 fps 抽帧、整体音画偏移都会
  让预备提前量失真；本模块只作可解释旁证，不改写 AV 五分量、声画置信度与综合 AI 概率。
"""
from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

PREPARATION_VERSION = 1

PREPARATION_THRESHOLDS: dict[str, float] = {
    # 有效帧与通用
    "active_floor_offset_db": 6.0,
    "active_floor_abs_db": -36.0,
    "min_active_seconds": 2.5,
    "min_active_frames": 30,
    "min_events": 3,
    "smooth_k": 3,
    # 音高跃迁（半音，持续 ≥0.18 s）
    "pitch_jump_st": 2.0,
    "pitch_confirm_st": 1.1,
    "pitch_candidate_pre_s": (0.45, 0.12),
    "pitch_candidate_post_s": (0.12, 0.36),
    "pitch_nms_s": 0.55,
    "pitch_base_s": (0.62, 0.40),
    "pitch_prep_s": (0.38, 0.02),
    "pitch_target_s": (0.08, 0.36),
    "pitch_lead_max_s": 0.40,
    # 元音/音色转换（F1/F2，Hz）
    "f1_min_hz": 90.0,
    "f1_norm_hz": 140.0,
    "f2_min_hz": 150.0,
    "f2_norm_hz": 220.0,
    "vowel_candidate_pre_s": (0.45, 0.22),
    "vowel_candidate_post_s": (0.18, 0.42),
    "vowel_nms_s": 0.55,
    "vowel_base_s": (0.55, 0.30),
    "vowel_prep_s": (0.28, 0.02),
    "vowel_target_s": (0.18, 0.42),
    "vowel_lead_max_s": 0.30,
    # 目标特异性预备判定
    "visual_target_gain_z": 0.30,   # 目标后可见动作至少改变 0.30 个标准差才评估时序
    "prep_ratio_pass": 0.20,        # 目标前至少完成目标幅度变化的 20%
    "prep_cross_frac": 0.25,        # 首次越过目标变化 25% 视为「起势」
    "prep_lead_min_s": 0.04,        # 至少比声学目标早约 1 帧（15 fps ≈ 67 ms）
    # 评分
    "natural_rate": 0.55,           # 预备达成率 ≥55% 为中性线以下
    "weak_score": 58.0,
    "strong_score": 64.0,
    "natural_score": 42.0,
    "score_span": 40.0,
}

W_PITCH_PREP = 0.55
W_VOWEL_PREP = 0.45
W_SINGLE_COMPONENT = 1.0
SINGLE_MODALITY_SHRINK = 0.85


def preparation_unavailable(reason: str, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "unavailable",
        "label": "预备动作—协同发音：不可用",
        "tone": "neutral",
        "headline": "预备动作—协同发音分析不可用",
        "summary": reason,
        "score": None,
        "components": [],
        "metrics": {},
        "metrics_cards": [],
        "events": [],
        "time_ranges": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": [reason]},
        "elapsed_seconds": round(elapsed, 2),
    }


def _opt_array(x: Any, n: int) -> np.ndarray:
    if x is None:
        return np.full(n, np.nan, dtype=float)
    arr = np.asarray(x, dtype=float)
    if arr.shape != (n,):
        return np.full(n, np.nan, dtype=float)
    return arr


def _zscore_active(x: np.ndarray, active: np.ndarray) -> np.ndarray:
    out = np.full(len(x), np.nan, dtype=float)
    v = x[active & np.isfinite(x)]
    if v.size < 2:
        return out
    m = float(np.mean(v))
    s = float(np.std(v))
    if not np.isfinite(s) or s < 1e-9:
        s = 1.0
    out[np.isfinite(x)] = (x[np.isfinite(x)] - m) / s
    return out


def _smooth_nan(x: np.ndarray, k: int = 3) -> np.ndarray:
    """小窗口滑动平均，自动忽略 NaN；仅用于事件检测的声学轨迹，不改变原始输出。"""
    k = max(1, int(k))
    if k <= 1:
        return np.asarray(x, dtype=float).copy()
    x = np.asarray(x, dtype=float)
    finite = np.isfinite(x)
    if finite.sum() < 2:
        return x.copy()
    xf = np.where(finite, x, 0.0)
    w = np.ones(k, dtype=float)
    num = np.convolve(xf, w / k, mode="same")
    den = np.convolve(finite.astype(float), w / k, mode="same")
    out = np.where(den > 0.2, num / np.maximum(den, 1e-9), np.nan)
    return out


def _wvals(t: np.ndarray, x: np.ndarray, mask: np.ndarray, a: float, b: float) -> np.ndarray:
    if b <= a:
        return np.empty(0, dtype=float)
    idx = np.isfinite(x) & mask & (t >= a - 1e-9) & (t <= b + 1e-9)
    return x[idx]


def _median_or_none(vals: np.ndarray) -> float | None:
    v = vals[np.isfinite(vals)]
    return float(np.median(v)) if v.size else None


def _first_crossing(t: np.ndarray, signal: np.ndarray, threshold: float,
                    search_start: float, prep_start: float, end: float) -> float | None:
    """在 [search_start, end] 内找进入预备窗后的首次上穿（要求之前有低于阈值）。"""
    idx = np.flatnonzero(np.isfinite(signal) & (t >= search_start - 1e-9) & (t <= end + 1e-9))
    if idx.size == 0:
        return None
    seen_below = False
    for j in idx:
        v = float(signal[j])
        if v < threshold:
            seen_below = True
            continue
        if seen_below and float(t[j]) >= prep_start - 1e-9:
            return float(t[j])
    return None


def _nms_events(t: np.ndarray, cand: dict[int, float], min_sep_s: float) -> list[int]:
    """按候选分数从高到低做非极大值抑制，返回按时间升序的候选帧下标。"""
    order = sorted(cand.keys(), key=lambda i: (-cand[i], i))
    chosen: list[int] = []
    for i in order:
        if all(abs(float(t[i]) - float(t[j])) >= min_sep_s for j in chosen):
            chosen.append(i)
    chosen.sort(key=lambda i: float(t[i]))
    return chosen


def _score_from_rate(passed: int, assessable: int, th: dict[str, float]) -> tuple[float, float, float]:
    """由预备达成率给出 0–100 异常倾向（越高=预备越不足）；事件少时向 50 收缩。"""
    if assessable <= 0:
        return 50.0, 0.0, 0.0
    rate = passed / assessable
    raw = 50.0 + th["score_span"] * float(np.clip((th["natural_rate"] - rate) / th["natural_rate"], -1.0, 1.0))
    confidence_factor = float(min(1.0, assessable / 5.0))
    score = 50.0 + (raw - 50.0) * confidence_factor
    return float(np.clip(score, 5.0, 95.0)), rate, confidence_factor


def _build_pitch_events(
    t: np.ndarray, fps: float, midi: np.ndarray, active: np.ndarray, mouth: np.ndarray,
    th: dict[str, float],
) -> list[dict[str, Any]]:
    """检测持续上升音高跃迁，并评估目标前的口颌预备。"""
    n = len(t)
    if n < 10 or int(active.sum()) < th["min_active_frames"]:
        return []
    dt = 1.0 / max(1.0, float(fps))
    midi_s = _smooth_nan(midi, int(th["smooth_k"]))
    pre_a, pre_b = th["pitch_candidate_pre_s"]
    post_a, post_b = th["pitch_candidate_post_s"]
    jump = th["pitch_jump_st"]

    delta = np.full(n, np.nan, dtype=float)
    for i in range(n):
        if not active[i] or not np.isfinite(midi_s[i]):
            continue
        ti = float(t[i])
        pre = _wvals(t, midi_s, active, ti - pre_a, ti - pre_b)
        post = _wvals(t, midi_s, active, ti + post_a, ti + post_b)
        if pre.size < 2 or post.size < 2:
            continue
        d = float(np.median(post) - np.median(pre))
        if d >= jump:
            delta[i] = d
    cand = {int(i): float(delta[i]) for i in np.flatnonzero(np.isfinite(delta))}
    if not cand:
        return []
    chosen = _nms_events(t, cand, float(th["pitch_nms_s"]))

    events: list[dict[str, Any]] = []
    for i in chosen:
        ti = float(t[i])
        pre_all = _wvals(t, midi_s, active, ti - pre_a - 0.05, ti - pre_b)
        post_all = _wvals(t, midi_s, active, ti + post_a, ti + post_b + 0.05)
        if pre_all.size < 2 or post_all.size < 2:
            continue
        pre_med = float(np.median(pre_all))
        post_med = float(np.median(post_all))
        d = post_med - pre_med
        if d < jump:
            continue
        # 声学起音：在候选中心前后找首次越过 50% 音高变化的帧
        cross_thr = pre_med + 0.5 * d
        search = np.flatnonzero(active & np.isfinite(midi_s) & (t >= ti - 0.42) & (t <= ti + 0.18))
        t_on: float | None = None
        for j in search:
            if midi_s[j] >= cross_thr:
                t_on = float(t[j])
                break
        if t_on is None:
            t_on = ti
        # 确认目标音持续：起音后 0.06–0.36 s 中位仍至少达到 55% 跃迁
        confirm = _wvals(t, midi_s, active, t_on + 0.06, t_on + 0.36)
        if confirm.size < 2 or float(np.median(confirm)) < pre_med + 0.55 * d:
            continue
        base_a, base_b = th["pitch_base_s"]
        prep_a, prep_b = th["pitch_prep_s"]
        tgt_a, tgt_b = th["pitch_target_s"]
        base_vals = _wvals(t, mouth, np.ones(n, dtype=bool), t_on - base_a, t_on - base_b)
        post_vals = _wvals(t, mouth, np.ones(n, dtype=bool), t_on + tgt_a, t_on + tgt_b)
        if base_vals.size < 2 or post_vals.size < 2:
            continue
        base = float(np.median(base_vals))
        post = float(np.median(post_vals))
        gain = post - base
        ev: dict[str, Any] = {
            "kind": "pitch_leap",
            "label": "音高跃迁",
            "onset": round(t_on, 2),
            "pitch_pre_midi": round(pre_med, 2),
            "pitch_post_midi": round(post_med, 2),
            "pitch_delta_st": round(d, 2),
            "target_gain_z": round(gain, 3),
            "assessable": False,
            "passed": False,
            "reason": "",
            "lead_ms": None,
            "prep_ratio": None,
            "prep_peak_z": None,
        }
        if gain < float(th["visual_target_gain_z"]):
            ev["reason"] = "no_visual_open"
            events.append(ev)
            continue
        prep_vals = _wvals(t, mouth, np.ones(n, dtype=bool), t_on - prep_a, t_on - prep_b)
        if prep_vals.size == 0:
            continue
        peak = float(np.max(prep_vals))
        ratio = (peak - base) / gain
        thr = base + float(th["prep_cross_frac"]) * gain
        t_cross = _first_crossing(t, mouth, thr, t_on - base_a, t_on - prep_a, t_on - prep_b)
        lead = (t_on - t_cross) if t_cross is not None else None
        passed = bool(
            ratio >= float(th["prep_ratio_pass"])
            and lead is not None
            and float(th["prep_lead_min_s"]) <= lead <= float(th["pitch_lead_max_s"])
        )
        ev.update({
            "assessable": True,
            "passed": passed,
            "prep_ratio": round(float(ratio), 3),
            "prep_peak_z": round(peak, 3),
            "lead_ms": (int(round(lead * 1000.0)) if lead is not None else None),
            "time_range": [round(max(0.0, t_on - 0.25), 2), round(t_on + 0.25, 2)],
        })
        events.append(ev)
    return events


def _build_vowel_events(
    t: np.ndarray, fps: float, f1: np.ndarray, f2: np.ndarray, active: np.ndarray,
    mouth: np.ndarray, lip_spread: np.ndarray, th: dict[str, float],
) -> list[dict[str, Any]]:
    """检测 F1/F2 元音目标转换，并评估目标前唇形/开口预动。"""
    n = len(t)
    if n < 10:
        return []
    act_n = int(active.sum())
    f1_ok = bool(np.isfinite(f1[active]).sum() >= max(20, int(0.45 * act_n)))
    f2_ok = bool(np.isfinite(f2[active]).sum() >= max(20, int(0.45 * act_n)))
    lip_ok = bool(np.isfinite(lip_spread[active]).sum() >= max(20, int(0.45 * act_n)))
    if not f1_ok and not f2_ok:
        return []
    f1_s = _smooth_nan(f1, int(th["smooth_k"])) if f1_ok else np.full(n, np.nan)
    f2_s = _smooth_nan(f2, int(th["smooth_k"])) if f2_ok else np.full(n, np.nan)
    pre_a, pre_b = th["vowel_candidate_pre_s"]
    post_a, post_b = th["vowel_candidate_post_s"]

    cand_score: dict[int, float] = {}
    cand_dim: dict[int, tuple[str, float]] = {}
    for i in range(n):
        if not active[i]:
            continue
        ti = float(t[i])
        best_dim: tuple[str, float, float] | None = None
        if f1_ok and np.isfinite(f1_s[i]):
            pre1 = _wvals(t, f1_s, active, ti - pre_a, ti - pre_b)
            post1 = _wvals(t, f1_s, active, ti + post_a, ti + post_b)
            if pre1.size >= 2 and post1.size >= 2:
                d1 = float(np.median(post1) - np.median(pre1))
                if abs(d1) >= float(th["f1_min_hz"]) and np.isfinite(mouth[i]):
                    s1 = abs(d1) / float(th["f1_norm_hz"])
                    best_dim = ("vowel_open", d1, s1)
        if f2_ok and lip_ok and np.isfinite(f2_s[i]):
            pre2 = _wvals(t, f2_s, active, ti - pre_a, ti - pre_b)
            post2 = _wvals(t, f2_s, active, ti + post_a, ti + post_b)
            if pre2.size >= 2 and post2.size >= 2:
                d2 = float(np.median(post2) - np.median(pre2))
                if abs(d2) >= float(th["f2_min_hz"]):
                    s2 = abs(d2) / float(th["f2_norm_hz"])
                    # 允许 F2 事件在 F1 事件存在时竞争；但 F2 分量须有可见唇宽
                    if best_dim is None or s2 > best_dim[2]:
                        best_dim = ("vowel_round", d2, s2)
        if best_dim is not None and best_dim[2] >= 0.30:
            cand_score[int(i)] = float(best_dim[2])
            cand_dim[int(i)] = (best_dim[0], best_dim[1])
    if not cand_score:
        return []
    chosen = _nms_events(t, cand_score, float(th["vowel_nms_s"]))
    events: list[dict[str, Any]] = []
    for i in chosen:
        tc = float(t[i])
        dim, delta_hz = cand_dim[i]
        if dim == "vowel_open":
            sign = 1.0 if delta_hz > 0 else -1.0
            signal = mouth * sign
            metric_name = "F1"
        else:
            sign = 1.0 if delta_hz > 0 else -1.0
            signal = lip_spread * sign
            metric_name = "F2"
        base_a, base_b = th["vowel_base_s"]
        prep_a, prep_b = th["vowel_prep_s"]
        tgt_a, tgt_b = th["vowel_target_s"]
        base_vals = _wvals(t, signal, np.ones(n, dtype=bool), tc - base_a, tc - base_b)
        post_vals = _wvals(t, signal, np.ones(n, dtype=bool), tc + tgt_a, tc + tgt_b)
        if base_vals.size < 2 or post_vals.size < 2:
            continue
        base = float(np.median(base_vals))
        post = float(np.median(post_vals))
        gain = post - base
        ev: dict[str, Any] = {
            "kind": dim,
            "label": ("开口元音前口型预张" if dim == "vowel_open" else "圆唇/展唇转换前唇宽预动"),
            "onset": round(tc, 2),
            "formant": metric_name,
            "formant_delta_hz": round(float(delta_hz), 1),
            "target_gain_z": round(gain, 3),
            "assessable": False,
            "passed": False,
            "reason": "",
            "lead_ms": None,
            "prep_ratio": None,
            "prep_peak_z": None,
        }
        if gain < float(th["visual_target_gain_z"]):
            ev["reason"] = "no_lip_response"
            events.append(ev)
            continue
        prep_vals = _wvals(t, signal, np.ones(n, dtype=bool), tc - prep_a, tc - prep_b)
        if prep_vals.size == 0:
            continue
        peak = float(np.max(prep_vals))
        ratio = (peak - base) / gain
        thr = base + float(th["prep_cross_frac"]) * gain
        t_cross = _first_crossing(t, signal, thr, tc - base_a, tc - prep_a, tc - prep_b)
        lead = (tc - t_cross) if t_cross is not None else None
        passed = bool(
            ratio >= float(th["prep_ratio_pass"])
            and lead is not None
            and float(th["prep_lead_min_s"]) <= lead <= float(th["vowel_lead_max_s"])
        )
        ev.update({
            "assessable": True,
            "passed": passed,
            "prep_ratio": round(float(ratio), 3),
            "prep_peak_z": round(peak, 3),
            "lead_ms": (int(round(lead * 1000.0)) if lead is not None else None),
            "time_range": [round(max(0.0, tc - 0.20), 2), round(tc + 0.28, 2)],
        })
        events.append(ev)
    return events


def _component(
    key: str, name: str, weight: float, events: list[dict[str, Any]], th: dict[str, float],
    *, kind_label: str, lead_desc: str,
) -> dict[str, Any] | None:
    assess = [e for e in events if e.get("assessable")]
    n = len(assess)
    min_ev = int(th["min_events"])
    if n < min_ev:
        return None
    passed_ev = [e for e in assess if e.get("passed")]
    failed_ev = [e for e in assess if not e.get("passed")]
    passed = len(passed_ev)
    score, rate, conf = _score_from_rate(passed, n, th)
    leads = [float(e["lead_ms"]) / 1000.0 for e in passed_ev if e.get("lead_ms") is not None]
    med_lead_ms = int(round(float(np.median(leads)) * 1000.0)) if leads else None
    avg_ratio = float(np.mean([float(e.get("prep_ratio") or 0.0) for e in passed_ev])) if passed_ev else 0.0
    level = "ai" if score >= th["weak_score"] else ("real" if score <= th["natural_score"] else "neutral")
    headline = (
        f"{kind_label}可评估 {n} 次，提前起势 {passed} 次（{rate * 100:.0f}%）"
        + (f"，提前中位 {med_lead_ms} ms" if med_lead_ms is not None else "")
    )
    detail = (
        f"{kind_label}按声学目标事件逐次检查：目标前后可见动作至少改变 "
        f"{th['visual_target_gain_z']:.2f} 个标准差才纳入时序评估（共 {n} 次可评估，"
        f"另有 {len(events) - n} 次目标动作响应过小未计）；"
        f"「提前起势」要求目标前 {th['prep_ratio_pass'] * 100:.0f}% 幅度已完成、"
        f"越过 {th['prep_cross_frac'] * 100:.0f}% 目标变化的时间早于声学目标至少 "
        f"{th['prep_lead_min_s'] * 1000:.0f} ms（按 15 fps 约 1 帧）；"
        f"达成 {passed}/{n} 次，达成率 {rate * 100:.0f}%，"
        f"通过事件平均完成目标幅度 {avg_ratio * 100:.0f}%，{lead_desc}。"
        f"本次预备不足倾向分 {score:.0f}/100（50=中性，越高越不足；≥{th['weak_score']:.0f} 为弱疑点，"
        f"≥{th['strong_score']:.0f} 为强疑点；事件少于 5 次向 50 收缩，本次置信收缩系数 {conf:.2f}）。"
    )
    return {
        "key": key, "name": name, "weight": weight, "score": round(score, 1),
        "weighted": round(score * weight, 2), "level": level, "headline": headline,
        "detail": detail, "rate": round(rate, 3), "assessable": n, "passed": passed,
        "failed": n - passed, "median_lead_ms": med_lead_ms, "confidence_factor": round(conf, 2),
        "events": assess, "failed_events": failed_ev, "passed_events": passed_ev,
    }


def analyze_preparation(
    t: np.ndarray,
    fps: float,
    midi_g: np.ndarray,
    db_g: np.ndarray,
    voiced_g: np.ndarray,
    gap: np.ndarray,
    iaper: np.ndarray,
    jaw_open: np.ndarray | None,
    noise_floor_db: float,
    *,
    f1_g: np.ndarray | None = None,
    f2_g: np.ndarray | None = None,
    lipw: np.ndarray | None = None,
    elapsed: float = 0.0,
) -> dict[str, Any]:
    """在统一时间网格上评估「为后续音高/元音做预备」的目标特异性口颌/唇形动作。

    参数均为同一时间网格、等长数组：
    - midi_g/db_g/voiced_g：音高（无效 NaN）、人声能量 dBFS、浊音掩码
    - gap/iaper/jaw_open：内唇间距/眼距、内唇面积/脸宽²、jawOpen blendshape（可选）
    - f1_g/f2_g：第一/第二共振峰（Hz，可缺省）；lipw：唇宽/眼距（可缺省）
    """
    t0 = time.time()
    th = PREPARATION_THRESHOLDS
    t = np.asarray(t, dtype=float)
    n = len(t)
    fps = float(max(1.0, fps))
    if n < 16:
        return preparation_unavailable("有效时间网格过短，无法评估预备动作—协同发音。", time.time() - t0)
    midi = np.asarray(midi_g, dtype=float)
    db = np.asarray(db_g, dtype=float)
    voiced = np.asarray(voiced_g, dtype=bool)
    gap = np.asarray(gap, dtype=float)
    iaper = np.asarray(iaper, dtype=float)
    jaw = _opt_array(jaw_open, n)
    f1 = _opt_array(f1_g, n)
    f2 = _opt_array(f2_g, n)
    lipw = _opt_array(lipw, n)

    finite_mouth = np.isfinite(gap) & np.isfinite(iaper)
    active = (
        voiced & finite_mouth & np.isfinite(db) & np.isfinite(midi)
        & (db > float(noise_floor_db) + th["active_floor_offset_db"])
        & (db > th["active_floor_abs_db"])
    )
    min_active = max(int(th["min_active_frames"]), int(round(th["min_active_seconds"] * fps)))
    if int(active.sum()) < min_active:
        return preparation_unavailable(
            f"有效有声且人脸可见的配对帧不足（{int(active.sum())} 帧，需要 ≥{min_active} 帧），"
            "无法评估预备动作—协同发音。",
            time.time() - t0,
        )

    # 可见口颌开合度：内唇间距 + 内唇开口面积（+ 下颌张开 blendshape，若可用）
    z_gap = _zscore_active(gap, active)
    z_ia = _zscore_active(iaper, active)
    comps = [z_gap, z_ia]
    has_jaw = bool(np.isfinite(jaw[active]).sum() >= max(10, int(0.55 * int(active.sum()))))
    if has_jaw:
        comps.append(_zscore_active(jaw, active))
    with np.errstate(all="ignore"):
        mouth = np.nanmean(np.vstack(comps), axis=0)
    lip_spread = _zscore_active(lipw, active) if np.isfinite(lipw[active]).sum() >= max(10, int(0.55 * int(active.sum()))) else np.full(n, np.nan)

    pitch_events = _build_pitch_events(t, fps, midi, active, mouth, th)
    vowel_events = _build_vowel_events(t, fps, f1, f2, active, mouth, lip_spread, th)

    pitch_comp = _component(
        "pitch_lead_prep", "快速音高跃迁前的口颌预备", W_PITCH_PREP, pitch_events, th,
        kind_label="快速音高跃迁前口颌提前起势：",
        lead_desc="提前量=声学越过 50% 音高变化时刻 − 口颌越过 25% 目标开口变化时刻",
    )
    vowel_comp = _component(
        "vowel_lead_prep", "元音/音色转换前的唇形预动", W_VOWEL_PREP, vowel_events, th,
        kind_label="元音/音色转换前唇形预动：",
        lead_desc="提前量=元音共振峰过渡中点 − 唇形越过 25% 目标变化时刻",
    )
    avail: list[dict[str, Any]] = [c for c in (pitch_comp, vowel_comp) if c is not None]
    pitch_assess = sum(1 for e in pitch_events if e.get("assessable"))
    vowel_assess = sum(1 for e in vowel_events if e.get("assessable"))

    if not avail:
        return preparation_unavailable(
            "缺少足够可评估的快速音高跃迁或元音/音色转换事件"
            f"（音高跃迁可评估 {pitch_assess} 次、元音转换可评估 {vowel_assess} 次，均需 ≥{int(th['min_events'])} 次），"
            "或目标后可见口型/唇宽变化不足；长音、慢歌、遮挡或单调音高片段可能不适用。",
            time.time() - t0,
        )

    # 权重：两类事件都可用时 55% 音高准备 + 45% 元音准备；仅一类可用时权重归一为 1，
    # 并乘 0.85 单模态收缩（保守，避免只凭一类事件给出强结论）。
    if len(avail) == 2:
        wsum = W_PITCH_PREP + W_VOWEL_PREP
        weights = {"pitch_lead_prep": W_PITCH_PREP / wsum, "vowel_lead_prep": W_VOWEL_PREP / wsum}
        shrink = 1.0
    else:
        weights = {avail[0]["key"]: W_SINGLE_COMPONENT}
        shrink = SINGLE_MODALITY_SHRINK
    rec_wsum = sum(weights.values())
    weighted_raw = sum(c["score"] * weights[c["key"]] for c in avail) / max(1e-9, rec_wsum)
    score = float(np.clip(50.0 + (weighted_raw - 50.0) * shrink, 5.0, 95.0))
    for c in avail:
        c["weight"] = round(weights[c["key"]], 4)
        c["weighted"] = round(c["score"] * weights[c["key"]], 2)

    total_assess = sum(int(c["assessable"]) for c in avail)
    total_passed = sum(int(c["passed"]) for c in avail)
    total_rate = total_passed / max(1, total_assess)
    failed_events = sorted([e for c in avail for e in c["failed_events"]], key=lambda e: float(e.get("onset", 0.0)))
    passed_events = sorted([e for c in avail for e in c["passed_events"]], key=lambda e: float(e.get("onset", 0.0)))

    # 档位：强疑点需综合分 ≥64 且至少一个分项自身 ≥64；弱疑点 ≥58；自然 ≤42
    if score >= float(th["strong_score"]) and any(float(c["score"]) >= float(th["strong_score"]) for c in avail):
        verdict, label, tone = "suspicious", "预备动作不足（弱旁证）", "ai"
        headline = f"快速音高/元音转换前，口颌与唇形多次未提前进入目标方向（提前起势 {total_passed}/{total_assess} 次）"
    elif score >= float(th["weak_score"]):
        verdict, label, tone = "weak", "预备动作偏少（弱疑点）", "ai_soft"
        headline = f"部分快速音高/元音转换前缺少口颌或唇形预备（提前起势 {total_passed}/{total_assess} 次）"
    elif score <= float(th["natural_score"]):
        verdict, label, tone = "natural", "预备动作与目标方向匹配", "real"
        headline = f"快速转换前口颌/唇形多次提前进入目标方向（提前起势 {total_passed}/{total_assess} 次）"
    else:
        verdict, label, tone = "normal", "预备动作处于常见范围", "neutral"
        headline = f"快速转换前的口颌/唇形预备处于常见范围（提前起势 {total_passed}/{total_assess} 次）"

    # 事件展示：合并两类事件按时间排序，最多 12 条
    all_events = sorted(pitch_events + vowel_events, key=lambda e: float(e.get("onset", 0.0)))
    events_out = [e for e in all_events if e.get("assessable")][:12]
    failed_ranges = [
        e["time_range"] for e in failed_events
        if isinstance(e.get("time_range"), list) and len(e["time_range"]) == 2
    ][:8]
    passed_ranges = [
        e["time_range"] for e in passed_events
        if isinstance(e.get("time_range"), list) and len(e["time_range"]) == 2
    ][:6]
    # 优先展示未预备区间；没有失败事件时展示提前起势区间
    time_ranges = failed_ranges or passed_ranges

    # 证据
    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    for c in avail:
        if float(c["score"]) >= float(th["weak_score"]) and c["failed"] > 0:
            ev_ranges = [e["time_range"] for e in c["failed_events"] if isinstance(e.get("time_range"), list)][:6]
            strength = min(0.86, max(0.45, 0.40 + 0.45 * (float(c["score"]) - 50.0) / 40.0))
            kind_txt = "音高跃迁" if c["key"] == "pitch_lead_prep" else "元音/音色转换"
            spans = "、".join(f"{a:.1f}–{b:.1f} s" for a, b in ev_ranges[:4]) or "见下方事件表"
            for_ai.append({
                "key": f"{c['key']}_insufficient",
                "title": (
                    f"{kind_txt}前可见预备不足（可评估 {c['assessable']} 次中仅 {c['passed']} 次提前起势，"
                    f"达成率 {c['rate'] * 100:.0f}%）"
                ),
                "detail": (
                    c["detail"] + f" 未提前起势的典型区间：{spans}。"
                    "这只说明画面口型/唇形没有为即将到来的音高或元音提前做准备，"
                    "可能是口型与音轨不同源（对口型/AI 假唱），也可能是真人不会唱、初学或风格化处理；"
                    "不能仅凭此条定性，须回放切片核对遮挡、侧脸与整体音画偏移。"
                ),
                "strength": round(float(strength), 2),
                "time_ranges": ev_ranges,
            })
        if float(c["score"]) <= float(th["natural_score"]) and c["passed"] > 0:
            ev_ranges = [e["time_range"] for e in c["passed_events"] if isinstance(e.get("time_range"), list)][:4]
            strength = min(0.45, max(0.22, 0.20 + 0.25 * (50.0 - float(c["score"])) / 40.0))
            kind_txt = "音高跃迁" if c["key"] == "pitch_lead_prep" else "元音/音色转换"
            for_real.append({
                "key": f"{c['key']}_ready",
                "title": (
                    f"{kind_txt}前口颌/唇形提前进入目标方向（{c['passed']}/{c['assessable']} 次，"
                    f"提前中位 {c['median_lead_ms']} ms）"
                ),
                "detail": (
                    c["detail"] + " 这种目标特异性的短时预动符合真人协同发音/发声准备，"
                    "但经过训练的 AI 歌声或对口型素材也可能模仿，不能单独证明真人。"
                ),
                "strength": round(float(strength), 2),
                "time_ranges": ev_ranges or passed_ranges,
            })
    for_ai.sort(key=lambda x: x.get("strength", 0), reverse=True)
    for_real.sort(key=lambda x: x.get("strength", 0), reverse=True)

    # 摘要
    comp_txt = "；".join(
        f"{c['name']}：{c['passed']}/{c['assessable']} 次提前起势"
        + (f"（中位提前 {c['median_lead_ms']} ms）" if c["median_lead_ms"] is not None else "")
        + f"，分项 {c['score']:.0f}/100"
        for c in avail
    )
    failed_txt = "、".join(
        f"{'音高跃迁' if e['kind'] == 'pitch_leap' else '元音转换'}@{e['onset']:.1f}s"
        for e in failed_events[:4]
    ) or "无"
    summary = (
        f"{comp_txt}。合计可评估 {total_assess} 次，提前起势 {total_passed} 次（{total_rate * 100:.0f}%）；"
        f"典型未预备事件：{failed_txt}。综合预备不足倾向 {score:.0f}/100"
        f"（{label}；50=中性，≥{th['weak_score']:.0f} 为弱疑点，≥{th['strong_score']:.0f} 为强疑点）。"
        + ("两类事件均可用，权重 音高跃迁准备 55% + 元音转换预动 45%；" if len(avail) == 2 else "仅一类事件可用，已归一权重并乘 0.85 单模态收缩；")
        + "该指标只读取可见口颌/唇形与声学音高/F1/F2 的时间先后，不能识别翘舌/平舌或直接追踪舌头；"
          "真人不擅准备、轻声/假声/闭口音与遮挡也会导致预备不足，AI 歌声也可能学会协同发音，故仅作旁证、不改综合分。"
    )

    caveats = [
        "MediaPipe Face Landmarker 478 点不包含舌头关键点：本模块不能识别翘舌音（zh/ch/sh）与平舌音（z/c/s），"
        "也不能直接看见舌尖、舌位或软腭；只以可见内唇间距/内唇面积/jawOpen 合成口颌开口度、以唇宽/眼距近似唇形圆展，"
        "并以 LPC 估计的 F1/F2 与音高作为声学目标变化的代理。",
        "真人不会唱歌、初学、紧张、轻声、假声/头声、闭口哼鸣、慢歌长音、自由延长音或刻意「字正腔圆」都可能本来就不做充分预备，"
        "因此「没有预备」不能证明 AI 假唱，也不能反推真人不会唱；它只说明画面口型/唇形未按可见的快速音高或元音目标提前准备，"
        "需要和口型遮挡、口腔状态、声画同步与人工听审一起看。",
        "经过训练的 AI 歌声模型、真人专业歌手、预录修音与精细对口型素材都可能呈现正常的协同发音/预备；"
        "本模块只能发现「声学目标很明确而画面没有提前准备」的不对称，不能证明声音一定是 AI 合成的。",
        "手持麦/手遮挡下唇或下巴、侧脸、低头、胡须/口罩、美颜滤镜/磨皮、暗光/过曝、低分辨率与 15 fps 抽帧都会让口颌/唇宽读数失真或提前量只有 1 帧分辨率；"
        "若整体音画偏移（平台转码、录屏、蓝牙延迟）存在，所有视觉领先/滞后都会同向平移，应结合原始文件复核。",
        "事件门槛为工程设定：音高跃升需 ≥2.0 个半音并在 0.5 s 内持续 ≥0.18 s；F1 需 ≥90 Hz 或 F2 ≥150 Hz 的稳定锚点变化；"
        "每类至少 3 次可评估事件才给分，少于 5 次向 50 收缩；目标后可见动作变化 <0.30 个标准差的事件不计入时序评估；"
        "不同曲风、唱法与麦克风距离的适用性尚未在大规模带标注视频数据集上验证。",
        "本模块只作可解释旁证，不改写 AV 五分量得分、声画置信度与综合 AI 概率，也不单独定性 AI 假唱；"
        "请回放对应证据切片，用眼睛核对是否确实在目标音前提前张口/变唇形，并排除整体音画偏移与遮挡。",
    ]

    pitch_metric_card = {
        "label": "音高跃迁前口颌预备",
        "value": (f"{pitch_comp['passed']}/{pitch_comp['assessable']} 次提前起势"
                  + (f" · 中位提前 {pitch_comp['median_lead_ms']} ms" if pitch_comp["median_lead_ms"] is not None else "")
                  if pitch_comp is not None else
                  (f"可评估 {pitch_assess} 次，不足 {int(th['min_events'])} 次" if pitch_events else "未检出持续音高跃迁")),
        "hint": ("音高跃升 ≥2.0 半音且持续 ≥0.18 s；检查目标前 0.38 s 内口颌开合（内唇间距+内唇面积+jawOpen）是否按目标方向提前起势"
                 if pitch_comp is not None else "需要至少 3 次「音高明显上升且口型随后明显打开」的事件；长音、慢歌、说唱或遮挡时可能不足"),
    }
    vowel_metric_card = {
        "label": "元音/音色转换前唇形预动",
        "value": (f"{vowel_comp['passed']}/{vowel_comp['assessable']} 次提前到位"
                  + (f" · 中位提前 {vowel_comp['median_lead_ms']} ms" if vowel_comp["median_lead_ms"] is not None else "")
                  if vowel_comp is not None else
                  (f"可评估 {vowel_assess} 次，不足 {int(th['min_events'])} 次" if vowel_events else "未检出足够 F1/F2 转换")),
        "hint": ("F1 变化 ≥90 Hz 或 F2 变化 ≥150 Hz；检查元音过渡中点前 0.28 s 内口型/唇宽是否已朝目标方向预动（≥1 帧约 67 ms）"
                 if vowel_comp is not None else "需要至少 3 次「F1/F2 明显变化且口型/唇宽随后明显响应」的事件；共振峰估计在混响/伴奏下噪声较大"),
    }
    metrics_cards = [
        pitch_metric_card,
        vowel_metric_card,
        {
            "label": "目标特异性预备率",
            "value": f"{total_passed}/{total_assess} 次 · {total_rate * 100:.0f}%",
            "hint": f"综合预备不足倾向 {score:.0f}/100（≥{th['weak_score']:.0f} 弱疑点 / ≥{th['strong_score']:.0f} 强疑点）；仅旁证不改分",
        },
        {
            "label": "未预备事件",
            "value": f"{len(failed_events)} 次" + (f" · 最早 {failed_events[0]['onset']:.1f} s" if failed_events else ""),
            "hint": "事件表仅列可评估事件；回放证据切片核对目标音前口型/唇形是否确实没有预动",
        },
    ]

    return {
        "available": True,
        "applicable": True,
        "version": PREPARATION_VERSION,
        "verdict": verdict,
        "label": label,
        "tone": tone,
        "headline": headline,
        "summary": summary,
        "score": round(score, 1),
        "components": [
            {k: v for k, v in c.items() if k not in ("events", "failed_events", "passed_events")}
            for c in avail
        ],
        "metrics": {
            "active_frames": int(active.sum()),
            "active_seconds": round(int(active.sum()) / fps, 2),
            "jaw_blendshape_available": has_jaw,
            "lip_width_available": bool(np.isfinite(lip_spread[active]).sum() >= 10),
            "f1_available": bool(np.isfinite(f1[active]).sum() >= 20),
            "f2_available": bool(np.isfinite(f2[active]).sum() >= 20),
            "pitch_events_total": len(pitch_events),
            "pitch_events_assessable": pitch_assess,
            "pitch_events_passed": int(pitch_comp["passed"]) if pitch_comp else 0,
            "pitch_prep_rate": (round(pitch_comp["rate"], 3) if pitch_comp else None),
            "pitch_median_lead_ms": (pitch_comp["median_lead_ms"] if pitch_comp else None),
            "pitch_score": (pitch_comp["score"] if pitch_comp else None),
            "vowel_events_total": len(vowel_events),
            "vowel_events_assessable": vowel_assess,
            "vowel_events_passed": int(vowel_comp["passed"]) if vowel_comp else 0,
            "vowel_prep_rate": (round(vowel_comp["rate"], 3) if vowel_comp else None),
            "vowel_median_lead_ms": (vowel_comp["median_lead_ms"] if vowel_comp else None),
            "vowel_score": (vowel_comp["score"] if vowel_comp else None),
            "overall_rate": round(total_rate, 3),
            "total_assessable": total_assess,
            "total_passed": total_passed,
            "total_failed": len(failed_events),
            "score_weights": {c["key"]: c["weight"] for c in avail},
            "single_modality_shrink": shrink,
            "thresholds": {
                "pitch_jump_st": th["pitch_jump_st"], "f1_min_hz": th["f1_min_hz"],
                "f2_min_hz": th["f2_min_hz"], "visual_target_gain_z": th["visual_target_gain_z"],
                "prep_ratio_pass": th["prep_ratio_pass"], "prep_lead_min_s": th["prep_lead_min_s"],
                "min_events": th["min_events"], "weak_score": th["weak_score"],
                "strong_score": th["strong_score"], "natural_score": th["natural_score"],
            },
        },
        "metrics_cards": metrics_cards,
        "events": events_out,
        "time_ranges": time_ranges,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "elapsed_seconds": round(time.time() - t0, 2),
    }