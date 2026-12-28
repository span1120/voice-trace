"""真假切换分段审阅（v1.33）。

有些 AI 假唱并非整场都由合成声音完成，而是在同一场演出中与真人真唱来回切换。
本模块只读取已有时间轴（4.04 s 窗、1 s 步长）做「分段定位」，把整段素材划分为：

- 假唱候选段（高 AI 倾向区间）
- 真唱候选段（低 AI 倾向区间）
- 不确定段（概率过渡区 / 过短而不足以单列的波动）

然后把同类片段分别拼成「真唱候选版」与「假唱候选版」，交给上层任务执行器做
真正独立的复检（截取拼接 → 重跑完整检测流程 → 各自独立的证据切片）。

边界与计分原则：
1. 本模块绝不修改整片 P(AI)、置信度、判决或主证据链；它只新增 `segment_review`。
2. 低疑段只代表「模型在该区间倾向低」，不等于已证实真人真唱（清唱、规避型 AI、
   伴奏分离误差都可能造成低分）；高疑段也不等于司法意义上的伪造认定。
3. 4.04 s 重叠窗会造成约 ±2 s 的边界模糊，所有切换点均标注不确定度。
4. 只有高、低两类候选段均达到最短时长、概率差足够大时才判定为「疑似真假切换」，
   避免把歌曲中正常的高音、颤音、混响波动硬拆成真假两段。
"""
from __future__ import annotations

import math
from typing import Any

SEGMENT_REVIEW_VERSION = 1

# ---- 可解释阈值（全部为百分制融合概率） -------------------------------------
HIGH_ENTER = 62.0          # 从不确定区进入「假唱候选」需要达到
HIGH_STAY = 50.0           # 已在候选区时，跌破该值才离开（滞回）
LOW_ENTER = 38.0           # 从不确定区进入「真唱候选」需要达到
LOW_STAY = 50.0            # 已在候选区时，升破该值才离开（滞回）
MIN_SEG_S = 6.0            # 单段最短时长（秒），低于此值只作波动忽略
MIN_TOTAL_S = 8.0          # 每一类候选段合计最短时长
MIN_CONTRAST_PP = 20.0     # 高疑段与低疑段的平均概率差至少 20 个百分点
EDGE_UNCERTAINTY_S = 2.0   # 4.04 s 窗 / 1 s 步长导致的切换边界不确定约 ±2 s
MERGE_GAP_S = 2.0          # 同类候选段之间不超过 2 s 的不确定间隙可合并
PREVIEW_MAX_S = 10.0       # 分段预览默认最长 10 秒（实际切片可更长）
PREVIEW_MIN_S = 4.0

KIND_LABELS = {
    "ai": "假唱候选段",
    "live": "真唱候选段",
    "uncertain": "不确定段",
}
KIND_SHORT = {"ai": "假唱候选", "live": "真唱候选", "uncertain": "不确定"}


