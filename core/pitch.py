"""修音（音高校正 / Auto-Tune）信号取证。

科学依据：硬修音（Auto-Tune、Melodyne 逐音吸附等）会把连续的人声音高轨迹
吸附到半音音阶网格上，形成三个可测量的结果：
1. 半音量化残差高度集中（音分残差标准差很小、|残差| ≤ 10 音分的帧占比高）；
2. 音高平台化（持续音被拉平成几乎水平的线段，滚动静标准差仅几个音分）；
3. 阶梯式瞬跳（音符切换在 10–40 ms 内完成，而自然滑音/颤音需要更长时间且连续）。

本模块完全基于 F0 轨迹统计，不依赖生成模型指纹；输出可解释的分数拆解、残差直方图、
F0 轮廓与瞬跳事件时间点。它检测的是「修音痕迹」，不能区分具体插件，也不等同于 AI 生成。
"""
from __future__ import annotations

import logging
import math
import time
from typing import Any

import numpy as np

from core.physiology import analyze_vocal_physiology, physiology_unavailable

log = logging.getLogger("voicetrace.pitch")

SR = 16000
HOP = 160  # 10 ms
FMIN = 65.0
FMAX = 1000.0
MAX_ANALYSIS_SECONDS = 60.0
# 平台化判定：F0 轨迹先做 5 帧中值 + 3 帧均值平滑（抑制神经跟踪器 7–10 音分的逐帧抖动），
# 再要求 70 ms 滚动窗内的音高标准差 ≤ 5.5 音分。该阈值经合成「自然颤音 vs 半音网格」对照校准。
FLAT_STD_CENTS = 5.5
PLATEAU_MIN_FRAMES = 6        # ≥60 ms
SNAP_MAX_TRANSITION_MS = 55.0  # ≤55 ms 视为阶梯瞬跳
SUSTAINED_MIN_FRAMES = 35      # ≥350 ms 视为持续音


def _median_filter(x: np.ndarray, win: int) -> np.ndarray:
    n = len(x)
    if n == 0:
        return x.copy()
    win = max(1, min(win, n if n % 2 == 1 else max(1, n - 1)))
    pad = win // 2
    xp = np.pad(x, (pad, pad), mode="edge")
    out = np.empty(n, dtype=np.float64)
    for i in range(n):
        out[i] = np.median(xp[i:i + win])
    return out


def _smooth_midi(seg: np.ndarray, median_win: int = 5, mean_win: int = 3) -> np.ndarray:
    """对连续浊音段内的 MIDI 音高做中值 + 均值平滑，保留 ≥110 ms 的滑音与颤音。"""
    s = _median_filter(np.asarray(seg, dtype=np.float64), median_win)
    if mean_win > 1:
        k = np.ones(mean_win, dtype=np.float64) / mean_win
        pad = mean_win // 2
        sp = np.pad(s, (pad, pad), mode="edge")
        y = np.convolve(sp, k, mode="valid")
        if len(y) > len(seg):
            y = y[:len(seg)]
        elif len(y) < len(seg):
            y = np.pad(y, (0, len(seg) - len(y)), mode="edge")
        s = y
    return s


def _clip01(x: float) -> float:
    return float(max(0.0, min(1.0, x)))


def _rolling_mean(x: np.ndarray, win: int) -> np.ndarray:
    if len(x) < 1:
        return x.copy()
    win = max(1, min(win, len(x)))
    pad = win // 2
    xp = np.pad(x, (pad, pad), mode="edge")
    k = np.ones(win, dtype=np.float64) / win
    y = np.convolve(xp, k, mode="valid")
    if len(y) > len(x):
        y = y[: len(x)]
    elif len(y) < len(x):
        y = np.pad(y, (0, len(x) - len(y)), mode="edge")
    return y


def _rolling_std(x: np.ndarray, win: int) -> np.ndarray:
    if len(x) < 1:
        return np.zeros(0, dtype=np.float64)
    win = max(1, min(win, len(x)))
    m = _rolling_mean(x, win)
    m2 = _rolling_mean(x * x, win)
    var = np.maximum(m2 - m * m, 0.0)
    return np.sqrt(var)


