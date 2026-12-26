"""Vocal-physiology screening for singing: pitch–timbre uniformity, dynamic-span timbre uniformity,
pitch–effort coupling, breath sufficiency.

这是对「真人演唱生理约束」的可解释取证，不是生成模型投票，也不直接改写 AI 概率。
所有指标都在 16 kHz 人声轨上、与修音检测共用同一套 F0/RMS 帧网格（前 60 s）。
"""
from __future__ import annotations

import math
import time
from typing import Any

import numpy as np
from scipy.stats import spearmanr


# 大动态跨度—音色统一的工程阈值（v1.11）：
# 音高 ≥12 半音（一个八度）、响度 ≥15 dB、明亮度（谱质心）≥1.5 八度，任一轴达到即记为“大动态轴”；
# 命中 ≥2 轴（或音高 ≥24 半音的极端音区）视为“大动态跨度明显”。
# 此时若低/高音区 MFCC 音色距离仍 ≤0.86（高度统一），记为“大动态跨度下音色仍高度统一”。
DYNAMIC_TIMBRE_THRESHOLDS = {
    "pitch_semitones": 12.0,
    "loudness_db": 15.0,
    "brightness_octaves": 1.5,
    "min_large_axes": 2,
    "extreme_pitch_semitones": 24.0,
    "uniform_d": 0.86,
    "extreme_uniform_d": 0.95,
}


def assess_dynamic_timbre(
    pitch_span: float | None,
    loudness_span_db: float | None,
    brightness_span_oct: float | None,
    d_timbre: float | None,
) -> dict[str, Any]:
    """判定「大动态跨度 + 音色仍高度统一」（纯逻辑，便于单测与跨模块复用）。

    输入：p95–p5 音高跨度（半音）、p95–p5 响度跨度（dB）、p95–p5 log2 谱质心跨度（八度）、
    低/高音区 MFCC 标准化距离 d。输出是否命中大动态轴、是否触发及原因说明。
    """
    th = DYNAMIC_TIMBRE_THRESHOLDS
    axes: list[str] = []
    if pitch_span is not None and pitch_span >= th["pitch_semitones"]:
        axes.append("音高")
    if loudness_span_db is not None and loudness_span_db >= th["loudness_db"]:
        axes.append("响度")
    if brightness_span_oct is not None and brightness_span_oct >= th["brightness_octaves"]:
        axes.append("明亮度")
    extreme_pitch = pitch_span is not None and pitch_span >= th["extreme_pitch_semitones"]
    large = len(axes) >= th["min_large_axes"] or extreme_pitch
    uniform_high = d_timbre is not None and d_timbre <= th["uniform_d"]
    uniform_extreme = d_timbre is not None and d_timbre <= th["extreme_uniform_d"]
    dynamic_uniform = bool(large and uniform_high)
    extreme_uniform = bool(extreme_pitch and uniform_extreme)
    return {
        "large": bool(large),
        "large_axes": axes,
        "large_axis_count": len(axes),
        "extreme_pitch": bool(extreme_pitch),
        "uniform_high": bool(uniform_high),
        "uniform_extreme": bool(uniform_extreme),
        "dynamic_uniform": dynamic_uniform,
        "extreme_uniform": extreme_uniform,
        "triggered": bool(dynamic_uniform or extreme_uniform),
    }


def physiology_unavailable(reason: str, *, content_type: str = "song", source: str = "vocals") -> dict[str, Any]:
    return {
        "available": False, "applicable": False, "verdict": "unavailable", "label": "不适用",
        "headline": "人声生理约束检查不可用", "summary": reason, "score": None,
        "components": [], "metrics": {}, "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": []},
        "content_type": content_type, "source": source, "elapsed_seconds": 0.0,
    }


def _fmt_p(p: float | None) -> str:
    if p is None or not np.isfinite(p):
        return "—"
    if p < 1e-4:
        return f"{p:.1e}"
    return f"{p:.3g}"


