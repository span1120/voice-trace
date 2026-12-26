"""多声源旁证：同时双声重叠 + 无气口极速双音色交替（Multi-voice / Dual-source cues）。

科学假设（可反驳、仅作旁证）：
- 正常单人演唱在同一时刻通常只有一条独立基频（一个声带振动源）。即使有强泛音、
  假声、咽音或混响，泛音频率也是基频的整数倍（2×、3×…）。如果在一段持续浊音里，
  扣除主基频全部整数泛音后，仍存在**另一组非整数倍关系、连续 ≥0.30 s 的独立谐波
  序列**，就提示声轨里同时叠进了第二个人声或第二套合成声线。
- 正常单人连续换气/发声时，不同音区、元音或音色之间通常有滑音、辅音或至少一次
  可测的呼吸/清音间隙；如果在一段连续浊音（内部非浊音间隙 ≤50 ms）里，两个音色
  簇以 0.12–0.60 s 的极短片段反复 A↔B↔A↔B 交替 ≥3 次，且 MFCC 音色距离显著、
  簇内离散度低，就提示可能是两套声线被快速拼接，且没有给真人留出换气/换声时间。
- 两者都只是统计与信号层旁证：真实双人合唱、和声、叠唱、双轨叠录、和声垫音、
  呼麦/泛音唱法、真假声/头声快速交替（约德尔）、口技、极快花腔与角色音模仿都可能
  触发；MFCC 不是说话人识别，不能证明「一定是两个人」或「一定是 AI」。本模块不改写
  综合 AI 概率，只把可疑时间切片交给用户回放核对。
"""
from __future__ import annotations

import logging
import math
import time
from typing import Any

import numpy as np

log = logging.getLogger("voicetrace.multivoice")

MULTIVOICE_VERSION = 1
TARGET_SR = 16000

MULTIVOICE_THRESHOLDS: dict[str, float] = {
    # 通用
    "max_analysis_seconds": 60.0,
    "min_voiced_seconds": 2.5,
    "active_floor_abs_db": -42.0,
    "active_peak_drop_db": 38.0,
    # 同时双声重叠（主基频谐波抵消 + 残差谐波和）
    "dual_n_fft": 2048,
    "dual_hop": 160,
    "fmin_hz": 70.0,
    "fmax_hz": 1000.0,
    "dual_fmax_harmonic_hz": 3800.0,
    "dual_grid_steps_per_semitone": 4,
    "dual_primary_harmonics_mask": 12,
    "dual_primary_mask_ratio": 0.025,
    "dual_primary_mask_min_bins": 2,
    "dual_min_residual_frame_share": 0.05,
    "dual_hit_noise_ratio": 2.5,
    "dual_min_harmonic_share": 0.28,
    "dual_min_salience_ratio": 0.20,
    "dual_min_residual_noise_ratio": 3.0,
    "dual_min_harmonic_hits": 2,
    "dual_max_harmonics": 8,
    "dual_upward_harmonic_tol_st": 0.65,
    "dual_downward_harmonic_tol_st": 1.25,
    "dual_min_interval_st": 2.0,
    "dual_gap_bridge_frames": 8,
    "dual_min_seconds": 0.30,
    "dual_min_frame_fraction": 0.45,
    "dual_strong_min_seconds": 0.85,
    # 无气口极速双音色交替（局部 MFCC 2 聚类）
    "switch_n_fft": 512,
    "switch_n_mels": 48,
    "switch_mfcc_count": 13,
    "switch_mfcc_start": 2,
    "switch_smooth_frames": 7,
    "switch_gap_bridge_frames": 4,   # ≤40 ms 内部非浊音桥接，仍视作连续浊音
    "switch_max_internal_gap_ms": 50.0,
    "switch_window_seconds": 2.4,
    "switch_hop_seconds": 0.8,
    "switch_min_continuous_seconds": 1.4,
    "switch_min_window_active_frames": 120,
    "switch_min_cluster_distance": 1.25,
    "switch_max_within_spread": 0.72,
    "switch_min_run_seconds": 0.12,
    "switch_max_run_seconds": 0.60,
    "switch_min_runs": 4,
    "switch_peak_window_seconds": 2.2,
    "switch_peak_min_switches": 3,
    # 档位
    "weak_score": 58.0,
    "strong_score": 64.0,
    "natural_score": 42.0,
}

W_SIMULTANEOUS = 0.60
W_RAPID_SWITCH = 0.40
SWITCH_ONLY_CAP = 63.0
SWITCH_ONLY_GAIN = 0.85


def _clip01(x: float) -> float:
    return float(max(0.0, min(1.0, x)))


