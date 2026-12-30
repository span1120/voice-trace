"""悬浮窗「最近 3 分钟」录音存档 / 手动录制：保存 WAV、列出文件、打开保存目录。

只操作本机 DATA_DIR/float_clips 下自己生成的 WAV 文件，不触碰其它目录。
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import sys
import wave
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from core.config import DATA_DIR

CLIPS_DIR = DATA_DIR / "float_clips"
CLIPS_DIR.mkdir(parents=True, exist_ok=True)
MAX_CLIP_SECONDS = 180.0  # 最近 3 分钟缓存；179–180 秒 WAV 约 5.5–5.8 MB，仍在 8 MB 上限内
MAX_CLIP_BYTES = 8 * 1024 * 1024
_NAME_RE = re.compile(r"[^\w\u4e00-\u9fff.\-]+")
_SAFE_NAME_RE = re.compile(r"^[\w\u4e00-\u9fff.\-]+\.wav$", re.IGNORECASE)


def clips_dir() -> Path:
    CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    return CLIPS_DIR


def _wav_meta(path: Path) -> dict[str, Any]:
    size = path.stat().st_size
    duration_s = 0.0
    sample_rate = 0
    channels = 0
    try:
        with wave.open(str(path), "rb") as wf:
            sample_rate = wf.getframerate()
            channels = wf.getnchannels()
            frames = wf.getnframes()
            if sample_rate > 0:
                duration_s = round(frames / sample_rate, 3)
    except Exception:  # noqa: BLE001
        pass
    mtime = path.stat().st_mtime
    return {
        "name": path.name,
        "size": size,
        "duration_s": duration_s,
        "sample_rate": sample_rate,
        "channels": channels,
        "mtime": mtime,
        "created_at": datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S"),
        "url": "/api/float/clips/" + quote(path.name),
    }


def list_clips(limit: int = 100) -> list[dict[str, Any]]:
    base = clips_dir()
    files = [p for p in base.iterdir() if p.is_file() and p.suffix.lower() == ".wav"]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [_wav_meta(p) for p in files[: max(1, int(limit))]]


def resolve_clip(name: str) -> Path | None:
    """只允许访问保存目录内由本模块生成的 WAV 文件名。"""
    raw = (name or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw or not _SAFE_NAME_RE.match(raw):
        return None
    base = clips_dir().resolve()
    path = (base / raw).resolve()
    if path.parent != base or not path.is_file():
        return None
    return path


def save_clip(filename: str, data: bytes) -> dict[str, Any]:
    """校验并保存一个 WAV 文件；返回文件元信息。校验失败抛 ValueError。"""
    if not data:
        raise ValueError("空音频文件")
    if len(data) > MAX_CLIP_BYTES:
        raise ValueError("音频文件过大")
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("只支持 WAV 音频")
    try:
        with wave.open(io.BytesIO(data), "rb") as wf:
            sr = wf.getframerate()
            frames = wf.getnframes()
            ch = wf.getnchannels()
            width = wf.getsampwidth()
            if sr <= 0 or frames <= 0:
                raise ValueError("音频为空")
            duration = frames / float(sr)
            if duration > MAX_CLIP_SECONDS + 2.0:
                raise ValueError(f"保存时长不能超过 {int(MAX_CLIP_SECONDS)} 秒")
            if ch != 1 or width != 2:
                raise ValueError("只接受 16 kHz 单声道 16-bit WAV")
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"无法解析 WAV：{e}")

    stem = Path(filename or "").stem
    stem = _NAME_RE.sub("_", stem).strip("._-")[:60]
    if not stem:
        stem = "浮窗录音_" + datetime.now().strftime("%Y%m%d_%H%M%S")
    base = clips_dir()
    target = base / f"{stem}.wav"
    n = 2
    while target.exists():
        target = base / f"{stem}_{n}.wav"
        n += 1
    tmp = target.with_suffix(".wav.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return _wav_meta(target)


def open_clips_dir() -> str:
    """在系统文件管理器中打开保存目录（Windows 资源管理器 / macOS Finder / Linux）。"""
    path = clips_dir()
    if sys.platform.startswith("win"):
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])
    return str(path)
