"""音视频解码、容器元数据与可视化辅助。"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import wave
from pathlib import Path
from typing import Any

import numpy as np

from .config import (
    FFMPEG_CANDIDATES,
    MAX_DURATION,
    SR,
)

_FFMPEG_CACHE: str | None = None


def find_ffmpeg() -> str:
    global _FFMPEG_CACHE
    if _FFMPEG_CACHE:
        return _FFMPEG_CACHE
    env_path = os.environ.get("VOICETRACE_FFMPEG", "").strip()
    if env_path and Path(env_path).is_file():
        _FFMPEG_CACHE = env_path
        return _FFMPEG_CACHE
    for p in FFMPEG_CANDIDATES:
        if Path(p).exists():
            _FFMPEG_CACHE = str(p)
            return _FFMPEG_CACHE
    which = shutil.which("ffmpeg")
    if which:
        _FFMPEG_CACHE = which
        return which
    try:
        import imageio_ffmpeg  # noqa: PLC0415

        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and Path(exe).exists():
            _FFMPEG_CACHE = exe
            return _FFMPEG_CACHE
    except Exception:  # noqa: BLE001
        pass
    raise RuntimeError("未找到 FFmpeg，请确认 tools/ffmpeg/bin/ffmpeg 存在（Windows 为 ffmpeg.exe）")


def run_cmd(args: list[str], timeout: int = 1700, text: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        text=text,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _parse_ffmpeg_stderr(stderr: str) -> dict[str, Any]:
    info: dict[str, Any] = {
        "duration": None,
        "bit_rate": None,
        "format_name": None,
        "has_video": False,
        "audio_codec": None,
        "sample_rate": None,
        "channels": None,
        "channel_layout": None,
        "audio_bitrate": None,
        "video_codec": None,
        "width": None,
        "height": None,
        "fps": None,
        "tags": {},
        "streams": [],
    }
    # Duration / bitrate / format
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    m = re.search(r"Duration:.*?bitrate:\s*(\d+)\s*kb/s", stderr)
    if m:
        info["bit_rate"] = int(m.group(1))
    m = re.search(r"Input #0,\s*([^,]+(?:,[^,]+)?),\s*from", stderr)
    if m:
        info["format_name"] = m.group(1).strip()
    # Tags (loose)
    tags: dict[str, str] = {}
    for tm in re.finditer(r"^\s{4,}([A-Za-z0-9_\-\.]+)\s*:\s*(.+?)\s*$", stderr, flags=re.M):
        k, v = tm.group(1).strip().lower(), tm.group(2).strip()
        if k in {"duration", "stream", "metadata", "encoder", "major_brand", "minor_version",
                 "compatible_brands", "creation_time", "title", "artist", "album", "comment",
                 "copyright", "genre", "date", "handler_name", "vendor_id", "language",
                 "software", "synopsis", "description", "author", "album_artist", "track"}:
            tags.setdefault(k, v)
    info["tags"] = tags
    # Streams
    for sm in re.finditer(r"Stream #0:(\d+)(?:\[[^\]]+\])?(?:\([^)]*\))?:\s*(Audio|Video|Subtitle|Data):\s*(.*)", stderr):
        kind = sm.group(2).lower()
        desc = sm.group(3)
        st = {"index": int(sm.group(1)), "type": kind, "description": desc}
        info["streams"].append(st)
        if kind == "audio" and info["audio_codec"] is None:
            am = re.match(r"([A-Za-z0-9_\-]+)", desc)
            info["audio_codec"] = am.group(1).lower() if am else None
            hm = re.search(r"(\d+)\s*Hz", desc)
            info["sample_rate"] = int(hm.group(1)) if hm else None
            cm = re.search(r"Hz,\s*([^,]+)", desc)
            layout = cm.group(1).strip() if cm else None
            info["channel_layout"] = layout
            ch_map = {"mono": 1, "stereo": 2, "2.1": 3, "3.0": 3, "4.0": 4, "quad": 4,
                      "5.0": 5, "5.1": 6, "5.1(side)": 6, "6.1": 7, "7.1": 8, "7.1(wide)": 8}
            if layout in ch_map:
                info["channels"] = ch_map[layout]
            else:
                lm = re.match(r"(\d+)\s*channels", layout or "")
                info["channels"] = int(lm.group(1)) if lm else None
            bm = re.search(r"(\d+)\s*kb/s", desc)
            info["audio_bitrate"] = int(bm.group(1)) if bm else None
        elif kind == "video" and not info["has_video"]:
            # 过滤封面图（mp3/m4a 的 attached_pic）
            if "attached pic" in desc.lower() or "mjpeg" in desc.lower() and info["audio_codec"] is not None:
                st["kind"] = "cover"
                continue
            vm = re.match(r"([A-Za-z0-9_\-]+)", desc)
            info["video_codec"] = vm.group(1).lower() if vm else None
            wm = re.search(r"(\d{2,5})x(\d{2,5})", desc)
            if wm:
                info["width"], info["height"] = int(wm.group(1)), int(wm.group(2))
            fm = re.search(r"(\d+(?:\.\d+)?)\s*fps", desc)
            if fm:
                info["fps"] = float(fm.group(1))
            info["has_video"] = True
    return info


def _extra_tags_from_mutagen(path: Path) -> dict[str, str]:
    try:
        from mutagen import File as MutagenFile  # type: ignore
    except Exception:
        return {}
    try:
        mf = MutagenFile(str(path), easy=True)
        if mf is None:
            return {}
        out = {}
        for k, v in (mf.tags or {}).items():
            key = str(k).lower()
            if isinstance(v, (list, tuple)):
                val = "; ".join(str(x) for x in v[:4])
            else:
                val = str(v)
            if val.strip():
                out[key] = val.strip()
        return out
    except Exception:
        return {}


def probe_media(path: str | Path) -> dict[str, Any]:
    path = Path(path)
    ff = find_ffmpeg()
    proc = run_cmd([ff, "-hide_banner", "-nostdin", "-i", str(path)], timeout=60, text=True)
    stderr = proc.stderr or ""
    info = _parse_ffmpeg_stderr(stderr)
    info["size_bytes"] = path.stat().st_size if path.exists() else 0
    info["extension"] = path.suffix.lower().lstrip(".")
    info["filename"] = path.name
    extra = _extra_tags_from_mutagen(path)
    for k, v in extra.items():
        info["tags"].setdefault(k, v)
    # 容器 brand 信息
    for k in ("major_brand", "compatible_brands", "encoder", "software", "handler_name"):
        if k in info["tags"]:
            info["tags"][k] = info["tags"][k].strip()
    if not info["has_video"] and info["video_codec"]:
        info["video_codec"] = None
    info["is_video"] = bool(info["has_video"])
    info["raw_ffmpeg_info"] = stderr[-4000:]
    return info


def decode_audio(path: str | Path, sr: int = SR, channels: int = 1, max_duration: float | None = None) -> np.ndarray:
    """用 FFmpeg 解码任意音视频；返回 float32，形状 (samples,) 或 (channels, samples)。"""
    ff = find_ffmpeg()
    cmd = [ff, "-v", "error", "-nostdin", "-y", "-i", str(path),
           "-map", "0:a:0", "-vn", "-sn", "-dn", "-ac", str(channels), "-ar", str(sr)]
    if max_duration:
        cmd += ["-t", f"{max_duration:.3f}"]
    cmd += ["-f", "f32le", "pipe:1"]
    proc = run_cmd(cmd, timeout=1500)
    if proc.returncode != 0 and len(proc.stdout or b"") == 0:
        err = (proc.stderr or b"").decode("utf-8", "replace")[-800:]
        raise RuntimeError(f"音频解码失败：{err}")
    x = np.frombuffer(proc.stdout, dtype=np.float32)
    if x.size == 0:
        raise RuntimeError("未在文件中解码到有效音轨")
    if channels > 1:
        usable = (x.size // channels) * channels
        x = x[:usable].reshape(-1, channels).T.copy()
    else:
        x = x.copy()
    if not np.isfinite(x).all():
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    return x.astype(np.float32)


def make_peaks(audio: np.ndarray, points: int = 720) -> list[float]:
    n = len(audio)
    if n == 0:
        return [0.0] * points
    if n <= points:
        arr = np.abs(audio)
        pad = np.zeros(points, dtype=np.float32)
        pad[: len(arr)] = arr / (np.max(arr) + 1e-9)
        return [round(float(v), 4) for v in pad]
    edges = np.linspace(0, n, points + 1, dtype=int)
    peaks = np.empty(points, dtype=np.float32)
    for i in range(points):
        a, b = edges[i], max(edges[i] + 1, edges[i + 1])
        seg = audio[a:b]
        # 使用 98 分位绝对幅度，避免单个离群样本决定峰值
        peaks[i] = float(np.percentile(np.abs(seg), 98)) if seg.size else 0.0
    mx = float(np.max(peaks)) + 1e-9
    return [round(float(v / mx), 4) for v in peaks]


def load_audio_bundle(path: str | Path, max_duration: float | None = MAX_DURATION) -> dict[str, Any]:
    path = Path(path)
    info = probe_media(path)
    dur = info.get("duration")
    if dur is not None and dur <= 0.05:
        raise RuntimeError("文件时长过短或无法读取")
    audio16k = decode_audio(path, sr=SR, channels=1, max_duration=max_duration)
    duration = len(audio16k) / SR
    if duration < 0.3:
        raise RuntimeError("有效音轨不足 0.3 秒")
    # 全带单声道（保留高频信息，最高 48 kHz）
    native_sr = int(info.get("sample_rate") or SR)
    fb_sr = min(max(native_sr, 16000), 48000)
    try:
        fullband = decode_audio(path, sr=fb_sr, channels=1, max_duration=max_duration if max_duration else 1800)
    except Exception:
        fullband = audio16k
        fb_sr = SR
    # 立体声相关性（若为双声道）
    stereo_corr = None
    stereo_identical = False
    if (info.get("channels") or 1) >= 2:
        try:
            st = decode_audio(path, sr=16000, channels=2, max_duration=min(duration, 600.0))
            if st.shape[0] == 2 and st.shape[1] > 1600:
                l, r = st[0], st[1]
                denom = float(np.sqrt(np.sum(l * l) * np.sum(r * r))) + 1e-12
                corr = float(np.sum(l * r) / denom)
                diff_rms = float(np.sqrt(np.mean((l - r) ** 2)))
                sig_rms = float(np.sqrt(np.mean(l * l))) + 1e-9
                stereo_corr = round(corr, 5)
                stereo_identical = bool(corr > 0.9995 and 20 * math.log10(diff_rms / sig_rms + 1e-9) < -50)
        except Exception:
            pass
    info["stereo_correlation"] = stereo_corr
    info["stereo_identical"] = stereo_identical
    info["duration"] = round(duration, 3)
    info["fullband_sr"] = fb_sr
    return {
        "audio16k": audio16k,
        "fullband": fullband,
        "fullband_sr": fb_sr,
        "info": info,
        "duration": duration,
        "peaks": make_peaks(audio16k),
        "trimmed": bool(dur and dur > (max_duration or 1e9) + 0.5),
        "original_duration": dur,
    }


def write_wav(path: str | Path, audio: np.ndarray, sr: int = SR) -> None:
    audio = np.asarray(audio, dtype=np.float32)
    if audio.ndim > 1:
        audio = audio.mean(axis=0)
    pcm = np.clip(audio, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm16.tobytes())


def make_spectrogram_png(
    audio16k: np.ndarray,
    fullband: np.ndarray,
    fullband_sr: int,
    out_path: str | Path,
    cutoff_khz: float | None = None,
) -> str:
    """生成深色法证频谱三联图：波形 / 对数梅尔谱 / 全带平均功率谱。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import librosa
    from matplotlib.ticker import FuncFormatter
    from scipy.ndimage import uniform_filter1d
    from scipy.signal import welch

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "axes.edgecolor": "#2a3644",
        "axes.labelcolor": "#9fb0c3",
        "xtick.color": "#7f91a5",
        "ytick.color": "#7f91a5",
        "text.color": "#dce7f3",
        "figure.facecolor": "#0a0f16",
        "axes.facecolor": "#0d141d",
        "savefig.facecolor": "#0a0f16",
    })
    duration = len(audio16k) / 16000.0
    fig, axes = plt.subplots(3, 1, figsize=(12.8, 6.4), dpi=125,
                             gridspec_kw={"height_ratios": [1.0, 2.4, 1.35], "hspace": 0.42})
    # 1) Waveform
    ax = axes[0]
    n = len(audio16k)
    target = 2400
    if n > target:
        step = n // target
        usable = (n // step) * step
        seg = audio16k[:usable].reshape(-1, step)
        mx = seg.max(axis=1)
        mn = seg.min(axis=1)
        t = np.linspace(0, duration, len(mx))
        ax.fill_between(t, mn, mx, color="#38d6c4", linewidth=0, alpha=0.88)
    else:
        ax.plot(np.linspace(0, duration, n), audio16k, color="#38d6c4", linewidth=0.7)
    ax.set_xlim(0, max(duration, 0.5))
    ax.set_ylim(-1.02, 1.02)
    ax.set_title("WAVEFORM · 16 kHz mono", loc="left", fontsize=9, color="#8fa4b8", pad=5, fontweight="bold")
    ax.set_ylabel("Amplitude", fontsize=8)
    ax.grid(axis="x", color="#1f2a36", linewidth=0.6)
    # 2) Log-mel
    ax = axes[1]
    y = audio16k
    if len(y) > 16000 * 600:
        y = y[: 16000 * 600]
        dur2 = 600.0
    else:
        dur2 = duration
    hop = 256 if len(y) <= 16000 * 90 else 512
    n_mels = 160
    S = librosa.feature.melspectrogram(y=y, sr=16000, n_fft=1024, hop_length=hop, n_mels=n_mels,
                                       fmin=35, fmax=8000, power=2.0)
    Sdb = librosa.power_to_db(S, ref=np.max, top_db=82)
    im = ax.imshow(Sdb, origin="lower", aspect="auto", cmap="magma",
                   extent=[0, dur2, 0, 8], vmin=-82, vmax=0, interpolation="nearest")
    ax.set_title("LOG-MEL SPECTROGRAM · 35 Hz – 8 kHz", loc="left", fontsize=9, color="#8fa4b8", pad=5, fontweight="bold")
    ax.set_ylabel("Frequency (kHz)", fontsize=8)
    ax.set_xlabel("Time (seconds)", fontsize=8)
    cb = fig.colorbar(im, ax=ax, pad=0.012, fraction=0.025)
    cb.set_label("dB", fontsize=7)
    cb.ax.tick_params(labelsize=7)
    # 3) Full-band PSD
    ax = axes[2]
    fb = np.asarray(fullband, dtype=np.float32)
    if len(fb) > fullband_sr * 420:
        # 长音频最多用 4 段各 30 秒
        pieces = []
        for i in range(4):
            s = int(len(fb) * i / 4)
            pieces.append(fb[s:s + fullband_sr * 30])
        fb = np.concatenate(pieces)
    nperseg = min(8192, max(1024, 2 ** int(np.log2(max(1024, len(fb) // 8)))))
    nperseg = min(nperseg, 8192, len(fb))
    f, Pxx = welch(fb, fs=fullband_sr, nperseg=nperseg, noverlap=nperseg // 2, window="hann", scaling="density")
    if len(f) < 8:
        f = np.array([0.0, fullband_sr / 2])
        Pxx = np.array([1e-10, 1e-10])
    Pdb = 10 * np.log10(Pxx + 1e-16)
    Pdb = Pdb - float(np.percentile(Pdb[(f >= 150) & (f <= 4000)], 92)) if np.any((f >= 150) & (f <= 4000)) else Pdb - float(np.max(Pdb))
    if len(Pdb) > 9:
        Pdb = uniform_filter1d(Pdb, size=max(3, min(9, len(Pdb) // 60)))
    nyq_khz = fullband_sr / 2000.0
    ax.plot(f / 1000.0, Pdb, color="#f5b85c", linewidth=1.15)
    ax.axhline(-35, color="#4f6377", linestyle="--", linewidth=0.7)
    ax.axhline(-60, color="#3b4b5b", linestyle=":", linewidth=0.6)
    for fc in (8, 11.025, 12, 16, 20, 22.05, 24):
        if fc < nyq_khz - 0.3:
            ax.axvline(fc, color="#263647", linewidth=0.7, linestyle=":")
    if cutoff_khz and cutoff_khz < nyq_khz:
        ax.axvline(cutoff_khz, color="#ff6b6b", linewidth=1.4, linestyle="--")
        ax.text(cutoff_khz + 0.15, -8, f"cutoff ≈ {cutoff_khz:g} kHz", color="#ff9b9b", fontsize=8, va="top", fontweight="bold")
    ax.set_xlim(0, max(nyq_khz, 8.2))
    ax.set_ylim(-95, 5)
    ax.set_title(f"FULL-BAND AVERAGE SPECTRUM · source {fullband_sr} Hz (Nyquist {nyq_khz:.2g} kHz)",
                 loc="left", fontsize=9, color="#8fa4b8", pad=5, fontweight="bold")
    ax.set_xlabel("Frequency (kHz)", fontsize=8)
    ax.set_ylabel("Rel. power (dB)", fontsize=8)
    ax.grid(color="#1b2632", linewidth=0.6)
    for a in axes:
        for spine in ("top", "right"):
            a.spines[spine].set_visible(False)
        a.tick_params(labelsize=7.5)
    fig.subplots_adjust(left=0.06, right=0.965, top=0.94, bottom=0.075)
    fig.savefig(out_path, facecolor="#0a0f16")
    plt.close(fig)
    return str(out_path)