def multivoice_unavailable(reason: str, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "version": MULTIVOICE_VERSION,
        "verdict": "unavailable",
        "label": "多声源—双声重叠与极速换声：不可用",
        "tone": "neutral",
        "headline": "多声源（双声重叠/极速换声）分析不可用",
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


def _lowest_significant_f0(sp: np.ndarray, freqs: np.ndarray) -> float:
    """取 70–1000 Hz 内最低的显著谱峰作为主基频候选。

    不用自相关/YIN 的全局周期：五度、八度和声会让它们锁到共同次谐波
    （例如 200+300 Hz 被锁到 100 Hz），把两个人的谐波全当作同一个基频的泛音。
    """
    fb = freqs[(freqs >= 70.0) & (freqs <= 1000.0)]
    sb = sp[(freqs >= 70.0) & (freqs <= 1000.0)]
    if len(sb) < 5:
        return math.nan
    med = float(np.median(sb))
    mx = float(sb.max())
    if mx <= 0:
        return math.nan
    thr = max(3.0 * med, 0.10 * mx)
    loc = np.where((sb[1:-1] > sb[:-2]) & (sb[1:-1] >= sb[2:]) & (sb[1:-1] >= thr))[0] + 1
    if len(loc) == 0:
        return math.nan
    i = int(loc[0])
    a = math.log(float(sb[i - 1]) + 1e-12)
    b = math.log(float(sb[i]) + 1e-12)
    c = math.log(float(sb[i + 1]) + 1e-12)
    denom = a - 2.0 * b + c
    d = 0.5 * (a - c) / denom if abs(denom) > 1e-12 else 0.0
    d = max(-0.5, min(0.5, d))
    df = float(freqs[1] - freqs[0])
    return float(fb[i] + d * df)


def _detect_simultaneous_dual(y: np.ndarray, sr: int, th: dict[str, float]) -> dict[str, Any]:
    """检测同时存在的第二组独立谐波序列（双声重叠）。"""
    import librosa

    hop = int(th["dual_hop"])
    n_fft = int(th["dual_n_fft"])
    S = np.abs(librosa.stft(y, n_fft=n_fft, hop_length=hop, center=True))
    n = S.shape[1]
    freqs = librosa.fft_frequencies(sr=sr, n_fft=n_fft)
    nb = len(freqs)
    df = float(freqs[1] - freqs[0])
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=hop, center=True)[0]
    m = min(n, len(rms))
    S = S[:, :m]
    rms = rms[:m]
    n = m
    if n < 20:
        return {"applicable": False, "voiced_seconds": 0.0, "episodes": [], "dual_seconds": 0.0,
                "frames_total": 0, "dual_frames": 0}
    db = 20.0 * np.log10(rms + 1e-8)
    active = db > max(float(th["active_floor_abs_db"]), float(db.max()) - float(th["active_peak_drop_db"]))

    f0 = np.full(n, np.nan, dtype=float)
    for j in range(n):
        if active[j]:
            f0[j] = _lowest_significant_f0(S[:, j], freqs)
    f0_s = f0.copy()
    for j in range(n):
        w = f0_s[max(0, j - 2):min(n, j + 3)]
        w = w[np.isfinite(w)]
        if len(w) and (not np.isfinite(f0[j]) or abs(f0[j] - float(np.median(w))) > 4.0):
            f0[j] = float(np.median(w))

    fmin, fmax = float(th["fmin_hz"]), float(th["fmax_hz"])
    steps = int(round(12.0 * math.log2(fmax / fmin))) * int(th["dual_grid_steps_per_semitone"])
    cands = fmin * 2.0 ** (np.arange(0, steps + 1) / (12.0 * int(th["dual_grid_steps_per_semitone"])))
    hmax = int(th["dual_max_harmonics"])
    hnum = np.arange(1, hmax + 1, dtype=float)
    fh = cands[:, None] * hnum[None, :]
    hfreq_max = float(th["dual_fmax_harmonic_hz"])
    h_valid = fh <= min(hfreq_max, float(freqs[-1]))
    hb_mid = np.clip(np.rint(fh / df).astype(int), 0, nb - 1)
    hb_lo = np.clip(hb_mid - 1, 0, nb - 1)
    hb_hi = np.clip(hb_mid + 1, 0, nb - 1)
    h_weights = (0.85 ** (hnum - 1.0))[None, :] * h_valid.astype(float)
    band = (freqs >= fmin) & (freqs <= hfreq_max)

    is_dual = np.zeros(n, dtype=bool)
    f2_arr = np.full(n, np.nan, dtype=float)
    ratio_arr = np.zeros(n, dtype=float)
    share_arr = np.zeros(n, dtype=float)
    hits_arr = np.zeros(n, dtype=int)

    mask_ratio = float(th["dual_primary_mask_ratio"])
    mask_min_bins = float(th["dual_primary_mask_min_bins"])
    n_mask_harm = int(th["dual_primary_harmonics_mask"])
    hit_ratio = float(th["dual_hit_noise_ratio"])
    min_share = float(th["dual_min_harmonic_share"])
    min_sal_ratio = float(th["dual_min_salience_ratio"])
    min_noise_ratio = float(th["dual_min_residual_noise_ratio"])
    min_hits = int(th["dual_min_harmonic_hits"])
    up_tol = float(th["dual_upward_harmonic_tol_st"])
    down_tol = float(th["dual_downward_harmonic_tol_st"])
    min_int = float(th["dual_min_interval_st"])
    frac_min = float(th["dual_min_residual_frame_share"])
    harm_ratios_st = [12.0 * math.log2(h) for h in range(2, 9)]

    for j in range(n):
        f1 = float(f0[j])
        if not active[j] or not (65.0 < f1 < 1000.0):
            continue
        sp = S[:, j]
        res = sp.copy()
        mask = np.zeros(nb, dtype=bool)
        for h in range(1, n_mask_harm + 1):
            hf = h * f1
            if hf > hfreq_max:
                break
            bw = max(mask_min_bins * df, mask_ratio * hf)
            sel = np.abs(freqs - hf) <= bw
            res[sel] = 0.0
            mask |= sel
        resband = res[band]
        orig_sum = float(sp[band].sum())
        if orig_sum <= 0:
            continue
        res_sum = float(resband.sum())
        if res_sum < frac_min * orig_sum:
            continue
        resmed = float(np.median(resband)) + 1e-9

        p1_vals = []
        for h in range(1, 7):
            hf = h * f1
            if hf > hfreq_max:
                break
            b = int(round(hf / df))
            p1_vals.append(float(sp[max(0, b - 1):min(nb, b + 2)].max()))
        p1sal = float(np.mean(p1_vals)) if p1_vals else 0.0
        if p1sal <= 0:
            continue

        dist = 12.0 * np.log2(cands / f1)
        ad = np.abs(dist)
        allowed = ad >= min_int
        if not allowed.any():
            continue
        # 排除整数泛音关系（2×、3×…8×）：向上容差 0.65 半音，向下（次谐波）
        # 放宽到 1.25 半音，避免主基频估计误差 / 气泡音周期加倍被当成第二个人。
        tol = np.where(dist > 0, up_tol, down_tol)
        for hr in harm_ratios_st:
            allowed &= np.abs(ad - hr) >= tol
        if not allowed.any():
            continue

        vals = np.maximum(np.maximum(res[hb_lo], res[hb_mid]), res[hb_hi])  # (C, H)
        valid_h = h_valid & (~mask[hb_mid])
        vals_v = np.where(valid_h, vals, 0.0)
        w = h_weights * valid_h.astype(float)
        wsum = w.sum(axis=1)
        sal = np.where(wsum > 0.5, (vals_v * w).sum(axis=1) / np.maximum(wsum, 1e-9), 0.0)
        hit_mask = (vals_v > hit_ratio * resmed) & valid_h
        hits = hit_mask.sum(axis=1)
        cap = np.where(hit_mask, vals_v, 0.0).sum(axis=1)
        share = cap / (res_sum + 1e-9)
        ok = allowed & (wsum >= 1.0) & (hits >= min_hits) & (share >= min_share)
        if not ok.any():
            continue
        idx = int(np.argmax(np.where(ok, sal, -1.0)))
        if sal[idx] > min_noise_ratio * resmed and sal[idx] >= min_sal_ratio * p1sal:
            is_dual[j] = True
            f2_arr[j] = float(cands[idx])
            ratio_arr[j] = float(sal[idx] / (p1sal + 1e-9))
            share_arr[j] = float(share[idx])
            hits_arr[j] = int(hits[idx])

    # 连续片段 + 小空隙桥接，得到持续双声 episode
    ep_min_s = float(th["dual_min_seconds"])
    ep_min_frac = float(th["dual_min_frame_fraction"])
    bridge = int(th["dual_gap_bridge_frames"])
    episodes: list[dict[str, Any]] = []
    i = 0
    while i < n:
        if not is_dual[i]:
            i += 1
            continue
        a = i
        last = i
        while i < n:
            if is_dual[i]:
                last = i
            elif i - last > bridge:
                break
            i += 1
        b = last + 1
        dur = (b - a) * hop / sr
        frac = float(is_dual[a:b].mean())
        if dur < ep_min_s or frac < ep_min_frac:
            continue
        sel = is_dual[a:b]
        f1_med = float(np.nanmedian(f0[a:b][sel]))
        f2_med = float(np.nanmedian(f2_arr[a:b][sel]))
        interval_st = 12.0 * math.log2((f2_med + 1e-9) / (f1_med + 1e-9))
        share_med = float(np.nanmedian(share_arr[a:b][sel]))
        ratio_med = float(np.nanmedian(ratio_arr[a:b][sel]))
        hits_med = int(np.nanmedian(hits_arr[a:b][sel]))
        start = round(a * hop / sr, 2)
        end = round(b * hop / sr, 2)
        episodes.append({
            "kind": "dual_pitch",
            "start": start,
            "end": end,
            "duration": round(dur, 2),
            "frame_fraction": round(frac, 2),
            "f1_hz": round(f1_med, 1),
            "f2_hz": round(f2_med, 1),
            "interval_st": round(interval_st, 2),
            "harmonic_share": round(share_med, 2),
            "salience_ratio": round(ratio_med, 2),
            "harmonic_hits": hits_med,
            "frame_fraction": round(frac, 2),
            "time_range": [round(max(0.0, start - 0.15), 2), round(end + 0.25, 2)],
        })
    episodes.sort(key=lambda e: e["duration"], reverse=True)
    dual_seconds = round(sum(float(e["duration"]) for e in episodes), 2)
    voiced_seconds = round(float(active.sum()) * hop / sr, 2)
    return {
        "applicable": bool(voiced_seconds >= float(th["min_voiced_seconds"])),
        "voiced_seconds": voiced_seconds,
        "episodes": episodes[:12],
        "episode_count": len(episodes),
        "dual_seconds": dual_seconds,
        "frames_total": int(n),
        "dual_frames": int(is_dual.sum()),
        "active_frames": int(active.sum()),
    }


