"""齿音/唇音/舌音口型体态—辅音声学失配（视频旁证，不改综合概率）。

回应的现象：视频画面里出现了某一类辅音应有的发声体态/口型，但同一时刻的音频里
没有出现这一类辅音应有的声学痕迹。典型场景是口型在「演」咬字（闭唇、展唇露齿、
中性唇短暂收窄），音轨却是一段平滑持续的元音。

本模块只看**可见口型代理**，并把「有没有对应辅音声学标记」分开测量：

1) 唇音体态（如 b/p/m/f）：画面出现短时闭唇 / 唇齿接近（内唇间距 `gap` 降到闭合阈值
   以下），前后 0.28 s 内都有明显张口；预期音频有短暂能量凹陷、爆破起音、/f/ 摩擦
   噪声等标记。
2) 齿音体态（如 z/c/s/zh/ch/sh）：画面出现短时「展唇 + 窄口」，像素可见时还要求
   内唇区域偏亮（露齿/舌体组织）而非大片暗腔；前后都有明显张口；预期音频有
   3–8 kHz 高频擦音能量跳升，或非浊音噪声 + 谱平坦度/谱质心抬升。
3) 舌音可见口型代理（如 d/t/n/l/r 等）：MediaPipe 478 点**没有舌头关键点**，
   本模块不能识别翘舌/平舌、舌尖位置或真正舌位；只能把「嘴唇中性（不展不圆）、
   短时收窄后又回弹」当作可见口型代理；预期音频有短暂能量凹陷/起音/擦音等
   辅音声学标记。

声学标记不区分具体音素、不做语音识别或音素对齐，只回答一个保守问题：在这个短时
口型事件附近，音频里是否出现了「这里可能正在发一个辅音」的通用声学迹象。若前后
都在持续大声演唱、口型却出现明显辅音动作而同期音频完全没有这些迹象，则记为一条
「体态—声学失配」旁证事件，并给出可回放切片的 `time_range`。

设计边界：
- 只在持续演唱（事件前后各约 0.3 s 均有浊音且高于底噪）中的短时收窄/闭唇动作上评估，
  句尾闭口、换气/停顿不参与。
- 候选口型事件 = 绝对窄口（接近闭合）∪ 相对本人局部张口基线（±0.42 s，排除 ±0.075 s）
  的短时明显收窄（≤0.74×基线且下降 ≥0.022）；后者用于捕获没有闭到绝对阈值、但相对
  周围张口仍明显收窄的辅音动作，同时要求局部基线本身 ≥0.055、事件前后有张口回弹。
- 展唇读数在事件帧 ±1 帧内取峰值（嘴角后拉可能略早于/晚于最窄帧），再结合像素组织
  线索判齿音体态；圆唇排除用 pucker 值与本人中位数取较高阈值，展唇极强（z≥1.20 且相对
  上下文唇宽变化 ≥0.060）时可越过圆唇排除。
- 15 fps 抽帧、美颜磨皮、手持麦遮挡、侧脸、低分辨率会让口型事件漏检或变形；
  Demucs 人声分离、降噪、去齿音（de-esser）、压缩、混响会削弱或伪造辅音声学标记。
- 展唇露齿也可能是 /i/ 等元音或微笑，闭口也可能是抿唇；已用「短时收窄—回弹 +
  两侧张口 + 两侧持续有声」约束降低误报，但无法彻底排除刻意对口型表演或无声默唱。
- 只作旁证，不进入 AV 五分量、声画置信度与综合 AI 概率，不能单独定性。
"""
from __future__ import annotations

import logging
import math
import time
from typing import Any

import numpy as np

log = logging.getLogger("voicetrace.consonant_posture")

CONSONANT_POSTURE_VERSION = 1

# 公开阈值（供文档/测试/校准引用）；任何改动必须同步 tests/test_consonant_posture.py 与文档。
CONSONANT_POSTURE_THRESHOLDS: dict[str, float] = {
    # 分量权重（可用分量自动重新归一）
    "labial_weight": 0.40,
    "dental_weight": 0.35,
    "lingual_weight": 0.25,
    # 事件检测
    "gap_close_max": 0.045,
    "gap_close_min": 0.022,
    "gap_close_med_ratio": 0.35,
    "gap_narrow_min": 0.042,
    "gap_narrow_max": 0.082,
    "gap_narrow_med_ratio": 0.55,
    "lipw_spread_peak_pad_frames": 1,
    "lipw_spread_override_z": 1.20,
    "lipw_spread_override_delta": 0.060,
    # 相对收窄（口型没有闭到绝对窄阈值，但相对本人局部张口基线明显收窄）
    "rel_gap_window_s": 0.42,
    "rel_gap_exclude_s": 0.075,
    "rel_gap_baseline_min": 0.055,
    "rel_gap_ratio_max": 0.74,
    "rel_gap_drop_min": 0.022,
    "narrow_bridge_frames": 1,
    "event_max_duration_s": 0.44,
    "context_window_s": 0.28,
    "context_open_margin": 0.012,
    "min_gap_drop_abs": 0.018,
    "min_gap_drop_rel": 0.22,
    "lipw_scale_floor": 0.05,
    "spread_z_min": 0.65,
    "spread_lipw_delta_min": 0.035,
    "spread_z_geom_only_min": 0.85,
    "teeth_tissue_min": 0.30,
    "teeth_cavity_max": 0.35,
    "pucker_abs_hi": 0.45,
    "pucker_rel_margin": 0.18,
    # 音频上下文（判断是否为持续演唱中的短时口型动作）
    "sing_context_s": 0.32,
    "sing_voiced_frac_min": 0.45,
    "active_above_noise_db": 8.0,
    "active_floor_db": -42.0,
    # 音频辅音声学标记阈值
    "marker_window_pre_s": 0.03,
    "marker_window_post_s": 0.06,
    "marker_baseline_s": 0.55,
    "dip_db_min": 3.0,
    "dip_db_med_min": 2.0,
    "dip_unvoiced_min": 0.15,
    "burst_z_min": 2.6,
    "burst_cent_ratio_min": 1.12,
    "burst_hf_jump_min": 0.05,
    "hf_ratio_abs_min": 0.22,
    "hf_jump_abs_min": 0.10,
    "hf_ratio_rel_min": 1.8,
    "noise_unvoiced_min": 0.18,
    "noise_flat_jump_min": 0.025,
    "noise_cent_ratio_min": 1.18,
    "noise_hf_jump_min": 0.06,
    # 计分/档位
    "min_total_assessable": 4,
    "min_cat_assessable": 2,
    "conf_n": 6.0,
    "rate_neutral": 0.35,
    "rate_span": 0.55,
    "single_modality_shrink": 0.85,
    "strong_score": 64.0,
    "strong_mismatch_count": 5,
    "strong_rate": 0.55,
    "strong_seconds": 0.50,
    "weak_score": 56.0,
    "weak_count": 3,
    "weak_seconds": 0.30,
    "natural_score": 42.0,
    "natural_rate": 0.25,
    "gate_cap_normal": 55.0,
    "gate_cap_weak": 63.5,
}

