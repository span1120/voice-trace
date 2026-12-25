"""Articulation / pronunciation dynamics forensics (audio-only, auxiliary).

测的是「咬字动作的时间—频谱动力学」而不是内容：
- 音节节奏：RMS 包络峰间隔的变异系数（真人存在长短句、连读、抢拍/拖拍；合成/对齐唱段可能过度均匀）；
- 元音空间与共振峰运动：LPC F1/F2 散度、相邻帧共振峰速度与快速过渡比例（自然咬字有协同构音与过渡，克隆/拼接可能过度平滑或压缩）；
- 辅音对比度：清音/非浊音段占比与高频摩擦能量（咬字清晰度；Demucs 与伴奏会削弱该线索）。

只输出可解释指标与保守的异常指数，不直接改写综合 AI 概率；高分不等于司法意义的「假唱」。
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np
import librosa
from scipy.signal import find_peaks


def articulation_unavailable(reason: str, *, content_type: str = "song", source: str = "vocals") -> dict[str, Any]:
    return {
        "available": False, "applicable": False, "verdict": "unavailable", "label": "不适用",
        "headline": "发音/咬字动力学检查不可用", "summary": reason, "score": None,
        "components": [], "metrics": {}, "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": []},
        "content_type": content_type, "source": source, "elapsed_seconds": 0.0,
    }


def analyze_articulation(y16: np.ndarray, sr: int = 16000, *, content_type: str = "song", source: str = "vocals") -> dict[str, Any]:
    t0 = time.time()
    y = np.asarray(y16, dtype=np.float32).reshape(-1)
    dur = len(y) / float(sr)
    if dur < 3.0:
        out = articulation_unavailable("有效音频不足 3 秒，无法统计音节与共振峰动力学。", content_type=content_type, source=source)
        out["available"] = True
        out["verdict"] = "not_applicable"
        out["label"] = "不适用（音频过短）"
        return out
    y = y[: int(60 * sr)]
    sr = int(sr)
    hop = 160  # 10 ms @16k
    hop_s = hop / sr

    try:
        from .pitch import _track_f0
        f0, pd, _ = _track_f0(y, sr)
    except Exception as e:  # noqa: BLE001
        return articulation_unavailable(f"F0 提取失败：{type(e).__name__}: {e}", content_type=content_type, source=source)

    try:
        from .av_sync import _lpc_formants
        f1, f2 = _lpc_formants(y, sr, hop=hop, win=400, order=12)
    except Exception:
        f1 = np.full(len(pd), np.nan)
        f2 = np.full(len(pd), np.nan)

    n = min(len(pd), len(f1), len(f2))
    if n < 80:
        out = articulation_unavailable("有效分析帧不足。", content_type=content_type, source=source)
        out["available"] = True
        out["verdict"] = "not_applicable"
        out["label"] = "不适用（帧数不足）"
        return out
    pd = np.asarray(pd[:n], dtype=np.float64)
    f1 = np.asarray(f1[:n], dtype=np.float64)
    f2 = np.asarray(f2[:n], dtype=np.float64)

    # 10 ms RMS 包络
    rms = librosa.feature.rms(y=y, frame_length=400, hop_length=hop, center=False)[0][:n]
    if len(rms) < n:
        rms = np.pad(rms, (0, n - len(rms)), mode="edge")
    db = 20.0 * np.log10(rms + 1e-8)
    floor = float(np.percentile(db, 10))
    active = db > floor + 6.0
    voiced = (pd >= 0.35) & active
    valid = voiced & np.isfinite(f1) & np.isfinite(f2) & (f1 > 220) & (f1 < 1100) & (f2 > 700) & (f2 < 2800)
    n_valid = int(valid.sum())

    # ---------- ① 音节节奏 ----------
    env = rms / (np.max(rms) + 1e-9)
    ker = np.hanning(9)
    env_s = np.convolve(env, ker / ker.sum(), mode="same")
    pk, _ = find_peaks(env_s, prominence=0.06, distance=12)
    iv = np.diff(pk) * hop_s if len(pk) >= 2 else np.array([], dtype=float)
    iv = iv[(iv > 0.10) & (iv < 1.5)]
    syl_rate = float(len(pk) / max(0.1, min(dur, 60.0)))
    iv_cv = float(np.std(iv) / (np.mean(iv) + 1e-9)) if len(iv) >= 4 else None
    c_syll = 50.0
    if iv_cv is not None and len(iv) >= 8:
        if iv_cv < 0.20:
            c_syll += 14.0
        elif iv_cv < 0.28:
            c_syll += 8.0
        elif iv_cv < 0.36:
            c_syll += 3.0
        elif iv_cv <= 0.90:
            c_syll -= 5.0
        elif iv_cv > 1.25:
            c_syll += 6.0
    c_syll = float(np.clip(c_syll, 5, 95))

    # ---------- ② 元音空间 / 共振峰动力学 ----------
    vowel_disp = None
    spd_med = None
    fast_ratio = None
    if n_valid >= 60:
        F1 = f1[valid]
        F2 = f2[valid]
        cov = np.cov(np.vstack([F1, F2]))
        vowel_disp = float(np.sqrt(max(0.0, float(np.linalg.det(cov)))))
        pairs = valid[:-1] & valid[1:]
        if int(pairs.sum()) >= 30:
            d1 = np.diff(f1)[pairs]
            d2 = np.diff(f2)[pairs]
            sp = np.clip(np.sqrt(d1 * d1 + d2 * d2), 0, 200)
            spd_med = float(np.median(sp))
            fast_ratio = float(np.mean(sp > 25.0))
    c_formant = 50.0
    if vowel_disp is not None and n_valid >= 100:
        if vowel_disp < 45000 and (spd_med is not None and spd_med < 35):
            c_formant += 16.0
        elif vowel_disp < 45000:
            c_formant += 12.0
        elif vowel_disp < 55000:
            c_formant += 6.0
        elif vowel_disp > 75000 and fast_ratio is not None and fast_ratio > 0.65:
            c_formant -= 6.0
    if spd_med is not None and fast_ratio is not None and spd_med < 40 and fast_ratio < 0.55 and n_valid >= 100:
        c_formant += 6.0
    c_formant = float(np.clip(c_formant, 5, 95))

    # ---------- ③ 辅音对比度（清音/高频摩擦） ----------
    unv = active & (pd < 0.35)
    n_unv = int(unv.sum())
    cons_ratio = float(n_unv / max(1, int(active.sum()))) if int(active.sum()) > 0 else None
    cons_centroid = None
    cons_hf_ratio = None
    c_cons = 50.0
    if n_unv >= 12:
        S = np.abs(librosa.stft(y, n_fft=512, hop_length=hop))
        nS = min(S.shape[1], n)
        S = S[:, :nS]
        unv2 = unv[:nS]
        if int(unv2.sum()) >= 8:
            freqs = np.fft.rfftfreq(512, 1.0 / sr)
            ps = np.mean(S[:, unv2] ** 2, axis=1)
            tot = float(ps.sum()) + 1e-12
            cons_centroid = float((freqs * ps).sum() / tot)
            cons_hf_ratio = float(ps[(freqs >= 2000) & (freqs <= 7000)].sum() / tot)
    if cons_ratio is not None:
        if cons_ratio < 0.015:
            c_cons += 14.0
        elif cons_ratio < 0.03:
            c_cons += 8.0
        elif cons_ratio < 0.045:
            c_cons += 4.0
        elif cons_ratio >= 0.10:
            c_cons -= 6.0
    if cons_centroid is not None and cons_centroid < 1500 and n_unv >= 12:
        c_cons += 4.0
    c_cons = float(np.clip(c_cons, 5, 95))

    weights = [("syllable_dynamics", "音节节奏连续性", 0.35), ("formant_dynamics", "元音空间与共振峰运动", 0.35), ("consonant_contrast", "辅音/清浊咬字对比", 0.30)]
    raw = {"syllable_dynamics": c_syll, "formant_dynamics": c_formant, "consonant_contrast": c_cons}
    score = float(np.clip(0.35 * c_syll + 0.35 * c_formant + 0.30 * c_cons, 5, 95))

    comps: list[dict[str, Any]] = []
    for key, name, w in weights:
        val = float(raw[key])
        lvl = "ai" if val >= 58 else ("real" if val <= 42 else "neutral")
        if key == "syllable_dynamics":
            hl = ("音节间隔高度均匀（近似节拍器）" if val >= 64 else
                  "音节节奏偏均匀" if val >= 56 else
                  "音节间隔有自然波动" if val <= 45 else "音节节奏处于常见范围")
            detail = (f"检测到 {len(pk)} 个能量峰（约 {syl_rate:.2f} 个/秒），{len(iv)} 个有效音节间隔，"
                      f"间隔变异系数 CV={('—' if iv_cv is None else f'{iv_cv:.2f}')}。CV 过低说明每个字/音的时值过于一致；"
                      "真人会因呼吸、连读、情绪与抢拖拍产生弹性。")
        elif key == "formant_dynamics":
            hl = ("元音空间压缩且共振峰运动过平滑" if val >= 64 else
                  "元音/共振峰动态偏单一" if val >= 56 else
                  "元音空间与过渡较丰富" if val <= 44 else "元音/共振峰动态处于常见范围")
            detail = (f"有效浊音共振峰帧 {n_valid}，F1–F2 离散度 {('—' if vowel_disp is None else f'{vowel_disp:,.0f}')} Hz，"
                      f"相邻帧共振峰速度中位数 {('—' if spd_med is None else f'{spd_med:.1f}')} Hz/10ms，"
                      f"快速过渡（>25 Hz/10ms）占 {('—' if fast_ratio is None else f'{fast_ratio * 100:.0f}%')}。"
                      "自然咬字在辅音—元音交界会出现较快的共振峰滑动和协同构音欠冲；过平滑或过窄可能提示拼接/合成。")
        else:
            hl = ("几乎检测不到清辅音/咬字摩擦" if val >= 64 else
                  "辅音对比度偏弱" if val >= 56 else
                  "清浊辅音对比度较明显" if val <= 44 else "辅音对比度处于常见范围")
            detail = (f"非浊音活跃帧占比 {('—' if cons_ratio is None else f'{cons_ratio * 100:.1f}%')}，"
                      f"清音段谱质心 {('—' if cons_centroid is None else f'{cons_centroid:.0f} Hz')}，"
                      f"2–7 kHz 高频占比 {('—' if cons_hf_ratio is None else f'{cons_hf_ratio * 100:.0f}%')}。"
                      "真人咬字的 b/p/t/k/s/sh 等会带来短促宽带噪声与清浊交替；AI 歌声/Demucs 可能弱化。仅作弱旁证。")
        comps.append({"key": key, "name": name, "weight": w, "score": round(val, 1), "weighted": round(val * w, 1),
                      "level": lvl, "headline": hl, "detail": detail})

    if score >= 62:
        verdict, label, headline = "suspicious", "咬字动力学异常", "发音/咬字动力学存在异常，提示咬字可能过度均匀或合成化"
    elif score >= 54:
        verdict, label, headline = "weak", "咬字动力学弱疑点", "发音/咬字动力学存在弱疑点"
    elif score <= 44:
        verdict, label, headline = "natural", "咬字动力学自然", "发音/咬字动力学呈现自然变化"
    else:
        verdict, label, headline = "normal", "咬字动力学常见", "发音/咬字动力学处于常见范围"

    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    for c in comps:
        st = round(abs(c["score"] - 50.0) / 50.0, 2)
        item = {"title": f"{c['name']}：{c['headline']}", "detail": c["detail"], "strength": st, "key": c["key"]}
        if c["score"] >= 58:
            for_ai.append(item)
        elif c["score"] <= 42:
            for_real.append(item)
    if c_formant >= 62 and c_cons >= 58:
        for_ai.append({
            "title": "组合线索：共振峰运动偏平滑 + 辅音对比度偏低",
            "detail": "元音空间/共振峰过渡与清辅音噪声同时偏弱，听感上容易表现为「字头不清、过渡很滑」；"
                      "这与歌声克隆的声码器平滑、去噪/分离过强或强后期有关，需排除 Demucs 分离损伤与低码率转码。",
            "strength": 0.58, "key": "formant_consonant_combo",
        })
    if c_syll >= 62 and c_formant >= 58:
        for_ai.append({
            "title": "组合线索：音节时值过度均匀 + 元音动态单一",
            "detail": "音节间隔接近等时、同时共振峰/元音变化偏少，提示可能是按固定节拍逐字合成或强量化，但电子编曲/说唱/儿歌也能出现类似节奏。",
            "strength": 0.52, "key": "syllable_formant_combo",
        })
    for_ai.sort(key=lambda x: x["strength"], reverse=True)
    for_real.sort(key=lambda x: x["strength"], reverse=True)

    summary = (
        f"音节约 {syl_rate:.2f} 个/秒，音节间隔 CV={('—' if iv_cv is None else f'{iv_cv:.2f}')}；"
        f"元音空间离散度 {('—' if vowel_disp is None else f'{vowel_disp:,.0f}')} Hz，"
        f"共振峰速度中位数 {('—' if spd_med is None else f'{spd_med:.1f}')} Hz/10ms；"
        f"清音活跃帧占比 {('—' if cons_ratio is None else f'{cons_ratio * 100:.1f}%')}。"
        + ("咬字动力学达到异常阈值，提示过度均匀/平滑或辅音缺失，仅作旁证，需人工听审字头与连读。"
           if verdict == "suspicious" else
           "存在咬字动力学弱疑点，建议结合听感与清晰原始录音复核。"
           if verdict == "weak" else
           "未达到咬字动力学异常阈值；这不等于证明真人演唱或自然咬字。")
    )
    metrics = {
        "analysis_seconds": round(min(dur, 60.0), 2),
        "syllable_peaks": int(len(pk)), "syllable_rate_hz": round(syl_rate, 2),
        "syllable_intervals": int(len(iv)),
        "syllable_interval_cv": None if iv_cv is None else round(iv_cv, 3),
        "valid_formant_frames": n_valid,
        "vowel_space_dispersion_hz": None if vowel_disp is None else round(vowel_disp, 1),
        "formant_speed_median_hz_per_10ms": None if spd_med is None else round(spd_med, 2),
        "formant_fast_transition_ratio": None if fast_ratio is None else round(fast_ratio, 3),
        "unvoiced_active_ratio": None if cons_ratio is None else round(cons_ratio, 4),
        "unvoiced_centroid_hz": None if cons_centroid is None else round(cons_centroid, 1),
        "unvoiced_hf_ratio": None if cons_hf_ratio is None else round(cons_hf_ratio, 3),
        "note": "咬字/发音动力学是启发式旁证，不直接改写综合 AI 概率；Demucs、伴奏掩蔽、混响与低码率会显著影响共振峰和清音指标。",
    }
    metrics_cards = [
        {"label": "音节节奏", "value": f"{syl_rate:.2f} 个/秒 · CV={('—' if iv_cv is None else f'{iv_cv:.2f}')}",
         "hint": f"{len(pk)} 个能量峰 / {len(iv)} 个间隔（0.1–1.5 s）"},
        {"label": "元音空间", "value": ("—" if vowel_disp is None else f"{vowel_disp:,.0f} Hz"),
         "hint": f"F1–F2 协方差离散度 · {n_valid} 个有效共振峰帧"},
        {"label": "共振峰运动", "value": ("—" if spd_med is None else f"{spd_med:.1f} Hz/10ms"),
         "hint": f"快速过渡占比 {('—' if fast_ratio is None else f'{fast_ratio * 100:.0f}%')}（>25 Hz/10ms）"},
        {"label": "辅音对比度", "value": ("—" if cons_ratio is None else f"{cons_ratio * 100:.1f}% 非浊音"),
         "hint": f"清音谱质心 {('—' if cons_centroid is None else f'{cons_centroid:.0f} Hz')} · 高频占比 {('—' if cons_hf_ratio is None else f'{cons_hf_ratio * 100:.0f}%')}"},
    ]
    caveats = [
        "咬字动力学只描述音节时值、共振峰过渡与清音对比度，不能识别唱的具体字词或判断是否「跟原唱一模一样」；真正的逐字咬字比对需要原唱参考音轨/歌词对齐。",
        "Demucs 分离、混响、伴奏掩蔽、低码率转码会抹平辅音与共振峰过渡；清音占比低不等于假唱，也可能是录音/分离造成。",
        "电子舞曲、说唱、儿歌、强量化编曲天然音节均匀；慢歌、气声唱法与连音会降低辅音对比度，因此本模块只给保守旁证、不进入概率融合。",
        "元音空间用 F1/F2 协方差离散度近似，未按说话人声道长度归一；不同性别/声部/麦克风会改变绝对数值。",
        "阈值基于声学语音学常识与本机少量样本的工程校准，尚未在带真值的多歌手咬字数据集上验证。",
    ]
    return {
        "available": True, "applicable": True, "verdict": verdict, "label": label,
        "headline": headline, "summary": summary, "score": round(score, 1),
        "components": comps, "metrics": metrics, "metrics_cards": metrics_cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "content_type": content_type, "source": source, "elapsed_seconds": round(time.time() - t0, 2),
    }