def _kmeans2(X: np.ndarray, iters: int = 20) -> tuple[np.ndarray, np.ndarray, float, float]:
    """确定性 2-means（PCA 第一主成分 20/80 分位初始化），返回均值、标签、簇间距 d、簇内离散度。"""
    X = np.asarray(X, dtype=float)
    if X.shape[0] < 8:
        lab = np.zeros(X.shape[0], dtype=int)
        return np.zeros((2, X.shape[1])), lab, 0.0, 1.0
    xc = X - X.mean(axis=0, keepdims=True)
    try:
        _, _, Vt = np.linalg.svd(xc, full_matrices=False)
        proj = xc @ Vt[0]
    except np.linalg.LinAlgError:
        proj = xc[:, 0]
    lo = X[proj <= np.percentile(proj, 20)]
    hi = X[proj >= np.percentile(proj, 80)]
    if len(lo) == 0 or len(hi) == 0:
        lab = (proj >= np.median(proj)).astype(int)
        c = np.stack([X[lab == 0].mean(axis=0), X[lab == 1].mean(axis=0)])
    else:
        c = np.stack([lo.mean(axis=0), hi.mean(axis=0)])
    lab = np.zeros(len(X), dtype=int)
    for _ in range(iters):
        dist = ((X[:, None, :] - c[None, :, :]) ** 2).sum(axis=2)
        lab = dist.argmin(axis=1)
        nc = np.stack([
            X[lab == k].mean(axis=0) if (lab == k).any() else c[k]
            for k in range(2)
        ])
        if np.allclose(nc, c):
            c = nc
            break
        c = nc
    D = max(1, X.shape[1])
    d = float(np.linalg.norm(c[1] - c[0]) / math.sqrt(D))
    within_parts = []
    for k in range(2):
        if (lab == k).any():
            within_parts.append(float(np.linalg.norm(X[lab == k] - c[k], axis=1).mean()) / math.sqrt(D))
    within = float(np.mean(within_parts)) if within_parts else 1.0
    return c, lab, d, within


def _majority_filter(labels: np.ndarray, k: int = 3) -> np.ndarray:
    if len(labels) < 3:
        return labels.copy()
    out = labels.copy()
    half = k // 2
    for i in range(len(labels)):
        w = labels[max(0, i - half):min(len(labels), i + half + 1)]
        out[i] = int(np.bincount(w, minlength=2).argmax())
    return out


def _rle_runs(labels: np.ndarray, frame_idx: np.ndarray, hop: int, sr: int) -> list[dict[str, Any]]:
    """把逐帧簇标签变成连续 run（带全局时间）。"""
    if len(labels) == 0:
        return []
    times = frame_idx.astype(float) * hop / sr
    out: list[dict[str, Any]] = []
    s = 0
    for t in range(1, len(labels) + 1):
        if t == len(labels) or labels[t] != labels[t - 1]:
            st_t = float(times[s])
            en_t = float(times[t - 1]) + hop / sr
            out.append({
                "state": int(labels[t - 1]),
                "a": int(s),
                "b": int(t),
                "start": st_t,
                "end": en_t,
                "dur": max(hop / sr, en_t - st_t),
            })
            s = t
    return out


def _peak_switches(boundaries: list[float], win_s: float) -> int:
    """任意长度 win_s 的时间窗内最多包含多少次状态切换边界。"""
    if not boundaries:
        return 0
    b = sorted(boundaries)
    best = 0
    j = 0
    for i in range(len(b)):
        while j < len(b) and b[j] < b[i] + win_s - 1e-9:
            j += 1
        best = max(best, j - i)
    return best


def _find_bursts(segs: list[dict[str, Any]], th: dict[str, float]) -> list[dict[str, Any]]:
    min_run = float(th["switch_min_run_seconds"])
    max_run = float(th["switch_max_run_seconds"])
    min_runs = int(th["switch_min_runs"])
    peak_win = float(th["switch_peak_window_seconds"])
    peak_min = int(th["switch_peak_min_switches"])
    bursts: list[dict[str, Any]] = []
    seq: list[dict[str, Any]] = []
    for seg in segs:
        if min_run <= float(seg["dur"]) <= max_run:
            seq.append(seg)
        else:
            if len(seq) >= min_runs:
                boundaries = [float(x["start"]) for x in seq[1:]]
                peak = _peak_switches(boundaries, peak_win)
                if peak >= peak_min:
                    bursts.append({
                        "start": float(seq[0]["start"]),
                        "end": float(seq[-1]["end"]),
                        "switches": len(seq) - 1,
                        "peak_switches": peak,
                        "median_run_s": float(np.median([float(x["dur"]) for x in seq])),
                        "runs": len(seq),
                    })
            seq = []
    if len(seq) >= min_runs:
        boundaries = [float(x["start"]) for x in seq[1:]]
        peak = _peak_switches(boundaries, peak_win)
        if peak >= peak_min:
            bursts.append({
                "start": float(seq[0]["start"]),
                "end": float(seq[-1]["end"]),
                "switches": len(seq) - 1,
                "peak_switches": peak,
                "median_run_s": float(np.median([float(x["dur"]) for x in seq])),
                "runs": len(seq),
            })
    return bursts


def _max_inactive_gap_ms(active: np.ndarray, a: int, b: int, hop: int, sr: int) -> float:
    frag = active[max(0, a):min(len(active), b)]
    if len(frag) == 0:
        return 0.0
    best = 0
    cur = 0
    for v in frag:
        if v:
            cur = 0
        else:
            cur += 1
            best = max(best, cur)
    return best * hop * 1000.0 / sr


