"""速度优先的实时声音可疑度（轻量声学初筛）。

设计目标：
- 只依赖当前极短窗口（默认 0.75 s）的声学统计量，CPU 上毫秒级完成；
- 从声音接入约 0.5 s 后即可给出 0–100 的可疑度，驱动“码表”指针；
- **不等同于**双旗舰模型（AASIST4 + Spectra）的 P(AI)，也不替代停止后的完整取证；
  4 秒窗口就绪后，/ws/mic 会用双旗舰模型结果接管主表盘。

四个可解释分量（全部 0–100，越高越可疑）：
1. hf_damping          高频阻尼：6–8 kHz / 4–6 kHz 能量偏低（神经声码器/低通后处理常见弱线索；
                        真实麦克风、房间、压缩也会造成，因此只作弱初筛）。
2. spectral_purity     频谱纯化：100–6000 Hz 频谱平坦度过低（过纯、过平滑、缺少自然噪声）。
3. periodicity         周期过稳：基频自相关峰过高（合成声带过于规整）。
4. prosody_regularity  微韵律过稳：短帧 F0 抖动过小（缺少真人微颤与抖动；有效浊音帧不足时不参与）。

本模块不做“真人/假唱”定性，不输出准确率声明。
"""
from __future__ import annotations

from typing import Any

import numpy as np

LIVE_SR = 16000
LIVE_WINDOW_S = 0.75
LIVE_WINDOW_SAMPLES = int(LIVE_SR * LIVE_WINDOW_S)  # 12000
LIVE_HOP_S = 0.25
LIVE_HOP_SAMPLES = int(LIVE_SR * LIVE_HOP_S)  # 4000
LIVE_FIRST_SCORE_S = 0.50
LIVE_FIRST_SCORE_SAMPLES = int(LIVE_SR * LIVE_FIRST_SCORE_S)  # 8000
LIVE_ACTIVE_RMS = 0.006  # 约 -44.4 dBFS
LIVE_ACTIVE_DB = -44.4

FAST_WEIGHTS = {
    "hf_damping": 0.44,
    "spectral_purity": 0.26,
    "periodicity": 0.20,
    "prosody_regularity": 0.10,
}

FAST_THRESHOLDS = {
    "hf_mix_low": 0.028,      # 混合高频占比低于此值 → 开始计可疑
    "flatness_high": 0.048,   # 频谱平坦度高于此值 → 视为自然/噪声成分较多
    "flatness_low": 0.012,
    "periodicity_low": 0.55,
    "periodicity_high": 0.90,
    "jitter_high": 0.035,     # 抖动越大越自然
    "jitter_low": 0.012,
    "voiced_ac_min": 0.35,
    "voiced_frames_min": 4,
}


def _clip(v: float, lo: float, hi: float) -> float:
    return float(max(lo, min(hi, v)))


def _resample_linear(x: np.ndarray, sr: int) -> np.ndarray:
    if sr == LIVE_SR or len(x) == 0:
        return x
    ratio = sr / LIVE_SR
    out_len = max(1, int(len(x) / ratio))
    idx = np.arange(out_len, dtype=np.float64) * ratio
    i0 = np.floor(idx).astype(np.int64)
    i1 = np.minimum(i0 + 1, len(x) - 1)
    f = idx - i0
    return (x[i0] * (1.0 - f) + x[i1] * f).astype(np.float32)


def _autocorr_peak(seg: np.ndarray) -> tuple[float, float]:
    """返回 (归一化自相关峰, F0 Hz)。"""
    seg = seg.astype(np.float64) - float(np.mean(seg))
    n = len(seg)
    if n < 64:
        return 0.0, 0.0
    w = np.hanning(n)
    xw = seg * w
    nfft = 1 << int(np.ceil(np.log2(max(2 * n, 256))))
    spec = np.fft.rfft(xw, nfft)
    ac = np.fft.irfft(spec * np.conj(spec), nfft)[:n]
    ac0 = float(ac[0])
    if ac0 <= 1e-12:
        return 0.0, 0.0
    ac = ac / ac0
    lo = max(1, int(LIVE_SR / 500.0))
    hi = min(n - 1, int(LIVE_SR / 65.0))
    if hi <= lo + 2:
        return 0.0, 0.0
    k = lo + int(np.argmax(ac[lo:hi]))
    return float(ac[k]), float(LIVE_SR / k)


def _frame_jitter(x: np.ndarray) -> tuple[float | None, int]:
    """短帧 F0 抖动（中位 |Δlog2F0|）；返回 (jitter, voiced_frames)。"""
    fl = 400   # 25 ms
    hop = 160  # 10 ms
    f0s: list[float] = []
    if len(x) < fl + hop:
        return None, 0
    for i in range(0, len(x) - fl + 1, hop):
        f = x[i:i + fl]
        rms = float(np.sqrt(np.mean(f * f)))
        if rms < 0.008:
            continue
        peak, f0 = _autocorr_peak(f)
        if peak >= FAST_THRESHOLDS["voiced_ac_min"] and 65.0 <= f0 <= 500.0:
            f0s.append(f0)
    if len(f0s) < FAST_THRESHOLDS["voiced_frames_min"]:
        return None, len(f0s)
    arr = np.asarray(f0s, dtype=np.float64)
    diffs = np.abs(np.diff(np.log2(arr)))
    if len(diffs) == 0:
        return None, len(f0s)
    return float(np.median(diffs)), len(f0s)


