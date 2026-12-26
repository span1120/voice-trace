"""同曲鉴定的无界面执行器（供独立算力节点复用，不依赖 app.py / Web 前端）。

主软件本机模式仍使用 app.py 内的原流程；本模块与它保持同一套判定逻辑：
两段各截取前 4 分钟 → Demucs 分离人声（失败退回混音并标弱旁证）→ compare_takes。
返回值与 app.py 同曲鉴定结果结构一致（id / files / stems / verdict / metrics 等）。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .audio_io import decode_audio, find_ffmpeg, probe_media, run_cmd
from .config import SR
from .same_song import MAX_COMPARE_SECONDS, SameSongError, compare_takes

log = logging.getLogger("voicetrace.same_song_runner")

BROWSER_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v"}
# 与 app.SAME_TRIM_SECONDS 保持一致：前 4 分钟 + 少量余量供解码/淡入淡出
SAME_TRIM_SECONDS = float(MAX_COMPARE_SECONDS) + 5.0


def same_media_entry(info: dict[str, Any], filename: str, size: int, sha: str, stored_ext: str) -> dict[str, Any]:
    is_video = bool(info.get("has_video") or info.get("is_video"))
    ext = (stored_ext or Path(filename).suffix or "").lower()
    vcodec = str(info.get("video_codec") or "").lower()
    browser_video = bool(is_video and ext in BROWSER_VIDEO_EXTS and vcodec in {"h264", "vp8", "vp9", "av1"})
    try:
        dur = float(info.get("duration") or 0.0)
    except Exception:
        dur = 0.0
    return {
        "filename": filename,
        "size_bytes": int(size),
        "sha256": sha,
        "duration": round(dur, 2),
        "is_video": is_video,
        "browser_video": browser_video,
        "width": info.get("width"),
        "height": info.get("height"),
        "audio_codec": info.get("audio_codec"),
        "video_codec": info.get("video_codec"),
    }


def trim_media_for_same(src: Path, dst: Path, max_seconds: float) -> Path | None:
    """为同曲鉴定截取前 max_seconds 秒并统一为 44.1 kHz 双声道 WAV；失败返回 None。"""
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        ff = find_ffmpeg()
        cmd = [ff, "-y", "-v", "error", "-nostdin", "-i", str(src), "-t", f"{max_seconds:.1f}",
               "-vn", "-sn", "-dn", "-map", "0:a:0", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(dst)]
        proc = run_cmd(cmd, timeout=600)
        if proc.returncode == 0 and dst.exists() and dst.stat().st_size > 2000:
            return dst
    except Exception as e:  # noqa: BLE001
        log.warning("trim for same-song failed: %s", e)
    try:
        if dst.exists():
            dst.unlink()
    except Exception:
        pass
    return None


def _relay(emit: Callable[[dict[str, Any]], None], which: str, p0: int, p1: int):
    def relay(ev: dict[str, Any]) -> None:
        if not isinstance(ev, dict) or ev.get("type") != "progress":
            return
        try:
            raw = float(ev.get("pct") or 17.0)
        except Exception:
            raw = 17.0
        frac = max(0.0, min(1.0, (raw - 17.0) / 21.0))
        pct = int(round(p0 + frac * (p1 - p0)))
        label = str(ev.get("label") or "人声分离中…")
        label = label.replace("Demucs 加载 htdemucs 并分离人声…", "Demucs 加载模型并分离人声…")
        label = label.replace("，进入多模型推理", "")
        emit({"type": "progress", "stage": f"separate_{which}", "pct": pct,
              "label": f"{which.upper()} 段：{label}"})
    return relay


def run_same_song_compare(
    *,
    same_id: str,
    workdir: str | Path,
    src_a: str | Path,
    src_b: str | Path,
    filename_a: str,
    filename_b: str,
    file_size_a: int,
    file_size_b: int,
    sha_a: str,
    sha_b: str,
    ext_a: str = "",
    ext_b: str = "",
    conditions: dict[str, Any] | None = None,
    emit: Callable[[dict[str, Any]], None] | None = None,
    created_ts: float | None = None,
) -> dict[str, Any]:
    """执行同曲鉴定完整计算并写入 workdir/result.json；异常向上抛出由调用方记录。"""
    emit = emit or (lambda _ev: None)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    src_a = Path(src_a)
    src_b = Path(src_b)
    conditions = conditions or {}
    emit({"type": "progress", "stage": "prepare", "pct": 4, "label": "读取两段文件信息，确认音轨与时长…"})
    info_a = probe_media(src_a)
    info_b = probe_media(src_b)
    if not info_a.get("audio_codec") and not info_a.get("duration"):
        raise RuntimeError("A 段文件没有检测到可解码的音轨")
    if not info_b.get("audio_codec") and not info_b.get("duration"):
        raise RuntimeError("B 段文件没有检测到可解码的音轨")
    files = {
        "a": same_media_entry(info_a, filename_a, file_size_a, sha_a, ext_a),
        "b": same_media_entry(info_b, filename_b, file_size_b, sha_b, ext_b),
    }
    emit({"type": "progress", "stage": "prepare", "pct": 8, "label": "文件信息已确认，开始准备比较…"})
    duplicate_bytes = bool(sha_a and sha_a == sha_b)

    stems = {"a": {"used": "pending", "error": None}, "b": {"used": "pending", "error": None}}
    if duplicate_bytes:
        emit({"type": "progress", "stage": "compare", "pct": 35,
              "label": "检测到两段文件 SHA-256 完全一致，跳过人声分离…"})
        trim_a = trim_media_for_same(src_a, workdir / "a" / "trim.wav", SAME_TRIM_SECONDS)
        trim_b = trim_media_for_same(src_b, workdir / "b" / "trim.wav", SAME_TRIM_SECONDS)
        xa = decode_audio(trim_a or src_a, sr=SR, channels=1, max_duration=float(MAX_COMPARE_SECONDS))
        xb = decode_audio(trim_b or src_b, sr=SR, channels=1, max_duration=float(MAX_COMPARE_SECONDS))
        stems = {"a": {"used": "skipped_duplicate_file", "error": None},
                 "b": {"used": "skipped_duplicate_file", "error": None}}
    else:
        xa = xb = None
        for which, src, p0, p1 in (("a", src_a, 10, 35), ("b", src_b, 36, 62)):
            emit({"type": "progress", "stage": f"separate_{which}", "pct": p0,
                  "label": f"{which.upper()} 段：准备分离人声（Demucs）…"})
            trim = trim_media_for_same(src, workdir / which / "trim.wav", SAME_TRIM_SECONDS)
            sep_input = trim or src
            mix_x = decode_audio(sep_input, sr=SR, channels=1, max_duration=float(MAX_COMPARE_SECONDS))
            mix_rms = float(np.sqrt(np.mean(mix_x.astype(np.float64) ** 2) + 1e-12))
            try:
                from .singing import separate_vocals
                sep = separate_vocals(sep_input, workdir / which, emit=_relay(emit, which, p0, p1), pct0=p0, pct1=p1)
            except Exception as e:  # noqa: BLE001
                log.warning("same-song separate %s failed: %s", which, e)
                sep = {"available": False, "error": f"{type(e).__name__}: {e}"}
            if sep.get("available") and sep.get("vocals16k") is not None:
                x = np.asarray(sep["vocals16k"][: int(MAX_COMPARE_SECONDS * SR)], dtype=np.float32)
                v_rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2) + 1e-12))
                if v_rms < max(0.0015, 0.02 * mix_rms):
                    sep = {"available": False,
                           "error": f"分离出的人声过弱（人声 RMS {v_rms:.4f}，混音 RMS {mix_rms:.4f}）"}
                else:
                    stems[which] = {"used": "demucs_vocals", "error": None}
                    if which == "a":
                        xa = x
                    else:
                        xb = x
            if not (sep.get("available") and sep.get("vocals16k") is not None):
                err = str(sep.get("error") or "未知错误")
                stems[which] = {"used": "mix_fallback", "error": err}
                emit({"type": "progress", "stage": f"separate_{which}", "pct": p1,
                      "label": f"{which.upper()} 段人声分离不可用，退回原始混音比较（伴奏重合会抬高一致度）"})
                if which == "a":
                    xa = mix_x
                else:
                    xb = mix_x
            emit({"type": "progress", "stage": f"separate_{which}", "pct": p1,
                  "label": f"{which.upper()} 段人声准备完成"})
        if xa is None or xb is None:
            raise RuntimeError("未能获得可比较的音频（解码或人声分离失败）")

    emit({"type": "progress", "stage": "compare", "pct": 68,
          "label": "对齐两段旋律，逐帧比较音高、节奏、音色、动态与波形…"})
    result = compare_takes(
        xa, xb, SR,
        file_sha256_a=sha_a, file_sha256_b=sha_b,
        max_seconds=float(MAX_COMPARE_SECONDS),
        conditions=conditions,
    )
    stem_fallback = any(v.get("used") == "mix_fallback" for v in stems.values())
    if stem_fallback:
        caveat = " 注意：本次至少有一段人声分离失败，退回原始混音比较，相同伴奏/混音可能抬高一致度，只能作弱旁证。"
        result["verdict"]["detail"] = str(result["verdict"].get("detail") or "") + caveat
        result["limitations"].insert(
            0, "本次至少一段未能分离人声，退回原始混音比较：相同伴奏、修音与混音会抬高一致度，本结果只能作弱旁证。")
        if isinstance(result.get("limits"), dict):
            result["limits"]["stem_fallback"] = True

    now_ts = float(created_ts if created_ts is not None else time.time())
    result["id"] = same_id
    result["created_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    result["created_ts"] = now_ts
    result["files"] = files
    result["stems"] = stems
    result["compare_seconds_limit"] = float(MAX_COMPARE_SECONDS)
    try:
        from .same_song_mix import build_same_song_mix
        emit({"type": "progress", "stage": "stem_mix", "pct": 86,
              "label": "生成双歌拼合试听、人声/伴奏分轨与人声反相差异音频…"})
        result["stem_audio"] = build_same_song_mix(
            same_dir=workdir, result=result, source_a=src_a, source_b=src_b, emit=emit,
            max_seconds=float(MAX_COMPARE_SECONDS),
        )
    except Exception as e:  # noqa: BLE001
        log.warning("same-song stem mix failed: %s", e)
        result["stem_audio"] = {"available": False, "reason": f"拼合试听生成失败：{type(e).__name__}: {e}"}
    tmp = workdir / "result.json.tmp"
    tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, workdir / "result.json")
    return result