def _detect_rapid_switch(
    y: np.ndarray,
    sr: int,
    th: dict[str, float],
    f0_yin: np.ndarray | None = None,
) -> dict[str, Any]:
    """检测连续浊音内两个 MFCC 音色簇的极短片段无气口反复交替。"""
    import librosa

    hop = 160
    n_fft = int(th["switch_n_fft"])
    rms = librosa.feature.rms(y=y, frame_length=1024, hop_length=hop, center=True)[0]
    mfcc = librosa.feature.mfcc(
        y=y, sr=sr, n_mfcc=int(th["switch_mfcc_count"]), n_fft=n_fft,
        hop_length=hop, n_mels=int(th["switch_n_mels"]), fmin=60.0, fmax=min(7600.0, sr / 2.0 - 100.0),
    )
    flat = librosa.feature.spectral_flatness(y=y, n_fft=n_fft, hop_length=hop)[0]
    n = min(len(rms), mfcc.shape[1], len(flat))
    rms = rms[:n]
    mfcc = mfcc[:, :n]
    flat = flat[:n]
    if f0_yin is None:
        f0_yin = librosa.yin(y, fmin=65.0, fmax=1000.0, sr=sr, frame_length=2048, hop_length=hop)
    f0_yin = np.asarray(f0_yin, dtype=float)[:n]
    n = min(n, len(f0_yin))
    rms, mfcc, flat, f0_yin = rms[:n], mfcc[:, :n], flat[:n], f0_yin[:n]
    db = 20.0 * np.log10(rms + 1e-8)
    active = (
        (db > max(float(th["active_floor_abs_db"]), float(db.max()) - float(th["active_peak_drop_db"])))
        & (flat < 0.35)
    )
    if int(active.sum()) < int(th["switch_min_window_active_frames"]):
        return {"applicable": False, "episodes": [], "total_switches": 0, "max_d": 0.0, "gap_frames": 0}

    smooth = int(th["switch_smooth_frames"])
    if smooth > 1:
        k = np.ones(smooth) / smooth
        pad = smooth // 2
        mf = mfcc[int(th["switch_mfcc_start"]):].T.copy()
        for d in range(mf.shape[1]):
            mf[:, d] = np.convolve(np.pad(mf[:, d], (pad, pad), mode="edge"), k, mode="valid")
    else:
        mf = mfcc[int(th["switch_mfcc_start"]):].T.copy()

    # 连续浊音段：内部非浊音 ≤4 帧（40 ms）桥接
    gap_bridge = int(th["switch_gap_bridge_frames"])
    min_cont = int(round(float(th["switch_min_continuous_seconds"]) * sr / hop))
    runs: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if not active[i]:
            i += 1
            continue
        a = i
        last = i
        gap = 0
        while i < n:
            if active[i]:
                last = i
                gap = 0
            else:
                gap += 1
                if gap > gap_bridge:
                    break
            i += 1
        if last - a + 1 >= min_cont:
            runs.append((a, last + 1))

    win_n = int(round(float(th["switch_window_seconds"]) * sr / hop))
    hop_n = max(1, int(round(float(th["switch_hop_seconds"]) * sr / hop)))
    min_active_win = int(th["switch_min_window_active_frames"])
    min_d = float(th["switch_min_cluster_distance"])
    max_within = float(th["switch_max_within_spread"])

    raw_candidates: list[dict[str, Any]] = []
    max_d_seen = 0.0

    for (ra, rb) in runs:
        run_len = rb - ra
        if run_len <= win_n + 20:
            starts = [ra]
        else:
            starts = []
            s = ra
            while s + win_n <= rb:
                starts.append(s)
                s += hop_n
            if starts[-1] != rb - win_n:
                starts.append(rb - win_n)
        for wa in starts:
            wb = min(rb, wa + win_n)
            idx = np.where(active[wa:wb])[0] + wa
            if len(idx) < min_active_win:
                continue
            X = mf[idx]
            mu = X.mean(axis=0, keepdims=True)
            sd = X.std(axis=0, keepdims=True) + 1e-6
            Xn = (X - mu) / sd
            _, lab, d, within = _kmeans2(Xn)
            max_d_seen = max(max_d_seen, d)
            if d < min_d or within > max_within:
                continue
            labs = _majority_filter(lab, 3)
            segs = _rle_runs(labs, idx, hop, sr)
            bursts = _find_bursts(segs, th)
            for bu in bursts:
                raw_candidates.append({
                    "start": bu["start"],
                    "end": bu["end"],
                    "d": d,
                    "within": within,
                })

    if not raw_candidates:
        return {
            "applicable": True, "episodes": [], "total_switches": 0,
            "max_d": round(max_d_seen, 2), "gap_frames": gap_bridge,
        }

    # 合并重叠窗口产生的同一段（只合并间隔 ≤0.04 s 的，避免跨气口）
    raw_candidates.sort(key=lambda x: x["start"])
    merged: list[list[float]] = []
    for c in raw_candidates:
        if not merged or c["start"] > merged[-1][1] + 0.04:
            merged.append([float(c["start"]), float(c["end"])])
        else:
            merged[-1][1] = max(merged[-1][1], float(c["end"]))

    refined: list[dict[str, Any]] = []
    for (s0, e0) in merged:
        ia = max(0, int(math.floor((s0 - 0.05) * sr / hop)))
        ib = min(n, int(math.ceil((e0 + 0.05) * sr / hop)))
        idx = np.where(active[ia:ib])[0] + ia
        if len(idx) < min_active_win:
            continue
        X = mf[idx]
        mu = X.mean(axis=0, keepdims=True)
        sd = X.std(axis=0, keepdims=True) + 1e-6
        Xn = (X - mu) / sd
        _, lab, d, within = _kmeans2(Xn)
        if d < min_d or within > max_within:
            continue
        labs = _majority_filter(lab, 3)
        segs = _rle_runs(labs, idx, hop, sr)
        # 只保留与该候选时间段有交集的短 run 序列，再找 peak ≥3 的最大 burst
        relevant = [
            sg for sg in segs
            if (sg["end"] >= s0 - 0.08 and sg["start"] <= e0 + 0.08)
        ]
        bursts = _find_bursts(relevant, th)
        if not bursts:
            continue
        bu = max(bursts, key=lambda b: (b["peak_switches"], b["switches"], b["end"] - b["start"]))
        estart, eend = float(bu["start"]), float(bu["end"])
        fa = max(0, int(round(estart * sr / hop)))
        fb = min(n, int(round(eend * sr / hop)) + 1)
        gap_ms = _max_inactive_gap_ms(active, fa, fb, hop, sr)
        if gap_ms > float(th["switch_max_internal_gap_ms"]) + 1e-6:
            continue
        # 提取该 burst 内的帧标签，计算音高差与同音高匹配音色距离
        in_burst = (idx * hop / sr >= estart - 1e-6) & (idx * hop / sr <= eend + 1e-6)
        b_idx = idx[in_burst]
        b_lab = labs[in_burst]
        b_X = Xn[in_burst]
        b_f0 = f0_yin[b_idx] if len(b_idx) else np.array([])
        pitch_ok = np.isfinite(b_f0) & (b_f0 > 65.0) & (b_f0 < 1000.0)
        med_f0 = [math.nan, math.nan]
        dmidi: float | None = None
        d_matched: float | None = None
        if pitch_ok.any():
            for k in (0, 1):
                vals = b_f0[pitch_ok & (b_lab == k)]
                if len(vals):
                    med_f0[k] = float(np.median(vals))
            if math.isfinite(med_f0[0]) and math.isfinite(med_f0[1]):
                dmidi = round(abs(12.0 * math.log2(med_f0[1] / med_f0[0])), 2)
            p_idx = np.where(pitch_ok)[0]
            m0 = [i for i in p_idx if b_lab[i] == 0]
            m1 = [i for i in p_idx if b_lab[i] == 1]
            if len(m0) >= 8 and len(m1) >= 8:
                f0a = b_f0[m0]
                f0b = b_f0[m1]
                matched_a: list[np.ndarray] = []
                matched_b: list[np.ndarray] = []
                for ii in m0:
                    jj = m1[int(np.argmin(np.abs(12.0 * np.log2(f0b / (b_f0[ii] + 1e-9))))) + 0]
                    if abs(12.0 * math.log2((b_f0[jj] + 1e-9) / (b_f0[ii] + 1e-9))) <= 1.0:
                        matched_a.append(b_X[ii])
                        matched_b.append(b_X[jj])
                if len(matched_a) >= 8 and len(matched_b) >= 8:
                    ca = np.mean(np.stack(matched_a), axis=0)
                    cb = np.mean(np.stack(matched_b), axis=0)
                    d_matched = round(float(np.linalg.norm(cb - ca) / math.sqrt(b_X.shape[1])), 2)
        start = round(estart, 2)
        end = round(eend, 2)
        refined.append({
            "kind": "rapid_switch",
            "start": start,
            "end": end,
            "duration": round(max(0.01, end - start), 2),
            "switches": int(bu["switches"]),
            "peak_switches": int(bu["peak_switches"]),
            "runs": int(bu["runs"]),
            "median_run_ms": int(round(float(bu["median_run_s"]) * 1000.0)),
            "cluster_distance": round(float(d), 2),
            "within_spread": round(float(within), 2),
            "pitch_matched_distance": d_matched,
            "register_gap_st": dmidi,
            "max_internal_gap_ms": int(round(gap_ms)),
            "time_range": [round(max(0.0, start - 0.20), 2), round(end + 0.30, 2)],
        })

    # 去重排序：若细化后两段有重叠（误差范围内），保留 peak 更高的
    refined.sort(key=lambda e: e["start"])
    final: list[dict[str, Any]] = []
    for e in refined:
        if final and e["start"] <= final[-1]["end"] + 0.02:
            if e["peak_switches"] > final[-1]["peak_switches"]:
                final[-1] = e
        else:
            final.append(e)
    final.sort(key=lambda e: (e["end"] - e["start"]), reverse=True)
    return {
        "applicable": True,
        "episodes": final[:8],
        "episode_count": len(final),
        "total_switches": int(sum(int(e["switches"]) for e in final)),
        "peak_switches": int(max([int(e["peak_switches"]) for e in final] or [0])),
        "max_d": round(float(max([float(e["cluster_distance"]) for e in final] or [max_d_seen])), 2),
        "gap_frames": gap_bridge,
    }


