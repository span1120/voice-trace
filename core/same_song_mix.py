"""同曲鉴定 · 全段干声自动对齐、拼合试听与分轨对比（v1.26）。

功能：
1. 两段原曲各自用 Demucs 分离人声（在 app / same_song_runner 完成），这里读取分离后的
   A/B 干声（44.1 kHz 单声道）与原始混音，伴奏 = 原曲 − 人声。
2. **整段自动对齐**：先用 10 fps 音级 + MFCC 联合特征做 librosa DTW 粗对齐，再在
   100 fps 音高/音级轮廓上做 ±150 ms 带宽、带斜率惩罚的局部细对齐，并用 ±250 ms
   残差搜索修正整体延迟，得到 A 时间轴 → B 时间的连续映射；再把 B 段干声按该映射
   时间伸缩（动态时间规整重采样），与 A 干声逐段对齐。
3. 预生成可直接播放的 MP3：
   - vocals_aligned_both  自动对齐后的两段干声拼合（A+B；默认主试听）
   - vocals_aligned_diff  对齐后干声反相差异（A − B；越接近静音越像同一模板）
   - b_vocals_aligned     B 干声（已对齐到 A 时间轴，可和 A 直接切换对比）
   - vocals_both / vocal_diff  仅按有效起点对齐、不做时间伸缩的旧版对照
   - mix_both / accomp_both / a_vocals / b_vocals / a_accomp / b_accomp
4. `vocal_identity` 在**整段对齐干声**上给出：
   - 分块局部微对齐后的波形相关（中位/能量加权）与反相残留 dB；
   - 对齐后音高绝对偏差中位/P90、扣除整体移调后的残余偏差、音高轨迹相关；
   - 覆盖时长、对齐路径伸缩量；用于辅助人工听审「像不像同一条模板/同一次录音的复制」。

边界：Demucs 分离误差、重编码/有损压缩、移调、响度归一与混音处理都会改变波形相关；
低相关不能反推为真人，高相关也不等同于 AI 定性；全部指标仅作人工听审与切片复核旁证。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .audio_io import decode_audio, find_ffmpeg, run_cmd

log = logging.getLogger("voicetrace.same_song_mix")

SAME_MIX_VERSION = 2
SAME_MIX_SR = 44100
SAME_MIX_MAX_SECONDS = 360.0
SAME_MIX_ARTIFACT_NAMES = (
    "mix_both.mp3",
    "vocals_aligned_both.mp3",
    "vocals_aligned_diff.mp3",
    "b_vocals_aligned.mp3",
    "vocals_both.mp3",
    "accomp_both.mp3",
    "vocal_diff.mp3",
    "a_vocals.mp3",
    "b_vocals.mp3",
    "a_accomp.mp3",
    "b_accomp.mp3",
)
SAME_MIX_TRACK_META: dict[str, dict[str, str]] = {
    "mix_both": {
        "label": "原曲 A+B 拼合",
        "short": "原曲拼合",
        "hint": "两段原曲按有效演唱起点对齐后叠加；仍可能包含伴奏，仅用于直观听两遍演唱的节奏与处理差别。",
    },
    "vocals_aligned_both": {
        "label": "干声自动对齐拼合（A+B）",
        "short": "干声拼合",
        "hint": "两段 Demucs 分离干声先按全曲旋律/节奏做 DTW 时间对齐，再等响度叠加。真人两次独立演唱会在音高、咬字、颤音、换气处出现分叉；同模板/同源复现则会大段同相重合。",
    },
    "vocals_aligned_diff": {
        "label": "对齐干声反相差异（A − B）",
        "short": "干声反相",
        "hint": "把已自动对齐的 B 干声反相后与 A 干声相减：越接近静音说明两段干声在时间、音高、波形上越接近同一模板；残留越响说明差异越明显。",
    },
    "b_vocals_aligned": {
        "label": "B 段 · 干声（已对齐到 A 时间轴）",
        "short": "B 干声对齐",
        "hint": "B 段分离干声经 DTW 时间伸缩后对齐到 A 时间轴；与 A 干声/干声拼合播放器使用同一时间刻度，可在同一秒位直接切换对比。",
    },
    "vocals_both": {
        "label": "人声起点对齐拼合（未时间伸缩）",
        "short": "人声起点拼合",
        "hint": "仅按有效演唱起点对齐的旧版人声拼合，不做整曲时间伸缩；用于对照查看速度/结构差异造成的自然错开。",
    },
    "accomp_both": {
        "label": "伴奏 A+B 拼合",
        "short": "伴奏拼合",
        "hint": "伴奏 = 原曲 − 分离人声；两段伴奏叠加用于对比编曲、混音与节奏是否同源。",
    },
    "vocal_diff": {
        "label": "起点对齐人声反相差异（A − B，未时间伸缩）",
        "short": "人声反相（旧）",
        "hint": "仅按有效演唱起点对齐、不做时间伸缩的反相相减；速度或拖拍差异会放大残留，建议优先听「干声反相」。",
    },
    "a_vocals": {
        "label": "A 段 · 人声",
        "short": "A 人声",
        "hint": "A 段分离人声，保留原时间轴，供逐窗切片定位。",
    },
    "b_vocals": {
        "label": "B 段 · 人声",
        "short": "B 人声",
        "hint": "B 段分离人声，保留原时间轴，供逐窗切片定位。",
    },
    "a_accomp": {
        "label": "A 段 · 伴奏",
        "short": "A 伴奏",
        "hint": "A 段伴奏（原曲 − 人声），保留原时间轴。",
    },
    "b_accomp": {
        "label": "B 段 · 伴奏",
        "short": "B 伴奏",
        "hint": "B 段伴奏（原曲 − 人声），保留原时间轴。",
    },
}
SAME_MIX_TRACK_ORDER = (
    "mix_both",
    "vocals_aligned_both",
    "vocals_aligned_diff",
    "b_vocals_aligned",
    "a_vocals",
    "b_vocals",
    "vocals_both",
    "vocal_diff",
    "accomp_both",
    "a_accomp",
    "b_accomp",
)

# 整段对齐后干声身份判定分档（仅作描述，不是 AI 概率）：
# 波形相关看时间/相位/波形是否接近同一录音级；音高绝对偏差看是否同调同音高（不扣移调）。
IDENTITY_THRESHOLDS = {
    "near_identical": 0.95,
    "very_similar": 0.82,
    "similar": 0.62,
    "pitch_same_cents": 25.0,       # 绝对音高中位差 ≤25 音分视为同音高
    "pitch_shifted_cents": 60.0,    # ≥60 音分视为音调明显不同（≥0.6 个半音）
    "pitch_p90_shifted_cents": 120.0,
}

_MIX_LIMITS = [
    "干声拼合/反相差异来自 Demucs htdemucs 分离出的两段人声：分离误差、伴奏残留、重编码/有损压缩、响度归一、移调与混音处理都会改变波形相关和反相残留；相减残留不能当作司法级消音鉴定。",
    "自动对齐用 10 fps 音级 + MFCC 联合特征 DTW 做全段粗对齐，再以 100 fps 音高/音级在 ±150 ms 内做带斜率惩罚的局部细对齐（±250 ms 残差修正）；若两段版本/段落差异过大、伴奏掩蔽或人声过弱，细对齐可能失败并退回有效起点对齐。",
    "对齐会时间伸缩 B 段干声以跟随 A 段节奏；它不会做变调。若两段本身不同调，拼合试听会保留真实音高差（听感不协和），这是判断「音调是否一致」的证据，不是软件跑调。",
    "分离失败时退回原始混音的弱旁证，不提供干声拼合、干声反相与独立人声/伴奏分轨，避免把同一混音误标为人声或伴奏。",
    "高相关/低残留/音高差极小只是「同模板、同录音级复现」的强旁证，不能单独证明 AI；音调差异大更接近两次独立演唱，但 AI 换调/换模型/换参数也可能有差异，低相关不能反推一定是真人。",
]


def _emit(emit: Callable[[dict[str, Any]], None] | None, pct: int, label: str) -> None:
    if emit is None:
        return
    try:
        emit({"type": "progress", "stage": "stem_mix", "pct": int(pct), "label": label})
    except Exception:
        pass


def _fit_len(x: np.ndarray, n: int, *, pad: bool = True) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    if len(x) >= n:
        return x[:n].copy()
    if not pad:
        return x.copy()
    out = np.zeros(n, dtype=np.float32)
    out[: len(x)] = x
    return out


def _active_slice(x: np.ndarray, offset_sec: float, sr: int, max_seconds: float) -> np.ndarray:
    start = int(round(max(0.0, float(offset_sec or 0.0)) * sr))
    max_n = int(max_seconds * sr)
    if start >= len(x) - int(0.25 * sr):
        start = 0
    return np.asarray(x[start : start + max_n], dtype=np.float32)


def _norm_rms(x: np.ndarray, target: float = 0.08) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    if x.size == 0:
        return x
    rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2) + 1e-12))
    if rms < 1e-5 or not np.isfinite(rms):
        return x
    gain = float(np.clip(target / rms, 0.05, 20.0))
    return (x * gain).astype(np.float32)


def _overlay_pair(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    n = max(len(a), len(b))
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    aa = _norm_rms(_fit_len(a, n))
    bb = _norm_rms(_fit_len(b, n))
    return np.clip((aa + bb) * 0.85, -0.98, 0.98).astype(np.float32)


def _difference_pair(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    n = min(len(a), len(b))
    if n <= 0:
        return np.zeros(0, dtype=np.float32)
    aa = _norm_rms(_fit_len(a, n))
    bb = _norm_rms(_fit_len(b, n))
    return np.clip(aa - bb, -0.98, 0.98).astype(np.float32)


def _resample_to_16k(x: np.ndarray, sr: int) -> np.ndarray:
    if sr == 16000:
        return np.asarray(x, dtype=np.float32)
    if sr == 44100:
        try:
            from scipy.signal import resample_poly
            return resample_poly(np.asarray(x, dtype=np.float64), 160, 441).astype(np.float32)
        except Exception:
            pass
    # 通用回退：离散线性重采样（只在缺少 scipy 时使用）
    n_out = max(1, int(round(len(x) * 16000.0 / max(1, sr))))
    xp = np.linspace(0.0, 1.0, len(x), endpoint=False)
    fp = np.linspace(0.0, 1.0, n_out, endpoint=False)
    return np.interp(fp, xp, x).astype(np.float32)


# --------------------------------------------------------------------------- #
# v1.26 整段干声自动对齐（10 fps 音级+MFCC 粗 DTW + 100 fps ±150 ms 斜率惩罚细对齐 + ±250 ms 残差修正）
# --------------------------------------------------------------------------- #
FINE_ALIGN_FPS = 100.0
FINE_ALIGN_BAND = 15          # ±150 ms（粗 DTW 已到 ±10 ms 级，只需局部修正）
FINE_ALIGN_MAX_STEP = 3       # 每 10 ms 最多允许 B 前进 30 ms
FINE_ALIGN_PENALTY = 0.12     # 偏离粗对齐路径的二次惩罚（长音平台不再自由漂移）
FINE_ALIGN_SLOPE_PENALTY = 0.05  # 偏离粗路径局部速度的惩罚（防止抢拍/拖拍到下一音符）


def _pitch_class_matrix(f0: np.ndarray, voiced: np.ndarray) -> np.ndarray:
    """100 fps 的 12 维半音音级向量（最近半音 one-hot）；无声/清音帧为零向量。

    对齐只需要「唱的是哪个音」，不把 ±几十音分的颤音/时间拉伸微差当成不同音；
    否则长音平台内会因轻微音分漂移选错时间点。
    """
    n = len(f0)
    out = np.zeros((n, 12), dtype=np.float32)
    ok = np.asarray(voiced, dtype=bool) & np.isfinite(f0) & (f0 > 0)
    if not np.any(ok):
        return out
    midi = 69.0 + 12.0 * np.log2(np.asarray(f0[ok], dtype=np.float64) / 440.0)
    pc = np.mod(np.rint(midi).astype(int), 12)
    out[np.flatnonzero(ok), pc] = 1.0
    return out


def _coarse_warp_from_result(metrics: dict[str, Any] | None) -> tuple[np.ndarray, np.ndarray] | None:
    """读取 compare_takes 写入的 10 fps DTW 映射（A 秒 → B 秒）。"""
    if not isinstance(metrics, dict):
        return None
    dtw = metrics.get("dtw") if isinstance(metrics.get("dtw"), dict) else {}
    ta = dtw.get("warp_ta")
    tb = dtw.get("warp_tb")
    if not isinstance(ta, (list, tuple)) or not isinstance(tb, (list, tuple)) or len(ta) != len(tb) or len(ta) < 4:
        return None
    try:
        xa = np.asarray(ta, dtype=np.float64)
        xb = np.asarray(tb, dtype=np.float64)
    except Exception:
        return None
    if not (np.all(np.isfinite(xa)) and np.all(np.isfinite(xb))):
        return None
    if xa[0] < -0.5 or xb[0] < -0.5 or xa[-1] <= xa[0] + 0.2 or xb[-1] <= xb[0] + 0.05:
        return None
    return xa, xb


def _note_chroma_10fps(track: dict[str, Any]) -> np.ndarray:
    """100 fps 音高轨迹 → 10 fps 的硬半音音级矩阵（多数半音 one-hot），供粗 DTW 对齐。

    相比连续 chroma 的软分布，硬半音序列在长音平台不会因 ±30 音分漂移而慢慢跑偏；
    过渡帧落在 100 ms 窗口中间只会带来 ±100 ms 误差，由后面的 100 fps 细对齐修正。
    """
    f0 = np.asarray(track["f0"], dtype=np.float64)
    voiced = np.asarray(track["voiced"], dtype=bool)
    n_out = max(1, len(f0) // 10)
    out = np.zeros((n_out, 12), dtype=np.float32)
    need = 5
    for k in range(n_out):
        sl = slice(k * 10, (k + 1) * 10)
        v = voiced[sl] & np.isfinite(f0[sl]) & (f0[sl] > 0)
        if int(np.sum(v)) < need:
            continue
        midi = 69.0 + 12.0 * np.log2(f0[sl][v] / 440.0)
        pcs = np.mod(np.rint(midi).astype(int), 12)
        counts = np.bincount(pcs, minlength=12)
        pc = int(np.argmax(counts))
        out[k, pc] = 1.0
    return out


def _coarse_warp_from_features(feat_a: np.ndarray, feat_b: np.ndarray, fps: float = FINE_ALIGN_FPS, decim: int = 10) -> tuple[np.ndarray, np.ndarray] | None:
    """用 10 fps 的音级 + MFCC 联合特征跑 librosa DTW，得到 ±10 ms 级粗映射。

    纯音级序列在长音平台容易把两段唱成不同速度，MFCC 的起音/辅音/咬字变化能把
    粗路径锁得更准；随后 100 fps 细对齐只在 ±250 ms 内做局部修正。
    """
    try:
        import librosa
    except Exception:
        return None
    try:
        def _decimate(feat: np.ndarray) -> np.ndarray:
            n_full = max(1, int(round(len(feat) / float(decim))))
            need = n_full * decim
            arr = np.asarray(feat, dtype=np.float32)
            if len(arr) < need:
                pad = np.repeat(arr[-1:], need - len(arr), axis=0)
                arr = np.vstack([arr, pad])
            arr = arr[:need].reshape(n_full, decim, -1).mean(axis=1)
            return arr / np.maximum(np.linalg.norm(arr, axis=1, keepdims=True), 1e-6)
        ca = _decimate(feat_a)
        cb = _decimate(feat_b)
        # 零静音帧在 cosine 下 0/0 会产生 NaN；用同一常数单位向量代替，让静音只与静音低代价匹配
        for _m in (ca, cb):
            zero = np.linalg.norm(_m, axis=1) < 1e-4
            if np.any(zero):
                _m[zero] = 1.0 / np.sqrt(float(_m.shape[1]))
        n_a, n_b = len(ca), len(cb)
        def _trim_silent(m: np.ndarray) -> np.ndarray:
            nz = np.flatnonzero(np.linalg.norm(m, axis=1) > 1e-4)
            if len(nz) < 3:
                return m
            return m[: min(len(m), int(nz[-1]) + 1)]
        ca = _trim_silent(ca)
        cb = _trim_silent(cb)
        if len(ca) < 3 or len(cb) < 3:
            return None
        _, wp = librosa.sequence.dtw(
            X=ca.T, Y=cb.T, metric="cosine", global_constraints=False, backtrack=True,
        )
        wp = np.asarray(wp)
        if wp.ndim != 2 or wp.shape[0] < 3:
            return None
        wp = wp[::-1]
        ia = np.asarray(wp[:, 0], dtype=np.int64)
        jb = np.asarray(wp[:, 1], dtype=np.int64)
        ta: list[float] = []
        tb: list[float] = []
        for i in range(len(ca)):
            js = jb[ia == i]
            if len(js) == 0:
                continue
            ta.append((i + 0.5) * decim / fps)
            tb.append((float(np.mean(js)) + 0.5) * decim / fps)
        if len(ta) < 3:
            return None
        ta_arr = np.asarray(ta, dtype=np.float64)
        tb_arr = np.asarray(tb, dtype=np.float64)
        # 保证单调
        tb_arr = np.maximum.accumulate(tb_arr)
        return ta_arr, tb_arr
    except Exception as e:  # noqa: BLE001
        log.warning("coarse feature DTW failed: %s", e)
        return None


def _coarse_warp_from_tracks(pa: dict[str, Any], pb: dict[str, Any]) -> tuple[np.ndarray, np.ndarray] | None:
    """用 10 fps 硬半音音级序列 + DTW 求粗映射；支持整体移调（复用 same_song 的关键移调搜索）。"""
    try:
        from .same_song import dtw_chroma, _warp_axes
        ca = _note_chroma_10fps(pa)
        cb = _note_chroma_10fps(pb)
        # 去掉全静音尾巴，避免 DTW 把两端静音互相拉伸
        def _trim_silent(m: np.ndarray) -> np.ndarray:
            nz = np.flatnonzero(np.linalg.norm(m, axis=1) > 1e-6)
            if len(nz) < 3:
                return m
            return m[: min(len(m), int(nz[-1]) + 1)]
        ca = _trim_silent(ca)
        cb = _trim_silent(cb)
        if len(ca) < 3 or len(cb) < 3:
            return None
        dtw = dtw_chroma(ca, cb)
        warp = _warp_axes(dtw["path"], 10.0)
        ta, tb = warp["ta"], warp["tb_for_a"]
        if len(ta) < 3 or ta[-1] <= ta[0] + 0.1:
            return None
        return ta, tb
    except Exception as e:  # noqa: BLE001
        log.warning("coarse note DTW failed: %s", e)
        return None


def _coarse_warp_from_audio(a16: np.ndarray, b16: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """没有现成 F0 轨迹时，用同一套 10 fps 硬半音音级 DTW 现场求粗映射。"""
    try:
        from .same_song import pitch_track
        pa = pitch_track(a16, 16000)
        pb = pitch_track(b16, 16000)
        if int(pa["voiced"].sum()) < 8 or int(pb["voiced"].sum()) < 8:
            return None
        return _coarse_warp_from_tracks(pa, pb)
    except Exception as e:  # noqa: BLE001
        log.warning("coarse vocal warp failed: %s", e)
        return None


def _interp_extrap(x: np.ndarray, xp: np.ndarray, fp: np.ndarray) -> np.ndarray:
    """线性插值，并在粗映射时间范围外按两端局部速度线性外推（避免边沿被钳成常数）。"""
    x = np.asarray(x, dtype=np.float64)
    out = np.interp(x, xp, fp)
    n = len(xp)
    if n >= 2:
        k = min(4, n - 1)
        s_lo = (fp[k] - fp[0]) / max(1e-9, xp[k] - xp[0])
        s_hi = (fp[-1] - fp[-1 - k]) / max(1e-9, xp[-1] - xp[-1 - k])
        s_lo = float(np.clip(s_lo, 0.2, 5.0))
        s_hi = float(np.clip(s_hi, 0.2, 5.0))
        lo = x < xp[0]
        hi = x > xp[-1]
        if np.any(lo):
            out[lo] = fp[0] + (x[lo] - xp[0]) * s_lo
        if np.any(hi):
            out[hi] = fp[-1] + (x[hi] - xp[-1]) * s_hi
    return out


def _alignment_feature_matrix(
    f0: np.ndarray,
    voiced: np.ndarray,
    *,
    mfcc: np.ndarray | None = None,
    rms: np.ndarray | None = None,
    key_shift: int = 0,
) -> np.ndarray:
    """100 fps 对齐特征：半音音级 one-hot（权重 1.6）+ CMVN-MFCC（权重 0.9），逐帧 L2 归一化。

    纯音高类特征在长音平台内无法分辨「同一音唱到第几秒」，会停在错误相位；加入音色/元音
    MFCC 后，起音、辅音、颤音与咬字变化可把时间对齐锁到约 10 ms。整体移调时仅滚动音级列，
    MFCC 不随调性改变。
    """
    n = len(f0)
    note = _pitch_class_matrix(f0, voiced)
    if key_shift:
        note = np.roll(note, int(key_shift) % 12, axis=1)
    feat = np.zeros((n, 12), dtype=np.float32)
    feat[:, :12] = 1.6 * note
    if mfcc is not None:
        m = np.asarray(mfcc, dtype=np.float32)
        k = min(n, len(m))
        if k > 0:
            mm = m[:k].copy()
            norms = np.linalg.norm(mm, axis=1, keepdims=True)
            mm = mm / np.maximum(norms, 1e-6)
            if rms is not None:
                rr = np.asarray(rms[:k], dtype=np.float32)
                floor = max(1e-4, 0.025 * float(np.percentile(rr, 90)))
                mm[rr < floor] = 0.0
            out = np.zeros((n, 25), dtype=np.float32)
            out[:k, :12] = feat[:k, :12]
            out[:k, 12:] = 0.9 * mm
            feat = out
    norms = np.linalg.norm(feat, axis=1, keepdims=True)
    feat = feat / np.maximum(norms, 1e-6)
    quiet = norms[:, 0] < 1e-6
    feat[quiet] = 0.0
    return feat


def _fine_warp_path(
    f0a: np.ndarray,
    voiced_a: np.ndarray,
    f0b: np.ndarray,
    voiced_b: np.ndarray,
    coarse_ta: np.ndarray,
    coarse_tb: np.ndarray,
    fps: float = FINE_ALIGN_FPS,
    *,
    feat_a: np.ndarray | None = None,
    feat_b: np.ndarray | None = None,
) -> np.ndarray | None:
    """在粗 DTW 映射附近 ±150 ms 内做带斜率惩罚的 100 fps 带状动态规划，返回每个 A 帧对应的 B 帧。"""
    if feat_a is None:
        feat_a = _pitch_class_matrix(f0a, voiced_a)
    if feat_b is None:
        feat_b = _pitch_class_matrix(f0b, voiced_b)
    n, m = len(feat_a), len(feat_b)
    if n < 4 or m < 4:
        return None
    fa = np.asarray(feat_a, dtype=np.float32)
    fb = np.asarray(feat_b, dtype=np.float32)
    t_a = (np.arange(n, dtype=np.float64) + 0.5) / fps
    tb_coarse = _interp_extrap(t_a, np.asarray(coarse_ta, dtype=np.float64), np.asarray(coarse_tb, dtype=np.float64))
    j0 = np.clip(np.round(tb_coarse * fps - 0.5).astype(int), 0, m - 1)
    d0 = np.gradient(tb_coarse * fps)
    d0 = np.clip(d0, 0.2, 2.5)

    INF = 1e12
    K = FINE_ALIGN_BAND
    max_step = FINE_ALIGN_MAX_STEP
    prev_dp = None
    prev_lo = prev_hi = 0
    los: list[int] = []
    bps: list[np.ndarray] = []
    for i in range(n):
        lo = max(0, int(j0[i]) - K)
        hi = min(m - 1, int(j0[i]) + K)
        js = np.arange(lo, hi + 1, dtype=np.int32)
        los.append(lo)
        f_ai = fa[i]
        nb = fb[js]
        na = float(np.linalg.norm(f_ai))
        nbs = np.linalg.norm(nb, axis=1)
        az = na < 1e-6
        bz = nbs < 1e-6
        if az and np.all(bz):
            local = np.zeros(len(js), dtype=np.float64)
        elif az:
            local = np.where(bz, 0.0, 1.25)
        else:
            cos = (nb @ f_ai) / np.maximum(nbs * na, 1e-8)
            cost = 1.0 - np.clip(cos, -1.0, 1.0)
            local = np.where(bz, 1.25, cost)
        local = np.asarray(local, dtype=np.float64)
        local += FINE_ALIGN_PENALTY * ((js - j0[i]) / max(1, K)) ** 2
        if prev_dp is None:
            dp = local + 0.05 * np.abs(js - j0[i]) / max(1, K)
            bps.append(np.zeros(len(js), dtype=np.uint8))
        else:
            cand = []
            for d in range(max_step + 1):
                idx = js - d
                vals = np.full(len(js), INF, dtype=np.float64)
                inside = (idx >= prev_lo) & (idx <= prev_hi)
                if np.any(inside):
                    vals[inside] = prev_dp[idx[inside] - prev_lo]
                vals = vals + FINE_ALIGN_SLOPE_PENALTY * float((d - d0[i]) ** 2)
                cand.append(vals)
            stack = np.vstack(cand)
            best_d = np.argmin(stack, axis=0).astype(np.uint8)
            dp = stack[best_d, np.arange(len(js))] + local
            bps.append(best_d)
        prev_dp, prev_lo, prev_hi = dp, lo, hi

    # 末帧：优先贴近粗路径终点；找不到有效路径则返回 None
    last_js = np.arange(prev_lo, prev_hi + 1, dtype=np.int32)
    if prev_dp is None or not np.any(np.isfinite(prev_dp)) or float(np.min(prev_dp)) >= INF * 0.5:
        return None
    end_scores = prev_dp + 0.05 * np.abs(last_js - j0[-1]) / max(1, K)
    j = int(last_js[int(np.argmin(end_scores))])
    path = np.empty(n, dtype=np.int32)
    for i in range(n - 1, -1, -1):
        path[i] = j
        if i > 0:
            d = int(bps[i][j - los[i]])
            j -= d
            if j < 0:
                return None
    if path[0] < 0 or np.any(np.diff(path) < 0):
        return None
    return path


def _smooth_warp_curve(tb: np.ndarray, fps: float = FINE_ALIGN_FPS) -> np.ndarray:
    """对 100 fps 的 B 时间映射做高斯平滑，避免整数帧阶梯导致相位跳变与频率毛刺。

    保留 ~0.1 s 以上的速度变化（真人拖拍、加速、停顿），只抹掉 10 ms 帧量化的锯齿。
    """
    tb = np.asarray(tb, dtype=np.float64)
    if len(tb) < 5:
        return tb.copy()
    sigma = max(2.0, 0.12 * fps)       # 120 ms 高斯核
    radius = int(max(4, round(3.0 * sigma)))
    xs = np.arange(-radius, radius + 1, dtype=np.float64)
    k = np.exp(-0.5 * (xs / sigma) ** 2)
    k /= k.sum()
    # 两端用局部线性外推补齐，避免常数边界把开头/结尾 0.1–0.2 s 拖慢或拉快
    kk = min(24, len(tb) - 1)
    d_lo = float(np.median(np.diff(tb[:kk + 1]))) if kk >= 1 else 0.0
    d_hi = float(np.median(np.diff(tb[-kk - 1:]))) if kk >= 1 else 0.0
    d_lo = float(np.clip(d_lo, 0.0, 0.05))   # 每 10 ms 最多 50 ms
    d_hi = float(np.clip(d_hi, 0.0, 0.05))
    left = tb[0] - d_lo * np.arange(radius, 0, -1, dtype=np.float64)
    right = tb[-1] + d_hi * np.arange(1, radius + 1, dtype=np.float64)
    padded = np.concatenate([left, tb, right])
    out = np.convolve(padded, k[:], mode="valid")
    # 平滑不改变整体单调性；数值误差兜底
    out = np.maximum(out, 0.0)
    return out


def _warp_signal(x: np.ndarray, sr: int, t_a: np.ndarray, t_b: np.ndarray, n_out: int | None = None) -> np.ndarray:
    """按 A 时间轴 → B 时间映射（t_a/t_b 秒）线性重采样 B 信号；不改变音高。"""
    x = np.asarray(x, dtype=np.float32).reshape(-1)
    if len(x) < 2 or len(t_a) < 2:
        return x.copy()
    n_out = int(n_out if n_out is not None else round(float(t_a[-1]) * sr) + 1)
    n_out = max(1, n_out)
    t_out = np.arange(n_out, dtype=np.float64) / sr
    tb = np.interp(t_out, t_a, t_b, left=t_b[0], right=t_b[-1])
    src_idx = tb * sr
    src_idx = np.clip(src_idx, 0.0, len(x) - 1.001)
    left = np.floor(src_idx).astype(np.int64)
    frac = (src_idx - left).astype(np.float32)
    out = x[left] * (1.0 - frac) + x[left + 1] * frac
    # A 明显长于 B 有效对齐范围时，超出部分置零，避免把 B 尾帧常数拖成直流
    beyond = t_out > float(t_a[-1]) + 0.08
    if np.any(beyond):
        out[beyond] = 0.0
    return out.astype(np.float32)


def _pearson_np(a: np.ndarray, b: np.ndarray) -> float | None:
    a = np.asarray(a, dtype=np.float64)
    b = np.asarray(b, dtype=np.float64)
    if len(a) < 3 or len(b) < 3:
        return None
    a = a - a.mean()
    b = b - b.mean()
    den = float(np.sqrt(np.sum(a * a) * np.sum(b * b)))
    if den < 1e-12:
        return None
    return float(np.sum(a * b) / den)


def _residual_lag_curve(a16: np.ndarray, b16: np.ndarray, sr: int = 16000) -> tuple[np.ndarray, np.ndarray] | None:
    """对齐后再以 1 s 块 / 0.25 s 步做较宽（±250 ms）波形互相关，估计剩余时差并平滑。

    音级/MFCC DTW 只保证「大致同步到音符/音节」，同源录音的相位可能仍差几十毫秒；
    这一步只保留相关 ≥0.65 的可靠块（同源/高度相似时才有可靠波形峰），不同演唱/不同音高
    找不到可靠峰则返回 None，不做任何位移。返回 (centers_sec, lag_sec)：lag 为正表示 b 仍滞后，
    需要把 B 的取样时间前移。
    """
    n = min(len(a16), len(b16))
    if n < int(1.0 * sr):
        return None
    try:
        from scipy import signal
    except Exception:
        return None
    a = np.asarray(a16[:n], dtype=np.float64)
    b = np.asarray(b16[:n], dtype=np.float64)
    win = int(1.0 * sr)
    hop = int(0.25 * sr)
    max_lag = int(round(0.25 * sr))
    floor = max(1.0e-4, 0.03 * float(np.percentile(np.abs(a), 90)))
    centers: list[float] = []
    lags: list[float] = []
    for s in range(0, max(1, n - win + 1), hop):
        aa = a[s:s + win]
        bb = b[s:s + win]
        if len(aa) < win:
            break
        ra = float(np.sqrt(np.mean(aa * aa) + 1e-16))
        rb = float(np.sqrt(np.mean(bb * bb) + 1e-16))
        if ra < floor or rb < floor:
            continue
        aa = aa - aa.mean()
        bb = bb - bb.mean()
        na = float(np.sqrt(np.sum(aa * aa) + 1e-16))
        nb = float(np.sqrt(np.sum(bb * bb) + 1e-16))
        if na < 1e-7 or nb < 1e-7:
            continue
        cc = signal.correlate(aa, bb, mode="full", method="fft")
        lag_arr = signal.correlation_lags(len(aa), len(bb), mode="full")
        m = np.abs(lag_arr) <= max_lag
        if not np.any(m):
            continue
        idxs = np.flatnonzero(m)
        cc_m = cc[idxs]
        kbest = int(np.argmax(cc_m))
        corr = float(cc_m[kbest] / (na * nb))
        if not np.isfinite(corr) or corr < 0.65:
            continue
        # 周期信号会有多个等高峰：在峰值的 98% 以内选离 0 最近的，避免整周期跳变
        near = idxs[cc_m >= 0.98 * cc_m[kbest]]
        k = int(near[np.argmin(np.abs(lag_arr[near]))])
        centers.append((s + win / 2.0) / sr)
        lags.append(float(lag_arr[k]) / sr)
    if not centers or len(centers) < 2:
        return None
    c_arr = np.asarray(centers, dtype=np.float64)
    l_arr = np.asarray(lags, dtype=np.float64)
    # 3 点中值滤波去掉单块倍周期/误峰跳变
    if len(l_arr) >= 3:
        pad = np.pad(l_arr, (1, 1), mode="edge")
        l_arr = np.median(np.stack([pad[:-2], pad[1:-1], pad[2:]]), axis=0)
    l_arr = np.clip(l_arr, -0.25, 0.25)
    return c_arr, l_arr


def _block_wave_corr(a16: np.ndarray, b16: np.ndarray, sr: int = 16000) -> dict[str, Any]:
    """整段对齐后的分块波形相关（2 s 块 / 1 s 步，每块 ±12 ms 微对齐取最大正相关）。"""
    n = min(len(a16), len(b16))
    if n < int(0.8 * sr):
        return {"available": False, "corr": None, "blocks": 0}
    a = np.asarray(a16[:n], dtype=np.float32)
    b = np.asarray(b16[:n], dtype=np.float32)
    win = int(2.0 * sr)
    hop = int(1.0 * sr)
    if n < win:
        win, hop = n, n
    rms90 = float(np.percentile(np.abs(a), 90))
    floor = max(1.2e-4, 0.035 * rms90)
    max_lag = int(round(0.012 * sr))
    corrs: list[float] = []
    weights: list[float] = []
    lags_ms: list[float] = []
    try:
        from scipy import signal
        have_sig = True
    except Exception:
        have_sig = False
    for s in range(0, max(1, n - win + 1), hop):
        aa = a[s:s + win].astype(np.float64)
        bb = b[s:s + win].astype(np.float64)
        if len(aa) < int(0.5 * sr) or len(bb) < int(0.5 * sr):
            continue
        ra = float(np.sqrt(np.mean(aa * aa) + 1e-16))
        rb = float(np.sqrt(np.mean(bb * bb) + 1e-16))
        if ra < floor or rb < floor:
            continue
        aa = aa - aa.mean()
        bb = bb - bb.mean()
        na = float(np.sqrt(np.sum(aa * aa) + 1e-16))
        nb = float(np.sqrt(np.sum(bb * bb) + 1e-16))
        if na < 1e-7 or nb < 1e-7:
            continue
        if have_sig and len(aa) >= 8:
            cc = signal.correlate(aa, bb, mode="full", method="fft")
            lags = signal.correlation_lags(len(aa), len(bb), mode="full")
            m = np.abs(lags) <= max_lag
            if not np.any(m):
                m = np.ones_like(lags, dtype=bool)
            idxs = np.flatnonzero(m)
            k = idxs[int(np.argmax(cc[idxs]))]
            corr = float(cc[k] / (na * nb))
            lag_ms = float(lags[k]) / sr * 1000.0
        else:
            corr = float(np.dot(aa, bb) / (na * nb))
            lag_ms = 0.0
        if not np.isfinite(corr):
            continue
        corrs.append(float(np.clip(corr, -1.0, 1.0)))
        weights.append(min(ra, rb) ** 2)
        lags_ms.append(lag_ms)
    if not corrs:
        return {"available": False, "corr": None, "blocks": 0}
    c = np.asarray(corrs, dtype=np.float64)
    w = np.asarray(weights, dtype=np.float64)
    w_sum = float(w.sum()) + 1e-12
    w_mean = float(np.sum(c * w) / w_sum)
    # 若某块反相为负，整体极性翻转由调用方处理；这里同时报告有符号中位与 P10。
    return {
        "available": True,
        "corr": round(w_mean, 4),
        "median": round(float(np.median(c)), 4),
        "p10": round(float(np.percentile(c, 10)), 4),
        "p90": round(float(np.percentile(c, 90)), 4),
        "blocks": int(len(c)),
        "micro_lag_ms_median": round(float(np.median(lags_ms)), 2),
        "micro_lag_ms_abs_p90": round(float(np.percentile(np.abs(lags_ms), 90)), 2),
    }


def align_and_compare_vocals(
    vocals_a: np.ndarray,
    vocals_b: np.ndarray,
    sr: int,
    *,
    offset_a: float = 0.0,
    offset_b: float = 0.0,
    max_seconds: float = SAME_MIX_MAX_SECONDS,
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """整段干声自动对齐并计算波形/音高一致性（描述性，不作 AI 概率）。

    返回：aligned_b（与 A 等长、已时间伸缩的 44.1k 干声）、对齐摘要与统计。
    对齐失败时回退有效起点直接对齐，并标注 aligned=False。
    """
    a_full = _active_slice(vocals_a, offset_a, sr, max_seconds)
    b_full = _active_slice(vocals_b, offset_b, sr, max_seconds)
    n_a, n_b = len(a_full), len(b_full)
    if min(n_a, n_b) < int(0.3 * sr):
        return {"available": False, "reason": "有效干声不足 0.3 秒，无法对齐比较。"}
    # v1.26：不把两段截成同样长度——速度/时长不同时保留 A 的完整时间轴，
    # 让 DTW 把较短的 B 时间伸缩/截尾映射到 A；若 B 更长则多余尾部不参与 A 轴。
    a16 = _resample_to_16k(a_full, sr)
    b16 = _resample_to_16k(b_full, sr)

    base: dict[str, Any] = {
        "version": 2,
        "available": False,
        "aligned": False,
        "aligned_by": "active_vocal_start",
        "aligned_seconds": round(n_a / sr, 2),
        "a_duration": round(n_a / sr, 2),
        "b_duration": round(n_b / sr, 2),
        "offset_a": round(float(offset_a), 3),
        "offset_b": round(float(offset_b), 3),
        "time_scale_ratio": 1.0,
        "fine_warp_band_ms": FINE_ALIGN_BAND * 10,
        "source": "vocals_44k_demucs",
    }
    aligned_b = b_full.copy()
    path = None
    ta = tb = None
    pa = pb = None
    feat_a = feat_b = None
    # 1) 特征与粗映射：10 fps 音级 + MFCC 联合特征 DTW（librosa，Cython）得到 ±10 ms 级粗路径；
    #    不可用时才退回纯硬半音 DTW / compare_takes 的历史路径。
    coarse_src = "note_mfcc_dtw_10fps"
    coarse = None
    try:
        from .same_song import pitch_track, mfcc_track, _best_key_shift
        pa = pitch_track(a16, 16000)
        pb = pitch_track(b16, 16000)
        # 100 fps 对齐特征：音级 + MFCC；移调时只滚动 B 的音级列
        ma = mfcc_track(a16, 16000, hop=160, n_fft=1024)
        mb = mfcc_track(b16, 16000, hop=160, n_fft=1024)
        try:
            ca10 = _note_chroma_10fps(pa)
            cb10 = _note_chroma_10fps(pb)
            key_shift, _ = _best_key_shift(ca10, cb10)
        except Exception:
            key_shift = 0
        feat_a = _alignment_feature_matrix(pa["f0"], pa["voiced"], mfcc=ma["mfcc"], rms=ma["rms"], key_shift=0)
        feat_b = _alignment_feature_matrix(pb["f0"], pb["voiced"], mfcc=mb["mfcc"], rms=mb["rms"], key_shift=key_shift)
        coarse = _coarse_warp_from_features(feat_a, feat_b)
        if coarse is None:
            coarse_src = "note_chroma_dtw"
            coarse = _coarse_warp_from_tracks(pa, pb)
    except Exception as e:  # noqa: BLE001
        log.warning("features for alignment failed: %s", e)
    if coarse is None:
        coarse = _coarse_warp_from_result(metrics)
        coarse_src = "compare_takes_dtw"
    # 2) 细对齐（100 fps，在粗映射附近 ±150 ms 内联合音级+MFCC 追踪，带斜率惩罚）
    if coarse is not None and pa is not None and pb is not None and feat_a is not None and feat_b is not None:
        try:
            path = _fine_warp_path(
                pa["f0"], pa["voiced"], pb["f0"], pb["voiced"], coarse[0], coarse[1],
                feat_a=feat_a, feat_b=feat_b,
            )
            if path is not None:
                ta = (np.arange(len(path), dtype=np.float64) + 0.5) / FINE_ALIGN_FPS
                tb_raw = (np.asarray(path, dtype=np.float64) + 0.5) / FINE_ALIGN_FPS
                tb = _smooth_warp_curve(tb_raw)
                aligned_b = _warp_signal(b_full, sr, ta, tb, n_out=len(a_full))
                base.update({
                    "aligned": True,
                    "aligned_by": "dtw_fine_100fps",
                    "coarse_source": coarse_src,
                })
        except Exception as e:  # noqa: BLE001
            log.warning("fine vocal alignment failed: %s", e)
            path = None

    if path is None:
        # 回退：直接按有效起点对齐（旧版行为）
        aligned_b = b_full.copy()
        ta = (np.arange(len(a16), dtype=np.float64) + 0.5) / FINE_ALIGN_FPS
        tb = (np.arange(min(len(b16), len(a16)), dtype=np.float64) + 0.5) / FINE_ALIGN_FPS
        if len(tb) < len(ta):
            tb = np.pad(tb, (0, len(ta) - len(tb)), mode="edge")
        tb = tb[:len(ta)]
    else:
        base["time_scale_ratio"] = round(float((tb[-1] - tb[0]) / max(1e-6, ta[-1] - ta[0])), 4)

    # 3) 音频级残差微调：若粗/细 DTW 后两段干声仍高度相似（相关 ≥0.55），用 1 s 块波形互相关
    #    估计剩余的毫秒级时差，把 B 的取样时间进一步前移/后移（仅可靠块），使同源拼合尽量同相。
    b16_aligned = _warp_signal(b16, 16000, ta, tb, n_out=len(a16))
    n = min(len(a16), len(b16_aligned))
    if n < int(0.3 * 16000):
        base["reason"] = "对齐后有效干声过短。"
        return base
    wave0 = _block_wave_corr(a16[:n], b16_aligned[:n], 16000)
    residual_correction_ms = None
    # 放宽触发：DTW 可能仍有几十毫秒相位差，先做 ±250 ms 块级互相关；没有可靠同源峰则返回 None。
    lag_curve = _residual_lag_curve(a16[:n], b16_aligned[:n], 16000)
    if lag_curve is not None:
        centers, lags_sec = lag_curve
        lag_t = np.interp(ta, centers, lags_sec, left=lags_sec[0], right=lags_sec[-1])
        # lag 为正表示 B 仍滞后：把 B 取样时间前移（tb − lag）
        tb_ref = np.maximum(0.0, np.minimum((len(b_full) - 1) / sr, tb - lag_t))
        if np.median(np.abs(lag_t)) >= 0.0001:
            aligned_b = _warp_signal(b_full, sr, ta, tb_ref, n_out=len(a_full))
            b16_aligned = _warp_signal(b16, 16000, ta, tb_ref, n_out=len(a16))
            n = min(len(a16), len(b16_aligned))
            residual_correction_ms = round(float(np.median(lag_t) * 1000.0), 2)
            base["residual_waveform_correction_ms"] = residual_correction_ms
            base["residual_waveform_correction_mode"] = "wide_block_xcorr_median_smooth"
            base["residual_waveform_correction_blocks"] = int(len(centers))

    # 4) 极性检查：同一模板若被反相导出，先翻正 B，避免拼合抵消
    aa = a16[:n].astype(np.float64)
    bb = b16_aligned[:n].astype(np.float64)
    dot = float(np.mean(aa * bb))
    polarity_flipped = False
    if dot < -1e-9:
        rms_a = float(np.sqrt(np.mean(aa * aa) + 1e-16))
        rms_b = float(np.sqrt(np.mean(bb * bb) + 1e-16))
        # 仅当全局相关明确为负（同源反相）才翻转；不同演唱的随机负相关不翻。
        if rms_a > 1e-6 and rms_b > 1e-6 and dot / (rms_a * rms_b) < -0.25:
            aligned_b = -aligned_b
            b16_aligned = -b16_aligned
            bb = -bb
            polarity_flipped = True
    base["polarity_flipped"] = polarity_flipped

    # 5) 波形相关（整段分块 + 微对齐）
    wave = _block_wave_corr(a16[:n], b16_aligned[:n], 16000)
    ra = float(np.sqrt(np.mean(aa * aa) + 1e-16))
    rb = float(np.sqrt(np.mean(bb * bb) + 1e-16))
    if ra > 1e-6 and rb > 1e-6:
        aa_n = aa / ra
        bb_n = bb / rb
        diff = aa_n - bb_n
        residual_db = 20.0 * float(np.log10(float(np.sqrt(np.mean(diff * diff) + 1e-12)) + 1e-9))
        residual_db = float(np.clip(residual_db, -45.0, 12.0))
        global_corr = float(np.mean(aa_n * bb_n))
    else:
        residual_db = None
        global_corr = None

    # 5) 音高偏差（绝对，不扣移调；以及扣除整体移调后的残余）
    pitch: dict[str, Any] = {
        "available": False,
        "voiced_overlap_seconds": 0.0,
        "pitch_abs_median_cents": None,
        "pitch_abs_p90_cents": None,
        "pitch_shift_cents": None,
        "pitch_resid_median_cents": None,
        "pitch_resid_p90_cents": None,
        "pitch_corr": None,
    }
    try:
        from .same_song import pitch_track
        if pa is None or pb is None:
            pa = pitch_track(a16, 16000)
            pb = pitch_track(b16, 16000)
        f0a, f0b = pa["f0"], pb["f0"]
        if path is not None:
            f0b_w = f0b[np.asarray(path, dtype=np.int64)]
            va = pa["voiced"]
            vb = pb["voiced"][np.asarray(path, dtype=np.int64)]
        else:
            m = min(len(f0a), len(f0b))
            f0a = f0a[:m]
            f0b_w = f0b[:m]
            va = pa["voiced"][:m]
            vb = pb["voiced"][:m]
        both = va & vb & np.isfinite(f0a) & np.isfinite(f0b_w) & (f0a > 0) & (f0b_w > 0)
        ov = float(both.sum()) / FINE_ALIGN_FPS
        pitch["voiced_overlap_seconds"] = round(ov, 2)
        if both.sum() >= int(0.5 * FINE_ALIGN_FPS):
            ca = 1200.0 * np.log2(f0a[both].astype(np.float64) / 440.0)
            cb = 1200.0 * np.log2(f0b_w[both].astype(np.float64) / 440.0)
            diff = ca - cb
            shift = float(np.median(diff))
            resid = diff - shift
            abs_dev = np.abs(diff)
            pitch.update({
                "available": True,
                "pitch_abs_median_cents": round(float(np.median(abs_dev)), 1),
                "pitch_abs_p90_cents": round(float(np.percentile(abs_dev, 90)), 1),
                "pitch_shift_cents": round(shift, 1),
                "pitch_resid_median_cents": round(float(np.median(np.abs(resid))), 1),
                "pitch_resid_p90_cents": round(float(np.percentile(np.abs(resid), 90)), 1),
                "pitch_corr": round(float(_pearson_np(ca, cb) or 0.0), 3),
            })
    except Exception as e:  # noqa: BLE001
        log.warning("aligned pitch stats failed: %s", e)

    base.update({
        "available": True,
        "wave_corr": wave.get("corr"),
        "wave_corr_median": wave.get("median"),
        "wave_corr_p10": wave.get("p10"),
        "wave_corr_blocks": wave.get("blocks", 0),
        "micro_lag_ms_median": wave.get("micro_lag_ms_median"),
        "global_corr": round(global_corr, 4) if global_corr is not None else None,
        "residual_db": round(residual_db, 2) if residual_db is not None else None,
        "pitch": pitch,
    })
    base["pitch_abs_median_cents"] = pitch["pitch_abs_median_cents"]
    base["pitch_abs_p90_cents"] = pitch["pitch_abs_p90_cents"]
    base["pitch_shift_cents"] = pitch["pitch_shift_cents"]
    base["pitch_resid_median_cents"] = pitch["pitch_resid_median_cents"]
    base["pitch_resid_p90_cents"] = pitch["pitch_resid_p90_cents"]
    base["pitch_corr"] = pitch["pitch_corr"]
    base["aligned_b"] = aligned_b
    base["aligned_a"] = a_full
    verdict = classify_vocal_identity(base)
    base.update(verdict)
    return base


def classify_vocal_identity(st: dict[str, Any]) -> dict[str, Any]:
    """把对齐后的波形/音高统计翻译成可读档位（仅描述，不是 AI 概率）。"""
    if not st.get("available"):
        return {"level": "unavailable", "label": "不可用", "tone": "neutral",
                "summary": st.get("reason") or "干声不足，无法评估。"}
    corr = st.get("wave_corr")
    pmed = st.get("pitch_abs_median_cents")
    pp90 = st.get("pitch_abs_p90_cents")
    pshift = st.get("pitch_shift_cents")
    resid = st.get("residual_db")
    th = IDENTITY_THRESHOLDS
    pitch_shifted = bool((pmed is not None and pmed >= th["pitch_shifted_cents"])
                         or (pp90 is not None and pp90 >= th["pitch_p90_shifted_cents"]))
    pitch_same = bool(pmed is not None and pmed <= th["pitch_same_cents"])
    aligned_note = "整段已自动时间对齐" if st.get("aligned") else "仅有效起点对齐（自动对齐未成功）"
    p_txt = (f"音高绝对偏差中位 {pmed:.1f} / P90 {pp90:.1f} 音分" if (pmed is not None and pp90 is not None)
             else "音高偏差不可用")
    c_txt = (f"对齐波形相关 {corr * 100:.1f}%" if corr is not None else "波形相关不可用")
    r_txt = (f"、反相残留 {resid:.1f} dB" if resid is not None else "")
    pcorr = st.get("pitch_corr")
    presid_p90 = st.get("pitch_resid_p90_cents")
    ov_sec = st.get("voiced_overlap_seconds")
    pitch_detail = st.get("pitch")
    if ov_sec is None and isinstance(pitch_detail, dict):
        ov_sec = pitch_detail.get("voiced_overlap_seconds")
    contour_ultra = bool(
        pcorr is not None and pcorr >= 0.993
        and presid_p90 is not None and presid_p90 <= 8.0
        and (ov_sec is None or ov_sec >= 2.0)
    )
    contour_strong = bool(
        pcorr is not None and pcorr >= 0.985
        and presid_p90 is not None and presid_p90 <= 15.0
        and (ov_sec is None or ov_sec >= 2.0)
    )
    if (corr is None or corr < th["near_identical"]) and contour_ultra and not pitch_shifted:
        return {
            "level": "near_identical", "label": "几乎听不出差异（音高轨迹同源级 / 同模板强旁证）", "tone": "ai",
            "summary": (f"{aligned_note}：{c_txt}，{p_txt}；扣除整体移调后音高轨迹相关 {pcorr * 100:.1f}%、"
                        f"残余偏差 P90 {presid_p90:.1f} 音分（时间伸缩/微小时差错位会让波形相位相关偏低，不代表两次独立演唱）。"
                        "两段干声在整段音高轨迹上几乎逐音重合，像同一模板/同源音频的时间伸缩或再导出；"
                        "这是「不是两次独立演唱」的强旁证，但仍需结合单文件检测与来源核对，不能仅凭拼合听感定性 AI。"),
        }
    if pitch_shifted and (corr is not None and corr < th["very_similar"]):
        return {
            "level": "different_pitch", "label": "音调明显不一致（更像两次独立演唱 / 不同调）", "tone": "neutral",
            "summary": (f"{aligned_note}：{p_txt}（整体音高差 {pshift:+.0f} 音分），{c_txt}{r_txt}。"
                        "混在一起听通常会明显不协和或分叉；这与真人不同时期、不同调/不同状态的独立演唱相符，"
                        "但 AI 换调、换模型或移调导出也可能不同，不能单凭音调差异反推一定是真人。"),
        }
    if corr is not None and corr >= th["near_identical"] and pitch_same:
        return {
            "level": "near_identical", "label": "几乎听不出差异（同录音级 / 同模板强旁证）", "tone": "ai",
            "summary": (f"{aligned_note}：{c_txt}（≥{th['near_identical']*100:.0f}% 同录音级），{p_txt}{r_txt}。"
                        "两段干声在时间、音高与波形上大段重合，像同一模板/同一次录音的复制或再导出；"
                        "这是「不是两次独立演唱」的强旁证，但仍需结合单文件检测与来源核对，不能仅凭拼合听感定性 AI。"),
        }
    if corr is not None and corr >= th["very_similar"] and (pitch_same or (st.get("pitch_resid_median_cents") or 999) <= 35):
        return {
            "level": "very_similar", "label": "高度相似（疑似同模板 / 同源复现）", "tone": "warn",
            "summary": (f"{aligned_note}：{c_txt}，{p_txt}{r_txt}。"
                        "大段对齐后仍高度重合，值得重点复核为同一模板/同源生成；同一位歌手的同编曲重唱、强修音或重编码也可能接近，不能单独定性。"),
        }
    if contour_strong and not pitch_shifted:
        return {
            "level": "very_similar", "label": "高度相似（音高轨迹疑似同模板 / 同源复现）", "tone": "warn",
            "summary": (f"{aligned_note}：{c_txt}，{p_txt}；扣除整体移调后音高轨迹相关 {pcorr * 100:.1f}%、"
                        f"残余偏差 P90 {presid_p90:.1f} 音分（时间伸缩/微小时差错位会让波形相位相关偏低）。"
                        "整段音高轨迹高度重合，值得重点复核为同一模板/同源生成；同一位歌手的同编曲重唱、强修音或重编码也可能接近，不能单独定性。"),
        }
    if corr is not None and corr >= th["similar"]:
        return {
            "level": "similar", "label": "部分相似（未达同模板级）", "tone": "neutral",
            "summary": (f"{aligned_note}：{c_txt}，{p_txt}{r_txt}。"
                        "部分段落有相似结构，但整体差异未达到模板级；请结合局部窗口、五维一致度与人工听审。"),
        }
    return {
        "level": "different", "label": "差异明显（更像两次独立演唱）", "tone": "neutral",
        "summary": (f"{aligned_note}：{c_txt}，{p_txt}{r_txt}。"
                    "对齐后未发现大范围同相重合，音高/时机/波形有可见分叉，更接近两次独立演唱；"
                    "但 AI 换模型/换参数也能生成差异明显的版本，低相似不能反推一定是真人。"),
    }


def vocal_difference_stats(
    vocals_a: np.ndarray,
    vocals_b: np.ndarray,
    sr: int,
    *,
    offset_a: float = 0.0,
    offset_b: float = 0.0,
    max_seconds: float = 30.0,
) -> dict[str, Any]:
    """计算有效人声起点对齐后的最大波形相关与反相残留（描述性，不作 AI 概率）。"""
    a = _active_slice(vocals_a, offset_a, sr, max_seconds)
    b = _active_slice(vocals_b, offset_b, sr, max_seconds)
    a = _resample_to_16k(a, sr)
    b = _resample_to_16k(b, sr)
    n = min(len(a), len(b))
    if n < 1600:
        return {"available": False, "reason": "有效人声不足 0.1 秒，无法计算人声波形相关与反相残留。"}
    a = a[:n].astype(np.float64)
    b = b[:n].astype(np.float64)
    a = a - float(a.mean())
    b = b - float(b.mean())
    na = float(np.sqrt(np.sum(a * a) + 1e-12))
    nb = float(np.sqrt(np.sum(b * b) + 1e-12))
    if na < 1e-6 or nb < 1e-6:
        return {"available": False, "reason": "人声过弱或近乎静音，无法计算相关性。"}
    max_lag = min(int(0.12 * 16000), max(0, n - 1))
    try:
        from scipy import signal
        corr_full = signal.correlate(a, b, mode="full", method="fft")
        lags = signal.correlation_lags(len(a), len(b), mode="full")
        mask = np.abs(lags) <= max_lag
        if not np.any(mask):
            mask = np.ones_like(lags, dtype=bool)
        idxs = np.flatnonzero(mask)
        best_i = idxs[int(np.argmax(corr_full[idxs]))]
        best_lag = int(lags[best_i])
        corr = float(corr_full[best_i] / (na * nb))
    except Exception:
        # 无 scipy 时的零时移回退
        best_lag = 0
        corr = float(np.dot(a, b) / (na * nb))
    corr = float(np.clip(corr, -1.0, 1.0))

    if best_lag > 0:
        aa = a[best_lag:]
        bb = b[: len(aa)]
    elif best_lag < 0:
        bb = b[-best_lag:]
        aa = a[: len(bb)]
    else:
        aa, bb = a, b
    m = min(len(aa), len(bb))
    aa, bb = aa[:m], bb[:m]
    ra = float(np.sqrt(np.mean(aa * aa) + 1e-12))
    rb = float(np.sqrt(np.mean(bb * bb) + 1e-12))
    aa_n = aa / ra
    bb_n = bb / rb
    diff = aa_n - bb_n
    residual_db = 20.0 * float(np.log10(float(np.sqrt(np.mean(diff * diff) + 1e-12)) + 1e-9))
    residual_db = float(np.clip(residual_db, -60.0, 12.0))

    if corr >= IDENTITY_THRESHOLDS["near_identical"]:
        level, label, tone = "near_identical", "几乎一模一样（同录音级）", "ai"
        summary = (f"有效人声波形最大相关 {corr * 100:.1f}%（≥{IDENTITY_THRESHOLDS['near_identical'] * 100:.1f}%），"
                   f"反相相减残留 {residual_db:.1f} dB：两段人声在波形级几乎一致，提示同一模板/同一录音级复现。")
    elif corr >= IDENTITY_THRESHOLDS["very_similar"]:
        level, label, tone = "very_similar", "高度相似（疑似同模板）", "warn"
        summary = (f"有效人声波形最大相关 {corr * 100:.1f}%，反相相减残留 {residual_db:.1f} dB："
                   "人声细微波形高度接近，值得重点复核为同模板复现；仍可能是同一人同编曲/重编码的结果。")
    elif corr >= IDENTITY_THRESHOLDS["similar"]:
        level, label, tone = "similar", "较相似", "neutral"
        summary = (f"有效人声波形最大相关 {corr * 100:.1f}%，反相相减残留 {residual_db:.1f} dB："
                   "部分波形结构接近，但未达到同模板级；请结合逐窗数据与音高/节奏/音色/动态分项判断。")
    else:
        level, label, tone = "different", "差异明显", "neutral"
        summary = (f"有效人声波形最大相关 {corr * 100:.1f}%，反相相减残留 {residual_db:.1f} dB："
                   "未发现模板级波形重合；低相似不能反推一定是真人，AI 换模型/参数也可能产生明显差异。")
    return {
        "available": True,
        "scope": "vocals_16k_first30s_max_lag_120ms",
        "compared_seconds": round(n / 16000.0, 2),
        "max_corr": round(corr, 4),
        "best_lag_ms": round(best_lag / 16.0, 1),
        "residual_db": round(residual_db, 2),
        "level": level,
        "label": label,
        "tone": tone,
        "summary": summary,
        "thresholds": dict(IDENTITY_THRESHOLDS),
    }


def _write_mp3(samples: np.ndarray, out_path: Path, sr: int = SAME_MIX_SR) -> bool:
    """把单声道浮点波形写成 PCM16 WAV 再压成 MP3；成功返回 True。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists() and out_path.stat().st_size > 1000:
        return True
    tmp_wav = out_path.with_suffix(".tmp.wav")
    try:
        import soundfile as sf
        x = np.asarray(samples, dtype=np.float32).reshape(-1)
        if x.size < int(0.15 * sr):
            return False
        sf.write(str(tmp_wav), np.clip(x, -0.98, 0.98), sr, subtype="PCM_16")
        ff = find_ffmpeg()
        cmd = [ff, "-y", "-v", "error", "-nostdin", "-i", str(tmp_wav),
               "-ac", "1", "-ar", str(sr), "-c:a", "libmp3lame", "-q:a", "4", str(out_path)]
        proc = run_cmd(cmd, timeout=600)
        ok = proc.returncode == 0 and out_path.exists() and out_path.stat().st_size > 1000
        if not ok:
            try:
                out_path.unlink(missing_ok=True)
            except Exception:
                pass
        return bool(ok)
    except Exception as e:  # noqa: BLE001
        log.warning("write same-song mp3 %s failed: %s", out_path.name, e)
        try:
            out_path.unlink(missing_ok=True)
        except Exception:
            pass
        return False
    finally:
        try:
            tmp_wav.unlink(missing_ok=True)
        except Exception:
            pass