def _silent_result(rms: float = 0.0, rms_db: float = -120.0) -> dict[str, Any]:
    return {
        "index": 0.0,
        "active": False,
        "voiced": False,
        "rms": round(float(rms), 5),
        "rms_db": round(float(rms_db), 1),
        "components": {k: 0.0 for k in FAST_WEIGHTS},
        "features": {},
        "weights_used": {},
        "note": "环境过静或未检测到有效声音",
    }


def analyze_live_window(samples: np.ndarray, sr: int = LIVE_SR) -> dict[str, Any]:
    """对一段短音频计算 0–100 的快速声音可疑度。

    注意：这是“速度优先”的声学初筛指数，不是模型校准的 AI 概率。
    """
    x = np.asarray(samples, dtype=np.float32).ravel()
    if x.size == 0:
        return _silent_result()
    x = _resample_linear(x, int(sr)) if sr != LIVE_SR else x
    if not np.isfinite(x).all():
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    x = np.clip(x, -2.0, 2.0)
    n = len(x)
    if n < int(0.10 * LIVE_SR):
        return _silent_result()

    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2)))
    rms_db = 20.0 * np.log10(rms + 1e-9)
    if rms < LIVE_ACTIVE_RMS:
        return _silent_result(rms, rms_db)

    # 频谱（Hann 窗，功率谱）
    w = np.hanning(n)
    spec = np.abs(np.fft.rfft(x.astype(np.float64) * w)) ** 2 + 1e-12
    freqs = np.fft.rfftfreq(n, 1.0 / LIVE_SR)
    total = float(spec.sum())

    e4 = float(spec[(freqs >= 4000.0) & (freqs < 6000.0)].sum())
    e6 = float(spec[(freqs >= 6000.0) & (freqs <= 8000.0)].sum())
    hf_mix = (0.55 * e4 + 0.45 * e6) / total

    band = (freqs >= 100.0) & (freqs <= 6000.0)
    sb = spec[band]
    flatness = float(np.exp(np.mean(np.log(sb))) / (np.mean(sb) + 1e-12))

    ac_peak, _ = _autocorr_peak(x)
    jitter, voiced_frames = _frame_jitter(x)

    T = FAST_THRESHOLDS
    c_hf = _clip((T["hf_mix_low"] - hf_mix) / T["hf_mix_low"], 0.0, 1.0) * 100.0
    c_purity = _clip((T["flatness_high"] - flatness) / (T["flatness_high"] - T["flatness_low"]), 0.0, 1.0) * 100.0
    c_period = _clip((ac_peak - T["periodicity_low"]) / (T["periodicity_high"] - T["periodicity_low"]), 0.0, 1.0) * 100.0

    components: dict[str, float] = {
        "hf_damping": round(c_hf, 1),
        "spectral_purity": round(c_purity, 1),
        "periodicity": round(c_period, 1),
        "prosody_regularity": 0.0,
    }
    weights = dict(FAST_WEIGHTS)
    if jitter is not None:
        c_jitter = _clip((T["jitter_high"] - jitter) / (T["jitter_high"] - T["jitter_low"]), 0.0, 1.0) * 100.0
        components["prosody_regularity"] = round(c_jitter, 1)
    else:
        weights.pop("prosody_regularity", None)

    # 无浊音（纯噪声/气声/摩擦音）时，周期和微韵律没有意义，按可用权重归一化
    voiced = ac_peak >= T["voiced_ac_min"]
    if not voiced:
        weights.pop("periodicity", None)
        weights.pop("prosody_regularity", None)
    wsum = sum(weights.values()) or 1.0
    index = sum(components[k] * w / wsum for k, w in weights.items())
    index = _clip(index, 0.0, 100.0)

    return {
        "index": round(index, 1),
        "active": True,
        "voiced": bool(voiced),
        "rms": round(rms, 5),
        "rms_db": round(float(rms_db), 1),
        "components": components,
        "weights_used": {k: round(w / wsum, 3) for k, w in weights.items()},
        "features": {
            "hf_mix": round(hf_mix, 5),
            "flatness": round(flatness, 5),
            "ac_peak": round(ac_peak, 4),
            "jitter": round(jitter, 5) if jitter is not None else None,
            "voiced_frames": int(voiced_frames),
        },
        "note": "速度优先的轻量声学初筛；4 秒后由双旗舰模型复核接管主表盘",
    }


def live_level(index: float) -> tuple[str, str]:
    """把 0–100 可疑度映射为（等级键, 中文标签）。"""
    v = _clip(float(index), 0.0, 100.0)
    if v >= 80.0:
        return "high", "高度可疑"
    if v >= 60.0:
        return "elevated", "可疑偏高"
    if v >= 40.0:
        return "watch", "需要留意"
    if v >= 20.0:
        return "low", "可疑度偏低"
    return "calm", "暂未见异常"