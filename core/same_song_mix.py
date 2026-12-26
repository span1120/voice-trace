"""同曲鉴定 · 拼合试听与人声/伴奏分轨对比。

功能：
1. 从原曲与 Demucs 人声轨计算伴奏（伴奏 = 原曲 − 人声）。
2. 按有效演唱起点对齐两段，预生成可直接播放的 MP3：
   - mix_both     原曲 A+B 拼合
   - vocals_both  人声 A+B 拼合
   - accomp_both  伴奏 A+B 拼合
   - vocal_diff   人声反相差异（A − B；越接近静音越像同一模板）
   - a_vocals / b_vocals / a_accomp / b_accomp 单独分轨（保留原时间轴，供逐窗切片定位）
3. 在开头有效人声段（最多 30 s）上搜索 ±120 ms 时移后计算最大波形相关与反相残留，
   给出「是否几乎一模一样 / 差异有多大」的描述性指标，不替代综合 5 维一致度与单文件检测。

边界：Demucs 分离误差、重编码/有损压缩、轻微时移、不同响度归一或混音处理都会改变波形相关与
相减残留；低相关不能反推为真人，高相关也不等同于 AI 定性。全部指标仅作人工听审与切片复核旁证。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .audio_io import decode_audio, find_ffmpeg, run_cmd

log = logging.getLogger("voicetrace.same_song_mix")

SAME_MIX_VERSION = 1
SAME_MIX_SR = 44100
SAME_MIX_MAX_SECONDS = 240.0
SAME_MIX_ARTIFACT_NAMES = (
    "mix_both.mp3",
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
    "vocals_both": {
        "label": "人声 A+B 拼合",
        "short": "人声拼合",
        "hint": "Demucs 分离出的两段人声按起点对齐叠加；同模板/同录音级人声会明显同相重合，不同演唱则出现拖拍、音高与咬字分叉。",
    },
    "accomp_both": {
        "label": "伴奏 A+B 拼合",
        "short": "伴奏拼合",
        "hint": "伴奏 = 原曲 − 分离人声；两段伴奏叠加用于对比编曲、混音与节奏是否同源。",
    },
    "vocal_diff": {
        "label": "人声反相差异（A − B）",
        "short": "人声反相差异",
        "hint": "把 B 段人声反相后与 A 段相叠：越接近静音说明两段人声波形越像同一条模板；残留越响说明差异越明显。",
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
    "vocals_both",
    "accomp_both",
    "vocal_diff",
    "a_vocals",
    "b_vocals",
    "a_accomp",
    "b_accomp",
)

# 波形最大相关（±120 ms 时移搜索、有效人声开头 30 s）分档；仅作描述，不是 AI 概率。
IDENTITY_THRESHOLDS = {
    "near_identical": 0.975,
    "very_similar": 0.90,
    "similar": 0.72,
}

_MIX_LIMITS = [
    "拼合试听与分轨来自 Demucs htdemucs 人声分离：分离误差、伴奏残留、重编码/有损压缩、响度归一与轻微时移都会改变波形相关和反相残留；相减残留不能当作司法级消音鉴定。",
    "人声反相差异与波形相关只在开头最多 30 秒的有效人声上、±120 ms 时移内计算；若两次演唱在 30 秒后才分叉，需看下方逐窗切片与综合 5 维一致度。",
    "拼合试听按两段「有效演唱起点」对齐，不做整曲时间伸缩；两段本身速度/结构差异较大时，越往后听越会自然错开，这属于正常听觉差异。",
    "分离失败时退回原始混音的弱旁证，不提供人声拼合、伴奏拼合、反相差异与人声/伴奏单轨，避免把同一混音误标为人声或伴奏。",
    "高相关/低残留只是「同模板、同录音级复现」的强旁证，不能单独证明 AI；低相关也不能反推一定是真人（AI 换参数、换模型同样会有差异）。",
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
        _emit(emit, 92, "生成人声拼合、伴奏拼合与反相差异试听轨…")
        vb = _overlay_pair(
            _active_slice(vocals_a, off_a, SAME_MIX_SR, max_seconds),
            _active_slice(vocals_b, off_b, SAME_MIX_SR, max_seconds),
        )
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

        vd = _difference_pair(
            _active_slice(vocals_a, off_a, SAME_MIX_SR, max_seconds),
            _active_slice(vocals_b, off_b, SAME_MIX_SR, max_seconds),
        )
        if _write_mp3(vd, out_dir / "vocal_diff.mp3"):
            tracks["vocal_diff"] = _track_entry("vocal_diff", f"{url_prefix}/vocal_diff", len(vd) / SAME_MIX_SR, available=True)
        else:
            tracks["vocal_diff"] = _track_entry("vocal_diff", None, None, available=False, reason="MP3 编码失败（请检查 FFmpeg）")

        identity = vocal_difference_stats(
            vocals_a, vocals_b, SAME_MIX_SR,
            offset_a=off_a, offset_b=off_b, max_seconds=30.0,
        )
        if not identity.get("available"):
            identity["reason"] = identity.get("reason") or "有效人声不足，无法计算人声一致性。"
    else:
        reason = "至少一段人声分离不可用（已退回原始混音），不生成人声拼合、伴奏拼合与反相差异。"
        for key in ("vocals_both", "accomp_both", "vocal_diff"):
            tracks[key] = _track_entry(key, None, None, available=False, reason=reason)

    ordered: dict[str, dict[str, Any]] = {}
    for key in SAME_MIX_TRACK_ORDER:
        if key in tracks:
            ordered[key] = tracks[key]
    available_count = sum(1 for k in ("mix_both", "vocals_both", "accomp_both", "vocal_diff") if ordered.get(k, {}).get("available"))
    meta: dict[str, Any] = {
        "version": SAME_MIX_VERSION,
        "available": True,
        "id": sid,
        "sr": SAME_MIX_SR,
        "max_seconds": max_seconds,
        "aligned_by": "active_vocal_start",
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