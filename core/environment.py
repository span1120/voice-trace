"""Recording-environment / live-presence forensics (auxiliary, audio-only).

补充视角：真人现场/手机直录通常会留下可测的环境与近讲痕迹，例如房间混响尾音、底噪/工频哼声、
爆破音/近讲低频瞬态、较宽的动态范围；纯合成/克隆音轨常被描述为「过干、过净、无气口、无喷麦」。
但这些痕迹在录音棚静音室、降噪/修音/母带压缩后也会消失，所以本模块只给保守的「环境合成感」旁证，
不直接改写综合 AI 概率，也不把「有环境声」当成真人反证。
"""
from __future__ import annotations

import time
from typing import Any

import numpy as np
import librosa
from scipy.signal import butter, sosfiltfilt, find_peaks


def environment_unavailable(reason: str, *, source: str = "mix") -> dict[str, Any]:
    return {
        "available": False, "applicable": False, "verdict": "unavailable", "label": "不适用",
        "headline": "录音环境/现场痕迹检查不可用", "summary": reason, "score": None,
        "components": [], "metrics": {}, "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": []},
        "source": source, "elapsed_seconds": 0.0,
    }


def analyze_environment(
    mix16: np.ndarray | None,
    vocal16: np.ndarray,
    sr: int = 16000,
    *,
    source: str = "vocals",
) -> dict[str, Any]:
    t0 = time.time()
    v = np.asarray(vocal16, dtype=np.float32).reshape(-1)
    dur = len(v) / float(sr)
    if dur < 3.0:
        out = environment_unavailable("有效音频不足 3 秒，无法估计房间声/近讲/动态指标。", source=source)
        out["available"] = True
        out["verdict"] = "not_applicable"
        out["label"] = "不适用（音频过短）"
        return out
    v = v[: int(60 * sr)]
    sr = int(sr)
    hop = 160
    hop_s = hop / sr

    # ---------- 人声轨：动态范围、近讲爆破音、乐句尾音衰减 ----------
    vrms = librosa.feature.rms(y=v, frame_length=400, hop_length=hop, center=False)[0]
    vdb = 20.0 * np.log10(vrms + 1e-7)
    v_noise_floor = float(np.percentile(vdb, 10))
    v_dr = float(np.percentile(vdb, 95) - np.percentile(vdb, 5))
    v_crest = float(20.0 * np.log10((np.max(np.abs(v)) + 1e-9) / (np.sqrt(np.mean(v * v)) + 1e-9)))

    # 爆破音/近讲低频瞬态：35–160 Hz 包络峰，且低频相对宽带占优
    plos_rate = 0.0
    n_plos = 0
    try:
        sos = butter(4, [35, 160], btype="bandpass", fs=sr, output="sos")
        lo = sosfiltfilt(sos, v)
        envl = librosa.feature.rms(y=lo, frame_length=400, hop_length=hop, center=False)[0]
        dl = 20.0 * np.log10(envl + 1e-7)
        base = float(np.percentile(dl, 40))
        pk, _ = find_peaks(dl, prominence=10, height=base + 10, distance=25, width=(2, 25))
        n = min(len(pk), len(vdb))
        for i in pk[:n]:
            if dl[i] - vdb[i] > -8.0:
                n_plos += 1
        plos_rate = float(n_plos / max(0.1, len(v) / float(sr)) * 60.0)
    except Exception:
        pass

    # 乐句尾音衰减：活跃段结束后跌破自身中位数 15 dB 所需时间（越短越干）
    drops: list[float] = []
    try:
        active = vdb > v_noise_floor + 10.0
        runs: list[tuple[int, int]] = []
        i, nf = 0, len(vdb)
        while i < nf:
            if active[i]:
                j = i
                while j < nf and active[j]:
                    j += 1
                runs.append((i, j))
                i = j
            else:
                i += 1
        for a, b in runs:
            if (b - a) < 25:
                continue
            base2 = float(np.median(vdb[max(a, b - 5): b]))
            seg = vdb[b: min(nf, b + 60)]
            if len(seg) < 10:
                continue
            w = np.where(seg <= base2 - 15.0)[0]
            if len(w) and w[0] < 40:
                drops.append(float(w[0]) * hop_s)
    except Exception:
        pass
    decay_drop_s = float(np.median(drops)) if len(drops) >= 2 else None

    # ---------- 混音轨：底噪、工频哼声、噪声谱斜率 ----------
    mix_noise_floor = None
    hum_ratio = None
    noise_slope = None
    mix_dr = None
    if mix16 is not None:
        m = np.asarray(mix16, dtype=np.float32).reshape(-1)[: int(60 * sr)]
        if len(m) >= sr:
            mrms = librosa.feature.rms(y=m, frame_length=400, hop_length=hop, center=False)[0]
            mdb = 20.0 * np.log10(mrms + 1e-7)
            mix_noise_floor = float(np.percentile(mdb, 5))
            mix_dr = float(np.percentile(mdb, 95) - np.percentile(mdb, 5))
            try:
                S = np.abs(librosa.stft(m, n_fft=2048, hop_length=512)) ** 2
                fr = librosa.fft_frequencies(sr=sr, n_fft=2048)
                fe = np.mean(S, axis=0)
                qi = np.argsort(fe)[: max(3, int(0.15 * len(fe)))]
                ps = np.mean(S[:, qi], axis=1)
                lowband = (fr >= 40) & (fr <= 400)
                hum = (((fr >= 48) & (fr <= 52)) | ((fr >= 58) & (fr <= 62)) |
                       ((fr >= 98) & (fr <= 102)) | ((fr >= 118) & (fr <= 122)) |
                       ((fr >= 148) & (fr <= 152)) | ((fr >= 178) & (fr <= 182)))
                hum_ratio = float(ps[hum].sum() / (ps[lowband].sum() + 1e-12))
                band = (fr >= 100) & (fr <= 4000)
                noise_slope = float(np.polyfit(np.log10(fr[band]), np.log10(ps[band] + 1e-12), 1)[0])
            except Exception:
                pass

    # ---------- 评分：仅极端「过干 / 过净 / 过压缩」才加分 ----------
    c_room = 50.0
    if decay_drop_s is not None and len(drops) >= 3:
        if decay_drop_s < 0.04:
            c_room += 14.0
        elif decay_drop_s < 0.07:
            c_room += 8.0
        elif decay_drop_s <= 0.60:
            c_room -= 5.0
    c_room = float(np.clip(c_room, 5, 95))

    c_prox = 50.0
    if dur >= 10.0:
        if plos_rate < 0.5:
            c_prox += 12.0
        elif plos_rate < 1.0:
            c_prox += 7.0
        elif plos_rate >= 6.0:
            c_prox -= 6.0
        if v_dr > 48.0:
            c_prox -= 4.0
    c_prox = float(np.clip(c_prox, 5, 95))

    c_dyn = 50.0
    if v_dr < 14.0:
        c_dyn += 12.0
    elif v_dr < 20.0:
        c_dyn += 6.0
    elif v_dr > 45.0:
        c_dyn -= 6.0
    c_dyn = float(np.clip(c_dyn, 5, 95))

    score = float(np.clip(0.35 * c_room + 0.35 * c_prox + 0.30 * c_dyn, 5, 95))
    weights = [("room_acoustics", "房间声/混响尾音", 0.35), ("proximity_detail", "近讲爆破音与现场细节", 0.35), ("dynamics_compression", "动态范围/压缩", 0.30)]
    raw = {"room_acoustics": c_room, "proximity_detail": c_prox, "dynamics_compression": c_dyn}
    comps: list[dict[str, Any]] = []
    for key, name, w in weights:
        val = float(raw[key])
        lvl = "ai" if val >= 58 else ("real" if val <= 42 else "neutral")
        if key == "room_acoustics":
            hl = ("乐句尾音几乎瞬间消失（过干）" if val >= 62 else
                  "房间混响尾音偏短" if val >= 56 else
                  "可测到一定房间/自然衰减" if val <= 44 else "房间声处于常见范围")
            detail = (f"检出 {len(drops)} 个可测乐句尾音，中位衰减时间 {('—' if decay_drop_s is None else f'{decay_drop_s:.2f} s')}"
                      "（活跃段结束后下降 15 dB 的耗时）。真实房间/现场录音通常有 0.1–0.8 s 衰减；"
                      "录音棚/强降噪/AI 干声可短至 0.05 s 以下，因此只作弱旁证。")
        elif key == "proximity_detail":
            hl = ("几乎检不到爆破音/近讲低频瞬态" if val >= 62 else
                  "近讲细节偏少" if val >= 56 else
                  "近讲爆破音/低频瞬态较丰富" if val <= 44 else "近讲细节处于常见范围")
            detail = (f"35–160 Hz 低频包络峰 {n_plos} 个（约 {plos_rate:.1f} 次/分钟），"
                      f"人声动态范围 {v_dr:.1f} dB，峰值因数 {v_crest:.1f} dB；"
                      f"混音底噪 {('—' if mix_noise_floor is None else f'{mix_noise_floor:.1f} dBFS')}，"
                      f"50/60 Hz 工频及谐波占比 {('—' if hum_ratio is None else f'{hum_ratio * 100:.1f}%')}，"
                      f"噪声谱斜率 {('—' if noise_slope is None else f'{noise_slope:.2f}')}。"
                      "手机近讲直录常有喷麦/呼吸气流低频；棚录/后期/分离会减少。")
        else:
            hl = ("人声动态被强压缩/限幅" if val >= 62 else
                  "人声动态偏窄" if val >= 56 else
                  "人声动态范围较宽" if val <= 44 else "人声动态范围处于常见范围")
            detail = (f"人声 RMS 的 p95–p5 动态范围 {v_dr:.1f} dB，峰值因数 {v_crest:.1f} dB，"
                      f"混音动态范围 {('—' if mix_dr is None else f'{mix_dr:.1f} dB')}。"
                      "真人现场/直录通常有更宽强弱变化；强母带压缩也会压窄，故仅作弱旁证。")
        comps.append({"key": key, "name": name, "weight": w, "score": round(val, 1), "weighted": round(val * w, 1),
                      "level": lvl, "headline": hl, "detail": detail})

    if score >= 64:
        verdict, label, headline = "suspicious", "缺少环境/现场痕迹", "录音环境异常干净：几乎无房间声、近讲细节并伴随强压缩"
    elif score >= 56:
        verdict, label, headline = "weak", "环境痕迹偏干净", "录音环境/现场痕迹偏干净（弱疑点）"
    elif score <= 44:
        verdict, label, headline = "natural", "环境痕迹自然", "可测到较自然的环境声/近讲与动态痕迹"
    else:
        verdict, label, headline = "normal", "环境痕迹常见", "录音环境/现场痕迹处于常见范围"

    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    for c in comps:
        st = round(abs(c["score"] - 50.0) / 50.0, 2)
        item = {"title": f"{c['name']}：{c['headline']}", "detail": c["detail"], "strength": st, "key": c["key"]}
        if c["score"] >= 58:
            for_ai.append(item)
        elif c["score"] <= 42:
            for_real.append(item)
    if c_room >= 58 and c_prox >= 58:
        for_ai.append({
            "title": "组合线索：房间尾音过干 + 近讲爆破音缺失",
            "detail": "乐句结束几乎没有自然衰减，同时检不到喷麦/呼吸气流等近讲低频；"
                      "这类「几乎没有任何物理录音现场痕迹」的组合更像纯合成干声或强降噪/分离后的音轨，"
                      "但录音棚静音室+后期也能做到，必须结合音轨来源判断。",
            "strength": 0.55, "key": "dry_no_proximity_combo",
        })
    for_ai.sort(key=lambda x: x["strength"], reverse=True)
    for_real.sort(key=lambda x: x["strength"], reverse=True)

    summary = (
        f"人声动态范围 {v_dr:.1f} dB，爆破音样低频峰 {n_plos} 个（{plos_rate:.1f} 次/分钟），"
        f"乐句尾音中位衰减 {('—' if decay_drop_s is None else f'{decay_drop_s:.2f} s')}；"
        f"混音底噪 {('—' if mix_noise_floor is None else f'{mix_noise_floor:.1f} dBFS')}、"
        f"工频占比 {('—' if hum_ratio is None else f'{hum_ratio * 100:.1f}%')}。"
        + ("环境/现场痕迹明显缺失，提示可能是过干的合成音轨或经过强降噪/分离，仅作旁证。"
           if verdict == "suspicious" else
           "存在环境痕迹偏干净的弱疑点，建议核对是否录音棚/降噪/分离所致。"
           if verdict == "weak" else
           "环境/现场痕迹处于常见范围；检出环境声不能证明真人，未检出也不能单独定性。")
    )
    metrics = {
        "analysis_seconds": round(min(dur, 60.0), 2),
        "vocal_crest_db": round(v_crest, 2),
        "vocal_noise_floor_dbfs": round(v_noise_floor, 2),
        "vocal_dynamic_range_db": round(v_dr, 2),
        "plosive_like_events": int(n_plos),
        "plosive_rate_per_min": round(plos_rate, 2),
        "decay_drop_s": None if decay_drop_s is None else round(decay_drop_s, 3),
        "decay_events": int(len(drops)),
        "mix_noise_floor_dbfs": None if mix_noise_floor is None else round(mix_noise_floor, 2),
        "mix_dynamic_range_db": None if mix_dr is None else round(mix_dr, 2),
        "hum_ratio": None if hum_ratio is None else round(hum_ratio, 4),
        "noise_slope": None if noise_slope is None else round(noise_slope, 3),
        "note": "环境/现场痕迹只作可解释旁证，不直接改写综合 AI 概率；录音棚、降噪、修音、母带与 Demucs 分离都会削弱这些指标。",
    }
    metrics_cards = [
        {"label": "乐句尾音衰减", "value": ("—" if decay_drop_s is None else f"{decay_drop_s:.2f} s"),
         "hint": f"活跃段后跌 15 dB 耗时 · {len(drops)} 个可测尾音（越短越干）"},
        {"label": "近讲/爆破音", "value": f"{plos_rate:.1f} 次/分钟",
         "hint": f"{n_plos} 个 35–160 Hz 低频瞬态 · 峰值因数 {v_crest:.1f} dB"},
        {"label": "人声动态", "value": f"{v_dr:.1f} dB",
         "hint": f"RMS p95–p5 · 底噪下限 {v_noise_floor:.1f} dBFS"},
        {"label": "混音环境底噪", "value": ("—" if mix_noise_floor is None else f"{mix_noise_floor:.1f} dBFS"),
         "hint": f"p5 帧 · 工频占比 {('—' if hum_ratio is None else f'{hum_ratio * 100:.1f}%')} · 斜率 {('—' if noise_slope is None else f'{noise_slope:.2f}')}"},
    ]
    caveats = [
        "环境/现场痕迹是弱旁证：录音棚静音室、录音接口直录、降噪、修音与母带压缩都可能让真唱呈现「过干、过净、无喷麦」。",
        "AI 音乐也常叠加混响、底噪、现场采样或母带处理，检出环境声不能证明真人；Demucs 分离会移除人声中的房间底噪与部分爆破音。",
        "乐句尾音衰减用 15 dB 下降时间近似，受伴奏拖尾、人声连音与分离切音影响；喷麦检测只针对低频瞬态，不识别具体歌词或口水音。",
        "当前只分析前 60 s，且缺少短片段外的现场观众声/移动噪声/话筒距离变化建模；环境维度在多数录音室/直播翻录样本上为中性。",
        "阈值来自录音声学常识与少量样本工程校准，尚未在带真值的现场 vs 棚录 vs AI 数据集上验证。",
    ]
    return {
        "available": True, "applicable": True, "verdict": verdict, "label": label,
        "headline": headline, "summary": summary, "score": round(score, 1),
        "components": comps, "metrics": metrics, "metrics_cards": metrics_cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "source": source, "elapsed_seconds": round(time.time() - t0, 2),
    }