def _fmt_ranges(ranges: list[list[float]], limit: int = 4) -> str:
    parts = []
    for a, b in ranges[:limit]:
        parts.append(f"{float(a):.1f}–{float(b):.1f} s")
    return "、".join(parts) if parts else "见下方事件表"


def analyze_multivoice(
    audio: np.ndarray,
    sr: int = TARGET_SR,
    *,
    content_type: str = "music",
    source: str = "unknown",
    face_visible_hint: bool | None = None,
    thresholds: dict[str, float] | None = None,
) -> dict[str, Any]:
    """多声源（双声重叠/无气口极速换声）旁证分析。

    Parameters
    ----------
    audio : np.ndarray
        单声道音频；非 16 kHz 会重采样到 16 kHz。
    content_type : str
        仅用于记录上下文；本模块不按曲风改变阈值。
    source : str
        音轨来源（如 "vocals" 分离人声 / "mix" 混音）。
    face_visible_hint : bool | None
        可选弱上下文：画面是否持续检出主要人脸（不代表现场只有一人，无法排除画外和声/双人合唱）。
    """
    t0 = time.time()
    th = dict(MULTIVOICE_THRESHOLDS)
    if thresholds:
        th.update({k: float(v) for k, v in thresholds.items()})
    try:
        import librosa

        y = np.asarray(audio, dtype=np.float32).reshape(-1)
        if y.size == 0:
            return multivoice_unavailable("没有可分析的音频。", time.time() - t0)
        if sr != TARGET_SR:
            y = librosa.resample(y, orig_sr=int(sr), target_sr=TARGET_SR, res_type="soxr_hq").astype(np.float32)
            sr = TARGET_SR
        duration_total = len(y) / float(sr)
        max_s = float(th["max_analysis_seconds"])
        truncated = False
        if duration_total > max_s:
            y = y[: int(round(max_s * sr))]
            truncated = True
        duration = len(y) / float(sr)
        if duration < 2.0:
            return multivoice_unavailable("音频不足 2 秒，无法评估多声源/换声线索。", time.time() - t0)
        peak = float(np.max(np.abs(y))) if len(y) else 0.0
        if peak < 1e-4:
            return multivoice_unavailable("音频近乎静音，无法评估多声源/换声线索。", time.time() - t0)

        dual = _detect_simultaneous_dual(y, sr, th)
        f0_yin = librosa.yin(y, fmin=65.0, fmax=1000.0, sr=sr, frame_length=2048, hop_length=160)
        sw = _detect_rapid_switch(y, sr, th, f0_yin=f0_yin)
    except Exception as e:  # noqa: BLE001
        log.exception("multivoice analysis failed")
        return multivoice_unavailable(f"多声源分析异常：{type(e).__name__}: {e}", time.time() - t0)

    voiced_s = float(dual.get("voiced_seconds", 0.0))
    dual_eps: list[dict[str, Any]] = list(dual.get("episodes") or [])
    switch_eps: list[dict[str, Any]] = list(sw.get("episodes") or [])
    dual_ok = bool(dual.get("applicable")) and voiced_s >= float(th["min_voiced_seconds"])
    switch_ok = bool(sw.get("applicable")) and voiced_s >= float(th["min_voiced_seconds"])
    if not dual_ok and not switch_ok:
        out = multivoice_unavailable(
            f"有效浊音不足 {float(th['min_voiced_seconds']):.1f} 秒（{voiced_s:.1f} s），无法评估多声源/换声线索。",
            time.time() - t0,
        )
        out["metrics"] = {"voiced_seconds": round(voiced_s, 2), "source": source, "content_type": content_type}
        return out

    # ---------- 分项分数 ----------
    dual_present = len(dual_eps) > 0
    if dual_present:
        total_dual = float(dual.get("dual_seconds", 0.0))
        max_dur = max(float(e["duration"]) for e in dual_eps)
        max_share = max(float(e["harmonic_share"]) for e in dual_eps)
        n_dual = len(dual_eps)
        ev = _clip01(
            0.50 * min(1.0, total_dual / 1.0)
            + 0.20 * min(1.0, max_dur / 0.8)
            + 0.15 * min(1.0, max(0, n_dual - 1) / 2.0)
            + 0.15 * min(1.0, max_share / 0.35)
        )
        dual_score = 56.0 + 38.0 * ev
        # 短碎片（累计 <0.85 s）可能来自和声垫音、混响、伴奏或分离伪影，只给弱疑点、不直接判强
        if total_dual < float(th["dual_strong_min_seconds"]):
            dual_score = min(dual_score, 63.0)
        dual_level = "strong" if dual_score >= float(th["strong_score"]) else ("weak" if dual_score >= float(th["weak_score"]) else "normal")
    else:
        total_dual = 0.0
        max_dur = 0.0
        max_share = 0.0
        n_dual = 0
        ev = 0.0
        dual_score = 38.0
        dual_level = "natural"

    switch_present = len(switch_eps) > 0
    if switch_present:
        total_sw = int(sw.get("total_switches", 0))
        peak_sw = int(sw.get("peak_switches", 0))
        max_d = float(sw.get("max_d", 0.0))
        n_sw = len(switch_eps)
        ev_sw = _clip01(
            0.35 * min(1.0, total_sw / 6.0)
            + 0.25 * min(1.0, peak_sw / 5.0)
            + 0.25 * min(1.0, max(0.0, max_d - float(th["switch_min_cluster_distance"])) / 0.55)
            + 0.15 * min(1.0, n_sw / 2.0)
        )
        switch_score = 56.0 + 38.0 * ev_sw
        switch_level = "strong" if switch_score >= float(th["strong_score"]) else ("weak" if switch_score >= float(th["weak_score"]) else "normal")
    else:
        total_sw = 0
        peak_sw = 0
        max_d = float(sw.get("max_d", 0.0))
        n_sw = 0
        ev_sw = 0.0
        switch_score = 38.0
        switch_level = "natural"

    weak_th = float(th["weak_score"])
    strong_th = float(th["strong_score"])
    natural_th = float(th["natural_score"])

    # ---------- 综合（只合并“实际检出”的分项；未检出项不当作反证去拉低另一项） ----------
    if not dual_present and not switch_present:
        score = 38.0
        score_weights: dict[str, float] = {}
    elif dual_present and switch_present:
        score = W_SIMULTANEOUS * dual_score + W_RAPID_SWITCH * switch_score
        score_weights = {"dual_pitch": W_SIMULTANEOUS, "rapid_switch": W_RAPID_SWITCH}
    elif dual_present:
        score = dual_score
        score_weights = {"dual_pitch": 1.0}
    else:
        score = min(SWITCH_ONLY_CAP, 50.0 + (switch_score - 50.0) * SWITCH_ONLY_GAIN)
        score_weights = {"rapid_switch": 1.0}
    score = float(np.clip(score, 5.0, 95.0))

    if score >= strong_th and dual_present:
        verdict, label, tone = "suspicious", "疑似多声源（双声重叠/极速换声·弱旁证）", "ai"
        if dual_present and switch_present:
            headline = f"同时检测到 {n_dual} 段双声重叠与 {total_sw} 次无气口极速双音色交替"
        else:
            headline = f"检测到 {n_dual} 段持续双声重叠（最长 {max_dur:.2f} s）"
    elif score >= weak_th:
        verdict, label, tone = "weak", "多声源迹象（弱疑点）", "ai_soft"
        if dual_present:
            headline = f"检测到局部双声重叠（{n_dual} 段，最长 {max_dur:.2f} s），需结合合唱/和声背景复核"
        else:
            headline = f"检测到 {total_sw} 次无气口极速双音色交替，可能提示拼接或快速换声"
    elif score <= natural_th:
        verdict, label, tone = "natural", "未见双声重叠或极速换声", "real"
        headline = "未检出同时双声重叠，也未见无气口极速双音色交替"
    else:
        verdict, label, tone = "normal", "多声源迹象处于常见范围", "neutral"
        headline = "多声源核查未见持续或高频异常"

    # ---------- 事件 & 时间范围 ----------
    events: list[dict[str, Any]] = []
    for e in dual_eps[:8]:
        events.append({
            "kind": "dual_pitch",
            "onset": e["start"],
            "end": e["end"],
            "time_range": e["time_range"],
            "label": f"同时双声重叠 {e['duration']:.2f} s",
            "detail": (
                f"主基频约 {e['f1_hz']:.1f} Hz、残余第二基频约 {e['f2_hz']:.1f} Hz，"
                f"音程 {e['interval_st']:+.1f} 半音（非整数泛音关系）；残差谐波占比 {e['harmonic_share']:.2f}，"
                f"谐波命中 {e['harmonic_hits']} 个。"
            ),
            "f1_hz": e["f1_hz"],
            "f2_hz": e["f2_hz"],
            "interval_st": e["interval_st"],
            "harmonic_share": e["harmonic_share"],
            "salience_ratio": e["salience_ratio"],
        })
    for e in switch_eps[:8]:
        extra = []
        if e.get("register_gap_st") is not None:
            extra.append(f"两簇主音高相差约 {e['register_gap_st']:.1f} 半音")
        if e.get("pitch_matched_distance") is not None:
            extra.append(f"同音高匹配音色距离 d={e['pitch_matched_distance']:.2f}")
        events.append({
            "kind": "rapid_switch",
            "onset": e["start"],
            "end": e["end"],
            "time_range": e["time_range"],
            "label": f"无气口极速双音色交替 {e['switches']} 次",
            "detail": (
                f"连续浊音 {e['duration']:.2f} s 内切换 {e['switches']} 次（2.2 s 窗内最多 {e['peak_switches']} 次），"
                f"单段中位 {e['median_run_ms']} ms，内部最长非浊音间隙 {e['max_internal_gap_ms']} ms；"
                f"MFCC 聚类距离 d={e['cluster_distance']:.2f}、簇内离散 {e['within_spread']:.2f}"
                + ("；" + "，".join(extra) if extra else "") + "。"
            ),
            "switches": e["switches"],
            "peak_switches": e["peak_switches"],
            "median_run_ms": e["median_run_ms"],
            "cluster_distance": e["cluster_distance"],
            "within_spread": e["within_spread"],
            "pitch_matched_distance": e.get("pitch_matched_distance"),
            "register_gap_st": e.get("register_gap_st"),
            "max_internal_gap_ms": e["max_internal_gap_ms"],
        })
    events.sort(key=lambda x: float(x["onset"]))
    events = events[:14]
    time_ranges: list[list[float]] = []
    for e in events:
        tr = e.get("time_range")
        if isinstance(tr, list) and len(tr) == 2:
            time_ranges.append([round(float(tr[0]), 2), round(float(tr[1]), 2)])

    # ---------- 证据 ----------
    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    if dual_present:
        top_dual = sorted(dual_eps, key=lambda x: float(x["duration"]), reverse=True)[:3]
        ranges = [e["time_range"] for e in top_dual]
        strongest = top_dual[0]
        strength = float(min(0.88, max(0.40, 0.35 + 0.55 * (dual_score - 50.0) / 40.0)))
        for_ai.append({
            "key": "simultaneous_dual_pitch",
            "title": f"同时双声重叠：{n_dual} 段、累计 {total_dual:.2f} s（主基频 + 非泛音第二基频）",
            "detail": (
                f"在扣除主基频的整数泛音后，仍检出持续 ≥0.30 s 的第二组独立谐波："
                f"最强片段 {strongest['start']:.2f}–{strongest['end']:.2f} s，"
                f"主基频约 {strongest['f1_hz']:.0f} Hz、第二基频约 {strongest['f2_hz']:.0f} Hz"
                f"（音程 {strongest['interval_st']:+.1f} 半音），残差谐波占比 {strongest['harmonic_share']:.2f}。"
                "正常单人同刻只能发出一条独立基频，这提示可能有第二个人声/合成声线同时叠入；"
                "但真实双人合唱、和声垫音、叠唱/双轨叠录也会出现双声，必须结合画面人数、分轨与原文件核对。"
            ),
            "strength": round(strength, 2),
            "time_ranges": ranges,
        })
    else:
        for_real.append({
            "key": "no_simultaneous_dual_pitch",
            "title": "未检出同时双声重叠（未见非泛音关系的第二组持续基频）",
            "detail": (
                "在当前分析时长内，扣除主基频泛音后未见持续 ≥0.30 s 的独立第二基频；"
                "这符合单人独唱/独白的常见情况。但同度齐唱、八度叠唱、轻和声、太弱的第二声线"
                "或混响/伴奏干扰下可能检不出，不能据此证明没有第二声源，更不能单独证明真人。"
            ),
            "strength": 0.30,
            "time_ranges": [],
        })
    if switch_present:
        top_sw = sorted(switch_eps, key=lambda x: int(x["switches"]), reverse=True)[:3]
        ranges = [e["time_range"] for e in top_sw]
        strongest = top_sw[0]
        strength = float(min(0.86, max(0.38, 0.32 + 0.50 * (switch_score - 50.0) / 40.0)))
        detail_extra = ""
        if strongest.get("pitch_matched_distance") is not None:
            detail_extra += f"；同音高匹配音色距离 d={strongest['pitch_matched_distance']:.2f}"
        if strongest.get("register_gap_st") is not None:
            detail_extra += f"；两簇中位音高相差 {strongest['register_gap_st']:.1f} 半音"
        for_ai.append({
            "key": "rapid_timbre_switching_without_breath",
            "title": (f"无气口极速双音色交替：{n_sw} 段、{total_sw} 次切换"
                      f"（2.2 s 内最多 {peak_sw} 次，MFCC 簇距 d={max_d:.2f}）"),
            "detail": (
                f"最强片段 {strongest['start']:.2f}–{strongest['end']:.2f} s：连续浊音内切换 "
                f"{strongest['switches']} 次，单段中位 {strongest['median_run_ms']} ms，"
                f"内部最长非浊音间隙 {strongest['max_internal_gap_ms']} ms，簇内离散 {strongest['within_spread']:.2f}"
                + detail_extra + "。"
                "这提示两套音色在极短间隔内反复切换且没有可测换气/停顿；但真人约德尔、真假声快速交替、"
                "口技/Beatbox、花腔与角色音模仿也可能做到，MFCC 不是说话人识别，不能据此认定是两个人或 AI。"
            ),
            "strength": round(strength, 2),
            "time_ranges": ranges,
        })
    else:
        for_real.append({
            "key": "no_rapid_timbre_switching",
            "title": "未检出无气口极短双音色反复交替",
            "detail": (
                "在连续浊音（内部非浊音 ≤50 ms）内未发现两个 MFCC 音色簇以 0.12–0.60 s 短段反复切换 ≥3 次。"
                "多数独唱都呈此结果；但演唱间隙有换气、第二声线隔着较长乐句交替、"
                "或音色差异较小的双人组合也可能检不出，不能单独证明真人。"
            ),
            "strength": 0.28,
            "time_ranges": [],
        })
    for_ai.sort(key=lambda x: float(x.get("strength", 0.0)), reverse=True)
    for_real.sort(key=lambda x: float(x.get("strength", 0.0)), reverse=True)

    # ---------- 摘要与边界 ----------
    comp_txt = []
    if dual_ok:
        if dual_present:
            comp_txt.append(
                f"同时双声重叠 {n_dual} 段、累计 {total_dual:.2f} s（最长 {max_dur:.2f} s，"
                f"最大残差谐波占比 {max_share:.2f}；分项 {dual_score:.0f}/100）"
            )
        else:
            comp_txt.append(f"未检出同时双声重叠（0 段；分项 {dual_score:.0f}/100）")
    if switch_ok:
        if switch_present:
            comp_txt.append(
                f"无气口极速双音色交替 {n_sw} 段、{total_sw} 次切换（2.2 s 内最多 {peak_sw} 次，"
                f"最大聚类距离 d={max_d:.2f}；分项 {switch_score:.0f}/100）"
            )
        else:
            comp_txt.append(f"未检出无气口极速双音色交替（0 段；分项 {switch_score:.0f}/100）")
    weight_txt = (
        "两项均检出：权重 同时双声重叠 60% + 极速换声 40%；"
        if (dual_present and switch_present)
        else ("仅检出同时双声重叠：按该分项出分；" if dual_present
              else ("仅检出极速换声：单模态向 50 收缩并封顶 63（弱疑点），不单独判强；" if switch_present
                    else "两项均未检出：按 38/100 的「未见异常」基线展示；"))
    )
    hint_txt = (
        "画面上下文：持续检出主要人脸（仅弱参考，无法判断现场人数，不能排除画外和声/双人合唱）。"
        if face_visible_hint else
        ("画面上下文：未见持续主要人脸或为纯音频，无法据此排除画外和声/双人合唱。" if face_visible_hint is False else "")
    )
    summary = (
        "；".join(comp_txt) + f"。多声源旁证指数 {score:.0f}/100（{label}；"
        f"50=中性，≥{weak_th:.0f} 弱疑点，≥{strong_th:.0f} 强疑点/弱旁证）。" + weight_txt + hint_txt
        + (" 音频超过 60 s，仅分析前 60 s。" if truncated else "")
        + " 本模块只作旁证、不改综合 AI 概率；真实双人合唱/和声/叠唱、呼麦、约德尔、口技与极快花腔都可触发，"
          "必须回放对应切片并核对画面人数与原始分轨。"
    )

    caveats = [
        "真实双人合唱、重唱、和声伴唱、叠唱/双轨叠录、和声垫音效果器、合唱团与背景人声都会产生“同时双声重叠”；"
        "它不能区分“AI 把两个人声同时生成/拼接”与“真实两个人同时唱”，必须结合画面人数、是否现场、有无和声伴奏与原始分轨判断。",
        "同度齐唱、八度叠唱（第二声线基频恰为主基频 2 倍/4 倍）与轻到低于残差阈值的第二声线会被本模块主动排除或漏检；"
        "伴奏、混响、失真、低码率、Demucs 分离伪影也会影响谐波残差读数。",
        "无气口极速双音色交替由 MFCC 2-means 聚类得到，不是说话人识别/声纹鉴定，不能证明“是两个人”："
        "同一人真假声/头声/胸声快速交替（约德尔）、角色音、口技/Beatbox、极快花腔、哭腔/笑腔颤音、"
        "强烈颤音与快速咬字都可能造成两个音色簇且没有长气口，从而误报；有换气/清音间隙（>50 ms）的切换本模块不视为“无气口”。",
        "呼麦/泛音唱法可让单人同时产生基频与高泛音；本模块排除了与主基频成 2–8 倍整数泛音关系的候选，"
        "因此典型持续呼麦多不会命中，但双音喉音、气泡音周期加倍或非典型泛音技巧仍有漏检/误判可能。",
        "同时双声重叠的判定门槛为工程设定：主基频为 70–1000 Hz 内最低显著谱峰，扣除其前 12 次泛音，"
        "第二基频需与主基频间隔 ≥2 半音、非整数泛音关系、至少 2 个残差谐波超过残差中位 2.5 倍、"
        "残差谐波占比 ≥0.28、显著度 ≥主基频 0.20 倍，且连续 ≥0.30 s（帧占比 ≥45%）才算一段。",
        "极速换声的判定门槛为工程设定：内部非浊音间隙 ≤50 ms 的连续浊音（至少 1.4 s）在 2.4 s 局部窗内做 MFCC(c3–c13) 2-means，"
        "要求簇距 d≥1.25、簇内离散 ≤0.72、单段持续 0.12–0.60 s、连续 ≥4 段（≥3 次切换）且 2.2 s 窗内最多切换 ≥3 次；"
        "参数尚未在大规模带标注双人/单人/多种唱法数据集上校准，误报与漏报均可能存在。",
        "本模块只分析前 60 s、16 kHz 单声道；长视频后半段、隔较长时间才交替的双声、轻声/气声或与伴奏融合的人声可能漏检。"
        "结果仅作可解释旁证，不改写综合 AI 概率与既有维度得分；请回放对应视频/音频切片，用耳朵与画面一起复核。",
    ]

    cards = [
        {
            "label": "同时双声重叠",
            "value": (f"{n_dual} 段 · 累计 {total_dual:.1f} s · 最长 {max_dur:.2f} s" if dual_present
                      else "未检出（0 段）"),
            "hint": ("扣除主基频 12 次整数泛音后，仍检出持续 ≥0.30 s 的非整数倍第二基频；"
                     "真实双人合唱/和声/叠唱也会出现，八度与同度叠唱检不出"),
        },
        {
            "label": "无气口极速双音色交替",
            "value": (f"{n_sw} 段 · {total_sw} 次切换 · 2.2 s 内最多 {peak_sw} 次" if switch_present
                      else "未检出（0 段）"),
            "hint": "连续浊音内非浊音间隙 ≤50 ms；单段 0.12–0.60 s、连续 ≥4 短段（≥3 次切换）；约德尔/口技/花腔可能误判",
        },
        {
            "label": "双音色聚类分离度",
            "value": f"d={float(sw.get('max_d', 0.0)):.2f}" if switch_ok else "不可用",
            "hint": "MFCC(c3–c13) 确定性 2-means 簇心距（按维均方根，z-score 后）；本段触发要求 d≥1.25 且簇内离散 ≤0.72",
        },
        {
            "label": "多声源旁证指数",
            "value": f"{score:.0f}/100 · {label}",
            "hint": (f"50=中性；≥{weak_th:.0f} 弱疑点；≥{strong_th:.0f} 强疑点（弱旁证）。"
                     "仅旁证不改综合概率；请回放事件表切片核对画面人数、和声与实际气口"),
        },
    ]

    components = []
    if dual_ok:
        components.append({
            "key": "simultaneous_dual_pitch",
            "name": "同时双声重叠",
            "weight": round(float(score_weights.get("dual_pitch", 0.0)), 3),
            "score": round(dual_score, 1),
            "level": dual_level,
            "headline": (f"{n_dual} 段持续双声重叠（累计 {total_dual:.2f} s）" if dual_present
                         else "未见非整数倍第二基频持续重叠"),
            "detail": ("主基频为最低显著谱峰；扣除前 12 次整数泛音后对 70–1000 Hz 候选做残差谐波和，"
                       "要求残差谐波占比 ≥0.28、至少 2 个谐波命中并持续 ≥0.30 s。"
                       "真实双人合唱/和声也会命中；同度齐唱与八度叠唱无法检出。"),
            "episodes": len(dual_eps),
            "evidence_seconds": round(total_dual, 2),
            "max_duration_seconds": round(max_dur, 2),
            "max_harmonic_share": round(max_share, 2),
        })
    if switch_ok:
        components.append({
            "key": "rapid_timbre_switching",
            "name": "无气口极速双音色交替",
            "weight": round(float(score_weights.get("rapid_switch", 0.0)), 3),
            "score": round(switch_score, 1),
            "level": switch_level,
            "headline": (f"{n_sw} 段 / {total_sw} 次极速双音色交替（2.2 s 内最多 {peak_sw} 次）" if switch_present
                         else "未见无气口极短双音色反复交替"),
            "detail": ("在非浊音 ≤50 ms 的连续浊音内用 MFCC(c3–c13) 做 2-means 聚类，"
                       "要求 d≥1.25、簇内离散 ≤0.72、单段 0.12–0.60 s、连续 ≥4 短段且在 2.2 s 内切换 ≥3 次。"
                       "同一人约德尔/真假声快切、口技、花腔、快速咬字可能误报。"),
            "episodes": len(switch_eps),
            "total_switches": int(total_sw),
            "peak_switches_2p2s": int(peak_sw),
            "max_cluster_distance": round(max_d, 2),
        })

    metrics = {
        "analyzed_seconds": round(duration, 2),
        "original_seconds": round(duration_total, 2),
        "truncated": bool(truncated),
        "voiced_seconds": round(voiced_s, 2),
        "active_frames": int(dual.get("active_frames", 0)),
        "dual_frames": int(dual.get("dual_frames", 0)),
        "face_visible_hint": (bool(face_visible_hint) if face_visible_hint is not None else None),
        "source": source,
        "content_type": content_type,
        "dual_pitch_applicable": bool(dual_ok),
        "dual_pitch_episodes": int(n_dual),
        "dual_pitch_seconds": round(total_dual, 2),
        "dual_pitch_longest_seconds": round(max_dur, 2),
        "dual_pitch_max_harmonic_share": round(max_share, 2),
        "dual_pitch_score": round(dual_score, 1),
        "rapid_switch_applicable": bool(switch_ok),
        "rapid_switch_episodes": int(n_sw),
        "rapid_switch_total_switches": int(total_sw),
        "rapid_switch_peak_switches_2p2s": int(peak_sw),
        "rapid_switch_max_cluster_distance": round(max_d, 2),
        "rapid_switch_score": round(switch_score, 1),
        "rapid_switch_gap_bridge_frames": int(sw.get("gap_frames", th["switch_gap_bridge_frames"])),
        "score_weights": score_weights,
        "thresholds": {
            "min_voiced_seconds": th["min_voiced_seconds"],
            "dual_min_harmonic_share": th["dual_min_harmonic_share"],
            "dual_min_seconds": th["dual_min_seconds"],
            "switch_min_cluster_distance": th["switch_min_cluster_distance"],
            "switch_max_within_spread": th["switch_max_within_spread"],
            "switch_min_run_seconds": th["switch_min_run_seconds"],
            "switch_max_run_seconds": th["switch_max_run_seconds"],
            "switch_max_internal_gap_ms": th["switch_max_internal_gap_ms"],
            "weak_score": weak_th,
            "strong_score": strong_th,
            "natural_score": natural_th,
        },
    }

    return {
        "available": True,
        "applicable": True,
        "version": MULTIVOICE_VERSION,
        "verdict": verdict,
        "label": label,
        "tone": tone,
        "headline": headline,
        "summary": summary,
        "score": round(score, 1),
        "components": components,
        "metrics": metrics,
        "metrics_cards": cards,
        "events": events,
        "time_ranges": time_ranges,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "elapsed_seconds": round(time.time() - t0, 2),
    }