def analyze_vocal_physiology(
    y16: np.ndarray,
    sr: int,
    smooth_midi: np.ndarray,
    voiced: np.ndarray,
    rms: np.ndarray,
    hop_s: float,
    content_type: str = "song",
    source: str = "vocals",
) -> dict[str, Any]:
    """输入与 pitch.analyze_pitch_correction 共用的 16 kHz 人声、平滑 MIDI、浊音掩码与帧 RMS。"""
    t0 = time.time()
    if content_type != "song":
        out = physiology_unavailable(
            "生理约束指标针对歌声中的跨音区音色、音高—力量与换气规律，当前不是歌曲路径，未参与。",
            content_type=content_type, source=source,
        )
        out["available"] = True
        out["verdict"] = "not_applicable"
        out["label"] = "不适用（非歌曲）"
        return out

    y = np.asarray(y16, dtype=np.float32).reshape(-1)
    midi = np.asarray(smooth_midi, dtype=np.float64).reshape(-1)
    voiced_b = np.asarray(voiced, dtype=bool).reshape(-1)
    rms_a = np.asarray(rms, dtype=np.float64).reshape(-1)
    m0 = min(len(midi), len(voiced_b), len(rms_a))
    if m0 < 60 or sr <= 0:
        return physiology_unavailable("有效人声帧不足，无法评估音区—音色与气口规律。", content_type=content_type, source=source)
    midi = midi[:m0]
    voiced_b = voiced_b[:m0]
    rms_a = rms_a[:m0]
    hop = max(1, int(round(hop_s * sr)))
    db = 20.0 * np.log10(np.maximum(rms_a, 1e-6))

    # 只在可信浊音帧统计音高、响度与频谱
    good = voiced_b & np.isfinite(midi) & (midi > 30.0) & (midi < 105.0) & (rms_a > 0.0)
    n_good = int(good.sum())
    if n_good < 60:
        return physiology_unavailable("有效浊音帧不足 0.6 秒，无法评估音区—音色与气口规律。", content_type=content_type, source=source)

    import librosa

    try:
        S = np.abs(librosa.stft(y, n_fft=512, hop_length=hop, center=True))
    except Exception as e:  # noqa: BLE001
        return physiology_unavailable(f"频谱特征提取失败：{type(e).__name__}: {e}", content_type=content_type, source=source)
    n = min(m0, S.shape[1])
    if n < 60:
        return physiology_unavailable("频谱帧数不足。", content_type=content_type, source=source)
    midi = midi[:n]
    voiced_b = voiced_b[:n]
    rms_a = rms_a[:n]
    db = db[:n]
    good = voiced_b & np.isfinite(midi) & (midi > 30.0) & (midi < 105.0) & (rms_a > 0.0)
    S = S[:, :n]
    freqs = librosa.fft_frequencies(sr=sr, n_fft=512)
    cent = (S * freqs[:, None]).sum(axis=0) / np.maximum(S.sum(axis=0), 1e-9)
    band = (freqs >= 300.0) & (freqs <= 6000.0)
    if int(band.sum()) >= 8:
        lf = np.log2(freqs[band])
        lp = np.log10(np.maximum(S[band], 1e-9))
        lp = lp - lp.mean(axis=0, keepdims=True)
        lfc = lf - lf.mean()
        tilt = (lfc[:, None] * lp).sum(axis=0) / max(1e-9, float((lfc ** 2).sum()))
    else:
        tilt = np.zeros(n, dtype=float)
    mel = librosa.feature.melspectrogram(S=S ** 2, sr=sr, n_mels=64, fmin=50.0, fmax=7800.0)
    mfcc = librosa.feature.mfcc(S=librosa.power_to_db(mel + 1e-10), n_mfcc=13)
    flat = librosa.feature.spectral_flatness(S=S)[0]

    v_idx = np.flatnonzero(good)
    vm = midi[v_idx]
    vdb = db[v_idx]
    vcent = cent[v_idx]
    vtilt = tilt[v_idx]
    vmf = mfcc[:, v_idx]
    pitch_range = float(np.percentile(vm, 95) - np.percentile(vm, 5))
    pitch_range99 = float(np.percentile(vm, 99) - np.percentile(vm, 1))
    f0_med_hz = float(np.median(440.0 * 2.0 ** ((vm - 69.0) / 12.0)))
    f0_low_hz = float(np.percentile(440.0 * 2.0 ** ((vm - 69.0) / 12.0), 5))
    f0_high_hz = float(np.percentile(440.0 * 2.0 ** ((vm - 69.0) / 12.0), 95))

    # ---------- 1) 跨音区音色统一度 + 大动态跨度下音色统一（MFCC 2–12；跳过能量 c0 与整体倾斜 c1，减少响度/音量影响） ----------
    qlo, qhi = np.percentile(vm, [20.0, 80.0])
    lo_mask = vm <= qlo
    hi_mask = vm >= qhi
    n_lo, n_hi = int(lo_mask.sum()), int(hi_mask.sum())
    # 大动态跨度：音高、响度（浊音帧 p95–p5 dB）、明亮度（log2 谱质心 p95–p5 八度）
    db_span = float(np.percentile(vdb, 95) - np.percentile(vdb, 5)) if len(vdb) >= 20 else None
    cent_span_oct = (
        float(np.percentile(np.log2(np.maximum(vcent, 20.0)), 95) - np.percentile(np.log2(np.maximum(vcent, 20.0)), 5))
        if len(vcent) >= 20 else None
    )
    d_timbre = None
    r2_timbre = None
    if pitch_range >= 6.0 and n_lo >= 25 and n_hi >= 25:
        lo_mean = vmf[2:, lo_mask].mean(axis=1)
        hi_mean = vmf[2:, hi_mask].mean(axis=1)
        pooled = np.sqrt((vmf[2:, lo_mask].var(axis=1) + vmf[2:, hi_mask].var(axis=1)) / 2.0 + 1e-6)
        d_timbre = float(np.mean(np.abs(hi_mean - lo_mean) / pooled))
        X = np.vstack([np.ones(len(vm)), vm, vm ** 2]).T
        r2s: list[float] = []
        for k in range(2, 13):
            yv = vmf[k]
            try:
                coef, *_ = np.linalg.lstsq(X, yv, rcond=None)
                pred = X @ coef
                ss_res = float(np.sum((yv - pred) ** 2))
                ss_tot = float(np.sum((yv - yv.mean()) ** 2))
                r2s.append(1.0 - ss_res / max(ss_tot, 1e-9))
            except Exception:
                continue
        r2_timbre = float(np.median(r2s)) if r2s else None
    dyn_timbre = assess_dynamic_timbre(pitch_range, db_span, cent_span_oct, d_timbre)
    dyn_span_text = (
        f"音高 {pitch_range:.1f} 半音 / 响度 {('—' if db_span is None else f'{db_span:.1f}')} dB / "
        f"明亮度 {('—' if cent_span_oct is None else f'{cent_span_oct:.2f}')} 八度"
        f"（大动态轴 {dyn_timbre['large_axis_count']}/3：{'、'.join(dyn_timbre['large_axes']) or '无'}）"
    )

    c_timbre = 50.0
    lvl_timbre = "neutral"
    if d_timbre is not None:
        if d_timbre <= 0.82:
            c_timbre, lvl_timbre = 78.0, "ai"
        elif d_timbre <= 0.92:
            c_timbre, lvl_timbre = 66.0, "ai"
        elif d_timbre <= 1.00:
            c_timbre = 56.0
        elif d_timbre >= 1.28:
            c_timbre, lvl_timbre = 38.0, "real"
        if d_timbre <= 0.86 and r2_timbre is not None and r2_timbre <= 0.12:
            c_timbre = min(92.0, c_timbre + 8.0)
        if dyn_timbre["triggered"]:
            c_timbre = min(96.0, c_timbre + 6.0)  # 大动态跨度/极限音区下仍保持高度统一音色
        if d_timbre <= 0.92:
            lvl_timbre = "ai"
        elif d_timbre >= 1.28:
            lvl_timbre = "real"
        else:
            lvl_timbre = "neutral"

    timbre_headline = (
        "大动态跨度下音色仍高度统一" if dyn_timbre["dynamic_uniform"] else
        "极限/超宽音区仍保持高度统一音色" if dyn_timbre["extreme_uniform"] else
        "跨音区音色高度统一" if c_timbre >= 66 else
        "跨音区音色略偏统一" if c_timbre >= 56 else
        "跨音区存在自然音色/换声变化" if c_timbre <= 42 else
        "跨音区音色变化处于常见范围"
    )
    timbre_detail = (
        f"把浊音帧按音高分成最低 20% 与最高 20% 两组（低区中位 {np.median(vm[lo_mask]):.1f} / 高区 {np.median(vm[hi_mask]):.1f} MIDI，"
        f"跨度 {pitch_range:.1f} 半音），比较 11 维 MFCC 音色包络（跳过能量与整体频谱倾斜）："
        f"标准化均值距离 d={('—' if d_timbre is None else f'{d_timbre:.2f}')}，音高对 MFCC 的中位解释度 R²={('—' if r2_timbre is None else round(r2_timbre, 3))}。"
        f"动态跨度：{dyn_span_text}。"
        + (
            f"在本片段明显的大动态跨度（命中 {'、'.join(dyn_timbre['large_axes'])} 轴）下，音色距离仍只有 d={d_timbre:.2f}≤0.86："
            "正常换声、换共鸣腔或强弱/明暗切换应带来共振峰与音色包络变化，这种「变化很大但音色几乎不变」的反差是疑似 AI 歌声克隆的旁证。"
            if dyn_timbre["dynamic_uniform"] else
            (f"音域已达极端/超宽（{pitch_range:.1f} 半音）且 d={d_timbre:.2f}≤0.95，仍保持高度统一音色。"
             if dyn_timbre["extreme_uniform"] else
             "大动态轴不足 2 个或音色距离未达到高度统一阈值，本项不额外加分。")
        )
        + "d 越小说明低音区与高音区几乎共用同一个音色包络；人类经训练可保持较统一的音色，但跨越胸声/混声/头声换声区时通常会出现共振峰、频谱倾斜或换声痕迹；"
          "SVC/歌声克隆模型常把说话人音色嵌入直接迁移到所有音高，因此会异常统一。该指标不能单独定罪，需结合换声点、极限音区与整曲生成视角。"
    )

    # ---------- 2) 音高—力量/明亮度耦合 ----------
    def _sp(a: np.ndarray, b: np.ndarray) -> tuple[float | None, float | None]:
        if len(a) < 20 or np.nanstd(a) < 1e-9 or np.nanstd(b) < 1e-9:
            return None, None
        res = spearmanr(a, b)
        return float(res.statistic), float(res.pvalue)

    rho_db, p_db = _sp(vm, vdb)
    rho_cent, p_cent = _sp(vm, np.log2(np.maximum(vcent, 20.0)))
    rho_tilt, p_tilt = _sp(vm, vtilt)
    slope_db = None
    try:
        slope_db = float(np.polyfit(vm, vdb, 1)[0])
    except Exception:
        pass
    high_db = float(np.median(vdb[hi_mask])) if n_hi else None
    low_db = float(np.median(vdb[lo_mask])) if n_lo else None
    db_high_minus_low = (high_db - low_db) if (high_db is not None and low_db is not None) else None

    c_effort = 50.0
    effort_flags: list[str] = []
    if rho_cent is not None and p_cent is not None and p_cent < 0.05:
        if rho_cent <= -0.10:
            c_effort += 14.0
            effort_flags.append("音越高频谱质心反而越暗（反向）")
        elif rho_cent >= 0.20:
            c_effort -= 8.0
    if d_timbre is not None and d_timbre <= 0.86 and pitch_range >= 9.0 and rho_db is not None and abs(rho_db) <= 0.10:
        c_effort += 8.0
        effort_flags.append("音高变化较大，但响度几乎不随音高变化")
    if rho_db is not None and rho_db <= -0.15 and p_db is not None and p_db < 0.05:
        c_effort += 6.0
        effort_flags.append("音越高反而越轻")
    c_effort = float(np.clip(c_effort, 5.0, 95.0))

    effort_headline = (
        "音高—明亮度/力量耦合异常" if c_effort >= 62 else
        "音高—力量耦合偏弱" if c_effort >= 56 else
        "音高—力量/明亮度同向变化" if c_effort <= 42 else
        "音高—力量耦合处于常见范围"
    )
    effort_detail = (
        f"在浊音帧上计算音高与响度、频谱质心、频谱倾斜的相关：ρ(音高, 响度)={('—' if rho_db is None else f'{rho_db:+.2f}')}"
        f"（p={_fmt_p(p_db)}），回归斜率 {('—' if slope_db is None else f'{slope_db:+.2f}')} dB/半音；"
        f"ρ(音高, log2 质心)={('—' if rho_cent is None else f'{rho_cent:+.2f}')}（p={_fmt_p(p_cent)}）；"
        f"高音组比低音组响度中位差 {('—' if db_high_minus_low is None else f'{db_high_minus_low:+.1f}')} dB。"
        + ("实测异常：" + "；".join(effort_flags) + "。" if effort_flags else "未发现强烈反向或完全解耦。")
        + "人类唱高音通常会提高声门下压与声带闭合，响度、高频泛音或明亮度往往随之上升；但也有刻意的弱混声/假声/气声唱法，"
          "录音压缩与混响也会抹平响度差，所以「响度不变」本身只作弱线索，必须与跨音区音色统一、无气口等同时出现才更有意义。"
    )

    # ---------- 3) 换气/气口充分性 ----------
    # 使用比 pitch voiced 更宽松的浊音掩码 + 非浊音间隔，寻找乐句边界的换气样事件
    gate = rms_a >= max(0.002, 0.03 * float(np.percentile(rms_a, 92)))
    vfull = voiced_b & np.isfinite(midi) & gate
    nf = float(np.percentile(db, 10)) if n else -60.0
    phrase_gaps: list[dict[str, Any]] = []
    breath_events: list[dict[str, Any]] = []
    i = 0
    while i < n:
        if not vfull[i]:
            j = i
            while j < n and not vfull[j]:
                j += 1
            dur = (j - i) * hop_s
            if i > 0 and j < n and 0.08 <= dur <= 1.5:
                seg_db = float(np.mean(db[i:j]))
                seg_flat = float(np.mean(flat[i:j])) if j > i else 0.0
                seg_cent = float(np.mean(cent[i:j])) if j > i else 0.0
                is_breath = bool(
                    0.06 <= dur <= 0.60 and seg_db > nf + 6.0 and seg_db > -46.0
                    and seg_cent > 1800.0 and seg_flat >= 0.045
                )
                ev = {"time": round(float(i * hop_s), 2), "duration": round(float(dur), 2),
                      "mean_db": round(seg_db, 1), "flatness": round(seg_flat, 3),
                      "centroid_hz": round(seg_cent, 0), "breath_like": is_breath}
                phrase_gaps.append(ev)
                if is_breath:
                    breath_events.append(ev)
            i = j
        else:
            i += 1
    longest_run = 0
    cur = 0
    for x in vfull:
        cur = cur + 1 if x else 0
        if cur > longest_run:
            longest_run = cur
    longest_run_s = float(longest_run * hop_s)
    n_gaps = len(phrase_gaps)
    n_breaths = len(breath_events)
    breath_ratio = (n_breaths / n_gaps) if n_gaps >= 1 else None
    silent_gaps = sum(1 for g in phrase_gaps if g["mean_db"] <= nf + 3.0 and not g["breath_like"])
    silent_ratio = (silent_gaps / n_gaps) if n_gaps >= 1 else None

    c_breath = 50.0
    breath_flags: list[str] = []
    if n_gaps >= 4 and n_breaths == 0:
        c_breath += 22.0
        breath_flags.append(f"{n_gaps} 个乐句间隙均未检出换气样气口")
    elif n_gaps >= 6 and breath_ratio is not None and breath_ratio <= 0.10:
        c_breath += 12.0
        breath_flags.append(f"仅 {n_breaths}/{n_gaps} 个乐句间隙检出气口样信号")
    if longest_run_s >= 8.0:
        c_breath += 12.0
        breath_flags.append(f"连续浊音 {longest_run_s:.1f} 秒无换气间隙")
    if longest_run_s >= 12.0:
        c_breath += 8.0
    if n_gaps >= 6 and silent_ratio is not None and silent_ratio >= 0.75:
        c_breath += 8.0
        breath_flags.append(f"{silent_ratio * 100:.0f}% 的乐句间隙是近乎无声的硬切口（无气口噪声）")
    c_breath = float(np.clip(c_breath, 5.0, 95.0))
    breath_headline = (
        "长乐句缺气口/疑似无换气" if c_breath >= 62 else
        "气口偏少（弱线索）" if c_breath >= 56 else
        "未发现明显无气口异常"
    )
    breath_detail = (
        f"在 16 kHz 人声轨上寻找浊音之间的非浊音间隙（0.08–1.5 s）：共 {n_gaps} 个乐句间隙，其中 {n_breaths} 个带宽带湍流气口特征"
        f"（气口率 {('—' if breath_ratio is None else f'{breath_ratio * 100:.0f}%')}），最长连续浊音 {longest_run_s:.1f} s，"
        f"近乎无声的硬切口占 {('—' if silent_ratio is None else f'{silent_ratio * 100:.0f}%')}。"
        + ("实测缺气口线索：" + "；".join(breath_flags) + "。" if breath_flags else "没有达到「缺气口」阈值。")
        + "真人连续演唱需要换气，但录音室可以剪掉气口、降噪会削弱气声、Demucs 分离也会让气口变淡；反过来 AI 歌曲也常采样真实呼吸声，"
          "所以「有气口」不能证明真人，「完全无气口」才作为弱 AI 旁证。"
    )

    # ---------- 4) 极限音区背景（只做上下文，不单独加分） ----------
    extreme_reg = bool(pitch_range >= 24.0 or pitch_range99 >= 30.0 or f0_high_hz >= 1000.0 or f0_low_hz <= 75.0)
    extreme_note = (
        f"音域 p95–p5={pitch_range:.1f} 半音、p99–p1={pitch_range99:.1f} 半音；F0 5%–95% {f0_low_hz:.0f}–{f0_high_hz:.0f} Hz"
        + ("，属于极端/超宽音区，需重点听审换声区与真声/混声连续性" if extreme_reg else "，处于常见演唱音区")
    )

    # ---------- 汇总 ----------
    score = 0.50 * c_timbre + 0.30 * c_effort + 0.20 * c_breath
    score = float(np.clip(round(score, 1), 5.0, 95.0))
    verdict = "suspicious" if score >= 62.0 else ("weak" if score >= 53.0 else "normal")
    label = "存在生理约束疑点" if verdict == "suspicious" else ("生理约束弱疑点" if verdict == "weak" else "未见明显生理异常")
    headline = f"人声生理约束筛查：{label}（指数 {score:.0f}/100）"

    components = [
        {"key": "pitch_timbre", "name": "跨音区音色统一度", "score": round(c_timbre, 1), "weight": 0.50,
         "weighted": round(c_timbre * 0.50, 2), "headline": timbre_headline, "detail": timbre_detail, "level": lvl_timbre},
        {"key": "pitch_effort", "name": "音高—力量/明亮度耦合", "score": round(c_effort, 1), "weight": 0.30,
         "weighted": round(c_effort * 0.30, 2), "headline": effort_headline, "detail": effort_detail,
         "level": ("ai" if c_effort >= 56 else ("real" if c_effort <= 42 else "neutral"))},
        {"key": "breath", "name": "换气/气口充分性", "score": round(c_breath, 1), "weight": 0.20,
         "weighted": round(c_breath * 0.20, 2), "headline": breath_headline, "detail": breath_detail,
         "level": ("ai" if c_breath >= 56 else "neutral")},
    ]

    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    for c in components:
        strength = round(abs(c["score"] - 50.0) / 50.0, 2)
        item = {"title": f"{c['name']}：{c['headline']}", "detail": c["detail"], "strength": strength, "key": c["key"]}
        if c["score"] >= 58:
            for_ai.append(item)
        # 不把“音色有自然变化”写成反证：高精度克隆/翻唱同样可以保留换声与音色变化，避免弱反证误导。
    # 额外组合证据：跨音区统一 + 音高—力量解耦 → 更像同一音色模板套到所有音高
    if c_timbre >= 66 and c_effort >= 56:
        for_ai.append({
            "title": "组合线索：跨音区音色统一 + 音高—力量解耦",
            "detail": "低音区与高音区共享近乎同一音色包络，同时高音没有带来应有的明亮度/力量变化；"
                      "这类「同一音色模板覆盖所有音高」的组合比单项更值得怀疑（仍需排除强修音、混声训练与录音压缩）。",
            "strength": 0.62, "key": "timbre_effort_combo",
        })
    # 额外组合证据：大动态跨度下音色仍高度统一 → 更像同一音色模板套到不同音高/响度/共鸣状态
    if dyn_timbre["dynamic_uniform"]:
        _axes_txt = "、".join(dyn_timbre["large_axes"])
        for_ai.append({
            "title": "组合线索：大动态跨度下音色仍高度统一",
            "detail": f"本片段大动态跨度明显：{dyn_span_text}，命中 {_axes_txt} 轴；在发声位置、共鸣腔与力量/明暗应发生明显切换的条件下，"
                      f"低音区与高音区的 11 维 MFCC 音色距离仍只有 d={d_timbre:.2f}（≤0.86）。"
                      "人类换声、换共鸣腔或做强弱/明暗对比时，通常会出现共振峰、频谱倾斜与音色包络变化；"
                      "这种「大动态跨度 + 音色几乎不变」的反差，更像同一歌声音色嵌入被平移到所有音高与力度，或极端修音抹平了切换痕迹"
                      "（仍需排除训练有素的混声/头声控制、压缩与混响）。",
            "strength": 0.74 if dyn_timbre["large_axis_count"] >= 3 else 0.68, "key": "dynamic_uniform_timbre",
        })
    if extreme_reg and c_timbre >= 66 and not dyn_timbre["dynamic_uniform"]:
        for_ai.append({
            "title": "组合线索：极限/超宽音区仍保持高度统一音色",
            "detail": f"本片段音域极宽（{pitch_range:.1f} 半音 p95–p5 / {pitch_range99:.1f} 半音 p99–p1），"
                      f"但低音区与高音区的 MFCC 音色距离仍只有 d={d_timbre:.2f}；人类在真声/混声/头声换声区通常会出现可听的音色或共振峰转移。"
                      "这是高度可疑的生理约束点，建议人工核对最高/最低音是否同一人同一发声状态，并排查高精度修音/换声混音。",
            "strength": 0.68, "key": "extreme_uniform_timbre",
        })
    for_ai.sort(key=lambda x: x["strength"], reverse=True)
    for_real.sort(key=lambda x: x["strength"], reverse=True)

    summary = (
        f"跨音区音色 d={('—' if d_timbre is None else f'{d_timbre:.2f}')}（音域 {pitch_range:.1f} 半音；"
        f"响度跨度 {('—' if db_span is None else f'{db_span:.1f}')} dB、明亮度跨度 {('—' if cent_span_oct is None else f'{cent_span_oct:.2f}')} 八度，"
        f"大动态轴 {dyn_timbre['large_axis_count']}/3{'，大动态下仍高度统一' if dyn_timbre['dynamic_uniform'] else ''}），"
        f"音高—响度 ρ={('—' if rho_db is None else f'{rho_db:+.2f}')}、音高—质心 ρ={('—' if rho_cent is None else f'{rho_cent:+.2f}')}，"
        f"乐句间隙 {n_gaps} 个 / 气口样 {n_breaths} 个，最长连续浊音 {longest_run_s:.1f} s。"
        + ("跨音区/大动态下音色异常统一或力量解耦达到疑点，提示可能是同一音色模板合成或极端修音，需结合人工听审。" if verdict == "suspicious" else
           "存在生理约束弱疑点，建议结合换气、换声点与现场动作复核。" if verdict == "weak" else
           "未达到生理约束异常阈值；这不等于证明真实演唱（高精度克隆/修音也可能保留气口与换声）。")
    )

    metrics = {
        "analysis_seconds": round(n * hop_s, 2),
        "voiced_frames": n_good,
        "pitch_range_p95_p5_semitones": round(pitch_range, 2),
        "pitch_range_p99_p1_semitones": round(pitch_range99, 2),
        "f0_median_hz": round(f0_med_hz, 1),
        "f0_low_hz_p5": round(f0_low_hz, 1),
        "f0_high_hz_p95": round(f0_high_hz, 1),
        "timbre_distance_low_high": None if d_timbre is None else round(d_timbre, 3),
        "timbre_pitch_r2_median": None if r2_timbre is None else round(r2_timbre, 3),
        "loudness_range_db_p95_p5": None if db_span is None else round(db_span, 2),
        "brightness_range_oct_p95_p5": None if cent_span_oct is None else round(cent_span_oct, 2),
        "dynamic_large_axes": dyn_timbre["large_axes"],
        "dynamic_large_axis_count": dyn_timbre["large_axis_count"],
        "dynamic_uniform_timbre": bool(dyn_timbre["dynamic_uniform"]),
        "dynamic_extreme_uniform_timbre": bool(dyn_timbre["extreme_uniform"]),
        "low_group_frames": n_lo, "high_group_frames": n_hi,
        "rho_pitch_db": None if rho_db is None else round(rho_db, 3),
        "p_pitch_db": None if p_db is None else float(f"{p_db:.3g}"),
        "slope_db_per_semitone": None if slope_db is None else round(slope_db, 3),
        "db_high_minus_low": None if db_high_minus_low is None else round(db_high_minus_low, 2),
        "rho_pitch_centroid": None if rho_cent is None else round(rho_cent, 3),
        "p_pitch_centroid": None if p_cent is None else float(f"{p_cent:.3g}"),
        "rho_pitch_tilt": None if rho_tilt is None else round(rho_tilt, 3),
        "breath_gap_ratio": None if breath_ratio is None else round(breath_ratio, 3),
        "phrase_gaps": n_gaps,
        "breath_like_events": n_breaths,
        "longest_voiced_run_s": round(longest_run_s, 2),
        "silent_cut_ratio": None if silent_ratio is None else round(silent_ratio, 3),
        "extreme_register": extreme_reg,
        "note": "生理约束指标只作为可解释旁证，不直接改写综合 AI 概率；阈值来自声乐生理约束与本机小样本工程校准。",
    }
    metrics_cards = [
        {"label": "跨音区音色", "value": (f"d={d_timbre:.2f}" if d_timbre is not None else "—"),
         "hint": f"低/高音区 MFCC 标准化距离（越小越统一）；音域 {pitch_range:.1f} 半音 · R²={('—' if r2_timbre is None else f'{r2_timbre:.3f}')}"},
        {"label": "大动态跨度—音色",
         "value": ("大动态下仍统一" if dyn_timbre["dynamic_uniform"] else
                   "极限音区仍统一" if dyn_timbre["extreme_uniform"] else
                   "大动态·未异常统一" if dyn_timbre["large"] else "未达大动态"),
         "hint": f"{dyn_span_text}；d={('—' if d_timbre is None else f'{d_timbre:.2f}')}（≥2 轴大动态且 d≤0.86 触发）"},
        {"label": "音高—力量", "value": f"ρ(响度)={('—' if rho_db is None else f'{rho_db:+.2f}')} · ρ(质心)={('—' if rho_cent is None else f'{rho_cent:+.2f}')}",
         "hint": f"斜率 {('—' if slope_db is None else f'{slope_db:+.2f}')} dB/半音 · 高音区比低音区 {('—' if db_high_minus_low is None else f'{db_high_minus_low:+.1f}')} dB"},
        {"label": "换气/气口", "value": f"{n_breaths} 个气口样 / {n_gaps} 个乐句间隙",
         "hint": f"最长连续浊音 {longest_run_s:.1f} s · 无声硬切口 {('—' if silent_ratio is None else f'{silent_ratio * 100:.0f}%')}；Demucs 分离会削弱气声"},
        {"label": "音区背景", "value": f"{f0_low_hz:.0f}–{f0_high_hz:.0f} Hz",
         "hint": f"p99–p1 跨度 {pitch_range99:.1f} 半音" + (" · 极端/超宽音区" if extreme_reg else "")},
    ]

    caveats = [
        "生理约束指标是启发式取证，不直接参与模型概率；高分不等于司法意义的「不可能由人唱出」。",
        "受过训练的歌手（尤其美声/混声/头声切换熟练者）可以在很宽音域保持统一音色；强修音、和声叠轨、声码器/电音效果也会抹平音高—力量变化。",
        "大动态跨度同时看音高（≥12 半音）、响度（≥15 dB）与明亮度/谱质心（≥1.5 八度）三轴，命中 ≥2 轴且低/高音区 MFCC 距离 d≤0.86 才触发「大动态下仍高度统一」；压缩/限幅、混响、自动增益与 Demucs 分离会改变动态跨度与音色距离，受过严格训练的歌手也可能在大动态下保持较统一音色，因此只作保守旁证。",
        "录音室可剪掉气口或降噪弱化气声；AI 歌曲也常采样真实呼吸。因此「未检出气口」只作弱旁证，「检出气口」不能证明真人。",
        "当前基于 16 kHz 分离人声的前 60 s，Demucs 分离与低码率/强混响会影响 MFCC、频谱质心与气口判断；超过 60 s 的长歌只分析开头，完整结论需看多个片段或原曲。",
        "阈值来自声乐生理常识与本机 15 段样本（多为 15–50 s 直播片段）的工程校准，尚未在带真值的大规模跨音区演唱集上评测。",
    ]
    return {
        "available": True, "applicable": True, "verdict": verdict, "label": label,
        "headline": headline, "summary": summary, "score": score,
        "components": components, "metrics": metrics, "metrics_cards": metrics_cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "content_type": content_type, "source": source, "elapsed_seconds": round(time.time() - t0, 2),
    }