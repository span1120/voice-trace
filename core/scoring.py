"""融合评分、时间轴分析、六维证据整合与「为什么」解释生成。"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .config import (
    FUSION_WEIGHTS,
    MODEL_CARDS,
    MUSIC_GEN,
    SINGING_CONSENSUS,
    SINGLE_VIEW_CONSENSUS,
    SONG_CONSENSUS_FLOOR,
)
from .models import calibrate_p_fake, sigmoid
from .tactical_flaw import TACTICAL_FLAW_BOUNDARY, annotate_tactical_flaw_result, mark_tactical_prone

EPS = 1e-4


def logit(p: float) -> float:
    p = float(np.clip(p, EPS, 1 - EPS))
    return math.log(p / (1 - p))


def _fmt_time(t: float) -> str:
    t = max(0.0, float(t))
    m = int(t // 60)
    s = t - m * 60
    return f"{m}:{s:04.1f}" if m else f"{s:.1f}s"


def _level_from_score(score: float) -> str:
    if score >= 55:
        return "ai"
    if score <= 38:
        return "real"
    return "neutral"


def merge_windows(model_outputs: dict[str, dict[str, Any]], starts: list[int], duration: float,
                  content_type: str, weights: dict[str, float]) -> dict[str, Any]:
    """按模型窗口概率做对数几率加权融合，返回文件级概率与逐窗口时间轴。"""
    n = len(starts)
    active = [k for k in weights if k in model_outputs and model_outputs[k].get("window_p") is not None]
    wsum = sum(weights[k] for k in active) or 1.0
    w = {k: weights[k] / wsum for k in active}
    fused_logits = np.zeros(n, dtype=np.float64)
    per_model = {}
    for k in active:
        wp = np.clip(np.asarray(model_outputs[k]["window_p"], dtype=np.float32), EPS, 1 - EPS)
        lm = np.log(wp / (1 - wp))
        # 个别模型窗口数若与 starts 不同（理论上不会），截断/补齐
        if len(lm) < n:
            lm = np.pad(lm, (0, n - len(lm)), mode="edge")
        lm = lm[:n]
        fused_logits += w[k] * lm
        per_model[k] = wp[:n]
    fused_p = 1.0 / (1.0 + np.exp(-np.clip(fused_logits, -30, 30)))
    p_ai = float(1.0 / (1.0 + math.exp(-float(np.clip(np.mean(fused_logits), -30, 30)))))
    timeline = []
    for i, s in enumerate(starts):
        start = s / 16000.0
        end = min(duration, (s + 64600) / 16000.0) if duration >= 64600 / 16000.0 else duration
        item = {
            "index": i,
            "start": round(start, 2),
            "end": round(end, 2),
            "p_ai": round(float(fused_p[i]) * 100, 2),
            "fused_logit": round(float(np.clip(fused_logits[i], -30, 30)), 3),
            "models": {k: round(float(per_model[k][i]) * 100, 2) for k in active},
        }
        timeline.append(item)
    win_p = fused_p
    # 局部伪造分析
    pct = win_p * 100.0
    susp_mask = pct >= 78.0
    real_mask = pct <= 30.0
    susp_frac = float(np.mean(susp_mask))
    partial = False
    partial_segments = []
    # 局部高疑区间只对「整体已有 AI 倾向」的文件成立；整体落入真实/中性区时，
    # 窗口随旋律、颤音、混响和分离质量产生的正常波动不能反过来当作局部合成证据。
    if (duration >= 8.0 and n >= 2 and p_ai >= 0.55 and float(np.max(pct)) >= 85.0
            and float(np.min(pct)) <= 28.0 and 0.08 <= susp_frac <= 0.92):
        partial = True
        groups: list[list[int]] = []
        for i in np.where(susp_mask)[0]:
            if groups and i == groups[-1][-1] + 1:
                groups[-1].append(int(i))
            else:
                groups.append([int(i)])
        for g in groups:
            seg_start = starts[g[0]] / 16000.0
            seg_end = min(duration, (starts[g[-1]] + 64600) / 16000.0)
            if seg_end - seg_start >= 1.8:
                partial_segments.append({"start": round(seg_start, 2), "end": round(seg_end, 2),
                                         "windows": len(g), "max_p": round(float(np.max(pct[g])), 1)})
        if not partial_segments:
            partial = False
    for i, item in enumerate(timeline):
        item["flag"] = "suspicious" if pct[i] >= 78 else ("low" if pct[i] <= 30 else "mixed")
    peak_idx = int(np.argmax(pct))
    low_idx = int(np.argmin(pct))
    high_idx = int(np.argmax(pct))
    return {
        "p_ai": p_ai,
        "weights": w,
        "timeline": timeline,
        "fused_window_p": [float(x) for x in win_p],
        "partial": partial,
        "partial_segments": partial_segments,
        "peak_time": round(starts[peak_idx] / 16000.0, 2),
        "peak_p": round(float(pct[peak_idx]), 1),
        "low_time": round(starts[low_idx] / 16000.0, 2),
        "low_p": round(float(pct[low_idx]), 1),
        "high_time": round(starts[high_idx] / 16000.0, 2),
        "suspicious_frac": round(susp_frac, 3),
        "real_frac": round(float(np.mean(real_mask)), 3),
        "window_std": round(float(np.std(pct)), 2),
        "model_spread": round(float(max(np.max(wp) - np.min(wp) for wp in per_model.values())) if per_model else 0.0, 3),
    }


def compute_verdict(p_ai: float, confidence: float, content_type: str, conflict: bool, spread_pct: float = 0.0) -> dict[str, Any]:
    pct = p_ai * 100.0
    if content_type == "music":
        return {
            "key": "no_voice",
            "label": "未检测到有效人声",
            "short": "非人声内容",
            "tone": "neutral",
            "headline": "这段音频更像纯音乐或环境声，语音伪造模型不适用",
            "recommendation": "请上传包含清晰说话或演唱的片段；纯音乐/器乐内容请使用专门的 AI 音乐检测工具。",
        }
    if spread_pct <= 30:
        agree_note = "模型判断一致"
    elif spread_pct <= 50:
        agree_note = f"模型置信强度不同（相差 {spread_pct:.0f} 个百分点）"
    else:
        agree_note = f"模型结论存在分歧（相差 {spread_pct:.0f} 个百分点）"
    if pct >= 85:
        base = {"key": "ai_high", "label": "高度疑似 AI 合成", "short": "高度疑似 AI", "tone": "ai",
                "headline": f"综合 AI 概率 {pct:.0f}% · {agree_note}",
                "recommendation": "建议不要将其作为真实原声采信；可结合原始拍摄文件、C2PA 凭证与人工听审复核。"}
    elif pct >= 65:
        base = {"key": "ai_suspected", "label": "疑似 AI 合成", "short": "疑似 AI", "tone": "ai_soft",
                "headline": f"综合 AI 概率 {pct:.0f}% · 存在明显合成倾向；{agree_note}",
                "recommendation": "建议要求提供未剪辑原始文件，并重点复核下方高亮时间段与局限说明。"}
    elif pct > 35:
        base = {"key": "inconclusive", "label": "证据混杂 · 难以判定", "short": "难以判定", "tone": "neutral",
                "headline": f"AI 概率 {pct:.0f}% · 模型或声学线索互相矛盾",
                "recommendation": "不要仅凭本次结果下结论；请补充更长、更清晰或无损的原始音频，必要时做人工听审。"}
    elif pct > 15:
        base = {"key": "real_likely", "label": "倾向真实录音", "short": "倾向真实", "tone": "real_soft",
                "headline": f"综合 AI 概率仅 {pct:.0f}% · 多数证据指向真人",
                "recommendation": "仍建议保留原始文件；高保真克隆或带噪录音可能逃逸检测。"}
    else:
        base = {"key": "real_high", "label": "高度倾向真实录音", "short": "倾向真实", "tone": "real",
                "headline": f"综合 AI 概率仅 {pct:.1f}% · 未发现实质性合成证据",
                "recommendation": "结果支持真实录音，但统计检测无法给出 100% 保证；请结合来源与原始文件链判断。"}
    if conflict and base["key"] in ("ai_high", "real_high"):
        base["label"] = ("疑似 AI 合成" if base["key"] == "ai_high" else "倾向真实录音") + "（模型存在分歧）"
        base["key"] = "ai_suspected" if base["key"] == "ai_high" else "real_likely"
        base["tone"] = "ai_soft" if base["key"] == "ai_suspected" else "real_soft"
    return base


def build_speaker_dimension(speaker: dict[str, Any] | None, content_type: str) -> dict[str, Any]:
    base = {
        "id": "speaker_consistency",
        "name": "说话人一致性",
        "icon": "speaker",
    }
    if not speaker or not speaker.get("applicable"):
        return {
            **base, "applicable": False, "ai_score": None, "level": "na",
            "headline": "有效片段不足，无法比较说话人音色",
            "summary": "可用的人声片段少于 2 个（或说话人嵌入模型不可用），无法检查跨片段的音色一致性与突变。",
            "metrics": speaker.get("metrics", []) if speaker else [],
            "rationale": "同一说话人在整段录音中的音色应保持高相似；拼接不同说话人、局部替换或克隆身份漂移会在 WavLM 说话人向量上表现为低余弦相似度。",
            "caveats": "多说话人节目、对白、合唱本来就会产生音色变化；一致也不代表真人（AI 克隆音色同样可以稳定）。",
        }
    mean_sim = speaker["mean_sim"]
    p10 = speaker["p10_sim"]
    adj_med = speaker["adjacent_median"]
    changes = speaker.get("changes", [])
    n_changes = len(changes)
    metrics = [
        {"label": "片段—全局中心相似度", "value": f"{mean_sim:.3f}", "hint": "每个 2 秒片段的 WavLM X-Vector 与全局平均向量的余弦相似度均值"},
        {"label": "低分位相似度 (P10)", "value": f"{p10:.3f}", "hint": "最不一致的 10% 片段；越低表示音色漂移/换人"},
        {"label": "相邻片段相似度中位数", "value": f"{adj_med:.3f}", "hint": "相邻 2 秒片段嵌入的余弦相似度"},
        {"label": "分析片段数", "value": f"{speaker['n_segments']} 段", "hint": f"每段 {speaker['seg_len']:.1f} s，最多抽取 48 段"},
        {"label": "疑似音色切换点", "value": f"{n_changes} 处", "hint": "相邻片段相似度显著低于整体水平且低于 0.62 的位置"},
    ]
    consistent = (p10 >= 0.70 and n_changes == 0 and adj_med >= 0.72)
    # 音色一致在真人录音与单音色 AI 克隆中都会出现，只作为中性观察，不计入正反向证据
    if consistent:
        score, level = 42.0, "neutral"
        headline = "全片音色一致，未见说话人切换（中性观察）"
        summary = (
            f"片段与全局中心的说话人向量相似度均值 {mean_sim:.3f}、P10 为 {p10:.3f}，相邻片段中位相似度 {adj_med:.3f}，"
            "未发现明显的音色突变。这弱反证了「把不同人的片段硬拼在一起」或克隆音色明显漂移，但 AI 克隆本身就追求音色稳定，不能据此证明真人。"
        )
        if content_type == "song":
            summary += " 歌曲伴奏、和声与混响会降低嵌入相似度，当前为分离人声或低伴奏条件下的估计。"
    else:
        score, level = 54.0, "neutral"
        ev = "、".join(f"{c['time']:.1f}s" for c in changes[:5])
        headline = f"检测到音色波动 / {n_changes} 处疑似切换"
        summary = (
            f"片段—全局中心相似度均值 {mean_sim:.3f}（P10 {p10:.3f}），相邻片段中位相似度 {adj_med:.3f}"
            + (f"，在 {ev} 附近相似度骤降" if ev else "") +
            "。这通常意味着多说话人、对白/合唱、强烈伴奏或局部拼接；若素材本应只有同一位说话人，应重点回放这些切换点。"
            "它本身不能证明 AI，因为多人对话也会产生同样模式。"
        )
    return {
        **base, "applicable": True, "ai_score": score, "level": level,
        "headline": headline, "summary": summary, "metrics": metrics,
        "rationale": (
            "WavLM 在大规模语音上学习到的 X-Vector 表征主要编码说话人音色与声道特征。对 2 秒片段做 L2 归一化后计算余弦相似度："
            "同一说话人连续录音通常 > 0.75–0.9；切换说话人、局部替换或极端声道变化会跌到 0.5 以下。"
            "全局一致还可能来自同一个 TTS 音色，因此它只能作为拼接/身份漂移的旁证。"
        ),
        "caveats": "多说话人内容、对话、合唱、重混响与音高变化会影响相似度；一致的 AI 克隆也会得高分（真实倾向）。",
        "changes": changes,
    }


def build_explanations(
    result: dict[str, Any],
    model_results: list[dict[str, Any]],
    dimensions: list[dict[str, Any]],
    fusion: dict[str, Any],
    quality: dict[str, Any],
    content: dict[str, Any],
    confidence: dict[str, Any],
    dual_view: dict[str, Any] | None = None,
) -> dict[str, Any]:
    p_ai = fusion["p_ai"]
    pct = p_ai * 100.0
    active_models = [m for m in model_results if m.get("available")]
    dims_by_id = {d["id"]: d for d in dimensions}
    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []

    def add(lst, title, detail, strength=0.0, **extra):
        item = {"title": title, "detail": detail, "strength": round(float(strength), 2)}
        for _k, _v in extra.items():
            if _v is not None:
                item[_k] = _v
        if lst is for_real:
            # v1.31：局部破音/小瑕疵/自然抖动等易被 AI 战术模仿，降为观察，不能进入真唱反证摘要
            mark_tactical_prone(item)
        lst.append(item)

    # —— 模型证据 ——
    # 说明：证据按模型自身 50% 判决边界归类，而不是只在 ≥62 / ≤38 时才显示，
    # 否则「略偏 AI（50–62）」与「略偏真实（38–50）」会从两栏同时消失，导致证据链漏项、反证为 0。
    for m in active_models:
        p = m["p_fake_pct"]
        card = m.get("card", {})
        role = card.get("role_label", m.get("name"))
        sm = m.get("score_mean")
        thr = m.get("threshold")
        if thr is not None and sm is not None:
            score_detail = f"{m.get('n_windows', 1)} 个 4.0 s 窗口平均 bona fide 得分 {sm:+.3f}（作者阈值 {thr:+.3f}，越低越像伪造）"
        elif sm is not None:
            score_detail = f"{m.get('n_windows', 1)} 个窗口平均合成 log-odds {sm:+.3f}（>0 偏 AI）"
        else:
            score_detail = f"{m.get('n_windows', 1)} 个窗口平均 AI 概率 {p:.1f}%"
        if p >= 50:
            level = "判为 AI" if p >= 62 else "略偏 AI"
            detail = (
                f"{role}；{score_detail}；单模型 AI 概率 {p:.1f}%（≥50% 判决线），"
                f"逐窗有 {m.get('windows_above_half', 0)}/{m.get('n_windows', 1)} 个窗口过半。推理耗时 {m.get('seconds', 0):.2f} s。"
            )
            add(for_ai, f"{m['name']} {level}（AI 概率 {p:.1f}%）", detail, (p - 50) / 50)
        else:
            level = "略偏真实" if p > 38 else "倾向真实"
            detail = (
                f"{role}；{score_detail}；单模型 AI 概率 {p:.1f}%（<50% 判决线），"
                f"逐窗有 {m.get('windows_above_half', 0)}/{m.get('n_windows', 1)} 个窗口过半，未达到伪造判决条件。"
            )
            add(for_real, f"{m['name']} {level}（AI 概率 {p:.1f}%）", detail, (50 - p) / 50)
    # —— 跨模型同一时间窗一致（逐窗投票，避免“平均值被少数高窗拉高”） ——
    tl_rows = result.get("timeline") or []
    active_keys = [m["key"] for m in active_models]
    if len(active_keys) >= 2 and len(tl_rows) >= 6:
        both_half: list[dict[str, Any]] = []
        for w in tl_rows:
            wm = w.get("models") or {}
            vals = [wm.get(k) for k in active_keys]
            if all(v is not None and float(v) >= 50.0 for v in vals):
                both_half.append(w)
        n_win = len(tl_rows)
        cov = len(both_half) / float(n_win)
        if len(both_half) >= 3 and cov >= 0.50:
            spans: list[list[float]] = []
            for w in both_half:
                s, e = float(w.get("start", 0.0)), float(w.get("end", 0.0))
                if spans and s <= spans[-1][1] + 0.15:
                    spans[-1][1] = max(spans[-1][1], e)
                else:
                    spans.append([s, e])
            span_txt = "、".join(f"{_fmt_time(a)}–{_fmt_time(b)}" for a, b in spans[:4])
            model_names = "、".join(m.get("name", m["key"]) for m in active_models)
            add(for_ai, f"多模型同窗一致：{len(both_half)}/{n_win} 个时间窗全部判 AI（{cov * 100:.0f}%）",
                f"{model_names} 在同一批 4.04 秒滑窗中，有 {len(both_half)}/{n_win} 个窗口同时 ≥50% 判 AI"
                f"（占 {cov * 100:.0f}%），连续/重叠区间约 {span_txt}。这排除了“只有某一个模型或某一个高窗把平均分拉高”的解释："
                "不同骨干在相同时段独立给出同向判断，是逐窗层面的交叉印证。",
                min(0.78, 0.55 + 0.25 * cov),
                time_ranges=[[float(a), float(b)] for a, b in spans[:6]])
    # —— 整曲 AI 音乐生成检测（独立第三视角，仅歌曲） ——
    mg = result.get("music_gen") or {}
    if mg.get("applicable") and mg.get("p_ai") is not None:
        raw_mg_pct = float(mg.get("p_ai")) * 100.0
        mg_level = mg.get("level")
        mg_adj = mg.get("adjustment") or {}
        n_chunks = int(mg.get("n_chunks") or 1)
        chunk_txt = f"整曲 {mg.get('duration_s', 0):.1f} s 按 60 s 窗分析（{n_chunks} 块）" if n_chunks > 1 else f"整曲 {mg.get('duration_s', 0):.1f} s 补零到 60 s 单块分析"
        mg_card = MODEL_CARDS.get("ast_music", {})
        mg_detail = (
            f"整曲混音经 {mg_card.get('name', 'AST-Music-60s')} 判为 AI 生成音乐的概率 {raw_mg_pct:.1f}%（{chunk_txt}，中位数聚合）；"
            f"它读取的是未分离的整曲频谱图，与 AASIST4/Spectra/SOFIA 的 4 秒人声窗口是相互独立的模型与输入。"
            f"第三方 ArtifactBench 2026-09 成绩：F1 0.840、AI 召回 83.1%、真实音乐误报 28.9%，因此只按 {float(mg_adj.get('weight', 0.10)) * 100:.0f}% logit 权重、"
            f"±{float(mg_adj.get('logit_cap', 0.40)):.2f} 上限参与保守校准（本次 logit 调整 {float(mg_adj.get('logit_delta', 0.0)):+.3f}，"
            f"音频分 {float(mg_adj.get('p_before_pct', 0.0)):.1f}% → {float(mg_adj.get('p_after_pct', 0.0)):.1f}%）。"
            "该模型只说明整曲是否带 AI 音乐生成指纹，不能单独证明人声一定是 AI；若它与强人声证据冲突，提示可能是 AI 翻唱/换声叠在人类伴奏上。"
        )
        if mg_level == "ai":
            add(for_ai, f"整曲 AI 音乐生成检测：{raw_mg_pct:.1f}%（{mg.get('status_label', '')}）", mg_detail, 0.85)
        elif mg_level == "real":
            add(for_real, f"整曲 AI 音乐生成检测未提示 AI：{raw_mg_pct:.1f}%（{mg.get('status_label', '')}）", mg_detail, 0.52)
    # —— v1.9 跨源强一致校准（仅当旧融合被保守折中/低权重稀释时展示） ——
    cc = result.get("consensus_calibration") or {}
    if cc.get("matched"):
        ck = cc.get("checks") or {}
        cc_applied = bool(cc.get("applied"))
        cc_title = (
            f"跨源强一致校准：融合分 {float(cc.get('before_pct', 0.0)):.1f}% 低于多源证据下限 {float(cc.get('floor_pct', 0.0)):.0f}%（{cc.get('level_label', '')}）"
            if cc_applied else
            f"跨源强一致证据成立：当前分 {float(cc.get('before_pct', 0.0)):.1f}% 已不低于证据下限 {float(cc.get('floor_pct', 0.0)):.0f}%"
        )
        cc_detail = (
            f"条件核对：AASIST4 分离人声 {ck.get('aasist_vocals_pct')}%（{ck.get('aasist_cov_pct')}% 窗口过半）、"
            f"Spectra 分离人声 {ck.get('spectra_vocals_pct')}%（{ck.get('spectra_cov_pct')}% 窗口过半）、"
            f"SOFIA 分离人声 {ck.get('sofia_vocals_pct')}%、整曲 AST-Music {ck.get('ast_music_pct')}%（四者相互独立）。"
            "旧版歌曲融合把权重 33% 给了在歌声上域偏移明显的 Spectra（人声 EER 7.7%，部分样本低至 10%–20%）、"
            "15% 给了接近随机的 SOFIA 单分支（公开 F1 56.5），双视角冲突时又以 65% 压向被伴奏掩蔽的原始混音，"
            "整曲 AI 模型只占 0.10 权重与 ±0.40 logit 上限；当多个独立来源同时高置信指向 AI 时，综合分会被系统性稀释。"
            f"本次原融合分 {float(cc.get('before_pct', 0.0)):.2f}% → 证据下限 {float(cc.get('floor_pct', 0.0)):.0f}%（不重复加 logit，只保证强一致证据不被低权重拖回中间档）。"
            + ("触发后已写入最终分。" if cc_applied else "当前分已高于下限，未调整。")
        )
        if cc_applied:
            add(for_ai, cc_title, cc_detail, 0.90)
        elif float(cc.get("floor_pct") or 0.0) >= 74.0:
            add(for_ai, cc_title, cc_detail, 0.70)
    # —— 时间轴/局部伪造 ——
    if fusion.get("partial"):
        segs = fusion.get("partial_segments") or []
        seg_txt = "、".join(f"{_fmt_time(s['start'])}–{_fmt_time(s['end'])}（{s['windows']} 窗，峰值 {s['max_p']:.0f}%）" for s in segs[:4])
        add(for_ai, "时间轴呈局部高度可疑，而非全片均匀",
            f"可疑区间：{seg_txt}；全片最低窗口仅 {fusion['low_p']:.1f}%（{_fmt_time(fusion['low_time'])}）。"
            "同一文件内出现「极高—极低」的窗口断层，符合局部替换/拼接或分段生成，建议逐段回放。",
            0.95, time_ranges=[[float(s["start"]), float(s["end"])] for s in segs[:6]])
        low_p = float(fusion.get("low_p", 50.0))
        if low_p <= 38.0:
            add(for_real, f"时间轴存在明显低分区：最低窗口仅 {low_p:.1f}%（{_fmt_time(fusion['low_time'])}）",
                f"全片窗口峰值 {fusion['peak_p']:.1f}%（{_fmt_time(fusion['peak_time'])}）而最低仅 {low_p:.1f}%（{_fmt_time(fusion['low_time'])}），"
                f"标准差 {fusion['window_std']:.1f} 个百分点。说明并非全片都呈现 AI 指纹：低分区可能是谈话/纯伴奏/静音、未触发模型指纹的片段，"
                "也可能是清唱但同样可能来自能输出干声或去除伴奏的 AI；这些片段会拉低整段音频的平均 AI 概率，需逐段回放确认。",
                0.45)
    elif fusion["window_std"] >= 22 and p_ai >= 0.65:
        add(for_ai, "伪造分数在多个时间段反复升高",
            f"窗口 AI 概率标准差 {fusion['window_std']:.1f} 个百分点，峰值 {fusion['peak_p']:.1f}% 出现在 {_fmt_time(fusion['peak_time'])}，并非单点偶然波动。",
            0.7)
    # —— 歌曲双视角交叉取证（原始混音 + 分离人声） ——
    if dual_view and dual_view.get("applicable"):
        vv = dual_view.get("views", {})
        v_mix = vv.get("mix", {}) or {}
        v_voc = vv.get("vocals", {}) or {}
        parts = []
        for k, m in (v_mix.get("models") or {}).items():
            mv = (v_voc.get("models") or {}).get(k, {})
            nm = MODEL_CARDS.get(k, {}).get("name", k)
            parts.append(f"{nm} 混音 {m.get('p_fake_pct')}% / 人声 {mv.get('p_fake_pct')}%")
        dv_mode = dual_view.get("mode") or ("envelope" if dual_view.get("gate_passed") else "legacy")
        mix_f = dual_view.get("views", {}).get("mix", {}).get("fused_p_ai_pct")
        voc_f = dual_view.get("views", {}).get("vocals", {}).get("fused_p_ai_pct")
        if dv_mode == "envelope":
            add(for_ai, f"双视角交叉取证：混音与人声分离轨均呈 AI 倾向（综合 {dual_view.get('envelope_p_ai_pct')}%）",
                f"原始混音视角融合 {mix_f}%，分离人声视角融合 {voc_f}%，均达到 {dual_view.get('gate_threshold_pct')}% 交叉取证门槛。"
                f"逐模型两视角证据：{'；'.join(parts)}。混音保留完整演唱语境，人声轨去除伴奏干扰；对每个模型取较强视角的逐窗 logit 包络后再融合，"
                "可降低单一视角域偏移（伴奏掩蔽或分离伪影）造成的漏判。",
                0.86)
        elif dv_mode == "single-view-consensus":
            vm = v_voc.get("models") or {}
            aas_m = vm.get("aasist4") or {}
            spec_m = vm.get("spectra") or {}
            def _cov_pct(m: dict[str, Any]) -> float:
                n = int(m.get("n_windows") or 0)
                return 100.0 * float(m.get("windows_above_half") or 0) / n if n > 0 else 0.0
            cfg_sv = SINGLE_VIEW_CONSENSUS
            add(for_ai, f"单视角一致：分离人声轨上 AASIST4 与 Spectra 均判为 AI（人声融合 {voc_f}%）",
                f"双视角未同时达到 {dual_view.get('gate_threshold_pct')}% 门槛：原始混音融合 {mix_f}%，分离人声融合 {voc_f}%。"
                f"但人声轨上两个独立骨干达到 {cfg_sv['aasist4_min'] * 100:.0f}%/{cfg_sv['spectra_min'] * 100:.0f}% 阈值"
                f"（逐模型：{'；'.join(parts)}），逐窗覆盖 {_cov_pct(aas_m):.0f}%/{_cov_pct(spec_m):.0f}%"
                f"（要求 ≥{cfg_sv['aasist4_window_min'] * 100:.0f}%/{cfg_sv['spectra_window_min'] * 100:.0f}%），"
                f"且人声融合 ≥{cfg_sv['vocals_fused_min'] * 100:.0f}%、混音 {mix_f}% ≥{cfg_sv['mix_fused_min'] * 100:.0f}%；"
                "混音偏低更可能是真实伴奏稀释了合成人声的伪影，而不是两个骨干同时误判；因此保留人声轨主判，并标注为单视角证据。",
                0.72)
        elif dv_mode == "singing-specialist-consensus":
            vm2 = v_voc.get("models") or {}
            mm2 = v_mix.get("models") or {}
            cfg_sc = SINGING_CONSENSUS

            def _cov_pct_ss(m: dict[str, Any]) -> float:
                n = int(m.get("n_windows") or 0)
                return 100.0 * float(m.get("windows_above_half") or 0) / n if n > 0 else 0.0

            aas_v = float((vm2.get("aasist4") or {}).get("p_fake_pct") or 0.0)
            spec_v = float((vm2.get("spectra") or {}).get("p_fake_pct") or 0.0)
            sof_v = float((vm2.get("sofia") or {}).get("p_fake_pct") or 0.0)
            sof_m = float((mm2.get("sofia") or {}).get("p_fake_pct") or 0.0)
            wv = int(round(float(cfg_sc["score_blend_vocals"]) * 100))
            add(for_ai, f"主模型 + 歌声专项一致：人声轨 AASIST4 {aas_v:.1f}%，SOFIA 人声 {sof_v:.1f}% / 混音 {sof_m:.1f}%",
                f"双视角未同时达到 {dual_view.get('gate_threshold_pct')}% 交叉门槛（原始混音融合 {mix_f}%、分离人声融合 {voc_f}%），"
                f"Spectra 在分离人声轨仅 {spec_v:.1f}%（未达单视角一致所需的 {SINGLE_VIEW_CONSENSUS['spectra_min'] * 100:.0f}%）；"
                f"但主模型 AASIST4 在人声轨达 {aas_v:.1f}%（逐窗 {_cov_pct_ss(vm2.get('aasist4') or {}):.0f}% 窗口过半，要求 ≥{cfg_sc['aasist4_window_min'] * 100:.0f}%），"
                f"歌声专项 SOFIA 在人声轨 {sof_v:.1f}%（逐窗 {_cov_pct_ss(vm2.get('sofia') or {}):.0f}% 过半，要求 ≥{cfg_sc['sofia_window_min'] * 100:.0f}%）"
                f"且未分离的原始混音上也给出 {sof_m:.1f}%（≥{cfg_sc['sofia_mix_min'] * 100:.0f}%），两视角都支持 AI；"
                f"Spectra {spec_v:.1f}% ≥{cfg_sc['spectra_min'] * 100:.0f}% 未反对，原始混音融合 {mix_f}% ≥{cfg_sc['mix_fused_min'] * 100:.0f}% 仍偏 AI。"
                f"因此不按 65/35 把强人声信号稀释掉，而是按 人声 {wv}% / 混音 {100 - wv}% 逐窗 logit 保守 blend，综合 {dual_view.get('consensus_p_ai_pct')}%。",
                0.66)
            mix_models = v_mix.get("models") or {}
            mix_parts = "；".join(
                f"{MODEL_CARDS.get(k, {}).get('name', k)} {m.get('p_fake_pct')}%"
                for k, m in mix_models.items() if m.get("p_fake_pct") is not None
            )
            if float(mix_f or 0.0) < 62.0:
                add(for_real, f"原始混音视角偏弱：混音融合仅 {mix_f}%（分离人声 {voc_f}%）",
                    f"未经 Demucs 的原始混音视角融合 {mix_f}%（{'略高于' if float(mix_f or 0) >= 50 else '低于'} 50% 判决线），逐模型混音：{mix_parts}。"
                    "这说明 AI 痕迹在原始混音里并不明显（可能被真实伴奏/混响/低码率掩蔽），单看混音不足以判 AI；"
                    "反过来也不能排除 Demucs 分离伪影把人声轨分数抬高。本结论依赖分离人声轨，保留这条反证供人工听审复核。",
                    0.42 if float(mix_f or 0) >= 50 else 0.58)
            spec_mix_p = (mm2.get("spectra") or {}).get("p_fake_pct")
            if spec_v < 60.0:
                spec_mix_txt = f"、原始混音 {float(spec_mix_p):.1f}%" if spec_mix_p is not None else ""
                add(for_real, f"Spectra-AASIST3 在歌声上偏保守：人声轨 {spec_v:.1f}%{spec_mix_txt}",
                    f"Spectra 是独立于 AASIST4 的另一套骨干，在分离人声轨只给出 {spec_v:.1f}%（逐窗 {_cov_pct_ss(vm2.get('spectra') or {}):.0f}% 过半）"
                    f"{'，在原始混音上更只有 ' + f'{float(spec_mix_p):.1f}%' if spec_mix_p is not None else ''}，未达到单视角一致所需的 "
                    f"{SINGLE_VIEW_CONSENSUS['spectra_min'] * 100:.0f}%。它没有反对 AI 结论（≥{cfg_sc['spectra_min'] * 100:.0f}%），但也没有形成强支持，"
                    "说明「AI 人声」的判断并非三个模型一致，而是依赖 AASIST4 与 SOFIA；这是本次结论最需要人工复核的薄弱点。",
                    0.30)
        elif dv_mode == "conflict-consensus":
            voc_model_vals = [m.get("p_fake_pct") for m in (v_voc.get("models") or {}).values()
                              if m.get("p_fake_pct") is not None]
            voc_spread = (max(voc_model_vals) - min(voc_model_vals)) if voc_model_vals else 0.0
            detail = (
                f"原始混音视角融合 {mix_f}%，分离人声视角融合 {voc_f}%，两视角未同时达到 {dual_view.get('gate_threshold_pct')}% 交叉取证门槛"
                f"（逐模型：{'；'.join(parts)}；人声轨模型最大相差 {voc_spread:.1f} 个百分点）。"
                "为避免把 Demucs 分离伪影、伴奏残留或语音模型在歌声上的域偏移当成 AI 证据，本次不采用单视角定罪，"
                "按原始混音 65% / 分离人声 35% 的保守权重对逐窗 logit 加权折中；原始混音未经分离，保留了完整演唱语境。"
            )
            if result.get("score", {}).get("p_ai_raw", p_ai) < 0.55:
                add(for_real, f"双视角意见冲突 → 按原始混音为主保守折中（混音 {mix_f}% / 人声 {voc_f}%）", detail, 0.58)
            else:
                add(for_ai, f"双视角意见冲突 → 保守折中后仍偏 AI（混音 {mix_f}% / 人声 {voc_f}%）", detail, 0.35)
                # 最终虽然偏 AI，但原始混音视角本身未呈强 AI，这是真实存在的反向线索，必须如实展示
                mix_models = v_mix.get("models") or {}
                mix_parts = "；".join(
                    f"{MODEL_CARDS.get(k, {}).get('name', k)} {m.get('p_fake_pct')}%"
                    for k, m in mix_models.items() if m.get("p_fake_pct") is not None
                )
                if float(mix_f or 0.0) < 62.0:
                    add(for_real, f"原始混音视角未呈强 AI：混音融合仅 {mix_f}%（分离人声 {voc_f}%）",
                        f"未经 Demucs 的原始混音视角融合 {mix_f}%（{'略高于' if float(mix_f or 0) >= 50 else '低于'} 50% 判决线），逐模型混音：{mix_parts}。"
                        "原始混音没有分离伪影，它偏弱说明 AI 痕迹在混音里不明显（可能被伴奏/混响/编码掩蔽），单看混音不足以判 AI；"
                        "反过来也不能排除 Demucs 分离伪影把分数抬高。本结论按混音 65% / 人声 35% 折中后仍偏 AI，请结合分轨听审复核。",
                        0.42 if float(mix_f or 0) >= 50 else 0.58)
        elif not dual_view.get("gate_passed"):
            # 兼容旧版 dual_view 结构
            add(for_real, f"双视角复核未同时达门槛（混音 {mix_f}% / 人声 {voc_f}%）",
                dual_view.get("note", ""), 0.4)

    # —— 人声生理约束（跨音区音色统一度 / 音高—力量耦合 / 气口；只作 AI 旁证，不写反证、不直接改概率） ——
    ph = result.get("physiology")
    if ph and ph.get("applicable"):
        ph_exp = ph.get("explanations") or {}
        for item in (ph_exp.get("for_ai") or [])[:3]:
            add(for_ai, f"人声生理约束：{item.get('title', '')}", item.get("detail", ""),
                0.60 * float(item.get("strength", 0.3)))
    # —— 声画跨模态一致性（独立辅助维度，先于通用维度循环处理，避免重复） ——
    av = result.get("av_sync")
    if av and av.get("applicable"):
        av_exp = av.get("explanations") or {}
        for item in (av_exp.get("for_ai") or [])[:3]:
            # “音高—表情/口型耦合”是用户重点关心的新线索，证据栏里给更高展示权重（仅排序，不改概率）
            _mul = 0.75 if item.get("key") == "effort_coupling" else 0.55
            add(for_ai, f"声画一致性：{item.get('title', '')}", item.get("detail", ""),
                _mul * float(item.get("strength", 0.3)))
        for item in (av_exp.get("for_real") or [])[:3]:
            add(for_real, f"声画一致性：{item.get('title', '')}", item.get("detail", ""),
                0.55 * float(item.get("strength", 0.3)))
        # 表情微动态（眨眼/上半脸参与/上下半脸协同；仅旁证，不改分）
        ed = av.get("expression_dynamics") or {}
        if ed.get("applicable"):
            ed_exp = ed.get("explanations") or {}
            for item in (ed_exp.get("for_ai") or [])[:2]:
                add(for_ai, f"表情微动态：{item.get('title', '')}", item.get("detail", ""),
                    0.50 * float(item.get("strength", 0.3)))
            for item in (ed_exp.get("for_real") or [])[:1]:
                add(for_real, f"表情微动态：{item.get('title', '')}", item.get("detail", ""),
                    0.45 * float(item.get("strength", 0.3)))
        # 语气—表情匹配（慢变语气强度 vs 上半脸响应、幅度匹配；仅旁证，不改分）
        pe = av.get("prosody_expression") or {}
        if pe.get("applicable"):
            pe_exp = pe.get("explanations") or {}
            for item in (pe_exp.get("for_ai") or [])[:2]:
                add(for_ai, f"语气—表情匹配：{item.get('title', '')}", item.get("detail", ""),
                    0.55 * float(item.get("strength", 0.3)))
            for item in (pe_exp.get("for_real") or [])[:1]:
                add(for_real, f"语气—表情匹配：{item.get('title', '')}", item.get("detail", ""),
                    0.40 * float(item.get("strength", 0.3)))
        # 神态—歌声情绪一致性（静态：持续笑意/紧绷 vs 低沉/明亮；动态：控制张口度后的笑意—歌声同步；仅旁证，不改分）
        ac = av.get("affect_congruence") or {}
        if ac.get("applicable"):
            ac_exp = ac.get("explanations") or {}
            for item in (ac_exp.get("for_ai") or [])[:2]:
                add(for_ai, f"神态—歌声情绪：{item.get('title', '')}", item.get("detail", ""),
                    0.62 * float(item.get("strength", 0.3)))
            for item in (ac_exp.get("for_real") or [])[:1]:
                add(for_real, f"神态—歌声情绪：{item.get('title', '')}", item.get("detail", ""),
                    0.40 * float(item.get("strength", 0.3)))
        # 口腔状态—发声开口一致性（洪亮/高亮/高音时内口腔应打开；仅旁证，不改分）
        oral = av.get("oral_state") or {}
        if oral.get("applicable"):
            oral_exp = oral.get("explanations") or {}
            for item in (oral_exp.get("for_ai") or [])[:2]:
                add(for_ai, f"口腔状态：{item.get('title', '')}", item.get("detail", ""),
                    0.62 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="oral_state")
            for item in (oral_exp.get("for_real") or [])[:1]:
                add(for_real, f"口腔状态：{item.get('title', '')}", item.get("detail", ""),
                    0.42 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="oral_state")
        # 预备动作—协同发音（快速音高跃迁/元音转换前口颌/唇形是否提前进入目标方向；仅旁证，不改分）
        prep = av.get("preparation") or {}
        if prep.get("applicable"):
            prep_exp = prep.get("explanations") or {}
            for item in (prep_exp.get("for_ai") or [])[:2]:
                add(for_ai, f"预备动作—协同发音：{item.get('title', '')}", item.get("detail", ""),
                    0.60 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="preparation")
            for item in (prep_exp.get("for_real") or [])[:1]:
                add(for_real, f"预备动作—协同发音：{item.get('title', '')}", item.get("detail", ""),
                    0.40 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="preparation")
        # 歌唱技巧—口颌/面部状态（强颤音时口唇/下颌微抖；高音用力时口颌打开/面部吃力；仅旁证，不改分）
        tech = av.get("technique_state") or {}
        if tech.get("applicable"):
            tech_exp = tech.get("explanations") or {}
            for item in (tech_exp.get("for_ai") or [])[:2]:
                add(for_ai, f"技巧—口颌状态：{item.get('title', '')}", item.get("detail", ""),
                    0.58 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="technique_state")
            for item in (tech_exp.get("for_real") or [])[:1]:
                add(for_real, f"技巧—口颌状态：{item.get('title', '')}", item.get("detail", ""),
                    0.40 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="technique_state")
        # 辅音口型—声学失配（齿音/唇音/舌音可见体态出现，但音频无对应辅音声学标记；仅旁证，不改分）
        cons = av.get("consonant_posture") or {}
        if cons.get("applicable"):
            cons_exp = cons.get("explanations") or {}
            for item in (cons_exp.get("for_ai") or [])[:2]:
                add(for_ai, f"辅音口型—声学：{item.get('title', '')}", item.get("detail", ""),
                    0.58 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="consonant_posture")
            for item in (cons_exp.get("for_real") or [])[:1]:
                add(for_real, f"辅音口型—声学：{item.get('title', '')}", item.get("detail", ""),
                    0.38 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="consonant_posture")
        # 气口—超长句/超长音生理一致性（超长连续段、气口缺失/短促、画面气口不对应；仅旁证，不改分）
        bc = av.get("breath_capacity") or {}
        if bc.get("applicable"):
            bc_exp = bc.get("explanations") or {}
            for item in (bc_exp.get("for_ai") or [])[:3]:
                add(for_ai, f"气口—长句长音：{item.get('title', '')}", item.get("detail", ""),
                    0.64 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="breath_capacity")
            for item in (bc_exp.get("for_real") or [])[:1]:
                add(for_real, f"气口—长句长音：{item.get('title', '')}", item.get("detail", ""),
                    0.40 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="breath_capacity")
        # v1.26 麦克风类型—持握姿态—近讲声学一致性（仅旁证，不改分）
        mp = av.get("mic_posture") or {}
        if mp.get("applicable"):
            mp_exp = mp.get("explanations") or {}
            for item in (mp_exp.get("for_ai") or [])[:3]:
                add(for_ai, f"麦克风持握—近讲：{item.get('title', '')}", item.get("detail", ""),
                    0.58 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="mic_posture")
            for item in (mp_exp.get("for_real") or [])[:1]:
                add(for_real, f"麦克风持握—近讲：{item.get('title', '')}", item.get("detail", ""),
                    0.38 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="mic_posture")
        # v1.26 高跳跃音/快字—口型响应速度与微颤（仅旁证，不改分）
        hj = av.get("high_jump_posture") or {}
        if hj.get("applicable"):
            hj_exp = hj.get("explanations") or {}
            for item in (hj_exp.get("for_ai") or [])[:3]:
                add(for_ai, f"高跳跃音/快字口型：{item.get('title', '')}", item.get("detail", ""),
                    0.60 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="high_jump_posture")
            for item in (hj_exp.get("for_real") or [])[:1]:
                add(for_real, f"高跳跃音/快字口型：{item.get('title', '')}", item.get("detail", ""),
                    0.40 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="high_jump_posture")
        # v1.27 舞台动作—气息稳定性与高音表情（大幅动作却气息超稳、高难段不收敛、高音区眉眼缺协同；仅旁证，不改分）
        se = av.get("stage_effort") or {}
        if se.get("applicable"):
            se_exp = se.get("explanations") or {}
            for item in (se_exp.get("for_ai") or [])[:3]:
                add(for_ai, f"舞台动作—气息/高音表情：{item.get('title', '')}", item.get("detail", ""),
                    0.58 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="stage_effort")
            for item in (se_exp.get("for_real") or [])[:1]:
                add(for_real, f"舞台动作—气息/高音表情：{item.get('title', '')}", item.get("detail", ""),
                    0.38 * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="stage_effort")
    # —— 唱—说声学差异（同段里的唱段与说段混响/底噪/音色/响度是否出现多类断层；仅旁证，不改分） ——
    ss = result.get("speech_song")
    if ss and ss.get("applicable"):
        ss_exp = ss.get("explanations") or {}
        for item in (ss_exp.get("for_ai") or [])[:3]:
            add(for_ai, f"唱—说声学差异：{item.get('title', '')}", item.get("detail", ""),
                0.56 * float(item.get("strength", 0.3)),
                time_ranges=item.get("time_ranges"), source_key="speech_song")
        for item in (ss_exp.get("for_real") or [])[:1]:
            add(for_real, f"唱—说声学差异：{item.get('title', '')}", item.get("detail", ""),
                0.38 * float(item.get("strength", 0.3)),
                time_ranges=item.get("time_ranges"), source_key="speech_song")
    # —— 口音—语气拟态一致性（表层韵律 vs 底层构音/发声；仅旁证，不改分） ——
    at = result.get("accent_tone")
    if at and at.get("applicable"):
        at_exp = at.get("explanations") or {}
        for item in (at_exp.get("for_ai") or [])[:2]:
            add(for_ai, f"口音—语气拟态：{item.get('title', '')}", item.get("detail", ""),
                0.54 * float(item.get("strength", 0.3)),
                time_ranges=item.get("time_ranges"), source_key="accent_tone")
        for item in (at_exp.get("for_real") or [])[:1]:
            add(for_real, f"口音—语气拟态：{item.get('title', '')}", item.get("detail", ""),
                0.38 * float(item.get("strength", 0.3)),
                time_ranges=item.get("time_ranges"), source_key="accent_tone")
    # —— 廉价 AI 声学机械感（过纯高频谐波 / 固定正弦颤音 / 死平力度包络；仅旁证，不改分） ——
    mf = result.get("mechanical_feel")
    if mf and mf.get("applicable"):
        mf_exp = mf.get("explanations") or {}
        for item in (mf_exp.get("for_ai") or [])[:3]:
            add(for_ai, f"声学机械感：{item.get('title', '')}", item.get("detail", ""),
                0.58 * float(item.get("strength", 0.3)),
                time_ranges=item.get("time_ranges"), source_key="mechanical_feel")
        for item in (mf_exp.get("for_real") or [])[:2]:
            add(for_real, f"声学机械感：{item.get('title', '')}", item.get("detail", ""),
                0.40 * float(item.get("strength", 0.3)),
                time_ranges=item.get("time_ranges"), source_key="mechanical_feel")
    # —— 发音/咬字动力学（音频旁证，不改概率） ——
    ar = result.get("articulation")
    if ar and ar.get("applicable"):
        ar_exp = ar.get("explanations") or {}
        for item in (ar_exp.get("for_ai") or [])[:2]:
            add(for_ai, f"咬字动力学：{item.get('title', '')}", item.get("detail", ""),
                0.48 * float(item.get("strength", 0.3)))
        for item in (ar_exp.get("for_real") or [])[:1]:
            add(for_real, f"咬字动力学：{item.get('title', '')}", item.get("detail", ""),
                0.38 * float(item.get("strength", 0.3)))
    # —— 录音环境/现场痕迹（音频旁证，不改概率） ——
    ev = result.get("environment")
    if ev and ev.get("applicable"):
        ev_exp = ev.get("explanations") or {}
        for item in (ev_exp.get("for_ai") or [])[:2]:
            add(for_ai, f"环境/现场痕迹：{item.get('title', '')}", item.get("detail", ""),
                0.50 * float(item.get("strength", 0.3)))
        for item in (ev_exp.get("for_real") or [])[:1]:
            add(for_real, f"环境/现场痕迹：{item.get('title', '')}", item.get("detail", ""),
                0.36 * float(item.get("strength", 0.3)))
    # —— 语气/共鸣动力学（短时反差、共鸣跳变候选、换声区音色锁定；仅旁证，不改概率） ——
    pr = result.get("prosody")
    if pr and pr.get("applicable"):
        pr_exp = pr.get("explanations") or {}
        for item in (pr_exp.get("for_ai") or [])[:2]:
            add(for_ai, f"语气/共鸣动力学：{item.get('title', '')}", item.get("detail", ""),
                0.52 * float(item.get("strength", 0.3)))
        for item in (pr_exp.get("for_real") or [])[:1]:
            add(for_real, f"语气/共鸣动力学：{item.get('title', '')}", item.get("detail", ""),
                0.36 * float(item.get("strength", 0.3)))
    # —— 多声源旁证：同时双声重叠 + 无气口极速双音色交替（仅旁证，不改概率） ——
    mv = result.get("multivoice")
    if mv and mv.get("applicable"):
        mv_exp = mv.get("explanations") or {}
        for item in (mv_exp.get("for_ai") or [])[:2]:
            _mul = 0.62 if item.get("key") == "simultaneous_dual_pitch" else 0.54
            _trs = [tr for tr in (item.get("time_ranges") or []) if isinstance(tr, (list, tuple)) and len(tr) == 2]
            if len(_trs) > 1:
                # 多声源事件各自是独立可疑片段：顶层逐片段立案，确保每个片段都能绑定自己的证据切片
                for _tr in _trs[:4]:
                    try:
                        _lab = f"{float(_tr[0]):.2f}–{float(_tr[1]):.2f} s"
                    except Exception:
                        _lab = ""
                    add(for_ai, f"多声源：{item.get('title', '')}" + (f"（可疑片段 {_lab}）" if _lab else ""),
                        item.get("detail", ""), _mul * float(item.get("strength", 0.3)),
                        time_ranges=[_tr], source_key="multivoice")
            else:
                add(for_ai, f"多声源：{item.get('title', '')}", item.get("detail", ""),
                    _mul * float(item.get("strength", 0.3)),
                    time_ranges=item.get("time_ranges"), source_key="multivoice")
        for item in (mv_exp.get("for_real") or [])[:1]:
            add(for_real, f"多声源：{item.get('title', '')}", item.get("detail", ""),
                0.38 * float(item.get("strength", 0.3)),
                time_ranges=item.get("time_ranges"), source_key="multivoice")
    # —— 画面检测：作为跨模态旁证进入总证据栏（不改写音频 AI 概率；纯音频任务无 visual） ——
    vis = result.get("visual")
    if vis and vis.get("available") and vis.get("applicable", True):
        vexp = vis.get("explanations") or {}
        for item in (vexp.get("for_ai") or [])[:2]:
            vtitle = item.get("title", "")
            if vis.get("face_ai_review_confounded") and "人脸" in vtitle:
                # 受美颜/磨皮干扰时，人脸复核只作干扰说明，不作为额外 AI 证据进入总证据栏
                continue
            # 全画面以真实背景为主、但人脸区域稳定高 AI：这是画面侧最强的局部合成线索
            vstrength = 0.70 if ("人脸" in vtitle and "局部" in vtitle) else 0.60
            add(for_ai, f"画面检测：{vtitle}", item.get("detail", ""), vstrength)
        for item in (vexp.get("against_ai") or [])[:2]:
            add(for_real, f"画面检测：{item.get('title', '')}", item.get("detail", ""), 0.35)
    # —— 取证维度：支持 AI（仅中性以上的明确 ai 线索） ——
    for d in dimensions:
        s = d.get("ai_score")
        if d.get("id") == "av_consistency":
            continue
        if s is None or not d.get("applicable", True) or d.get("level") != "ai":
            continue
        add(for_ai, f"{d['name']}：{d['headline']}",
            d["summary"], (s - 50) / 50)
    # —— 取证维度：支持真实 ——
    for d in dimensions:
        s = d.get("ai_score")
        if d.get("id") == "av_consistency":
            continue
        if s is None or not d.get("applicable", True) or d.get("level") != "real":
            continue
        add(for_real, f"{d['name']}：{d['headline']}", d["summary"], (50 - s) / 50)

    for_ai.sort(key=lambda x: x["strength"], reverse=True)
    for_real.sort(key=lambda x: x["strength"], reverse=True)
    # 统计型/结构性真人侧线索 vs 易被 AI 战术模仿的局部破绽观察
    core_real = [r for r in for_real if not r.get("tactical_prone")]
    prone_real = [r for r in for_real if r.get("tactical_prone")]

    # —— 局限 ——
    mg_sum = result.get("music_gen") or {}
    limitations: list[str] = []
    if content.get("content_type") == "song" and ph and ph.get("applicable"):
        limitations.append(
            "人声生理约束筛查（跨音区音色统一度、大动态跨度下音色统一、音高—力量/明亮度耦合、换气/气口）只作为可解释旁证，不直接改写综合概率；"
            "训练有素的歌手可在宽音域与较大动态中保持统一音色，强修音/混响/和声叠轨/压缩会抹平音高—力量或动态差异，录音室可剪掉气口，AI 歌曲也可采样真实呼吸。"
            "高分提示需人工听审换声点、极限音区与发声状态，低分不能证明真人。"
        )
    if ar and ar.get("applicable"):
        limitations.append(
            "发音/咬字动力学（音节间隔变异、元音空间/共振峰过渡、清音对比度）只作可解释旁证，不直接改写综合概率；"
            "Demucs 分离、伴奏掩蔽、混响、低码率与电子编曲/说唱/气声唱法都会显著影响指标，且本版不做歌词/原唱逐字比对。"
        )
    if ev and ev.get("applicable"):
        limitations.append(
            "录音环境/现场痕迹（房间尾音衰减、近讲爆破音、混音底噪/工频、动态范围）只作弱旁证，不直接改写概率；"
            "录音棚静音室、降噪、修音、母带压缩与 Demucs 分离都可能让真实演唱呈现「过干过净」，检出环境声也不能证明真人。"
        )
    if pr and pr.get("applicable"):
        limitations.append(
            "语气/共鸣动力学（短时反差、F0 稳定时的 150 ms 音色跳变候选、高低音音色/亮度锁定）只作可解释旁证，不直接改写综合概率；"
            "真人也能夸张反差或保持统一音色，正常换字/换元音、强修音、混响、Demucs 与低码率也会触发共鸣跳变候选，"
            "不能据此声称「人类发不出这个声音」。"
        )
    if av and av.get("applicable"):
        _pe = av.get("prosody_expression") or {}
        if _pe.get("applicable"):
            limitations.append(
                "语气—表情匹配把音高/响度/谱质心合成语气强度、把抬眉/眼裂合成表情强度，不是情绪识别；"
                "表演风格、闭眼投入、提词器、美颜滤镜、遮挡与 15 fps 抽帧都会削弱相关性，只作旁证、不改 AV 五分量与综合概率。"
            )
        _ac = av.get("affect_congruence") or {}
        if _ac.get("applicable"):
            limitations.append(
                "神态—歌声情绪一致性用面部笑意/紧绷动作单元与音区/明暗声学代理比较，不是情绪识别或读心术；"
                "真人「营业微笑」、反讽/反差演绎、舞台风格、滤镜、遮挡、低分辨率、人声分离与 15 fps 抽帧都可能造成假失配或漏检；"
                "该维度只作旁证，不改写 AV 五分量、声画置信度与综合 AI 概率。"
            )
        _oral = av.get("oral_state") or {}
        if _oral.get("applicable"):
            limitations.append(
                "口腔状态—发声开口一致性用内唇轮廓面积、内唇间距与下颌张开（jawOpen blendshape）近似可见口腔开口度，"
                "并在 v1.13 增加内唇轮廓内像素级可见空腔检查（相对脸颊肤色的暗腔像素 <0.45 vs 亮色舌/牙齿组织 ≥0.55），"
                "用于提示「嘴唇张开但可见口腔空腔不足」（如舌体拱起/后缩占据口腔、挤嗓子或口型与音轨不同源）；"
                "MediaPipe 478 点不含舌头关键点，像素亮度只能读取前侧可见区域，不能直接看见舌根或做构音诊断；"
                "手持麦/手部遮挡、牙齿、红唇、美颜滤镜/磨皮、暗光/过曝、侧脸、闭嘴闭口音、轻声/假声/头声、哼鸣、快速咬字、镜头切换、"
                "伴奏/和声串入与 15 fps 抽帧都可能造成假失配或漏检；该维度只作旁证，不改写 AV 五分量、声画置信度与综合 AI 概率。"
            )
        _prep = av.get("preparation") or {}
        if _prep.get("applicable"):
            limitations.append(
                "预备动作—协同发音旁证（v1.16）检查快速音高跃迁或元音/音色转换前，口颌开合与唇宽是否提前朝目标方向起势；"
                "原理是真人演唱通过协同发音/运动预计划提前 40–350 ms 重设构音器官。但 MediaPipe 478 点不含舌头关键点，"
                "无法识别翘舌音（zh/ch/sh）与平舌音（z/c/s）或直接追踪舌尖，只能用可见内唇/唇宽与 F1/F2/音高作代理；"
                "不会唱歌的初学者、轻声/假声/闭口音、长音慢歌、遮挡、侧脸、美颜滤镜、15 fps 抽帧与整体音画偏移都可能造成假失配，"
                "而训练有素的 AI 歌声或精细对口型也可能呈现正常预备；该维度只作旁证，不改 AV 五分量与综合 AI 概率，也不单独定性。"
            )
        _tech = av.get("technique_state") or {}
        if _tech.get("applicable"):
            limitations.append(
                "技巧—口颌状态旁证（v1.21）检查两件事：① 4–8 Hz 强颤音段，口唇/下颌是否出现同频可见微抖；"
                "② 高音区且响度/明亮度偏高的持续段，口颌打开、皱眉/挤眼/面颊收紧是否比局部基线增加。"
                "MediaPipe 478 点看不到喉部与声带，喉部主导的颤音、闭口音、假声/弱唱、习惯性面无表情、手持麦遮挡、侧脸、"
                "15 fps 抽帧、视频压缩与美颜磨皮都会导致漏检；该维度只作旁证，不改 AV 五分量与综合 AI 概率，也不单独定性。"
            )
        _cons = av.get("consonant_posture") or {}
        if _cons.get("applicable"):
            limitations.append(
                "齿音/唇音/舌音口型—声学失配旁证（v1.23）检查持续演唱中的短时闭唇（唇音）、展唇窄口/露齿（齿音）"
                "与中性唇短暂收窄（舌音可见口型代理）附近，音频是否出现能量凹陷、起音峰值、3–8 kHz 高频擦音或非浊音噪声；"
                "若画面有明确辅音体态而音频完全没有这些辅音声学标记，则记录为失配事件并给出切片。"
                "MediaPipe 478 点不含舌头关键点，不能识别翘舌/平舌或看见舌尖，舌音只是可见口型代理，也不是唇语或语音识别；"
                "15 fps 抽帧、遮挡、侧脸、美颜磨皮、Demucs 分离、降噪/去齿音、压缩、混响、展唇元音/微笑、抿唇、刻意对口型表演"
                "与无声默唱都可能造成漏检或误报；该维度只作旁证，不改写 AV 五分量、声画置信度与综合 AI 概率，也不单独定性。"
            )
        _bc_lim = av.get("breath_capacity") or {}
        if _bc_lim.get("applicable"):
            limitations.append(
                "气口—长句长音生理一致性旁证（v1.24）只分析声画前 60 秒：在能量/浊音连续段上检测 ≥12 s 超长连续乐句、"
                "≥10 s 持续单音（允许常见颤音），并检查段前 ≥0.10 s 停顿缺失、停顿/画面吸气过短或支撑比偏高，"
                "以及音频与视频气口不对应。人类肺活量个体差异大，训练有素的歌手、特殊呼吸技巧或录音剪辑/拼接可能突破常模；"
                "片段开头无前文、伴奏/和声串入、人声分离/降噪/混响、鼻子吸气、侧脸/遮挡/低分辨率/15 fps 抽帧/美颜滤镜都会影响结果，"
                "口周张开并不能测量肺活量或真实吸气量；支撑比不是呼吸生理测量，且尚无确认 AI 阳性样本校准强/弱门槛；"
                "该维度只作旁证，不改写 AV 五分量、声画置信度与综合 AI 概率，也不单独定性。"
            )
        _mp_lim = av.get("mic_posture") or {}
        if _mp_lim.get("applicable"):
            limitations.append(
                "麦克风类型—持握姿态—近讲声学一致性旁证（v1.26）不识别麦克风品牌/型号，也不自动判断电容麦或动圈麦；"
                "画面只用 MediaPipe 478 点人脸/口周缺失作为「像手持麦贴嘴遮挡下脸」的代理，音频只用 80–1200 Hz 与 3–8 kHz 能量比、"
                "人声高于底噪余量作为近讲声学代理。侧脸、低头、手挡脸、口罩、镜头切走都会触发遮挡代理；不同指向性、EQ、压缩、混响、"
                "伴奏串入、人声分离残留与自动增益都会改变近讲读数。若没有持续遮挡代理（如耳麦、领夹麦、远放）则本旁证不适用；"
                "仅靠画面与声学无法确认麦克风大振膜是否正对嘴部，必须回放切片并对照人工持握/指向清单（底座大振膜电容麦不应像动圈麦一样手持、"
                "大振膜麦不应反用、动圈麦近贴时麦头应正对嘴部而非握网罩）。该维度只作旁证，不改写 AV 五分量、声画置信度、综合 AI 概率与同曲判定。"
            )
        _hj_lim = av.get("high_jump_posture") or {}
        if _hj_lim.get("applicable"):
            limitations.append(
                "高跳跃音/快字—口型响应速度与微颤旁证（v1.26）由 100 Hz 音高轨迹找 0.28 s 内上跳 ≥3.5 半音的高跳跃音与 1.2 s 内 ≥4 次"
                "音高切换的快走句，再在 15 fps 口颌网格上检查起跳后 0.30 s 内是否出现足够开口变化及其后持续 4–8 Hz 调制段是否有可见微颤。"
                "它不是歌词/语音识别；闭口音（m/b/p）、假声/轻声高音、克制口型、远景、侧脸、手持麦遮挡、15 fps 抽帧、美颜磨皮与整体音画偏移"
                "都可能让真人口型响应看起来慢或平，而 AI 也能学会更大的口型与点头动作。该维度只作旁证，不改写 AV 五分量、声画置信度、"
                "综合 AI 概率与同曲判定，也不单独定性；请回放对应高跳/快字切片核对口型起势、幅度与微颤。"
            )
        _se_lim = av.get("stage_effort") or {}
        if _se_lim.get("applicable"):
            limitations.append(
                "舞台动作—气息稳定性与高音表情旁证（v1.27）用 MediaPipe 478 点人脸框中心平移/摆幅、头部倾角与脸宽尺度作为上半身/镜头动作代理"
                "（2.4 s 窗，动作强度 ≥56 且气息稳定度 ≥72 记可疑窗）；气息稳定度是去换音过渡后音高/响度的 0.35–0.90 s 左右慢漂移，不等于肺活量测量。"
                "高难/高音段按相对本曲音高（≥P70 且高于中位 ≥2 半音）自动估计，不识别真声/假声/头声；高音表情只看闭眼/眼裂、挤眼、面颊、皱眉、下颌"
                "相对个人常规演唱基线的变化，MediaPipe 看不到眼球微动/面部肌肉，美颜磨皮或关键点退化会让表情通道不可用而不评分。"
                "没有人体姿态模型，看不到肩部/躯干/全身舞蹈；摄像头晃动、裁切、变焦会伪装大幅动作，训练有素的歌手/舞者、无线耳返、强压缩/限制器、"
                "修音、自动增益、伴奏串入、分离人声残留与后期都会造成误判或漏检，而有人天生少皱眉或高音不闭眼。该维度只作旁证，不改写 AV 五分量、"
                "声画置信度、综合 AI 概率与同曲判定，也不单独定性；任何疑点都必须回放对应切片由人耳人眼核对。"
            )
    _ss_lim = result.get("speech_song") or {}
    if _ss_lim.get("applicable"):
        limitations.append(
            "唱—说声学差异旁证（v1.21）用声学启发式把同段音频分成候选唱段与说段，比较混响尾音/底噪、MFCC 音色分布与谱质心、响度差；"
            "唱歌与讲话本来就会在明亮度、共鸣和响度上明显不同，因此只有在混响/底噪断层可测且至少两类线索同时偏高时才给弱/强疑点。"
            "说唱、念白、戏腔、美声、清唱、耳语、多人对话、短于约 1.4 秒的说话段、舞台混响/效果器、压缩/自动增益、换麦或远近、"
            "伴奏闪避与 Demucs 分离都会影响结果；自动分段不是语音识别或歌词识别，该维度只作旁证，不改综合 AI 概率。"
        )
    _at_lim = result.get("accent_tone") or {}
    if _at_lim.get("applicable"):
        limitations.append(
            "口音—语气拟态一致性旁证（v1.25）不识别口音、方言、情绪或歌词，只把 0.5 s 窗内的平滑音高/响度/谱质心明亮度跨度合成为表层韵律 P，"
            "对照 LPC 共振峰移动速度、快速过渡比例与起音密度构成的构音细节 A，并检查高动态窗的响度—明亮度联动。"
            "高级歌声克隆模型可以把口音、语气与构音一起模仿好；气声唱法、长音为主的慢歌、说唱/念白、刻意统一音色、强压缩/限制器、EQ、"
            "响度自动化、Demucs 分离、降噪/去齿音、混响、低码率与 16 kHz 分析带宽都会造成假脱耦或漏检；"
            "共振峰由 LPC 估计、起音峰只是频谱通量代理，不是构音器官或情绪测量。该维度只作可解释旁证，不改写 AV 五分量、声画置信度、"
            "综合 AI 概率、同曲五维评分与任何判决阈值；未检出脱耦不能证明真人。"
        )
    _mf_lim = result.get("mechanical_feel") or {}
    if _mf_lim.get("applicable"):
        limitations.append(
            "廉价 AI 声学机械感旁证（v1.28）只测三类线索：① 2–7 kHz 高频谐波周期性（HF-HNR）异常高叠加谱平坦度异常低（过纯/声码器式纹理）；"
            "② 4–8 Hz 颤音在多数长音上持续出现且正弦拟合纯度高，或平直长音去趋势音高微扰极小；③ 持续段 100 ms 能量包络去 0.31 s 趋势后的微起伏过低。"
            "它针对常见廉价 AI 歌声/声码器的「机械感」，没有检出不能证明真人——高级神经声码器可加入气声、颤音漂移与力度微动态来伪装；"
            "反过来，强降噪/去齿音、压缩/限制器、修音、EQ、低码率、MIDI 音源/合成器与 Demucs 分离人声也可能制造过纯纹理、规整颤音或死平包络；"
            "仅分析前 60 秒、16 kHz 单声道，说唱/短音/大量停顿会让分量不可用并自动收缩置信度。该维度只作可解释旁证，不改写 AV 五分量、声画置信度、"
            "综合 AI 概率、同曲五维评分与任何判决阈值；所有疑点需回放原文件切片核对。"
        )
    _mv_lim = result.get("multivoice") or {}
    if _mv_lim.get("applicable"):
        limitations.append(
            "多声源旁证（v1.17）检测同时双声重叠（扣除主基频泛音后仍有持续 ≥0.30 s 的非整数倍第二基频）"
            "与无气口极速双音色交替（内部非浊音 ≤50 ms、0.12–0.60 s 短段、2.2 s 内 ≥3 次 MFCC 双簇切换）；"
            "真实双人合唱/和声/叠唱/双轨叠录会正常触发双声重叠，同度齐唱与八度叠唱会漏检，"
            "约德尔、真假声快速交替、口技、花腔、快速咬字与伴奏/分离伪影可能误报极速换声，MFCC 不是说话人识别；"
            "该维度只作旁证，不改写综合 AI 概率与既有维度得分，请回放对应切片核对画面人数与真实气口。"
        )
    if content.get("content_type") == "song":
        cc_lim = result.get("consensus_calibration") or {}
        if cc_lim.get("applied"):
            limitations.append(
                "v1.9 跨源强一致校准：当分离人声 AASIST4、逐窗覆盖、Spectra/SOFIA 与整曲 AST-Music 同时达到阈值时，"
                "最终分设保守下限（强一致 86%，中高一致 74%）。阈值来自当前小样本工程校准而非大规模学习型 stacking，"
                "仍可能因分离伪影、强混音/翻录或未知生成器误判，必须结合原始混音、未剪辑文件与人工听审复核。"
            )
        elif cc_lim.get("matched") and float(cc_lim.get("floor_pct") or 0.0) >= 74.0:
            limitations.append(
                "v1.9 跨源强一致条件已满足，但当前融合分本身已高于该证据下限，故未改动分数；该条件仅作旁证。"
            )
        if content.get("used_vocals"):
            limitations.append("歌曲内容：已先做人声/伴奏分离再检测；分离会引入轻微伪影，且现有语音伪造模型在歌声上的公开 EER 明显高于说话。")
            _acc = content.get("accompaniment") if isinstance(content.get("accompaniment"), dict) else {}
            if _acc.get("likely_vocal_only"):
                limitations.append(
                    f"清唱/无伴奏提示：{_acc.get('note') or '请勿把清唱或没有伴奏当作真人证据。'} "
                    "该提示仅依据 Demucs 分离能量估计，不参与任何评分或判决。"
                )
            else:
                limitations.append(
                    "无伴奏不是真唱反证：清唱或没有伴奏只说明缺少伴奏掩蔽，部分 AI 可直接生成干声、去除伴奏或重新渲染人声；"
                    "请勿把「清唱」「没有伴奏」当作真人证据。"
                )
            if dual_view and dual_view.get("applicable"):
                dv_mode = dual_view.get("mode") or ("envelope" if dual_view.get("gate_passed") else "legacy")
                if dv_mode == "envelope":
                    limitations.append("双视角包络属于证据上界估计：仅当原始混音与分离人声两个视角各自融合 ≥55% 时才启用，且对每个模型取两视角中更强的逐窗证据；若某一视角被伴奏或分离伪影系统性推高，可能高估 AI 倾向，请对照双视角分项复核。")
                elif dv_mode == "single-view-consensus":
                    limitations.append("单视角一致证据：双视角未同时达到交叉取证门槛，仅分离人声轨上 AASIST4 与 Spectra 均高度判为 AI；人声轨来自 Demucs 分离，若两模型都对分离伪影敏感则可能误报，请结合原始混音视角与人工听审复核。")
                elif dv_mode == "singing-specialist-consensus":
                    limitations.append("单视角一致（主模型 + 歌声专项）：双视角未同时达到交叉取证门槛，Spectra 在分离人声轨仅略偏 AI；结论依赖 AASIST4 极高逐窗得分与 SOFIA 在人声/混音双视角的支持，按 人声 75% / 混音 25% 保守折中。仍可能被 Demucs 分离伪影抬高或被真实伴奏掩蔽压低，请结合原始混音听审与人工复核。")
                else:
                    limitations.append("双视角冲突：本次不做单视角定罪，按原始混音 65% / 分离人声 35% 保守折中；该折中可能低估只在人声轨中明显、但被伴奏掩蔽的合成痕迹，也可能保留少量分离伪影，属于证据不足时的保守处理。")
        else:
            limitations.append("歌曲内容：未能分离人声，语音模型在歌声与伴奏混合场景下的可靠性下降，结论仅作参考。")
        if mg_sum.get("applicable"):
            limitations.append(
                "整曲 AI 音乐生成视角（AST-Music-60s）：第三方 ArtifactBench 2026-09 上 F1 0.840、真实音乐误报率 28.9%，"
                "因此不能单独作为定罪证据；它以 0.10 权重、±0.40 logit 上限做保守校准。该模型在 <60 s 片段上补零到 60 s，"
                "检测的是整段混音是否带 AI 音乐生成指纹；若整曲判人类、但人声模型判 AI，可能对应「AI 歌声翻唱/换声 + 人类伴奏」，"
                "此时整曲低分不能当作真实演唱的反证。"
            )
    if content.get("content_type") != "music":
        limitations.append(
            f"战术性破绽不是真唱证据：{TACTICAL_FLAW_BOUNDARY['note']} "
            f"{TACTICAL_FLAW_BOUNDARY['rule']}"
        )
    if fusion.get("spread", 0.0) >= 0.55:
        limitations.append(f"模型意见分歧：不同模型的 AI 概率最大相差 {fusion['spread']*100:.0f} 个百分点；高分歧会自动降低置信度。")
    for issue in quality.get("issues", []):
        limitations.append(issue)
    if content.get("content_type") != "music":
        if av and av.get("applicable"):
            limitations.append("音轨与视频画面帧分别独立取证：画面检测判断帧是否具有 AI 生成特征；声画一致性仅在检出稳定人脸时做 2D 口型/表情关键点与声学特征的相关分析（不是唇语识别，不做换脸或身份认定），"
                               "手持麦克风遮挡、滤镜、压缩与整体音画偏移都会影响其可靠性，只作辅助证据；结论是统计性取证，不等同于司法鉴定。")
        elif av and av.get("available"):
            limitations.append("音轨与视频画面帧分别独立取证：画面检测只判断帧是否具有 AI 生成特征，不做口型与音轨同步鉴定，也不构成换脸认定；"
                               "本片段未检出足够人脸，声画一致性不适用且未参与评分；结论是统计性取证，不等同于司法鉴定。")
        else:
            limitations.append("音轨与视频画面帧分别独立取证：画面检测只判断帧是否具有 AI 生成特征，不做口型与音轨同步鉴定，也不构成换脸认定；结论是统计性取证，不等同于司法鉴定。")
        limitations.append("未知的新型生成器、强后期、翻录与刻意对抗样本可能逃逸；真实录音也可能因强降噪/重编码被误报。")
    if content.get("requested_mode") == "auto" and not content.get("audioset", {}).get("available", True):
        limitations.append("内容自动路由模型不可用，已按语音模式处理。")

    verdict = result["verdict"]
    key = verdict["key"]
    model_desc = f"{len(active_models)} 个语音/歌声神经模型"
    if mg_sum.get("applicable"):
        model_desc += " + 整曲 AI 音乐生成检测"
    if key == "no_voice":
        summary_text = (
            "内容理解模型将这段音频主要识别为纯音乐/环境声，而不是清晰人声；因此不输出语音伪造概率，以免把音乐特征误判成 AI 假唱。"
            "你可以手动切换为「语音」或「歌曲」模式强制分析，或上传带清晰人声的片段。"
        )
        why_title = "为什么没有给出 AI 假唱分数？"
    elif key in ("ai_high", "ai_suspected"):
        top_titles = "；".join(r["title"] for r in for_ai[:3])
        summary_text = (
            f"综合 {model_desc}的加权证据，AI 合成概率为 {pct:.1f}%。"
            f"最强证据：{top_titles}。"
            + (f" 同时，{len(core_real)} 条真人侧弱线索（如 {'、'.join(r['title'].split('：')[0] for r in core_real[:2])}）不足以抵消合成证据，已计入置信度。" if core_real else " 未观察到足以抵消结论的统计型反向证据。")
            + (f" 另有 {len(prone_real)} 条局部破音/小瑕疵/自然表象观察：这些属于容易被 AI 战术模仿的破绽，只作观察记录，不计入真唱反证。" if prone_real else "")
        )
        why_title = "为什么判断为疑似 AI？"
    elif key == "inconclusive":
        summary_text = (
            f"综合 AI 概率 {pct:.1f}%，落在无法判定的区间。"
            + (f"支持 AI 的证据包括：{'；'.join(r['title'] for r in for_ai[:2])}。" if for_ai else "")
            + (f"真人侧统计型线索包括：{'；'.join(r['title'] for r in core_real[:2])}。" if core_real else "")
            + (f"另有 {len(prone_real)} 条局部破音/小瑕疵/自然表象观察，仅作观察，不能作为真唱证据。" if prone_real else "")
            + " 建议补充更长的无损原始音频再做复核。"
        )
        why_title = "为什么难以判定？"
    else:
        main_real = core_real or for_real
        top_titles = "；".join(r["title"] for r in main_real[:3])
        summary_text = (
            f"综合 {model_desc}的加权证据，AI 合成概率仅 {pct:.1f}%。"
            + (f"主要依据：{top_titles}。" if main_real else "主要依据为统计型模型与校准线索。")
            + (f" 另有 {len(prone_real)} 条局部破音/小瑕疵/自然表象观察：这些属于容易被 AI 战术模仿的破绽，不能当作真唱证据。" if prone_real else "")
            + (f" 仍存在的疑点：{'；'.join(r['title'] for r in for_ai[:2])}，但强度不足以改变总体判断。" if for_ai else " 未观察到实质性的合成证据。")
        )
        why_title = "为什么倾向真实录音？"

    # —— 局部高疑区间（时间轴层面）——
    partial_note = ""
    partial_segs = fusion.get("partial_segments") or []
    if fusion.get("partial") and partial_segs and key != "no_voice" and pct >= 55.0:
        def _fmt_t(sec: float) -> str:
            sec = float(sec)
            return f"{int(sec // 60)}:{sec % 60:04.1f}" if sec >= 60 else f"{sec:.1f} s"

        seg_txt = "、".join(f"{_fmt_t(s['start'])}–{_fmt_t(s['end'])}（峰值 {s['max_p']:.0f}%）" for s in partial_segs[:4])
        partial_note = f"时间轴在 {seg_txt} 检测到局部高疑区间（融合概率 ≥78%）；若全片其余时段分数很低，可能提示部分片段合成/拼接，而不一定是整段合成，请重点复核对应时间段。"
        summary_text += " " + partial_note
        # 顶部已经加入「时间轴呈局部高度可疑」证据，这里只补充摘要，不再重复加入 for_ai

    formula_terms = []
    for m in active_models:
        w = fusion["weights"].get(m["key"], 0)
        if w > 0:
            formula_terms.append(f"{w:.2f}×logit({m['p_fake_pct']:.1f}%)")
    formula = "L_voice = " + " + ".join(formula_terms) if formula_terms else "L_voice = 0"
    score_block = result.get("score") or {}
    voice_pct = float(score_block.get("p_ai_audio_only", pct))
    l_voice = logit(voice_pct / 100.0)
    formula += f" = {l_voice:+.3f} → P_voice(AI) = {voice_pct:.1f}%"
    mg_adj = score_block.get("music_gen_adjustment") or {}
    if mg_adj.get("applied"):
        d_mg = float(mg_adj.get("logit_delta") or 0.0)
        l_after_mg = l_voice + d_mg
        formula += (f"；整曲 AI 音乐生成视角 ΔL = {d_mg:+.3f} → L = {l_after_mg:+.3f}，"
                    f"P = {float(score_block.get('p_ai_after_music', pct)):.1f}%")
    av_adj = score_block.get("av_adjustment") or {}
    if av_adj.get("applied"):
        l_before_av = logit(float(score_block.get("p_ai_after_music", pct)) / 100.0)
        d_av = float(av_adj.get("logit_delta") or 0.0)
        formula += (f"；声画一致性 ΔL = {d_av:+.3f} → L = {l_before_av + d_av:+.3f}，"
                    f"P(AI) = sigmoid(L) = {float(av_adj.get('p_after_av_pct', pct)):.1f}%")
    cc_adj = score_block.get("consensus_calibration") or {}
    if cc_adj.get("applied"):
        formula += (f"；v1.9 跨源强一致校准（{cc_adj.get('matched')}）证据下限 {float(cc_adj.get('floor_pct', 0.0)):.0f}%："
                    f"P = {float(cc_adj.get('before_pct', pct)):.1f}% → {float(cc_adj.get('after_pct', pct)):.1f}%")
    formula += f"；最终 P(AI) = {pct:.1f}%"
    return {
        "why_title": why_title,
        "summary": summary_text,
        "for_ai": for_ai[:8],
        "for_real": for_real[:8],
        "limitations": limitations,
        "formula": formula,
        "partial_note": partial_note,
    }


def _evaluate_song_consensus_floor(
    dual_view: dict[str, Any] | None,
    music_gen: dict[str, Any] | None,
    content_type: str,
    duration: float,
    before_pct: float,
) -> dict[str, Any]:
    """v1.9 跨源强一致证据下限：只在多源高置信同向时给保守下限，不重复加分。"""
    cfg = SONG_CONSENSUS_FLOOR
    res: dict[str, Any] = {
        "applied": False,
        "matched": None,
        "level": "none",
        "level_label": "未触发",
        "floor_pct": None,
        "before_pct": round(float(before_pct), 2),
        "after_pct": round(float(before_pct), 2),
        "delta_pct": 0.0,
        "checks": {},
        "note": "",
        "thresholds": {
            "min_duration_s": float(cfg["min_duration_s"]),
            "strong": dict(cfg["strong"]),
            "convergent": dict(cfg["convergent"]),
        },
    }
    if content_type != "song":
        res["note"] = "非歌曲路径，不适用跨源强一致下限。"
        return res
    mg = music_gen or {}
    if not mg.get("available") or mg.get("p_ai") is None:
        res["note"] = "整曲 AI 音乐生成模型不可用或时长不足，未评估跨源强一致下限。"
        return res
    if float(duration or 0.0) < float(cfg["min_duration_s"]):
        res["note"] = f"时长不足 {float(cfg['min_duration_s']):.0f} s，不启用跨源强一致下限。"
        return res
    if not dual_view or not dual_view.get("applicable"):
        res["note"] = "缺少可用的原始混音/分离人声双视角结果，不启用跨源强一致下限。"
        return res

    vocals = (dual_view.get("views") or {}).get("vocals") or {}
    vm = vocals.get("models") or {}

    def _p(key: str) -> float:
        m = vm.get(key) or {}
        p = m.get("p_fake_pct")
        return float(p) / 100.0 if p is not None else 0.0

    def _cov(key: str) -> float:
        m = vm.get(key) or {}
        n = int(m.get("n_windows") or 0)
        return float(m.get("windows_above_half") or 0) / n if n > 0 else 0.0

    ast = float(mg.get("p_ai") or 0.0)
    a_p, a_cov = _p("aasist4"), _cov("aasist4")
    s_p, s_cov = _p("spectra"), _cov("spectra")
    so_p = _p("sofia")
    checks = {
        "ast_music_pct": round(ast * 100.0, 2),
        "aasist_vocals_pct": round(a_p * 100.0, 2),
        "aasist_cov_pct": round(a_cov * 100.0, 1),
        "spectra_vocals_pct": round(s_p * 100.0, 2),
        "spectra_cov_pct": round(s_cov * 100.0, 1),
        "sofia_vocals_pct": round(so_p * 100.0, 2),
        "vocals_fused_pct": vocals.get("fused_p_ai_pct"),
    }
    res["checks"] = checks

    matched = None
    cs = cfg["strong"]
    if (
        a_p >= float(cs["aasist_vocals_min"])
        and a_cov >= float(cs["aasist_cov_min"])
        and so_p >= float(cs["sofia_vocals_min"])
        and ast >= float(cs["ast_music_min"])
    ):
        matched = "strong"
    if matched is None:
        cv = cfg["convergent"]
        if (
            a_p >= float(cv["aasist_vocals_min"])
            and a_cov >= float(cv["aasist_cov_min"])
            and s_p >= float(cv["spectra_vocals_min"])
            and s_cov >= float(cv["spectra_cov_min"])
            and so_p >= float(cv["sofia_vocals_min"])
            and ast >= float(cv["ast_music_min"])
        ):
            matched = "convergent"
    if matched is None:
        res["note"] = "未满足跨源强一致下限：AASIST4 人声、逐窗覆盖、Spectra/SOFIA 或整曲模型至少一项未达阈值。"
        return res

    floor_pct = float(cfg[matched]["floor_pct"])
    res.update({
        "matched": matched,
        "level": matched,
        "level_label": "AASIST4 人声 ≥90% + SOFIA 不反对 + AST-Music ≥90%" if matched == "strong"
        else "AASIST4 ≥65% + Spectra ≥50% + SOFIA ≥45% + AST-Music ≥90%",
        "floor_pct": floor_pct,
        "note": (
            f"触发「{matched}」证据下限：多源独立模型同向达到阈值，最终分不得低于 {floor_pct:.0f}%。"
            "该规则只抬高被旧融合稀释的强一致样本，不重复加 logit，也不改变未触发样本的原始融合分。"
        ),
    })
    if before_pct + 1e-9 < floor_pct:
        res["applied"] = True
        res["after_pct"] = round(floor_pct, 2)
        res["delta_pct"] = round(floor_pct - float(before_pct), 2)
        res["note"] = (
            f"触发「{matched}」证据下限：旧融合分 {float(before_pct):.2f}% 被保守折中/低权重整曲模型稀释，"
            f"按多源强一致下限校准为 {floor_pct:.2f}%。"
        )
    else:
        res["note"] = (
            f"满足「{matched}」条件，但当前分 {float(before_pct):.2f}% 已不低于下限 {floor_pct:.2f}%，不调整。"
        )
    return res


def finalize_result(
    base: dict[str, Any],
    model_outputs: dict[str, dict[str, Any]],
    starts: list[int],
    content: dict[str, Any],
    quality: dict[str, Any],
    dimensions: list[dict[str, Any]],
    dual_view: dict[str, Any] | None = None,
    music_gen: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """组装最终结果字典（供 API / UI 使用）。"""
    duration = base["audio"]["duration"]
    content_type = content["content_type"]
    weights = FUSION_WEIGHTS["song" if content_type == "song" else "speech"]
    model_results = []
    for key, out in model_outputs.items():
        card = MODEL_CARDS.get(key, {})
        if not out.get("available"):
            continue
        p_fake = out["p_fake"]
        score_mean = out.get("score_mean")
        threshold = out.get("threshold")
        item = {
            "key": key,
            "name": card.get("name", key),
            "card": card,
            "available": True,
            "p_fake": round(float(p_fake), 5),
            "p_fake_pct": round(float(p_fake) * 100, 2),
            "p_real_pct": round((1 - float(p_fake)) * 100, 2),
            "score_mean": round(float(score_mean), 4) if score_mean is not None else None,
            "score_std": round(float(out.get("score_std", 0.0)), 4),
            "threshold": threshold,
            "threshold_pct": round(float(out.get("threshold_pct", 50.0)), 1) if threshold is not None else None,
            "window_p": out.get("window_p"),
            "window_logits": [round(float(x), 4) for x in (out.get("window_score") or [])],
            "n_windows": len(out.get("window_p") or []),
            "windows_above_half": int(sum(1 for x in (out.get("window_p") or []) if float(x) >= 0.5)),
            "seconds": round(float(out.get("seconds", 0.0)), 2),
            "method": out.get("method", "window-mean"),
        }
        # 距判决边界的间隔：有作者阈值的模型为 (bona fide logit − 阈值)，>0 偏真实；SOFIA 为 log-odds（>0 偏 AI）
        item["boundary_gap"] = (
            round(float(score_mean) - float(threshold), 4)
            if (score_mean is not None and threshold is not None)
            else (round(float(score_mean), 4) if score_mean is not None else None)
        )
        # 窗口分数用统一 0-100 百分比
        wp = np.asarray(out["window_p"], dtype=np.float32) * 100.0
        item["window_pct"] = [round(float(x), 2) for x in wp]
        item["window_min"] = round(float(np.min(wp)), 2) if len(wp) else None
        item["window_max"] = round(float(np.max(wp)), 2) if len(wp) else None
        item["verdict"] = "AI" if item["p_fake_pct"] >= 50 else "真实"
        item["role"] = card.get("role", "")
        item["role_label"] = card.get("role_label", "")
        if dual_view and dual_view.get("applicable"):
            vv = dual_view.get("views") or {}
            mv = ((vv.get("vocals") or {}).get("models") or {}).get(key)
            mm = ((vv.get("mix") or {}).get("models") or {}).get(key)
            if mv or mm:
                item["view_detail"] = {
                    "vocals_pct": mv.get("p_fake_pct") if mv else None,
                    "mix_pct": mm.get("p_fake_pct") if mm else None,
                    "vocals_windows_above_half": mv.get("windows_above_half") if mv else None,
                    "mix_windows_above_half": mm.get("windows_above_half") if mm else None,
                    "envelope_used": bool(dual_view.get("gate_passed")),
                    "arbitration": dual_view.get("mode") or ("envelope" if dual_view.get("gate_passed") else "legacy"),
                }
        model_results.append(item)

    fusion = merge_windows(model_outputs, starts, duration, content_type, weights) if model_results else {
        "p_ai": 0.5, "weights": {}, "timeline": [], "fused_window_p": [], "partial": False,
        "partial_segments": [], "peak_time": 0.0, "peak_p": 50.0, "low_time": 0.0, "low_p": 50.0,
        "high_time": 0.0, "suspicious_frac": 0.0, "real_frac": 0.0, "window_std": 0.0,
        "model_spread": 0.0, "spread": 0.0,
    }
    active_ps = [m["p_fake"] for m in model_results]
    spread = float(max(active_ps) - min(active_ps)) if active_ps else 0.0
    fusion["spread"] = spread
    conflict = spread >= 0.6 and 0.25 <= fusion["p_ai"] <= 0.8

    active_keys = [m["key"] for m in model_results if m["key"] in fusion["weights"]]
    name_by_key = {m["key"]: m["name"] for m in model_results}

    # 逐窗原始模型得分挂到时间轴，供表格显示（AASIST4/Spectra 为 bona fide logit，SOFIA 为合成 log-odds）
    for key in active_keys:
        raw_scores = model_outputs.get(key, {}).get("window_score")
        if not raw_scores:
            continue
        for i, item in enumerate(fusion["timeline"]):
            if i < len(raw_scores):
                item.setdefault("model_logits", {})[key] = round(float(raw_scores[i]), 3)

    # 留一模型敏感度：去掉任一模型后，其余模型按归一化权重重算综合概率
    sensitivity: list[dict[str, Any]] = []
    if len(active_keys) >= 2:
        for drop in active_keys:
            remain = [k for k in active_keys if k != drop]
            wsum = sum(float(fusion["weights"][k]) for k in remain) or 1.0
            loo_logits = np.zeros(len(starts), dtype=np.float64)
            for k in remain:
                wp = np.clip(np.asarray(model_outputs[k]["window_p"], dtype=np.float64), EPS, 1 - EPS)
                loo_logits += (float(fusion["weights"][k]) / wsum) * np.log(wp / (1 - wp))
            sensitivity.append({
                "removed": drop,
                "name": name_by_key.get(drop, drop),
                "p_ai_pct": round(float(sigmoid(float(np.mean(loo_logits)))) * 100, 2),
            })

    # 窗口离散度（描述性）：重叠窗口并不独立，区间不能当作严格置信区间推断
    fused_win_p = np.asarray(fusion.get("fused_window_p") or [], dtype=np.float64)
    uncertainty: dict[str, Any] = {"n_windows": int(len(fused_win_p))}
    if len(fused_win_p):
        win_logits = np.array([logit(float(x)) for x in fused_win_p], dtype=np.float64)
        mean_l = float(np.mean(win_logits))
        std_l = float(np.std(win_logits, ddof=1)) if len(win_logits) > 1 else 0.0
        se_l = std_l / math.sqrt(len(win_logits)) if len(win_logits) > 1 else 0.0
        uncertainty.update({
            "mean_logit": round(mean_l, 3),
            "std_logit": round(std_l, 3),
            "se_logit": round(se_l, 3),
            "band_low_pct": round(float(sigmoid(mean_l - 1.96 * se_l)) * 100, 2),
            "band_high_pct": round(float(sigmoid(mean_l + 1.96 * se_l)) * 100, 2),
            "note": "按窗口 logit 标准差 / √n 计算的正态近似波动带；4.04 s 窗、1 s 步长高度重叠，窗口不独立，因此仅作描述，不是严格置信区间。",
        })

    # ---------- 整曲 AI 音乐生成视角（独立第三视角，仅歌曲；辅助校准） ----------
    # 纯语音/歌声模型的融合概率（双视角仲裁后、整曲模型与声画之前）
    audio_only_p = float(fusion["p_ai"])
    p_after_music = audio_only_p
    music_gen_applied = False
    music_gen_delta = 0.0
    mg = dict(music_gen) if isinstance(music_gen, dict) else dict(base.get("music_gen") or {})
    mg_available = bool(mg.get("available")) and mg.get("p_ai") is not None
    mg_applicable = bool(content_type == "song" and mg_available)
    raw_mg = float(mg.get("p_ai")) if mg_available else None
    cfg_mg = MUSIC_GEN
    if mg_applicable:
        p_cal = float(np.clip(raw_mg, float(cfg_mg["clip_lo"]), float(cfg_mg["clip_hi"])))
        w_mg = float(cfg_mg["weight"])
        raw_delta = w_mg * (logit(p_cal) - logit(audio_only_p))
        delta_mg = float(np.clip(raw_delta, -float(cfg_mg["logit_cap"]), float(cfg_mg["logit_cap"])))
        p_after_music = float(sigmoid(logit(audio_only_p) + delta_mg))
        fusion["p_ai"] = p_after_music
        music_gen_applied = abs(delta_mg) > 1e-6
        music_gen_delta = delta_mg
        mg_level = "ai" if raw_mg >= cfg_mg["ai_min"] else ("real" if raw_mg <= cfg_mg["real_max"] else "neutral")
        mg["status_label"] = ("整曲 AI 生成特征明显" if mg_level == "ai" else
                              "整曲更接近人类音乐" if mg_level == "real" else "整曲生成属性不确定")
        mg["applicable"] = True
        mg["level"] = mg_level
        mg["adjustment"] = {
            "applied": music_gen_applied,
            "weight": w_mg,
            "model_p_ai_pct": round(raw_mg * 100.0, 2),
            "calibrated_p_pct": round(p_cal * 100.0, 2),
            "logit_delta": round(delta_mg, 4),
            "logit_delta_raw": round(raw_delta, 4),
            "logit_cap": float(cfg_mg["logit_cap"]),
            "delta_pct": round((p_after_music - audio_only_p) * 100.0, 2),
            "p_before_pct": round(audio_only_p * 100.0, 2),
            "p_after_pct": round(p_after_music * 100.0, 2),
            "meaning": "P(AI) 是取证校准分，不是「有罪置信度」；整曲模型读取的是整段混音，仅以 10% logit 权重、±0.40 上限做保守校正，不覆盖逐窗人声证据。",
        }
    else:
        mg["applicable"] = False
        mg["status_label"] = "不适用（非歌曲或时长不足）" if not mg_available else "不适用"
        mg["level"] = "na"
        mg["adjustment"] = {"applied": False, "weight": float(cfg_mg["weight"]), "logit_delta": 0.0, "delta_pct": 0.0,
                            "p_before_pct": round(audio_only_p * 100.0, 2), "p_after_pct": round(p_after_music * 100.0, 2)}
    base["music_gen"] = mg

    # ---------- 声画跨模态一致性：独立辅助维度 + 保守 logit 微调 ----------
    av_sync = base.get("av_sync") or None
    before_av_p = float(fusion["p_ai"])
    av_applied = False
    av_delta = 0.0
    av_dim = None
    if av_sync:
        try:
            from .av_sync import build_av_dimension
            av_dim = build_av_dimension(av_sync)
        except Exception:
            av_dim = None
        if av_sync.get("applicable") and av_sync.get("score") is not None:
            delta = float(av_sync.get("suggested_logit_delta") or 0.0)
            conf_score = float((av_sync.get("confidence") or {}).get("score") or 0.0)
            if abs(delta) > 0.02 and conf_score >= 45.0:
                delta = float(np.clip(delta, -0.40, 0.40))
                fusion["p_ai"] = float(sigmoid(logit(before_av_p) + delta))
                av_applied = True
                av_delta = delta
        av_sync.setdefault("fusion", {})
        av_sync["fusion"].update({
            "applied": av_applied,
            "logit_delta": round(av_delta, 4),
            "p_audio_only_pct": round(audio_only_p * 100.0, 2),
            "p_after_music_pct": round(before_av_p * 100.0, 2),
            "p_before_av_pct": round(before_av_p * 100.0, 2),
            "p_after_av_pct": round(float(fusion["p_ai"]) * 100.0, 2),
            "confidence_gate": 45.0,
            "note": ("声画一致性作为独立辅助维度：仅当声画指数偏离 50 超过 6 分且置信度 ≥45 时，才以 logit 空间权重 0.35 调整综合分，"
                     "并截断在 ±0.40 logit（约 ±4 个百分点以内）；不适用或证据混合时不调整。"),
        })
        base["av_sync"] = av_sync
        if av_dim is not None:
            dimensions = list(dimensions) + [av_dim]

    # ---------- v1.9 跨源强一致证据下限（仅歌曲，补偿旧融合对强 AI 证据的稀释） ----------
    before_floor_pct = float(fusion["p_ai"]) * 100.0
    after_av_p = float(fusion["p_ai"])
    consensus_cal = _evaluate_song_consensus_floor(dual_view, mg, content_type, duration, before_floor_pct)
    if consensus_cal.get("applied"):
        fusion["p_ai"] = float(consensus_cal["after_pct"]) / 100.0
    consensus_cal["p_before_floor_pct"] = round(before_floor_pct, 2)
    consensus_cal["p_final_pct"] = round(float(fusion["p_ai"]) * 100.0, 2)
    base["consensus_calibration"] = consensus_cal

    # 置信度：方向一致度（各模型在融合方向上偏离 50% 的程度）+ 判决边际 + 素材质量
    quality_rel = float(quality.get("reliability", 80)) / 100.0
    if active_ps:
        sign = 1.0 if fusion["p_ai"] >= 0.5 else -1.0
        directional = [sigmoid(sign * logit(p)) for p in active_ps]
        agree = float(np.mean(directional))
    else:
        agree = 0.5
    margin = abs(fusion["p_ai"] - 0.5) * 2.0
    base_pts, agree_pts, margin_pts, quality_pts = 24.0, 42.0 * agree, 16.0 * margin, 18.0 * quality_rel
    penalties: list[dict[str, Any]] = []
    if content_type == "song":
        has_sofia = bool(content.get("sofia_available"))
        penalties.append({"label": "歌曲路径（SOFIA 可用，分离域偏移）" if has_sofia else "歌曲路径（缺 SOFIA）", "delta": -10.0 if has_sofia else -18.0})
    if duration < 4.0:
        penalties.append({"label": "时长不足 4 秒", "delta": -8.0})
    conf_unclipped = base_pts + agree_pts + margin_pts + quality_pts + sum(p["delta"] for p in penalties)
    conf_raw = float(np.clip(conf_unclipped, 18, 97))
    conf_label = "高" if conf_raw >= 78 else ("中" if conf_raw >= 58 else "低")
    confidence = {
        "score": round(conf_raw, 1),
        "label": conf_label,
        "agreement": round(agree, 3),
        "margin": round(margin, 3),
        "quality": round(quality_rel, 3),
        "parts": {
            "base_pts": round(base_pts, 1),
            "agreement_pts": round(agree_pts, 1),
            "margin_pts": round(margin_pts, 1),
            "quality_pts": round(quality_pts, 1),
            "penalties": penalties,
            "unclipped": round(conf_unclipped, 1),
            "clipped": round(conf_raw, 1),
        },
    }

    result = dict(base)
    result["models"] = model_results
    result["timeline"] = fusion["timeline"]
    result["music_gen"] = mg
    result["score"] = {
        "p_ai": round(fusion["p_ai"] * 100, 2),
        "p_ai_raw": audio_only_p,
        "p_ai_audio_only": round(audio_only_p * 100, 2),
        "p_ai_after_music": round(p_after_music * 100, 2),
        "p_real": round(100 - fusion["p_ai"] * 100, 2),
        "p_real_audio_only": round(100 - audio_only_p * 100, 2),
        "music_gen_adjustment": {
            "applied": music_gen_applied,
            "weight": float(MUSIC_GEN["weight"]),
            "logit_cap": float(MUSIC_GEN["logit_cap"]),
            "model_p_ai_pct": round(raw_mg * 100, 2) if raw_mg is not None else None,
            "logit_delta": round(music_gen_delta, 4),
            "delta_pct": round((p_after_music - audio_only_p) * 100, 2),
            "p_before_pct": round(audio_only_p * 100, 2),
            "p_after_pct": round(p_after_music * 100, 2),
            "note": "整曲 AI 音乐生成模型作为独立第三视角：歌曲路径且时长 ≥12 s 时，按 0.10 权重把整曲概率与语音/歌声融合 logit 做保守校正，单次调整截断在 ±0.40 logit；它只说明整曲是否有 AI 音乐生成指纹，不等同于人声伪造。",
        },
        "av_adjustment": {
            "applied": av_applied,
            "logit_delta": round(av_delta, 4),
            "delta_pct": round((after_av_p - before_av_p) * 100, 2),
            "p_after_music_pct": round(before_av_p * 100, 2),
            "p_before_av_pct": round(before_av_p * 100, 2),
            "p_after_av_pct": round(after_av_p * 100, 2),
            "av_score": av_sync.get("score") if av_sync else None,
            "av_confidence": (av_sync.get("confidence") or {}).get("score") if av_sync else None,
            "note": "综合 AI 概率先在语音/歌声模型与整曲 AI 音乐生成视角上完成音频级融合，再由声画一致性做上限 ±0.40 logit 的保守调整；p_ai_audio_only 为纯语音/歌声模型（双视角仲裁后）的原始融合分，p_ai_after_music 为叠加整曲视角后的音频分。",
        },
        "consensus_calibration": {
            "applied": bool(consensus_cal.get("applied")),
            "matched": consensus_cal.get("matched"),
            "floor_pct": consensus_cal.get("floor_pct"),
            "before_pct": round(before_floor_pct, 2),
            "after_pct": round(float(fusion["p_ai"]) * 100.0, 2),
            "delta_pct": round((float(fusion["p_ai"]) * 100.0) - before_floor_pct, 2),
            "checks": consensus_cal.get("checks") or {},
            "thresholds": consensus_cal.get("thresholds") or {},
            "note": consensus_cal.get("note") or "",
        },
        "confidence": confidence,
        "weights": fusion["weights"],
        "model_spread_pct": round(spread * 100, 1),
        "partial": fusion["partial"],
        "partial_segments": fusion["partial_segments"],
        "peak_time": fusion["peak_time"],
        "peak_p": fusion["peak_p"],
        "low_time": fusion["low_time"],
        "low_p": fusion["low_p"],
        "high_time": fusion["high_time"],
        "suspicious_fraction": fusion["suspicious_frac"],
        "window_std": fusion["window_std"],
        "conflict": conflict,
        "uncertainty": uncertainty,
        "sensitivity": sensitivity,
    }
    if content_type == "music":
        verdict = compute_verdict(50.0, conf_raw, content_type, conflict, spread * 100.0)
    else:
        verdict = compute_verdict(fusion["p_ai"], conf_raw, content_type, conflict, spread * 100.0)
    result["verdict"] = verdict

    # 维度并入（说话人已在外部加入）
    result["dimensions"] = dimensions
    # 保存概率校准参数供前端展示
    result["calibration"] = {
        "aasist4": {"threshold": -0.8046875, "temperature": 1.05},
        "spectra": {"threshold": -1.0625009, "temperature": 1.10},
    }
    result["explanations"] = build_explanations(result, model_results, dimensions, fusion, quality, content, confidence, dual_view=dual_view)
    annotate_tactical_flaw_result(result)
    result["dual_view"] = dual_view or {"applicable": False, "gate_passed": False, "views": {}}
    result["content"] = content
    result["quality"] = quality
    return result