def _track_f0(y: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray, str]:
    """优先 torchcrepe（GPU/MPS 快速高精度，失败回退 CPU；仍失败时回退 librosa.pyin）。"""
    try:
        import torch
        import torchcrepe  # type: ignore
        from . import device as device_utils

        resolved = device_utils.resolve_device("auto", torch)
        devices = [resolved] + (["cpu"] if resolved != "cpu" else [])
        audio_base = torch.from_numpy(np.ascontiguousarray(y, dtype=np.float32)).unsqueeze(0)
        last_exc: Exception | None = None
        for dev in devices:
            try:
                audio = audio_base.to(dev)
                # torchcrepe 的 bins_to_cents 会用 scipy.stats.triang.rvs 给每个音高 bin
                # 加 ±20 音分的随机 dither（未设种子时同一文件每次 F0 都不同，导致修音分
                # 在 7–31 分之间漂移）。这里保存并在调用后恢复全局 numpy RNG，只固定本次
                # dither 噪声，不影响其他模块的随机状态，保证同文件重复检测结果一致。
                _rng_state = np.random.get_state()
                np.random.seed(20261225)
                try:
                    f0, pd = torchcrepe.predict(
                        audio, sr, hop_length=HOP, fmin=FMIN, fmax=FMAX, model="full",
                        batch_size=1024, device=dev, return_periodicity=True, pad=True,
                    )
                finally:
                    np.random.set_state(_rng_state)
                f0 = f0.detach().cpu().numpy()[0].astype(np.float64)
                pd = pd.detach().cpu().numpy()[0].astype(np.float64)
                return f0, pd, "torchcrepe-full"
            except Exception as e:  # noqa: BLE001
                last_exc = e
                log.info("torchcrepe on %s failed (%s)", dev, e)
        if last_exc is not None:
            raise last_exc
    except Exception as e:  # noqa: BLE001
        log.info("torchcrepe unavailable (%s), falling back to librosa.pyin", e)
    import librosa  # local import
    f0, vflag, vprob = librosa.pyin(
        y, fmin=FMIN, fmax=FMAX, sr=sr, frame_length=1024, hop_length=HOP,
        fill_na=np.nan, center=True,
    )
    f0 = np.asarray(f0, dtype=np.float64)
    vprob = np.asarray(vprob, dtype=np.float64)
    return f0, vprob, "librosa.pyin"


def _frame_rms(y: np.ndarray, hop: int = HOP) -> np.ndarray:
    n = len(y) // hop + 1
    out = np.zeros(n, dtype=np.float64)
    for i in range(n):
        seg = y[i * hop: i * hop + hop]
        if len(seg) == 0:
            break
        out[i] = float(np.sqrt(np.mean(seg.astype(np.float64) ** 2) + 1e-12))
    return out


def _segments(mask: np.ndarray, bridge: int = 0, min_len: int = 1) -> list[tuple[int, int]]:
    """返回 mask==True 的连续段 [start, end)。可选桥接 <=bridge 帧的小空隙。"""
    m = mask.copy()
    if bridge > 0 and len(m) > 2:
        idx = np.flatnonzero(m)
        if len(idx) > 1:
            for a, b in zip(idx[:-1], idx[1:]):
                if 1 < b - a <= bridge + 1:
                    m[a + 1:b] = True
    segs: list[tuple[int, int]] = []
    i = 0
    n = len(m)
    while i < n:
        if not m[i]:
            i += 1
            continue
        j = i
        while j < n and m[j]:
            j += 1
        if j - i >= min_len:
            segs.append((i, j))
        i = j
    return segs


def _unavailable(reason: str, *, content_type: str = "", source: str = "mix", elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "unavailable",
        "label": "修音检测不可用",
        "score": None,
        "headline": "未能提取足够清晰的人声 F0 轨迹",
        "summary": reason,
        "reason": reason,
        "confidence": {"score": 0, "label": "无"},
        "components": [],
        "metrics": {},
        "metrics_cards": [],
        "histogram": {"centers": [], "counts": [], "counts_pct": [], "n_voiced": 0},
        "contour": [],
        "snap_events": [],
        "explanation": {"for_corrected": [], "against": [], "caveats": []},
        "source": source,
        "content_type": content_type,
        "tracker": None,
        "analysis_seconds": round(elapsed, 2),
        "physiology": physiology_unavailable(reason, content_type=content_type or "song", source=source),
    }


def pitch_unavailable(reason: str, *, content_type: str = "", source: str = "mix", elapsed: float = 0.0) -> dict[str, Any]:
    """供流水线在异常时构造结构完整的不可用结果。"""
    return _unavailable(reason, content_type=content_type, source=source, elapsed=elapsed)


def _peak_f0_quality(y: np.ndarray, sr: int) -> float:
    """粗略估计分析片段是否有清晰谐波结构：用于置信度，不参与主分。"""
    if len(y) < 2048:
        return 0.0
    seg = y[: min(len(y), sr * 8)]
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg))))
    if spec.size < 20:
        return 0.0
    freqs = np.fft.rfftfreq(len(seg), 1.0 / sr)
    band = spec[(freqs >= 70) & (freqs <= 2500)]
    if band.size == 0:
        return 0.0
    return float(np.max(band) / (np.mean(band) + 1e-9))


