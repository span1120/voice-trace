"""高跳跃音/快字—口型响应速度与微颤旁证（视频 + 音频，只作旁证）。

针对「在高跳跃音和快字的阶段，假唱的口型变化慢、幅度不足，或没有可见微颤」。

音频侧在 100 Hz 音高轨迹上找两类事件：
- 高跳跃音：0.28 s 内向上跳 ≥3.5 个半音（跨音符/换声区跃迁）；
- 快字/快速走句：1.2 s 滑动窗内 ≥4 次音高切换（相邻音级差 ≥1 半音、持续 ≥0.06 s）且持续有声。

视觉侧在 15 fps 口颌网格（内唇间距 gap、内唇开口面积 iaper、下颌 jawOpen）上取「可见开口度」
合成量，逐事件检查：
1) 起跳前 0.40 s 到起跳后 0.45 s 内，口颌是否出现足够幅度且方向合理的开口变化；
   若变化幅度低于本人稳定演唱帧的噪声底限，或达到半幅变化的时间晚于 0.30 s（约 4–5 帧），
   记为「口型响应慢/平」；
2) 对高音颤音/快走句等持续段，若音频有明显的 4–8 Hz 音高/响度调制，画面口颌是否残留
   同频微颤；若画面长期完全静止，记为「缺少可见微颤」。

MediaPipe 478 点只能看口颌，看不到舌头/声带；闭口音、假声/弱唱、远景/遮挡、15 fps 抽帧、
美颜磨皮、表情克制与镜头切换都会漏检。只作可解释旁证，不改 AV 五分量、声画置信度、
综合 AI 概率与同曲判定；任何疑点须回放原视频切片核对。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import numpy as np

log = logging.getLogger("voicetrace.high_jump_posture")

HIGH_JUMP_POSTURE_VERSION = 1

HIGH_JUMP_POSTURE_THRESHOLDS: dict[str, float] = {
    "jump_weight": 0.55,
    "fast_run_weight": 0.20,
    "micro_tremor_weight": 0.25,
    "audio_fps": 100.0,
    "active_above_noise_db": 6.0,
    "active_floor_db": -42.0,
    "jump_lookback_s": 0.28,
    "jump_min_semitones": 3.5,
    "jump_separation_s": 0.35,
    "fast_run_window_s": 1.2,
    "fast_run_min_transitions": 4,
    "fast_run_min_voiced": 0.55,
    "response_pre_s": 0.40,
    "response_post_s": 0.45,
    "response_latency_s": 0.30,
    "min_mouth_delta": 0.10,      # 归一化可见开口度变化下限
    "flat_floor": 0.025,          # 低于本人稳定段噪声底限视为“口型平”
    "micro_tremor_min_s": 0.55,
    "micro_tremor_mod_min": 0.18, # 音频 4–8 Hz 调制强度（半音/响度 dB 合成）
    "micro_tremor_visual_min": 0.010,
    "min_assessable": 3,
    "min_duration_s": 3.0,
    "weak_score": 56.0,
    "strong_score": 64.0,
    "weak_cap": 55.0,
    "strong_cap": 63.5,
}

_DEFAULT_CAVEATS = [
    "本模块只用 MediaPipe 478 点可见口颌（内唇间距/内唇面积/jawOpen）作发声动作代理，看不到舌头、声带或喉部；高跳跃音由音高轨迹估计，不是歌词/语音识别。",
    "快字、闭口音（m/b/p）、假声/轻声高音、头声、特别快速的真实咬字，以及远景、侧脸、手持麦遮挡、15 fps 抽帧、美颜磨皮、镜头切换和整体音画偏移，都可能让真人口型响应看起来慢或平。",
    "被训练过的歌手可以用很克制的口型完成高跳/快走句；AI 也可以学会更大的口型与点头动作。低分或通过率高不证明真唱，高分或失败多也不能单独定性。",
    "只作可解释旁证，不改 AV 五分量、声画置信度、综合 AI 概率与同曲判定；请回放对应时间段的原视频切片核对口型起势、开口幅度与微颤。",
]


def high_jump_posture_unavailable(reason: str, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "not_applicable",
        "label": "证据不足",
        "tone": "neutral",
        "headline": "高跳跃音/快字—口型响应证据不足",
        "summary": reason,
        "score": None,
        "components": [],
        "events": [],
        "mismatch_events": [],
        "matched_events": [],
        "metrics": {},
        "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": list(_DEFAULT_CAVEATS)},
        "elapsed_seconds": round(float(elapsed), 2),
    }


def _arr(x: Any, n: int | None = None) -> np.ndarray:
    a = np.asarray(x, dtype=float).reshape(-1)
    if n is not None:
        if len(a) < n:
            a = np.pad(a, (0, n - len(a)), constant_values=np.nan)
        elif len(a) > n:
            a = a[:n]
    return a


def _nan_z(x: np.ndarray) -> np.ndarray:
    """稳健归一化（中位/MAD），NaN 保持 NaN；接近常数时返回全 0。"""
    out = np.full(len(x), np.nan, dtype=float)
    ok = np.isfinite(x)
    if ok.sum() < 3:
        return out
    v = x[ok]
    med = float(np.median(v))
    mad = float(np.median(np.abs(v - med))) * 1.4826
    sd = float(np.std(v))
    scale = mad if mad > 1e-6 else sd
    if scale < 1e-6:
        out[ok] = 0.0
    else:
        out[ok] = (v - med) / scale
    return out


def _moving_avg(x: np.ndarray, win: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    if len(x) < 3 or win <= 1:
        return x.copy()
    pad = win // 2
    xp = np.pad(x, (pad, pad), mode="edge")
    c = np.cumsum(np.insert(xp, 0, 0.0))
    return (c[win:] - c[:-win])[: len(x)] / float(win)


def _safe_med(x: np.ndarray, mask: np.ndarray | None = None) -> float | None:
    if mask is None:
        v = x[np.isfinite(x)]
    else:
        v = x[mask & np.isfinite(x)]
    return round(float(np.median(v)), 4) if v.size else None


def _active_audio(A: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    t = _arr(A.get("t"))
    n = len(t)
    midi = _arr(A.get("midi"), n)
    voiced = _arr(A.get("voiced"), n).astype(bool)
    dbt = _arr(A.get("db"), n)
    noise = float(A.get("noise_floor_db") if A.get("noise_floor_db") is not None else -60.0)
    T = HIGH_JUMP_POSTURE_THRESHOLDS
    active = voiced & np.isfinite(midi) & np.isfinite(dbt) & (dbt >= noise + T["active_above_noise_db"]) & (dbt >= T["active_floor_db"])
    return t, midi, active, dbt, voiced, noise


def _detect_jumps(t: np.ndarray, midi: np.ndarray, active: np.ndarray, fps: float) -> list[dict[str, Any]]:
    """检测 0.28s 内向上跳 ≥3.5 半音的音高跃迁；返回带起跳时间的列表。"""
    T = HIGH_JUMP_POSTURE_THRESHOLDS
    n = len(t)
    if n < 10:
        return []
    look = max(2, int(round(T["jump_lookback_s"] * fps)))
    sep = max(2, int(round(T["jump_separation_s"] * fps)))
    fill = _fill_midi(midi, active)
    ev: list[dict[str, Any]] = []
    i = look
    while i < n - 2:
        if not active[i]:
            i += 1
            continue
        # 当前稳定音高：取 i 后最多 0.12s 的中位
        fwd = active[i:i + max(2, int(0.12 * fps))]
        if fwd.sum() < 2:
            i += 1
            continue
        to_m = float(np.median(midi[i:i + max(2, int(0.12 * fps))][fwd]))
        # 回看 0.28s 内的音高中位
        pre_sl = slice(max(0, i - look), i)
        pre_m = active[pre_sl]
        if pre_m.sum() < 2:
            i += 1
            continue
        from_m = float(np.median(midi[pre_sl][pre_m]))
        jump = to_m - from_m
        if jump >= T["jump_min_semitones"]:
            # 找从低到高的起跳参考点：从 i 向前回溯，直到音高显著低于 to_m
            j = i
            while j > max(0, i - look) and active[j - 1] and abs(midi[j - 1] - to_m) < 1.2:
                j -= 1
            ev.append({
                "type": "jump",
                "start": round(float(t[j]), 3),
                "end": round(float(t[min(n - 1, i + int(0.18 * fps))]), 3),
                "time_range": [round(float(t[j]), 2), round(float(t[min(n - 1, i + int(0.18 * fps))]), 2)],
                "from_midi": round(from_m, 2),
                "to_midi": round(to_m, 2),
                "semitones": round(jump, 2),
            })
            i = max(i + 1, j + sep)
        else:
            i += 1
    return ev


def _fill_midi(midi: np.ndarray, active: np.ndarray) -> np.ndarray:
    out = midi.copy()
    if active.sum() < 2:
        return out
    idx = np.arange(len(out))
    out[~np.isfinite(out)] = np.interp(idx[~np.isfinite(out)], idx[active], midi[active])
    return out


def _detect_fast_runs(t: np.ndarray, midi: np.ndarray, active: np.ndarray, fps: float) -> list[dict[str, Any]]:
    """滑动 1.2s 窗：相邻音高变化 ≥1 半音的切换 ≥4 次、有声占比 ≥55%。"""
    T = HIGH_JUMP_POSTURE_THRESHOLDS
    n = len(t)
    if n < int(T["fast_run_window_s"] * fps):
        return []
    fill = _fill_midi(midi, active)
    # 用 0.10s 中值平滑后比较 0.10s 前值
    lag = max(1, int(0.10 * fps))
    tr = np.zeros(n, dtype=bool)
    for i in range(lag, n):
        if active[i] and active[i - lag]:
            if abs(fill[i] - fill[i - lag]) >= 1.0:
                # 仅保留变化峰（邻域最大）
                if abs(fill[i] - fill[i - lag]) >= abs(fill[i - 1] - fill[i - 1 - lag]) and abs(fill[i] - fill[i - lag]) >= abs(fill[min(n - 1, i + 1)] - fill[min(n - 1, i + 1 - lag)]):
                    tr[i] = True
    win = max(3, int(round(T["fast_run_window_s"] * fps)))
    hop = max(1, int(round(0.25 * fps)))
    ev: list[dict[str, Any]] = []
    last_end = -1e9
    for s in range(0, max(1, n - win + 1), hop):
        e = min(n, s + win)
        if float(np.mean(active[s:e])) < T["fast_run_min_voiced"]:
            continue
        idx = np.flatnonzero(tr[s:e])
        # 合并相距 <0.18s 的同一次变化计数（避免同一跳变重复计数）
        if len(idx) < T["fast_run_min_transitions"]:
            continue
        uniq = [int(idx[0])]
        for k in idx[1:]:
            if k - uniq[-1] >= max(1, int(0.18 * fps)):
                uniq.append(int(k))
        if len(uniq) < T["fast_run_min_transitions"]:
            continue
        ts, te = float(t[s + uniq[0]]), float(t[min(e - 1, s + uniq[-1] + int(0.25 * fps))])
        if ts <= last_end:
            continue
        ev.append({
            "type": "fast_run",
            "start": round(ts, 3),
            "end": round(te, 3),
            "time_range": [round(ts, 2), round(te, 2)],
            "transitions": int(len(uniq)),
            "duration_s": round(te - ts, 2),
            "note": "快速走句/快字候选：1.2s 内多次音高切换",
        })
        last_end = te
    return ev


def _mouth_open_curve(gap: np.ndarray, iaper: np.ndarray, jawopen: np.ndarray) -> np.ndarray:
    """可见开口度合成（各通道先稳健 z，再等权平均；NaN 通道忽略）。

    任一通道原始波动低于其测量噪声底限（画面口颌几乎静止）时不参与归一化，
    否则纯噪声会被 z 分数放大成“有动作”；全部通道都静止时返回全 0。
    """
    parts = []
    for x, floor in ((gap, 0.0018), (iaper, 0.0007), (jawopen, 0.0035)):
        ok = np.isfinite(x)
        if ok.sum() < 0.7 * len(x) or ok.sum() < 3:
            continue
        v = x[ok]
        if float(np.std(v)) < floor and float(np.percentile(v, 95) - np.percentile(v, 5)) < 2.5 * floor:
            continue
        z = _nan_z(x)
        parts.append(z)
    if not parts:
        return np.zeros(len(gap), dtype=float)
    arr = np.vstack(parts)
    with np.errstate(invalid="ignore"):
        out = np.nanmean(arr, axis=0)
    return out


def _bandpower_4_8(x: np.ndarray, fps: float) -> float:
    v = x[np.isfinite(x)]
    if len(v) < 8 or fps <= 9.0:
        return 0.0
    v = v - float(np.mean(v))
    if float(np.std(v)) < 1e-9:
        return 0.0
    freqs = np.fft.rfftfreq(len(v), d=1.0 / fps)
    spec = np.abs(np.fft.rfft(v)) ** 2
    mask = (freqs >= 4.0) & (freqs <= 8.0)
    if not np.any(mask):
        return 0.0
    return float(np.sqrt(np.sum(spec[mask]) / max(1, len(v)) / max(1e-9, len(v))))


def _vibrato_segments(t: np.ndarray, midi: np.ndarray, dbt: np.ndarray, active: np.ndarray, fps: float) -> list[tuple[float, float, float]]:
    """有声持续段内音频 4–8 Hz 调制强度；返回 (start, end, modulation) 列表。"""
    T = HIGH_JUMP_POSTURE_THRESHOLDS
    n = len(t)
    if n < int(0.5 * fps):
        return []
    fill = _fill_midi(midi, active)
    # 0.25s 平滑趋势后的残差
    w = max(3, int(round(0.25 * fps)) | 1)
    res_m = fill - _moving_avgs(fill, w)
    # 响度残差按 6 dB 折 1 个“调制单位”
    db_f = np.where(np.isfinite(dbt), dbt, np.nanmedian(dbt))
    res_db = (db_f - _moving_avgs(db_f, w)) / 6.0
    mod = np.sqrt(np.clip(res_m, 0, None) ** 2 + np.clip(res_db, 0, None) ** 2)
    # 分窗（0.75 s 窗 / 0.25 s 步）评估 4–8 Hz 调制，避免把整段长音频糊成一个“段”
    wsec = max(0.55, float(T["micro_tremor_min_s"]) + 0.15)
    win = max(4, int(round(wsec * fps)))
    hop = max(2, int(round(0.25 * fps)))
    out: list[list[float]] = []
    for s in range(0, max(1, n - win + 1), hop):
        e = min(n, s + win)
        m = active[s:e]
        if int(m.sum()) < int(0.6 * (e - s)):
            continue
        seg = mod[s:e][m]
        seg = seg[np.isfinite(seg)]
        if seg.size < 5:
            continue
        strength = float(np.percentile(seg, 80))
        if strength < T["micro_tremor_mod_min"]:
            continue
        ts, te, st = float(t[s]), float(t[min(n - 1, e - 1)]), strength
        if out and ts - out[-1][1] <= 0.15:
            out[-1][1] = max(out[-1][1], te)
            out[-1][2] = max(out[-1][2], st)
        else:
            out.append([ts, te, st])
    return [(round(a, 2), round(b, 2), round(c, 3)) for a, b, c in out if (b - a) >= float(T["micro_tremor_min_s"])]


def _moving_avgs(x: np.ndarray, win: int) -> np.ndarray:
    if len(x) < 3:
        return x.copy()
    win = max(1, int(win) | 1)
    return _moving_avg(x, win)


def _assess_jump_event(
    ev: dict[str, Any], t_g: np.ndarray, fps: float, open_v: np.ndarray, motion_floor: float, calibrated: bool,
) -> dict[str, Any]:
    T = HIGH_JUMP_POSTURE_THRESHOLDS
    st = float(ev["start"])
    pre_m = (t_g >= st - T["response_pre_s"]) & (t_g < st - 0.03) & np.isfinite(open_v)
    post_m = (t_g >= st) & (t_g <= st + T["response_post_s"]) & np.isfinite(open_v)
    if int(pre_m.sum()) < 2 or int(post_m.sum()) < 3:
        return {**ev, "assessable": False, "reason": "起跳前后口颌帧不足"}
    pre = float(np.median(open_v[pre_m]))
    post_idx = np.flatnonzero(post_m)
    post_vals = open_v[post_idx]
    # 期望方向：高跳通常应张口增大；计算朝增大方向的变化
    delta = post_vals - pre
    peak_i = int(np.argmax(np.abs(delta)))
    peak_abs = float(np.max(np.abs(delta)))
    # 首次达到 |峰值| 50% 的时间
    hit = np.flatnonzero(np.abs(delta) >= 0.5 * peak_abs)
    latency = float(t_g[post_idx[hit[0]]] - st) if len(hit) and peak_abs > 1e-9 else None
    # 抖动底限：若整段口颌几乎不动，阈值自适应降低但要求超过噪声底限
    need = max(float(T["min_mouth_delta"]), 1.8 * float(motion_floor)) if calibrated else float(T["min_mouth_delta"])
    moved = peak_abs >= need
    late = latency is None or latency > float(T["response_latency_s"])
    passed = bool(moved and not late)
    if passed:
        verdict = "passed"
        detail = (
            f"{ev['time_range'][0]:.2f}–{ev['time_range'][1]:.2f}s 音高上跳 {ev['semitones']:+.1f} 半音，"
            f"画面口颌在 {latency * 1000:.0f} ms 内出现 {peak_abs:.2f}σ 开口变化，响应速度与幅度通过。"
        )
    else:
        verdict = "failed"
        why = []
        if not moved:
            why.append(f"口颌变化仅 {peak_abs:.2f}σ（低于阈值 {need:.2f}σ）")
        if late and latency is not None:
            why.append(f"达到半幅用时 {latency * 1000:.0f} ms（>{T['response_latency_s'] * 1000:.0f} ms）")
        elif latency is None:
            why.append("几乎没有达到半幅的开口动作")
        detail = (
            f"{ev['time_range'][0]:.2f}–{ev['time_range'][1]:.2f}s 音高上跳 {ev['semitones']:+.1f} 半音，"
            f"但画面口颌{'；'.join(why)}；高跳跃音前没有及时/充分的开口起势，或口型变化明显滞后，需回放切片核对。"
        )
    return {
        **ev,
        "assessable": True,
        "verdict": verdict,
        "side": "ai" if not passed else "real",
        "peak_mouth_delta_sigma": round(peak_abs, 3),
        "latency_s": round(latency, 3) if latency is not None else None,
        "need_sigma": round(need, 3),
        "detail": detail,
        "title": "高跳跃音口型响应慢/平" if not passed else "高跳跃音口型及时响应",
    }


def _assess_fast_event(
    ev: dict[str, Any], t_g: np.ndarray, fps: float, open_v: np.ndarray, motion_v: np.ndarray, motion_floor: float,
) -> dict[str, Any]:
    T = HIGH_JUMP_POSTURE_THRESHOLDS
    st, en = float(ev["start"]), float(ev["end"])
    m = (t_g >= st - 0.05) & (t_g <= en + 0.10) & np.isfinite(motion_v)
    if int(m.sum()) < 3:
        return {**ev, "assessable": False, "reason": "快走句窗口口颌帧不足"}
    mv = float(np.median(motion_v[m]))
    # 快字阶段应有连续的开口/口型运动；低于底限判“平”
    need = max(0.055, 1.6 * float(motion_floor))
    passed = bool(mv >= need)
    detail = (
        f"{st:.2f}–{en:.2f}s 快走句/快字（{ev.get('transitions', 0)} 次音高切换），"
        f"画面口颌运动量中位 {mv:.3f}σ/帧，{'达到' if passed else '低于'}快字阶段应有 {need:.3f}σ/帧 的连续口型变化；"
        + ("口型跟得上快速走句。" if passed else "高跳跃音/快字阶段口型偏平或变化慢，需回放切片核对。")
    )
    return {
        **ev,
        "assessable": True,
        "verdict": "passed" if passed else "failed",
        "side": "real" if passed else "ai",
        "mouth_motion_median_sigma": round(mv, 3),
        "need_sigma": round(need, 3),
        "detail": detail,
        "title": "快字阶段口型响应正常" if passed else "快字阶段口型变化偏慢/偏平",
    }


def analyze_high_jump_posture(
    t_grid: np.ndarray,
    fps: float,
    gap: np.ndarray,
    iaper: np.ndarray,
    jawopen: np.ndarray,
    A: dict[str, Any],
    *,
    audio_source: str = "vocals",
    duration_s: float = 60.0,
    elapsed: float = 0.0,
) -> dict[str, Any]:
    """评估高跳跃音/快字时口颌响应速度、幅度与微颤。"""
    t0 = time.time()
    try:
        T = HIGH_JUMP_POSTURE_THRESHOLDS
        t_g = _arr(t_grid)
        n_f = len(t_g)
        if n_f < int(2.0 * max(5.0, float(fps))):
            return high_jump_posture_unavailable("视频过短，无法评估高跳跃音/快字口型响应。", time.time() - t0)
        t_a, midi, active, dbt, voiced, noise = _active_audio(A)
        afps = float(T["audio_fps"])
        if len(t_a) < 20 or active.sum() < afps * float(T["min_duration_s"]) * 0.5:
            return high_jump_posture_unavailable("有效演唱音高/响度不足，无法评估高跳跃音/快字口型响应。", time.time() - t0)
        gapv = _arr(gap, n_f)
        iav = _arr(iaper, n_f)
        jawv = _arr(jawopen, n_f)
        open_v = _mouth_open_curve(gapv, iav, jawv)
        finite_open = np.isfinite(open_v)
        if int(finite_open.sum()) < int(0.6 * n_f) or int(finite_open.sum()) < 12:
            return high_jump_posture_unavailable("画面口颌关键点不足，无法评估口型响应。", time.time() - t0)
        # 稳定段噪声底限：先用有限差分的低分位估计
        diff_open = np.abs(np.diff(open_v))
        motion_floor = float(np.nanpercentile(diff_open, 20)) if np.isfinite(diff_open).sum() else 0.02
        motion_floor = float(np.clip(motion_floor, 0.0, 0.15))
        motion_v = np.full(n_f, np.nan)
        motion_v[1:] = np.abs(np.diff(open_v))
        # 启动后若口型几乎全程静止（整体 std 很小），标定不通过，用绝对阈值防噪声放大
        flat_all = float(np.nanstd(open_v[np.isfinite(open_v)])) < 0.08

        jumps = _detect_jumps(t_a, midi, active, afps)
        fasts = _detect_fast_runs(t_a, midi, active, afps)
        jump_results = [_assess_jump_event(e, t_g, fps, open_v, motion_floor, not flat_all) for e in jumps]
        fast_results = [_assess_fast_event(e, t_g, fps, open_v, motion_v, motion_floor) for e in fasts]
        jump_ass = [r for r in jump_results if r.get("assessable")]
        fast_ass = [r for r in fast_results if r.get("assessable")]

        # 4–8 Hz 微颤：音频有明显调制时，检查画面口颌是否有微小残留运动
        vib = _vibrato_segments(t_a, midi, dbt, active, afps)
        vib_results: list[dict[str, Any]] = []
        for ts, te, mod_strength in vib:
            m = (t_g >= ts) & (t_g <= te) & np.isfinite(open_v)
            if int(m.sum()) < 6:
                continue
            seg = open_v[m]
            w = max(3, int(round(0.33 * fps)) | 1)
            res = seg - _moving_avg(seg, w)
            vis_strength = float(np.std(res))
            passed = bool(vis_strength >= float(T["micro_tremor_visual_min"]))
            tr = [round(ts, 2), round(te, 2)]
            detail = (
                f"{ts:.2f}–{te:.2f}s 音频有持续 4–8 Hz 音高/响度调制（强度 {mod_strength:.2f}），"
                f"画面口颌微颤残留 {vis_strength:.3f}σ，"
                + ("可见微颤与音频调制方向一致。" if passed else "几乎看不到同频微颤，提示口型可能未随发声细微动作走，需回放核对。")
            )
            vib_results.append({
                "type": "micro_tremor",
                "start": round(ts, 3),
                "end": round(te, 3),
                "time_range": tr,
                "audio_modulation": mod_strength,
                "visual_tremor_sigma": round(vis_strength, 4),
                "assessable": True,
                "verdict": "passed" if passed else "failed",
                "side": "real" if passed else "ai",
                "detail": detail,
                "title": "持续调制段可见口颌微颤" if passed else "持续调制段口颌缺少可见微颤",
            })

        total_ass = len(jump_ass) + len(fast_ass) + len(vib_results)
        if total_ass < int(T["min_assessable"]):
            return {
                **high_jump_posture_unavailable(
                    f"可评估的高跳跃音/快字/持续调制段仅 {total_ass} 次（<{int(T['min_assessable'])}），证据不足，不适用。",
                    time.time() - t0,
                ),
                "metrics": {
                    "jump_events": len(jumps),
                    "fast_run_events": len(fasts),
                    "micro_tremor_segments": len(vib),
                    "mouth_motion_floor_sigma": round(motion_floor, 4),
                    "flat_visual": flat_all,
                },
            }

        def _comp(results: list[dict[str, Any]]) -> tuple[float | None, float, float]:
            if not results:
                return None, 0.0, 0.0
            fail = sum(1 for r in results if r["verdict"] == "failed")
            rate = fail / len(results)
            s = 50.0 + 45.0 * float(np.clip((rate - 0.15) / 0.55, -1.0, 1.0))
            return round(s, 1), rate, fail / len(results)

        s_jump, rate_jump, _ = _comp(jump_ass)
        s_fast, rate_fast, _ = _comp(fast_ass)
        s_vib, rate_vib, _ = _comp(vib_results)
        parts: list[tuple[float, float]] = []
        if s_jump is not None:
            parts.append((s_jump, float(T["jump_weight"])))
        if s_fast is not None:
            parts.append((s_fast, float(T["fast_run_weight"])))
        if s_vib is not None:
            parts.append((s_vib, float(T["micro_tremor_weight"])))
        sw = sum(w for _, w in parts) or 1.0
        score_raw = sum(s * w for s, w in parts) / sw
        n_eval = len(jump_ass) + len(fast_ass) + len(vib_results)
        conf = float(np.clip(0.66 + 0.22 * min(1.0, n_eval / 12.0), 0.66, 0.90))
        if str(audio_source).lower().startswith("vocal") is False:
            conf *= 0.90
        score = 50.0 + (score_raw - 50.0) * conf

        failed_events = [r for r in jump_ass + fast_ass + vib_results if r["verdict"] == "failed"]
        passed_events = [r for r in jump_ass + fast_ass + vib_results if r["verdict"] == "passed"]
        fail_rate = len(failed_events) / max(1, n_eval)
        fail_s = round(sum(max(0.05, float(r["end"]) - float(r["start"])) for r in failed_events), 2)
        strong_ok = (
            score >= float(T["strong_score"]) and len(failed_events) >= 3 and fail_rate >= 0.50
            and (len(jump_ass) == 0 or rate_jump >= 0.40)
        )
        weak_ok = (
            score >= float(T["weak_score"]) and len(failed_events) >= 2 and fail_rate >= 0.30
            and (len(jump_ass) == 0 or rate_jump >= 0.25)
        )
        if strong_ok:
            verdict, label, tone = "suspicious", "高跳跃音/快字口型响应明显滞后（旁证）", "ai"
        elif weak_ok:
            verdict, label, tone = "weak", "高跳跃音/快字口型响应偏慢（旁证）", "warn"
        elif score <= 42.0 and len(passed_events) >= max(2, n_eval // 2):
            verdict, label, tone = "natural", "高跳跃音/快字口型响应自然（旁证）", "real"
        else:
            verdict, label, tone = "normal", "高跳跃音/快字口型响应未见明显异常", "neutral"
            if verdict == "normal":
                score = float(np.clip(score, 44.0, 63.5 if weak_ok else 55.0))

        components = []
        if s_jump is not None:
            components.append({"key": "jump_response", "label": "高跳跃音口型响应", "score": s_jump, "weight": round(float(T["jump_weight"]) / sw, 3),
                               "detail": f"可评 {len(jump_ass)} 次，失败 {int(round(rate_jump * len(jump_ass)))} 次"})
        if s_fast is not None:
            components.append({"key": "fast_run_response", "label": "快字/快走句口型运动", "score": s_fast, "weight": round(float(T["fast_run_weight"]) / sw, 3),
                               "detail": f"可评 {len(fast_ass)} 段，偏平 {int(round(rate_fast * len(fast_ass)))} 段"})
        if s_vib is not None:
            components.append({"key": "micro_tremor", "label": "持续调制段可见微颤", "score": s_vib, "weight": round(float(T["micro_tremor_weight"]) / sw, 3),
                               "detail": f"可评 {len(vib_results)} 段，缺微颤 {int(round(rate_vib * len(vib_results)))} 段"})

        events = sorted(failed_events + passed_events, key=lambda r: float(r.get("start", 0.0)))
        metrics = {
            "jump_events": len(jumps),
            "jump_assessable": len(jump_ass),
            "jump_failed": sum(1 for r in jump_ass if r["verdict"] == "failed"),
            "jump_fail_rate": round(rate_jump, 3) if jump_ass else None,
            "fast_run_events": len(fasts),
            "fast_run_assessable": len(fast_ass),
            "fast_run_failed": sum(1 for r in fast_ass if r["verdict"] == "failed"),
            "fast_run_fail_rate": round(rate_fast, 3) if fast_ass else None,
            "micro_tremor_assessable": len(vib_results),
            "micro_tremor_failed": sum(1 for r in vib_results if r["verdict"] == "failed"),
            "micro_tremor_fail_rate": round(rate_vib, 3) if vib_results else None,
            "assessable_total": n_eval,
            "failed_total": len(failed_events),
            "failed_seconds": fail_s,
            "fail_rate": round(fail_rate, 3),
            "mouth_motion_floor_sigma": round(motion_floor, 4),
            "flat_visual": flat_all,
            "audio_source": audio_source,
            "analysis_seconds": round(float(duration_s), 1),
        }
        cards = [
            {"label": "高跳跃音口型响应", "value": (f"{sum(1 for r in jump_ass if r['verdict'] == 'passed')}/{len(jump_ass)} 次通过" if jump_ass else "无可评高跳跃音"),
             "hint": f"0.28s 内上跳 ≥3.5 半音；看起跳后 0.30s 内是否出现足够开口变化（共检出 {len(jumps)} 次）"},
            {"label": "快字/快走句口型", "value": (f"{sum(1 for r in fast_ass if r['verdict'] == 'passed')}/{len(fast_ass)} 段通过" if fast_ass else "无可评快走句"),
             "hint": "1.2s 窗内 ≥4 次音高切换，检查口颌是否持续有开口运动"},
            {"label": "持续调制微颤", "value": (f"{sum(1 for r in vib_results if r['verdict'] == 'passed')}/{len(vib_results)} 段可见" if vib_results else "无可评调制段"),
             "hint": "音频 4–8 Hz 调制段检查口颌残留微颤；只作旁证不改分"},
            {"label": "高跳跃音/快字旁证", "value": f"指数 {score:.0f}/100 · {label}",
             "hint": f"失败 {len(failed_events)}/{n_eval} 次、{fail_s:.1f} s；≥{T['strong_score']:.0f} 且失败 ≥3/占比≥50% 才强疑点，只作旁证"},
        ]
        for_ai: list[dict[str, Any]] = []
        for_real: list[dict[str, Any]] = []
        if verdict in ("suspicious", "weak") and failed_events:
            for ev in failed_events[:6]:
                for_ai.append({
                    "key": "high_jump_posture_mismatch",
                    "title": ev.get("title") or "高跳跃音/快字口型响应异常",
                    "detail": ev.get("detail") or "",
                    "strength": round(float(np.clip(0.34 + 0.42 * (score - 50.0) / 45.0, 0.3, 0.82)), 3),
                    "time_ranges": [ev["time_range"]],
                })
        elif verdict == "natural" and passed_events:
            ev = passed_events[0]
            for_real.append({
                "key": "high_jump_posture_consistent",
                "title": ev.get("title") or "高跳跃音/快字口型响应自然",
                "detail": ev.get("detail") or "",
                "strength": 0.35,
                "time_ranges": [ev["time_range"]],
            })

        summary = (
            f"已分析前 {float(duration_s):.1f} s：高跳跃音 {len(jump_ass)} 次可评、失败 {metrics['jump_failed']} 次；"
            f"快走句 {len(fast_ass)} 段可评、偏平 {metrics['fast_run_failed']} 段；持续调制段 {len(vib_results)} 段可评、缺微颤 {metrics['micro_tremor_failed']} 段；"
            f"综合旁证指数 {score:.0f}/100（{label}）。只作旁证，不改 AV 五分量、声画置信度、综合 AI 概率与同曲判定；"
            "需回放对应高跳/快字切片核对口型起势与微颤。"
        )
        return {
            "version": HIGH_JUMP_POSTURE_VERSION,
            "available": True,
            "applicable": True,
            "verdict": verdict,
            "label": label,
            "tone": tone,
            "headline": "高跳跃音/快字—口型响应速度与微颤",
            "summary": summary,
            "score": round(float(score), 1),
            "score_raw": round(float(score_raw), 1),
            "confidence": round(conf, 3),
            "components": components,
            "events": events[:70],
            "mismatch_events": failed_events[:40],
            "matched_events": passed_events[:30],
            "metrics": metrics,
            "metrics_cards": cards,
            "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": list(_DEFAULT_CAVEATS)},
            "elapsed_seconds": round(time.time() - t0 + float(elapsed), 2),
        }
    except Exception as e:  # noqa: BLE001
        log.exception("high_jump_posture analysis failed")
        return high_jump_posture_unavailable(f"高跳跃音/快字口型响应分析异常：{type(e).__name__}: {e}", time.time() - t0 + float(elapsed))