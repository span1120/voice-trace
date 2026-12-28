"""同曲鉴定（Same-Song Reproduction Analysis）v1.15。

比较两段「同一首歌」的演唱/录音，回答两个问题：
1. 它们是否真的是同一首歌（和声轮廓 DTW 对齐 + 内容相似度）；
2. 两次演唱的细节是否「像同一个模板复现」——音高轨迹、节奏/起音、音色/共鸣、
   语气/动态、波形细节是否异常接近。

纯 numpy/scipy 实现（不依赖 librosa / torch / GPU），CI 可离线运行。
边界：本模块只给出「复现一致度」与同源/模板复现旁证，不直接输出「是 AI」的
概率；同一人同编曲、强修音、同一伴奏/混音与同一话筒都可能让真人重唱更相似。
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy.fft import dct
from scipy.signal import find_peaks

SAME_SONG_VERSION = 1
SS_SR = 16000
FRAME_FS = 100.0          # 10 ms 帧率（F0 / RMS / 起音）
CHROMA_FS = 10.0          # 100 ms 帧率（chroma / DTW）
MFCC_FS = 50.0            # 20 ms 帧率（MFCC / 音色）
MAX_COMPARE_SECONDS = 360.0
MAX_CHROMA_FRAMES = 4000
MAX_PITCH_FRAMES = 40000

# 判定阈值（工程校准，见 TECHNICAL_REPORT §5.18；不是准确率承诺）
SAME_SONG_CHROMA_MIN = 0.62       # 内容相似度 ≥62% 才认为可做同曲比较
NEAR_DUPLICATE_WAVE_CORR = 0.975  # 波形相关 ≥0.975 视为同一录音复制/重编码
SUSPICIOUS_SCORE_MIN = 85.0
SUSPICIOUS_PITCH_MIN = 88.0
SUSPICIOUS_TIMING_MIN = 82.0
SUSPICIOUS_TIMBRE_MIN = 80.0
SUSPICIOUS_DYNAMICS_MIN = 82.0
SIMILAR_SCORE_MIN = 65.0
WINDOW_SECONDS = 5.0
WINDOW_STEP_SECONDS = 2.5
MIN_TAKE_SECONDS = 3.0
MIN_VOICED_OVERLAP_SECONDS = 1.0

WEIGHTS = {
    "pitch": 0.32,
    "timing": 0.28,
    "timbre": 0.20,
    "dynamics": 0.12,
    "waveform": 0.08,
}

# 两次录音的情境条件（选填）。key 为规范化后的变化轴；label 供界面解释。
# (轴 key, 中文标签, 表单字段, 触发「发生变化」的取值)
CONTEXT_FIELDS = [
    ("device", "录音设备/话筒/声卡", "same_device", False),
    ("environment", "录音环境/噪声/混响", "same_environment", False),
    ("processing", "伴奏/混音/修音/压缩", "same_processing", False),
    ("body_state", "身体与嗓子状态（疲劳、感冒、咽喉不适等）", "body_state_changed", True),
    ("emotion", "情绪与演绎意图", "emotion_changed", True),
    ("time_gap", "两次相隔较久", "long_gap", True),
]


class SameSongError(RuntimeError):
    """输入不足或不适合做同曲比较。"""


# --------------------------------------------------------------------------- #
# 基础信号工具
# --------------------------------------------------------------------------- #
def _as_mono(x: np.ndarray) -> np.ndarray:
    a = np.asarray(x, dtype=np.float32)
    if a.ndim > 1:
        a = a.mean(axis=tuple(range(a.ndim - 1)))
    a = np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    if a.size == 0:
        raise SameSongError("输入音频为空")
    return a


def _rms_frames(x: np.ndarray, sr: int = SS_SR, win: int = 320, hop: int = 160) -> np.ndarray:
    """20 ms 窗 / 10 ms 步长的 RMS。"""
    if len(x) < win:
        x = np.pad(x, (0, win - len(x)))
    sw = np.lib.stride_tricks.sliding_window_view(np.pad(x, (win // 2, win // 2)), win)[::hop]
    sw = np.asarray(sw, dtype=np.float32)
    out = np.empty(len(sw), dtype=np.float32)
    step = 4000
    for s in range(0, len(sw), step):
        seg = sw[s:s + step]
        out[s:s + len(seg)] = np.sqrt(np.mean(seg.astype(np.float64) ** 2, axis=1) + 1e-12)
    return out


def trim_silence(x: np.ndarray, sr: int = SS_SR, pad_sec: float = 0.15) -> tuple[np.ndarray, float, float]:
    """裁掉首尾静音，返回 (裁剪后的音频, 起点秒, 终点秒)。"""
    x = _as_mono(x)
    rms = _rms_frames(x, sr)
    if rms.size == 0:
        return x, 0.0, len(x) / sr
    peak = float(np.percentile(rms, 98))
    if peak < 1e-5:
        return x, 0.0, len(x) / sr
    thr = max(4e-4, peak * 0.02)  # 约 -34 dB 相对峰值
    active = np.flatnonzero(rms >= thr)
    if active.size == 0:
        return x, 0.0, len(x) / sr
    start = max(0.0, active[0] / FRAME_FS - pad_sec)
    end = min(len(x) / sr, active[-1] / FRAME_FS + 0.05 + pad_sec)
    a = int(round(start * sr))
    b = int(round(end * sr))
    if b - a < int(0.5 * sr):
        return x, 0.0, len(x) / sr
    return x[a:b].copy(), start, end


def _normalize(x: np.ndarray) -> np.ndarray:
    a = x.astype(np.float64)
    a = a - a.mean()
    std = float(a.std())
    return (a / (std + 1e-12)).astype(np.float32)


def pearson(a: np.ndarray, b: np.ndarray) -> float | None:
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if a.size < 3 or b.size < 3:
        return None
    a = a - a.mean()
    b = b - b.mean()
    den = math.sqrt(float(np.sum(a * a)) * float(np.sum(b * b)))
    if den < 1e-12:
        return None
    return float(np.sum(a * b) / den)


def _exp_score(value: float, scale: float, power: float = 1.5) -> float:
    v = max(0.0, float(value))
    return float(100.0 * math.exp(-((v / max(1e-9, scale)) ** power)))


# --------------------------------------------------------------------------- #
# 波形级复制检测
# --------------------------------------------------------------------------- #
def waveform_correlation(xa: np.ndarray, xb: np.ndarray, sr: int = SS_SR, max_seconds: float = 30.0) -> dict[str, Any]:
    """裁静音后，在开头最多 30 s 内搜索全局时移并计算归一化互相关。

    只用于发现「同一录音复制 / 重编码」，不是用来比较两次普通演唱。
    """
    a = _as_mono(xa)[: int(max_seconds * sr)]
    b = _as_mono(xb)[: int(max_seconds * sr)]
    n = min(len(a), len(b))
    if n < int(0.5 * sr):
        return {"available": False, "max_corr": None, "lag_seconds": None, "reason": "有效波形不足 0.5 s"}
    a = _normalize(a[:n])
    b = _normalize(b[:n])
    # FFT 互相关：corr[k] = sum a[t] * b[t - lag]
    nfft = 1 << int(math.ceil(math.log2(2 * n - 1)))
    fa = np.fft.rfft(a, n=nfft)
    fb = np.fft.rfft(b, n=nfft)
    cc = np.fft.irfft(fa * np.conj(fb), n=nfft)
    # 只看 ±min(2s, n/4) 的 lag（取绝对最大相关；同录音重编码可能反相/正相）
    max_lag = min(int(2.0 * sr), n // 4)
    lags = np.arange(0, max_lag + 1)
    vals = np.concatenate([cc[:max_lag + 1], cc[-max_lag:]])
    lag_grid = np.concatenate([lags, -np.arange(max_lag, 0, -1)])
    idx = int(np.argmax(np.abs(vals)))
    lag = int(lag_grid[idx])
    # 在原始波形上按该 lag 对齐后计算精确相关
    if lag >= 0:
        aa = a[lag:]
        bb = b[:len(aa)]
    else:
        bb = b[-lag:]
        aa = a[:len(bb)]
    m = min(len(aa), len(bb))
    if m < int(0.3 * sr):
        return {"available": False, "max_corr": None, "lag_seconds": None, "reason": "对齐后重叠不足"}
    aa, bb = aa[:m], bb[:m]
    r = pearson(aa, bb)
    r = 0.0 if r is None else abs(float(r))
    return {
        "available": True,
        "max_corr": round(float(np.clip(r, 0.0, 1.0)), 4),
        "signed_corr": round(float(pearson(aa, bb) or 0.0), 4),
        "lag_seconds": round(lag / sr, 4),
        "compared_seconds": round(m / sr, 2),
    }


# --------------------------------------------------------------------------- #
# F0 归一化自相关（10 ms 步长，分块 FFT）
# --------------------------------------------------------------------------- #
def pitch_track(
    x: np.ndarray,
    sr: int = SS_SR,
    hop: int = 160,
    win: int = 1024,
    fmin: float = 65.0,
    fmax: float = 1000.0,
) -> dict[str, np.ndarray]:
    """返回 100 fps 的 f0（Hz，未浊音为 NaN）、voiced（bool）、rms（线性）。"""
    x = _as_mono(x)
    n = len(x)
    n_frames = min(n // hop + 1, MAX_PITCH_FRAMES)
    if n_frames <= 1:
        return {"f0": np.full(max(1, n_frames), np.nan, np.float32), "voiced": np.zeros(max(1, n_frames), bool), "rms": np.zeros(max(1, n_frames), np.float32)}
    xpad = np.pad(x, (win // 2, win // 2))
    sw = np.lib.stride_tricks.sliding_window_view(xpad, win)[::hop][:n_frames]
    f0 = np.full(n_frames, np.nan, dtype=np.float32)
    peak_score = np.zeros(n_frames, dtype=np.float32)
    rms = np.zeros(n_frames, dtype=np.float32)
    nfft = 1 << int(math.ceil(math.log2(2 * win)))
    tau_min = max(2, int(math.floor(sr / fmax)))
    tau_max = min(win // 2, int(math.ceil(sr / fmin)))
    taus = np.arange(tau_min, tau_max + 1)
    window = np.hanning(win).astype(np.float32)
    chunk = 1024
    for s in range(0, n_frames, chunk):
        e = min(n_frames, s + chunk)
        raw = np.asarray(sw[s:e], dtype=np.float32)
        rms[s:e] = np.sqrt(np.mean(raw.astype(np.float64) ** 2, axis=1) + 1e-12).astype(np.float32)
        frames = raw - raw.mean(axis=1, keepdims=True)
        frames = frames * window
        e2 = frames * frames
        total = np.cumsum(e2, axis=1)[:, -1:]
        head = np.cumsum(e2, axis=1)[:, win - 1 - taus]
        tail = total - np.where(taus > 0, np.cumsum(e2, axis=1)[:, taus - 1], 0.0)
        denom = np.sqrt(np.maximum(head * tail, 1e-18))
        spec = np.fft.rfft(frames, n=nfft, axis=1)
        acf = np.fft.irfft(spec.real ** 2 + spec.imag ** 2, n=nfft, axis=1)[:, :win]
        nacf = acf[:, taus] / denom
        idx = np.argmax(nacf, axis=1)
        best = nacf[np.arange(len(idx)), idx]
        peak_score[s:e] = best
        # 抛物线插值细化周期
        y0 = nacf[np.arange(len(idx)), np.clip(idx - 1, 0, len(taus) - 1)]
        y2 = nacf[np.arange(len(idx)), np.clip(idx + 1, 0, len(taus) - 1)]
        den = y0 - 2.0 * best + y2
        with np.errstate(divide="ignore", invalid="ignore"):
            delta = np.where(np.abs(den) > 1e-9, 0.5 * (y0 - y2) / np.where(np.abs(den) > 1e-9, den, 1.0), 0.0)
        delta = np.clip(delta, -0.5, 0.5)
        tau_est = taus[idx] + delta
        f0_chunk = sr / np.maximum(tau_est, 1e-6)
        f0[s:e] = f0_chunk.astype(np.float32)
    # 能量门限：不要被分离后残余底噪触发
    p95 = float(np.percentile(rms, 95)) if rms.size else 0.0
    energy_floor = max(0.0012, p95 * 0.035)
    voiced = (peak_score >= 0.48) & (rms >= energy_floor) & np.isfinite(f0) & (f0 >= fmin * 0.97) & (f0 <= fmax * 1.02)
    f0 = np.where(voiced, f0, np.nan).astype(np.float32)
    return {"f0": f0, "voiced": voiced, "rms": rms, "peak": peak_score}


# --------------------------------------------------------------------------- #
# 起音包络（谱通量，100 fps）
# --------------------------------------------------------------------------- #
def onset_envelope(x: np.ndarray, sr: int = SS_SR, hop: int = 160, win: int = 512) -> np.ndarray:
    x = _as_mono(x)
    n_frames = min(max(1, len(x) // hop + 1), MAX_PITCH_FRAMES)
    if n_frames <= 1:
        return np.zeros(n_frames, dtype=np.float32)
    xpad = np.pad(x, (win // 2, win // 2))
    sw = np.lib.stride_tricks.sliding_window_view(xpad, win)[::hop][:n_frames]
    w = np.hanning(win).astype(np.float32)
    out = np.zeros(n_frames, dtype=np.float32)
    prev = None
    chunk = 2048
    for s in range(0, n_frames, chunk):
        e = min(n_frames, s + chunk)
        frames = np.asarray(sw[s:e], dtype=np.float32) * w
        mag = np.abs(np.fft.rfft(frames, n=win, axis=1)).astype(np.float32)
        logmag = np.log1p(mag * 20.0)
        first = logmag[0:1] if prev is None else prev
        diff = np.diff(logmag, axis=0, prepend=first)
        out[s:e] = np.maximum(diff, 0.0).sum(axis=1).astype(np.float32)
        prev = logmag[-1:]
    ref = float(np.percentile(out, 95)) if out.size else 0.0
    if ref > 1e-8:
        out = out / ref
    return np.clip(out, 0.0, 4.0).astype(np.float32)


def detect_onsets(env: np.ndarray, fs: float = FRAME_FS, min_sep_sec: float = 0.12) -> np.ndarray:
    if env.size < 5:
        return np.zeros(0, dtype=int)
    # 轻度平滑，避免单帧毛刺
    sm = np.convolve(env.astype(np.float64), np.ones(3) / 3.0, mode="same")
    ref = float(np.percentile(sm, 95)) or 1.0
    sm = sm / ref
    peaks, _ = find_peaks(sm, height=0.18, prominence=0.10, distance=max(1, int(min_sep_sec * fs)))
    return peaks.astype(int)


# --------------------------------------------------------------------------- #
# Chroma（10 fps，4096 FFT）
# --------------------------------------------------------------------------- #
def chroma_track(x: np.ndarray, sr: int = SS_SR, hop: int = 1600, n_fft: int = 4096) -> np.ndarray:
    x = _as_mono(x)
    n_frames = len(x) // hop + 1
    if n_frames <= 0:
        return np.zeros((1, 12), dtype=np.float32)
    xpad = np.pad(x, (n_fft // 2, n_fft // 2))
    sw = np.lib.stride_tricks.sliding_window_view(xpad, n_fft)[::hop][:n_frames]
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    mask = (freqs >= 65.0) & (freqs <= 2000.0)
    bins = np.flatnonzero(mask)
    midi = 69.0 + 12.0 * np.log2(freqs[mask] / 440.0)
    pcs = np.mod(np.round(midi).astype(int), 12)
    out = np.zeros((n_frames, 12), dtype=np.float32)
    w = np.hanning(n_fft).astype(np.float32)
    chunk = 512
    for s in range(0, n_frames, chunk):
        e = min(n_frames, s + chunk)
        frames = np.asarray(sw[s:e], dtype=np.float32) * w
        mag = np.abs(np.fft.rfft(frames, n=n_fft, axis=1))[:, bins]
        # 比幅度更稳的是对数压缩后的幅度（避免大音量谐波支配）
        feat = np.log1p(mag * 50.0)
        mat = np.zeros((e - s, 12), dtype=np.float32)
        for k in range(12):
            mat[:, k] = feat[:, pcs == k].sum(axis=1)
        norm = np.linalg.norm(mat, axis=1, keepdims=True)
        mat = np.divide(mat, np.maximum(norm, 1e-6), out=np.zeros_like(mat), where=norm > 1e-5)
        out[s:e] = mat
    return out


def pitch_class_chroma(track: dict[str, np.ndarray], frames_per_bin: int = 10) -> np.ndarray:
    """由 100 fps 的 F0 轨迹生成 10 fps 的 12 维音级分布（旋律骨架）。

    与频谱 chroma 相比，音级序列直接来自基频，不会被人声谐波结构「染成」
    固定的三和弦分布，因而更适合判断两段是否唱的是同一条旋律。
    """
    f0 = track["f0"]
    n_out = max(1, len(f0) // frames_per_bin)
    out = np.zeros((n_out, 12), dtype=np.float32)
    need = max(2, frames_per_bin // 2)
    for k in range(n_out):
        seg = f0[k * frames_per_bin:(k + 1) * frames_per_bin]
        seg = seg[np.isfinite(seg)]
        if seg.size < need:
            continue
        midi = 69.0 + 12.0 * np.log2(seg.astype(np.float64) / 440.0)
        nearest = np.round(midi).astype(int)
        dev = np.abs(midi - nearest)
        weight = np.exp(-0.5 * (dev / 0.28) ** 2)
        pcs = np.mod(nearest, 12)
        vec = np.bincount(pcs, weights=weight, minlength=12).astype(np.float32)
        vec /= max(1e-6, float(np.linalg.norm(vec)))
        out[k] = vec
    return out


def _best_key_shift(ca: np.ndarray, cb: np.ndarray) -> tuple[int, float]:
    """寻找把 B 的 chroma 循环移位后与 A 平均 chroma 最一致的整体移调。"""
    ma = ca.mean(axis=0)
    mb = cb.mean(axis=0)
    na, nb = float(np.linalg.norm(ma)), float(np.linalg.norm(mb))
    if na < 1e-5 or nb < 1e-5:
        return 0, 0.0
    cos = [(float(np.dot(ma, np.roll(mb, s)) / (na * nb)), s) for s in range(12)]
    val, shift = max(cos, key=lambda t: t[0])
    return int(shift), val


# --------------------------------------------------------------------------- #
# DTW（带 Sakoe-Chiba 带宽；输入 10 fps chroma）
# --------------------------------------------------------------------------- #
def _chroma_cost(vec_a: np.ndarray, mat_b: np.ndarray, norm_a: float, norms_b: np.ndarray) -> np.ndarray:
    """逐帧 1−余弦距离；两侧均为静音（零向量）时记 0，一侧静音一侧有声记 1。"""
    az = norm_a < 1e-6
    bz = norms_b < 1e-6
    cos = (mat_b @ vec_a) / (max(norm_a, 1e-6) * np.maximum(norms_b, 1e-6))
    cost = 1.0 - np.clip(cos, -1.0, 1.0)
    cost = np.where(az & bz, 0.0, np.where(az | bz, 1.0, cost))
    return cost.astype(np.float64)


def dtw_chroma(ca: np.ndarray, cb: np.ndarray, band_fraction: float = 0.34) -> dict[str, Any]:
    ca = np.asarray(ca, dtype=np.float32)
    cb = np.asarray(cb, dtype=np.float32)
    n, m = len(ca), len(cb)
    if n == 0 or m == 0:
        raise SameSongError("chroma 特征为空")
    shift, mean_cos = _best_key_shift(ca, cb)
    cb_rot = np.roll(cb, shift, axis=1)
    na = np.linalg.norm(ca, axis=1).astype(np.float64)
    nb = np.linalg.norm(cb_rot, axis=1).astype(np.float64)
    if n == 1 or m == 1:
        path = [(0, j) for j in range(m)] if n == 1 else [(i, 0) for i in range(n)]
        cost = float(np.mean([_chroma_cost(ca[i], cb_rot[j:j + 1], na[i], nb[j:j + 1])[0] for i, j in path]))
        return {"path": path, "mean_cost": cost, "key_shift": shift, "key_mean_cos": mean_cos, "band": 0}
    band = max(30, int(band_fraction * max(n, m)), abs(n - m) + max(8, int(0.03 * max(n, m))))
    band = min(band, max(n, m))
    INF = 1e12
    prev = np.full(m, INF, dtype=np.float64)
    bp = np.zeros((n, m), dtype=np.uint8)
    for i in range(n):
        j0 = max(0, i - band)
        j1 = min(m - 1, i + band)
        js = np.arange(j0, j1 + 1)
        # local cost = 1 - cosine（零向量/静音已特殊处理）
        local = _chroma_cost(ca[i], cb_rot[js], na[i], nb[js])
        if i == 0:
            acc = 0.0
            for k, j in enumerate(js):
                acc += float(local[k])
                prev[j] = acc
                bp[0, j] = 0 if j == 0 else 3
            continue
        cur = np.full(m, INF, dtype=np.float64)
        # cur[j-1] 在同一行，prev[j-1]/prev[j] 在上一行；先左后对角/上，保证 tie 优先对角
        for k, j in enumerate(js):
            diag = prev[j - 1] if j > 0 else INF
            up = prev[j]
            left = cur[j - 1] if j > j0 else INF
            best = diag
            b = 1
            if up < best - 1e-12:
                best = up
                b = 2
            if left < best - 1e-12:
                best = left
                b = 3
            if not np.isfinite(best) or best >= INF:
                # 不可达
                cur[j] = INF
                continue
            cur[j] = best + float(local[k])
            bp[i, j] = b
        prev = cur
    if prev[m - 1] >= INF * 0.5:
        raise SameSongError("DTW 对齐失败：两段时长差异过大或内容无法对齐")
    # 回溯
    path: list[tuple[int, int]] = []
    i, j = n - 1, m - 1
    while True:
        path.append((i, j))
        if i == 0 and j == 0:
            break
        b = int(bp[i, j])
        if b == 1:
            i -= 1
            j -= 1
        elif b == 2:
            i -= 1
        elif b == 3:
            j -= 1
        else:
            break
    path.reverse()
    pa = np.asarray(path, dtype=np.int32)
    loc = np.array([_chroma_cost(ca[i], cb_rot[j:j + 1], na[i], nb[j:j + 1])[0] for i, j in path], dtype=np.float64)
    mean_cost = float(np.mean(loc))
    return {
        "path": path,
        "mean_cost": mean_cost,
        "key_shift": shift,
        "key_mean_cos": mean_cos,
        "band": band,
        "path_coverage_a": float(len(np.unique(pa[:, 0])) / n),
        "path_coverage_b": float(len(np.unique(pa[:, 1])) / m),
    }


def _warp_axes(path: list[tuple[int, int]], fps: float = CHROMA_FS) -> dict[str, np.ndarray]:
    """由 DTW 路径得到 A→B 与 B→A 的单调时间映射（单位秒，帧中心）。"""
    pa = np.asarray(path, dtype=np.float64)
    # A→B：对每个 A 帧取路径中 B 索引均值
    ua, inv, cnt = np.unique(pa[:, 0].astype(int), return_inverse=True, return_counts=True)
    b_mean = np.bincount(inv, weights=pa[:, 1]) / np.maximum(cnt, 1)
    ta = (ua + 0.5) / fps
    tb_for_a = (b_mean + 0.5) / fps
    # B→A
    ub, invb, cntb = np.unique(pa[:, 1].astype(int), return_inverse=True, return_counts=True)
    a_mean = np.bincount(invb, weights=pa[:, 0]) / np.maximum(cntb, 1)
    tb = (ub + 0.5) / fps
    ta_for_b = (a_mean + 0.5) / fps
    return {"ta": ta, "tb_for_a": tb_for_a, "tb": tb, "ta_for_b": ta_for_b}


def _warp_indices(t_query: np.ndarray, src_times: np.ndarray, dst_times: np.ndarray, fps: float, n_dst: int) -> np.ndarray:
    """把查询时间（以源帧率秒为单位）映射到目标特征数组的帧索引。"""
    t_mapped = np.interp(t_query, src_times, dst_times)
    idx = np.round(t_mapped * fps - 0.5).astype(np.int64)
    return np.clip(idx, 0, max(0, n_dst - 1))


# --------------------------------------------------------------------------- #
# MFCC（50 fps）
# --------------------------------------------------------------------------- #
def _mel_filterbank(sr: int, n_fft: int, n_mels: int = 40, fmin: float = 60.0, fmax: float = 7600.0) -> np.ndarray:
    def hz2mel(f: np.ndarray) -> np.ndarray:
        return 2595.0 * np.log10(1.0 + f / 700.0)

    def mel2hz(m: np.ndarray) -> np.ndarray:
        return 700.0 * (10.0 ** (m / 2595.0) - 1.0)

    mels = np.linspace(hz2mel(np.array([fmin]))[0], hz2mel(np.array([fmax]))[0], n_mels + 2)
    hz = mel2hz(mels)
    bins = np.floor((n_fft + 1) * hz / sr).astype(int)
    fb = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float32)
    for i in range(n_mels):
        l, c, r = bins[i], bins[i + 1], bins[i + 2]
        if c <= l or r <= c:
            continue
        fb[i, l:c] = (np.arange(l, c) - l) / max(1, (c - l))
        fb[i, c:r] = (r - np.arange(c, r)) / max(1, (r - c))
    return fb


def mfcc_track(x: np.ndarray, sr: int = SS_SR, hop: int = 320, n_fft: int = 1024) -> dict[str, np.ndarray]:
    """返回 50 fps 的 13 维 CMVN-MFCC 与 log2 谱质心。"""
    x = _as_mono(x)
    n_frames = len(x) // hop + 1
    if n_frames <= 1:
        return {
            "mfcc": np.zeros((max(1, n_frames), 13), dtype=np.float32),
            "centroid_log2": np.zeros(max(1, n_frames), dtype=np.float32),
            "frames": np.zeros(max(1, n_frames), dtype=np.float32),
        }
    xpad = np.pad(x, (n_fft // 2, n_fft // 2))
    sw = np.lib.stride_tricks.sliding_window_view(xpad, n_fft)[::hop][:n_frames]
    fb = _mel_filterbank(sr, n_fft)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    w = np.hanning(n_fft).astype(np.float32)
    mfcc = np.zeros((n_frames, 13), dtype=np.float32)
    centroid = np.zeros(n_frames, dtype=np.float32)
    rms = np.zeros(n_frames, dtype=np.float32)
    chunk = 1024
    for s in range(0, n_frames, chunk):
        e = min(n_frames, s + chunk)
        raw = np.asarray(sw[s:e], dtype=np.float32)
        rms[s:e] = np.sqrt(np.mean(raw.astype(np.float64) ** 2, axis=1) + 1e-12).astype(np.float32)
        frames = raw * w
        mag = np.abs(np.fft.rfft(frames, n=n_fft, axis=1)).astype(np.float32)
        mel = np.log(mag @ fb.T + 1e-6)
        c = dct(mel, type=2, axis=1, norm="ortho")[:, :13]
        mfcc[s:e] = c.astype(np.float32)
        total = mag.sum(axis=1) + 1e-9
        cent = (mag * freqs[None, :]).sum(axis=1) / total
        centroid[s:e] = np.log2(np.maximum(cent, 50.0)).astype(np.float32)
    # 通道归一化（CMVN）：去均值/除标准差，降低设备 EQ 与音量差影响
    mean = mfcc.mean(axis=0, keepdims=True)
    std = mfcc.std(axis=0, keepdims=True)
    mfcc = (mfcc - mean) / np.maximum(std, 1e-3)
    return {"mfcc": mfcc, "centroid_log2": centroid, "rms": rms}


# --------------------------------------------------------------------------- #
# 指标与判定
# --------------------------------------------------------------------------- #
def _round(v: Any, n: int = 2) -> Any:
    if v is None:
        return None
    if isinstance(v, (float, np.floating)):
        if not math.isfinite(float(v)):
            return None
        return round(float(v), n)
    if isinstance(v, (np.integer,)):
        return int(v)
    return v


def _score_from_cents(median_abs: float, p90_abs: float | None = None) -> float:
    # 以 0.7*中位残差 + 0.3*P90 残差作为「音高轨迹偏差」
    eff = 0.7 * median_abs + 0.3 * (p90_abs if p90_abs is not None else median_abs)
    return _exp_score(eff, scale=34.0, power=1.45)


def _local_window_metrics(
    t_a: np.ndarray,
    res_cents: np.ndarray | None,
    mfcc_diff: np.ndarray | None,
    dyn_diff_db: np.ndarray | None,
    active_mask: np.ndarray,
    ta_sec: np.ndarray,
    tb_for_a: np.ndarray,
    off_a: float,
    off_b: float,
    duration_a_active: float,
) -> list[dict[str, Any]]:
    windows: list[dict[str, Any]] = []
    if duration_a_active <= 2.0:
        return windows
    starts = np.arange(0.0, max(0.01, duration_a_active - 1.0), WINDOW_STEP_SECONDS)
    for idx, st in enumerate(starts):
        en = min(duration_a_active, st + WINDOW_SECONDS)
        if en - st < 1.5:
            continue
        m = (t_a >= st) & (t_a < en) & active_mask
        if m.sum() < 25:
            continue
        p_med = float(np.nanmedian(np.abs(res_cents[m]))) if res_cents is not None and np.isfinite(res_cents[m]).sum() >= 10 else None
        mdiff = None
        if mfcc_diff is not None:
            t_m = (np.arange(len(mfcc_diff)) + 0.5) / MFCC_FS
            mm = (t_m >= st) & (t_m < en) & np.isfinite(mfcc_diff)
            if mm.sum() >= 10:
                mdiff = float(np.median(np.abs(mfcc_diff[mm])))
        ddiff = float(np.nanmedian(np.abs(dyn_diff_db[m]))) if dyn_diff_db is not None and np.isfinite(dyn_diff_db[m]).sum() >= 10 else None
        pitch_s = _score_from_cents(p_med, p_med) if p_med is not None else None
        timbre_s = _exp_score(mdiff, scale=1.55, power=1.35) if mdiff is not None else None
        dyn_s = _exp_score(ddiff, scale=3.2, power=1.4) if ddiff is not None else None
        parts = [(pitch_s, 0.50), (timbre_s, 0.30), (dyn_s, 0.20)]
        avail = [(v, w) for v, w in parts if v is not None]
        if not avail:
            continue
        local = sum(v * w for v, w in avail) / sum(w for _, w in avail)
        b_st = float(np.interp(st, ta_sec, tb_for_a))
        b_en = float(np.interp(en, ta_sec, tb_for_a))
        windows.append({
            "index": idx + 1,
            "a_start": round(off_a + st, 2),
            "a_end": round(off_a + en, 2),
            "b_start": round(off_b + b_st, 2),
            "b_end": round(off_b + max(b_en, b_st + 0.2), 2),
            "local_similarity": round(float(local), 1),
            "pitch_dev_cents": round(p_med, 1) if p_med is not None else None,
            "mfcc_distance": round(mdiff, 3) if mdiff is not None else None,
            "rms_diff_db": round(ddiff, 2) if ddiff is not None else None,
            "frames": int(m.sum()),
        })
    return windows


def _assess_conditions(conditions: dict[str, Any] | None) -> dict[str, Any]:
    """把用户选填的两次录音条件规范化为「变化轴」。

    语义：对 same_device / same_environment / same_processing，False 表示「不同」；
    对 body_state_changed / emotion_changed / long_gap，True 表示「有变化」。
    未填（None）保持未知，不会被当作相同或不同。
    """
    cond = conditions if isinstance(conditions, dict) else {}
    axes: dict[str, Any] = {}
    changed_labels: list[str] = []
    same_labels: list[str] = []
    unknown_labels: list[str] = []
    for key, label, field, changed_value in CONTEXT_FIELDS:
        v = cond.get(field)
        if v is None:
            axes[key] = None
            unknown_labels.append(label)
            continue
        b = bool(v)
        axes[key] = (b == changed_value)
        if b == changed_value:
            changed_labels.append(label)
        else:
            same_labels.append(label)
    changed_count = len(changed_labels)
    same_count = len(same_labels)
    provided = bool(changed_count or same_count)
    if not provided:
        note = "未填写两次录音的条件差异。若两次相隔较久，通常会有设备、环境、情绪或嗓子状态变化；补填这些条件后，解释会更准确。"
    elif changed_count:
        note = "你提供的条件显示存在变化：" + "、".join(changed_labels) + "。情绪、疲惫、嗓子状态、设备与环境变化本就会让真人重唱出现明显差异；因此低一致度不能反推真人，而在这些条件变化下仍高度一致则更值得复核。"
    else:
        note = "你提供的条件显示两次录音的设备、环境、后期、身体状态与情绪基本一致。条件相近仍出现差异，更偏向独立表现；但 AI 换种子/换参数也能产生差异，不能只凭低分排除。"
    return {
        "provided": provided,
        "axes": axes,
        "changed_labels": changed_labels,
        "same_labels": same_labels,
        "unknown_labels": unknown_labels,
        "changed_count": changed_count,
        "same_count": same_count,
        "any_changed": changed_count > 0,
        "cross_context_suspicious": False,
        "observed_difference_clues": [],
        "note": note,
    }


def compare_takes(
    xa: np.ndarray,
    xb: np.ndarray,
    sr: int = SS_SR,
    *,
    file_sha256_a: str | None = None,
    file_sha256_b: str | None = None,
    max_seconds: float = MAX_COMPARE_SECONDS,
    conditions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """比较两段已经解码为单声道 16 kHz 的音频（通常为分离人声）。

    返回 JSON 可序列化 dict：verdict / reproduction_score / components /
    windows / metrics / explanations / limitations。
    """
    a_raw = _as_mono(xa)[: int(max_seconds * sr)]
    b_raw = _as_mono(xb)[: int(max_seconds * sr)]
    if len(a_raw) < int(MIN_TAKE_SECONDS * sr) or len(b_raw) < int(MIN_TAKE_SECONDS * sr):
        raise SameSongError(f"两段有效音频都至少需要 {MIN_TAKE_SECONDS:.0f} 秒（{MAX_COMPARE_SECONDS/60:.0f} 分钟以内会比较完整）")
    a, off_a, end_a = trim_silence(a_raw, sr)
    b, off_b, end_b = trim_silence(b_raw, sr)
    active_a_sec = len(a) / sr
    active_b_sec = len(b) / sr
    if active_a_sec < MIN_TAKE_SECONDS or active_b_sec < MIN_TAKE_SECONDS:
        raise SameSongError("去掉首尾静音后有效演唱不足 3 秒，无法做同曲比较")
    cond = _assess_conditions(conditions)

    # 0) 字节完全相同：直接判同一份文件（仍需返回基本结构）
    if file_sha256_a and file_sha256_b and file_sha256_a == file_sha256_b:
        return _duplicate_result(
            "duplicate_file", "同一份文件（重复上传）",
            "两段上传文件的 SHA-256 完全一致：这是同一份录音文件的两次上传，不是两段独立演唱。它只能证明「文件相同」，不能单独证明声音是 AI；请换一段真正不同时期的录音再比。",
            a_raw, b_raw, sr, off_a, end_a, off_b, end_b, file_sha256_a, file_sha256_b,
            tone="warn", conditions=conditions,
        )

    # 1) F0 轨迹（音高 + 音级旋律骨架）；纯 numpy 分块 FFT
    pa = pitch_track(a, sr)
    pb = pitch_track(b, sr)

    # 1b) Chroma + DTW 同曲对齐：优先用基频音级序列（旋律骨架，谐波不干扰），
    #     浊音不足（说唱/气声/伴奏主导）时回退到频谱 chroma。
    voiced_a_frac = float(pa["voiced"].mean()) if pa["voiced"].size else 0.0
    voiced_b_frac = float(pb["voiced"].mean()) if pb["voiced"].size else 0.0
    if voiced_a_frac >= 0.08 and voiced_b_frac >= 0.08:
        ca = pitch_class_chroma(pa)
        cb = pitch_class_chroma(pb)
        chroma_source = "pitch_class"
    else:
        ca = chroma_track(a, sr)
        cb = chroma_track(b, sr)
        chroma_source = "spectral"
    if len(ca) > MAX_CHROMA_FRAMES:
        ca = ca[:MAX_CHROMA_FRAMES]
    if len(cb) > MAX_CHROMA_FRAMES:
        cb = cb[:MAX_CHROMA_FRAMES]
    dtw = dtw_chroma(ca, cb)
    content_sim = float(np.clip(1.0 - dtw["mean_cost"], 0.0, 1.0))
    content_score = round(content_sim * 100.0, 1)
    path = dtw["path"]
    warp = _warp_axes(path, CHROMA_FS)
    ta_sec, tb_for_a = warp["ta"], warp["tb_for_a"]
    tb_sec, ta_for_b = warp["tb"], warp["ta_for_b"]

    # 2) 波形细节（同录音复制 / 重编码）
    wave = waveform_correlation(a, b, sr, max_seconds=30.0)
    wave_corr = wave.get("max_corr")
    wave_sim = None
    if wave_corr is not None:
        wave_sim = 100.0 * float(np.clip((wave_corr - 0.35) / (0.97 - 0.35), 0.0, 1.0))

    # 3) F0 音高轨迹（DTW 对齐后逐 10 ms 比对）
    n_a = len(pa["f0"])
    t_hi = (np.arange(n_a) + 0.5) / FRAME_FS
    idx_b_hi = _warp_indices(t_hi, ta_sec, tb_for_a, FRAME_FS, len(pb["f0"]))
    f0a = pa["f0"]
    f0b_w = pb["f0"][idx_b_hi]
    voiced_both = pa["voiced"] & pb["voiced"][idx_b_hi] & np.isfinite(f0a) & np.isfinite(f0b_w)
    pitch_metrics: dict[str, Any] = {
        "available": False, "voiced_overlap_seconds": round(float(voiced_both.sum()) / FRAME_FS, 2),
        "median_abs_cents": None, "p90_abs_cents": None, "corr": None,
        "key_shift_semitones": round(dtw["key_shift"] if dtw["key_shift"] <= 6 else dtw["key_shift"] - 12, 1),
        "transpose_cents": None, "pitch_similarity": None,
    }
    res_cents: np.ndarray | None = None
    if voiced_both.sum() >= int(MIN_VOICED_OVERLAP_SECONDS * FRAME_FS):
        ca_cents = 1200.0 * np.log2(f0a[voiced_both] / 440.0)
        cb_cents = 1200.0 * np.log2(f0b_w[voiced_both] / 440.0)
        diff = ca_cents - cb_cents
        shift = float(np.median(diff))
        res = diff - shift
        med_abs = float(np.median(np.abs(res)))
        p90_abs = float(np.percentile(np.abs(res), 90))
        r = pearson(ca_cents, cb_cents + shift)
        pitch_sim = _score_from_cents(med_abs, p90_abs)
        res_cents = np.full(n_a, np.nan, dtype=np.float32)
        res_cents[voiced_both] = res.astype(np.float32)
        pitch_metrics.update({
            "available": True,
            "median_abs_cents": round(med_abs, 1),
            "p90_abs_cents": round(p90_abs, 1),
            "corr": round(r, 3) if r is not None else None,
            "transpose_cents": round(shift, 1),
            "pitch_similarity": round(pitch_sim, 1),
        })
    pitch_sim = pitch_metrics["pitch_similarity"]

    # 4) 能量/动态（按各自 75 分位归一，消掉增益差）
    rmsa, rmsb = pa["rms"], pb["rms"]
    rmsb_w = rmsb[idx_b_hi]
    db_a = 20.0 * np.log10(np.maximum(rmsa, 1e-6))
    db_b = 20.0 * np.log10(np.maximum(rmsb_w, 1e-6))
    p75a = float(np.percentile(db_a, 75))
    p75b = float(np.percentile(db_b, 75))
    diff_db = (db_a - p75a) - (db_b - p75b)
    active_a = rmsa > max(0.0012, float(np.percentile(rmsa, 95)) * 0.035)
    active_b = rmsb_w > max(0.0012, float(np.percentile(rmsb, 95)) * 0.035)
    active_both = active_a & active_b
    dyn_med_abs_db = dyn_p90_db = dyn_corr = None
    dyn_sim = None
    dyn_diff_arr: np.ndarray | None = None
    if active_both.sum() >= int(MIN_VOICED_OVERLAP_SECONDS * FRAME_FS):
        vals = diff_db[active_both]
        dyn_med_abs_db = float(np.median(np.abs(vals)))
        dyn_p90_db = float(np.percentile(np.abs(vals), 90))
        dyn_corr = pearson(db_a[active_both], db_b[active_both])
        dyn_diff_arr = np.where(active_both, diff_db, np.nan).astype(np.float32)
        dyn_corr_s = 100.0 * max(0.0, float(dyn_corr)) if dyn_corr is not None else 50.0
        dyn_sim = 0.65 * _exp_score(dyn_med_abs_db, scale=3.2, power=1.4) + 0.35 * dyn_corr_s

    # 5) 起音/节奏对齐（100 fps 谱通量）
    oa = onset_envelope(a, sr)
    ob = onset_envelope(b, sr)
    idx_b_on = _warp_indices(np.arange(min(len(oa), n_a)) / FRAME_FS, ta_sec, tb_for_a, FRAME_FS, len(ob))
    ob_w = ob[idx_b_on]
    oa_m = oa[:len(ob_w)]
    n_on = min(len(oa_m), len(ob_w))
    oa_m, ob_w = oa_m[:n_on], ob_w[:n_on]
    env_corr = pearson(oa_m[active_both[:n_on]], ob_w[active_both[:n_on]]) if active_both[:n_on].sum() >= 100 else None
    peaks_a = detect_onsets(oa, FRAME_FS)
    peaks_b = detect_onsets(ob, FRAME_FS)
    peak_match_rate = None
    onset_med_ms = onset_p90_ms = None
    if len(peaks_a) >= 5 and len(peaks_b) >= 5:
        t_pa = (peaks_a + 0.5) / FRAME_FS
        t_pb_orig = (peaks_b + 0.5) / FRAME_FS
        t_pb_w = np.interp(t_pb_orig, tb_sec, ta_for_b)
        # 每个 A 峰找最近 B 峰（先允许 ±0.20 s）
        dist = np.abs(t_pa[:, None] - t_pb_w[None, :])
        nearest = np.argmin(dist, axis=1)
        nearest_d = dist[np.arange(len(t_pa)), nearest]
        signed = t_pa - t_pb_w[nearest]
        ok = nearest_d <= 0.20
        if ok.sum() >= 5:
            center = float(np.median(signed[ok]))
            res = signed[ok] - center
            absres = np.abs(res)
            onset_med_ms = float(np.median(absres) * 1000.0)
            onset_p90_ms = float(np.percentile(absres, 90) * 1000.0)
            peak_match_rate = float(ok.sum() / len(t_pa))
    onset_score = _exp_score(onset_med_ms, scale=55.0, power=1.5) if onset_med_ms is not None else None
    env_score = 100.0 * max(0.0, float(env_corr)) if env_corr is not None else None
    union_active = active_a | active_b
    activity_agree = float((active_a[union_active] == active_b[union_active]).mean()) if union_active.sum() >= 50 else None
    voiced_union = pa["voiced"] | pb["voiced"][idx_b_hi]
    voicing_agree = float((pa["voiced"][voiced_union] == pb["voiced"][idx_b_hi][voiced_union]).mean()) if voiced_union.sum() >= 50 else None
    timing_parts = []
    if onset_score is not None:
        timing_parts.append((onset_score, 0.55))
    if env_score is not None:
        timing_parts.append((env_score, 0.20))
    if activity_agree is not None:
        timing_parts.append((activity_agree * 100.0, 0.25))
    timing_sim = None
    if timing_parts:
        timing_sim = sum(v * w for v, w in timing_parts) / sum(w for _, w in timing_parts)
    timing_metrics = {
        "available": timing_sim is not None,
        "onset_median_abs_ms": round(onset_med_ms, 1) if onset_med_ms is not None else None,
        "onset_p90_abs_ms": round(onset_p90_ms, 1) if onset_p90_ms is not None else None,
        "onset_match_rate": round(peak_match_rate, 3) if peak_match_rate is not None else None,
        "onset_peaks_a": int(len(peaks_a)),
        "onset_peaks_b": int(len(peaks_b)),
        "onset_envelope_corr": round(env_corr, 3) if env_corr is not None else None,
        "activity_agreement": round(activity_agree, 3) if activity_agree is not None else None,
        "voicing_agreement": round(voicing_agree, 3) if voicing_agree is not None else None,
        "timing_similarity": round(timing_sim, 1) if timing_sim is not None else None,
    }

    # 6) 音色 / 共鸣（CMVN-MFCC，50 fps）
    fa = mfcc_track(a, sr)
    fb = mfcc_track(b, sr)
    n_m = len(fa["mfcc"])
    t_m = (np.arange(n_m) + 0.5) / MFCC_FS
    idx_b_m = _warp_indices(t_m, ta_sec, tb_for_a, MFCC_FS, len(fb["mfcc"]))
    act_m = active_a[np.clip(np.round(t_m * FRAME_FS - 0.5).astype(int), 0, n_a - 1)]
    mfcc_dist_arr = np.full(n_m, np.nan, dtype=np.float32)
    mfcc_dist = None
    cent_diff = None
    if act_m.sum() >= 25:
        diff_vec = fa["mfcc"][act_m] - fb["mfcc"][idx_b_m[act_m]]
        dvec = np.sqrt(np.mean(diff_vec * diff_vec, axis=1))
        mfcc_dist_arr[act_m] = dvec.astype(np.float32)
        mfcc_dist = float(np.median(dvec))
        cent_diff = float(np.median(np.abs(fa["centroid_log2"][act_m] - fb["centroid_log2"][idx_b_m[act_m]])))
    timbre_sim = _exp_score(mfcc_dist, scale=1.55, power=1.35) if mfcc_dist is not None else None
    timbre_metrics = {
        "available": timbre_sim is not None,
        "mfcc_cmvn_distance": round(mfcc_dist, 3) if mfcc_dist is not None else None,
        "centroid_median_abs_diff_oct": round(cent_diff, 3) if cent_diff is not None else None,
        "timbre_similarity": round(timbre_sim, 1) if timbre_sim is not None else None,
    }

    # 7) 综合复现一致度（缺失分项按可用权重重归一）
    comp_scores = {
        "pitch": pitch_sim,
        "timing": timing_sim,
        "timbre": timbre_sim,
        "dynamics": dyn_sim,
        "waveform": wave_sim,
    }
    avail = [(k, float(v), WEIGHTS[k]) for k, v in comp_scores.items() if v is not None]
    total_w = sum(w for _, _, w in avail)
    overall = sum(v * w for _, v, w in avail) / total_w if total_w > 0 else 0.0
    overall = float(np.clip(overall, 0.0, 100.0))

    # 8) 局部窗口证据（A 时间轴 5 s 窗 / 2.5 s 步）
    windows = _local_window_metrics(
        t_hi, res_cents, mfcc_dist_arr, dyn_diff_arr, active_a[:len(t_hi)],
        ta_sec, tb_for_a, off_a, off_b, active_a_sec,
    )
    for w in windows:
        w["is_suspicious"] = bool(w["local_similarity"] >= 85.0)

    # 8b) 情境条件：情绪/疲惫/嗓子/环境/设备变化都会造成真实差异。
    #     只调整「解释与复核建议」，不篡改由音频计算出的复现一致度原始分。
    clues: list[str] = []
    if cent_diff is not None and cent_diff >= 0.12:
        clues.append(f"谱质心相差 {cent_diff:.2f} 个八度：可能来自话筒/设备 EQ、收音距离、环境混响或共鸣位置变化。")
    if dyn_p90_db is not None and (dyn_p90_db >= 2.5 or (dyn_corr is not None and dyn_corr < 0.80)):
        clues.append(f"响度动态差异 P90 {dyn_p90_db:.1f} dB、包络相关 {dyn_corr if dyn_corr is None else round(dyn_corr, 2)}：可能与情绪力度、气息/疲惫、嗓子状态或压缩设置有关。")
    if onset_med_ms is not None and onset_med_ms >= 30.0:
        clues.append(f"起音峰中位残差 {onset_med_ms:.0f} ms：可能来自抢拍/拖拍、换气、疲劳或伴奏/段落处理差异。")
    if pitch_metrics["available"] and pitch_metrics["p90_abs_cents"] is not None and pitch_metrics["p90_abs_cents"] >= 25.0:
        clues.append(f"音高偏差 P90 {pitch_metrics['p90_abs_cents']:.0f} 音分：可能来自嗓子状态、疲劳、装饰音/颤音或发声控制变化。")
    if not clues:
        clues.append("未观察到突出的单项差异：两段在音色、动态、起音与音高上整体接近。")
    cond["observed_difference_clues"] = clues

    # 9) 判定（先按音频证据定档，再根据用户选填的情境条件调整「解释档位」）
    same_song = content_sim >= SAME_SONG_CHROMA_MIN
    duration_ratio = active_a_sec / max(1e-6, active_b_sec)
    length_ok = 0.45 <= duration_ratio <= 2.2
    len_hist = max(0.0, min(1.0, 1.0 - abs(math.log(max(duration_ratio, 1e-3))) / math.log(2.8)))
    voiced_frac = float(voiced_both.sum()) / max(1.0, float(active_a.sum()))
    confidence = 100.0 * (0.50 * content_sim + 0.25 * len_hist + 0.25 * min(1.0, voiced_frac / 0.45))
    confidence = float(np.clip(confidence, 0.0, 100.0))

    if not same_song or not length_ok or voiced_both.sum() < int(MIN_VOICED_OVERLAP_SECONDS * FRAME_FS):
        if voiced_both.sum() < int(MIN_VOICED_OVERLAP_SECONDS * FRAME_FS):
            vkey, vlabel, vdetail, tone = "insufficient_overlap", "共同有效演唱不足，无法比对", "两段音频中没有找到足够多同时为浊音（有明确音高）的帧，可能是清唱气声/说唱/伴奏过强或不是同一段演唱。", "neutral"
        elif not same_song:
            vkey, vlabel = "different_song", "未能确认是同一首歌"
            vdetail = f"对齐后的和声轮廓相似度只有 {content_score:.0f}%（同一首歌的门槛为 {SAME_SONG_CHROMA_MIN*100:.0f}%）。两段可能不是同一首歌、不是同一段落，或一段是另一段的大幅改编；此时不输出同曲复现结论。"
            tone = "neutral"
        else:
            vkey, vlabel = "length_mismatch", "两段长度差异过大，无法公平比较"
            vdetail = f"去掉静音后 A 为 {active_a_sec:.1f} 秒、B 为 {active_b_sec:.1f} 秒（比值 {duration_ratio:.2f}）。请尽量上传两段长度相近的同一首歌/同一段落（至少 3 秒，建议 20 秒以上）。"
            tone = "neutral"
    elif wave_corr is not None and wave_corr >= NEAR_DUPLICATE_WAVE_CORR:
        vkey, vlabel = "near_duplicate", "几乎同一段录音（复制 / 重编码 / 同源导出）"
        vdetail = f"波形对齐后最大归一化相关 {wave_corr*100:.1f}%（≥{NEAR_DUPLICATE_WAVE_CORR*100:.1f}%）。两段极可能来自同一份录音的复制、转码或同一生成结果重复导出，而不是两次独立演唱；但仅凭「同录音」不能证明是 AI，仍要看单文件检测。"
        tone = "warn"
    elif (overall >= SUSPICIOUS_SCORE_MIN and pitch_sim is not None and pitch_sim >= SUSPICIOUS_PITCH_MIN
          and timing_sim is not None and timing_sim >= SUSPICIOUS_TIMING_MIN
          and timbre_sim is not None and timbre_sim >= SUSPICIOUS_TIMBRE_MIN
          and dyn_sim is not None and dyn_sim >= SUSPICIOUS_DYNAMICS_MIN):
        vkey = "suspicious_reproduction"
        if cond["any_changed"]:
            vlabel = "跨情境仍高度一致 · 疑似同一模板/同源生成（强旁证）"
            vdetail = ("两段在音高轨迹、节奏/起音、音色共鸣、语气动态四个独立维度上都异常接近。你填写的条件显示两次录音存在变化："
                       + "、".join(cond["changed_labels"])
                       + "。情绪、疲惫、嗓子状态、设备与环境变化通常会明显改变真人的换气、颤音、力度和音色；跨情境仍像同一模板逐帧复现，更值得重点怀疑为合成/同源导出（AI 假唱强旁证）。注意：强修音、同伴奏/混音、同一声卡链路仍可能抬高一致度，不能单独定性。")
        else:
            vlabel = "异常高度一致 · 疑似同一模板/同源生成"
            vdetail = "两段在音高轨迹、节奏/起音、音色共鸣、语气动态四个独立维度上都异常接近。世界上的两次真人演唱通常会在换气、装饰音、颤音、力度和咬字上留下差异；若两段确是不同时期的独立演唱，却几乎像同一模板逐帧复现，这是强烈的合成/模板复现旁证（AI 假唱线索）。注意：同一人同编曲、强修音、同伴奏/混音也可能拉高一致度，不能单独定性，请结合单文件检测与人工听审。"
        tone = "ai"
    elif overall >= SIMILAR_SCORE_MIN:
        # 跨情境仍高度相似：即使未达到严格四轴「异常一致」，也值得重点复核
        if cond["any_changed"] and overall >= 78.0 and pitch_sim is not None and pitch_sim >= 85.0 and timing_sim is not None and timing_sim >= 78.0:
            vkey, vlabel, tone = "cross_context_high_similarity", "跨情境仍高度相似 · 建议重点复核", "mixed"
            vdetail = (f"综合复现一致度 {overall:.1f}，音高 {pitch_sim:.1f}、节奏 {timing_sim:.1f} 已经很高；而你填写的条件显示存在变化："
                       + "、".join(cond["changed_labels"])
                       + "。设备、环境、情绪或嗓子状态变化通常会让真人重唱出现更大的音色与气息差异，跨情境仍接近模板级一致值得重点复核；但尚未达到四轴异常一致的严格阈值，不能单独定性，请结合单文件检测与原文件人工听审。")
        else:
            vkey, vlabel = "similar_but_not_extreme", "较相似 · 尚未达到模板复现阈值"
            vdetail = "两次演唱有多处接近，但至少一个关键维度仍有明显差异；同一位歌手的自然重唱、同编曲/同伴奏或修音都可能达到这一档。请结合单文件检测判断，不要仅凭本页定性。"
            tone = "neutral"
    else:
        if cond["any_changed"]:
            vkey = "natural_variation_context"
            vlabel = "差异明显 · 条件变化可部分解释，不能反推真人"
            vdetail = ("音高、节奏、音色、动态与波形细节没有同时高度重合。你填写的条件显示两次录音存在变化："
                       + "、".join(cond["changed_labels"])
                       + "——情绪波动、疲惫、感冒/咽喉不适、设备更换、环境噪声与混响都会让同一个人的两次演唱明显不同。因此这种低一致度不支持「同模板复现」，但也不能据此认为两段一定是真人独立演唱；AI 换模型/参数/情绪提示同样可能产生差异。建议在状态与设备尽量接近时再补录两段对照，并分别看单文件检测。")
            tone = "neutral"
        else:
            vkey, vlabel = "natural_variation", "差异明显 · 符合两次独立演唱的常见范围"
            vdetail = "音高、节奏、音色、动态与波形细节没有同时高度重合，更像两次独立的真人演唱（或差异较大的两次生成）。低一致度不支持「同模板复现」，但也不能反推两段都是真人；请分别看单文件检测。"
            tone = "real"

    cond["cross_context_suspicious"] = bool(
        cond["any_changed"] and overall >= 78.0
        and pitch_sim is not None and pitch_sim >= 85.0
        and timing_sim is not None and timing_sim >= 78.0
    )

    components = [
        {
            "key": "pitch", "label": "音高与旋律轨迹", "weight": WEIGHTS["pitch"], "score": round(pitch_sim, 1) if pitch_sim is not None else None,
            "metrics": {
                "median_abs_cents": pitch_metrics["median_abs_cents"],
                "p90_abs_cents": pitch_metrics["p90_abs_cents"],
                "corr": pitch_metrics["corr"],
                "key_shift_semitones": pitch_metrics["key_shift_semitones"],
                "transpose_cents": pitch_metrics["transpose_cents"],
                "voiced_overlap_seconds": pitch_metrics["voiced_overlap_seconds"],
            },
            "formula": "100×exp(−(d_eff/34)^1.45)，d_eff=0.7×|音高分位中位差|+0.3×P90（音分，先扣除整体移调；两段已按 DTW 对齐）",
            "note": "音高轨迹逐 10 ms 比较；已扣整体移调（允许不同调），所以同旋律不同调也可比；音高偏差越小越像同一模板。",
        },
        {
            "key": "timing", "label": "节奏、起音与停顿", "weight": WEIGHTS["timing"], "score": round(timing_sim, 1) if timing_sim is not None else None,
            "metrics": timing_metrics,
            "formula": "起音残差指数×55% + 起音包络相关×20% + 活动/停顿一致率×25%；起音残差得分=100×exp(−(中位残差ms/55)^1.5)",
            "note": "DTW 对齐后逐 10 ms 比较谱通量起音峰；真人重唱会在抢拍/拖拍、气口、装饰音长度上出现 30–150 ms 级差异；AI 同模板可能几乎零偏差。",
        },
        {
            "key": "timbre", "label": "音色与共鸣", "weight": WEIGHTS["timbre"], "score": round(timbre_sim, 1) if timbre_sim is not None else None,
            "metrics": {
                "mfcc_cmvn_distance": timbre_metrics["mfcc_cmvn_distance"],
                "centroid_median_abs_diff_oct": timbre_metrics["centroid_median_abs_diff_oct"],
            },
            "formula": "100×exp(−(MFCC_CMVN距离/1.55)^1.35)，13 维 MFCC 先做逐段 CMVN 通道归一化",
            "note": "CMVN 能减弱音量与设备 EQ 差异，但无法完全消除不同话筒/混响/修音影响；音色距离越小越像同一共鸣与音色模板。",
        },
        {
            "key": "dynamics", "label": "语气与动态", "weight": WEIGHTS["dynamics"], "score": round(dyn_sim, 1) if dyn_sim is not None else None,
            "metrics": {
                "rms_median_abs_diff_db": round(dyn_med_abs_db, 2) if dyn_med_abs_db is not None else None,
                "rms_p90_abs_diff_db": round(dyn_p90_db, 2) if dyn_p90_db is not None else None,
                "rms_corr": round(dyn_corr, 3) if dyn_corr is not None else None,
                "activity_agreement": timing_metrics["activity_agreement"],
            },
            "formula": "65%×100×exp(−(响度差中位dB/3.2)^1.4) + 35%×100×max(0, RMS包络相关)；各自按 75 分位归一化音量",
            "note": "对应「语气/力量」：响度强弱与停顿包络像不像同一次表演；压缩器、自动增益与混响会削弱差异。",
        },
        {
            "key": "waveform", "label": "波形细节", "weight": WEIGHTS["waveform"], "score": round(wave_sim, 1) if wave_sim is not None else None,
            "metrics": {
                "max_corr": wave_corr,
                "lag_seconds": wave.get("lag_seconds"),
                "compared_seconds": wave.get("compared_seconds"),
            },
            "formula": "100×clip((最大波形归一化相关−0.35)/(0.97−0.35), 0, 1)",
            "note": "只用于发现同一录音的复制/重编码/同源导出；两次普通演唱即使同一个人也不会在波形级高度重合。",
        },
    ]

    explanations = []
    if pitch_metrics["available"]:
        explanations.append({
            "kind": "for_suspicious" if (pitch_sim or 0) >= 88 else "against_suspicious",
            "title": f"音高轨迹：中位偏差 {pitch_metrics['median_abs_cents']} 音分，P90 {pitch_metrics['p90_abs_cents']} 音分",
            "detail": f"扣除整体移调 {pitch_metrics['transpose_cents']} 音分（约 {pitch_metrics['key_shift_semitones']} 个半音）后，两段有效音高重叠 {pitch_metrics['voiced_overlap_seconds']} 秒，音高轨迹相关 r={pitch_metrics['corr']}。人类重唱通常会在起音滑音、颤音深度与逐音微偏上带来几十音分级差异。",
        })
    if timing_metrics["available"]:
        explanations.append({
            "kind": "for_suspicious" if (timing_sim or 0) >= 82 else "against_suspicious",
            "title": f"节奏与起音：匹配 {timing_metrics['onset_peaks_a']} 个起音峰，中位残差 {timing_metrics['onset_median_abs_ms']} ms",
            "detail": f"DTW 对齐后起音峰中位残差 {timing_metrics['onset_median_abs_ms']} ms（P90 {timing_metrics['onset_p90_abs_ms']} ms），起音包络相关 {timing_metrics['onset_envelope_corr']}，发声/停顿一致率 {(timing_metrics['activity_agreement'] or 0)*100:.1f}%。AI 同模板或同一录音复现的残差通常远小于独立真人重唱。",
        })
    if timbre_metrics["available"]:
        explanations.append({
            "kind": "for_suspicious" if (timbre_sim or 0) >= 80 else "against_suspicious",
            "title": f"音色共鸣：CMVN-MFCC 距离 {timbre_metrics['mfcc_cmvn_distance']}",
            "detail": f"逐帧 13 维 MFCC（通道归一化）中位欧氏距离 {timbre_metrics['mfcc_cmvn_distance']}，谱质心中位差 {timbre_metrics['centroid_median_abs_diff_oct']} 个八度。距离越小说明两段越像同一共鸣/音色模板。",
        })
    if dyn_sim is not None:
        explanations.append({
            "kind": "for_suspicious" if dyn_sim >= 82 else "against_suspicious",
            "title": f"语气动态：响度中位差 {round(dyn_med_abs_db or 0, 2)} dB，包络相关 {round(dyn_corr or 0, 3)}",
            "detail": f"两段各自按 75 分位归一后，逐 10 ms 响度差中位 {round(dyn_med_abs_db or 0, 2)} dB、P90 {round(dyn_p90_db or 0, 2)} dB，RMS 包络相关 {round(dyn_corr or 0, 3)}。",
        })
    if wave_corr is not None:
        explanations.append({
            "kind": "for_suspicious" if wave_corr >= NEAR_DUPLICATE_WAVE_CORR else "against_suspicious",
            "title": f"波形细节：最大归一化相关 {wave_corr*100:.1f}%",
            "detail": f"在开头 {wave.get('compared_seconds')} 秒搜索全局时移（lag={wave.get('lag_seconds')} s）后的波形相关 {wave_corr*100:.1f}%。≥97.5% 提示同一录音的复制/转码/同源导出；普通两次真人演唱不会达到这一级。",
        })
    explanations.append({
        "kind": "content",
        "title": f"同曲内容匹配：和声轮廓相似度 {content_score:.0f}%（移调 {pitch_metrics['key_shift_semitones']} 半音）",
        "detail": f"两段去除静音后有效时长 A {active_a_sec:.1f} s / B {active_b_sec:.1f} s；经 chroma + DTW 对齐，路径平均余弦相似度 {content_score:.1f}%（同曲门槛 {SAME_SONG_CHROMA_MIN*100:.0f}%）。该分数只用于确认是不是同一首歌/同一段落，不参与复现一致度评分。",
    })
    explanations.append({
        "kind": "context",
        "title": "情境条件与差异解释（情绪、疲惫、嗓子、环境、设备等）",
        "detail": cond["note"] + " 音频观察到的差异线索：" + " ".join(clues),
    })

    result = {
        "version": SAME_SONG_VERSION,
        "created_at": None,
        "verdict": {"key": vkey, "label": vlabel, "detail": vdetail, "tone": tone},
        "reproduction_score": round(overall, 1),
        "confidence": round(confidence, 1),
        "context": cond,
        "same_song": {
            "matched": bool(same_song and length_ok and voiced_both.sum() >= int(MIN_VOICED_OVERLAP_SECONDS * FRAME_FS)),
            "content_similarity": content_score,
            "threshold": round(SAME_SONG_CHROMA_MIN * 100, 1),
            "key_shift_semitones": pitch_metrics["key_shift_semitones"],
            "duration_ratio": round(duration_ratio, 3),
            "active_seconds_a": round(active_a_sec, 2),
            "active_seconds_b": round(active_b_sec, 2),
            "voiced_overlap_seconds": round(float(voiced_both.sum()) / FRAME_FS, 2),
        },
        "components": components,
        "windows": windows,
        "explanations": explanations,
        "metrics": {
            "waveform": wave,
            "dtw": {
                "mean_cost": round(dtw["mean_cost"], 4),
                "chroma_source": chroma_source,
                "key_shift": dtw["key_shift"],
                "mean_chroma_cos_after_shift": round(dtw["key_mean_cos"], 4),
                "path_coverage_a": round(dtw.get("path_coverage_a", 1.0), 3),
                "path_coverage_b": round(dtw.get("path_coverage_b", 1.0), 3),
                "band_frames": dtw["band"],
                # v1.26：供 same_song_mix 在整段干声上做时间伸缩对齐（A 时间轴秒 → 对应 B 秒）
                "warp_ta": [round(float(x), 3) for x in ta_sec],
                "warp_tb": [round(float(x), 3) for x in tb_for_a],
            },
            "pitch": pitch_metrics,
            "timing": timing_metrics,
            "timbre": timbre_metrics,
            "dynamics": {
                "available": dyn_sim is not None,
                "rms_median_abs_diff_db": round(dyn_med_abs_db, 2) if dyn_med_abs_db is not None else None,
                "rms_p90_abs_diff_db": round(dyn_p90_db, 2) if dyn_p90_db is not None else None,
                "rms_corr": round(dyn_corr, 3) if dyn_corr is not None else None,
                "dynamics_similarity": round(dyn_sim, 1) if dyn_sim is not None else None,
            },
            "offset_a": round(off_a, 3),
            "offset_b": round(off_b, 3),
            "trimmed_end_a": round(end_a, 3),
            "trimmed_end_b": round(end_b, 3),
        },
        "limits": {
            "max_compare_seconds": max_seconds,
            "window_seconds": WINDOW_SECONDS,
            "window_step_seconds": WINDOW_STEP_SECONDS,
            "thresholds": {
                "same_song_chroma_min": SAME_SONG_CHROMA_MIN,
                "near_duplicate_wave_corr": NEAR_DUPLICATE_WAVE_CORR,
                "suspicious_score_min": SUSPICIOUS_SCORE_MIN,
                "suspicious_pitch_min": SUSPICIOUS_PITCH_MIN,
                "suspicious_timing_min": SUSPICIOUS_TIMING_MIN,
                "suspicious_timbre_min": SUSPICIOUS_TIMBRE_MIN,
                "suspicious_dynamics_min": SUSPICIOUS_DYNAMICS_MIN,
                "similar_score_min": SIMILAR_SCORE_MIN,
            },
        },
        "limitations": [
            "同曲鉴定只比较「两次录音的细节有多接近」，不是 AI 概率，也不替代单文件检测；结论是强旁证而非定性。",
            "情绪、疲惫、感冒或咽喉不适、年龄与时段状态、演出紧张度都会让同一个人的两次演唱在音准、气息、颤音、力度和咬字上明显不同；因此低一致度不能反推「一定是真人」。",
            "反过来，AI 换模型/换参数/换情绪提示/不同随机种子也可能生成出差异明显的多个版本；差异明显只能说明没有发现模板级复现，不能证明声音是真人。",
            "设备更换（话筒、声卡、手机、直播声卡）、收音距离、环境噪声与混响、伴奏/修音/压缩/母带差异会显著改变音色、响度包络与起音；本模块已用 CMVN 与音量归一减弱影响，但无法完全消除。",
            "同一人同编曲、同伴奏、同一话筒与强修音/混响/母带压缩会让真人重唱也显得很相似；因此即使综合一致度较高，也需结合原文件与单文件检测。",
            "分析优先使用 Demucs 分离人声；分离失败时退回原始混音，相同伴奏会让一致度偏高，此时只作弱旁证。",
            "DTW 会把两段按和声结构对齐，因此整体变慢/变快、不同调、轻微剪辑不会阻止比较；但时长差异过大（<0.45 倍或 >2.2 倍）、不是同一段落或大幅改编会被判为无法公平比较。",
            "起音与停顿指标对混响、清唱气声、说唱/方言、伴奏鼓点分离误差敏感；麦克风距离、自动增益、压缩器会改变响度包络，影响语气动态分数。",
            f"当前每条音轨最多比较前 {MAX_COMPARE_SECONDS/60:.0f} 分钟（覆盖常规歌曲全长）；阈值来自合成变体工程校准与少量真实现场样本的观察，尚未在大规模带真值的「真人对同一首歌多次演唱 vs AI 多次生成」数据集上验证，社区可继续校准。",
            "若两段上传的是同一份文件（SHA-256 相同）或同一录音的转码，本页只能证明「并非两段独立演唱」，不能证明声音是 AI 生成。",
        ],
        "disclaimer": "本页是统计性取证参考：请勿仅凭同曲一致度公开指控任何个人；请保存原文件、多片段复测、结合单文件检测报告与人工听审。",
    }
    return result


def _duplicate_result(
    vkey: str, vlabel: str, vdetail: str,
    a_raw: np.ndarray, b_raw: np.ndarray, sr: int,
    off_a: float, end_a: float, off_b: float, end_b: float,
    sha_a: str | None, sha_b: str | None, tone: str = "warn",
    conditions: dict[str, Any] | None = None,
) -> dict[str, Any]:
    dur_a, dur_b = len(a_raw) / sr, len(b_raw) / sr
    cond = _assess_conditions(conditions)
    return {
        "version": SAME_SONG_VERSION,
        "created_at": None,
        "verdict": {"key": vkey, "label": vlabel, "detail": vdetail, "tone": tone},
        "reproduction_score": 100.0,
        "confidence": 100.0,
        "context": cond,
        "same_song": {
            "matched": True, "content_similarity": 100.0, "threshold": round(SAME_SONG_CHROMA_MIN * 100, 1),
            "key_shift_semitones": 0.0, "duration_ratio": round(dur_a / max(1e-6, dur_b), 3),
            "active_seconds_a": round(dur_a, 2), "active_seconds_b": round(dur_b, 2),
            "voiced_overlap_seconds": round(min(dur_a, dur_b), 2),
        },
        "components": [],
        "windows": [],
        "explanations": [{"kind": "for_suspicious", "title": "文件字节完全一致（SHA-256 相同）",
                          "detail": f"SHA-256：{sha_a}"}],
        "metrics": {"duplicate": {"sha256_a": sha_a, "sha256_b": sha_b, "identical_bytes": bool(sha_a and sha_a == sha_b)},
                    "offset_a": round(off_a, 3), "offset_b": round(off_b, 3),
                    "trimmed_end_a": round(end_a, 3), "trimmed_end_b": round(end_b, 3)},
        "limits": {"max_compare_seconds": MAX_COMPARE_SECONDS, "window_seconds": WINDOW_SECONDS,
                   "window_step_seconds": WINDOW_STEP_SECONDS, "thresholds": {}},
        "limitations": [
            "字节相同只能证明两次上传的是同一份文件/同一段录音，不能证明声音本身是 AI。",
            "如果确认两段来自不同时期、本应是两次独立演唱，却上传出完全相同的文件，应先核对文件来源与传输记录。",
        ],
        "disclaimer": "本页是统计性取证参考：请勿仅凭同曲一致度公开指控任何个人；请结合单文件检测报告与人工听审。",
    }