"""极速轻量版：单窗「唱歌 / 说话」自动识别（纯 numpy，低开销）。

用途：给极速轻量版实时检测的当前状态标签和真唱 / 假唱表单里的每条切片
标注「唱歌」或「说话」。这是一个轻量声学启发式，不是语音识别模型，也不
参与 AI 假唱概率评分；它只回答「这段声音更像持续歌唱还是日常说话」。

判断依据（4 秒左右窗口，约 20 ms 帧）：
1. 浊音占比：长音、连续元音占比高 → 更像唱歌；辅音 / 停顿多 → 更像说话。
2. 响度包络起伏：说话按字词音节起伏大；唱歌长音、连音让 0.2 s 以上包络更平稳。
3. 连续浊音段长度：唱腔能跨过 0.3–1 s 保持同一元音；说话浊音段通常 0.1–0.25 s。
4. 浊音起始频率：每有效秒换气 / 起音次数，说话明显更高。
5. 长浊音段占比：持续 ≥0.3 s 的浊音时间比例，作为辅助。

边界：伴奏很响、说唱（rap）、念白、戏腔、耳语、快速快歌、清唱慢歌、多人
对话、混响 / 变声器会降低准确度；本标签只作展示提示，不改变双旗舰模型的
AI 倾向评分，也不能单独作为鉴定依据。
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

KIND_SR = 16000
_FRAME = 640   # 40 ms
_HOP = 320     # 20 ms
_NFFT = 1024
_PITCH_MIN = 65.0
_PITCH_MAX = 800.0
_AC_VOICED = 0.48
_VOICED_MIN_FRAMES = 5


def _clip(v: float, lo: float, hi: float) -> float:
    return float(max(lo, min(hi, v)))


def _resample_linear(x: np.ndarray, sr: int) -> np.ndarray:
    if sr == KIND_SR or len(x) == 0:
        return x.astype(np.float32, copy=False)
    ratio = sr / KIND_SR
    out_len = max(1, int(round(len(x) / ratio)))
    idx = np.arange(out_len, dtype=np.float64) * ratio
    i0 = np.floor(idx).astype(np.int64)
    i1 = np.minimum(i0 + 1, len(x) - 1)
    f = idx - i0
    return (x[i0] * (1.0 - f) + x[i1] * f).astype(np.float32)


def _frame_features(x: np.ndarray) -> dict[str, np.ndarray] | None:
    if len(x) < _FRAME + _HOP * 3:
        return None
    n_frames = 1 + (len(x) - _FRAME) // _HOP
    frames = np.lib.stride_tricks.sliding_window_view(x, _FRAME)[::_HOP][:n_frames]
    frames = frames.astype(np.float64)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    rms_db = 20.0 * np.log10(rms + 1e-9)

    win = np.hanning(_FRAME)
    centered = frames - np.mean(frames, axis=1, keepdims=True)
    spec = np.fft.rfft(centered * win, _NFFT, axis=1)
    power = spec.real * spec.real + spec.imag * spec.imag + 1e-12

    freqs = np.fft.rfftfreq(_NFFT, 1.0 / KIND_SR)
    band = (freqs >= 120.0) & (freqs <= 5000.0)
    fb = power[:, band]
    flat = np.exp(np.mean(np.log(fb), axis=1)) / (np.mean(fb, axis=1) + 1e-12)

    ac = np.fft.irfft(power, _NFFT, axis=1)[:, :_FRAME]
    ac0 = np.maximum(ac[:, 0], 1e-12)
    ac_norm = ac / ac0[:, None]
    lo = max(1, int(KIND_SR / _PITCH_MAX))
    hi = min(_FRAME - 2, int(KIND_SR / _PITCH_MIN))
    search = ac_norm[:, lo:hi]
    k = np.argmax(search, axis=1)
    ac_peak = search[np.arange(n_frames), k]
    f0 = KIND_SR / (k + lo)
    return {
        "rms_db": rms_db,
        "flat": flat,
        "ac_peak": ac_peak,
        "f0": f0,
    }


def _runs(mask: np.ndarray, bridge_frames: int = 2) -> list[tuple[int, int]]:
    runs: list[tuple[int, int]] = []
    i = 0
    n = len(mask)
    while i < n:
        if not mask[i]:
            i += 1
            continue
        j = i
        while j < n and mask[j]:
            j += 1
        if runs and i - runs[-1][1] <= bridge_frames:
            runs[-1] = (runs[-1][0], j)
        else:
            runs.append((i, j))
        i = j
    return runs


def _inactive(reason: str = "声音过小或有效人声不足") -> dict[str, Any]:
    return {
        "active": False,
        "kind": "unknown",
        "label": "未检测到有效人声",
        "short_label": "待识别",
        "confidence": 0.0,
        "score": 50.0,
        "reason": reason,
        "features": {},
    }


def classify_singing_speech(samples: np.ndarray, sr: int = KIND_SR) -> dict[str, Any]:
    """判断一段声音更像唱歌还是说话。

    返回 kind：``singing`` / ``speech`` / ``unknown``；label：``唱歌`` / ``说话`` / ``未检测到有效人声``。
    """
    x = np.asarray(samples, dtype=np.float32).ravel()
    if x.size < int(0.35 * KIND_SR):
        return _inactive("窗口过短（不足 0.35 秒）")
    if not np.isfinite(x).all():
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    x = np.clip(x, -2.0, 2.0)
    if sr != KIND_SR:
        x = _resample_linear(x, int(sr))
    ff = _frame_features(x)
    if ff is None:
        return _inactive("窗口过短（不足 0.40 秒）")
    rms_db, flat, ac_peak, f0 = ff["rms_db"], ff["flat"], ff["ac_peak"], ff["f0"]
    n_frames = len(rms_db)
    frame_s = _HOP / KIND_SR

    # 自适应活动阈值：安静房间用底噪 + 8 dB；持续大音量（如整首伴奏）用峰值 - 24 dB
    peak_db = float(np.percentile(rms_db, 92))
    floor_db = float(np.percentile(rms_db, 10))
    if peak_db < -55.0:
        return _inactive("声音过小或接近静音")
    if peak_db - floor_db < 12.0:
        thr = max(-62.0, peak_db - 24.0)
    else:
        thr = max(floor_db + 8.0, -62.0)
    active = rms_db > thr
    n_active = int(np.sum(active))
    active_s = n_active * frame_s
    if n_active < 10 or active_s < 0.30:
        return _inactive("有效声音不足 0.3 秒")

    voiced = active & (ac_peak >= _AC_VOICED) & (f0 >= _PITCH_MIN) & (f0 <= _PITCH_MAX)
    n_voiced = int(np.sum(voiced))
    voiced_s = n_voiced * frame_s
    if n_voiced < _VOICED_MIN_FRAMES or voiced_s < 0.12:
        # 有明显声音却几乎没有浊音：多为纯噪声、摩擦音或气声，按说话类处理但降低置信度
        return {
            "active": True,
            "kind": "speech",
            "label": "说话",
            "short_label": "说话",
            "confidence": 25.0,
            "score": 32.0,
            "reason": "有效声音以非浊音（气声 / 噪声 / 摩擦音）为主",
            "features": {
                "active_seconds": round(active_s, 2),
                "voiced_seconds": round(voiced_s, 2),
                "voiced_ratio": round(n_voiced / max(1, n_active), 2),
            },
        }

    runs = _runs(voiced, bridge_frames=2)
    run_s = [(b - a) * frame_s for a, b in runs]
    max_run = float(max(run_s)) if run_s else 0.0
    med_run = float(np.median(run_s)) if run_s else 0.0
    onsets = int(np.sum(voiced[1:] & (~voiced[:-1]))) + (1 if voiced[0] else 0)
    trans = onsets / max(0.1, active_s)
    long03 = float(sum(d for d in run_s if d >= 0.30) / max(1e-6, n_frames * frame_s))
    long05 = float(sum(d for d in run_s if d >= 0.50) / max(1e-6, n_frames * frame_s))

    # 响度包络起伏（dB）：去均值并减去 0.22 s 滑动平均后的残差能量，只在活动帧上统计
    env = rms_db - float(np.median(rms_db[active]))
    k_smooth = 11
    kernel = np.ones(k_smooth) / k_smooth
    smooth = np.convolve(env, kernel, mode="same")
    mod = float(np.mean((env[active] - smooth[active]) ** 2))
    vratio = n_voiced / max(1, n_active)

    # 综合「像唱歌」得分：每一项归一到 [-1, 1]，正值更像唱歌
    parts = {
        "voiced_ratio": 1.15 * _clip((vratio - 0.86) / 0.12, -1.0, 1.0),
        "envelope_mod": 0.95 * _clip((17.0 - mod) / 11.0, -1.0, 1.0),
        "sustained_run": 0.75 * _clip((med_run - 0.28) / 0.22, -1.0, 1.0),
        "onset_rate": 0.75 * _clip((2.6 - trans) / 1.4, -1.0, 1.0),
        "long_voiced_share": 0.45 * _clip((long03 - 0.30) / 0.30, -1.0, 1.0),
    }
    max_weight = 1.15 + 0.95 + 0.75 + 0.75 + 0.45
    raw = float(sum(parts.values()))
    score = _clip(50.0 + 50.0 * raw / max_weight, 0.0, 100.0)
    kind = "singing" if score >= 50.0 else "speech"
    label = "唱歌" if kind == "singing" else "说话"
    conf = _clip(abs(score - 50.0) * 2.0, 0.0, 100.0)
    # 有效声音太少（不足 0.8 s）时降低置信度，提示只能参考
    if active_s < 0.8:
        conf *= 0.6
    return {
        "active": True,
        "kind": kind,
        "label": label,
        "short_label": label,
        "confidence": round(conf, 1),
        "score": round(score, 1),
        "reason": "",
        "features": {
            "active_seconds": round(active_s, 2),
            "voiced_seconds": round(voiced_s, 2),
            "voiced_ratio": round(vratio, 3),
            "max_run_s": round(max_run, 2),
            "median_run_s": round(med_run, 2),
            "onset_rate": round(trans, 2),
            "long_voiced_share": round(long03, 2),
            "long05_share": round(long05, 2),
            "envelope_mod": round(mod, 2),
            "pitch_std_semitone": round(float(np.std(69.0 + 12.0 * np.log2(np.maximum(f0[voiced], 1e-3) / 440.0))), 2),
            "median_flatness": round(float(np.median(flat[active])), 4),
            "parts": {k: round(float(v), 3) for k, v in parts.items()},
        },
    }


__all__ = ["classify_singing_speech", "KIND_SR"]