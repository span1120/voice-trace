"""舞台动作—气息稳定性与高音表情旁证（视频 + 音频，只作旁证，不改分）。

面向「演唱动作浮夸、大幅度、频繁多动，但气息 / 音高 / 响度异常平稳」「高位头声 /
高音区时真人通常紧闭双眼或眼周参与吃力，假唱只是装样子：平脸无表情，或只皱眉而
眼周不协同」「正常歌手在高难段会主动收敛动作给气息让路，假唱/对口型却越唱越动」
三条可观察线索，用 MediaPipe 478 点人脸特征与 100 Hz 音频特征做同一时间轴上的
联合旁证：

1) 大幅动作 × 气息异常稳定（`motion_breath_stability`）：把头部平移速度/摆幅、倾角
   与脸部尺度变化（上半身/镜头动作代理）合成运动强度，把浊音段去掉线性趋势后再
   经 0.35 s 平滑的音高慢漂移与响度慢漂移合成气息稳定度。运动强、同期音高与响度
   却像被钉住一样稳定，记为「大幅动作—气息异常稳定」窗口。
2) 高难段动作不收敛（`high_demand_non_retraction`）：用相对本曲音高分布（≥P70 且
   高于中位 ≥2 半音）的持续高音段作高难/高音区代理，比较高难窗与常规演唱窗的运动
   强度。正常人会减少动作、给气息和稳定让路；高难段动作不降反增或维持大幅，记为
   不收敛。
3) 高音区眉眼—面颊—口颌多通道协同缺失（`high_note_facial_effort`）：控制个人常规
   演唱基线后，比较高难段内「闭眼/眼裂变小（eye↓）、眼周挤紧（eyeSquint↑）、面颊
   上提（cheekSquint↑）、皱眉（browDown↑）、下颌打开（jawOpen↑）」的 z 变化。
   真人常在吃力高音/高位头声时闭眼并带动眼周与面颊一起参与；若高难段全程平脸、
   只有嘴张而眉眼不参与、或只皱眉而眼周/面颊无响应，记为表演式用力。

所有分量只作可解释旁证，不回写 AV 五分量、声画置信度与综合 AI 概率。MediaPipe
478 点看不到眼球微动、声带、喉位或真正面部肌肉，头动只是上半身/镜头动作代理，
看不到全身舞蹈或肩部；摄像头抖动/裁切/变焦、美颜滤镜、训练有素的歌手/舞者、耳返、
强压缩/修音/后期、远景/侧脸/遮挡都会造成误判或漏检。任何疑点必须回放切片人工核对。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import numpy as np

log = logging.getLogger("voicetrace.stage_effort")

STAGE_EFFORT_VERSION = 1

STAGE_EFFORT_THRESHOLDS: dict[str, float] = {
    # 时间窗
    "win_s": 2.4,
    "hop_s": 0.8,
    "min_duration_s": 3.0,
    "min_active_s": 1.5,
    "active_above_noise_db": 6.0,
    "active_floor_db": -40.0,
    "window_min_active_s": 1.0,
    "window_min_active_frac": 0.40,
    "window_min_face_cov": 0.60,
    # 运动强度（0..1）：平滑后头部平移速度、摆幅、倾角、尺度变化
    "motion_smooth_s": 0.18,
    "motion_speed_lo": 0.020,       # 帧宽/秒
    "motion_speed_hi": 0.180,
    "motion_sway_lo": 0.010,        # 相对窗口中位的 2D 半径 P90（帧宽/高比例）
    "motion_sway_hi": 0.090,
    "motion_tilt_lo": 0.030,        # 弧度，P95-P5
    "motion_tilt_hi": 0.220,
    "motion_zoom_lo": 0.015,        # log 脸宽，P95-P5
    "motion_zoom_hi": 0.120,
    "motion_speed_weight": 0.42,
    "motion_sway_weight": 0.28,
    "motion_tilt_weight": 0.18,
    "motion_zoom_weight": 0.12,
    "motion_on": 0.56,              # 大幅动作门槛
    "motion_strong": 0.74,
    # 气息/音高稳定度（0..1）
    "stab_smooth_s": 0.35,
    "pitch_drift_hi_st": 0.55,      # 慢漂移 SD ≥0.55 半音 → 稳定度 0
    "pitch_drift_lo_st": 0.10,      # ≤0.10 半音 → 稳定度 1
    "db_drift_hi_db": 1.40,         # 慢漂移 SD ≥1.40 dB → 稳定度 0
    "db_drift_lo_db": 0.25,         # ≤0.25 dB → 稳定度 1
    "pitch_weight": 0.55,
    "db_weight": 0.45,
    "stab_on": 0.72,                # 气息异常稳定门槛
    "stab_strong": 0.86,
    "active_need_pitch_frac": 0.60,
    # 高难/高音区
    "high_pitch_pct": 70.0,
    "high_pitch_min_above_median_st": 2.0,
    "high_min_span_st": 4.0,
    "high_seg_gap_s": 0.12,
    "high_seg_min_s": 0.25,
    "high_total_min_s": 1.0,
    "hi_win_frac_on": 0.18,
    "hi_win_frac_base": 0.05,
    "demand_motion_min": 0.55,
    "demand_delta_on": 0.05,
    "demand_motion_low": 0.45,
    # 高音表情
    "effort_smooth_s": 0.12,
    "z_clip": 3.0,
    "effort_min_high_s": 0.8,
    "effort_min_base_s": 1.0,
    "effort_eye_z_on": 0.50,
    "effort_eye_close_on": 0.50,
    "effort_squint_on": 0.45,
    "effort_cheek_on": 0.35,
    "effort_brow_only": 0.55,
    "effort_flat": 0.25,
    "effort_chan_min_range": 0.015,   # 某通道常规段 P90-P10 小于此值视为该表情通道不可用（退化/磨皮）
    "effort_eye_min_range": 0.006,    # 眼裂几何通道常规段 P90-P10 最小变化
    "effort_min_upper_usable": 2.0,   # 眼周挤紧/面颊/皱眉至少 2 个通道可用才评估多通道协同
    # 融合
    "weight_motion_breath": 0.45,
    "weight_demand_motion": 0.30,
    "weight_high_effort": 0.25,
    "mix_conf": 0.78,
    "weak_score": 56.5,
    "strong_score": 66.0,
    "natural_score": 43.0,
    "event_merge_gap_s": 0.6,
    "event_min_s": 0.8,
    "strong_min_susp_s": 1.6,
    "weak_min_susp_s": 0.8,
}

_EVENT_MIN = 0.8

_DEFAULT_CAVEATS = [
    "本模块只作声画旁证，不改 AV 五分量、声画置信度、综合 AI 概率与同曲判定；任何疑点都必须回放原始视频切片由人耳人眼复核，不能单凭本模块指控假唱。",
    "没有人体姿态模型：MediaPipe 478 点只能提供人脸框中心平移、头部倾角与脸宽尺度，本模块把它们当作上半身/镜头动作代理，看不到肩部、躯干或全身舞蹈；摄像头晃动、裁切、变焦、推拉镜头会伪装成“大幅动作”，远景、侧脸、遮挡、15 fps 抽帧会让动作漏检。",
    "“气息稳定”只用去趋势后的音高慢漂移与响度慢漂移近似：感受不到肺活量、胸腹呼吸与声门下压；伴奏串入、压缩/限制器、自动增益、修音/混响与音频来源（混音/分离人声）都会改变漂移读数，分离人声降权 22%。",
    "训练有素的歌手、舞者、舞台经验丰富者、使用无线耳返者可以边大幅舞动边保持稳定唱功；强压缩与后期也会把真人动态抹平。大幅动作下气息仍稳只是疑点，不是假唱证明。",
    "高音区/高位头声只由相对本曲的音高分布自动估计，不识别真声/假声/头声/混声/戏腔/咽音；闭口音、哼鸣、长音慢歌、不会做表情、舞台管理、墨镜/刘海/远景/侧脸/遮挡、美颜磨皮与 478 点看不到眼球微动都会影响“闭眼/皱眉/面颊”读数。",
    "表情存在巨大个体差异：有人高音紧闭双眼，有人天生少皱眉或只张嘴；只皱眉、平脸或多通道缺失只是表演式用力的弱旁证，不能单独定性；请对照高难段前后的换气、口型、喉部/颈部与整段一致性综合判断。",
    "软件看不到舌头、声带、喉位与真实气息；不要把“动作大、表情少”与“假唱”简单画等号，应结合气口、口型、辅音、高跳跃音、麦克风持握与原始文件听审交叉复核。",
]


def stage_effort_unavailable(reason: str, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "version": STAGE_EFFORT_VERSION,
        "available": False,
        "applicable": False,
        "verdict": "not_applicable",
        "label": "证据不足",
        "tone": "neutral",
        "headline": "舞台动作—气息稳定性与高音表情证据不足",
        "summary": reason,
        "score": None,
        "components": [],
        "events": [],
        "suspicious_events": [],
        "metrics": {},
        "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": list(_DEFAULT_CAVEATS)},
        "elapsed_seconds": round(float(elapsed), 2),
    }


def _clean(x: Any, n: int | None = None) -> np.ndarray:
    a = np.asarray(x, dtype=float).reshape(-1)
    if n is not None:
        if len(a) < n:
            a = np.pad(a, (0, n - len(a)), constant_values=np.nan)
        elif len(a) > n:
            a = a[:n]
    return a


def _interp_limited(tx: np.ndarray, x: np.ndarray, tq: np.ndarray, max_gap: float) -> np.ndarray:
    """线性插值，但只在有效点覆盖且相邻有效样本间隔不超过 max_gap 处给出值。"""
    ok = np.isfinite(x) & np.isfinite(tx)
    out = np.full(len(tq), np.nan, dtype=float)
    if int(ok.sum()) < 2:
        return out
    xs = tx[ok]
    ys = x[ok]
    idx = np.searchsorted(xs, tq)
    idx_hi = np.clip(idx, 0, len(xs) - 1)
    idx_lo = np.clip(idx - 1, 0, len(xs) - 1)
    y = np.interp(tq, xs, ys, left=np.nan, right=np.nan)
    gap_prev = np.abs(tq - xs[idx_lo])
    gap_next = np.abs(xs[idx_hi] - tq)
    nearest = np.minimum(gap_prev, gap_next)
    # 两侧都在插值区间内时，要求夹住 tq 的两个有效样本间隔不超过 max_gap
    inside = (tq >= xs[0]) & (tq <= xs[-1])
    bracket_gap = xs[idx_hi] - xs[idx_lo]
    good = inside & (nearest <= max(1e-6, max_gap)) & (bracket_gap <= max(1e-6, max_gap) + 1e-6)
    out[good] = y[good]
    out[(tq == xs[0]) | (tq == xs[-1])] = y[(tq == xs[0]) | (tq == xs[-1])]
    return out


def _moving_avg(x: np.ndarray, win: int) -> np.ndarray:
    """忽略 NaN 的居中滑动平均；全 NaN 区域保持 NaN。"""
    n = len(x)
    if win <= 1 or n == 0:
        return np.asarray(x, dtype=float).copy()
    win = int(max(1, min(win, n if n % 2 == 1 else max(1, n - 1))))
    if win % 2 == 0:
        win += 1
    if win > n:
        win = n if n % 2 == 1 else n - 1
    if win <= 0:
        return np.asarray(x, dtype=float).copy()
    half = win // 2
    v = np.isfinite(x)
    xf = np.where(v, x, 0.0)
    c = v.astype(float)
    k = np.ones(win, dtype=float)
    s = np.convolve(xf, k, mode="same")
    ncnt = np.convolve(c, k, mode="same")
    out = np.full(n, np.nan, dtype=float)
    ok = ncnt >= max(1.0, 0.35 * win)
    out[ok] = s[ok] / ncnt[ok]
    # 窗口覆盖边缘：至少要有 min(3, half+1) 个有效点
    min_cnt = float(min(3, half + 1))
    out[ncnt < min_cnt] = np.nan
    return out


def _robust_sd(x: np.ndarray) -> float:
    v = np.asarray(x, dtype=float)
    v = v[np.isfinite(v)]
    if v.size < 3:
        return float("nan")
    med = float(np.median(v))
    return float(1.4826 * np.median(np.abs(v - med)))


def _robust_med(x: np.ndarray, mask: np.ndarray | None = None) -> float | None:
    v = np.asarray(x, dtype=float)
    if mask is not None:
        v = v[mask]
    v = v[np.isfinite(v)]
    return float(np.median(v)) if v.size else None


def _safe_mean(x: np.ndarray, mask: np.ndarray | None = None) -> float | None:
    v = np.asarray(x, dtype=float)
    if mask is not None:
        v = v[mask]
    v = v[np.isfinite(v)]
    return float(np.mean(v)) if v.size else None


def _interp_bool(tx: np.ndarray, x: np.ndarray, tq: np.ndarray, max_gap: float) -> np.ndarray:
    y = _interp_limited(tx, x.astype(float), tq, max_gap)
    return np.isfinite(y) & (y >= 0.5)


def _group_mask(t: np.ndarray, mask: np.ndarray, gap_s: float, min_s: float) -> list[dict[str, float]]:
    """把 100 Hz 布尔掩码按时间并成连续段（允许 ≤gap_s 间隙）。"""
    idx = np.where(mask)[0]
    if idx.size == 0:
        return []
    segs: list[list[int]] = []
    cur = [int(idx[0]), int(idx[0])]
    for i in idx[1:]:
        i = int(i)
        if t[i] - t[cur[1]] <= gap_s:
            cur[1] = i
        else:
            segs.append(cur)
            cur = [i, i]
    segs.append(cur)
    out: list[dict[str, float]] = []
    for s, e in segs:
        a, b = float(t[s]), float(t[e])
        if (b - a) >= min_s:
            out.append({"start": round(a, 2), "end": round(b, 2), "duration": round(b - a, 2)})
    return out


def _audio_stability(A: dict[str, Any], tA: np.ndarray, active: np.ndarray, ts: float, te: float) -> dict[str, Any] | None:
    T = STAGE_EFFORT_THRESHOLDS
    w = (tA >= ts) & (tA < te)
    if int(w.sum()) < 10:
        return None
    act = w & active
    n_act = int(act.sum())
    if n_act < 10:
        return None
    # 去掉换字/换音与乐句首尾边界，只看持续发声核心：避免把正常的音高跳变/pitch glide
    # 当作“气息不稳”。同时把音高 0.30 s 内跳 ≥1 半音的前后 0.30 s 视为换音过渡并剔除。
    dt = float(np.median(np.diff(tA))) if len(tA) > 1 else 0.01
    dt = dt if dt > 0 else 0.01
    lag = max(1, int(round(0.30 / dt)))
    if len(tA) > 2 * lag + 2:
        k = np.ones(2 * lag + 1, dtype=float)
        edge_core = np.convolve(active.astype(float), k, mode="same") >= (2 * lag + 1 - 1e-6)
        midi_full = _clean(A.get("midi"), len(tA))
        jump = np.zeros(len(tA), dtype=bool)
        a0 = np.abs(midi_full[lag:] - midi_full[:-lag]) >= 1.0
        jump[:-lag] |= a0
        near_jump = np.convolve(jump.astype(float), np.ones(lag + 1, dtype=float), mode="same") > 0
        near_jump |= np.convolve(jump.astype(float), np.ones(lag + 1, dtype=float), mode="full")[:len(tA)] > 0
        steady = active & edge_core & ~near_jump
    else:
        steady = active
    # 音高
    pm = steady & np.isfinite(A["midi"])
    if int(pm.sum()) < max(8, int(T["active_need_pitch_frac"] * n_act)):
        pm = act & np.isfinite(A["midi"])
    if int(pm.sum()) < max(8, int(0.5 * n_act)):
        return None
    tm = tA[pm]
    pitch = A["midi"][pm]
    pw = max(5, int(round(0.90 / dt)))
    full_p = np.where(act, A["midi"], np.nan)
    p_center = _moving_avg(full_p, pw)
    p_res = pitch - p_center[pm]
    okr = np.isfinite(p_res)
    p_sd = _robust_sd(p_res[okr])
    # 响度
    dm = steady & np.isfinite(A["db"])
    if int(dm.sum()) < max(8, int(0.5 * n_act)):
        dm = act & np.isfinite(A["db"])
    full_d = np.where(act, A["db"], np.nan)
    d_center = _moving_avg(full_d, pw)
    d_res = A["db"][dm] - d_center[dm]
    okd = np.isfinite(d_res)
    d_sd = _robust_sd(d_res[okd])
    if not (np.isfinite(p_sd) and np.isfinite(d_sd)):
        return None
    p_sd_total = _robust_sd(pitch)
    d_sd_total = _robust_sd(A["db"][dm])
    p_stab = float(np.clip((float(T["pitch_drift_hi_st"]) - p_sd) / max(1e-6, float(T["pitch_drift_hi_st"]) - float(T["pitch_drift_lo_st"])), 0.0, 1.0))
    d_stab = float(np.clip((float(T["db_drift_hi_db"]) - d_sd) / max(1e-6, float(T["db_drift_hi_db"]) - float(T["db_drift_lo_db"])), 0.0, 1.0))
    stab = float(T["pitch_weight"]) * p_stab + float(T["db_weight"]) * d_stab
    return {
        "pitch_drift_st": round(float(p_sd), 3),
        "db_drift_db": round(float(d_sd), 3),
        "pitch_resid_total_st": round(float(p_sd_total), 3) if np.isfinite(p_sd_total) else None,
        "db_resid_total_db": round(float(d_sd_total), 3) if np.isfinite(d_sd_total) else None,
        "pitch_stability": round(p_stab, 3),
        "db_stability": round(d_stab, 3),
        "stability": round(stab, 3),
        "active_seconds": round(n_act / 100.0, 2),
    }


def _window_motion(tg_w: np.ndarray, cxw: np.ndarray, cyw: np.ndarray, rollw: np.ndarray, logfww: np.ndarray) -> dict[str, Any] | None:
    T = STAGE_EFFORT_THRESHOLDS
    ok = np.isfinite(tg_w) & np.isfinite(cxw) & np.isfinite(cyw) & np.isfinite(rollw) & np.isfinite(logfww)
    if int(ok.sum()) < max(8, int(0.5 * len(tg_w))):
        return None
    t = tg_w[ok]
    cx = cxw[ok]
    cy = cyw[ok]
    ro = rollw[ok]
    lf = logfww[ok]
    if (t[-1] - t[0]) < 1.0:
        return None
    dt = np.diff(t)
    dt = np.where(dt > 1e-4, dt, 1.0 / 15.0)
    vx = np.diff(cx) / dt
    vy = np.diff(cy) / dt
    speed = np.hypot(vx, vy)
    # 速度取 P75；短窗内 P75 比 max 更能抵抗单帧抖动
    speed_p75 = float(np.percentile(speed, 75))
    # 摆幅：相对窗口中位的二维半径 P90
    rx = cx - float(np.median(cx))
    ry = cy - float(np.median(cy))
    rad = np.hypot(rx, ry)
    sway_p90 = float(np.percentile(rad, 90))
    tilt_range = float(np.percentile(ro, 95) - np.percentile(ro, 5))
    zoom_range = float(np.percentile(lf, 95) - np.percentile(lf, 5))

    def _t01(val: float, lo: float, hi: float) -> float:
        return float(np.clip((val - lo) / max(1e-9, hi - lo), 0.0, 1.0))

    st = _t01(speed_p75, T["motion_speed_lo"], T["motion_speed_hi"])
    sw = _t01(sway_p90, T["motion_sway_lo"], T["motion_sway_hi"])
    tt = _t01(tilt_range, T["motion_tilt_lo"], T["motion_tilt_hi"])
    zz = _t01(zoom_range, T["motion_zoom_lo"], T["motion_zoom_hi"])
    motion = float(T["motion_speed_weight"]) * st + float(T["motion_sway_weight"]) * sw + float(T["motion_tilt_weight"]) * tt + float(T["motion_zoom_weight"]) * zz
    return {
        "motion": round(float(np.clip(motion, 0.0, 1.0)), 4),
        "speed_p75": round(speed_p75, 4),
        "sway_p90": round(sway_p90, 4),
        "tilt_range": round(tilt_range, 4),
        "zoom_range": round(zoom_range, 4),
        "speed_t": round(st, 3),
        "sway_t": round(sw, 3),
        "tilt_t": round(tt, 3),
        "zoom_t": round(zz, 3),
        "face_cov": round(float(ok.mean()), 3),
    }


def _merge_events(evs: list[dict[str, Any]], gap_s: float, min_s: float) -> list[dict[str, Any]]:
    if not evs:
        return []
    evs = sorted(evs, key=lambda x: (x.get("start", 0.0), x.get("end", 0.0)))
    out: list[dict[str, Any]] = []
    cur = dict(evs[0])
    for ev in evs[1:]:
        if ev.get("start", 0.0) <= cur.get("end", 0.0) + gap_s:
            cur["end"] = max(cur.get("end", 0.0), ev.get("end", 0.0))
            cur["time_range"] = [round(cur["start"], 2), round(cur["end"], 2)]
            for k in ("motion_intensity", "vocal_stability", "severity", "pitch_drift_st", "db_drift_db", "speed_p75", "sway_p90", "tilt_range", "zoom_range"):
                if ev.get(k) is not None and cur.get(k) is not None:
                    cur[k] = max(float(cur[k]), float(ev[k]))
        else:
            out.append(cur)
            cur = dict(ev)
    out.append(cur)
    return [e for e in out if (float(e.get("end", 0.0)) - float(e.get("start", 0.0))) >= min_s]


def analyze_stage_effort(
    rows: list[dict[str, Any]],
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
    """在 15 fps 声画网格上评估「大幅动作×气息超稳」「高难段不收敛」「高音区眉眼协同缺失」。"""
    t0 = time.time()
    T = STAGE_EFFORT_THRESHOLDS
    try:
        tg = _clean(t_grid)
        n_f = len(tg)
        fps = float(fps if fps and fps > 2 else 15.0)
        if n_f < int(max(float(T["min_duration_s"]), 2.0 * fps)):
            return stage_effort_unavailable("视频过短，无法分析舞台动作—气息稳定性与高音表情。", time.time() - t0)
        tA = _clean(A.get("t"))
        db = _clean(A.get("db"), len(tA))
        voiced = _clean(A.get("voiced"), len(tA))
        midi = _clean(A.get("midi"), len(tA))
        if len(tA) < 20 or not np.isfinite(db).any():
            return stage_effort_unavailable("音频特征不足，无法评估气息/音高稳定度。", time.time() - t0)
        noise_floor = float(A.get("noise_floor_db") if A.get("noise_floor_db") is not None else -60.0)
        active_a = (voiced >= 0.5) & np.isfinite(db) & (db >= noise_floor + float(T["active_above_noise_db"])) & (db >= float(T["active_floor_db"]))
        # tA 通常是 100 Hz；按中位采样间隔估算活跃秒数
        dt_a = float(np.median(np.diff(tA))) if len(tA) > 1 else 0.01
        dt_a = dt_a if dt_a > 0 else 0.01
        act_s = float(active_a.sum() * dt_a)
        if act_s < float(T["min_active_s"]):
            return stage_effort_unavailable(f"有效演唱仅 {act_s:.1f} s（<{T['min_active_s']:.1f} s），无法评估动作—气息关系。", time.time() - t0)

        row_t = np.asarray([float(r.get("t", 0.0)) for r in rows], dtype=float) if rows else np.array([])
        row_ok = np.asarray([float(r.get("ok", 0) or 0) for r in rows], dtype=float) if rows else np.array([])
        if len(row_t) < 3 or len(row_t) != len(row_ok):
            return stage_effort_unavailable("没有人脸逐帧关键点，无法评估动作与高音表情。", time.time() - t0)
        face_cov = float(np.mean(row_ok >= 0.5)) if len(row_ok) else 0.0
        if face_cov < 0.35:
            return {
                **stage_effort_unavailable(
                    f"可见人脸帧覆盖不足（{face_cov * 100:.0f}% < 35%）：无法区分动作/遮挡/镜头切走，本旁证不适用。",
                    time.time() - t0,
                ),
                "metrics": {"face_coverage": round(face_cov, 3), "active_seconds": round(act_s, 2)},
            }

        # ---------- 视觉序列（15 fps 网格）----------
        ok_g = _interp_bool(row_t, (row_ok >= 0.5), tg, 0.20)

        def _vs(key: str, smooth_s: float, max_gap: float = 0.20) -> np.ndarray:
            raw = np.asarray([float(r.get(key, np.nan)) if r.get("ok") else np.nan for r in rows], dtype=float)
            if np.isfinite(raw).sum() < 3:
                return np.full(n_f, np.nan)
            g = _interp_limited(row_t, raw, tg, max_gap)
            return _moving_avg(g, max(1, int(round(smooth_s * fps))))

        cx_s = _vs("cx", float(T["motion_smooth_s"]))
        cy_s = _vs("cy", float(T["motion_smooth_s"]))
        roll_s = _vs("roll", float(T["motion_smooth_s"]))
        fw_raw = np.asarray([float(r.get("face_w_px", np.nan)) if r.get("ok") else np.nan for r in rows], dtype=float)
        fw_valid = fw_raw[np.isfinite(fw_raw) & (fw_raw > 1.0)]
        fw_med = float(np.median(fw_valid)) if fw_valid.size else 1.0
        logfw_raw = np.log(np.clip(fw_raw, 1e-3, None) / max(1.0, fw_med))
        logfw_s = _moving_avg(_interp_limited(row_t, logfw_raw, tg, 0.20), max(1, int(round(float(T["motion_smooth_s"]) * fps))))

        ef_s = float(T["effort_smooth_s"])
        eye_s = _vs("eye", ef_s, 0.20)
        bs_jaw_s = _vs("bs_jaw", ef_s, 0.20)
        bs_squint_s = _vs("bs_eye_squint", ef_s, 0.20)
        bs_cheek_s = _vs("bs_cheek", ef_s, 0.20)
        bs_browdown_s = _vs("bs_brow_down", ef_s, 0.20)
        bs_browinner_s = _vs("bs_brow_inner", ef_s, 0.20)
        bs_ok_g = _interp_bool(row_t, np.asarray([float(r.get("bs_ok", 0) or 0) for r in rows], dtype=float) if rows else np.array([]), tg, 0.20) if len(rows) == len(row_t) else np.zeros(n_f, dtype=bool)

        # 音频掩码插到 15 fps 网格
        act_g = _interp_bool(tA, active_a.astype(float), tg, 0.15)

        # ---------- 高难/高音区 ----------
        hi_mask_a = np.zeros(len(tA), dtype=bool)
        hi_segments: list[dict[str, float]] = []
        high_info: dict[str, Any] = {"available": False, "reason": "音高动态跨度不足或高音段太短", "total_s": 0.0, "baseline_s": 0.0}
        midi_act = midi[active_a & np.isfinite(midi)]
        has_high = False
        if midi_act.size >= int(0.8 * 100) and np.isfinite(midi_act).any():
            p10, p50, p70, p90 = [float(x) for x in np.percentile(midi_act, [10, 50, 70, 90])]
            span = p90 - p10
            hi_thr = max(p70, p50 + float(T["high_pitch_min_above_median_st"]))
            if span >= float(T["high_min_span_st"]):
                hi_mask_a = active_a & np.isfinite(midi) & (midi >= hi_thr)
                segs = _group_mask(tA, hi_mask_a, float(T["high_seg_gap_s"]), float(T["high_seg_min_s"]))
                tot_hi = sum(float(s["duration"]) for s in segs)
                base_s = float(np.sum(active_a & ~hi_mask_a) * dt_a)
                high_info = {
                    "available": bool(segs and tot_hi >= float(T["high_total_min_s"])),
                    "reason": "" if (segs and tot_hi >= float(T["high_total_min_s"])) else "高音段累计不足",
                    "p10_midi": round(p10, 2), "median_midi": round(p50, 2), "p70_midi": round(p70, 2), "p90_midi": round(p90, 2),
                    "span_st": round(span, 2), "threshold_midi": round(hi_thr, 2),
                    "total_s": round(tot_hi, 2), "baseline_s": round(base_s, 2), "segment_count": len(segs),
                }
                if high_info["available"]:
                    has_high = True
                    hi_segments = segs
                    for s in hi_segments:
                        w = (tA >= s["start"]) & (tA <= s["end"]) & hi_mask_a
                        vals = midi[w & np.isfinite(midi)]
                        s["peak_midi"] = round(float(np.max(vals)), 2) if vals.size else None
                        s["mean_midi"] = round(float(np.mean(vals)), 2) if vals.size else None
                else:
                    hi_mask_a[:] = False
        hi_g = _interp_bool(tA, hi_mask_a.astype(float), tg, 0.15) if has_high else np.zeros(n_f, dtype=bool)

        # ---------- 分窗 ----------
        win_n = max(6, int(round(float(T["win_s"]) * fps)))
        hop_n = max(2, int(round(float(T["hop_s"]) * fps)))
        win_records: list[dict[str, Any]] = []
        for s in range(0, max(1, n_f - win_n + 1), hop_n):
            e = min(n_f, s + win_n)
            ts, te = float(tg[s]), float(tg[e - 1])
            if te - ts < 1.0:
                continue
            wm = act_g[s:e] & np.isfinite(eye_s[s:e])
            act_sec_g = float(np.sum(act_g[s:e]) / fps)
            face_cov_w = float(np.mean(ok_g[s:e])) if e > s else 0.0
            # 优先用音频原始网格统计活跃秒数与气息稳定度
            w_a = (tA >= ts) & (tA < te)
            act_w = w_a & active_a
            act_sec = float(act_w.sum() * dt_a)
            rec: dict[str, Any] = {
                "start": round(ts, 2), "end": round(te, 2),
                "active_sec": round(act_sec, 2),
                "active_frac": round(act_sec / max(1e-6, te - ts), 3),
                "face_cov": round(face_cov_w, 3),
                "hi_frac": round(float(np.mean(hi_g[s:e])) if has_high else 0.0, 3),
                "valid": False,
            }
            if act_sec < float(T["window_min_active_s"]) or rec["active_frac"] < float(T["window_min_active_frac"]):
                win_records.append(rec)
                continue
            stab = _audio_stability(A, tA, active_a, ts, te)
            if stab is None:
                win_records.append(rec)
                continue
            rec.update(stab)
            if face_cov_w >= float(T["window_min_face_cov"]):
                mo = _window_motion(tg[s:e], cx_s[s:e], cy_s[s:e], roll_s[s:e], logfw_s[s:e])
                if mo is not None:
                    rec.update(mo)
                    rec["valid"] = True
            win_records.append(rec)

        valid_wins = [w for w in win_records if w.get("valid")]
        if not valid_wins:
            return {
                **stage_effort_unavailable(
                    f"有效演唱且可见人脸的 2.4 s 分析窗不足（人脸覆盖 {face_cov * 100:.0f}%）：无法评估动作—气息关系。",
                    time.time() - t0,
                ),
                "metrics": {"face_coverage": round(face_cov, 3), "active_seconds": round(act_s, 2)},
            }

        # ---------- 分量 1：大幅动作 × 气息异常稳定 ----------
        susp_wins: list[dict[str, Any]] = []
        sev_vals: list[float] = []
        for w in valid_wins:
            mo = float(w.get("motion", 0.0))
            stb = float(w.get("stability", 0.0))
            sev_m = float(np.clip((mo - 0.45) / max(1e-6, 0.85 - 0.45), 0.0, 1.0))
            sev_s = float(np.clip((stb - 0.60) / max(1e-6, 0.95 - 0.60), 0.0, 1.0))
            sev = sev_m * sev_s
            w["sev"] = round(sev, 3)
            w["suspicious"] = bool(mo >= float(T["motion_on"]) and stb >= float(T["stab_on"]))
            if w["suspicious"]:
                susp_wins.append(w)
                sev_vals.append(sev)
        valid_n = len(valid_wins)
        susp_ratio = len(susp_wins) / max(1, valid_n)
        max_sev = max(sev_vals) if sev_vals else 0.0
        ratio_term = float(np.clip((susp_ratio - 0.10) / 0.45, 0.0, 1.0))
        susp_term = 0.60 * ratio_term + 0.40 * float(np.clip(max_sev, 0.0, 1.0))
        comp1 = float(32.0 + 63.0 * susp_term)
        if susp_ratio <= 0.0:
            comp1 = min(comp1, 40.0)

        motion_events_raw: list[dict[str, Any]] = []
        for w in susp_wins:
            ts, te = float(w["start"]), float(w["end"])
            mo, stb = float(w["motion"]), float(w["stability"])
            strong = mo >= float(T["motion_strong"]) and stb >= float(T["stab_strong"])
            ev = {
                "type": "motion_breath_mismatch",
                "start": round(ts, 2), "end": round(te, 2),
                "time_range": [round(ts, 2), round(te, 2)],
                "title": "大幅动作中气息/音高异常平稳",
                "motion_intensity": round(mo * 100.0, 1),
                "vocal_stability": round(stb * 100.0, 1),
                "pitch_drift_st": w.get("pitch_drift_st"),
                "db_drift_db": w.get("db_drift_db"),
                "speed_p75": w.get("speed_p75"), "sway_p90": w.get("sway_p90"),
                "tilt_range": w.get("tilt_range"), "zoom_range": w.get("zoom_range"),
                "severity": round(float(w["sev"]), 3),
                "strong": bool(strong),
                "suspicious": True,
                "detail": (
                    f"{ts:.1f}–{te:.1f}s 头部/上半身动作代理强度 {mo * 100:.0f}/100（平移速度 P75 {float(w.get('speed_p75', 0)):.3f} 帧宽/s、"
                    f"摆幅 P90 {float(w.get('sway_p90', 0)):.3f}、倾角 {float(w.get('tilt_range', 0)):.2f} rad），"
                    f"同期气息/音高稳定度 {stb * 100:.0f}/100（音高慢漂移 SD {float(w.get('pitch_drift_st', 0)):.3f} 半音、"
                    f"响度慢漂移 SD {float(w.get('db_drift_db', 0)):.3f} dB）——动作很大而声音几乎不受气息影响，"
                    "常见于 AI 假唱只装动作不喘气；需回放切片排除耳返、强压缩、舞蹈训练与镜头晃动。"
                ),
            }
            motion_events_raw.append(ev)
        motion_events = _merge_events(motion_events_raw, float(T["event_merge_gap_s"]), float(T["event_min_s"]))
        for ev in motion_events:
            ev["strong"] = bool(float(ev.get("motion_intensity", 0)) >= float(T["motion_strong"]) * 100.0 and float(ev.get("vocal_stability", 0)) >= float(T["stab_strong"]) * 100.0)
        susp_s = round(sum(max(0.0, float(e["end"]) - float(e["start"])) for e in motion_events), 2)

        # ---------- 分量 2：高难段动作不收敛 ----------
        comp2: float | None = None
        comp2_detail = ""
        demand_events: list[dict[str, Any]] = []
        motion_hi = motion_base = demand_delta = None
        comp2_natural = False
        comp2_suspicious = False
        demand_wins: list[dict[str, Any]] = []
        base_wins: list[dict[str, Any]] = []
        if has_high:
            demand_wins = [w for w in valid_wins if float(w.get("hi_frac", 0.0)) >= float(T["hi_win_frac_on"])]
            base_wins = [w for w in valid_wins if float(w.get("hi_frac", 0.0)) <= float(T["hi_win_frac_base"])]
            if demand_wins:
                motion_hi = float(np.mean([float(w.get("motion", 0.0)) for w in demand_wins]))
                if base_wins:
                    motion_base = float(np.mean([float(w.get("motion", 0.0)) for w in base_wins]))
                else:
                    others = [float(w.get("motion", 0.0)) for w in valid_wins if w not in demand_wins]
                    motion_base = float(np.median(others)) if others else None
                if motion_base is not None:
                    demand_delta = float(motion_hi - motion_base)
                    s2 = 50.0 + 45.0 * float(np.clip((demand_delta - float(T["demand_delta_on"])) / 0.30, -1.0, 1.0))
                    if motion_hi < float(T["demand_motion_low"]):
                        s2 = min(s2, 45.0)
                    if motion_hi < float(T["demand_motion_min"]):
                        s2 = min(s2, 55.0)
                    comp2 = float(np.clip(s2, 0.0, 100.0))
                    comp2_natural = bool(motion_hi < float(T["demand_motion_low"]) or demand_delta <= -0.08)
                    comp2_suspicious = bool(motion_hi >= float(T["demand_motion_min"]) and demand_delta >= float(T["demand_delta_on"]))
                    comp2_detail = (
                        f"高难段动作 {motion_hi * 100:.0f}/100 vs 常规段 {motion_base * 100:.0f}/100（Δ{'+' if demand_delta >= 0 else ''}{demand_delta * 100:.0f}）；"
                        + ("高难段动作不降反增/维持大幅" if comp2_suspicious else ("高难段动作明显收敛" if comp2_natural else "高难段动作变化不明显"))
                    )
                    # 逐高音段：若该段附近窗口运动大且高于基线，生成事件
                    for seg in hi_segments:
                        ov = [w for w in valid_wins if float(w["end"]) >= float(seg["start"]) and float(w["start"]) <= float(seg["end"])]
                        ov_d = [w for w in ov if float(w.get("hi_frac", 0.0)) >= 0.10] or ov
                        if not ov_d:
                            continue
                        seg_mo = float(np.mean([float(w.get("motion", 0.0)) for w in ov_d]))
                        if seg_mo >= float(T["demand_motion_min"]) and (motion_base is None or seg_mo - motion_base >= float(T["demand_delta_on"])):
                            a, b = float(seg["start"]), float(seg["end"])
                            demand_events.append({
                                "type": "high_demand_motion_nonretraction",
                                "start": round(a, 2), "end": round(b, 2),
                                "time_range": [round(a, 2), round(b, 2)],
                                "title": "高难段动作不收敛",
                                "motion_intensity": round(seg_mo * 100.0, 1),
                                "baseline_motion": round((motion_base or 0.0) * 100.0, 1),
                                "severity": round(float(np.clip((seg_mo - (motion_base or 0.0)) / 0.30, 0.15, 1.0)) * 0.65, 3),
                                "strong": False,
                                "suspicious": bool(comp2_suspicious),
                                "detail": (
                                    f"{a:.1f}–{b:.1f}s 高难/高音段（峰值 MIDI {seg.get('peak_midi', '—')}，相对本曲门槛 MIDI {high_info.get('threshold_midi', '—')}）"
                                    f"动作强度 {seg_mo * 100:.0f}/100，常规段 {((motion_base if motion_base is not None else 0.0) * 100):.0f}/100："
                                    "正常歌手常在高难段收住动作、给气息和稳定让路，此处不收敛反增，疑点需回放核对。"
                                ),
                            })
                    demand_events = _merge_events(demand_events, float(T["event_merge_gap_s"]), 0.25)

        # ---------- 分量 3：高音区眉眼—面颊—口颌多通道协同 ----------
        comp3: float | None = None
        comp3_detail = ""
        effort_events: list[dict[str, Any]] = []
        assessed_high_s = 0.0
        susp_effort_s = 0.0
        effort_natural = False
        effort_suspicious = False
        effort_info: dict[str, Any] = {}
        base_face = act_g & ~hi_g & ok_g & bs_ok_g
        high_face = hi_g & ok_g & bs_ok_g
        need_channels = np.isfinite(eye_s) & np.isfinite(bs_jaw_s) & np.isfinite(bs_squint_s) & np.isfinite(bs_cheek_s) & np.isfinite(bs_browdown_s) & np.isfinite(bs_browinner_s)
        base_face = base_face & need_channels
        high_face = high_face & need_channels
        base_sec = float(base_face.sum() / fps)
        high_sec = float(high_face.sum() / fps)
        effort_info = {"base_seconds": round(base_sec, 2), "high_seconds": round(high_sec, 2)}
        if has_high and base_sec >= float(T["effort_min_base_s"]) and high_sec >= float(T["effort_min_high_s"]):
            def _zchan(raw: np.ndarray, base_mask: np.ndarray, floor: float, min_range: float, invert: bool = False) -> tuple[np.ndarray | None, bool]:
                bv = raw[base_mask & np.isfinite(raw)]
                if bv.size < 10:
                    return None, False
                med = float(np.median(bv))
                p10, p90 = [float(x) for x in np.percentile(bv, [10, 90])]
                usable = (p90 - p10) >= float(min_range)
                if not usable:
                    return None, False
                sd = _robust_sd(bv)
                if not np.isfinite(sd):
                    sd = float(np.std(bv))
                scale = max(float(floor), float(sd) if np.isfinite(sd) else 0.0)
                z = (raw - med) / scale
                if invert:
                    z = -z
                return np.clip(z, -float(T["z_clip"]), float(T["z_clip"])), True

            eye_base = float(np.median(eye_s[base_face]))
            z_eye_close, eye_usable = _zchan(eye_s, base_face, max(0.10 * abs(eye_base), 0.003), float(T["effort_eye_min_range"]), invert=True)
            z_eye_squint, sq_usable = _zchan(bs_squint_s, base_face, 0.06, float(T["effort_chan_min_range"]))
            z_cheek, ch_usable = _zchan(bs_cheek_s, base_face, 0.06, float(T["effort_chan_min_range"]))
            z_brow, br_usable = _zchan(bs_browdown_s, base_face, 0.06, float(T["effort_chan_min_range"]))
            z_brow_inner, _bi_usable = _zchan(bs_browinner_s, base_face, 0.06, float(T["effort_chan_min_range"]))
            z_jaw, jw_usable = _zchan(bs_jaw_s, base_face, 0.08, float(T["effort_chan_min_range"]))
            upper_usable = int(sum(bool(x) for x in (sq_usable, ch_usable, br_usable)))
            effort_info.update({
                "eye_channel_usable": bool(eye_usable),
                "upper_channels_usable": upper_usable,
                "usable_channels": [k for k, ok in (("eye_close", eye_usable), ("eye_squint", sq_usable), ("cheek", ch_usable), ("brow_down", br_usable), ("brow_inner", _bi_usable), ("jaw", jw_usable)) if ok],
            })
            if eye_usable and upper_usable >= int(T["effort_min_upper_usable"]) and z_eye_close is not None:
                z_parts = [z for z in (z_eye_close, z_eye_squint if sq_usable else None, z_cheek if ch_usable else None) if z is not None]
                stack = np.vstack(z_parts)
                fin = np.isfinite(stack)
                cnt = fin.sum(axis=0)
                with np.errstate(invalid="ignore", divide="ignore"):
                    z_eye_effort = np.where(cnt > 0, np.nansum(stack, axis=0) / np.maximum(1, cnt), np.nan)

                def _fmtz(v: float | None) -> str:
                    return "—" if v is None else f"{v:+.2f} z"

                for seg in hi_segments:
                    a, b = float(seg["start"]), float(seg["end"])
                    wm = hi_g & (tg >= a) & (tg <= b) & high_face
                    if int(wm.sum()) < max(4, int(0.20 * fps)):
                        continue
                    seg_s = float(wm.sum() / fps)
                    if seg_s < 0.20:
                        continue
                    zc_e = _safe_mean(z_eye_close, wm)
                    zc_sq = _safe_mean(z_eye_squint, wm) if z_eye_squint is not None else None
                    zc_ch = _safe_mean(z_cheek, wm) if z_cheek is not None else None
                    zc_br = _safe_mean(z_brow, wm) if z_brow is not None else None
                    zc_ji = _safe_mean(z_brow_inner, wm) if z_brow_inner is not None else None
                    zc_ja = _safe_mean(z_jaw, wm) if z_jaw is not None else None
                    zc_ey = _safe_mean(z_eye_effort, wm)
                    zc_e_v = zc_e if zc_e is not None else 0.0
                    zc_sq_v = zc_sq if zc_sq is not None else 0.0
                    zc_ch_v = zc_ch if zc_ch is not None else 0.0
                    zc_br_v = zc_br if zc_br is not None else 0.0
                    zc_ja_v = zc_ja if zc_ja is not None else 0.0
                    zc_ey_v = zc_ey if zc_ey is not None else 0.0
                    eye_channel_pos = bool(zc_e_v >= float(T["effort_eye_close_on"]) or (zc_sq_v >= float(T["effort_squint_on"]) and zc_ch_v >= float(T["effort_cheek_on"])))
                    effort_ok = bool(zc_ey_v >= float(T["effort_eye_z_on"]) and eye_channel_pos)
                    if effort_ok:
                        cls = "effort_present"
                        cls_cn = "眉眼—面颊有吃力参与"
                    elif zc_br_v >= float(T["effort_brow_only"]) and zc_ey_v < 0.25:
                        cls = "brow_only"
                        cls_cn = "只皱眉、眼周不协同"
                    elif max(zc_ey_v, zc_br_v, zc_ja_v) < float(T["effort_flat"]):
                        cls = "flat"
                        cls_cn = "平脸、无表情"
                    elif zc_ey_v < 0.25:
                        cls = "upper_flat"
                        cls_cn = "只有嘴/眉在动、眼周不参与"
                    else:
                        cls = "partial"
                        cls_cn = "眼周参与偏弱/不完整"
                    assessed_high_s += seg_s
                    suspicious = cls in ("brow_only", "flat", "upper_flat")
                    if suspicious:
                        susp_effort_s += seg_s
                    ev = {
                        "type": "high_note_effort_missing" if cls != "brow_only" else "high_note_brow_only",
                        "start": round(a, 2), "end": round(b, 2),
                        "time_range": [round(a, 2), round(b, 2)],
                        "title": f"高音区{cls_cn}",
                        "classification": cls,
                        "classification_label": cls_cn,
                        "z_eye_close": round(zc_e, 2) if zc_e is not None else None,
                        "z_eye_squint": round(zc_sq, 2) if zc_sq is not None else None,
                        "z_cheek": round(zc_ch, 2) if zc_ch is not None else None,
                        "z_brow_down": round(zc_br, 2) if zc_br is not None else None,
                        "z_brow_inner": round(zc_ji, 2) if zc_ji is not None else None,
                        "z_jaw": round(zc_ja, 2) if zc_ja is not None else None,
                        "z_eye_effort": round(zc_ey, 2) if zc_ey is not None else None,
                        "peak_midi": seg.get("peak_midi"),
                        "suspicious": bool(suspicious),
                        "severity": round(float(np.clip((0.32 + 0.22 * max(0.0, -zc_ey_v)) if suspicious else 0.22, 0.2, 0.58)), 3),
                        "strong": bool(cls in ("brow_only", "flat") and seg_s >= 0.5),
                        "detail": (
                            f"{a:.1f}–{b:.1f}s 高难/高音段（峰值 MIDI {seg.get('peak_midi', '—')}）面部吃力通道相对个人常规演唱基线："
                            f"闭眼/眼裂 {_fmtz(zc_e)}、挤眼 {_fmtz(zc_sq)}、面颊上提 {_fmtz(zc_ch)}、皱眉 {_fmtz(zc_br)}、下颌打开 {_fmtz(zc_ja)} → {cls_cn}。"
                            "真人吃力高音/高位头声常闭眼并带动眼周与面颊一起参与；平脸或只皱眉而眼周不协同，可能只是装样子，需回放核对。"
                        ),
                    }
                    effort_events.append(ev)
                    if effort_ok:
                        effort_natural = True
                    elif suspicious:
                        effort_suspicious = True
                if assessed_high_s >= 0.30:
                    susp_ratio_e = susp_effort_s / max(1e-6, assessed_high_s)
                    s3 = 50.0 + 30.0 * float(np.clip((susp_ratio_e - 0.45) / 0.55, -1.0, 1.0))
                    if assessed_high_s < float(T["effort_min_high_s"]):
                        s3 = min(s3, 55.0)
                    comp3 = float(np.clip(s3, 0.0, 80.0))
                    n_events = len(effort_events)
                    n_ok = sum(1 for e in effort_events if e.get("classification") == "effort_present")
                    comp3_detail = (
                        f"可评估高难段 {assessed_high_s:.1f} s / {n_events} 段，可疑表情 {susp_effort_s:.1f} s（{susp_ratio_e * 100:.0f}%），"
                        f"其中眉眼—面颊有参与 {n_ok} 段；" + ("多为平脸/只皱眉/眼周不协同" if susp_ratio_e >= 0.45 else "部分段有参与")
                    )
                else:
                    effort_info["reason"] = "高难段可评估人脸/表情帧不足"
            else:
                effort_info["reason"] = (
                    f"眉眼多通道不可评估（eye通道 {'可用' if eye_usable else '不可用'}，"
                    f"挤眼/面颊/皱眉可用 {upper_usable}/{int(T['effort_min_upper_usable'])}）：可能是美颜磨皮/侧脸/关键点限制，"
                    "不把“没检出表情”当作假唱证据"
                )
        else:
            effort_info["reason"] = "缺少常规演唱基线（≥1.0 s）或高难段人脸/表情帧（≥0.8 s）"

        # ---------- 融合 ----------
        parts: list[tuple[float, float, str]] = [(comp1, float(T["weight_motion_breath"]), "motion_breath_stability")]
        if comp2 is not None:
            parts.append((comp2, float(T["weight_demand_motion"]), "high_demand_non_retraction"))
        if comp3 is not None:
            parts.append((comp3, float(T["weight_high_effort"]), "high_note_facial_effort"))
        sw = sum(w for _, w, _ in parts)
        score_raw = sum(v * w for v, w, _ in parts) / max(1e-9, sw)
        conf = 1.0 if str(audio_source).lower().startswith("vocal") else float(T["mix_conf"])
        score = float(np.clip(50.0 + (score_raw - 50.0) * conf, 0.0, 100.0))

        # 事件汇总 & 排序
        events: list[dict[str, Any]] = []
        events.extend(motion_events)
        events.extend(demand_events)
        events.extend(effort_events)
        for ev in events:
            ev.setdefault("severity", 0.3)
        events_sorted = sorted(events, key=lambda e: (-float(e.get("strong", False)), -float(e.get("severity", 0)), float(e.get("start", 0.0))))

        strong_ev = any(bool(e.get("strong")) for e in events_sorted)
        comp2_strong = bool(comp2 is not None and comp2 >= 64.0)
        comp3_strong = bool(comp3 is not None and comp3 >= 68.0)
        strong_ok = bool(
            score >= float(T["strong_score"])
            and (
                susp_s >= float(T["strong_min_susp_s"])
                or (comp1 >= 68.0 and (comp2_strong or comp3_strong))
                or (strong_ev and score >= float(T["strong_score"]) + 2.0)
            )
        )
        weak_ok = bool(
            score >= float(T["weak_score"])
            and (
                susp_s >= float(T["weak_min_susp_s"])
                or bool(comp2 is not None and comp2 >= 62.0)
                or bool(comp3 is not None and comp3 >= 62.0)
                or strong_ev
            )
        )
        if strong_ok:
            verdict, label, tone = "suspicious", "疑似动作—气息脱节 / 表演式用力（旁证）", "ai"
        elif weak_ok:
            verdict, label, tone = "weak", "动作—气息/高音表情弱疑点（旁证）", "warn"
        elif score <= float(T["natural_score"]):
            verdict, label, tone = "natural", "动作收敛、气息支撑一致（旁证）", "real"
        else:
            verdict, label, tone = "normal", "未见明显动作—气息脱节", "neutral"
            score = min(score, 54.5)

        def _fmt(v: float | None, d: int = 0, suffix: str = "") -> str:
            return "—" if v is None else f"{v:.{d}f}{suffix}"

        components: list[dict[str, Any]] = [
            {
                "key": "motion_breath_stability",
                "label": "大幅动作 × 气息/音高异常稳定",
                "score": round(comp1, 1),
                "weight": round(float(T["weight_motion_breath"]) / sw, 3),
                "detail": (
                    f"有效分析窗 {valid_n} 个，满足「大幅动作+气息超稳」{len(susp_wins)} 个（{susp_ratio * 100:.0f}%），"
                    f"累计 {susp_s:.1f} s；峰值运动 {max([float(w.get('motion', 0)) for w in valid_wins] or [0]) * 100:.0f}/100、"
                    f"峰值稳定度 {max([float(w.get('stability', 0)) for w in valid_wins] or [0]) * 100:.0f}/100"
                ),
            }
        ]
        if comp2 is not None:
            components.append({
                "key": "high_demand_non_retraction",
                "label": "高难段动作不收敛",
                "score": round(comp2, 1),
                "weight": round(float(T["weight_demand_motion"]) / sw, 3),
                "detail": comp2_detail,
            })
        if comp3 is not None:
            components.append({
                "key": "high_note_facial_effort",
                "label": "高音区眉眼—面颊协同",
                "score": round(comp3, 1),
                "weight": round(float(T["weight_high_effort"]) / sw, 3),
                "detail": comp3_detail,
            })

        # ---------- 指标卡 ----------
        max_motion = max([float(w.get("motion", 0.0)) for w in valid_wins] or [0.0])
        peak_motion_win = max(valid_wins, key=lambda w: float(w.get("motion", 0.0)))
        max_stab_high_motion = max([float(w.get("stability", 0.0)) for w in susp_wins] or [0.0])
        cards = [
            {"label": "大幅动作—超稳窗口", "value": f"{len(susp_wins)}/{valid_n} 窗（{susp_ratio * 100:.0f}%）· {susp_s:.1f} s",
             "hint": f"2.4 s 窗：动作强度 ≥{T['motion_on'] * 100:.0f} 且气息稳定度 ≥{T['stab_on'] * 100:.0f}；峰值动作 {max_motion * 100:.0f}/100"},
            {"label": "动作峰值时的稳定度", "value": f"{float(peak_motion_win.get('stability', 0.0)) * 100:.0f}/100",
             "hint": f"该窗音高慢漂移 SD {float(peak_motion_win.get('pitch_drift_st', 0)):.3f} 半音、响度慢漂移 SD {float(peak_motion_win.get('db_drift_db', 0)):.3f} dB；越高越像声音不受动作影响"},
        ]
        if comp2 is not None and motion_hi is not None and motion_base is not None:
            cards.append({
                "label": "高难段动作收敛",
                "value": ("不收敛/反增" if comp2_suspicious else ("明显收敛" if comp2_natural else "变化不明显"))
                         + f"（高难 {motion_hi * 100:.0f} vs 常规 {motion_base * 100:.0f}）",
                "hint": "高难/高音段由本曲相对音高（≥P70 且高于中位 ≥2 半音）自动估计；看不到全身，只是头动代理",
            })
        if comp3 is not None:
            n_brow = sum(1 for e in effort_events if e.get("classification") == "brow_only")
            n_flat = sum(1 for e in effort_events if e.get("classification") == "flat")
            n_up = sum(1 for e in effort_events if e.get("classification") == "upper_flat")
            n_ok_e = sum(1 for e in effort_events if e.get("classification") == "effort_present")
            cards.append({
                "label": "高音区眉眼参与",
                "value": f"有吃力参与 {n_ok_e} 段 · 平脸 {n_flat} · 只皱眉 {n_brow} · 眼周不参与 {n_up}",
                "hint": "相对个人常规演唱基线：闭眼/眼裂、挤眼、面颊、皱眉、下颌的 z 变化；478 点看不到眼球微动",
            })
        cards.append({"label": "综合旁证", "value": f"指数 {score:.0f}/100 · {label}",
                      "hint": "仅作可解释旁证，不改 AV 五分量、声画置信度与综合 AI 概率；请回放切片人工核对"})

        # ---------- 解释 ----------
        for_ai: list[dict[str, Any]] = []
        for_real: list[dict[str, Any]] = []
        for ev in events_sorted:
            if ev.get("type", "").startswith("motion_breath") and verdict in ("suspicious", "weak"):
                for_ai.append({
                    "key": "motion_breath_mismatch",
                    "title": "大幅动作下气息/音高异常平稳",
                    "detail": ev["detail"],
                    "strength": round(float(np.clip(0.35 + 0.45 * float(ev.get("severity", 0.3)) / 0.8, 0.3, 0.86)), 3),
                    "time_ranges": [ev["time_range"]],
                })
            elif ev.get("type") == "high_demand_motion_nonretraction" and comp2_suspicious and verdict in ("suspicious", "weak"):
                for_ai.append({
                    "key": "high_demand_motion_nonretraction",
                    "title": "高难段动作不收敛甚至更大",
                    "detail": ev["detail"],
                    "strength": round(float(np.clip(float(ev.get("severity", 0.3)) + 0.25, 0.3, 0.65)), 3),
                    "time_ranges": [ev["time_range"]],
                })
            elif ev.get("type", "").startswith("high_note_") and verdict in ("suspicious", "weak"):
                for_ai.append({
                    "key": "high_note_facial_effort_missing",
                    "title": ev.get("title", "高音区眉眼缺协同"),
                    "detail": ev["detail"],
                    "strength": round(float(np.clip(0.28 + 0.4 * float(ev.get("severity", 0.3)), 0.25, 0.58)), 3),
                    "time_ranges": [ev["time_range"]],
                })
        if for_ai:
            for_ai.sort(key=lambda x: -float(x.get("strength", 0)))
            for_ai = for_ai[:8]
        if comp2_natural and motion_hi is not None and motion_base is not None:
            for_real.append({
                "key": "high_demand_motion_retraction",
                "title": "高难段动作收敛，给气息让路",
                "detail": f"高难/高音段头部动作 {motion_hi * 100:.0f}/100，低于/接近常规段 {motion_base * 100:.0f}/100，符合真人把动作收住以稳住气息的常态。",
                "strength": 0.35,
                "time_ranges": [],
            })
        if effort_natural and comp3 is not None and comp3 <= 48.0:
            ok_ev = [e for e in effort_events if e.get("classification") == "effort_present"]
            for_real.append({
                "key": "high_note_facial_effort_present",
                "title": "高音区眉眼—面颊多通道有吃力参与",
                "detail": f"可评估高难段中 {len(ok_ev)}/{len(effort_events)} 段出现闭眼/挤眼/面颊上提等协同变化（指数 {comp3:.0f}/100），符合真人吃力高音的常见面部状态；这不等于证明整段真唱。",
                "strength": 0.35,
                "time_ranges": [e["time_range"] for e in ok_ev[:3]],
            })

        headline = (
            f"{len(susp_wins)}/{valid_n} 个分析窗出现『大幅动作但气息/音高异常平稳』（累计 {susp_s:.1f} s）"
            + (f"；高难段动作 {'不收敛/反增' if comp2_suspicious else ('明显收敛' if comp2_natural else '变化不明显')}" if comp2 is not None else "；高难段动作未评估")
            + (f"；高音区 {'多段平脸/只皱眉/眼周不协同' if effort_suspicious else ('眉眼—面颊多有参与' if effort_natural else '表情未评估')}" if comp3 is not None else "；高音表情未评估")
            + f"。旁证指数 {score:.0f}/100（{label}）。"
        )
        summary = (
            f"有效演唱 {act_s:.1f} s、人脸覆盖 {face_cov * 100:.0f}%；"
            f"动作强度峰值 {max_motion * 100:.0f}/100，大幅动作下气息稳定度峰值 {max_stab_high_motion * 100:.0f}/100；"
            f"满足可疑窗口 {len(susp_wins)}/{valid_n} 个、累计 {susp_s:.1f} s。"
            + (f"高难段（{high_info.get('segment_count', 0)} 段 / {high_info.get('total_s', 0):.1f} s）动作 {motion_hi * 100:.0f} vs 常规 {motion_base * 100:.0f}；" if comp2 is not None and motion_hi is not None and motion_base is not None else "")
            + (f"可评估高难段眉眼表情 {assessed_high_s:.1f} s，可疑 {susp_effort_s:.1f} s；" if comp3 is not None else "")
            + f"综合旁证指数 {score:.0f}/100（{label}）。只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率；"
            "头动只是上半身/镜头动作代理，表情看不到眼球微动，任何疑点都必须回放原始切片人工核对。"
        )
        metrics: dict[str, Any] = {
            "valid_window_count": valid_n,
            "suspicious_window_count": len(susp_wins),
            "suspicious_window_ratio": round(susp_ratio, 3),
            "suspicious_seconds": susp_s,
            "motion_peak": round(max_motion, 3),
            "motion_peak_time": [round(float(peak_motion_win.get("start", 0.0)), 2), round(float(peak_motion_win.get("end", 0.0)), 2)],
            "motion_peak_stability": round(float(peak_motion_win.get("stability", 0.0)), 3),
            "motion_peak_speed_p75": peak_motion_win.get("speed_p75"),
            "motion_peak_sway_p90": peak_motion_win.get("sway_p90"),
            "motion_peak_tilt_range": peak_motion_win.get("tilt_range"),
            "vocal_stability_peak_during_motion": round(max_stab_high_motion, 3),
            "face_coverage": round(face_cov, 3),
            "active_seconds": round(act_s, 2),
            "analysis_seconds": round(float(duration_s), 1),
            "audio_source": audio_source,
            "high_zone": high_info,
            "high_motion": round(motion_hi, 3) if motion_hi is not None else None,
            "baseline_motion": round(motion_base, 3) if motion_base is not None else None,
            "high_motion_delta": round(demand_delta, 3) if demand_delta is not None else None,
            "high_motion_windows": len(demand_wins),
            "baseline_motion_windows": len(base_wins),
            "high_effort_info": effort_info,
            "high_effort_assessed_seconds": round(assessed_high_s, 2),
            "high_effort_suspicious_seconds": round(susp_effort_s, 2),
            "high_effort_events": len(effort_events),
            "high_effort_present_events": sum(1 for e in effort_events if e.get("classification") == "effort_present"),
            "high_effort_flat_events": sum(1 for e in effort_events if e.get("classification") == "flat"),
            "high_effort_brow_only_events": sum(1 for e in effort_events if e.get("classification") == "brow_only"),
            "events_total": len(events_sorted),
        }
        return {
            "version": STAGE_EFFORT_VERSION,
            "available": True,
            "applicable": True,
            "verdict": verdict,
            "label": label,
            "tone": tone,
            "headline": headline,
            "summary": summary,
            "score": round(score, 1),
            "score_raw": round(score_raw, 1),
            "confidence_factor": conf,
            "components": components,
            "events": events_sorted[:24],
            "suspicious_events": [e for e in events_sorted if not str(e.get("type", "")).endswith("effort_present")][:16],
            "metrics": metrics,
            "metrics_cards": cards,
            "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": list(_DEFAULT_CAVEATS)},
            "elapsed_seconds": round(time.time() - t0, 2),
        }
    except Exception as exc:  # pragma: no cover - 防御式兜底，避免旁证异常拖垮声画主链
        log.warning("stage_effort analysis failed: %s", exc, exc_info=True)
        return stage_effort_unavailable(f"舞台动作—气息稳定性与高音表情分析异常：{exc}", time.time() - t0)