def _track_entry(key: str, url: str | None, duration: float | None, *, available: bool,
                 reason: str | None = None) -> dict[str, Any]:
    meta = SAME_MIX_TRACK_META.get(key) or {"label": key, "short": key, "hint": ""}
    out: dict[str, Any] = {
        "key": key,
        "label": meta["label"],
        "short": meta["short"],
        "hint": meta["hint"],
        "available": bool(available),
        "url": url if available else None,
        "duration": round(float(duration), 2) if (available and duration is not None) else None,
    }
    if not available and reason:
        out["reason"] = reason
    return out


def _load_mix(which_dir: Path, src: Path | None, max_seconds: float) -> np.ndarray | None:
    trim = which_dir / "trim.wav"
    path = trim if (trim.exists() and trim.stat().st_size > 2000) else src
    if path is None or not Path(path).exists():
        return None
    try:
        x = decode_audio(path, sr=SAME_MIX_SR, channels=1, max_duration=max_seconds)
        x = np.asarray(x, dtype=np.float32).reshape(-1)
        return x if len(x) >= SAME_MIX_SR // 2 else None
    except Exception as e:  # noqa: BLE001
        log.warning("same-song mix decode %s failed: %s", path, e)
        return None


def _load_vocals(which_dir: Path, max_seconds: float) -> np.ndarray | None:
    p = which_dir / "vocals_44k_mono.wav"
    if not p.exists() or p.stat().st_size <= 2000:
        return None
    try:
        x = decode_audio(p, sr=SAME_MIX_SR, channels=1, max_duration=max_seconds)
        x = np.asarray(x, dtype=np.float32).reshape(-1)
        return x if len(x) >= SAME_MIX_SR // 2 else None
    except Exception as e:  # noqa: BLE001
        log.warning("same-song vocals decode %s failed: %s", p, e)
        return None