def analyze_pitch_correction(
    audio16k: np.ndarray,
    sr: int = SR,
    content_type: str = "speech",
    source: str = "mix",
) -> dict[str, Any]:
    """分析 16 kHz 单声道音频中的修音痕迹，返回可解释的分数与证据。"""
    t0 = time.time()
    if content_type == "music":
        return _unavailable("内容路由判定为纯音乐/非人声，修音检测针对人声 F0 轨迹，不适用于纯器乐。",
                             content_type=content_type, source=source, elapsed=time.time() - t0)
    y = np.asarray(audio16k, dtype=np.float32).reshape(-1)
    if len(y) < int(sr * 1.2):
        return _unavailable("有效音频不足 1.2 秒，无法估计稳定的人声音高轨迹。",
                             content_type=content_type, source=source, elapsed=time.time() - t0)

    # 截取最多 60 秒，并跳过开头的大段静音
    max_len = int(MAX_ANALYSIS_SECONDS * sr)
    if len(y) > max_len:
        y = y[:max_len]
    hop = HOP
    rms = _frame_rms(y)
    if len(rms) == 0:
        return _unavailable("音频过短。", content_type=content_type, source=source, elapsed=time.time() - t0)
    energy_thr = max(0.0025, 0.06 * float(np.percentile(rms, 92)))
    active = np.flatnonzero(rms >= energy_thr)
    if len(active) == 0:
        return _unavailable("音频近乎静音，无法提取人声 F0。", content_type=content_type, source=source, elapsed=time.time() - t0)
    start_frame = max(0, int(active[0]) - 5)
    start_sample = start_frame * hop
    y_proc = y[start_sample: min(len(y), start_sample + max_len)]
    if len(y_proc) < int(sr * 1.2):
        return _unavailable("有效人声片段不足 1.2 秒。", content_type=content_type, source=source, elapsed=time.time() - t0)

    f0, pd, tracker = _track_f0(y_proc, sr)
    n_frames = len(f0)
    if n_frames < 20:
        return _unavailable("F0 轨迹帧数过少。", content_type=content_type, source=source, elapsed=time.time() - t0)
    rms2 = _frame_rms(y_proc)
    m = min(n_frames, len(rms2))
    f0 = f0[:m]
    pd = pd[:m]
    rms2 = rms2[:m]
    # torchcrepe 无补零时长度可能少 1；不影响统计
    energy_gate = rms2 >= max(0.002, 0.05 * float(np.percentile(rms2, 92)))
    voiced = np.isfinite(f0) & (f0 >= FMIN * 0.95) & (f0 <= FMAX * 1.05) & (pd >= 0.18) & energy_gate
    # 允许 1 帧的短空隙，避免漏掉爆破/辅音切音
    segments_raw = _segments(voiced, bridge=1, min_len=6)
    voiced2 = np.zeros(m, dtype=bool)
    for a, b in segments_raw:
        voiced2[a:b] = True
    if int(voiced2.sum()) == 0:
        return _unavailable("未检出连续浊音段（可能主要是清音、噪声或伴奏）。",
                             content_type=content_type, source=source, elapsed=time.time() - t0)

    midi = np.full(m, np.nan, dtype=np.float64)
    valid_f0 = f0 > 0
    midi[valid_f0] = 69.0 + 12.0 * np.log2(f0[valid_f0] / 440.0)
    # 去除孤立的倍频/八度跳点：前后两帧彼此接近、中间帧却差 >3 半音
    for _ in range(2):
        changed = False
        for i in range(1, m - 1):
            if not (voiced2[i - 1] and voiced2[i] and voiced2[i + 1]):
                continue
            a, b, c = midi[i - 1], midi[i], midi[i + 1]
            if not (np.isfinite(a) and np.isfinite(b) and np.isfinite(c)):
                continue
            if abs(b - 0.5 * (a + c)) > 2.5 and abs(a - c) < 0.8:
                midi[i] = 0.5 * (a + c)
                changed = True
        if not changed:
            break
    # 分段、平滑、计算基础统计
    segs = _segments(voiced2, bridge=0, min_len=6)
    hop_s = hop / float(sr)

    # 先对每个连续浊音段做 5 帧中值 + 3 帧均值平滑，抑制神经 F0 跟踪器 7–10 音分的逐帧抖动；
    # 后续半音量化和平台统计都基于平滑后的音高轨迹（保留 ≥110 ms 的滑音与颤音）。
    smooth_midi = np.full(m, np.nan, dtype=np.float64)
    for a, b in segs:
        seg = midi[a:b].astype(np.float64)
        ok = np.isfinite(seg)
        if ok.sum() < 6:
            continue
        if not np.all(ok):
            idx = np.arange(len(seg))
            seg = np.interp(idx, idx[ok], seg[ok])
        smooth_midi[a:b] = _smooth_midi(seg, 5, 3)

    valid_midi = smooth_midi[voiced2 & np.isfinite(smooth_midi)]
    voiced_frames = int(len(valid_midi))
    if voiced_frames < 60:  # <0.6 s
        return _unavailable("有效浊音不足 0.6 秒，无法可靠评估修音痕迹。",
                             content_type=content_type, source=source, elapsed=time.time() - t0)
    valid_duration = float(voiced_frames * hop_s)
    total_duration = float(len(y_proc) / sr)
    voiced_ratio = voiced_frames / float(max(1, m))
    f0_median = float(np.median(f0[voiced2 & np.isfinite(f0)]))

    # 1) 半音量化残差（基于平滑后的连续音高轨迹，减少跟踪器逐帧噪声对残差分布的干扰）
    ang = 2.0 * np.pi * valid_midi
    z = np.mean(np.exp(1j * ang))
    circular_R = float(np.abs(z))
    offset_semitones = float(np.angle(z) / (2.0 * np.pi))  # [-0.5, 0.5]
    dev = valid_midi - offset_semitones
    resid = dev - np.round(dev)  # [-0.5, 0.5]
    cents = resid * 100.0
    abs_cents = np.abs(cents)
    resid_std = float(np.std(cents))
    resid_med = float(np.median(abs_cents))
    frac10 = float(np.mean(abs_cents <= 10.0))
    frac15 = float(np.mean(abs_cents <= 15.0))
    frac20 = float(np.mean(abs_cents <= 20.0))
    pitch_range = float(np.percentile(valid_midi, 95) - np.percentile(valid_midi, 5))

    # 残差直方图（-50..50 音分，5 音分一格，共 20 格）
    edges = np.linspace(-50.0, 50.0, 21)
    hist, _ = np.histogram(np.clip(cents, -50.0, 50.0), bins=edges)
    centers = ((edges[:-1] + edges[1:]) / 2.0)
    hist_pct = hist / max(1, len(cents)) * 100.0

    # 2) 平台与阶梯
    flat_mask = np.zeros(m, dtype=bool)
    for a, b in segs:
        seg_s = smooth_midi[a:b]
        if len(seg_s) < 3 or not np.all(np.isfinite(seg_s)):
            continue
        rs = _rolling_std(seg_s, 7) * 100.0
        flat_mask[a:b] = rs <= FLAT_STD_CENTS
    flat_fraction = float(flat_mask.sum() / max(1, voiced_frames))
    # 连续平台（桥接 1 帧缺失）
    fm_bridged = flat_mask.copy()
    for a, b in segs:
        sub = fm_bridged[a:b]
        idx = np.flatnonzero(sub)
        for i, j in zip(idx[:-1], idx[1:]):
            if j - i == 2:
                sub[i + 1] = True
    longest_run = 0
    plat_runs: list[tuple[int, int, float]] = []  # (start_frame, end_frame, median_midi)
    for a, b in segs:
        sub = fm_bridged[a:b]
        i = 0
        while i < len(sub):
            if not sub[i]:
                i += 1
                continue
            j = i
            while j < len(sub) and sub[j]:
                j += 1
            if j - i >= PLATEAU_MIN_FRAMES:
                longest_run = max(longest_run, j - i)
                vals = smooth_midi[a + i:a + j]
                vals = vals[np.isfinite(vals)]
                if len(vals) >= 3:
                    plat_runs.append((a + i, a + j, float(np.median(vals))))
            i = j
    longest_flat_ms = float(longest_run * hop_s * 1000.0)

    # 持续音 = 时长 ≥350 ms 的平台段；颤音 = 平台段内部线性去趋势后仍存在 4–8 Hz、12–95 音分调制
    sustained_runs = [p for p in plat_runs if (p[1] - p[0]) >= SUSTAINED_MIN_FRAMES]
    sustained_notes = len(sustained_runs)
    vibrato_notes = 0
    detrend_vals: list[float] = []
    for s0, e0, _ in plat_runs:
        seg_s = smooth_midi[s0:e0]
        if len(seg_s) < 8 or not np.all(np.isfinite(seg_s)):
            continue
        idx = np.arange(len(seg_s), dtype=np.float64)
        coef = np.polyfit(idx, seg_s, 1)
        dm = (seg_s - np.polyval(coef, idx)) * 100.0
        detrend_vals.extend(dm[2:-2].tolist() if len(dm) > 6 else dm.tolist())
        if (e0 - s0) >= SUSTAINED_MIN_FRAMES and len(dm) >= 12:
            core = dm[2:-2]
            dm_std = float(np.std(core))
            zc = int(np.sum(np.diff(np.signbit(core)).astype(int) != 0))
            rate = zc / (2.0 * (len(core) * hop_s))
            if 12.0 <= dm_std <= 95.0 and 3.2 <= rate <= 9.5:
                vibrato_notes += 1
    detrended_std = float(np.sqrt(np.mean(np.square(detrend_vals)))) if detrend_vals else 0.0
    vibrato_ratio = float(vibrato_notes / sustained_notes) if sustained_notes >= 3 else None

    # 相邻平台之间的跳变：在原始 F0 轨迹上测量 15%→85% 的过渡时长（避免平滑窗口带来的固定滞后）
    snap_events: list[dict[str, Any]] = []
    plat_transitions = 0
    snap_count = 0
    for (s1, e1, p1), (s2, e2, p2) in zip(plat_runs[:-1], plat_runs[1:]):
        gap = s2 - e1
        diff = p2 - p1
        if gap < 0 or gap > 18:  # 平台之间最多允许 180 ms 过渡区
            continue
        if abs(diff) < 0.55 or abs(diff) > 14.0:
            continue
        plat_transitions += 1
        lo_m, hi_m = min(p1, p2), max(p1, p2)
        span = max(1e-6, hi_m - lo_m)
        w0, w1 = max(0, e1 - 2), min(m, s2 + 2)
        seg_raw = midi[w0:w1]
        in_transit = np.isfinite(seg_raw) & (seg_raw > lo_m + 0.15 * span) & (seg_raw < hi_m - 0.15 * span)
        transit_frames = int(np.sum(in_transit))
        transition_ms = float(max(1, transit_frames + 1) * hop_s * 1000.0)
        if transition_ms <= SNAP_MAX_TRANSITION_MS:
            snap_count += 1
            if len(snap_events) < 16:
                t_event = ((e1 + max(0.0, gap / 2.0)) * hop_s) + (start_frame * hop_s)
                near_int = (abs(p1 - offset_semitones - round(p1 - offset_semitones)) <= 0.18 and
                            abs(p2 - offset_semitones - round(p2 - offset_semitones)) <= 0.18)
                snap_events.append({
                    "time": round(float(t_event), 3),
                    "from_midi": round(p1, 2),
                    "to_midi": round(p2, 2),
                    "from_hz": round(float(440.0 * 2 ** ((p1 - 69.0) / 12.0)), 1),
                    "to_hz": round(float(440.0 * 2 ** ((p2 - 69.0) / 12.0)), 1),
                    "jump_cents": round(float(abs(diff) * 100.0), 1),
                    "transition_ms": round(transition_ms, 1),
                    "near_semitone": bool(near_int),
                })
    snap_ratio = float(snap_count / max(1, plat_transitions))

    # 3) 评分（0–100 修音痕迹指数）
    q_frac = _clip01((frac10 - 0.45) / 0.45)
    q_std = _clip01((16.0 - resid_std) / 13.0)
    q_R = _clip01((circular_R - 0.78) / 0.20)
    q_precision = 0.45 * q_frac + 0.30 * q_std + 0.25 * q_R
    comp_quant = 42.0 * q_precision

    p_frac = _clip01((flat_fraction - 0.12) / 0.43)
    p_len = _clip01((longest_flat_ms - 150.0) / 650.0)
    comp_plateau = 28.0 * (0.65 * p_frac + 0.35 * p_len)

    if snap_count >= 2:
        comp_snap = 22.0 * _clip01((snap_ratio - 0.10) / 0.50) * _clip01(snap_count / 3.0)
    else:
        comp_snap = 0.0

    comp_vib = 0.0
    if sustained_notes >= 3 and vibrato_ratio is not None and p_frac > 0.35:
        comp_vib = 8.0 * _clip01((0.35 - vibrato_ratio) / 0.35) * _clip01(p_frac)

    raw_score = comp_quant + comp_plateau + comp_snap + comp_vib
    score = float(max(0.0, min(100.0, raw_score)))

    insufficient = []
    if valid_duration < 2.5:
        insufficient.append(f"有效浊音仅 {valid_duration:.1f} s（建议 ≥ 2.5 s）")
    if pitch_range < 1.5 and valid_duration < 8.0:
        insufficient.append(f"音高起伏仅 {pitch_range:.1f} 个半音，统计支撑偏弱")
    if insufficient:
        score = min(score, 48.0)
        verdict = "inconclusive"
        label = "修音证据不足"
    elif score >= 70.0:
        verdict = "likely_corrected"
        label = "高度疑似修音"
    elif score >= 50.0:
        verdict = "possible"
        label = "疑似修音"
    elif score >= 30.0:
        verdict = "weak"
        label = "修音痕迹偏弱 / 不确定"
    else:
        verdict = "unlikely"
        label = "未发现明显修音痕迹"

    # 置信度：证据量（voiced 时长、占比、平台数、音高范围、谐波清晰度）
    seg_quality = _peak_f0_quality(y_proc, sr)
    conf = (
        18.0
        + 32.0 * _clip01(valid_duration / 12.0)
        + 14.0 * _clip01(voiced_ratio / 0.35)
        + 14.0 * _clip01(len(plat_runs) / 10.0)
        + 10.0 * _clip01(pitch_range / 7.0)
        + 10.0 * _clip01((seg_quality - 3.0) / 12.0)
    )
    if insufficient:
        conf -= 12.0
    conf = float(max(18.0, min(95.0, conf)))
    conf_label = "高" if conf >= 75 else ("中" if conf >= 55 else "低")

    # 4) 证据链
    for_corrected: list[dict[str, str]] = []
    against: list[dict[str, str]] = []
    if comp_quant >= 14.0:
        for_corrected.append({
            "title": "半音量化残差高度集中",
            "detail": f"校正全局音准偏移（{offset_semitones * 100:+.1f} 音分）后，|残差| ≤ 10 音分的浊音帧占 {frac10 * 100:.0f}%，残差标准差 {resid_std:.1f} 音分、圆集中度 R={circular_R:.3f}。连续音高被吸附到离散半音网格时残差分布会显著收窄（本机合成自然颤音对照样本：39%、σ 19.5 音分、R 0.47）。",
        })
    elif frac10 >= 0.62 and resid_std <= 12.0:
        for_corrected.append({
            "title": "音高偏近半音网格",
            "detail": f"|残差| ≤ 10 音分占 {frac10 * 100:.0f}%、残差标准差 {resid_std:.1f} 音分，存在一定量化倾向，但尚未达到硬修音的集中程度。",
        })
    if comp_plateau >= 16.0:
        for_corrected.append({
            "title": "音高被拉成水平平台",
            "detail": f"经 5 帧中值平滑后，70 ms 滚动窗口内音高标准差 ≤ {FLAT_STD_CENTS} 音分的帧占 {flat_fraction * 100:.0f}%（最长连续平台 {longest_flat_ms:.0f} ms，共 {len(plat_runs)} 个 ≥60 ms 平台），说明持续音几乎没有自然颤音/微抖动；平台内部去趋势后的细微波动 RMS 仅 {detrended_std:.1f} 音分。",
        })
    if comp_snap >= 8.0:
        for_corrected.append({
            "title": "平台之间出现阶梯式瞬跳",
            "detail": f"共检出 {snap_count} 次平台间跳变，其中 {snap_count}/{max(1, plat_transitions)}（{snap_ratio * 100:.0f}%）在原始 F0 轨迹上的 15%→85% 过渡时长 ≤55 ms，跳变幅度中位约 {np.median([e['jump_cents'] for e in snap_events]) if snap_events else 0:.0f} 音分；自然滑音通常需要 80–200 ms 连续过渡（本机合成自然滑音对照为 60–70 ms 的 70% 过渡段，合成硬修音为 10–40 ms）。",
        })
    if comp_vib >= 3.0:
        for_corrected.append({
            "title": "持续音颤音缺失",
            "detail": f"检出 {sustained_notes} 个 ≥350 ms 持续音，其中仅 {vibrato_notes} 个（{0 if vibrato_ratio is None else round(vibrato_ratio * 100)}%）保留 4–8 Hz 的可测颤音，和平台化/量化结果一致。",
        })

    if frac10 < 0.60:
        against.append({
            "title": "音高没有紧贴半音网格",
            "detail": f"|残差| ≤ 10 音分仅 {frac10 * 100:.0f}%，残差标准差 {resid_std:.1f} 音分、圆集中度 R={circular_R:.3f}，更像连续滑动的自然音高（或未使用半音吸附的轻修音）。",
        })
    if flat_fraction < 0.45:
        against.append({
            "title": "音高轨迹保留连续波动",
            "detail": f"平台帧占比仅 {flat_fraction * 100:.0f}%（最长平台 {longest_flat_ms:.0f} ms），平滑后的 F0 轨迹未出现大面积水平拉平；平台内去趋势后的细微波动 RMS 为 {detrended_std:.1f} 音分，颤音/滑音等连续调制未被消除。",
        })
    if snap_count < 2:
        against.append({
            "title": "未检出阶梯式硬跳变",
            "detail": f"平台间瞬跳事件 {snap_count} 次（≤55 ms 的阶梯跳变），不符合强 Auto-Tune 的阶梯特征。",
        })
    if vibrato_ratio is not None and vibrato_ratio >= 0.35:
        against.append({
            "title": "持续音保留可测颤音",
            "detail": f"{sustained_notes} 个持续音中有 {vibrato_notes} 个（{vibrato_ratio * 100:.0f}%）存在 4–8 Hz 颤音，是自然演唱/轻修音的支持证据。",
        })

    caveats = [
        "修音检测基于 F0 轨迹统计，不依赖生成模型指纹；高分说明「存在音高校正痕迹」，不能区分 Auto-Tune、Melodyne 逐音校准、电音效果器或刻意唱准。",
        "清唱、颤音极少、长音极稳的歌手可能触发平台/量化指标；强混响、和声、伴奏或人声分离伪影会降低可靠度；清唱本身不等于真唱（AI 也能生成干声或去除伴奏）。",
        "目前用「自然颤音/滑音」与「半音网格吸附」合成工程样本做指标校准，尚未在带版权标注的修音歌曲数据集上评测；分数为筛查参考，不构成司法或专业听审结论。",
    ]
    if content_type == "song" and source == "vocals":
        caveats.append("本结果分析的是 Demucs 分离出的人声轨；分离算法可能引入细微音高抖动，但与半音量化无关。")
    if insufficient:
        caveats.append("支撑不足：" + "；".join(insufficient) + "。")

    if verdict == "likely_corrected":
        headline = f"高度疑似修音（修音痕迹指数 {score:.0f}/100）"
        summary = (
            f"检出明显的半音量化与平台阶梯特征：{frac10 * 100:.0f}% 的浊音帧落在半音目标 ±10 音分内（残差标准差 {resid_std:.1f} 音分），"
            f"平台帧占 {flat_fraction * 100:.0f}%（最长 {longest_flat_ms:.0f} ms），{snap_count} 次平台间跳变中 {snap_ratio * 100:.0f}% 在 55 ms 内完成。"
            f"这些特征组合更符合硬修音（音高吸附到半音网格）而非自然演唱。"
        )
    elif verdict == "possible":
        headline = f"疑似修音（修音痕迹指数 {score:.0f}/100）"
        summary = (
            f"部分指标达到修音特征：|残差| ≤ 10 音分占 {frac10 * 100:.0f}%，平台帧占 {flat_fraction * 100:.0f}%（最长 {longest_flat_ms:.0f} ms），"
            f"平台间瞬跳 {snap_count} 次。建议结合原始录音复核；不要把 AI 生成或去伴奏后的清唱当作真人证据。"
        )
    elif verdict == "weak":
        headline = f"修音痕迹偏弱 / 不确定（指数 {score:.0f}/100）"
        summary = (
            f"量化残差与平台指标较弱或互相矛盾：|残差| ≤ 10 音分占 {frac10 * 100:.0f}%，平台帧占 {flat_fraction * 100:.0f}%，"
            f"颤音保留情况为 {'无法评估' if vibrato_ratio is None else str(round(vibrato_ratio * 100)) + '%'}。未见足够强的修音证据。"
        )
    elif verdict == "inconclusive":
        headline = f"修音证据不足（指数 {score:.0f}/100）"
        summary = "有效浊音或音高变化不足，无法可靠判断是否修音：" + "；".join(insufficient) + "。"
    else:
        headline = f"未发现明显修音痕迹（指数 {score:.0f}/100）"
        summary = (
            f"音高轨迹保留自然波动：|残差| ≤ 10 音分仅 {frac10 * 100:.0f}%（残差标准差 {resid_std:.1f} 音分），"
            f"平台帧占 {flat_fraction * 100:.0f}%，平台间瞬跳 {snap_count} 次"
            + (f"；{sustained_notes} 个持续音中 {vibrato_notes} 个保留可测颤音。" if vibrato_ratio is not None else "。")
        )

    # 5) 组件明细与指标卡
    components = [
        {
            "key": "quantization", "name": "半音量化紧致度", "score": round(comp_quant, 1), "max": 42,
            "detail": f"|残差|≤10 音分 {frac10 * 100:.0f}% · σ={resid_std:.1f} 音分 · R={circular_R:.3f}",
        },
        {
            "key": "plateau", "name": "音高平台化", "score": round(comp_plateau, 1), "max": 28,
            "detail": f"平台帧 {flat_fraction * 100:.0f}% · 最长 {longest_flat_ms:.0f} ms",
        },
        {
            "key": "snap", "name": "阶梯式瞬跳", "score": round(comp_snap, 1), "max": 22,
            "detail": f"{snap_count} 次瞬跳 / {plat_transitions} 次平台切换（瞬跳占比 {snap_ratio * 100:.0f}%）",
        },
        {
            "key": "vibrato", "name": "颤音缺失", "score": round(comp_vib, 1), "max": 8,
            "detail": ("无法评估（持续音不足 3 个）" if vibrato_ratio is None
                       else f"{sustained_notes} 个持续音中 {vibrato_notes} 个有颤音（{vibrato_ratio * 100:.0f}%）"),
        },
    ]
    metrics = {
        "analysis_seconds": round(total_duration, 2),
        "voiced_seconds": round(valid_duration, 2),
        "voiced_ratio": round(voiced_ratio, 3),
        "f0_median_hz": round(f0_median, 1),
        "pitch_range_semitones": round(pitch_range, 2),
        "pitch_offset_cents": round(offset_semitones * 100.0, 1),
        "residual_median_abs_cents": round(resid_med, 2),
        "residual_std_cents": round(resid_std, 2),
        "residual_mean_cents": round(float(np.mean(cents)), 2),
        "frac_within_10c": round(frac10, 4),
        "frac_within_15c": round(frac15, 4),
        "frac_within_20c": round(frac20, 4),
        "circular_R": round(circular_R, 4),
        "flat_fraction": round(flat_fraction, 4),
        "longest_flat_ms": round(longest_flat_ms, 1),
        "plateau_notes": len(plat_runs),
        "plateau_transitions": plat_transitions,
        "snap_events_count": snap_count,
        "snap_ratio": round(snap_ratio, 4),
        "sustained_notes": sustained_notes,
        "vibrato_notes": vibrato_notes,
        "vibrato_ratio": None if vibrato_ratio is None else round(vibrato_ratio, 4),
        "detrended_pitch_std_cents": round(detrended_std, 2),
        "frame_hop_ms": round(hop_s * 1000.0, 1),
    }
    metrics_cards = [
        {"label": "有效浊音", "value": f"{valid_duration:.1f} s / {total_duration:.1f} s（{voiced_ratio * 100:.0f}%）", "hint": f"中位 F0 {f0_median:.0f} Hz · 音域 {pitch_range:.1f} 个半音"},
        {"label": "半音残差", "value": f"中位 {resid_med:.1f} 音分 · σ {resid_std:.1f} 音分", "hint": f"校正全局偏移 {offset_semitones * 100:+.1f} 音分；≤10 音分帧 {frac10 * 100:.0f}% · 圆集中度 R={circular_R:.3f}"},
        {"label": "水平平台", "value": f"占浊音帧 {flat_fraction * 100:.0f}% · 最长 {longest_flat_ms:.0f} ms", "hint": "F0 经 5 帧中值 + 3 帧均值平滑后，70 ms 滚动窗内音高标准差 ≤5.5 音分；自然颤音会打断平台"},
        {"label": "阶梯瞬跳", "value": f"{snap_count} 次（{snap_ratio * 100:.0f}% 的平台切换 ≤55 ms）", "hint": f"共 {len(plat_runs)} 个 ≥60 ms 平台；自然滑音通常 80–200 ms 连续过渡"},
        {"label": "颤音保留", "value": ("持续音不足 3 个" if vibrato_ratio is None else f"{vibrato_notes}/{sustained_notes} 个持续音（{vibrato_ratio * 100:.0f}%）"), "hint": "≥350 ms 持续音中检出 4–8 Hz、12–95 音分周期性调制"},
    ]

    # 6) F0 轮廓（最多 600 点，保留 10–20 ms 分辨率）
    stride = max(1, int(math.ceil(m / 600.0)))
    contour: list[list[float | None]] = []
    t_base = start_frame * hop_s
    for i in range(0, m, stride):
        j = min(m, i + stride)
        seg = midi[i:j]
        ok = np.isfinite(seg)
        t = round(t_base + ((i + (j - i - 1) / 2.0) * hop_s), 2)
        if ok.any():
            contour.append([t, round(float(np.median(seg[ok])), 3)])
        else:
            contour.append([t, None])

    # 7) 人声生理约束筛查（跨音区音色统一度 / 大动态下音色统一 / 音高—力量耦合 / 气口充分性）
    # 与修音检测复用同一套 F0/RMS/浊音帧；只作可解释旁证，不直接改综合概率。
    try:
        physiology = analyze_vocal_physiology(
            y_proc, sr, smooth_midi, voiced2, rms2, hop_s,
            content_type=content_type, source=source,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("physiology analysis failed: %s", e)
        physiology = physiology_unavailable(f"生理约束分析失败：{type(e).__name__}: {e}", content_type=content_type, source=source)

    return {
        "available": True,
        "applicable": True,
        "verdict": verdict,
        "label": label,
        "headline": headline,
        "summary": summary,
        "score": round(score, 1),
        "confidence": {"score": round(conf, 1), "label": conf_label},
        "components": components,
        "metrics": metrics,
        "metrics_cards": metrics_cards,
        "histogram": {
            "centers": [round(float(c), 1) for c in centers],
            "counts": [int(x) for x in hist],
            "counts_pct": [round(float(x), 2) for x in hist_pct],
            "n_voiced": int(len(cents)),
        },
        "contour": contour,
        "contour_start_s": round(t_base, 2),
        "snap_events": snap_events,
        "explanation": {
            "for_corrected": for_corrected,
            "against": against,
            "caveats": caveats,
        },
        "source": source,
        "content_type": content_type,
        "tracker": tracker,
        "analysis_seconds": round(time.time() - t0, 2),
        "physiology": physiology,
    }