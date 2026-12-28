"""麦克风类型—持握姿态—近讲声学一致性旁证（视频 + 音频，只作旁证）。

针对「低底座大振膜电容麦被当动圈麦手持、收音头没有正对振膜、反着用导致声音不靠前不贴耳」
这类演唱基础素养与收音状态矛盾。MediaPipe 478 点只提供人脸/口周关键点，本模块不训练
麦克风分类器、也不声称能识别具体品牌/型号；它只把两件可观察的事放在同一时间轴上：

1) 画面上的「持握/遮挡代理」：演唱中下部口周/下颌关键点持续缺失、或整个脸部在持续演唱段
   明显被遮挡（`rows.ok=0` / 嘴部几何 NaN）。手持麦贴近口部、手/麦身挡住下唇下巴时常见；
   但侧脸、低头、口罩、手挡脸、镜头切走也会触发，因此只是「疑似近讲/手持遮挡」代理。
2) 音频上的「近讲声学代理」：近距离正对心形/大振膜麦克风通常有更明显的低频近讲提升、
   人声高于底噪的余量与较稳定的近场能量；`near_field_support` 只用低/高频能量比、人声
   高于底噪的余量做保守 0–100 代理，不做型号识别，也不是声学测量。

只有「画面像手持/遮挡近讲」且「音频长期缺少近讲声学特征」同时成立，才给出可回放切片的
失配旁证；若画面有遮挡而音频近讲特征充足，则作为同向线索。没有遮挡代理时不适用。
只作旁证，不改 AV 五分量、声画置信度、综合 AI 概率与同曲判定；必须回放切片核对。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import numpy as np

log = logging.getLogger("voicetrace.mic_posture")

MIC_POSTURE_VERSION = 1

MIC_POSTURE_THRESHOLDS: dict[str, float] = {
    "near_field_weight": 0.65,
    "occlusion_weight": 0.35,
    "min_duration_s": 3.0,
    "min_active_s": 1.5,
    "active_above_noise_db": 6.0,
    "active_floor_db": -40.0,
    "hold_proxy_on": 0.18,       # 持续演唱帧中遮挡代理占比 ≥18% 才视为“像手持/遮挡近讲”
    "hold_proxy_strong": 0.42,
    "near_field_weak": 38.0,     # 近讲声学支持不足的候选阈值
    "near_field_strong": 24.0,
    "weak_score": 56.0,
    "strong_score": 64.0,
    "weak_cap": 55.0,
    "strong_cap": 63.5,
    "mismatch_win_s": 1.0,
    "mismatch_win_hop_s": 0.5,
    "event_min_win_hold": 0.22,
    "event_min_support": 38.0,
    "event_merge_gap_s": 0.6,
    "event_min_s": 0.8,
    "matched_support": 58.0,
}

_DEFAULT_CAVEATS = [
    "本模块不识别麦克风品牌/型号，也不判断“电容麦还是动圈麦”；画面只用 MediaPipe 478 点人脸/口周缺失作为持握遮挡代理，侧脸、低头、口罩、手挡脸、镜头切走都会触发。",
    "近讲声学代理只看低/高频能量比与人声高于底噪余量；不同麦克风指向性、EQ、压缩、混响、伴奏串入、人声分离残留与手机自动增益都会改变读数，不能当作声学测量或音质评价。",
    "手持麦用户不遮挡口周、或使用耳麦/头戴麦/隐藏领夹麦时本模块会不适用；即使有明显遮挡+近讲不足，也可能是远距离外放/后期混音/伴奏过响造成，只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率。",
    "请回放对应切片核对：大振膜电容麦不应反着用或像动圈麦一样握住网罩；电容麦收音头应对着口部大振膜，底座麦不应整只拿起手持，动圈麦近贴时要注意喷麦与近讲提升。",
]

MANUAL_MIC_CUES = [
    "底座式大振膜电容麦：应固定在底座/防震架，振膜正面朝向口部；整只拿起来当手持麦、手掌握住网罩会遮住大振膜并引入手持噪声。",
    "大振膜电容麦反着用（对着背面或无指向性的后面）：声音通常不靠前、不贴耳，近讲低频提升与清晰度都变差。",
    "动圈麦：可手持近贴口部，但网罩应正对嘴、保持 2–8 cm；握在网罩上会压低高频、闷音。",
    "手持电容麦/无线麦：若使用电容头，应避免反握或用网罩贴嘴喷气；检查麦头是否与嘴同轴、是否被手掌遮挡。",
    "耳麦/领夹麦：麦克风头在嘴角侧方 1–2 cm，不应被头发/衣领遮住；此时口周不遮挡，本模块不适用。",
    "收音听感核对：近讲正对时人声更靠前、低频更饱满但有喷麦；反用/远放时声像偏远、混响与房间感偏大、需要更高增益与压缩——这只能人工听审，不能仅凭波形定性。",
]


def mic_posture_unavailable(reason: str, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "not_applicable",
        "label": "证据不足",
        "tone": "neutral",
        "headline": "麦克风—持握姿态—近讲声学一致性证据不足",
        "summary": reason,
        "score": None,
        "components": [],
        "events": [],
        "mismatch_events": [],
        "matched_events": [],
        "metrics": {"manual_cues": list(MANUAL_MIC_CUES)},
        "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": list(_DEFAULT_CAVEATS)},
        "elapsed_seconds": round(float(elapsed), 2),
    }


def _clean(x: Any, n: int | None = None) -> np.ndarray:
    a = np.asarray(x, dtype=float).reshape(-1)
    if n is not None:
        if len(a) < n:
            a = np.pad(a, (0, n - len(a)), constant_values=np.nan)
        elif len(a) > n:
            a = a[:n]
    return a


def _robust_med(x: np.ndarray) -> float | None:
    v = x[np.isfinite(x)]
    return round(float(np.median(v)), 4) if v.size else None


def _safe_med(x: np.ndarray, mask: np.ndarray) -> float | None:
    v = x[mask & np.isfinite(x)]
    return round(float(np.median(v)), 4) if v.size else None


def _weighted_mean(parts: list[tuple[float, float]]) -> float:
    sw = sum(w for _, w in parts if w > 0)
    if sw <= 1e-9:
        return 0.0
    return float(sum(v * w for v, w in parts) / sw)


def _near_field_support(low_ratio: float | None, hf_ratio: float | None, level_over_floor: float | None) -> tuple[float, dict[str, Any]]:
    """近讲声学支持 0–100（越高越像正对近讲；不是实测距离/型号）。"""
    if low_ratio is None and level_over_floor is None:
        return 50.0, {"available": False}
    # 低/高频比：80–1200 Hz 相对 3–8 kHz 能量，近讲心形高频滚降+低频提升时更高
    if low_ratio is not None:
        hf = hf_ratio if hf_ratio is not None and hf_ratio > 0 else 0.01
        ratio_db = 10.0 * float(np.log10((max(low_ratio, 0.0) + 0.01) / (hf + 0.005)))
        # 80–1200 Hz 相对 3–8 kHz 的常态语音本就有低频余量；按 -2 dB 至 +12 dB 映射支持度
        s_ratio = float(np.clip((ratio_db + 2.0) / 14.0, 0.0, 1.0))
    else:
        ratio_db = None
        s_ratio = 0.0
    if level_over_floor is not None:
        s_floor = float(np.clip((level_over_floor - 10.0) / 16.0, 0.0, 1.0))
    else:
        s_floor = 0.0
    if low_ratio is None:
        support = 100.0 * s_floor
    elif level_over_floor is None:
        support = 100.0 * s_ratio
    else:
        # 低/高频比是近讲音色的主证据；底噪余量只作倍率修正，不能把“没有近讲低频”的高响度信号抬成近讲
        support = 100.0 * s_ratio * (0.65 + 0.35 * s_floor)
    return float(np.clip(support, 0.0, 100.0)), {
        "available": True,
        "low_hf_ratio_db": round(ratio_db, 2) if ratio_db is not None else None,
        "level_over_floor_db": round(level_over_floor, 2) if level_over_floor is not None else None,
        "score": round(float(support), 1),
        "note": "近讲声学代理：低/高频能量比 + 人声高于底噪余量，非型号/距离测量",
    }


def analyze_mic_posture(
    rows: list[dict[str, Any]],
    t_grid: np.ndarray,
    fps: float,
    gap: np.ndarray,
    iaper: np.ndarray,
    jawopen: np.ndarray,
    A: dict[str, Any],
    *,
    audio_source: str = "vocals",
    duration_s: float = 60.0,
    elapsed: float = 0.0,
) -> dict[str, Any]:
    """在 15 fps 声画网格上评估「像手持近讲遮挡」与「近讲声学支持」是否一致。"""
    t0 = time.time()
    try:
        t_g = _clean(t_grid)
        n_f = len(t_g)
        if n_f < int(2.0 * max(5.0, float(fps))):
            return mic_posture_unavailable("视频过短，无法分析麦克风持握—近讲声学一致性。", time.time() - t0)
        gapv = _clean(gap, n_f)
        iav = _clean(iaper, n_f)
        t_audio = _clean(A.get("t"))
        db = _clean(A.get("db"), len(t_audio))
        voiced = _clean(A.get("voiced"), len(t_audio)).astype(bool)
        lowr = _clean(A.get("low_ratio"), len(t_audio))
        hfr = _clean(A.get("hf_ratio"), len(t_audio))
        if len(t_audio) < 10 or not np.isfinite(db[voiced & np.isfinite(db)]).any():
            return mic_posture_unavailable("音频特征不足，无法评估近讲声学代理。", time.time() - t0)
        noise_floor = float(A.get("noise_floor_db") if A.get("noise_floor_db") is not None else -60.0)
        T = MIC_POSTURE_THRESHOLDS

        # 音频网格插值到 15 fps 网格（仅用于对齐/分窗统计）
        def _interp_a(x: np.ndarray) -> np.ndarray:
            ok = np.isfinite(x)
            if ok.sum() < 2:
                return np.full(n_f, np.nan)
            return np.interp(t_g, t_audio[ok], x[ok], left=np.nan, right=np.nan)
        db_g = _interp_a(db)
        voiced_g = np.interp(t_g, t_audio, voiced.astype(float), left=0, right=0) >= 0.5
        low_g = _interp_a(lowr)
        hf_g = _interp_a(hfr)
        active = voiced_g & np.isfinite(db_g) & (db_g >= noise_floor + float(T["active_above_noise_db"])) & (db_g >= float(T["active_floor_db"]))
        n_active = int(active.sum())
        if n_active < int(float(T["min_active_s"]) * fps):
            return mic_posture_unavailable("有效演唱帧不足，无法评估近讲声学一致性。", time.time() - t0)

        # 画面遮挡代理：优先用 rows 的 ok=0（15 fps 抽帧），并与 t_grid 对齐；再叠加嘴部几何缺失
        row_t = np.asarray([float(r.get("t", 0.0)) for r in rows], dtype=float) if rows else np.array([])
        row_ok = np.asarray([float(r.get("ok", 0) or 0) for r in rows], dtype=float) if rows else np.array([])
        if len(row_t) >= 2 and len(row_t) == len(row_ok):
            ok_g = np.interp(t_g, row_t, (row_ok > 0.5).astype(float), left=0.0, right=0.0)
        else:
            ok_g = np.ones(n_f)
        geom_missing = (~np.isfinite(gapv)) | (~np.isfinite(iav))
        # 口周几何缺失在“人脸检出”的帧上也可能是手/麦遮挡或关键点抖动
        hold_g = (ok_g < 0.5) | geom_missing
        hold_ratio = float(np.mean(hold_g[active]))
        # 缺失帧多到完全无法定位口型时仍可用于持握遮挡，但需要人脸曾正常检出至少 35%
        face_coverage = float(np.mean(ok_g >= 0.5))
        if face_coverage < 0.35:
            return {
                **mic_posture_unavailable(
                    f"可见人脸帧覆盖不足（{face_coverage * 100:.0f}% < 35%）：无法区别人脸离开镜头/远景与手持遮挡，本旁证不适用。",
                    time.time() - t0,
                ),
                "metrics": {
                    "hold_proxy_ratio": round(hold_ratio, 3),
                    "face_coverage": round(face_coverage, 3),
                    "manual_cues": list(MANUAL_MIC_CUES),
                },
            }
        if n_active < int(float(T["min_duration_s"]) * fps * 0.5) and hold_ratio < float(T["hold_proxy_on"]):
            return mic_posture_unavailable("有效唱段太短且无遮挡线索，不适用。", time.time() - t0)
        if hold_ratio < float(T["hold_proxy_on"]):
            # 没有“像手持/遮挡近讲”的画面线索：不把音频近讲特征当成持握姿态证据
            return {
                **mic_posture_unavailable(
                    f"持续演唱帧中手持/遮挡代理仅 {hold_ratio * 100:.1f}%（<{T['hold_proxy_on'] * 100:.0f}%）：看不出像手持麦贴嘴遮挡下脸，"
                    "本旁证不适用；耳麦/领夹麦/远放不遮挡口周的演唱请以人工听审核对。",
                    time.time() - t0,
                ),
                "metrics": {
                    "hold_proxy_ratio": round(hold_ratio, 3),
                    "face_coverage": round(face_coverage, 3),
                    "manual_cues": list(MANUAL_MIC_CUES),
                },
            }

        # 整段近讲声学支持
        low_med = _safe_med(low_g, active)
        hf_med = _safe_med(hf_g, active)
        db_med = _safe_med(db_g, active)
        level_over_floor = (db_med - noise_floor) if db_med is not None else None
        support, support_detail = _near_field_support(low_med, hf_med, level_over_floor)
        # 遮挡程度 0–100（42% 以上接近满）
        occ_score = float(np.clip((hold_ratio - float(T["hold_proxy_on"])) / max(1e-6, float(T["hold_proxy_strong"]) - float(T["hold_proxy_on"])), 0.0, 1.0) * 100.0)
        occ_strength = occ_score / 100.0
        near_mismatch = float(np.clip(100.0 - support, 0.0, 100.0))
        # 综合失配指数：遮挡越强，近讲声学不足的权重越充分；近讲支持充足时不会因遮挡本身被抬高
        score_raw = 50.0 + (near_mismatch - 50.0) * (0.55 + 0.45 * occ_strength)
        # 音频来源为混音时降权（伴奏低频/压缩污染近讲代理）
        conf = 0.86 if str(audio_source).lower().startswith("vocal") else 0.66
        score = 50.0 + (score_raw - 50.0) * conf

        # 分窗事件：1s 窗 / 0.5s 步进，局部遮挡 + 局部近讲不足
        win = max(2, int(round(float(T["mismatch_win_s"]) * fps)))
        hop = max(1, int(round(float(T["mismatch_win_hop_s"]) * fps)))
        mismatch_events: list[dict[str, Any]] = []
        matched_events: list[dict[str, Any]] = []
        win_rows: list[dict[str, Any]] = []
        for s in range(0, max(1, n_f - win + 1), hop):
            e = min(n_f, s + win)
            m = active[s:e]
            if int(m.sum()) < max(3, int(0.25 * (e - s))):
                continue
            hr = float(np.mean(hold_g[s:e][m]))
            lo = _safe_med(low_g[s:e], m)
            hf = _safe_med(hf_g[s:e], m)
            dbm = _safe_med(db_g[s:e], m)
            lvl = (dbm - noise_floor) if dbm is not None else None
            sup_w, _sd = _near_field_support(lo, hf, lvl)
            ts, te = float(t_g[s]), float(t_g[e - 1])
            win_rows.append({"start": ts, "end": te, "hold": round(hr, 3), "support": round(sup_w, 1)})
            if hr >= float(T["event_min_win_hold"]) and sup_w <= float(T["event_min_support"]):
                mismatch_events.append({
                    "type": "mic_posture_mismatch",
                    "start": round(ts, 2),
                    "end": round(te, 2),
                    "time_range": [round(ts, 2), round(te, 2)],
                    "hold_proxy_ratio": round(hr, 3),
                    "near_field_support": round(sup_w, 1),
                    "detail": (
                        f"{ts:.1f}–{te:.1f}s 持续演唱中下部口周/下颌遮挡代理 {hr * 100:.0f}%（像手持麦贴嘴），"
                        f"同期近讲声学支持仅 {sup_w:.0f}/100（低频近讲提升/人声余量不足），"
                        "提示可能手持/反用麦克风或麦头未正对振膜，声音不靠前不贴耳；需回放切片核对。"
                    ),
                })
            elif hr >= float(T["event_min_win_hold"]) and sup_w >= float(T["matched_support"]):
                matched_events.append({
                    "type": "mic_posture_matched",
                    "start": round(ts, 2),
                    "end": round(te, 2),
                    "time_range": [round(ts, 2), round(te, 2)],
                    "hold_proxy_ratio": round(hr, 3),
                    "near_field_support": round(sup_w, 1),
                    "detail": (
                        f"{ts:.1f}–{te:.1f}s 画面有手持/遮挡代理（{hr * 100:.0f}%），同期近讲声学支持 {sup_w:.0f}/100，"
                        "声画在近讲方向一致；仅作同向线索，不证明不是 AI。"
                    ),
                })

        def _merge(evs: list[dict[str, Any]]) -> list[dict[str, Any]]:
            if not evs:
                return []
            evs = sorted(evs, key=lambda x: x["start"])
            out: list[dict[str, Any]] = []
            cur = dict(evs[0])
            for ev in evs[1:]:
                if ev["start"] <= cur["end"] + float(T["event_merge_gap_s"]):
                    cur["end"] = max(cur["end"], ev["end"])
                    cur["time_range"] = [cur["start"], cur["end"]]
                else:
                    out.append(cur)
                    cur = dict(ev)
            out.append(cur)
            return [x for x in out if (x["end"] - x["start"]) >= float(T["event_min_s"])]

        mismatch_events = _merge(mismatch_events)
        matched_events = _merge(matched_events)
        mm_s = round(sum(max(0.0, e["end"] - e["start"]) for e in mismatch_events), 2)

        # 门槛：需累计失配 ≥0.8s 或 强指数 + 遮挡≥18% 才判弱/强
        if score >= float(T["strong_score"]) and (mm_s >= float(T["event_min_s"]) or hold_ratio >= float(T["hold_proxy_strong"])):
            verdict, label, tone = "suspicious", "疑似持握/近讲不一致（旁证）", "ai"
        elif score >= float(T["weak_score"]) and (mm_s >= 0.5 or hold_ratio >= float(T["hold_proxy_on"])):
            verdict, label, tone = "weak", "持握—近讲弱疑点（旁证）", "warn"
        elif support >= 58.0 and hold_ratio >= float(T["hold_proxy_on"]):
            verdict, label, tone = "natural", "持握—近讲一致（旁证）", "real"
        else:
            verdict, label, tone = "normal", "未见明显持握—近讲矛盾", "neutral"
            if verdict == "normal":
                score = min(score, 54.0)

        components = [
            {
                "key": "near_field_acoustics",
                "label": "近讲声学支持（负向=近讲不足）",
                "score": round(100.0 - support, 1),
                "weight": 0.65,
                "detail": f"低/高频比 {support_detail.get('low_hf_ratio_db')} dB · 高于底噪 {support_detail.get('level_over_floor_db')} dB",
            },
            {
                "key": "visual_hold_proxy",
                "label": "画面持握/遮挡代理",
                "score": round(occ_score, 1),
                "weight": 0.35,
                "detail": f"持续演唱帧遮挡/口周缺失 {hold_ratio * 100:.1f}% · 人脸覆盖 {face_coverage * 100:.0f}%",
            },
        ]
        metrics = {
            "hold_proxy_ratio": round(hold_ratio, 3),
            "face_coverage": round(face_coverage, 3),
            "near_field_support": round(support, 1),
            "near_field_mismatch": round(near_mismatch, 1),
            "occlusion_score": round(occ_score, 1),
            "low_ratio_median": low_med,
            "hf_ratio_median": hf_med,
            "level_over_floor_db": support_detail.get("level_over_floor_db"),
            "low_hf_ratio_db": support_detail.get("low_hf_ratio_db"),
            "mismatch_seconds": mm_s,
            "mismatch_event_count": len(mismatch_events),
            "matched_event_count": len(matched_events),
            "audio_source": audio_source,
            "analysis_seconds": round(float(duration_s), 1),
            "manual_cues": list(MANUAL_MIC_CUES),
        }
        cards = [
            {"label": "持握/遮挡代理", "value": f"{hold_ratio * 100:.0f}% · 人脸覆盖 {face_coverage * 100:.0f}%",
             "hint": "持续演唱帧中脸部/口周几何缺失比例；手持麦遮挡下脸时常见，但侧脸、低头、手挡脸也会触发"},
            {"label": "近讲声学支持", "value": f"{support:.0f}/100（支持越高低频近讲越足）",
             "hint": f"低/高频比 {support_detail.get('low_hf_ratio_db')} dB、高于底噪 {support_detail.get('level_over_floor_db')} dB；不是麦克风型号识别"},
            {"label": "持握—近讲旁证", "value": f"指数 {score:.0f}/100 · {label}",
             "hint": "只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率；请回放切片并对照人工麦克风使用清单"},
        ]
        for_ai: list[dict[str, Any]] = []
        for_real: list[dict[str, Any]] = []
        if verdict in ("suspicious", "weak") and mismatch_events:
            for ev in mismatch_events[:6]:
                for_ai.append({
                    "key": "mic_posture_mismatch",
                    "title": "画面像手持近讲遮挡，但同期近讲声学不足",
                    "detail": ev["detail"],
                    "strength": round(float(np.clip(0.35 + 0.45 * (score - 50.0) / 45.0, 0.3, 0.85)), 3),
                    "time_ranges": [ev["time_range"]],
                })
        elif verdict in ("suspicious", "weak"):
            for_ai.append({
                "key": "mic_posture_mismatch",
                "title": "持握遮挡—近讲声学整体不一致",
                "detail": (
                    f"持续演唱帧遮挡代理 {hold_ratio * 100:.0f}%、近讲声学支持仅 {support:.0f}/100（指数 {score:.0f}）。"
                    "可能手持/反用麦克风或麦头未正对振膜；也可能是远距离外放或混音/压缩改变了低频与余量，需人工听审与切片核对。"
                ),
                "strength": round(float(np.clip(0.35 + 0.45 * (score - 50.0) / 45.0, 0.3, 0.85)), 3),
                "time_ranges": [e["time_range"] for e in mismatch_events[:4]] or [],
            })
        if verdict == "natural" and matched_events:
            ev = matched_events[0]
            for_real.append({
                "key": "mic_posture_consistent",
                "title": "手持/遮挡体态与近讲声学方向一致",
                "detail": ev["detail"],
                "strength": 0.35,
                "time_ranges": [ev["time_range"]],
            })

        summary = (
            f"持续演唱帧遮挡代理 {hold_ratio * 100:.1f}%、人脸覆盖 {face_coverage * 100:.0f}%；"
            f"近讲声学支持 {support:.0f}/100，" + (f"近讲不足分窗 {mm_s:.1f} s / {len(mismatch_events)} 段；" if mismatch_events else "未见成段近讲不足；")
            + f"综合旁证指数 {score:.0f}/100（{label}）。只作旁证，不改 AV 五分量、声画置信度与综合 AI 概率；"
            "不识别麦克风型号，任何疑点都要回放对应视频切片并对照人工持握/指向清单。"
        )
        return {
            "version": MIC_POSTURE_VERSION,
            "available": True,
            "applicable": True,
            "verdict": verdict,
            "label": label,
            "tone": tone,
            "headline": "麦克风类型—持握姿态—近讲声学一致性",
            "summary": summary,
            "score": round(float(score), 1),
            "score_raw": round(float(score_raw), 1),
            "confidence": round(conf, 3),
            "components": components,
            "events": mismatch_events[:40] + matched_events[:20],
            "mismatch_events": mismatch_events[:40],
            "matched_events": matched_events[:20],
            "metrics": metrics,
            "metrics_cards": cards,
            "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": list(_DEFAULT_CAVEATS)},
            "elapsed_seconds": round(time.time() - t0 + float(elapsed), 2),
        }
    except Exception as e:  # noqa: BLE001
        log.exception("mic_posture analysis failed")
        return mic_posture_unavailable(f"麦克风持握—近讲声学分析异常：{type(e).__name__}: {e}", time.time() - t0 + float(elapsed))