def _accompaniment(mix: np.ndarray, vocals: np.ndarray) -> np.ndarray:
    n = max(len(mix), len(vocals))
    return np.clip(_fit_len(mix, n) - _fit_len(vocals, n), -0.98, 0.98).astype(np.float32)


def build_same_song_mix(
    *,
    same_dir: str | Path,
    result: dict[str, Any],
    source_a: str | Path | None = None,
    source_b: str | Path | None = None,
    emit: Callable[[dict[str, Any]], None] | None = None,
    max_seconds: float = SAME_MIX_MAX_SECONDS,
) -> dict[str, Any]:
    """生成同曲拼合试听与分轨文件，并返回可写入 result['stem_audio'] 的元数据。

    依赖 same_dir/a/trim.wav（或 source_a）、same_dir/b/trim.wav（或 source_b），
    以及 result['stems'] 中标注为 demucs_vocals 时同目录下的 vocals_44k_mono.wav。
    任何单轨失败都不会抛出：对应轨道标记 available=False 并写明原因。
    """
    same_dir = Path(same_dir)
    sid = str(result.get("id") or same_dir.name)
    out_dir = same_dir / "compare"
    out_dir.mkdir(parents=True, exist_ok=True)
    url_prefix = f"/api/same-song/{sid}/compare"
    max_seconds = float(max_seconds or SAME_MIX_MAX_SECONDS)
    stems = result.get("stems") if isinstance(result.get("stems"), dict) else {}
    metrics = result.get("metrics") if isinstance(result.get("metrics"), dict) else {}
    try:
        off_a = float(metrics.get("offset_a") or 0.0)
    except Exception:
        off_a = 0.0
    try:
        off_b = float(metrics.get("offset_b") or 0.0)
    except Exception:
        off_b = 0.0

    tracks: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    _emit(emit, 89, "读取两段原曲与分离人声，准备生成拼合试听…")
    mix_a = _load_mix(same_dir / "a", Path(source_a) if source_a else None, max_seconds)
    mix_b = _load_mix(same_dir / "b", Path(source_b) if source_b else None, max_seconds)
    if mix_a is None or mix_b is None:
        return {
            "version": SAME_MIX_VERSION,
            "available": False,
            "reason": "未能读取 A/B 原曲音频，无法生成拼合试听与分轨。",
            "separated": {"a": False, "b": False},
            "tracks": {},
            "track_order": [],
            "vocal_identity": {"available": False, "reason": "缺少原曲音频"},
            "limits": list(_MIX_LIMITS),
        }

    # 1) 原曲拼合（不依赖人声分离，失败也可用）
    mix_both = _overlay_pair(
        _active_slice(mix_a, off_a, SAME_MIX_SR, max_seconds),
        _active_slice(mix_b, off_b, SAME_MIX_SR, max_seconds),
    )
    if _write_mp3(mix_both, out_dir / "mix_both.mp3"):
        tracks["mix_both"] = _track_entry("mix_both", f"{url_prefix}/mix_both", len(mix_both) / SAME_MIX_SR, available=True)
    else:
        tracks["mix_both"] = _track_entry("mix_both", None, None, available=False, reason="MP3 编码失败（请检查 FFmpeg）")

    # 2) 人声与伴奏：只有两段都成功分离出人声才生成拼合/反相；单段失败只标记不可用
    used_a = str((stems.get("a") or {}).get("used") or "")
    used_b = str((stems.get("b") or {}).get("used") or "")
    sep_a_ok = used_a == "demucs_vocals"
    sep_b_ok = used_b == "demucs_vocals"
    vocals_a = _load_vocals(same_dir / "a", max_seconds) if sep_a_ok else None
    vocals_b = _load_vocals(same_dir / "b", max_seconds) if sep_b_ok else None
    if sep_a_ok and vocals_a is None:
        sep_a_ok = False
        warnings.append("A 段人声分离结果文件缺失，已禁用人声/伴奏分轨。")
    if sep_b_ok and vocals_b is None:
        sep_b_ok = False
        warnings.append("B 段人声分离结果文件缺失，已禁用人声/伴奏分轨。")

    # 单独人声/伴奏轨保留原时间轴，便于逐窗切片按 a_start/b_start 定位
    for key, which, sep_ok, vocals, mix_x in (
        ("a_vocals", "a", sep_a_ok, vocals_a, mix_a),
        ("b_vocals", "b", sep_b_ok, vocals_b, mix_b),
    ):
        if sep_ok and vocals is not None:
            v = _fit_len(vocals, len(mix_x))[: int(max_seconds * SAME_MIX_SR)]
            if _write_mp3(v, out_dir / f"{key}.mp3"):
                tracks[key] = _track_entry(key, f"{url_prefix}/{key}", len(v) / SAME_MIX_SR, available=True)
            else:
                tracks[key] = _track_entry(key, None, None, available=False, reason="MP3 编码失败（请检查 FFmpeg）")
        else:
            tracks[key] = _track_entry(key, None, None, available=False, reason="该段人声分离不可用（已退回原始混音）")

    accomp_a = accomp_b = None
    for key, which, sep_ok, vocals, mix_x in (
        ("a_accomp", "a", sep_a_ok, vocals_a, mix_a),
        ("b_accomp", "b", sep_b_ok, vocals_b, mix_b),
    ):
        if sep_ok and vocals is not None:
            acc = _accompaniment(mix_x, vocals)[: int(max_seconds * SAME_MIX_SR)]
            if which == "a":
                accomp_a = acc
            else:
                accomp_b = acc
            if _write_mp3(acc, out_dir / f"{key}.mp3"):
                tracks[key] = _track_entry(key, f"{url_prefix}/{key}", len(acc) / SAME_MIX_SR, available=True)
            else:
                tracks[key] = _track_entry(key, None, None, available=False, reason="MP3 编码失败（请检查 FFmpeg）")
        else:
            tracks[key] = _track_entry(key, None, None, available=False, reason="该段人声分离不可用（已退回原始混音）")

    both_sep = bool(sep_a_ok and sep_b_ok and vocals_a is not None and vocals_b is not None)
    identity: dict[str, Any] = {"available": False, "reason": "至少一段人声分离不可用，无法计算人声一致性。"}
    if both_sep:
        _emit(emit, 92, "全段双干声按旋律/节奏自动对齐，生成干声拼合与反相差异试听…")
        va_raw = _active_slice(vocals_a, off_a, SAME_MIX_SR, max_seconds)
        vb_raw = _active_slice(vocals_b, off_b, SAME_MIX_SR, max_seconds)
        vb = _overlay_pair(va_raw, vb_raw)
        if _write_mp3(vb, out_dir / "vocals_both.mp3"):
            tracks["vocals_both"] = _track_entry("vocals_both", f"{url_prefix}/vocals_both", len(vb) / SAME_MIX_SR, available=True)
        else:
            tracks["vocals_both"] = _track_entry("vocals_both", None, None, available=False, reason="MP3 编码失败（请检查 FFmpeg）")

        ab = _overlay_pair(
            _active_slice(accomp_a, off_a, SAME_MIX_SR, max_seconds),
            _active_slice(accomp_b, off_b, SAME_MIX_SR, max_seconds),
        )
        if _write_mp3(ab, out_dir / "accomp_both.mp3"):
            tracks["accomp_both"] = _track_entry("accomp_both", f"{url_prefix}/accomp_both", len(ab) / SAME_MIX_SR, available=True)
        else:
            tracks["accomp_both"] = _track_entry("accomp_both", None, None, available=False, reason="MP3 编码失败（请检查 FFmpeg）")

        vd = _difference_pair(va_raw, vb_raw)
        if _write_mp3(vd, out_dir / "vocal_diff.mp3"):
            tracks["vocal_diff"] = _track_entry("vocal_diff", f"{url_prefix}/vocal_diff", len(vd) / SAME_MIX_SR, available=True)
        else:
            tracks["vocal_diff"] = _track_entry("vocal_diff", None, None, available=False, reason="MP3 编码失败（请检查 FFmpeg）")

        try:
            aligned = align_and_compare_vocals(
                vocals_a, vocals_b, SAME_MIX_SR,
                offset_a=off_a, offset_b=off_b,
                max_seconds=max_seconds, metrics=metrics,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("vocal auto align failed: %s", e)
            aligned = {"available": False, "reason": f"自动对齐异常：{e}"}
        if aligned.get("available"):
            a_al = aligned.pop("aligned_a", None)
            b_al = aligned.pop("aligned_b", None)
            if a_al is not None and b_al is not None and len(a_al) > 0 and len(b_al) > 0:
                n_al = min(len(a_al), len(b_al))
                a_al = _fit_len(a_al, n_al)
                b_al = _fit_len(b_al, n_al)
                try:
                    _emit(emit, 95, "导出干声对齐拼合、反相差异与对齐后 B 干声轨…")
                    # A 干声保持原响度；B 对齐干声归一化到与 A 相同 RMS，便于同时间轴切换对比
                    tgt = float(np.sqrt(np.mean(np.asarray(a_al, dtype=np.float64) ** 2) + 1e-12))
                    tgt = float(np.clip(tgt, 0.02, 0.18))
                    b_al_level = _norm_rms(b_al, target=tgt)
                    vab = _overlay_pair(a_al, b_al_level)
                    if _write_mp3(vab, out_dir / "vocals_aligned_both.mp3"):
                        tracks["vocals_aligned_both"] = _track_entry(
                            "vocals_aligned_both", f"{url_prefix}/vocals_aligned_both",
                            len(vab) / SAME_MIX_SR, available=True)
                    else:
                        tracks["vocals_aligned_both"] = _track_entry(
                            "vocals_aligned_both", None, None, available=False, reason="MP3 编码失败（请检查 FFmpeg）")
                    vad = _difference_pair(a_al, b_al_level)
                    if _write_mp3(vad, out_dir / "vocals_aligned_diff.mp3"):
                        tracks["vocals_aligned_diff"] = _track_entry(
                            "vocals_aligned_diff", f"{url_prefix}/vocals_aligned_diff",
                            len(vad) / SAME_MIX_SR, available=True)
                    else:
                        tracks["vocals_aligned_diff"] = _track_entry(
                            "vocals_aligned_diff", None, None, available=False, reason="MP3 编码失败（请检查 FFmpeg）")
                    if _write_mp3(b_al_level, out_dir / "b_vocals_aligned.mp3"):
                        tracks["b_vocals_aligned"] = _track_entry(
                            "b_vocals_aligned", f"{url_prefix}/b_vocals_aligned",
                            len(b_al_level) / SAME_MIX_SR, available=True)
                    else:
                        tracks["b_vocals_aligned"] = _track_entry(
                            "b_vocals_aligned", None, None, available=False, reason="MP3 编码失败（请检查 FFmpeg）")
                    for k in ("vocals_aligned_both", "vocals_aligned_diff", "b_vocals_aligned"):
                        tracks[k].update({
                            "aligned": True,
                            "aligned_by": aligned.get("aligned_by"),
                        })
                except Exception as e:  # noqa: BLE001
                    log.warning("write aligned vocal tracks failed: %s", e)
                    for k in ("vocals_aligned_both", "vocals_aligned_diff", "b_vocals_aligned"):
                        if k not in tracks:
                            tracks[k] = _track_entry(k, None, None, available=False, reason=f"对齐音轨生成异常：{e}")
            else:
                for k in ("vocals_aligned_both", "vocals_aligned_diff", "b_vocals_aligned"):
                    tracks[k] = _track_entry(k, None, None, available=False, reason="自动对齐未返回可用干声。")
                aligned = {"available": False, "reason": "自动对齐未返回可用干声。"}
        else:
            reason = str(aligned.get("reason") or "自动对齐未成功")
            for k in ("vocals_aligned_both", "vocals_aligned_diff", "b_vocals_aligned"):
                tracks[k] = _track_entry(k, None, None, available=False, reason=reason)
                tracks[k]["aligned"] = False
        identity = aligned
        if not identity.get("available"):
            identity["reason"] = identity.get("reason") or "有效人声不足，无法计算人声一致性。"
    else:
        reason = "至少一段人声分离不可用（已退回原始混音），不生成干声对齐拼合、干声反相、人声拼合、伴奏拼合与差异轨。"
        for key in ("vocals_both", "accomp_both", "vocal_diff",
                    "vocals_aligned_both", "vocals_aligned_diff", "b_vocals_aligned"):
            tracks[key] = _track_entry(key, None, None, available=False, reason=reason)
            tracks[key]["aligned"] = False

    ordered: dict[str, dict[str, Any]] = {}
    for key in SAME_MIX_TRACK_ORDER:
        if key in tracks:
            ordered[key] = tracks[key]
    available_count = sum(1 for k in SAME_MIX_TRACK_ORDER if ordered.get(k, {}).get("available"))
    meta: dict[str, Any] = {
        "version": SAME_MIX_VERSION,
        "available": True,
        "id": sid,
        "sr": SAME_MIX_SR,
        "max_seconds": max_seconds,
        "aligned_by": identity.get("aligned_by") if identity.get("aligned") else "active_vocal_start",
        "separated": {"a": bool(sep_a_ok), "b": bool(sep_b_ok)},
        "tracks": ordered,
        "track_order": [k for k in SAME_MIX_TRACK_ORDER if k in ordered],
        "vocal_identity": identity,
        "limits": list(_MIX_LIMITS),
    }
    if warnings:
        meta["warnings"] = warnings
    if available_count == 0:
        meta["available"] = False
        meta["reason"] = "拼合试听音轨生成失败（请检查 FFmpeg 与磁盘空间）。"
    return meta


def cleanup_same_mix_dir(same_dir: str | Path) -> None:
    """删除生成的分轨目录（供任务清理时调用，可选）。"""
    import shutil
    try:
        shutil.rmtree(Path(same_dir) / "compare", ignore_errors=True)
    except Exception:
        pass