def fmt_clock(sec: float) -> str:
    sec = max(0.0, float(sec or 0.0))
    m = int(sec // 60)
    s = sec % 60
    return f"{m:02d}:{s:04.1f}"


def _clip_urls(job_id: str, start: float, end: float, is_video: bool, tag: str = "") -> dict[str, Any]:
    q = f"start={start:.1f}&end={end:.1f}"
    base = f"/api/jobs/{job_id}/evidence-clip"
    audio_url = f"{base}?kind=audio&{q}"
    video_url = f"{base}?kind=video&{q}" if is_video else None
    poster_url = f"{base}?kind=poster&{q}" if is_video else None
    label = f"{fmt_clock(start)}–{fmt_clock(end)}"
    if tag:
        label = f"{tag} {label}"
    return {
        "start": round(start, 1),
        "end": round(end, 1),
        "duration": round(end - start, 1),
        "label": label,
        "kind": "video" if is_video else "audio",
        "is_video": bool(is_video),
        "video_url": video_url,
        "audio_url": audio_url,
        "poster_url": poster_url,
        "download_url": (video_url or audio_url),
        "preview": True,
    }


def _round(x: float, nd: int = 2) -> float:
    try:
        v = float(x)
    except Exception:
        return 0.0
    if not math.isfinite(v):
        return 0.0
    return round(v, nd)


def _timeline_windows(timeline: Any) -> list[dict[str, float]]:
    out: list[dict[str, float]] = []
    if not isinstance(timeline, (list, tuple)):
        return out
    for w in timeline:
        if not isinstance(w, dict):
            continue
        try:
            s, e, p = float(w.get("start")), float(w.get("end")), float(w.get("p_ai"))
        except Exception:
            continue
        if not (math.isfinite(s) and math.isfinite(e) and math.isfinite(p)) or e <= s:
            continue
        out.append({"start": max(0.0, s), "end": max(0.0, e), "p": min(100.0, max(0.0, p))})
    out.sort(key=lambda x: (x["start"], x["end"]))
    return out


def _per_second_series(windows: list[dict[str, float]], duration: float) -> tuple[list[float | None], list[int]]:
    """把 4.04 s 重叠窗投影到 1 Hz 时间格：每一秒取覆盖它的所有窗口均值。"""
    n_sec = max(1, int(math.ceil(max(0.0, duration) - 1e-9)))
    buckets: list[list[float]] = [[] for _ in range(n_sec)]
    wcounts = [0] * n_sec
    for w in windows:
        s = max(0, min(n_sec - 1, int(math.floor(w["start"] + 1e-9))))
        e = max(s + 1, min(n_sec, int(math.ceil(w["end"] - 1e-9))))
        for t in range(s, e):
            buckets[t].append(w["p"])
            wcounts[t] += 1
    series: list[float | None] = []
    for b in buckets:
        series.append(round(sum(b) / len(b), 2) if b else None)
    return series, wcounts


def _state_machine(series: list[float | None]) -> list[str | None]:
    state: str | None = None
    labels: list[str | None] = []
    for p in series:
        if p is None:
            labels.append(None)
            continue
        if state == "ai":
            if p >= HIGH_STAY:
                labels.append("ai")
                continue
            state = None
        elif state == "live":
            if p <= LOW_STAY:
                labels.append("live")
                continue
            state = None
        if p >= HIGH_ENTER:
            state = "ai"
        elif p <= LOW_ENTER:
            state = "live"
        else:
            state = None
        labels.append(state)
    return labels


def _rle(n: int, labels: list[str | None]) -> list[tuple[int, int, str]]:
    """按秒 RLE；None 归为 uncertain。"""
    runs: list[tuple[int, int, str]] = []
    for t in range(n):
        kind = labels[t] or "uncertain"
        if runs and runs[-1][2] == kind:
            runs[-1] = (runs[-1][0], t + 1, kind)
        else:
            runs.append((t, t + 1, kind))
    return runs


def _merge_same_kind(runs: list[tuple[int, int, str]], max_gap_s: int = int(MERGE_GAP_S)) -> list[tuple[int, int, str]]:
    """合并被很短 uncertain 间隙隔开的同类候选段。"""
    out: list[tuple[int, int, str]] = []
    i = 0
    while i < len(runs):
        a, b, kind = runs[i]
        if kind == "uncertain":
            out.append(runs[i])
            i += 1
            continue
        j = i + 1
        end = b
        while j + 1 < len(runs) and runs[j][2] == "uncertain" and runs[j + 1][2] == kind:
            gap = runs[j][1] - runs[j][0]
            if gap > max_gap_s:
                break
            end = runs[j + 1][1]
            j += 2
        out.append((a, end, kind))
        i = j
    # 合并后相邻同类段（可能没有间隙）
    merged: list[tuple[int, int, str]] = []
    for r in out:
        if merged and merged[-1][2] == r[2]:
            merged[-1] = (merged[-1][0], r[1], r[2])
        else:
            merged.append(r)
    return merged


def _drop_short(runs: list[tuple[int, int, str]], min_len_s: int = int(MIN_SEG_S)) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    for a, b, kind in runs:
        if kind != "uncertain" and (b - a) < min_len_s:
            out.append((a, b, "uncertain"))
        else:
            out.append((a, b, kind))
    return out


def _aggregate_unknown(runs: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    for r in runs:
        if out and out[-1][2] == r[2]:
            out[-1] = (out[-1][0], r[1], r[2])
        else:
            out.append(r)
    return out


def _preview_window(run_start: float, run_end: float, focal_t: float) -> tuple[float, float]:
    """在候选段内围绕最极端的一秒取 ≤10 s 的预览窗口；不跨出该段。"""
    s = max(0.0, float(run_start))
    e = max(s, float(run_end))
    seg_len = e - s
    if seg_len <= PREVIEW_MAX_S + 1e-6:
        return _align_window(s, e)
    focal = min(max(float(focal_t), s), e)
    half = PREVIEW_MAX_S / 2.0
    ws = focal - half
    we = focal + half
    if ws < s:
        ws, we = s, s + PREVIEW_MAX_S
    if we > e:
        we = e
        ws = max(s, e - PREVIEW_MAX_S)
    return _align_window(ws, we)


def _align_window(ws: float, we: float) -> tuple[float, float]:
    s10 = math.floor(max(0.0, ws) * 10.0 + 1e-6) / 10.0
    e10 = math.ceil(max(0.0, we) * 10.0 - 1e-6) / 10.0
    if e10 - s10 > PREVIEW_MAX_S + 1e-6:
        e10 = s10 + PREVIEW_MAX_S
    if e10 <= s10:
        e10 = s10 + 0.5
    return round(s10, 1), round(e10, 1)


def build_segment_review(
    result: dict[str, Any],
    job_id: str | None = None,
    is_video: bool | None = None,
) -> dict[str, Any]:
    """分析整片时间轴，返回可序列化的 `segment_review` 对象（不修改 result）。"""
    audio = result.get("audio") if isinstance(result.get("audio"), dict) else {}
    info = audio.get("info") if isinstance(audio.get("info"), dict) else {}
    try:
        duration = float(audio.get("duration") or info.get("duration") or 0.0)
    except Exception:
        duration = 0.0
    if not (math.isfinite(duration) and duration > 0):
        duration = 0.0
    if is_video is None:
        is_video = bool(info.get("is_video") or info.get("has_video"))
    vid = bool(is_video)
    job_id = str(job_id or result.get("job_id") or "")

    base: dict[str, Any] = {
        "version": SEGMENT_REVIEW_VERSION,
        "available": False,
        "mixed": False,
        "status": "idle",
        "method": {
            "window_s": 4.04,
            "hop_s": 1.0,
            "high_enter": HIGH_ENTER,
            "low_enter": LOW_ENTER,
            "min_segment_s": MIN_SEG_S,
            "min_total_s": MIN_TOTAL_S,
            "min_contrast_pp": MIN_CONTRAST_PP,
            "boundary_uncertainty_s": EDGE_UNCERTAINTY_S,
        },
        "duration": _round(duration),
        "is_video": vid,
        "segments": [],
        "runs": [],
        "switch_events": [],
        "switch_count": 0,
        "versions": [],
        "headline": "",
        "summary": "",
        "label": "",
        "tone": "neutral",
        "caveats": [],
        "not_scoring": True,
        "note": "分段只做定位与独立复检入口，不修改整片 P(AI)、置信度、判决或主证据链。",
    }

    windows = _timeline_windows(result.get("timeline"))
    if duration < 10.0 or len(windows) < 3:
        base.update({
            "available": False,
            "label": "素材过短，无法分段",
            "headline": "暂不具备真假切换分段条件",
            "summary": "真假切换至少需要约 10 秒以上、3 个以上 4.04 秒分析窗，才能把一个片段与切换边界区分开。",
            "caveats": ["短片段无法区分「整段都是同一种状态」与「段内切换」。"],
        })
        return base

    series, wcounts = _per_second_series(windows, duration)
    labels = _state_machine(series)
    n_sec = len(labels)
    runs_i = _drop_short(_merge_same_kind(_rle(n_sec, labels)))
    # 丢弃短段后可能重新出现同类相邻，合并且再次合并短间隙（极少数情况）
    runs_i = _drop_short(_aggregate_unknown(_merge_same_kind(runs_i)))
    runs_i = _aggregate_unknown(runs_i)

    runs: list[dict[str, Any]] = []
    segments: list[dict[str, Any]] = []
    counters = {"ai": 0, "live": 0, "uncertain": 0}
    for a, b, kind in runs_i:
        a = max(0, min(n_sec, a))
        b = max(a, min(n_sec, b))
        start = float(a)
        end = min(duration, float(b))
        if end <= start:
            continue
        vals = [series[t] for t in range(a, b) if series[t] is not None]
        if kind in ("ai", "live") and not vals:
            kind = "uncertain"
        mean_p = round(sum(vals) / len(vals), 1) if vals else None
        peak_p = round(max(vals), 1) if vals else None
        low_p = round(min(vals), 1) if vals else None
        pref = {"ai": "A", "live": "L", "uncertain": "U"}[kind]
        counters[kind] += 1
        sid = f"{pref}{counters[kind]}"
        run = {
            "id": sid,
            "kind": kind,
            "label": KIND_LABELS[kind],
            "short_label": KIND_SHORT[kind],
            "start": _round(start),
            "end": _round(end),
            "duration": _round(end - start),
            "mean_p": mean_p,
            "max_p": peak_p,
            "min_p": low_p,
        }
        runs.append(run)
        if kind in ("ai", "live") and vals:
            # 该段内最极端的一秒，作为预览定位与证据摘要锚点
            focal_idx = max(range(a, b), key=lambda t: (series[t] if series[t] is not None else (-1 if kind == "ai" else 101)))
            if kind == "live":
                focal_idx = min(range(a, b), key=lambda t: (series[t] if series[t] is not None else 101))
            focal_t = float(focal_idx) + 0.5
            seg = dict(run)
            seg.update({
                "focal_t": _round(focal_t),
                "boundary_uncertainty_s": EDGE_UNCERTAINTY_S,
                "windows": sum(1 for w in windows if w["end"] > start + 1e-6 and w["start"] < end - 1e-6),
            })
            if job_id:
                ps, pe = _preview_window(start, end, focal_t)
                seg["preview_clip"] = _clip_urls(job_id, ps, pe, vid, tag=f"{sid} 预览")
            segments.append(seg)

    # ---- 混合判定 ------------------------------------------------------------
    live_segs = [s for s in segments if s["kind"] == "live"]
    ai_segs = [s for s in segments if s["kind"] == "ai"]
    live_total = round(sum(s["duration"] for s in live_segs), 2)
    ai_total = round(sum(s["duration"] for s in ai_segs), 2)

    def _weighted_mean(segs: list[dict[str, Any]]) -> float | None:
        num = 0.0
        den = 0.0
        for s in segs:
            if s.get("mean_p") is None:
                continue
            num += float(s["mean_p"]) * float(s["duration"])
            den += float(s["duration"])
        return round(num / den, 1) if den > 0 else None

    live_mean = _weighted_mean(live_segs)
    ai_mean = _weighted_mean(ai_segs)
    contrast = round((ai_mean - live_mean), 1) if (live_mean is not None and ai_mean is not None) else None

    # 顺序上交替出现的高低候选段 → 切换事件
    switch_events: list[dict[str, Any]] = []
    prev: dict[str, Any] | None = None
    for r in runs:
        if r["kind"] not in ("ai", "live"):
            continue
        if prev is not None and prev["kind"] != r["kind"]:
            boundary = _round((float(prev["end"]) + float(r["start"])) / 2.0, 1)
            switch_events.append({
                "time": boundary,
                "from": prev["kind"],
                "to": r["kind"],
                "from_id": prev["id"],
                "to_id": r["id"],
                "label": f"{KIND_SHORT[prev['kind']]} → {KIND_SHORT[r['kind']]}",
                "uncertainty_s": EDGE_UNCERTAINTY_S,
            })
        prev = r

    enough_duration = (len(live_segs) >= 1 and len(ai_segs) >= 1
                       and live_total >= MIN_TOTAL_S and ai_total >= MIN_TOTAL_S)
    contrast_ok = contrast is not None and contrast >= MIN_CONTRAST_PP
    extremes_ok = (
        bool(ai_segs) and bool(live_segs)
        and max(float(s["max_p"] or 0.0) for s in ai_segs) >= 68.0
        and min(float(s["min_p"] or 100.0) for s in live_segs) <= 32.0
    )
    mixed = bool(enough_duration and contrast_ok and extremes_ok and switch_events)

    base["runs"] = runs
    base["segments"] = segments
    base["switch_events"] = switch_events
    base["switch_count"] = len(switch_events)
    base["stats"] = {
        "ai_segment_count": len(ai_segs),
        "live_segment_count": len(live_segs),
        "ai_total_s": ai_total,
        "live_total_s": live_total,
        "ai_mean_p": ai_mean,
        "live_mean_p": live_mean,
        "contrast_pp": contrast,
        "ai_peak_p": max((float(s["max_p"] or 0.0) for s in ai_segs), default=None),
        "live_low_p": min((float(s["min_p"] or 100.0) for s in live_segs), default=None),
        "analyzed_seconds": n_sec,
        "covered_seconds": sum(1 for w in wcounts if w > 0),
    }
    base["caveats"] = [
        f"分段依据是 4.04 秒重叠窗、1 秒步长的融合概率变化；切换边界只能定位到约 ±{EDGE_UNCERTAINTY_S:.0f} 秒，不能当作逐帧切点。",
        "「真唱候选段」只表示模型在该区间 AI 倾向低，不等于已经证实真人真唱：高级 AI 可局部规避检测，清唱/无伴奏也不是真唱证据；仍需结合声画一致性、气口、麦克风持握、原文件链人工复核。",
        "「假唱候选段」只表示模型在该区间给出较高 AI 倾向；强颤音、高音、混响、修音或人声分离误差都可能造成局部波动。",
        "把片段拼接后重跑完整流程得到的是「拼接版本独立复检」，拼接处的窗边界、节奏与混响跳变可能影响结果，不能完全等同连续现场原声。",
        "本模块不修改整片 P(AI)、置信度、判决或主证据链；任何单一段落都不能脱离上下文单独作为公开指控依据。",
    ]

    if not live_segs or not ai_segs:
        only = "高 AI 倾向" if ai_segs else ("低 AI 倾向" if live_segs else "不确定")
        base.update({
            "available": True,
            "mixed": False,
            "tone": "neutral",
            "label": "未检出明确真假切换",
            "headline": f"全片以「{only}」区间为主，未形成站得住的两类候选段",
            "summary": (
                f"分析约 {duration:.1f} s：未同时找到≥{MIN_SEG_S:.0f} s 的假唱候选段与真唱候选段。"
                + (f"高疑段合计 {ai_total:.1f} s。" if ai_segs else "")
                + (f"低疑段合计 {live_total:.1f} s。" if live_segs else "")
                + "这更常见于全片状态一致，或切换片段过短（低于最小分段时长）——不排除极短切换或检测规避，需人工听审。"
            ),
        })
        return base

    if not mixed:
        why = []
        if not enough_duration:
            why.append(f"两类候选段合计时长不足（假唱候选 {ai_total:.1f} s、真唱候选 {live_total:.1f} s，均需≥{MIN_TOTAL_S:.0f} s）")
        if not contrast_ok:
            why.append(f"高低段平均概率差仅 {contrast if contrast is not None else '—'} 个百分点（需≥{MIN_CONTRAST_PP:.0f}）")
        if not extremes_ok:
            why.append("极端值不够分明（需假唱候选峰值≥68% 且真唱候选谷值≤32%）")
        if not switch_events:
            why.append("两类候选段没有交替出现")
        base.update({
            "available": True,
            "mixed": False,
            "tone": "neutral",
            "label": "有局部差异，但不足以判定真假切换",
            "headline": "检出局部高低概率段，证据强度不足以拆成真假两版",
            "summary": (
                f"假唱候选段 {len(ai_segs)} 段（{ai_total:.1f} s，均值 {ai_mean if ai_mean is not None else '—'}%），"
                f"真唱候选段 {len(live_segs)} 段（{live_total:.1f} s，均值 {live_mean if live_mean is not None else '—'}%），"
                f"差值 {contrast if contrast is not None else '—'} 个百分点，切换候选 {len(switch_events)} 次。"
                "未达分段门槛：" + "；".join(why) + "。为避免把正常动态波动误拆成真假两段，本报告不生成两版独立鉴定。"
            ),
        })
        return base

    # ---- 混合：构造真唱候选版 / 假唱候选版 -----------------------------------
    def _version(key: str, label: str, tone: str, segs: list[dict[str, Any]], total: float, mean_p: float | None) -> dict[str, Any]:
        ordered = sorted(segs, key=lambda s: s["start"])
        return {
            "key": key,
            "label": label,
            "candidate_label": f"{label}（{'低 AI 倾向' if key == 'live' else '高 AI 倾向'}）",
            "tone": tone,
            "status": "pending",
            "job_id": None,
            "error": None,
            "segments": [
                {"segment_id": s["id"], "start": s["start"], "end": s["end"], "duration": s["duration"],
                 "mean_p": s["mean_p"], "max_p": s["max_p"], "min_p": s["min_p"]}
                for s in ordered
            ],
            "segment_ids": [s["id"] for s in ordered],
            "total_s": round(total, 2),
            "coverage_pct": round(100.0 * total / duration, 1) if duration > 0 else 0.0,
            "estimate_p_ai_pct": mean_p,
            "view": None,
        }

    base["versions"] = [
        _version("live", "真人真唱候选版", "real", live_segs, live_total, live_mean),
        _version("ai", "AI 假唱候选版", "ai", ai_segs, ai_total, ai_mean),
    ]
    base.update({
        "available": True,
        "mixed": True,
        "tone": "ai_soft",
        "label": "疑似真唱 / 假唱来回切换",
        "headline": f"检出 {len(switch_events)} 次疑似真假切换：假唱候选 {ai_total:.1f} s / 真唱候选 {live_total:.1f} s",
        "summary": (
            f"时间轴出现 {len(ai_segs)} 段高疑区间（合计 {ai_total:.1f} s，均值 {ai_mean}% ，峰值 {base['stats']['ai_peak_p']}%）"
            f"与 {len(live_segs)} 段低疑区间（合计 {live_total:.1f} s，均值 {live_mean}% ，谷值 {base['stats']['live_low_p']}%），"
            f"高低概率差 {contrast} 个百分点，按时间顺序发生 {len(switch_events)} 次候选状态交替。"
            "建议分别生成「真人真唱候选版」与「AI 假唱候选版」的拼接版本，各自重跑完整流程并独立出报告与切片；"
            "两版结果仅用于复核定位，不直接改写整片结论，也不把低疑段自动当成已证实真唱。"
        ),
    })
    return base


def attach_segment_review(result: dict[str, Any], job_id: str | None = None) -> dict[str, Any]:
    """在 result 上附加 `segment_review`（失败不抛异常）。"""
    try:
        result["segment_review"] = build_segment_review(result, job_id=job_id)
    except Exception as e:  # noqa: BLE001
        result["segment_review"] = {
            "version": SEGMENT_REVIEW_VERSION, "available": False, "mixed": False, "status": "error",
            "label": "分段审阅生成失败", "headline": "真假切换分段审阅生成失败",
            "summary": f"{type(e).__name__}: {e}", "segments": [], "runs": [], "versions": [],
            "switch_events": [], "switch_count": 0, "caveats": [], "not_scoring": True,
        }
    return result