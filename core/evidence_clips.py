"""证据切片追溯：为结果中的每条证据绑定可回放/下载的视频或音频切片。

设计：
- 每条证据（顶层 explanations 与各辅助模块证据列表）在结果 JSON 里带 `clip`：
  {start, end, duration, label, kind: "video"|"audio", video_url, audio_url, poster_url, download_url, group, member_id}
- 切片不提前生成，由 /api/jobs/{job_id}/evidence-clip 端点按需用 FFmpeg 截取并缓存到
  `data/jobs/<job_id>/clips/`：视频任务生成带声音的 MP4 切片 + 独立音频切片 + 关键帧 JPG；
  纯音频任务生成 MP3 切片。
- v1.19 起，界面不再按组播放：每条证据都有自己的「悬浮窗播放」按钮，可以在任意证据处
  打开同一个悬浮窗。起止各相差 ≤0.35 s 的证据仍归入同一个“同切片集合”（G1、G2…），
  但只用于两件事：① 复用同一份切片 URL，避免重复截取；② 把落在同一时间窗里的全部
  疑点/反证（scope、side、title、detail、精确 time_ranges）聚合到 `groups[].members`，
  让前端在悬浮窗旁逐条注释、并随播放进度高亮当前时刻命中的证据。
- 时间范围优先取证据自带的 `time_ranges`（如口腔状态失配区间、多模型一致窗口、局部可疑区间）；
  否则回到时间轴峰值窗口附近，保证每条证据都有可回放的定位。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

EVIDENCE_CLIPS_VERSION = 3
MIN_CLIP_S = 5.0
MAX_CLIP_S = 15.0
PAD_S = 1.5
DEFAULT_LEN_S = 8.0
GROUP_TOL_S = 0.35  # 起止各相差不超过 0.35 s 视为同一段，复用切片并聚合注释


def _normalize_time_ranges(ranges: Any, duration: float) -> list[list[float]]:
    """把证据自带的 time_ranges 清洗成落在素材时长内的 [[start, end], ...]（秒，保留 2 位）。"""
    out: list[list[float]] = []
    if not isinstance(ranges, (list, tuple)):
        return out
    dur = float(duration or 0.0)
    if not (math.isfinite(dur) and dur > 0):
        dur = 0.0
    for r in ranges:
        try:
            if isinstance(r, dict):
                a, b = float(r.get("start")), float(r.get("end"))
            else:
                a, b = float(r[0]), float(r[1])
        except Exception:
            continue
        if not (math.isfinite(a) and math.isfinite(b)) or b <= a:
            continue
        if dur > 0:
            a = max(0.0, min(dur, a))
            b = max(0.0, min(dur, b))
        else:
            a = max(0.0, a)
        if b - a < 0.05:
            continue
        out.append([round(a, 2), round(b, 2)])
    # 合并完全重叠的区间并按起点排序
    out.sort(key=lambda x: (x[0], x[1]))
    dedup: list[list[float]] = []
    for a, b in out:
        if dedup and abs(dedup[-1][0] - a) < 0.02 and abs(dedup[-1][1] - b) < 0.02:
            continue
        dedup.append([a, b])
    return dedup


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


_SCOPE_LABELS = {
    "physiology": "人声生理约束",
    "articulation": "发音/咬字动力学",
    "environment": "录音环境/现场痕迹",
    "prosody": "语气/共鸣动力学",
    "expression_dynamics": "表情动态",
    "prosody_expression": "语气—表情匹配",
    "affect_congruence": "神态—情绪一致性",
    "oral_state": "口腔状态",
    "preparation": "预备动作—协同发音",
    "multivoice": "多声源—双声重叠/极速换声",
    "technique_state": "技巧—口颌状态",
    "consonant_posture": "辅音口型—声学失配",
    "breath_capacity": "气口—长句长音生理一致性",
    "mic_posture": "麦克风持握—近讲一致性",
    "high_jump_posture": "高跳跃音/快字—口型响应",
    "stage_effort": "舞台动作—气息稳定性与高音表情",
    "speech_song": "唱—说声学差异",
    "accent_tone": "口音—语气拟态一致性",
    "mechanical_feel": "廉价 AI 声学机械感",
}


def _iter_evidence_lists(result: dict[str, Any]):
    """遍历结果里所有可能展示给用户的证据列表，产出 (scope_label, side, list)。"""
    ex = result.get("explanations")
    if isinstance(ex, dict):
        for key in ("for_ai", "for_real"):
            if isinstance(ex.get(key), list):
                yield "综合解释", key, ex[key]
    for key in ("physiology", "articulation", "environment", "prosody", "multivoice", "speech_song", "accent_tone", "mechanical_feel"):
        blk = result.get(key)
        if isinstance(blk, dict):
            blk_ex = blk.get("explanations")
            if isinstance(blk_ex, dict):
                for side in ("for_ai", "for_real"):
                    if isinstance(blk_ex.get(side), list):
                        yield _SCOPE_LABELS[key], side, blk_ex[side]
    av = result.get("av_sync")
    if isinstance(av, dict):
        for sub_key, sub in (
            ("av", av), ("expression_dynamics", av.get("expression_dynamics")),
            ("prosody_expression", av.get("prosody_expression")),
            ("affect_congruence", av.get("affect_congruence")), ("oral_state", av.get("oral_state")),
            ("preparation", av.get("preparation")),
            ("technique_state", av.get("technique_state")),
            ("consonant_posture", av.get("consonant_posture")),
            ("breath_capacity", av.get("breath_capacity")),
            ("mic_posture", av.get("mic_posture")),
            ("high_jump_posture", av.get("high_jump_posture")),
            ("stage_effort", av.get("stage_effort")),
        ):
            if not isinstance(sub, dict):
                continue
            sub_ex = sub.get("explanations")
            if isinstance(sub_ex, dict):
                for side in ("for_ai", "for_real"):
                    if isinstance(sub_ex.get(side), list):
                        yield ("声画一致性" if sub_key == "av" else _SCOPE_LABELS[sub_key]), side, sub_ex[side]
    vis = result.get("visual")
    if isinstance(vis, dict):
        vis_ex = vis.get("explanations")
        if isinstance(vis_ex, dict):
            for side in ("for_ai", "against_ai"):
                if isinstance(vis_ex.get(side), list):
                    yield "画面检测", side, vis_ex[side]
    pitch = result.get("pitch")
    if isinstance(pitch, dict):
        pex = pitch.get("explanation")
        if isinstance(pex, dict):
            for side in ("for_corrected", "against"):
                if isinstance(pex.get(side), list):
                    yield "修音检测", side, pex[side]


def _side_label(side: str, tactical_prone: bool = False) -> str:
    if tactical_prone:
        return "观察（易被战术模仿）"
    return {
        "for_ai": "支持疑似 AI", "for_real": "支持真人侧线索",
        "against_ai": "反向线索", "for_corrected": "支持修音", "against": "不支持修音",
    }.get(side, side)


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

    # 1) 收集成员并给每条证据绑定切片；同时保留完整注释信息供悬浮窗旁注使用
    records: list[dict[str, Any]] = []
    for scope, side, lst in _iter_evidence_lists(result):
        for item in lst:
            if not isinstance(item, dict):
                continue
            ranges = item.get("time_ranges")
            norm_ranges = _normalize_time_ranges(ranges, duration)
            anchor = norm_ranges if norm_ranges else fallback
            start, end = pick_clip_window(anchor, duration)
            member_id = f"E{len(records) + 1}"
            clip = _clip_urls(job_id, start, end, is_video)
            clip["member_id"] = member_id
            item["clip"] = clip
            records.append({
                "id": member_id, "item": item, "clip": clip, "scope": scope, "side": side,
                "title": str(item.get("title") or "未命名证据"),
                "detail": str(item.get("detail") or ""),
                "time_ranges": norm_ranges,
                "has_ranges": bool(norm_ranges),
                "tactical_prone": bool(item.get("tactical_prone")),
                "tactical_note": str(item.get("tactical_note") or ""),
            })

    # 2) 相同/近似窗口归入同一个“同切片集合”（起止各相差 ≤ GROUP_TOL_S）
    #    仅用于复用切片 URL 与聚合悬浮窗旁注，不再作为“按组播放”的入口
    clusters: list[dict[str, Any]] = []
    for rec in records:
        c = rec["clip"]
        hit = None
        for g in clusters:
            if abs(g["start"] - c["start"]) <= GROUP_TOL_S + 1e-9 and abs(g["end"] - c["end"]) <= GROUP_TOL_S + 1e-9:
                hit = g
                break
        if hit is None:
            hit = {"start": c["start"], "end": c["end"], "records": []}
            clusters.append(hit)
        hit["records"].append(rec)
    # 按时间顺序编号 G1、G2…；同组使用组内第一条（优先综合解释）的切片 URL
    clusters.sort(key=lambda g: (g["start"], g["end"]))
    groups: list[dict[str, Any]] = []
    for idx, g in enumerate(clusters, start=1):
        gid = f"G{idx}"
        recs = g["records"]
        rep: dict[str, Any] = next((r["clip"] for r in recs if r["scope"] == "综合解释"), recs[0]["clip"])
        members = [
            {
                "id": r["id"],
                "scope": r["scope"], "side": r["side"], "side_label": _side_label(r["side"], bool(r.get("tactical_prone"))),
                "title": r["title"], "detail": r["detail"],
                "tactical_prone": bool(r.get("tactical_prone")),
                "tactical_note": r.get("tactical_note") or "",
                "start": r["clip"]["start"], "end": r["clip"]["end"],
                "time_ranges": [list(x) for x in r.get("time_ranges") or []],
                "has_time_ranges": bool(r.get("has_ranges")),
                "anchor": "evidence" if r.get("has_ranges") else "fallback",
            }
            for r in recs
        ]
        for r in recs:
            r["clip"]["group"] = gid
            r["clip"]["group_size"] = len(recs)
            r["clip"]["group_label"] = (
                f"切片 {gid} · {r['clip']['label']} · 同切片 {len(recs)} 条证据" if len(recs) > 1
                else f"切片 {gid} · {r['clip']['label']}"
            )
        groups.append({
            "id": gid,
            "start": rep["start"], "end": rep["end"], "duration": rep["duration"], "label": rep["label"],
            "kind": rep["kind"], "is_video": rep["is_video"],
            "video_url": rep["video_url"], "audio_url": rep["audio_url"],
            "poster_url": rep["poster_url"], "download_url": rep["download_url"],
            "evidence_count": len(recs),
            "duplicate_count": len(recs) - 1,
            "shared": len(recs) > 1,
            "fallback_count": sum(1 for r in recs if not r.get("has_ranges")),
            "scopes": list(dict.fromkeys(r["scope"] for r in recs)),
            "members": members,
        })

    shared_groups = [g for g in groups if g["shared"]]
    result["evidence_clips"] = {
        "version": EVIDENCE_CLIPS_VERSION,
        "is_video": is_video,
        "count": len(records),
        "group_count": len(groups),
        "shared_group_count": len(shared_groups),
        "unique_count": len(groups),
        "merged_duplicates": len(records) - len(groups),
        "groups": groups,
        "note": (
            "每条证据按关联时间范围（否则时间轴峰值窗口）绑定 1–15 s 切片；视频任务提供带画面与声音的 MP4 切片、"
            "独立音频切片与关键帧，纯音频任务提供 MP3 切片。起止各相差 ≤0.35 s 的切片归为同一同切片集合（G1、G2…），"
            "仅用于复用切片文件并把同一时间窗的全部疑点/反证聚合到 members（含 scope、title、detail 与精确 time_ranges）。"
            "结果页不再按组播放：点击任意证据的播放按钮会打开悬浮窗，在旁边同步标注同切片的全部疑点与反证，"
            "并随播放进度高亮当前时刻命中的条目。"
        ),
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