T = CONSONANT_POSTURE_THRESHOLDS

_CATEGORIES = (
    # key, 中文名, 默认权重, 可见体态名称, 预期声学
    ("labial", "唇音", T["labial_weight"], "闭唇 / 唇齿接近",
     "短暂能量凹陷、爆破起音或摩擦噪声"),
    ("dental", "齿音", T["dental_weight"], "展唇窄口（可见露齿/组织）",
     "3–8 kHz 高频擦音能量跳升，或非浊音噪声 + 谱平坦度/谱质心抬升"),
    ("lingual", "舌音可见口型代理", T["lingual_weight"], "中性唇短暂收窄",
     "短暂能量凹陷、爆破起音或擦音噪声"),
)
_CAT_LABEL = {c[0]: c[1] for c in _CATEGORIES}
_CAT_CUE = {c[0]: c[3] for c in _CATEGORIES}
_CAT_EXPECT = {c[0]: c[4] for c in _CATEGORIES}


def _default_caveat() -> str:
    return (
        "齿音/唇音/舌音口型—声学失配只使用 MediaPipe 478 点可见口型几何（内唇间距、唇宽、下颌/唇形）"
        "与内唇前侧像素组织线索，并结合通用辅音声学标记（能量凹陷/起音/高频擦音/非浊音噪声）；"
        "MediaPipe 478 点没有舌头关键点，不能识别翘舌/平舌或看见舌尖，「舌音」只是中性唇短暂收窄的可见口型代理，"
        "不是唇语或语音识别；15 fps 抽帧、遮挡、侧脸、美颜滤镜、Demucs 分离、降噪/去齿音与混响都可能造成漏检或误判；"
        "只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率，必须回放对应切片核对。"
    )


def consonant_posture_unavailable(reason: str, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "not_applicable",
        "label": "证据不足",
        "tone": "neutral",
        "headline": "辅音口型—声学失配证据不足",
        "summary": reason,
        "score": None,
        "components": [],
        "events": [],
        "metrics": {},
        "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": [_default_caveat()]},
        "elapsed_seconds": round(float(elapsed), 2),
    }


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def _finite(x: Any) -> np.ndarray:
    a = np.asarray(x, dtype=float)
    return np.isfinite(a)


def _med(x: np.ndarray, default: float = float("nan")) -> float:
    a = np.asarray(x, dtype=float)
    a = a[np.isfinite(a)]
    return float(np.median(a)) if a.size else float(default)


def _mean(x: np.ndarray, default: float = float("nan")) -> float:
    a = np.asarray(x, dtype=float)
    a = a[np.isfinite(a)]
    return float(np.mean(a)) if a.size else float(default)


def _robust_scale(x: np.ndarray, floor: float) -> float:
    a = np.asarray(x, dtype=float)
    a = a[np.isfinite(a)]
    if a.size < 3:
        return float(floor)
    med = float(np.median(a))
    mad = 1.4826 * float(np.median(np.abs(a - med)))
    return float(max(mad, floor))


def _num(v: Any, nd: int = 3) -> float | None:
    try:
        f = float(v)
    except Exception:  # noqa: BLE001
        return None
    if not math.isfinite(f):
        return None
    return round(f, nd)


def _runs(mask: np.ndarray, bridge: int = 0) -> list[tuple[int, int]]:
    """布尔序列 → 连续区间 [a,b)；bridge 可把 ≤bridge 帧的短暂空隙并入同一段。"""
    m = np.asarray(mask, dtype=bool)
    n = len(m)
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
    return out


def _local_gap_baseline(g: np.ndarray, fps: float) -> np.ndarray:
    """每帧的局部张口基线：±window 内、排除当前帧附近 ±exclude 后的中位内唇间距。"""
    n = len(g)
    win = max(3, int(round(float(T["rel_gap_window_s"]) * fps)))
    ex = max(1, int(round(float(T["rel_gap_exclude_s"]) * fps)))
    base = np.full(n, np.nan)
    for i in range(n):
        if not math.isfinite(g[i]):
            continue
        lo = max(0, i - win)
        hi = min(n, i + win + 1)
        left = g[lo:max(lo, i - ex)]
        right = g[min(hi, i + ex + 1):hi]
        vals = np.concatenate([left, right])
        vals = vals[np.isfinite(vals)]
        if vals.size >= 4:
            base[i] = float(np.median(vals))
    return base


def _slice_vals(x: np.ndarray, a: int, b: int) -> np.ndarray:
    arr = np.asarray(x[a:b], dtype=float)
    return arr[np.isfinite(arr)]


