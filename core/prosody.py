"""Prosody & resonance-placement dynamics forensics (audio-only, auxiliary).

三件事，都是「可测的声学动力学」而不是情绪/语义识别：
1) 语气动态与短时反差（32%）：0.4 s 平滑状态之间 0.35–1.0 s 内的音高 / 响度 / 明亮度大摆动次数与幅度。
   真人也会夸张反差，因此只作描述 + 极保守加分，并与「换声区音色锁定」联动时才加重。
2) 短时共鸣位置跳变候选（33%）：连续浊音、F0 基本不变（±1 半音）时，150 ms 前后
   MFCC(2–12) 谱包络与谱质心同时突然换位。正常换元音/辅音也会触发，所以只把
   高密度（≥20–30 次/分钟）或极大跳变视为弱疑点，并在局限中明确说明不是「人类发不出」的证明。
3) 高低音换声区音色锁定（35%）：把浊音帧按音高分低/中/高三段，比较低—高、低—中、中—高
   的 MFCC 音色距离，以及高音区相对低音区的谱质心（明亮度）变化。人类换声区常伴随
   共鸣/明亮度/音色变化；若音域 ≥7 半音而高低音色距离很小、高音甚至更暗或亮度几乎不变，
   像「同一音色模板按音高拉伸」，是本模块的主要可解释旁证。

只输出可解释指标与保守异常指数，不直接改写综合 AI 概率；高分不等于司法意义的「假唱」。
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np
import librosa


def prosody_unavailable(reason: str, *, content_type: str = "song", source: str = "vocals") -> dict[str, Any]:
    return {
        "available": False, "applicable": False, "verdict": "unavailable", "label": "不适用",
        "headline": "语气与共鸣动力学检查不可用", "summary": reason, "score": None,
        "components": [], "metrics": {}, "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": []},
        "content_type": content_type, "source": source, "elapsed_seconds": 0.0,
    }


def _safe_median(a: np.ndarray) -> float | None:
    a = np.asarray(a, dtype=float)
    a = a[np.isfinite(a)]
    return float(np.median(a)) if len(a) else None


def analyze_prosody(y16: np.ndarray, sr: int = 16000, *, content_type: str = "song", source: str = "vocals") -> dict[str, Any]:
    t0 = time.time()
    y = np.asarray(y16, dtype=np.float32).reshape(-1)
    dur = len(y) / float(sr)
    if dur < 3.0:
        out = prosody_unavailable("有效音频不足 3 秒，无法统计语气动态与换声区音色。", content_type=content_type, source=source)
        out["available"] = True
        out["verdict"] = "not_applicable"
        out["label"] = "不适用（音频过短）"
        return out
    y = y[: int(60 * sr)]
    sr = int(sr)
    hop = 160  # 10 ms @16k
    hop_s = hop / sr

    try:
        from .pitch import _track_f0, _smooth_midi
    except Exception as e:  # noqa: BLE001
        return prosody_unavailable(f"音高跟踪模块不可用：{type(e).__name__}: {e}", content_type=content_type, source=source)

    try:
        f0, pd, _ = _track_f0(y, sr)
    except Exception as e:  # noqa: BLE001
        return prosody_unavailable(f"F0 提取失败：{type(e).__name__}: {e}", content_type=content_type, source=source)

    # 10 ms 网格：RMS / dB / STFT 幅度 / 谱质心 / MFCC(2–12)
    rms = librosa.feature.rms(y=y, frame_length=400, hop_length=hop, center=True)[0]
    db = 20.0 * np.log10(np.maximum(rms, 1e-6))
    S = np.abs(librosa.stft(y, n_fft=512, hop_length=hop, center=True))
    freqs = librosa.fft_frequencies(sr=sr, n_fft=512)
    cent = (S * freqs[:, None]).sum(axis=0) / np.maximum(S.sum(axis=0), 1e-9)
    mel = librosa.feature.melspectrogram(S=S ** 2, sr=sr, n_mels=64, fmin=50.0, fmax=7800.0)
    mfcc = librosa.feature.mfcc(S=librosa.power_to_db(mel + 1e-10), n_mfcc=13)

    n = min(len(db), S.shape[1], len(f0), len(pd), mfcc.shape[1], len(cent))
    if n < 80:
        out = prosody_unavailable("有效分析帧不足。", content_type=content_type, source=source)
        out["available"] = True
        out["verdict"] = "not_applicable"
        out["label"] = "不适用（帧数不足）"
        return out
    db = np.asarray(db[:n], dtype=float)
    cent = np.asarray(cent[:n], dtype=float)
    mfcc = np.asarray(mfcc[:, :n], dtype=float)
    f0 = np.asarray(f0[:n], dtype=float)
    pd = np.asarray(pd[:n], dtype=float)
    rms = np.asarray(rms[:n], dtype=float)

    midi = np.full(n, np.nan)
    okf = np.isfinite(f0) & (f0 > 0)
    midi[okf] = 69.0 + 12.0 * np.log2(f0[okf] / 440.0)
    sm = _smooth_midi(midi)
    gate = rms >= max(0.002, 0.03 * float(np.percentile(rms, 92)))
    voiced = (pd >= 0.35) & np.isfinite(midi) & gate & (midi > 30) & (midi < 105)
    good = voiced & np.isfinite(sm)
    voiced_seconds = float(good.sum() * hop_s)
    if int(good.sum()) < 60 or voiced_seconds < 1.0:
        out = prosody_unavailable("有效浊音帧不足（少于 1 秒），无法评估语气动态与换声区音色。", content_type=content_type, source=source)
        out["available"] = True
        out["verdict"] = "not_applicable"
        out["label"] = "不适用（浊音不足）"
        return out

    dur_min = max(1e-3, min(dur, 60.0) / 60.0)
    v_all = sm[good]
    pitch_range = float(np.percentile(v_all, 95) - np.percentile(v_all, 5)) if len(v_all) >= 30 else None

    # ============================================================
    # ① 语气动态与短时反差（描述性为主，极保守）
    # ============================================================
    win, stepw = 40, 20  # 0.4 s window / 0.2 s step
    states: list[dict[str, float]] = []
    for s in range(0, n - win + 1, stepw):
        gi = good[s:s + win]
        if int(gi.sum()) < 12:
            continue
        states.append({
            "t": float((s + win / 2) * hop_s),
            "midi": float(np.median(sm[s:s + win][gi])),
            "db": float(np.median(db[s:s + win][gi])),
            "cent": float(np.median(cent[s:s + win][gi])),
        })

    contrast_events = 0
    max_swing_st = max_swing_db = max_swing_oct = None
    contrast_times: list[float] = []
    if len(states) >= 3:
        pairs: list[tuple[float, float, float, float]] = []
        max_st = max_db = max_oct = 0.0
        for i in range(len(states)):
            for j in range(i + 1, len(states)):
                dt = states[j]["t"] - states[i]["t"]
                if dt > 1.0:
                    break
                if dt < 0.35:
                    continue
                dm = abs(states[j]["midi"] - states[i]["midi"])
                dd = abs(states[j]["db"] - states[i]["db"])
                dc = abs(np.log2(max(states[j]["cent"], 50.0) / max(states[i]["cent"], 50.0)))
                max_st = max(max_st, dm)
                max_db = max(max_db, dd)
                max_oct = max(max_oct, dc)
                # 极端反差：音高 ≥8 半音、或响度 ≥12 dB、或明亮度 ≥1 八度
                if dm >= 8.0 or dd >= 12.0 or dc >= 1.0:
                    pairs.append((states[i]["t"], dm, dd, dc))
        max_swing_st = float(max_st)
        max_swing_db = float(max_db)
        max_swing_oct = float(max_oct)
        last_t = -99.0
        for p in pairs:
            if p[0] - last_t > 1.0:
                contrast_events += 1
                contrast_times.append(round(p[0], 2))
            last_t = p[0]
    contrast_rate = float(contrast_events / dur_min) if len(states) >= 3 else None

    # 1 秒滚动动态范围（中位）：描述语气起伏的总体幅度，不单独判 AI
    f0r: list[float] = []
    dbr: list[float] = []
    ctr: list[float] = []
    for s in range(0, max(0, n - 50), 25):
        gi = good[s:s + 50]
        if int(gi.sum()) < 20:
            continue
        seg = sm[s:s + 50][gi]
        f0r.append(float(np.percentile(seg, 95) - np.percentile(seg, 5)))
        seg_db = db[s:s + 50][gi]
        dbr.append(float(np.percentile(seg_db, 95) - np.percentile(seg_db, 5)))
        seg_c = np.log2(np.maximum(cent[s:s + 50][gi], 50.0))
        ctr.append(float(np.percentile(seg_c, 95) - np.percentile(seg_c, 5)))
    med_roll_st = _safe_median(np.array(f0r))
    med_roll_db = _safe_median(np.array(dbr))
    med_roll_oct = _safe_median(np.array(ctr))

    c_contrast = 50.0
    if contrast_rate is not None:
        if contrast_rate >= 40.0:
            c_contrast += 6.0
        elif contrast_rate >= 30.0:
            c_contrast += 3.0
    if max_swing_st is not None and max_swing_db is not None:
        if (max_swing_st >= 12.0 and max_swing_db >= 20.0) or max_swing_db >= 30.0:
            c_contrast += 3.0
    c_contrast = float(np.clip(c_contrast, 5, 95))

    # ============================================================
    # ② 短时共鸣位置跳变候选（150 ms 前后谱包络 + 谱质心，F0 需稳定）
    # ============================================================
    mf = mfcc[2:13, :].T  # (n, 11)
    mu = mf[good].mean(axis=0)
    sd = mf[good].std(axis=0) + 1e-6
    zn = (mf - mu) / sd
    W = 15  # 150 ms
    raw_events: list[tuple[float, float, float, float]] = []
    if n > 2 * W + 4 and int(good.sum()) >= 100:
        for i in range(W, n - W, 2):
            if not bool(good[i - W:i + W].all()):
                continue
            f0a = float(np.median(sm[i - W:i]))
            f0b = float(np.median(sm[i:i + W]))
            if abs(f0a - f0b) > 1.0:
                continue
            d = float(np.linalg.norm(zn[i - W:i].mean(axis=0) - zn[i:i + W].mean(axis=0)) / np.sqrt(11.0))
            c = float(np.log2(np.median(cent[i:i + W]) / max(50.0, float(np.median(cent[i - W:i])))))
            if d >= 1.0 and abs(c) >= 0.30:
                raw_events.append((float(i * hop_s), d, c, float(f0a)))
    breaks: list[tuple[float, float, float, float]] = []
    for e in raw_events:
        if breaks and e[0] - breaks[-1][0] <= 0.8:
            if e[1] + abs(e[2]) > breaks[-1][1] + abs(breaks[-1][2]):
                breaks[-1] = e
        else:
            breaks.append(e)
    break_rate = float(len(breaks) / dur_min) if n > 2 * W + 4 else None
    max_break_d = max((e[1] for e in breaks), default=None)
    max_break_oct = max((abs(e[2]) for e in breaks), default=None)

    c_break = 50.0
    if break_rate is not None:
        if break_rate >= 30.0:
            c_break += 18.0
        elif break_rate >= 20.0:
            c_break += 12.0
        elif break_rate >= 14.0:
            c_break += 6.0
    if max_break_d is not None and max_break_oct is not None:
        if max_break_d >= 1.60 and max_break_oct >= 0.80:
            c_break += 8.0
        elif max_break_d >= 1.45 and max_break_oct >= 0.50:
            c_break += 4.0
    c_break = float(np.clip(c_break, 5, 95))

    # ============================================================
    # ③ 高低音换声区音色锁定
    # ============================================================
    d_lh = d_lm = d_mh = None
    cent_lo = cent_hi = cent_oct = None
    bands_ok = False
    n_low = n_mid = n_high = 0
    c_lock = 50.0
    if pitch_range is not None and pitch_range >= 7.0 and len(v_all) >= 120:
        qlo, qhi = np.percentile(v_all, [20, 80])
        qml, qmh = np.percentile(v_all, [35, 65])
        low = v_all <= qlo
        high = v_all >= qhi
        mid = (v_all >= qml) & (v_all <= qmh)
        n_low, n_mid, n_high = int(low.sum()), int(mid.sum()), int(high.sum())
        if n_low >= 25 and n_high >= 25 and n_mid >= 30:
            mf_good = mf[good]

            def _dgrp(m1: np.ndarray, m2: np.ndarray) -> float:
                a = mf_good[m1]
                b = mf_good[m2]
                pooled = np.sqrt((a.var(axis=0) + b.var(axis=0)) / 2.0 + 1e-6)
                return float(np.mean(np.abs(b.mean(axis=0) - a.mean(axis=0)) / pooled))

            d_lh = _dgrp(low, high)
            d_lm = _dgrp(low, mid)
            d_mh = _dgrp(mid, high)
            cent_lo = float(np.median(cent[good][low]))
            cent_hi = float(np.median(cent[good][high]))
            cent_oct = float(np.log2(max(cent_hi, 50.0) / max(cent_lo, 50.0)))
            bands_ok = True
            if d_lh <= 0.86:
                c_lock += 18.0
            elif d_lh <= 0.95:
                c_lock += 10.0
            elif d_lh <= 1.05:
                c_lock += 6.0
            elif d_lh >= 1.30:
                c_lock -= 6.0
            if cent_oct <= 0.10:
                c_lock += 12.0
            elif cent_oct <= 0.35:
                c_lock += 8.0
            elif cent_oct >= 0.85:
                c_lock -= 6.0
            if d_lh <= 1.05 and cent_oct <= 0.35:
                c_lock += 6.0
            c_lock = float(np.clip(c_lock, 5, 95))

    # 组合线索：短时大反差/共鸣跳变 + 换声区锁定
    contrast_lock_combo = bool(
        bands_ok and c_lock >= 62.0 and contrast_rate is not None and contrast_rate >= 25.0
    )
    break_lock_combo = bool(
        bands_ok and c_lock >= 62.0 and c_break >= 56.0
    )
    if contrast_lock_combo:
        c_contrast = float(np.clip(c_contrast + 8.0, 5, 95))

    weights = [
        ("prosody_contrast", "语气动态与短时反差", 0.32),
        ("resonance_break", "短时共鸣位置跳变候选", 0.33),
        ("register_timbre_lock", "高低音换声区音色锁定", 0.35),
    ]
    raw = {"prosody_contrast": c_contrast, "resonance_break": c_break, "register_timbre_lock": c_lock}
    score = float(np.clip(0.32 * c_contrast + 0.33 * c_break + 0.35 * c_lock, 5, 95))

    comps: list[dict[str, Any]] = []
    for key, name, w in weights:
        val = float(raw[key])
        lvl = "ai" if val >= 58 else ("real" if val <= 42 else "neutral")
        if key == "prosody_contrast":
            if contrast_rate is None:
                hl = "有效状态不足，短时反差未评估"
                detail = "有效 0.4 s 浊音状态少于 3 个，无法比较 1 秒内语气摆动；本分项按中性 50 处理。"
            elif val >= 62:
                hl = "短时语气反差极大，且与换声区音色锁定同时出现"
                detail = (f"1 秒内达到极端摆动的窗口组约 {contrast_rate:.1f} 次/分钟；最大 1 秒摆动：音高 {max_swing_st:.1f} 半音、"
                          f"响度 {max_swing_db:.1f} dB、明亮度 {max_swing_oct:.2f} 八度。"
                          "真人也能做出夸张反差，单看幅度不能定性；异常在于同时缺乏换声区音色变化（见后两项）。")
            elif val >= 56:
                hl = "短时语气反差偏大"
                detail = (f"1 秒内达到极端摆动的窗口组约 {contrast_rate:.1f} 次/分钟（最大 1 秒：Δ音高 {max_swing_st:.1f} 半音 / "
                          f"Δ响度 {max_swing_db:.1f} dB / Δ亮度 {max_swing_oct:.2f} 八度）。夸张唱法、戏剧化直播也会出现；仅作弱旁证。")
            else:
                hl = "短时语气反差处于常见范围" if contrast_rate is not None else "短时语气反差未评估"
                detail = ((f"1 秒内极端摆动约 {contrast_rate:.1f} 次/分钟；最大 1 秒摆动 Δ音高 {max_swing_st:.1f} 半音 / "
                           f"Δ响度 {max_swing_db:.1f} dB / Δ亮度 {max_swing_oct:.2f} 八度。"
                           "真人或 AI 都可能平静或夸张，本项只作为描述性上下文，不单独加分。") if contrast_rate is not None else detail)
        elif key == "resonance_break":
            if break_rate is None:
                hl = "有效浊音连续段不足，共鸣跳变未评估"
                detail = "需要连续浊音段（前后各 150 ms 均浊音且 F0 稳定）才计算；本分项按中性 50 处理。"
            elif val >= 62:
                hl = "短时共鸣/音色位置跳变候选偏密集"
                detail = (f"检出 {len(breaks)} 次「F0 稳定但 150 ms 前后 MFCC 谱包络与谱质心同时突变」候选（{break_rate:.1f} 次/分钟）；"
                          f"最大 MFCC 距离 {max_break_d:.2f}、伴随谱质心变化 {max_break_oct:.2f} 八度。"
                          "换元音/塞音爆破也会产生谱变化，需结合时间点听审；只有高密度或极大跳变才计分。")
            elif val >= 56:
                hl = "短时共鸣/音色位置跳变候选略多"
                detail = (f"检出 {len(breaks)} 次候选（{break_rate:.1f} 次/分钟），最大 MFCC 距离 {max_break_d:.2f}、"
                          f"谱质心变化 {max_break_oct:.2f} 八度。可能来自正常换字/换元音或分离伪影，只作弱旁证。")
            else:
                hl = "短时共鸣位置较连续" if break_rate is not None else "共鸣跳变未评估"
                detail = (f"检出 {len(breaks)} 次候选（{break_rate:.1f} 次/分钟），最大 MFCC 距离 {('—' if max_break_d is None else f'{max_break_d:.2f}')}。"
                          "该指标只捕捉「F0 稳定时音色包络突变」，不识别元音；常见密度不代表没有 AI 痕迹。")
        else:
            if not bands_ok:
                hl = "音域不足 7 半音，未评估换声区音色锁定"
                detail = (f"有效音域（P95–P5）约 {('—' if pitch_range is None else f'{pitch_range:.1f}')} 半音，"
                          "不足以比较低/中/高三个音区；本分项按中性 50 处理。")
            elif val >= 62:
                hl = "高音区仍像同一音色模板：音色距离小、亮度几乎不随音高上升"
                if cent_oct <= 0.10:
                    bright_txt = "高音区甚至不比低音区更亮"
                else:
                    bright_txt = "高音区亮度提升很小"
                detail = (f"音域 {pitch_range:.1f} 半音；低—高音区 MFCC 音色距离 {d_lh:.2f}（低—中 {d_lm:.2f} / 中—高 {d_mh:.2f}），"
                          f"高/低音区谱质心中位 {cent_lo:.0f} → {cent_hi:.0f} Hz（{cent_oct:+.2f} 八度，{bright_txt}）。"
                          "人类换声区通常伴随共鸣位置、明亮度或音色变化；数值越低、亮度越不变，越像同一音色嵌入按音高拉伸。")
            elif val >= 56:
                hl = "换声区音色偏统一，亮度变化偏小"
                detail = (f"音域 {pitch_range:.1f} 半音；低—高音色距离 {d_lh:.2f}，高/低音区谱质心 {cent_lo:.0f} → {cent_hi:.0f} Hz"
                          f"（{cent_oct:+.2f} 八度）。训练有素的歌手可以保持统一音色，本项只作弱旁证。")
            elif val <= 42:
                hl = "高低音区的音色与明亮度随音区自然变化"
                detail = (f"音域 {pitch_range:.1f} 半音；低—高音色距离 {d_lh:.2f}，高/低音区谱质心 {cent_lo:.0f} → {cent_hi:.0f} Hz"
                          f"（{cent_oct:+.2f} 八度），未呈现「同一模板锁定」。")
            else:
                hl = "换声区音色变化处于常见范围"
                detail = (f"音域 {pitch_range:.1f} 半音；低—高音色距离 {d_lh:.2f}（低—中 {d_lm:.2f} / 中—高 {d_mh:.2f}），"
                          f"高/低音区谱质心 {cent_lo:.0f} → {cent_hi:.0f} Hz（{cent_oct:+.2f} 八度）。")
        comps.append({"key": key, "name": name, "weight": w, "score": round(val, 1), "weighted": round(val * w, 1),
                      "level": lvl, "headline": hl, "detail": detail})

    if score >= 62:
        verdict, label, headline = "suspicious", "语气与共鸣异常", "语气/共鸣动力学存在异常，提示「夸张反差但音区音色不换」或短时共鸣跳变偏密"
    elif score >= 54:
        verdict, label, headline = "weak", "语气与共鸣弱疑点", "语气与共鸣动力学存在弱疑点"
    elif score <= 44:
        verdict, label, headline = "natural", "语气与共鸣自然", "语气动态与换声区音色变化较自然"
    else:
        verdict, label, headline = "normal", "语气与共鸣常见", "语气与共鸣动力学处于常见范围"

    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    for c in comps:
        st = round(abs(c["score"] - 50.0) / 50.0, 2)
        item = {"title": f"{c['name']}：{c['headline']}", "detail": c["detail"], "strength": st, "key": c["key"]}
        if c["score"] >= 58:
            for_ai.append(item)
        elif c["score"] <= 42:
            for_real.append(item)
    if contrast_lock_combo:
        for_ai.append({
            "title": "组合线索：短时语气大反差 + 换声区音色高度锁定",
            "detail": (f"1 秒内极端摆动约 {contrast_rate:.1f} 次/分钟（最大 1 秒 Δ音高 {max_swing_st:.1f} 半音 / Δ响度 {max_swing_db:.1f} dB / "
                       f"Δ亮度 {max_swing_oct:.2f} 八度），但低—高音区音色距离仅 {d_lh:.2f}、亮度变化 {cent_oct:+.2f} 八度。"
                       "人类在做大幅度语气反差时通常会调动不同共鸣/用力方式；同一音色模板却纹丝不动更像声学拼接或音色嵌入固定，"
                       "但强修音、混响和训练有素的歌手也可能部分呈现。"),
            "strength": 0.58, "key": "contrast_register_lock_combo",
        })
    if break_lock_combo:
        for_ai.append({
            "title": "组合线索：换声区音色锁定 + 短时共鸣/音色跳变候选偏密",
            "detail": (f"低—高音区音色距离 {d_lh:.2f}、高/低音谱质心 {cent_oct:+.2f} 八度，同时 F0 稳定条件下 150 ms 音色/亮度跳变候选 "
                       f"{break_rate:.1f} 次/分钟（最大 MFCC 距离 {max_break_d:.2f}、亮度变化 {max_break_oct:.2f} 八度）。"
                       "两项叠加提示音色既被锁在同一模板、局部又发生非连续切换，需按候选时间点听审排除换字/换元音和 Demucs 伪影。"),
            "strength": 0.56, "key": "break_register_lock_combo",
        })
    for_ai.sort(key=lambda x: x["strength"], reverse=True)
    for_real.sort(key=lambda x: x["strength"], reverse=True)

    summary = (
        f"1 秒内极端语气摆动约 {('—' if contrast_rate is None else f'{contrast_rate:.1f}')} 次/分钟；"
        f"F0 稳定时短时共鸣跳变候选 {('—' if break_rate is None else f'{break_rate:.1f}')} 次/分钟；"
        + (f"低—高音区音色距离 {d_lh:.2f}、高/低音亮度变化 {cent_oct:+.2f} 八度（音域 {pitch_range:.1f} 半音）。"
           if bands_ok else f"有效音域 {('—' if pitch_range is None else f'{pitch_range:.1f}')} 半音，换声区锁定未评估。")
        + ("语气/共鸣动力学达到异常阈值，提示「夸张反差但音区音色不换」或短时共鸣跳变偏密；仅作旁证，需人工听审。"
           if verdict == "suspicious" else
           "存在语气/共鸣动力学弱疑点，建议结合候选时间点听审复核。"
           if verdict == "weak" else
           "未达到语气/共鸣异常阈值；这不等于证明真人或自然演唱。")
    )
    metrics = {
        "analysis_seconds": round(min(dur, 60.0), 2),
        "voiced_seconds": round(voiced_seconds, 2),
        "voiced_frames": int(good.sum()),
        "pitch_range_semitones": None if pitch_range is None else round(pitch_range, 2),
        "contrast_events": int(contrast_events),
        "contrast_rate_per_min": None if contrast_rate is None else round(contrast_rate, 2),
        "contrast_event_times": contrast_times[:8],
        "max_short_swing_semitones": None if max_swing_st is None else round(max_swing_st, 2),
        "max_short_swing_db": None if max_swing_db is None else round(max_swing_db, 2),
        "max_short_swing_brightness_oct": None if max_swing_oct is None else round(max_swing_oct, 2),
        "rolling_median_pitch_range_st": None if med_roll_st is None else round(med_roll_st, 2),
        "rolling_median_db_range_db": None if med_roll_db is None else round(med_roll_db, 2),
        "rolling_median_brightness_range_oct": None if med_roll_oct is None else round(med_roll_oct, 2),
        "resonance_break_events": int(len(breaks)),
        "resonance_break_rate_per_min": None if break_rate is None else round(break_rate, 2),
        "resonance_break_max_mfcc_dist": None if max_break_d is None else round(max_break_d, 2),
        "resonance_break_max_centroid_oct": None if max_break_oct is None else round(max_break_oct, 2),
        "resonance_break_times": [
            {"time": round(float(e[0]), 2), "mfcc_dist": round(float(e[1]), 2),
             "centroid_oct": round(float(e[2]), 2), "f0_midi": round(float(e[3]), 2)}
            for e in sorted(breaks, key=lambda x: x[0])[:8]
        ],
        "register_range_sufficient": bool(bands_ok),
        "register_frames": {"low": n_low, "mid": n_mid, "high": n_high},
        "register_mfcc_dist_lo_hi": None if d_lh is None else round(d_lh, 3),
        "register_mfcc_dist_lo_mid": None if d_lm is None else round(d_lm, 3),
        "register_mfcc_dist_mid_hi": None if d_mh is None else round(d_mh, 3),
        "register_centroid_lo_hz": None if cent_lo is None else round(cent_lo, 1),
        "register_centroid_hi_hz": None if cent_hi is None else round(cent_hi, 1),
        "register_centroid_oct_hi_lo": None if cent_oct is None else round(cent_oct, 3),
        "combos": {"contrast_register_lock": contrast_lock_combo, "break_register_lock": break_lock_combo},
        "note": ("语气/共鸣动力学是启发式旁证，不直接改写综合 AI 概率；短时反差本身不是 AI 铁证，"
                 "换元音/辅音、修音、混响、Demucs 分离和低码率都会影响共鸣跳变与音色距离。"),
    }
    metrics_cards = [
        {"label": "短时语气反差", "value": (f"{contrast_rate:.1f} 次/分钟" if contrast_rate is not None else "—"),
         "hint": (f"0.35–1.0 s 内 Δ音高≥8 半音 / Δ响度≥12 dB / Δ亮度≥1 八度；最大 1 s 摆动 "
                  f"Δ音高 {('—' if max_swing_st is None else f'{max_swing_st:.1f}')} st / "
                  f"Δ响度 {('—' if max_swing_db is None else f'{max_swing_db:.1f}')} dB / "
                  f"Δ亮度 {('—' if max_swing_oct is None else f'{max_swing_oct:.2f}')} 八度（描述性，真人也能做到）")},
        {"label": "共鸣位置跳变候选", "value": (f"{break_rate:.1f} 次/分钟" if break_rate is not None else "—"),
         "hint": (f"连续浊音、F0 稳定（±1 半音）时 150 ms 前后 MFCC 距离≥1.0 且谱质心变化≥0.3 八度；"
                  f"候选 {len(breaks)} 次，最大距离 {('—' if max_break_d is None else f'{max_break_d:.2f}')}；仅声学近似，不识别元音")},
        {"label": "换声区音色锁定", "value": (
            f"低—高距离 {d_lh:.2f} · 亮度 {cent_oct:+.2f} 八度" if bands_ok else "音域不足未评估"),
         "hint": (f"低—中 {d_lm:.2f} / 中—高 {d_mh:.2f}；低音区质心 {cent_lo:.0f} Hz → 高音区 {cent_hi:.0f} Hz；"
                  f"音域 {pitch_range:.1f} 半音（有效浊音 {voiced_seconds:.1f} s）" if bands_ok else
                  f"需有效音域 ≥7 半音；当前 {('—' if pitch_range is None else f'{pitch_range:.1f}')} 半音")},
        {"label": "语气动态幅度", "value": (
            f"1 s 范围中位：音高 {med_roll_st:.1f} st · 响度 {med_roll_db:.1f} dB" if med_roll_st is not None and med_roll_db is not None else "—"),
         "hint": f"亮度变化中位 {('—' if med_roll_oct is None else f'{med_roll_oct:.2f}')} 八度 · 有效浊音 {voiced_seconds:.1f} s · 描述性，不计分"},
    ]
    caveats = [
        "「语气」在本模块只被操作为可测的语调（F0）/响度/明亮度（谱质心）短时动力学，不做语义理解或情绪标签分类；AI 与真人使用相同的声学统计，不能凭一个数值断定「像人」或「像 AI」。",
        "短时极度反差本身不是 AI 铁证：真人歌手、戏剧化直播、突然喊叫/转轻声都能在 1 秒内产生 8 半音、12 dB 或 1 八度以上的摆动；本模块只把「反差大但换声区音色几乎不换」的组合视为弱旁证。",
        "「共鸣位置跳变候选」只用 MFCC 谱包络与谱质心在 F0 稳定时的 150 ms 前后变化来近似，不识别元音/辅音；正常换字、塞音爆破、滑音、颤音、混响、Demucs 分离与低码率都可能触发，不能据此声称「人类发不出这个声音」。",
        "高低音音色距离与高/低音区谱质心受音域、唱法、录音均衡与伴奏影响；训练有素的歌手可在很宽音域保持统一音色，女高音/假声转真声也未必变亮，因此阈值为保守旁证，未在大规模带真值多歌手数据集上验证。",
        "本模块分析前 60 秒；若片段太短（<3 秒或有效浊音 <1 秒）或音域不足 7 半音，相关分项按中性 50 处理，不强行判断。",
        "结果不进入概率融合，也不等同于司法鉴定；建议按页面给出的候选时间点，用监听耳机人工复核换字、换声、气口与表情。",
    ]
    return {
        "available": True, "applicable": True, "verdict": verdict, "label": label,
        "headline": headline, "summary": summary, "score": round(score, 1),
        "components": comps, "metrics": metrics, "metrics_cards": metrics_cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "content_type": content_type, "source": source, "elapsed_seconds": round(time.time() - t0, 2),
    }