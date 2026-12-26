"""唱—说切换声学差异（音频旁证，不改综合概率）。

动机：同一个人在同一个房间、同一支麦克风下，唱歌与讲话本应既有自然差异
（音高、共鸣、响度、明亮度），又共享一部分「不该突变」的录音链路特征
（混响尾音/房间底噪/麦克风音染）。若同一段视频/直播里，候选「唱段」与候选
「说段」在混响尾音、底噪、音色分布与响度上同时出现明显断层，可能提示
唱段并非与说话同时同地自然发出（例如后挂修音/AI 翻唱/换源）；反过来，
如果这些差异落在自然范围，则作为同向线索。

实现要点：
- 用声学启发式把音频分成 0.5 s 候选块，并以「持续发声长度 + 停顿率 +
  浊音占比 + 音高起伏 + 频谱平坦度」做确定性 2 类聚类，分别映射为
  候选唱段 / 候选说段；两侧都需要足够时长，否则返回不适用。
- 比较：① 混响尾音（发声结束后 120–360 ms 相对底噪的余响）与房间底噪；
  ② MFCC 音色分布距离与谱质心（明亮度）；③ 响度差。
- 为降低把「唱与说本来就不同」误判为假，本模块要求至少两类线索同时异常
  才会给出弱/强疑点；只有一类异常时最多保持中性并写入指标。
- 自动分段不是语音识别，也不判断歌词；说唱、念白、戏腔、清唱、耳语、
  快速歌曲、舞台效果器、不同话筒/距离、伴奏与 Demucs 人声分离都会影响结果。
  本模块只作旁证，不改综合 AI 概率；所有线索都可追溯到时间范围。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import numpy as np

log = logging.getLogger("voicetrace.speech_song")

_EPS = 1e-9
_BLOCK_S = 0.50
_HOP_S = 0.25
_MAX_ANALYZE_S = 120.0


def speech_song_unavailable(reason: str, elapsed: float = 0.0, source: str = "mix") -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "not_applicable",
        "label": "证据不足",
        "tone": "neutral",
        "headline": "唱—说声学差异证据不足",
        "summary": reason,
        "score": None,
        "source": source,
        "components": [],
        "regions": [],
        "events": [],
        "metrics": {},
        "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": [_caveat_text()]},
        "elapsed_seconds": round(float(elapsed), 2),
    }


def _caveat_text() -> str:
    return (
        "自动「唱段/说段」是声学启发式分段，不是语音识别或歌词识别；说唱、念白、戏腔、清唱、耳语、"
        "快速歌曲、多人对话、观众合唱与短于 1 秒的说话片段可能被错分或判为不适用。"
        "唱歌与讲话本来就在音高、共鸣、响度和明亮度上差异很大，因此本模块不把「有差异」直接当 AI，"
        "只把混响尾音/底噪/音色/响度中至少两类同时出现的明显断层作为旁证；舞台混响、效果器、自动增益、"
        "换麦克风或远近、Demucs 人声分离与压制都可能造成类似差异，必须回放原文件切片人工核对，不能单独定性。"
    )


def _piecewise(x: float, pts: list[tuple[float, float]]) -> float:
    if not np.isfinite(x):
        return 50.0
    if x <= pts[0][0]:
        return float(pts[0][1])
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x <= x1:
            w = (x - x0) / max(1e-9, x1 - x0)
            return float(y0 + w * (y1 - y0))
    return float(pts[-1][1])


def _median_filter_bool(labels: np.ndarray, win: int = 5) -> np.ndarray:
    """对 0/1 块标签做多数滤波，去除单块抖动；平票时保留原标签。"""
    lab = np.asarray(labels, dtype=int).copy()
    n = len(lab)
    if n < 3:
        return lab
    w = max(3, int(win) | 1)
    half = w // 2
    out = lab.copy()
    for i in range(n):
        a, b = max(0, i - half), min(n, i + half + 1)
        seg = lab[a:b]
        ones = int(np.sum(seg == 1))
        zeros = len(seg) - ones
        if ones > zeros:
            out[i] = 1
        elif zeros > ones:
            out[i] = 0
    return out


def _block_runs(mask: np.ndarray, frame_hop_s: float = 0.01, bridge_s: float = 0.05) -> list[float]:
    """返回块内连续浊音段时长（秒），桥接 ≤50 ms 的短间隙。"""
    m = np.asarray(mask, dtype=bool)
    n = len(m)
    if n == 0:
        return []
    bridge = max(0, int(round(bridge_s / frame_hop_s)))
    # 先找连续段，再合并 ≤ bridge 的短间隙
    raw: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if not m[i]:
            i += 1
            continue
        j = i
        while j < n and m[j]:
            j += 1
        if raw and i - raw[-1][1] <= bridge:
            raw[-1] = (raw[-1][0], j)
        else:
            raw.append((i, j))
        i = j
    return [float((b - a) * frame_hop_s) for a, b in raw]


def _merge_intervals(spans: list[tuple[float, float]], gap_s: float = 0.45) -> list[dict[str, Any]]:
    if not spans:
        return []
    ordered = sorted(spans)
    merged: list[list[float]] = []
    for a, b in ordered:
        b = max(b, a + 0.05)
        if merged and a <= merged[-1][1] + gap_s:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([float(a), float(b)])
    return [
        {"start": round(a, 2), "end": round(b, 2), "duration": round(b - a, 2)}
        for a, b in merged
    ]


def _kmeans2(X: np.ndarray, score: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """确定性 2-means：用最低/最高 sing_score 的样本初始化，避免纯唱歌被随机拆类。"""
    n = X.shape[0]
    if n < 2:
        return np.zeros(n, dtype=int), np.zeros((2, X.shape[1]))
    i_lo = int(np.argmin(score))
    i_hi = int(np.argmax(score))
    if i_lo == i_hi:
        i_hi = (i_lo + 1) % n
    centers = np.vstack([X[i_lo], X[i_hi]]).astype(float)
    labels = np.zeros(n, dtype=int)
    for _ in range(20):
        d0 = np.sum((X - centers[0]) ** 2, axis=1)
        d1 = np.sum((X - centers[1]) ** 2, axis=1)
        new = (d1 < d0).astype(int)
        if np.array_equal(new, labels):
            break
        labels = new
        for k in (0, 1):
            if np.any(labels == k):
                centers[k] = np.mean(X[labels == k], axis=0)
    return labels, centers


def _extract_frames(y: np.ndarray, sr: int) -> dict[str, Any]:
    import librosa
    from .pitch import _track_f0

    y = np.asarray(y, dtype=np.float32).reshape(-1)
    if sr != 16000:
        y = librosa.resample(y, orig_sr=sr, target_sr=16000).astype(np.float32)
        sr = 16000
    y = y[: int(_MAX_ANALYZE_S * sr)]
    hop = 160
    n_fft = 512
    rms = librosa.feature.rms(y=y, frame_length=400, hop_length=hop, center=True)[0]
    db = 20.0 * np.log10(np.maximum(rms, 1e-6))
    S = np.abs(librosa.stft(y, n_fft=n_fft, hop_length=hop, center=True))
    cent = librosa.feature.spectral_centroid(S=S, sr=sr)[0]
    flat = librosa.feature.spectral_flatness(S=S)[0]
    mel = librosa.feature.melspectrogram(S=S ** 2, sr=sr, n_fft=n_fft, hop_length=hop, n_mels=40)
    mfcc = librosa.feature.mfcc(S=librosa.power_to_db(np.maximum(mel, 1e-10)), n_mfcc=13)[1:]  # 跳过能量 c0
    try:
        f0, pd, tracker = _track_f0(y, sr)
    except Exception as e:  # noqa: BLE001
        log.warning("speech-song F0 track failed: %s", e)
        f0 = np.full(len(db), np.nan)
        pd = np.zeros(len(db))
        tracker = "unavailable"
    n = min(len(db), len(cent), len(flat), len(f0), len(pd), mfcc.shape[1])
    db = db[:n].astype(float)
    cent = cent[:n].astype(float)
    flat = flat[:n].astype(float)
    mfcc = np.asarray(mfcc[:, :n], dtype=float)
    f0 = np.asarray(f0[:n], dtype=float)
    pd = np.asarray(pd[:n], dtype=float)
    midi = np.full(n, np.nan)
    okf = np.isfinite(f0) & (f0 > 0)
    midi[okf] = 69.0 + 12.0 * np.log2(np.maximum(f0[okf], 1e-3) / 440.0)
    voiced = (pd >= 0.35) & np.isfinite(midi)
    noise_floor = float(np.percentile(db, 10)) if n else -60.0
    # 同一段视频里「轻声说话」可能比「大声唱歌」低 20 dB 以上；用全局噪声底 +6 dB
    # 会把正常说话整段误判为静音，因此这里仅用保守下限筛掉明显静音，不要求比底噪高 6 dB。
    active = voiced & (db > max(noise_floor + 1.5, -58.0))
    t = np.arange(n) * hop / sr

    # 颤音深度（用于把长音、有颤音的长音段与普通说话区分开）
    vib_depth = np.zeros(n, dtype=float)
    if voiced.sum() >= 30:
        try:
            from scipy.signal import butter, sosfiltfilt, hilbert
            filled = np.interp(np.arange(n), np.where(np.isfinite(midi))[0], midi[np.isfinite(midi)])
            det = filled - np.mean(filled[voiced])
            sos = butter(2, [4.2, 7.4], btype="bandpass", fs=sr / hop, output="sos")
            bp = sosfiltfilt(sos, det)
            env = np.abs(hilbert(bp)) * 1.4142
            k = max(3, int(round(0.20 / (hop / sr))) | 1)
            vib_depth = np.convolve(env, np.ones(k) / k, mode="same")
            vib_depth[~voiced] = 0.0
        except Exception:  # noqa: BLE001
            vib_depth = np.zeros(n, dtype=float)
    return {
        "n": n, "hop": hop, "frame_hop_s": hop / sr, "fs": sr, "t": t,
        "db": db, "cent": cent, "flat": flat, "mfcc": mfcc,
        "midi": midi, "voiced": voiced, "pd": pd, "active": active,
        "noise_floor_db": round(noise_floor, 1), "f0_tracker": tracker,
        "vib_depth": vib_depth,
    }


def _segment_blocks(F: dict[str, Any]) -> dict[str, Any] | None:
    """把 10 ms 帧特征聚成候选唱段/说段。成功返回块信息与区间，否则 None。"""
    n = int(F["n"])
    fh = float(F["frame_hop_s"])
    blk = int(round(_BLOCK_S / fh))
    hop = int(round(_HOP_S / fh))
    if n < blk * 2 or blk < 10:
        return None
    db, voiced, midi, flat, cent, vib = F["db"], F["voiced"], F["midi"], F["flat"], F["cent"], F["vib_depth"]
    rows: list[dict[str, Any]] = []
    starts: list[int] = []
    for a in range(0, n - blk + 1, hop):
        b = a + blk
        v = voiced[a:b]
        act = F["active"][a:b]
        vratio = float(np.mean(v))
        if float(np.mean(act)) < 0.22 or int(np.sum(v)) < 10:
            continue
        runs = _block_runs(v, fh, bridge_s=0.05)
        max_run = max(runs) if runs else 0.0
        # 块内浊音起点数 / 秒（近似音节/换气频率）
        starts_cnt = int(np.sum(v[1:] & (~v[:-1]))) + (1 if v[0] else 0)
        trans_rate = starts_cnt / _BLOCK_S
        mv = midi[a:b][v & np.isfinite(midi[a:b])]
        p_std = float(np.std(mv)) if mv.size >= 4 else 0.0
        f_med = float(np.nanmedian(flat[a:b][act])) if act.any() else 0.0
        c_med = float(np.nanmedian(cent[a:b][act])) if act.any() else 1000.0
        l_med = float(np.nanmedian(db[a:b][act])) if act.any() else -60.0
        vdepth = float(np.nanmean(vib[a:b][v])) if v.any() else 0.0
        # 启发式「像唱程度」：长连续发声 + 少停顿 + 高浊音比 + 低平坦度 + 有颤音/音高变化
        sing_score = (
            1.0 * np.clip((max_run - 0.45) / 0.75, -1.0, 1.4)
            + 0.65 * np.clip((vratio - 0.58) / 0.32, -1.0, 1.0)
            + 0.60 * np.clip((1.9 - trans_rate) / 1.7, -1.0, 1.0)
            + 0.35 * np.clip((0.06 - f_med) / 0.07, -1.0, 1.0)
            + 0.25 * np.clip((p_std - 0.8) / 2.0, -1.0, 1.0)
            + 0.30 * np.clip(vdepth / 0.25, 0.0, 1.2)
        )
        rows.append({
            "a": a, "b": b, "t0": a * fh, "t1": b * fh,
            "max_run": round(max_run, 3), "vratio": round(vratio, 3),
            "trans_rate": round(trans_rate, 2), "pitch_std": round(p_std, 2),
            "flat": round(f_med, 4), "centroid": round(c_med, 0),
            "loudness_db": round(l_med, 1), "vib": round(vdepth, 3),
            "sing_score": round(float(sing_score), 3),
        })
        starts.append(a)
    if len(rows) < 10:
        return None
    score = np.array([r["sing_score"] for r in rows], dtype=float)
    X = np.vstack([
        np.array([r["max_run"] for r in rows], dtype=float),
        np.array([r["vratio"] for r in rows], dtype=float),
        np.array([r["trans_rate"] for r in rows], dtype=float),
        np.array([r["flat"] for r in rows], dtype=float),
        np.array([r["pitch_std"] for r in rows], dtype=float),
    ]).T
    mu = np.nanmean(X, axis=0)
    sd = np.nanstd(X, axis=0)
    sd = np.where(sd < 1e-6, 1.0, sd)
    Xz = (X - mu) / sd
    labels, centers = _kmeans2(Xz, score)
    if len(set(labels.tolist())) < 2:
        return None
    # 映射：平均 sing_score 高的簇为候选唱段
    mean_score = [float(np.mean(score[labels == k])) if np.any(labels == k) else -9.0 for k in (0, 1)]
    song_label = 0 if mean_score[0] >= mean_score[1] else 1
    labels = np.where(labels == song_label, 1, 0)
    labels = _median_filter_bool(labels, 5)
    if len(set(labels.tolist())) < 2:
        return None
    # 簇分离度 & 语义检查
    sep = float(np.linalg.norm(centers[0] - centers[1]) / np.sqrt(Xz.shape[1]))
    song_rows = [r for r, l in zip(rows, labels) if l == 1]
    speech_rows = [r for r, l in zip(rows, labels) if l == 0]
    if len(song_rows) < 5 or len(speech_rows) < 5:
        return None
    med = lambda arr, k: float(np.median([r[k] for r in arr]))
    if sep < 0.42:
        return None
    if abs(mean_score[1] - mean_score[0]) < 0.45:
        return None
    # 说段应更像「短促、多停顿」，唱段应更「长音、少停顿」；至少满足一项
    if not (
        med(song_rows, "max_run") >= med(speech_rows, "max_run") * 1.20
        or med(song_rows, "vratio") >= med(speech_rows, "vratio") + 0.07
        or med(song_rows, "trans_rate") <= med(speech_rows, "trans_rate") * 0.82
    ):
        return None
    # 说段应明显更像「短促、多停顿」；若两个簇都像持续歌唱（例如纯歌曲被按音区拆开），
    # 不应强行当作唱/说。块长 0.5 s，所以块内 max_run 上限约为 0.5 s。
    s_run, p_run = med(song_rows, "max_run"), med(speech_rows, "max_run")
    s_tr, p_tr = med(song_rows, "trans_rate"), med(speech_rows, "trans_rate")
    if s_run < 0.36:
        return None
    speech_choppy = (p_run <= max(0.38, s_run * 0.84)) or (p_tr >= max(3.2, s_tr * 1.5))
    if not speech_choppy:
        return None
    if p_run > 0.44 and p_tr < 2.5:
        return None
    # 合并相邻块 → 时间区间
    song_spans = [(r["t0"] - 0.0, r["t1"] + 0.0) for r, l in zip(rows, labels) if l == 1]
    speech_spans = [(r["t0"], r["t1"]) for r, l in zip(rows, labels) if l == 0]
    song_regions = _merge_intervals(song_spans, gap_s=0.45)
    speech_regions = _merge_intervals(speech_spans, gap_s=0.45)
    song_regions = [r for r in song_regions if r["duration"] >= 0.8]
    speech_regions = [r for r in speech_regions if r["duration"] >= 0.8]
    if not song_regions or not speech_regions:
        return None
    song_dur = sum(r["duration"] for r in song_regions)
    speech_dur = sum(r["duration"] for r in speech_regions)
    if song_dur < 1.4 or speech_dur < 1.4:
        return None
    return {
        "rows": rows, "labels": labels,
        "song_regions": song_regions, "speech_regions": speech_regions,
        "song_duration": round(song_dur, 2), "speech_duration": round(speech_dur, 2),
        "separation": round(sep, 2),
        "median_max_run": {"song": round(med(song_rows, "max_run"), 2), "speech": round(med(speech_rows, "max_run"), 2)},
        "median_trans_rate": {"song": round(med(song_rows, "trans_rate"), 2), "speech": round(med(speech_rows, "trans_rate"), 2)},
        "median_vratio": {"song": round(med(song_rows, "vratio"), 2), "speech": round(med(speech_rows, "vratio"), 2)},
    }


def _span_mask(n: int, fh: float, regions: list[dict[str, Any]]) -> np.ndarray:
    m = np.zeros(n, dtype=bool)
    for r in regions:
        a = max(0, int(round(float(r["start"]) / fh)))
        b = min(n, int(round(float(r["end"]) / fh)))
        if b > a:
            m[a:b] = True
    return m


def _compare_groups(F: dict[str, Any], seg: dict[str, Any]) -> dict[str, Any]:
    """按候选唱段/说段区间，比较混响尾音、底噪、音色与响度。"""
    n = int(F["n"])
    fh = float(F["frame_hop_s"])
    db, voiced, cent, midi, mfcc = F["db"], F["voiced"], F["cent"], F["midi"], F["mfcc"]
    active = F["active"]
    labels = seg["labels"]
    rows = seg["rows"]
    song_mask = np.zeros(n, dtype=bool)
    speech_mask = np.zeros(n, dtype=bool)
    for r, l in zip(rows, labels):
        if l == 1:
            song_mask[r["a"]:r["b"]] = True
        else:
            speech_mask[r["a"]:r["b"]] = True
    song_span = _span_mask(n, fh, seg["song_regions"])
    speech_span = _span_mask(n, fh, seg["speech_regions"])
    nf_global = float(F["noise_floor_db"])

    def _estimate_offsets(span_mask: np.ndarray) -> tuple[list[float], list[float], float | None, int]:
        """用能量包络找「发声结束」候选，估计发声结束后 120–360 ms 的余响高出底噪多少。"""
        vals = db[span_mask]
        nf_local = None
        if vals.size >= 30:
            med_span = float(np.median(vals))
            quiet = span_mask & (db < med_span - 12.0)
            # 只有确实存在足够多「低能量停顿帧」时才估计底噪；持续长音段没有停顿就返回 None，
            # 避免把歌声尾音当成本底噪声。
            if int(quiet.sum()) >= max(20, int(0.06 * vals.size)):
                nf_local = round(float(np.median(db[quiet])), 1)
        if nf_local is None:
            return [], [], None, 0
        cands: list[tuple[int, float]] = []
        for i in range(20, n - 40):
            if not span_mask[i]:
                continue
            if span_mask[i - 18:i].mean() < 0.7 or span_mask[i + 8:i + 22].mean() < 0.7:
                continue
            pre = float(np.median(db[i - 18:i - 3]))
            post = float(np.median(db[i + 8:i + 22]))
            if pre < nf_local + 8.0:
                continue
            drop = pre - post
            if drop >= 7.0:
                cands.append((i, drop))
        # 相邻 0.25 s 内只保留能量跌落最大的一个，避免同一尾音重复计数
        picked: list[tuple[int, float]] = []
        for i, drop in cands:
            if picked and i - picked[-1][0] < 25:
                if drop > picked[-1][1]:
                    picked[-1] = (i, drop)
            else:
                picked.append((i, drop))
        tails: list[float] = []
        drops: list[float] = []
        for i, drop in picked[:40]:
            tail_slice = db[i + 12:i + 36]
            if tail_slice.size < 8:
                continue
            tail_lv = float(np.median(tail_slice))
            tails.append(float(np.clip(tail_lv - nf_local, 0.0, 32.0)))
            drops.append(float(np.clip(drop, 0.0, 48.0)))
        return tails, drops, nf_local, len(picked)

    def group_basic(span_mask: np.ndarray, block_mask: np.ndarray) -> dict[str, Any]:
        act = block_mask & active
        vf = block_mask & voiced & active
        l_vals = db[act] if act.any() else np.array([np.nan])
        c_vals = cent[act] if act.any() else np.array([np.nan])
        tails, drops, nf_local, n_offsets = _estimate_offsets(span_mask)
        out: dict[str, Any] = {
            "loudness_db": round(float(np.nanmedian(l_vals)), 1),
            "centroid_hz": round(float(np.nanmedian(c_vals)), 0),
            "active_seconds": round(float(act.sum() * fh), 2),
            "voiced_seconds": round(float(vf.sum() * fh), 2),
            "noise_floor_db": nf_local,
            "offsets": int(n_offsets),
            "tail_margin_db": round(float(np.median(tails)), 1) if len(tails) >= 2 else None,
            "decay_drop_db": round(float(np.median(drops)), 1) if len(drops) >= 2 else None,
        }
        if vf.sum() >= 10:
            out["mfcc_mean"] = np.mean(mfcc[:, vf], axis=1).astype(float)
        else:
            out["mfcc_mean"] = None
        return out

    Gs = group_basic(song_span, song_mask)
    Gp = group_basic(speech_span, speech_mask)

    # MFCC 音色分布距离（以两组浊音帧的合并标准差归一化，避免量纲影响）
    timbre_dist = None
    if Gs["mfcc_mean"] is not None and Gp["mfcc_mean"] is not None:
        vs = song_mask & voiced & active
        vp = speech_mask & voiced & active
        if vs.sum() >= 10 and vp.sum() >= 10:
            all_f = mfcc[:, np.concatenate([np.where(vs)[0], np.where(vp)[0]])]
            sd = np.std(all_f, axis=1)
            sd = np.where(sd < 0.15, 0.15, sd)
            diff = (Gs["mfcc_mean"] - Gp["mfcc_mean"]) / sd
            timbre_dist = round(float(np.sqrt(np.mean(diff ** 2))), 2)

    loud_gap = round(float(Gs["loudness_db"] - Gp["loudness_db"]), 1)
    tail_gap = None
    if Gs["tail_margin_db"] is not None and Gp["tail_margin_db"] is not None:
        tail_gap = round(abs(float(Gs["tail_margin_db"]) - float(Gp["tail_margin_db"])), 1)
    nf_gap = None
    if Gs["noise_floor_db"] is not None and Gp["noise_floor_db"] is not None:
        nf_gap = round(abs(float(Gs["noise_floor_db"]) - float(Gp["noise_floor_db"])), 1)
    cent_ratio = float(Gs["centroid_hz"] / max(1.0, Gp["centroid_hz"]))
    cent_gap_oct = round(abs(float(np.log2(max(cent_ratio, 1e-3)))), 2)

    # 三类异常分（50 中性）
    room_parts: list[tuple[float, float]] = []
    if tail_gap is not None:
        room_parts.append((_piecewise(tail_gap, [(1.5, 35), (4.0, 50), (7.0, 62), (11.0, 75)]), 0.60))
    if nf_gap is not None:
        room_parts.append((_piecewise(nf_gap, [(2.5, 35), (5.0, 50), (8.0, 62), (12.0, 75)]), 0.40))
    room_score = None
    if room_parts:
        sw = sum(w for _, w in room_parts)
        room_score = sum(s * w for s, w in room_parts) / sw

    timbre_parts: list[tuple[float, float]] = []
    if timbre_dist is not None:
        timbre_parts.append((_piecewise(timbre_dist, [(0.7, 34), (1.1, 46), (1.6, 60), (2.2, 74)]), 0.70))
    timbre_parts.append((_piecewise(cent_gap_oct, [(0.35, 35), (0.75, 50), (1.15, 62), (1.60, 74)]), 0.30))
    timbre_score = sum(s * w for s, w in timbre_parts) / sum(w for _, w in timbre_parts)

    if loud_gap >= 0:
        loud_score = _piecewise(loud_gap, [(6.0, 35), (12.0, 46), (17.0, 60), (23.0, 74)])
    elif loud_gap >= -2.0:
        loud_score = 55.0
    else:
        loud_score = 62.0

    return {
        "song": Gs, "speech": Gp,
        "loudness_gap_db": loud_gap,
        "tail_gap_db": tail_gap,
        "noise_floor_gap_db": nf_gap,
        "timbre_distance": timbre_dist,
        "centroid_ratio": round(cent_ratio, 2),
        "centroid_gap_oct": cent_gap_oct,
        "room_score": round(room_score, 1) if room_score is not None else None,
        "timbre_score": round(float(timbre_score), 1),
        "loudness_score": round(float(loud_score), 1),
    }


def analyze_speech_song(audio: np.ndarray, sr: int, content_type: str = "song", source: str = "mix") -> dict[str, Any]:
    t0 = time.time()
    try:
        y = np.asarray(audio, dtype=np.float32).reshape(-1)
        if y.size < int(0.8 * sr):
            return speech_song_unavailable("音频过短（不足 0.8 秒），无法进行唱—说分段比较。", time.time() - t0, source)
        F = _extract_frames(y, sr)
        if F["n"] < 150 or int(np.sum(F["active"])) < 50:
            return speech_song_unavailable("有效人声帧不足，无法比较唱段与说段。", time.time() - t0, source)
        seg = _segment_blocks(F)
        if seg is None:
            return {
                "available": True,
                "applicable": False,
                "verdict": "not_applicable",
                "label": "未同时检出唱段与说段",
                "tone": "neutral",
                "headline": "未同时检出足够时长的唱段与说段",
                "summary": (
                    "在当前音频中没有同时找到足够时长且声学上可区分的「候选唱段」与「候选说段」"
                    "（各需 ≥1.4 s，且持续发声/停顿结构明显不同）。单人纯唱歌、纯说话、说唱/念白或分段过短都会不适用；"
                    "不影响综合分。"
                ),
                "score": None,
                "source": source,
                "components": [],
                "regions": [],
                "events": [],
                "metrics": {"analyzed_seconds": round(F["n"] * F["frame_hop_s"], 1), "f0_tracker": F["f0_tracker"]},
                "metrics_cards": [],
                "explanations": {"for_ai": [], "for_real": [], "caveats": [_caveat_text()]},
                "elapsed_seconds": round(time.time() - t0, 2),
            }

        comp = _compare_groups(F, seg)
        comps: list[dict[str, Any]] = []
        room_s = comp["room_score"]
        if room_s is not None:
            comps.append({
                "key": "room_mismatch",
                "name": "混响尾音 / 房间底噪",
                "weight": 0.40,
                "score": room_s,
                "headline": ("混响/底噪断层明显" if room_s >= 58 else "混响/底噪相近" if room_s <= 44 else "混响/底噪差异处于常见范围"),
                "detail": (
                    f"唱段尾音余响 {comp['song']['tail_margin_db'] if comp['song']['tail_margin_db'] is not None else '—'} dB"
                    f"（说段 {comp['speech']['tail_margin_db'] if comp['speech']['tail_margin_db'] is not None else '—'} dB，差 {comp['tail_gap_db'] if comp['tail_gap_db'] is not None else '—'} dB）；"
                    f"段内底噪 唱 {comp['song']['noise_floor_db']} dB / 说 {comp['speech']['noise_floor_db']} dB"
                    f"（差 {comp['noise_floor_gap_db'] if comp['noise_floor_gap_db'] is not None else '—'} dB）。"
                    "唱与说应共享同一房间与麦克风链路；混响尾音或底噪明显不同提示唱段可能换了声源/加了效果器，但舞台效果器与远近变化也能造成。"
                ),
            })
        comps.append({
            "key": "timbre_mismatch",
            "name": "音色 / 明亮度分布",
            "weight": 0.35,
            "score": comp["timbre_score"],
            "headline": ("音色分布断层明显" if comp["timbre_score"] >= 58 else "音色分布较接近" if comp["timbre_score"] <= 44 else "音色差异处于常见范围"),
            "detail": (
                f"浊音帧 MFCC(1–12) 标准化分布距离 {comp['timbre_distance'] if comp['timbre_distance'] is not None else '—'}；"
                f"谱质心 唱 {comp['song']['centroid_hz']:.0f} Hz / 说 {comp['speech']['centroid_hz']:.0f} Hz"
                f"（比值 {comp['centroid_ratio']:.2f}× / {comp['centroid_gap_oct']:.2f} 倍频程）；"
                f"响度 唱 {comp['song']['loudness_db']} dB / 说 {comp['speech']['loudness_db']} dB。"
                "唱歌与讲话本来在音高、共鸣和明亮度上就有差异，只有与混响/底噪/响度联合看才更有意义。"
            ),
        })
        comps.append({
            "key": "loudness_gap",
            "name": "唱说响度差",
            "weight": 0.25,
            "score": comp["loudness_score"],
            "headline": ("响度差极大或方向异常" if comp["loudness_score"] >= 58 else "响度差在常见范围" if comp["loudness_score"] <= 50 else "响度差偏大"),
            "detail": (
                f"唱段活跃帧中位响度 {comp['song']['loudness_db']} dB，说段 {comp['speech']['loudness_db']} dB，"
                f"差 {comp['loudness_gap_db']:+.1f} dB（唱减说）。真人在同一现场唱歌通常比说话更响，但 15 dB 以上或唱歌反而更轻时，"
                "可能涉及后挂音轨、自动增益或远近切换，需要结合混响/底噪判断。"
            ),
        })
        wsum = sum(c["weight"] for c in comps)
        for c in comps:
            c["weight"] = round(c["weight"] / wsum, 2)
        dw = round(1.0 - sum(c["weight"] for c in comps), 2)
        if dw != 0.0:
            comps[-1]["weight"] = round(comps[-1]["weight"] + dw, 2)
        for c in comps:
            c["weighted"] = round(c["score"] * c["weight"], 2)
            c["level"] = "ai" if c["score"] >= 58 else ("real" if c["score"] <= 42 else "neutral")
        raw_score = float(sum(c["score"] * c["weight"] for c in comps))
        fam_high = sum(1 for c in comps if c["score"] >= 57.0)
        # 防误报闸门：唱与说本来就会在明亮度、响度上明显不同；若没有可测的混响/底噪断层，
        # 仅凭音色+响度差异不升级为疑点（最多保持中性），避免把正常现场效果器/唱法当 AI。
        room_gate = room_s is not None and room_s >= 54.0
        if room_gate and fam_high >= 2:
            score = raw_score
        elif room_gate:
            score = min(raw_score, 55.0)
        else:
            score = min(raw_score, 54.0)
        score = float(np.clip(score, 10.0, 92.0))
        flag_ok = bool(room_gate and fam_high >= 2)

        if score >= 64 and flag_ok:
            verdict, label, tone = "suspicious", "唱—说声学断层明显", "ai"
            headline = "同段里的唱段与说段在混响/音色/响度上出现多维度断层"
        elif score >= 56 and flag_ok:
            verdict, label, tone = "weak", "唱—说声学断层弱疑点", "ai_soft"
            headline = "唱段与说段之间有多项声学差异同时偏高"
        elif score <= 42:
            verdict, label, tone = "natural", "唱—说差异较自然", "real"
            headline = "唱段与说段的混响、音色与响度差异落在常见现场范围"
        else:
            verdict, label, tone = "normal", "唱—说差异处于常见范围", "neutral"
            headline = "未检出跨多类线索的唱—说声学断层"

        # 主要时间区间（取最长说段/唱段作为切片锚点）
        song_regions = seg["song_regions"]
        speech_regions = seg["speech_regions"]
        main_song = max(song_regions, key=lambda r: (r["duration"], -r["start"]))
        main_speech = max(speech_regions, key=lambda r: (r["duration"], -r["start"]))

        def enrich_regions(regions: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
            out = []
            for reg in regions:
                a = int(round(reg["start"] / F["frame_hop_s"]))
                b = int(round(reg["end"] / F["frame_hop_s"]))
                m = np.zeros(F["n"], dtype=bool)
                m[max(0, a):min(F["n"], b)] = True
                act = m & F["active"]
                out.append({
                    "kind": kind,
                    **reg,
                    "loudness_db": round(float(np.nanmedian(F["db"][act])), 1) if act.any() else None,
                    "centroid_hz": round(float(np.nanmedian(F["cent"][act])), 0) if act.any() else None,
                })
            return out

        events = enrich_regions(song_regions, "singing_segment")[:5] + enrich_regions(speech_regions, "speech_segment")[:5]
        events.sort(key=lambda e: (e["start"], e["kind"]))

        # 证据条目：锚定在唱段（可疑段），说段作为对比基线写在详情里；完整唱/说区间写入 metrics/regions 供块表格直接切片
        for_ai: list[dict[str, Any]] = []
        for_real: list[dict[str, Any]] = []
        if verdict in ("suspicious", "weak"):
            for c in comps:
                if c["score"] < 57.0:
                    continue
                if c["key"] == "room_mismatch":
                    title = "唱段与说段混响尾音/底噪断层"
                    detail = (
                        f"唱段 {main_song['start']:.2f}–{main_song['end']:.2f} s：尾音余响 {comp['song']['tail_margin_db']} dB、"
                        f"底噪 {comp['song']['noise_floor_db']} dB；对比说段 {main_speech['start']:.2f}–{main_speech['end']:.2f} s："
                        f"尾音余响 {comp['speech']['tail_margin_db']} dB、底噪 {comp['speech']['noise_floor_db']} dB；"
                        f"尾音差 {comp['tail_gap_db']} dB、底噪差 {comp['noise_floor_gap_db']} dB。同房间/同麦下应较接近，舞台混响或换源均可造成。"
                    )
                elif c["key"] == "timbre_mismatch":
                    title = "唱段与说段音色/明亮度分布断层"
                    detail = (
                        f"唱段 {main_song['start']:.2f}–{main_song['end']:.2f} s 与说段 {main_speech['start']:.2f}–{main_speech['end']:.2f} s："
                        f"MFCC 分布距离 {comp['timbre_distance']}，谱质心 {comp['song']['centroid_hz']:.0f} Hz vs {comp['speech']['centroid_hz']:.0f} Hz"
                        f"（{comp['centroid_ratio']:.2f}×）；唱与说本来就会变亮/变暗，需与混响/底噪/响度联合解读。"
                    )
                else:
                    title = "唱段与说段响度差极大或方向异常"
                    detail = (
                        f"唱段 {main_song['start']:.2f}–{main_song['end']:.2f} s 中位响度 {comp['song']['loudness_db']} dB，"
                        f"说段 {main_speech['start']:.2f}–{main_speech['end']:.2f} s {comp['speech']['loudness_db']} dB，"
                        f"差值 {comp['loudness_gap_db']:+.1f} dB（唱减说）。"
                    )
                for_ai.append({
                    "title": title,
                    "detail": detail,
                    "strength": round(min(0.95, 0.40 + (c["score"] - 57.0) / 45.0), 2),
                    "key": c["key"],
                    "time_ranges": [[main_song["start"], main_song["end"]]],
                })
            for_ai.sort(key=lambda x: x.get("strength", 0), reverse=True)
        else:
            if (room_s is None or room_s <= 46.0) and -2.0 <= comp["loudness_gap_db"] <= 15.0 and comp["timbre_score"] <= 54.0:
                for_real.append({
                    "title": "唱段与说段的声学过渡较自然（同向线索）",
                    "detail": (
                        f"唱段 {main_song['start']:.2f}–{main_song['end']:.2f} s vs 说段 {main_speech['start']:.2f}–{main_speech['end']:.2f} s："
                        f"尾音差 {comp['tail_gap_db'] if comp['tail_gap_db'] is not None else '—'} dB、底噪差 {comp['noise_floor_gap_db'] if comp['noise_floor_gap_db'] is not None else '—'} dB、"
                        f"响度差 {comp['loudness_gap_db']:+.1f} dB；未同时出现多类声学断层。"
                    ),
                    "strength": 0.45,
                    "key": "speech_song_natural",
                    "time_ranges": [[main_song["start"], main_song["end"]]],
                })

        caveats = [
            _caveat_text(),
            "本模块不改综合 AI 概率，也不改变 AV 五分量或其他旁证；只有混响/底噪、音色、响度至少两类同时偏高时才会给出弱/强疑点，单一维度异常仅作描述。",
            "若使用 Demucs 分离人声，分离模型可能改变混响尾音、底噪和音色；直播/舞台的混响效果器、压缩、自动增益、伴奏闪避与远近话筒也会制造真实差异。",
            "说唱、念白、戏腔、美声、清唱、耳语、快歌与短于约 1.4 秒的说话段落常无法稳定分段；本模块不识别歌词、语言或说话人身份。",
        ]

        metrics = {
            "analyzed_seconds": round(F["n"] * F["frame_hop_s"], 1),
            "f0_tracker": F["f0_tracker"],
            "song_duration": seg["song_duration"],
            "speech_duration": seg["speech_duration"],
            "cluster_separation": seg["separation"],
            "block_song_max_run_median_s": seg["median_max_run"]["song"],
            "block_speech_max_run_median_s": seg["median_max_run"]["speech"],
            "block_song_transition_rate": seg["median_trans_rate"]["song"],
            "block_speech_transition_rate": seg["median_trans_rate"]["speech"],
            "song_loudness_db": comp["song"]["loudness_db"],
            "speech_loudness_db": comp["speech"]["loudness_db"],
            "loudness_gap_db": comp["loudness_gap_db"],
            "song_centroid_hz": comp["song"]["centroid_hz"],
            "speech_centroid_hz": comp["speech"]["centroid_hz"],
            "centroid_ratio": comp["centroid_ratio"],
            "centroid_gap_oct": comp["centroid_gap_oct"],
            "timbre_distance": comp["timbre_distance"],
            "song_tail_margin_db": comp["song"]["tail_margin_db"],
            "speech_tail_margin_db": comp["speech"]["tail_margin_db"],
            "tail_gap_db": comp["tail_gap_db"],
            "song_noise_floor_db": comp["song"]["noise_floor_db"],
            "speech_noise_floor_db": comp["speech"]["noise_floor_db"],
            "noise_floor_gap_db": comp["noise_floor_gap_db"],
            "room_score": comp["room_score"],
            "timbre_score": comp["timbre_score"],
            "loudness_score": comp["loudness_score"],
            "families_high": fam_high,
            "room_gate": bool(room_gate),
            "flag_ok": bool(flag_ok),
            "raw_weighted_score": round(raw_score, 1),
        }
        cards = [
            {"label": "唱—说响度差", "value": f"{comp['loudness_gap_db']:+.1f} dB",
             "hint": f"唱段 {comp['song']['loudness_db']} dB · 说段 {comp['speech']['loudness_db']} dB（唱减说；自然演唱通常更响）"},
            {"label": "混响尾音 / 底噪差",
             "value": f"{comp['tail_gap_db'] if comp['tail_gap_db'] is not None else '—'} dB / {comp['noise_floor_gap_db'] if comp['noise_floor_gap_db'] is not None else '—'} dB",
             "hint": f"尾音余响 唱 {comp['song']['tail_margin_db']} dB / 说 {comp['speech']['tail_margin_db']} dB；底噪 唱 {comp['song']['noise_floor_db']} / 说 {comp['speech']['noise_floor_db']} dB"},
            {"label": "音色分布距离", "value": f"{comp['timbre_distance'] if comp['timbre_distance'] is not None else '—'} · 质心 {comp['centroid_ratio']:.2f}×",
             "hint": "浊音帧 MFCC(1–12) 合并标准差归一化距离 + 谱质心比；唱与说本来不同，需联合多维度判断"},
            {"label": "候选唱段 / 说段", "value": f"{seg['song_duration']:.1f} s / {seg['speech_duration']:.1f} s",
             "hint": f"自动分段（0.5 s 块聚类，分离度 {seg['separation']}）；最长连续发声 唱 {seg['median_max_run']['song']} s vs 说 {seg['median_max_run']['speech']} s"},
        ]

        return {
            "available": True,
            "applicable": True,
            "verdict": verdict,
            "label": label,
            "tone": tone,
            "headline": headline,
            "summary": (
                f"自动分段得到候选唱段 {seg['song_duration']:.1f} s、候选说段 {seg['speech_duration']:.1f} s；"
                f"响度差 {comp['loudness_gap_db']:+.1f} dB、尾音差 {comp['tail_gap_db'] if comp['tail_gap_db'] is not None else '—'} dB、"
                f"底噪差 {comp['noise_floor_gap_db'] if comp['noise_floor_gap_db'] is not None else '—'} dB、MFCC 距离 {comp['timbre_distance'] if comp['timbre_distance'] is not None else '—'}；"
                f"综合指数 {score:.0f}/100（需混响/底噪可测且与音色/响度中至少两类同时偏高才升级；仅作旁证，不改综合概率）。"
                + ("" if room_gate else " 本次未获得可测的混响/底噪断层，已按保守闸门封顶，仅作描述。")
            ),
            "score": round(score, 1),
            "raw_weighted_score": round(raw_score, 1),
            "source": source,
            "components": comps,
            "regions": events,
            "main_singing": main_song,
            "main_speech": main_speech,
            "events": for_ai + for_real,
            "metrics": metrics,
            "metrics_cards": cards,
            "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
            "elapsed_seconds": round(time.time() - t0, 2),
        }
    except Exception as e:  # noqa: BLE001
        log.exception("speech-song analysis failed")
        return speech_song_unavailable(f"唱—说声学差异分析异常：{type(e).__name__}: {e}", time.time() - t0, source)