# --------------------------------------------------------------------------- #
# 辅音声学标记检测（100 Hz 原始帧）
# --------------------------------------------------------------------------- #
def _audio_markers(
    t0: float,
    t1: float,
    raw_t: np.ndarray,
    raw_db: np.ndarray,
    raw_voiced: np.ndarray,
    raw_flat: np.ndarray,
    raw_cent: np.ndarray,
    raw_onset: np.ndarray,
    raw_hf: np.ndarray,
    active_thr: float,
) -> dict[str, Any] | None:
    """计算一次口型事件附近的通用辅音声学标记。返回 None 表示音频基线不可评估。"""
    rt = raw_t
    ev_a = t0 - T["marker_window_pre_s"]
    ev_b = t1 + T["marker_window_post_s"]
    base_a = t0 - T["marker_baseline_s"]
    base_b = t1 + T["marker_baseline_s"]
    m_ev = (rt >= ev_a) & (rt <= ev_b)
    m_base = (rt >= base_a) & (rt <= base_b) & ~((rt >= ev_a - 0.01) & (rt <= ev_b + 0.01))
    if int(m_ev.sum()) < 4 or int(m_base.sum()) < 8:
        return None
    db_base = _med(raw_db[m_base])
    if not math.isfinite(db_base) or db_base < active_thr:
        return None
    db_ev = raw_db[m_ev]
    db_ev_ok = db_ev[np.isfinite(db_ev)]
    if db_ev_ok.size < 3:
        return None
    db_ev_med = float(np.median(db_ev_ok))
    db_min = float(np.min(db_ev_ok))
    dip_db = max(0.0, db_base - db_min)
    undetermined_dip = db_base - db_ev_med

    voiced_frac = float(np.mean(raw_voiced[m_ev].astype(float)))
    unvoiced_frac = float(max(0.0, 1.0 - voiced_frac))

    hf_base = _med(raw_hf[m_base], 0.0)
    hf_ev = raw_hf[m_ev]
    hf_max = float(np.nanmax(hf_ev)) if np.isfinite(hf_ev).any() else 0.0
    hf_jump = hf_max - hf_base

    flat_base = _med(raw_flat[m_base], 0.0)
    flat_max = float(np.nanmax(raw_flat[m_ev])) if np.isfinite(raw_flat[m_ev]).any() else 0.0
    flat_jump = flat_max - flat_base

    cent_base = _med(raw_cent[m_base], 1000.0)
    cent_max = float(np.nanmax(raw_cent[m_ev])) if np.isfinite(raw_cent[m_ev]).any() else cent_base
    cent_ratio = cent_max / max(100.0, cent_base)

    onset_base = _med(raw_onset[m_base], 0.0)
    onset_mad = _robust_scale(raw_onset[m_base], 0.25)
    onset_ev = raw_onset[m_ev]
    onset_peak = float(np.nanmax(onset_ev)) if np.isfinite(onset_ev).any() else onset_base
    onset_peak_z = (onset_peak - onset_base) / max(onset_mad, 1e-6)

    dip_flag = bool(
        dip_db >= T["dip_db_min"]
        or (undetermined_dip >= T["dip_db_med_min"] and unvoiced_frac >= T["dip_unvoiced_min"])
    )
    burst_flag = bool(
        onset_peak_z >= T["burst_z_min"]
        and (dip_db >= 0.8 or cent_ratio >= T["burst_cent_ratio_min"] or hf_jump >= T["burst_hf_jump_min"])
    )
    hf_flag = bool(
        hf_max >= T["hf_ratio_abs_min"]
        or (
            hf_jump >= T["hf_jump_abs_min"]
            and hf_max >= 0.12
            and hf_max >= max(0.12, hf_base * T["hf_ratio_rel_min"])
        )
    )
    noise_flag = bool(
        unvoiced_frac >= T["noise_unvoiced_min"]
        and (
            flat_jump >= T["noise_flat_jump_min"]
            or cent_ratio >= T["noise_cent_ratio_min"]
            or hf_jump >= T["noise_hf_jump_min"]
        )
    )
    fric_flag = bool(hf_flag or noise_flag)
    return {
        "dip_flag": dip_flag,
        "burst_flag": burst_flag,
        "hf_flag": hf_flag,
        "noise_flag": noise_flag,
        "fric_flag": fric_flag,
        "base_db": db_base,
        "event_median_db": db_ev_med,
        "dip_db": dip_db,
        "voiced_frac": voiced_frac,
        "unvoiced_frac": unvoiced_frac,
        "hf_base": hf_base,
        "hf_max": hf_max,
        "hf_jump": hf_jump,
        "flat_jump": flat_jump,
        "cent_ratio": cent_ratio,
        "onset_peak_z": onset_peak_z,
    }


