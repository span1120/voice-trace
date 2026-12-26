"""证据切片追溯：为结果中的每条证据绑定可回放/下载的视频或音频切片。

设计：
- 每条证据（顶层 explanations 与各辅助模块证据列表）在结果 JSON 里带 `clip`：
  {start, end, duration, label, kind: "video"|"audio", video_url, audio_url, poster_url, download_url}
- 切片不提前生成，由 /api/jobs/{job_id}/evidence-clip 端点按需用 FFmpeg 截取并缓存到
  `data/jobs/<job_id>/clips/`：视频任务生成带声音的 MP4 切片 + 独立音频切片 + 关键帧 JPG；
  纯音频任务生成 MP3 切片。
- 时间范围优先取证据自带的 `time_ranges`（如口腔状态失配区间、多模型一致窗口、局部可疑区间）；
  否则回到时间轴峰值窗口附近，保证每条证据都有可回放的定位。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

EVIDENCE_CLIPS_VERSION = 1
MIN_CLIP_S = 5.0
MAX_CLIP_S = 15.0
PAD_S = 1.5
DEFAULT_LEN_S = 8.0


def fmt_clock(sec: float) -> str:
    sec = max(0.0, float(sec))
    if sec >= 3600:
        h = int(sec // 3600)
        m = int((sec % 3600) // 60)
        s = sec % 60
        return f"{h}:{m:02d}:{s:04.1f}"
    m = int(sec // 60)
    s = sec % 60
    return f"{m:02d}:{s:04.1f}"


def _tl_peak_range(result: dict[str, Any], duration: float) -> list[list[float]]:
    tl = result.get("timeline") or []
    best = None
    for w in tl:
        try:
            p = float(w.get("p_ai"))
            s, e = float(w.get("start", 0.0)), float(w.get("end", 0.0))
        except Exception:
            continue
        if e <= s:
            continue
        if best is None or p > best[0]:
            best = (p, s, e)
    if best is not None:
        return [[best[1], min(duration, best[2])]]
    # 无时间轴时按音频峰值取一段
    peaks = ((result.get("audio") or {}).get("peaks") or [])
    if peaks:
        try:
            idx = max(range(len(peaks)), key=lambda i: float(peaks[i]))
            tp = duration * idx / max(1, len(peaks) - 1)
            return [[max(0.0, tp - 2.0), min(duration, tp + 4.0)]]
        except Exception:
            pass
    return [[0.0, min(duration, DEFAULT_LEN_S)]]


def pick_clip_window(ranges: Any, duration: float, fps_hint: float = 1.0) -> tuple[float, float]:
    """把证据的时间范围整理成一个 1–15 s 的主切片窗口（单位秒，按 0.1 s 对齐）。"""
    dur = float(duration or 0.0)
    if not (math.isfinite(dur) and dur > 0):
        dur = 8.0
    clean: list[tuple[float, float]] = []
    if isinstance(ranges, (list, tuple)):
        for r in ranges:
            try:
                if isinstance(r, dict):
                    a, b = float(r.get("start")), float(r.get("end"))
                else:
                    a, b = float(r[0]), float(r[1])
            except Exception:
                continue
            if not (math.isfinite(a) and math.isfinite(b)):
                continue
            a = max(0.0, min(dur, a))
            b = max(0.0, min(dur, b))
            if b - a >= 0.10:
                clean.append((a, b))
    if clean:
        # 选持续最长的一段作为主切片锚点
        s, e = max(clean, key=lambda ab: (ab[1] - ab[0]))
        s = max(0.0, s - PAD_S)
        e = min(dur, e + PAD_S)
    else:
        s = 0.0
        e = min(dur, DEFAULT_LEN_S)

    # 至少 MIN_CLIP_S（素材本身更短则取全长），尽量围绕锚点居中；贴边时向另一侧补齐
    target = min(dur, MIN_CLIP_S)
    if e - s < target:
        need = target - (e - s)
        s = max(0.0, s - need / 2.0)
        e = min(dur, e + need / 2.0)
        if e - s < target:
            if s <= 1e-9:
                e = min(dur, target)
            elif e >= dur - 1e-9:
                s = max(0.0, e - target)
    # 至多 MAX_CLIP_S：长区间优先保留起点前 1.0 s + 后续内容
    if e - s > MAX_CLIP_S:
        orig_s = s + PAD_S if clean else 0.0
        s = max(0.0, min(orig_s - 1.0, dur - MAX_CLIP_S))
        e = min(dur, s + MAX_CLIP_S)
    # 如果靠近结尾导致窗口过短，向前补齐
    if dur >= MIN_CLIP_S and e - s < MIN_CLIP_S - 1e-6:
        s = max(0.0, e - MIN_CLIP_S)
        e = min(dur, s + MIN_CLIP_S)
    s10 = math.floor(max(0.0, s) * 10.0 + 1e-6) / 10.0
    e10 = math.ceil(min(dur, e) * 10.0 - 1e-6) / 10.0
    if e10 <= s10:
        e10 = min(dur, s10 + 0.5)
    if e10 - s10 > MAX_CLIP_S + 1e-6:
        e10 = s10 + MAX_CLIP_S
    return round(s10, 1), round(e10, 1)


def _clip_urls(job_id: str, start: float, end: float, is_video: bool) -> dict[str, Any]:
    q = f"start={start:.1f}&end={end:.1f}"
    base = f"/api/jobs/{job_id}/evidence-clip"
    audio_url = f"{base}?kind=audio&{q}"
    video_url = f"{base}?kind=video&{q}" if is_video else None
    poster_url = f"{base}?kind=poster&{q}" if is_video else None
    return {
        "start": round(start, 1),
        "end": round(end, 1),
        "duration": round(end - start, 1),
        "label": f"{fmt_clock(start)}–{fmt_clock(end)}",
        "kind": "video" if is_video else "audio",
        "is_video": bool(is_video),
        "video_url": video_url,
        "audio_url": audio_url,
        "poster_url": poster_url,
        "download_url": (video_url or audio_url),
    }


def _iter_evidence_lists(result: dict[str, Any]):
    """遍历结果里所有可能展示给用户的证据列表。"""
    ex = result.get("explanations")
    if isinstance(ex, dict):
        for key in ("for_ai", "for_real"):
            if isinstance(ex.get(key), list):
                yield ex[key]
    for key in ("physiology", "articulation", "environment", "prosody"):
        blk = result.get(key)
        if isinstance(blk, dict):
            blk_ex = blk.get("explanations")
            if isinstance(blk_ex, dict):
                for side in ("for_ai", "for_real"):
                    if isinstance(blk_ex.get(side), list):
                        yield blk_ex[side]
    av = result.get("av_sync")
    if isinstance(av, dict):
        for sub in (av, av.get("expression_dynamics"), av.get("prosody_expression"),
                    av.get("affect_congruence"), av.get("oral_state")):
            if not isinstance(sub, dict):
                continue
            sub_ex = sub.get("explanations")
            if isinstance(sub_ex, dict):
                for side in ("for_ai", "for_real"):
                    if isinstance(sub_ex.get(side), list):
                        yield sub_ex[side]
    vis = result.get("visual")
    if isinstance(vis, dict):
        vis_ex = vis.get("explanations")
        if isinstance(vis_ex, dict):
            for side in ("for_ai", "against_ai"):
                if isinstance(vis_ex.get(side), list):
                    yield vis_ex[side]
    pitch = result.get("pitch")
    if isinstance(pitch, dict):
        pex = pitch.get("explanation")
        if isinstance(pex, dict):
            for side in ("for_corrected", "against"):
                if isinstance(pex.get(side), list):
                    yield pex[side]


def attach_evidence_clips(
    result: dict[str, Any],
    job_id: str,
    workdir: str | Path | None = None,
    source_path: str | Path | None = None,
) -> dict[str, Any]:
    """在 result 上就地附加每条证据的 clip 元数据，返回 result。

    不生成实际切片文件；切片由 API 路由在首次访问时按需生成并缓存。
    """
    info = (result.get("audio") or {}).get("info") or {}
    is_video = bool(info.get("is_video") or info.get("has_video"))
    try:
        duration = float((result.get("audio") or {}).get("duration") or info.get("duration") or 0.0)
    except Exception:
        duration = 0.0
    if not (math.isfinite(duration) and duration > 0):
        duration = 8.0
    fallback = _tl_peak_range(result, duration)

    n_items = 0
    for lst in _iter_evidence_lists(result):
        for item in lst:
            if not isinstance(item, dict):
                continue
            ranges = item.get("time_ranges")
            anchor = ranges if ranges else fallback
            start, end = pick_clip_window(anchor, duration)
            item["clip"] = _clip_urls(job_id, start, end, is_video)
            n_items += 1
    result["evidence_clips"] = {
        "version": EVIDENCE_CLIPS_VERSION,
        "is_video": is_video,
        "count": n_items,
        "note": "每条证据按关联时间范围（否则时间轴峰值窗口）绑定 1–15 s 切片；视频任务提供带画面与声音的 MP4 切片、独立音频切片与关键帧，纯音频任务提供 MP3 切片。",
    }
    return result


def find_source_file(workdir: str | Path) -> Path | None:
    wd = Path(workdir)
    if not wd.exists():
        return None
    for p in sorted(wd.glob("source.*")):
        if p.is_file() and p.stat().st_size > 0:
            return p
    return None