def _marker_labels(cat: str, m: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    if cat == "dental":
        # 齿音只认擦音/非浊音噪声，或带高频/质心变化的爆破（塞擦音）
        if m["burst_flag"] and (m["hf_jump"] >= 0.04 or m["cent_ratio"] >= 1.10):
            labels.append(f"起音/爆破峰值 z={m['onset_peak_z']:.2f}")
        if m["hf_flag"]:
            labels.append(f"高频擦音占比 {m['hf_max'] * 100:.1f}%")
        if m["noise_flag"]:
            labels.append(f"非浊音噪声 {m['unvoiced_frac'] * 100:.0f}%")
        return labels
    if m["dip_flag"]:
        labels.append(f"能量凹陷 {m['dip_db']:.1f} dB")
    if m["burst_flag"]:
        labels.append(f"起音峰值 z={m['onset_peak_z']:.2f}")
    if m["hf_flag"]:
        labels.append(f"高频擦音占比 {m['hf_max'] * 100:.1f}%")
    if m["noise_flag"]:
        labels.append(f"非浊音噪声 {m['unvoiced_frac'] * 100:.0f}%")
    return labels


def _acoustic_present(cat: str, m: dict[str, Any]) -> bool:
    if cat == "dental":
        return bool(
            m["fric_flag"]
            or (m["burst_flag"] and (m["hf_jump"] >= 0.04 or m["cent_ratio"] >= 1.10))
        )
    return bool(m["dip_flag"] or m["burst_flag"] or m["fric_flag"])


# --------------------------------------------------------------------------- #
# 主入口
# --------------------------------------------------------------------------- #
def analyze_consonant_posture(
    t_grid: np.ndarray,
    fps: float,
    gap: np.ndarray,
    lipw: np.ndarray,
    jawopen: np.ndarray,
    bs_pucker: np.ndarray | None,
    tissue_ratio: np.ndarray,
    cavity_ratio: np.ndarray,
    raw_t: np.ndarray,
    raw_db: np.ndarray,
    raw_voiced: np.ndarray,
    raw_flat: np.ndarray,
    raw_cent: np.ndarray,
    raw_onset: np.ndarray,
    raw_hf_ratio: np.ndarray,
    noise_floor_db: float = -60.0,
    audio_source: str = "vocals",
) -> dict[str, Any]:
    """检测「可见辅音类口型动作—同期音频缺少辅音声学标记」的失配事件。

    所有数组按时间对齐；口型数组在 15 fps 网格上，音频原始数组在 100 Hz 上。
    """
    t0_wall = time.time()
    t = np.asarray(t_grid, dtype=float).reshape(-1)
    fps = float(fps or 0.0)
    n = len(t)
    if n < 20 or fps <= 0:
        return consonant_posture_unavailable("视频过短，无法分析辅音口型—声学失配。", time.time() - t0_wall)

    g = np.asarray(gap, dtype=float).reshape(-1)
    lp = np.asarray(lipw, dtype=float).reshape(-1)
    if g.size < n or lp.size < n:
        return consonant_posture_unavailable("口型时间序列长度不足，无法分析辅音口型—声学失配。", time.time() - t0_wall)
    g = g[:n]
    lp = lp[:n]
    jaw = np.asarray(jawopen, dtype=float).reshape(-1)[:n] if jawopen is not None else np.full(n, np.nan)
    if jaw.size < n:
        jaw = np.pad(jaw, (0, n - jaw.size), constant_values=np.nan)
    if bs_pucker is None:
        pucker = np.full(n, np.nan)
    else:
        pucker = np.asarray(bs_pucker, dtype=float).reshape(-1)[:n]
        if pucker.size < n:
            pucker = np.pad(pucker, (0, n - pucker.size), constant_values=np.nan)
    tissue = np.asarray(tissue_ratio, dtype=float).reshape(-1)[:n] if tissue_ratio is not None else np.full(n, np.nan)
    cavity = np.asarray(cavity_ratio, dtype=float).reshape(-1)[:n] if cavity_ratio is not None else np.full(n, np.nan)
    if tissue.size < n:
        tissue = np.pad(tissue, (0, n - tissue.size), constant_values=np.nan)
    if cavity.size < n:
        cavity = np.pad(cavity, (0, n - cavity.size), constant_values=np.nan)

    gf = g[np.isfinite(g)]
    lf = lp[np.isfinite(lp)]
    if gf.size < 12 or lf.size < 12:
        return consonant_posture_unavailable(
            "有效人脸/口型关键帧不足，无法评估辅音口型—声学失配。", time.time() - t0_wall
        )

    # 原始音频数组对齐与有效性
    rt = np.asarray(raw_t, dtype=float).reshape(-1)
    n_raw = min(
        rt.size,
        np.asarray(raw_db).reshape(-1).size,
        np.asarray(raw_voiced).reshape(-1).size,
        np.asarray(raw_flat).reshape(-1).size,
        np.asarray(raw_cent).reshape(-1).size,
        np.asarray(raw_onset).reshape(-1).size,
        np.asarray(raw_hf_ratio).reshape(-1).size,
    )
    if n_raw < 20:
        return consonant_posture_unavailable("原始音频特征不足，无法评估辅音声学标记。", time.time() - t0_wall)
    rt = rt[:n_raw]
    rdb = np.asarray(raw_db, dtype=float).reshape(-1)[:n_raw]
    rv = np.asarray(raw_voiced).reshape(-1)[:n_raw].astype(bool)
    rflat = np.asarray(raw_flat, dtype=float).reshape(-1)[:n_raw]
    rcent = np.asarray(raw_cent, dtype=float).reshape(-1)[:n_raw]
    ronset = np.asarray(raw_onset, dtype=float).reshape(-1)[:n_raw]
    rhf = np.asarray(raw_hf_ratio, dtype=float).reshape(-1)[:n_raw]
    if not np.isfinite(rdb).any():
        return consonant_posture_unavailable("原始音频响度无有效值，无法评估辅音声学标记。", time.time() - t0_wall)

    noise_floor_db = float(noise_floor_db) if math.isfinite(float(noise_floor_db)) else -60.0
    active_thr = float(max(noise_floor_db + T["active_above_noise_db"], T["active_floor_db"]))

    g_med = float(np.median(gf))
    close_thr = float(min(T["gap_close_max"], max(T["gap_close_min"], T["gap_close_med_ratio"] * g_med)))
    narrow_thr = float(min(T["gap_narrow_max"], max(T["gap_narrow_min"], T["gap_narrow_med_ratio"] * g_med)))
    narrow_thr = float(max(narrow_thr, close_thr + 0.012))

    lp_med = float(np.median(lf))
    lp_scale = _robust_scale(lp, T["lipw_scale_floor"])
    spread_z = (lp - lp_med) / lp_scale
    pucker_ok = np.isfinite(pucker).sum() >= 8
    pucker_med = _med(pucker, 0.0) if pucker_ok else 0.0
    pucker_hi_thr = float(max(T["pucker_abs_hi"], pucker_med + T["pucker_rel_margin"]))
    pucker_hi = (pucker >= pucker_hi_thr) if pucker_ok else np.zeros(n, dtype=bool)

    pix_valid = np.isfinite(tissue) & np.isfinite(cavity)
    pix_avail_frac = float(pix_valid.mean())
    pixel_available = bool(pix_avail_frac >= 0.12)

    ctx_fr = max(2, int(round(float(T["context_window_s"]) * fps)))
    sing_fr = max(4, int(round(float(T["sing_context_s"]) * fps)))
    bridge = int(T["narrow_bridge_frames"])

    # 候选口型收窄 = 绝对窄口（接近闭合）∪ 相对本人局部张口基线的短时明显收窄
    abs_narrow = np.isfinite(g) & (g <= narrow_thr)
    g_base = _local_gap_baseline(g, fps)
    rel_narrow = (
        np.isfinite(g)
        & np.isfinite(g_base)
        & (g_base >= T["rel_gap_baseline_min"])
        & (g <= g_base * T["rel_gap_ratio_max"])
        & ((g_base - g) >= T["rel_gap_drop_min"])
    )
    narrow_mask = abs_narrow | rel_narrow
    runs = _runs(narrow_mask, bridge=bridge)

    events: list[dict[str, Any]] = []
    for a, b in runs:
        dur = (b - a) / fps
        if dur < 0.04 or dur > float(T["event_max_duration_s"]):
            continue
        seg_g = _slice_vals(g, a, b)
        if seg_g.size == 0:
            continue
        g_min = float(np.min(seg_g))

        # 两侧都要有明显的张口回弹（排除句尾/段落结束的持续闭口或画面本来就一直闭合）
        pre_lo = max(0, a - ctx_fr)
        post_hi = min(n, b + ctx_fr)
        pre_g = _slice_vals(g, pre_lo, a)
        post_g = _slice_vals(g, b, post_hi)
        if pre_g.size == 0 or post_g.size == 0:
            continue
        # 上下文张口基线不包含事件帧自身
        ctx_excl = np.concatenate([pre_g, post_g])
        ctx_g_med = float(np.median(ctx_excl)) if ctx_excl.size else g_med
        open_thr_ctx = max(narrow_thr + float(T["context_open_margin"]), 0.80 * ctx_g_med)
        if float(np.max(pre_g)) < open_thr_ctx or float(np.max(post_g)) < open_thr_ctx:
            continue
        min_drop = max(float(T["min_gap_drop_abs"]), float(T["min_gap_drop_rel"]) * max(ctx_g_med, 0.04))
        if ctx_g_med - g_min < min_drop:
            continue
        # 相对收窄事件还要求不低于局部基线一定比例，避免把本来就很小的张口波动当辅音动作
        if g_min > close_thr and not (math.isfinite(g_base[a]) and g_min <= g_base[a] * T["rel_gap_ratio_max"]):
            continue

        ev_start = float(t[a])
        ev_end = float(t[min(n - 1, b - 1)] + 1.0 / fps)
        ev_dur = round(ev_end - ev_start, 3)

        # 音频上下文：前后各约 0.32 s 都必须处于持续演唱（浊音为主且高于底噪），
        # 否则可能是句尾/静音/间奏中的抿唇、换气动作，不参与失配判定。
        left_a, left_b = ev_start - float(T["sing_context_s"]), ev_start - 0.02
        right_a, right_b = ev_end + 0.02, ev_end + float(T["sing_context_s"])
        m_left = (rt >= left_a) & (rt <= left_b)
        m_right = (rt >= right_a) & (rt <= right_b)
        if int(m_left.sum()) < 5 or int(m_right.sum()) < 5:
            continue
        left_v = float(np.mean(rv[m_left]))
        right_v = float(np.mean(rv[m_right]))
        left_db = _med(rdb[m_left])
        right_db = _med(rdb[m_right])
        if (
            left_v < T["sing_voiced_frac_min"]
            or right_v < T["sing_voiced_frac_min"]
            or not math.isfinite(left_db)
            or not math.isfinite(right_db)
            or left_db < active_thr
            or right_db < active_thr
        ):
            continue

        # 分类：先看是否闭唇（唇音），再看是否展唇（齿音），其余为中性唇短暂收窄（舌音代理）。
        # 展唇可能略早于/晚于最窄的那一帧，因此展唇读数在事件帧 ±1 帧内取峰值。
        pad_fr = max(0, int(T["lipw_spread_peak_pad_frames"]))
        w_lo, w_hi = max(0, a - pad_fr), min(n, b + pad_fr)
        lp_seg = _slice_vals(lp, w_lo, w_hi)
        if lp_seg.size == 0:
            continue
        lp_peak = float(np.max(lp_seg))
        ctx_lo, ctx_hi = max(0, a - ctx_fr), min(n, b + ctx_fr)
        ctx_idx = np.r_[ctx_lo:w_lo, w_hi:ctx_hi]
        lp_ctx_raw = lp[ctx_idx] if ctx_idx.size else np.array([])
        lp_ctx_arr = lp_ctx_raw[np.isfinite(lp_ctx_raw)] if lp_ctx_raw.size else np.array([])
        lp_ctx_med = float(np.median(lp_ctx_arr)) if lp_ctx_arr.size else lp_med
        lp_delta = lp_peak - lp_ctx_med
        z_seg = spread_z[w_lo:w_hi]
        z_peak = float(np.nanmax(z_seg)) if np.isfinite(z_seg).any() else float("nan")
        pucker_in = bool(pucker_hi[a:b].any()) if pucker_ok else False

        is_spread = bool(
            math.isfinite(z_peak)
            and z_peak >= T["spread_z_min"]
            and lp_delta >= T["spread_lipw_delta_min"]
            and (
                not pucker_in
                or (z_peak >= T["lipw_spread_override_z"] and lp_delta >= T["lipw_spread_override_delta"])
            )
        )
        teeth_checked = False
        teeth_bright = None
        tissue_mean = _mean(tissue[a:b])
        cavity_mean = _mean(cavity[a:b])

        if g_min <= close_thr:
            cat = "labial"
        elif is_spread:
            if math.isfinite(tissue_mean) or math.isfinite(cavity_mean):
                teeth_checked = True
                bright_t = math.isfinite(tissue_mean) and tissue_mean >= T["teeth_tissue_min"]
                bright_c = math.isfinite(cavity_mean) and cavity_mean <= T["teeth_cavity_max"]
                dark_cavity = math.isfinite(cavity_mean) and cavity_mean > 0.55 and not bright_t
                teeth_bright = bool((bright_t or bright_c) and not dark_cavity)
                if not teeth_bright:
                    # 展唇但内唇区域是暗腔/没露齿，不像齿音体态，可能是普通展唇元音或微笑
                    continue
            else:
                # 窄口时内唇面积过小导致像素特征缺失：只允许很强的展唇几何
                if not (math.isfinite(z_peak) and z_peak >= T["spread_z_geom_only_min"] and lp_delta >= 0.055):
                    continue
            cat = "dental"
        else:
            if pucker_in:
                # 圆唇元音（u/o 等）也会收窄，不当作舌音代理
                continue
            cat = "lingual"

        am = _audio_markers(
            ev_start, ev_end, rt, rdb, rv, rflat, rcent, ronset, rhf, active_thr
        )
        if am is None:
            continue

        present = _acoustic_present(cat, am)
        markers = _marker_labels(cat, am) if present else []
        mismatch = not present
        gap_min_ctx = _med(g[max(0, a - ctx_fr):a]) if a > 0 else g_med
        gap_post_ctx = _med(g[b:min(n, b + ctx_fr)])
        context_gap_ref = float(np.nanmean(np.array([v for v in (gap_min_ctx, gap_post_ctx) if math.isfinite(v)]))) if (
            math.isfinite(gap_min_ctx) or math.isfinite(gap_post_ctx)
        ) else ctx_g_med

        events.append({
            "kind": ("visual_no_audio" if mismatch else "matched"),
            "category": cat,
            "category_label": _CAT_LABEL[cat],
            "start": round(ev_start, 2),
            "end": round(ev_end, 2),
            "duration": round(max(0.01, ev_dur), 2),
            "mismatch": bool(mismatch),
            "acoustic_present": bool(present),
            "visual_cue": _CAT_CUE[cat],
            "gap_min": _num(g_min, 4),
            "gap_context_median": _num(context_gap_ref, 4),
            "lipw_z_peak": _num(z_peak, 2),
            "lipw_peak": _num(lp_peak, 3),
            "lipw_context_median": _num(lp_ctx_med, 3),
            "lipw_delta": _num(lp_delta, 3),
            "jaw_open_mean": _num(_mean(jaw[a:b]), 3),
            "tissue_ratio_mean": _num(tissue_mean, 3),
            "cavity_ratio_mean": _num(cavity_mean, 3),
            "teeth_checked": bool(teeth_checked),
            "teeth_bright": teeth_bright,
            "audio_base_db": _num(am["base_db"], 1),
            "audio_event_db": _num(am["event_median_db"], 1),
            "audio_db_dip": _num(am["dip_db"], 2),
            "audio_voiced_frac": _num(am["voiced_frac"], 3),
            "audio_unvoiced_frac": _num(am["unvoiced_frac"], 3),
            "audio_hf_ratio_max": _num(am["hf_max"], 3),
            "audio_hf_ratio_base": _num(am["hf_base"], 3),
            "audio_hf_jump": _num(am["hf_jump"], 3),
            "audio_flat_jump": _num(am["flat_jump"], 3),
            "audio_centroid_ratio": _num(am["cent_ratio"], 2),
            "audio_onset_peak_z": _num(am["onset_peak_z"], 2),
            "acoustic_markers": markers,
            "time_range": [round(ev_start, 2), round(ev_end, 2)],
        })

    analyzed_s = round(n / fps, 2)
    if len(events) < int(T["min_total_assessable"]):
        return {
            "available": True,
            "applicable": False,
            "verdict": "not_applicable",
            "label": "未检出足够的辅音体态事件",
            "tone": "neutral",
            "headline": "未检出足够的齿音/唇音/舌音可见口型动作",
            "summary": (
                f"在持续演唱段落中只检出 {len(events)} 次 15 fps 可捕获的短时辅音类口型动作"
                f"（门槛 ≥{int(T['min_total_assessable'])} 次），无法据此判断口型与辅音声学是否失配；"
                "这不等于口型一定自然，也不影响综合分。"
            ),
            "score": None,
            "components": [],
            "events": events,
            "metrics": {
                "analyzed_seconds": analyzed_s,
                "audio_source": audio_source,
                "assessable_total": len(events),
                "min_total_assessable": int(T["min_total_assessable"]),
                "gap_close_threshold": round(close_thr, 4),
                "gap_narrow_threshold": round(narrow_thr, 4),
                "pixel_valid_ratio": round(pix_avail_frac, 3),
            },
            "metrics_cards": [],
            "explanations": {"for_ai": [], "for_real": [], "caveats": [_default_caveat()]},
            "elapsed_seconds": round(time.time() - t0_wall, 2),
        }

    # 逐类汇总分量
    per_cat: dict[str, dict[str, Any]] = {}
    for key, label, base_w, _cue, _expect in _CATEGORIES:
        ce = [e for e in events if e["category"] == key]
        ass = len(ce)
        mis = [e for e in ce if e["mismatch"]]
        mat = [e for e in ce if not e["mismatch"]]
        mis_rate = (len(mis) / ass) if ass else None
        mis_sec = round(sum(e["duration"] for e in mis), 2)
        comp = None
        if ass >= int(T["min_cat_assessable"]):
            raw = 50.0 + 40.0 * float(np.clip(
                (len(mis) / ass - T["rate_neutral"]) / T["rate_span"], -1.0, 1.0
            ))
            conf = min(1.0, ass / float(T["conf_n"]))
            sc = float(np.clip(50.0 + (raw - 50.0) * conf, 5.0, 95.0))
            if mis_rate >= 0.60:
                head = f"多数{label}体态在同期音频中找不到对应辅音标记"
            elif mis_rate >= 0.30:
                head = f"部分{label}体态缺少对应辅音声学标记"
            else:
                head = f"多数{label}体态能找到对应辅音声学标记"
            comp = {
                "key": f"{key}_visible",
                "name": f"{label}体态—声学",
                "weight": base_w,
                "score": round(sc, 1),
                "headline": head,
                "detail": (
                    f"{_CAT_CUE[key]}动作 {ass} 次，其中 {len(mis)} 次（{mis_sec:.2f} s）在同期音频中"
                    f"未检出{_CAT_EXPECT[key]}；其余 {len(mat)} 次有对应声学标记。"
                    f"单次事件在 15 fps 下持续约 {min(e['duration'] for e in ce):.2f}–{max(e['duration'] for e in ce):.2f} s。"
                ),
            }
        per_cat[key] = {
            "assessable": ass, "matched": len(mat), "mismatched": len(mis),
            "mismatch_rate": mis_rate, "mismatch_seconds": mis_sec, "component": comp,
            "events": ce,
        }

    comps = [per_cat[c[0]]["component"] for c in _CATEGORIES if per_cat[c[0]]["component"] is not None]
    assessable_total = len(events)
    mismatched_events = [e for e in events if e["mismatch"]]
    matched_events = [e for e in events if not e["mismatch"]]
    mismatch_total = len(mismatched_events)
    mismatch_rate = mismatch_total / max(1, assessable_total)
    mismatch_seconds = round(sum(e["duration"] for e in mismatched_events), 2)

    if not comps:
        return {
            "available": True,
            "applicable": False,
            "verdict": "not_applicable",
            "label": "未检出足够的单一类别辅音体态",
            "tone": "neutral",
            "headline": "齿音/唇音/舌音口型事件分散，单一类别不足 2 次",
            "summary": (
                f"共检出 {assessable_total} 次辅音类口型动作，但任一类别均不足 "
                f"{int(T['min_cat_assessable'])} 次，无法形成类别分量；不影响综合分。"
            ),
            "score": None,
            "components": [],
            "events": sorted(events, key=lambda e: (not e["mismatch"], e["start"])),
            "metrics": {
                "analyzed_seconds": analyzed_s,
                "audio_source": audio_source,
                "assessable_total": assessable_total,
                "mismatch_total": mismatch_total,
                "gap_close_threshold": round(close_thr, 4),
                "gap_narrow_threshold": round(narrow_thr, 4),
                "pixel_valid_ratio": round(pix_avail_frac, 3),
            },
            "metrics_cards": [],
            "explanations": {"for_ai": [], "for_real": [], "caveats": [_default_caveat()]},
            "elapsed_seconds": round(time.time() - t0_wall, 2),
        }

    # 权重归一（保持展示权重和严格为 1.00）
    wsum = sum(float(c["weight"]) for c in comps)
    for c in comps:
        c["weight"] = round(float(c["weight"]) / wsum, 2)
    diff_w = round(1.0 - sum(float(c["weight"]) for c in comps), 2)
    if diff_w != 0.0 and comps:
        comps[-1]["weight"] = round(float(comps[-1]["weight"]) + diff_w, 2)
    for c in comps:
        c["weighted"] = round(float(c["score"]) * float(c["weight"]), 2)
        c["level"] = "ai" if c["score"] >= 58 else ("real" if c["score"] <= 42 else "neutral")
    score = float(np.clip(sum(float(c["score"]) * float(c["weight"]) for c in comps), 5.0, 95.0))
    if len(comps) == 1:
        score = 50.0 + (score - 50.0) * float(T["single_modality_shrink"])
    score_raw = score

    # 档位门槛：除分数外还要求足够的失配次数与累计时长；未达门槛时把分数封顶到对应档位之下
    strong_ok = bool(
        mismatch_total >= int(T["strong_mismatch_count"])
        and mismatch_rate >= float(T["strong_rate"])
        and mismatch_seconds >= float(T["strong_seconds"])
    )
    weak_ok = bool(
        mismatch_total >= int(T["weak_count"])
        and mismatch_seconds >= float(T["weak_seconds"])
    )
    if not weak_ok:
        score = min(score, float(T["gate_cap_normal"]))
    elif not strong_ok:
        score = min(score, float(T["gate_cap_weak"]))
    score = float(np.clip(score, 5.0, 95.0))

    if strong_ok and score >= float(T["strong_score"]):
        verdict, label, tone = "suspicious", "辅音体态—声学明显失配", "ai"
        headline = "画面出现齿音/唇音/舌音口型，但同期音频找不到对应的辅音声学痕迹"
    elif weak_ok and score >= float(T["weak_score"]):
        verdict, label, tone = "weak", "辅音体态—声学弱疑点", "ai_soft"
        headline = "部分齿音/唇音/舌音口型在同期音频中缺少对应的辅音声学标记"
    elif score <= float(T["natural_score"]) and mismatch_rate <= float(T["natural_rate"]):
        verdict, label, tone = "natural", "辅音体态—声学较匹配", "real"
        headline = "可见的辅音类口型大多能找到对应的辅音声学标记"
    else:
        verdict, label, tone = "normal", "辅音体态—声学处于常见范围", "neutral"
        headline = "辅音口型与音频声学未达到明显失配阈值"

    # 事件排序：失配优先，其次按时间；供列表/切片排查
    events_sorted = sorted(events, key=lambda e: (not e["mismatch"], e["start"]))
    for key in per_cat:
        per_cat[key]["events"] = [e for e in events if e["category"] == key]

    # 证据解释
    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    for key, label, _w, cue, _expect in _CATEGORIES:
        cat_mis = sorted(
            [e for e in mismatched_events if e["category"] == key],
            key=lambda x: (-float(x["duration"]), x["start"]),
        )
        n_mis_cat = len(cat_mis)
        ass_cat = per_cat[key]["assessable"]
        for e in cat_mis[:2]:
            tissue_txt = ""
            if e.get("tissue_ratio_mean") is not None:
                tissue_txt = (
                    f"内唇像素组织占比 {e['tissue_ratio_mean'] * 100:.0f}%、暗腔 "
                    f"{((e.get('cavity_ratio_mean') if e.get('cavity_ratio_mean') is not None else 0.0) * 100):.0f}%；"
                )
            for_ai.append({
                "title": f"{label}体态：画面{cue}，但音频无对应辅音标记",
                "detail": (
                    f"{e['start']:.2f}–{e['end']:.2f} s（{e['duration']:.2f} s）：画面{e['visual_cue']}"
                    f"（内唇间距最小 {e['gap_min']}、上下文张口中位 {e['gap_context_median']}；"
                    f"唇宽 z 峰 {e['lipw_z_peak']}，相对上下文变化 {e['lipw_delta']}；{tissue_txt}两侧约 0.3 s 均在持续演唱）。"
                    f"但同期音频最大能量凹陷 {e['audio_db_dip']} dB、起音峰值 z={e['audio_onset_peak_z']}、"
                    f"3–8 kHz 高频占比最高 {((e.get('audio_hf_ratio_max') or 0.0) * 100):.1f}%"
                    f"（基线 {((e.get('audio_hf_ratio_base') or 0.0) * 100):.1f}%）、"
                    f"非浊音占比 {((e.get('audio_unvoiced_frac') or 0.0) * 100):.0f}%、"
                    f"谱平坦度变化 {e['audio_flat_jump']}、谱质心比 {e['audio_centroid_ratio']} —— "
                    f"未检出{_CAT_EXPECT[key]}。"
                ),
                "strength": round(min(0.95, 0.36 + 0.28 * min(1.0, n_mis_cat / 3.0)
                                      + 0.22 * min(1.0, float(e["duration"]) / 0.20)
                                      + 0.08 * (1.0 if ass_cat >= 3 else 0.0)), 2),
                "key": f"{key}_visual_no_audio",
                "time_ranges": [[e["start"], e["end"]]],
            })

        cat_mat = sorted(
            [e for e in matched_events if e["category"] == key],
            key=lambda x: (-float(x["duration"]), x["start"]),
        )
        if cat_mat:
            e = cat_mat[0]
            markers = "、".join(e.get("acoustic_markers") or []) or "辅音声学标记"
            for_real.append({
                "title": f"{label}体态：有对应辅音声学标记（同向线索）",
                "detail": (
                    f"该类别 {per_cat[key]['matched']}/{ass_cat} 次可评估动作在同期音频中出现对应标记；"
                    f"例如 {e['start']:.2f}–{e['end']:.2f} s 画面{e['visual_cue']}（{e['duration']:.2f} s），"
                    f"音频同时出现 {markers}。"
                ),
                "strength": round(min(0.88, 0.30 + 0.38 * per_cat[key]["matched"] / max(1, ass_cat)), 2),
                "key": f"{key}_matched",
                "time_ranges": [[e["start"], e["end"]]],
            })
    for_ai.sort(key=lambda x: x.get("strength", 0), reverse=True)
    for_real.sort(key=lambda x: x.get("strength", 0), reverse=True)

    caveats = [
        "MediaPipe 478 点不含舌头关键点：本模块无法识别翘舌音（zh/ch/sh）与平舌音（z/c/s）、也看不到舌尖或真正舌位；"
        "「舌音体态」只是中性唇短暂收窄的可见口型代理，不是唇语或语音识别。",
        "15 fps 抽帧只能捕获持续至少 1 帧（约 67 ms）的明显口型动作；快速辅音、轻咬字、嘴唇幅度小、侧脸、低头、手持麦遮挡、"
        "口罩/胡须、低分辨率与美颜磨皮都会漏检或让口型变形。",
        "音频侧只检查能量凹陷、起音峰值、3–8 kHz 高频擦音占比、非浊音噪声与谱平坦度/谱质心等通用辅音标记，"
        "不做音素识别或歌词对齐；Demucs 人声分离、降噪、去齿音（de-esser）、压缩、混响与伴奏串入会削弱或伪造这些标记，"
        "没有标记不等于一定没发辅音。",
        "展唇露齿也可能是 /i/ 等展唇元音或微笑，闭口也可能是抿唇；本模块已用「短时收窄—回弹 + 前后约 0.3 s 明显张口且持续演唱」"
        "与圆唇排除等约束降低误报，但无法排除刻意对口型表演、无声默唱或习惯性夸张咬字。",
        "本模块只作旁证，不进入 AV 五分量、声画置信度与综合 AI 概率，不能单独定性 AI 假唱；任何可疑事件都必须回放对应视频/音频切片人工核对。",
    ]

    metrics: dict[str, Any] = {
        "analyzed_seconds": analyzed_s,
        "audio_source": audio_source,
        "pixel_cavity_available": pixel_available,
        "pixel_valid_ratio": round(pix_avail_frac, 3),
        "gap_close_threshold": round(close_thr, 4),
        "gap_narrow_threshold": round(narrow_thr, 4),
        "assessable_total": assessable_total,
        "matched_total": len(matched_events),
        "mismatch_total": mismatch_total,
        "mismatch_rate": round(mismatch_rate, 3),
        "mismatch_seconds": mismatch_seconds,
        "score_raw": round(score_raw, 1),
    }
    for key, label, _w, _cue, _expect in _CATEGORIES:
        pc = per_cat[key]
        metrics[f"{key}_assessable"] = pc["assessable"]
        metrics[f"{key}_matched"] = pc["matched"]
        metrics[f"{key}_mismatched"] = pc["mismatched"]
        metrics[f"{key}_mismatch_rate"] = round(pc["mismatch_rate"], 3) if pc["mismatch_rate"] is not None else None
        metrics[f"{key}_mismatch_seconds"] = pc["mismatch_seconds"]
        metrics[f"{key}_score"] = pc["component"]["score"] if pc["component"] else None

    cards: list[dict[str, str]] = []
    for key, label, _w, cue, expect in _CATEGORIES:
        pc = per_cat[key]
        if pc["component"] is not None:
            comp = pc["component"]
            cards.append({
                "label": f"{label}体态—声学",
                "value": f"匹配 {pc['matched']}/{pc['assessable']} 次 · 指数 {comp['score']:.0f}/100",
                "hint": f"{cue}（{expect.split('，')[0]}）；仅 15 fps 可见口型代理，仅旁证不改分",
            })
        elif pc["assessable"] > 0:
            cards.append({
                "label": f"{label}体态—声学",
                "value": f"{pc['mismatched']}/{pc['assessable']} 次失配 · 样本不足未计分",
                "hint": f"该类别仅 {pc['assessable']} 次可评估动作（需 ≥{int(T['min_cat_assessable'])} 次才计分）；仅旁证不改分",
            })
    cards.append({
        "label": "辅音体态—声学总计",
        "value": f"失配 {mismatch_total}/{assessable_total} 次 · {mismatch_seconds:.2f} s · 指数 {score:.0f}/100",
        "hint": (
            f"持续演唱中短时口型收窄/闭唇的事件；失配需 ≥{int(T['weak_count'])} 次且 ≥{T['weak_seconds']:.2f} s 才升级弱疑点，"
            f"≥{int(T['strong_mismatch_count'])} 次、失配率 ≥{T['strong_rate']:.0%} 且 ≥{T['strong_seconds']:.2f} s 才升级强疑点；仅旁证不改分"
        ),
    })

    gate_note = ""
    if mismatch_total and not weak_ok:
        gate_note = (
            f" 当前失配 {mismatch_total} 次 / {mismatch_seconds:.2f} s，未达到弱疑点门槛"
            f"（≥{int(T['weak_count'])} 次且 ≥{T['weak_seconds']:.2f} s），分数已封顶在 {T['gate_cap_normal']:.0f} 以下。"
        )
    elif weak_ok and not strong_ok and score >= float(T["weak_score"]):
        gate_note = (
            f" 当前失配 {mismatch_total} 次（失配率 {mismatch_rate * 100:.0f}%）/ {mismatch_seconds:.2f} s，"
            f"达到弱疑点但未达到强疑点门槛（≥{int(T['strong_mismatch_count'])} 次、失配率 ≥{T['strong_rate']:.0%} 且 ≥{T['strong_seconds']:.2f} s）。"
        )

    return {
        "available": True,
        "applicable": True,
        "verdict": verdict,
        "label": label,
        "tone": tone,
        "headline": headline,
        "summary": (
            f"在持续演唱段落中检出 {assessable_total} 次 15 fps 可捕获的辅音类口型动作"
            f"（唇音 {per_cat['labial']['assessable']}、齿音 {per_cat['dental']['assessable']}、"
            f"舌音可见代理 {per_cat['lingual']['assessable']}），其中 {mismatch_total} 次（{mismatch_seconds:.2f} s）"
            f"在同期音频中找不到对应的能量凹陷/起音/高频擦音/非浊音噪声等辅音标记；"
            f"失配指数 {score:.0f}/100（≥{T['strong_score']:.0f} 且满足次数/时长门槛为强疑点，"
            f"{T['weak_score']:.0f}–{T['gate_cap_weak']:.0f} 且满足门槛为弱疑点）。{gate_note}"
            "舌音仅用中性唇短暂收窄作可见代理，不能看到舌头；只作旁证，不改综合 AI 概率，请回放可疑切片核对。"
        ),
        "score": round(score, 1),
        "components": comps,
        "events": events_sorted[:120],
        "mismatch_events": mismatched_events[:60],
        "matched_events": matched_events[:60],
        "metrics": metrics,
        "metrics_cards": cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "elapsed_seconds": round(time.time() - t0_wall, 2),
    }