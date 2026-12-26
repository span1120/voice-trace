"""神态—歌声情绪一致性（affect congruence）旁证模块。

用户的直觉很合理：真人唱歌时，情绪往往同时写在脸上和声音里；如果画面持续
开心笑意，歌声却始终低沉、偏暗，或者表情变化与歌声明暗/高低走向相反，可以
作为「神态与歌声情绪色彩不匹配」的旁证。

本模块刻意保持克制、透明，不做“读心术”：

1. 面部不使用黑箱情绪分类器，而是 MediaPipe 52 项表情 blendshape 中与效价
   相关的少数动作单元（嘴角上扬 mouthSmile、嘴角下撇 mouthFrown、降眉
   browDown、脸颊收紧 cheekSquint）与几何嘴角高度 `smile_geo` 交叉确认；
   「持续笑意」要求 blendshape 与几何线索同时满足阈值。
2. 声音不声称识别“悲伤/开心”，只构造可复核的「声学情绪代理」V：
   V = 0.55 * 音区 + 0.45 * 音色明暗 ∈ [-1, 1]
   音区以 C4（MIDI 60）为参考、±7 半音饱和；明暗以谱质心 1300 Hz 为参考、
   ±0.8 个八度饱和。V 越负 = 音区越低、音色越暗（“低沉偏暗”）；越正 =
   音区越高、音色越亮（“明亮高扬”）。它只是声学代理，不是情绪识别。
3. 静态失配：持续笑意 + 低沉偏暗嗓音（或皱眉/紧绷 + 明亮高扬声线），只在
   达到保守阈值时加分，其余保持中性。
4. 动态同步：先用最小二乘回归剔除「张口度 mar」对嘴角的机械拉伸，再把
   残余笑意动态与歌声情绪代理（平滑 0.8 s）做 Spearman 相关；显著负相关
   （歌声变亮/升高时笑意反而收）才加分，排除“高音张嘴→嘴角被拉平”的
   假相关。
5. 本模块只输出旁证，不改变 AV 五分量、声画置信度或综合 AI 概率。真实
   歌手的「营业微笑」、反讽/反差演绎、舞台风格、滤镜、遮挡与美颜都会造成
   失配，因此证据里始终附带反例与局限。
"""
from __future__ import annotations

from typing import Any

import numpy as np

# 保守阈值（在现有 AI / 真人样本上校核：真人 db66 21% 笑意帧、V=-0.20 不触发；
# 真人 f5f5 无持续笑意、动态残差相关≈0；仅明确的持续笑意/极端音区才加分）
SMILE_BS_TH = 0.30
SMILE_GEO_TH = 0.035
SMILE_FRAC_SOME = 0.22
SMILE_FRAC_STRONG = 0.35
NEG_FRAME_TH = 0.25
NEG_FRAC_SOME = 0.12
NEG_FRAC_STRONG = 0.20
V_LOW_MILD = -0.25
V_LOW_STRONG = -0.35
V_HIGH_MILD = 0.30
V_HIGH_STRONG = 0.45
MIDI_REF = 60.0
MIDI_SPAN = 7.0
CENT_REF = 1300.0
CENT_SPAN_OCT = 0.8
SMOOTH_S = 0.8
STATIC_WEIGHT = 0.55
DYNAMIC_WEIGHT = 0.45

_NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def _note_name(midi: float) -> str:
    n = int(round(float(midi)))
    return f"{_NOTE_NAMES[n % 12]}{n // 12 - 1}"


def _fill_nan(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=float).copy()
    ok = np.isfinite(x)
    if ok.sum() < 2:
        return np.zeros_like(x)
    return np.interp(np.arange(len(x)), np.where(ok)[0], x[ok])


def _smooth(x: np.ndarray, win: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    if win <= 1 or len(x) < win:
        return x
    k = np.ones(int(win), dtype=float) / float(win)
    pad = int(win) // 2
    if pad > 0 and len(x) > pad:
        xp = np.concatenate([np.full(pad, x[0]), x, np.full(pad, x[-1])])
        return np.convolve(xp, k, mode="same")[pad:pad + len(x)]
    return np.convolve(x, k, mode="same")


def _z_masked(x: np.ndarray, mask: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    vals = x[mask & np.isfinite(x)]
    if len(vals) < 3:
        return np.zeros_like(x)
    return (x - float(np.mean(vals))) / (float(np.std(vals)) + 1e-9)


def _residualize(y: np.ndarray, x: np.ndarray) -> np.ndarray:
    """线性回归 y = a + b*x 的残差；只对有限值拟合，NaN 原样保留。"""
    y = np.asarray(y, dtype=float)
    x = np.asarray(x, dtype=float)
    out = np.full_like(y, np.nan)
    ok = np.isfinite(y) & np.isfinite(x)
    if ok.sum() < 12:
        return out
    xx = x[ok]
    yy = y[ok]
    var = float(np.var(xx))
    if var < 1e-12:
        out[ok] = yy - float(np.mean(yy))
        return out
    beta = float(np.cov(xx, yy, bias=True)[0, 1] / var)
    alpha = float(np.mean(yy) - beta * np.mean(xx))
    out[ok] = yy - (alpha + beta * xx)
    return out


def _spearman(x: np.ndarray, y: np.ndarray, min_n: int = 30) -> dict[str, Any]:
    from scipy.stats import spearmanr

    ok = np.isfinite(x) & np.isfinite(y)
    n = int(ok.sum())
    if n < max(10, min_n):
        return {"rho": None, "p": None, "n": n}
    res = spearmanr(x[ok], y[ok])
    return {"rho": round(float(res.statistic), 3),
            "p": float(f"{float(res.pvalue):.3g}"), "n": n}


def _unavailable(reason: str) -> dict[str, Any]:
    return {
        "available": False, "applicable": False, "verdict": "unavailable",
        "label": "不适用", "headline": "神态—歌声情绪一致性：不适用",
        "score": None, "summary": reason, "components": [], "metrics": {},
        "metrics_cards": [], "explanations": {"for_ai": [], "for_real": [], "caveats": []},
    }


def _vocal_desc(v: float) -> str:
    if v <= V_LOW_STRONG:
        return "低沉偏暗"
    if v <= -0.12:
        return "略偏低沉"
    if v < 0.12:
        return "中性"
    if v < V_HIGH_STRONG:
        return "略偏明亮"
    return "明亮高扬"


def analyze_affect_congruence(
    t_grid: np.ndarray,
    fps: float,
    face: dict[str, np.ndarray],
    vocal: dict[str, Any],
) -> dict[str, Any]:
    """比较面部效价线索与歌声声学情绪代理，输出旁证分项。

    face: bs_smile / bs_frown / bs_brow_down / bs_brow_inner / smile_geo / mar
          （均为与 t_grid 对齐的数组；blendshape 缺失时可为 NaN）。
    vocal: midi_g / cent_g / db_g / voiced_g（与 t_grid 对齐）以及
           raw_midi / raw_cent / raw_db / raw_voiced / noise_floor_db（帧级）。
    """
    t_grid = np.asarray(t_grid, dtype=float)
    n = len(t_grid)
    if n < 24 or fps <= 0:
        return _unavailable("片段过短，无法比较神态与歌声情绪色彩。")
    dur = float(n / fps)

    midi_g = np.asarray(vocal["midi_g"], dtype=float)
    cent_g = np.asarray(vocal["cent_g"], dtype=float)
    db_g = np.asarray(vocal["db_g"], dtype=float)
    voiced_g = np.asarray(vocal["voiced_g"], dtype=bool)
    nf = float(vocal.get("noise_floor_db", -60.0))
    vmask = (
        voiced_g & np.isfinite(midi_g) & np.isfinite(cent_g) & np.isfinite(db_g)
        & (db_g > nf + 4.0)
    )
    if int(vmask.sum()) < max(20, int(2.5 * fps)):
        return _unavailable("有效歌声帧不足（少于 2.5 秒），无法比较神态与歌声情绪。")

    # ---------- 1) 帧级歌声统计：音区 + 明暗 → 声学情绪代理 V ----------
    raw_midi = np.asarray(vocal.get("raw_midi", []), dtype=float)
    raw_cent = np.asarray(vocal.get("raw_cent", []), dtype=float)
    raw_db = np.asarray(vocal.get("raw_db", []), dtype=float)
    raw_voiced = np.asarray(vocal.get("raw_voiced", []), dtype=bool)
    if len(raw_midi) >= 10 and len(raw_midi) == len(raw_cent) == len(raw_db) == len(raw_voiced):
        raw_ok = raw_voiced & np.isfinite(raw_midi) & np.isfinite(raw_cent) & np.isfinite(raw_db) & (raw_db > nf + 4.0)
        midi_med = float(np.median(raw_midi[raw_ok])) if int(raw_ok.sum()) >= 10 else float(np.median(midi_g[vmask]))
        cent_med = float(np.median(raw_cent[raw_ok])) if int(raw_ok.sum()) >= 10 else float(np.median(cent_g[vmask]))
        voiced_seconds = float(raw_ok.sum()) * 0.01  # A 特征默认 10 ms 帧移
    else:
        midi_med = float(np.median(midi_g[vmask]))
        cent_med = float(np.median(cent_g[vmask]))
        voiced_seconds = float(vmask.sum() / fps)

    register = float(np.clip((midi_med - MIDI_REF) / MIDI_SPAN, -1.0, 1.0))
    brightness = float(np.clip(np.log2(max(cent_med, 50.0) / CENT_REF) / CENT_SPAN_OCT, -1.0, 1.0))
    v_val = 0.55 * register + 0.45 * brightness
    v_desc = _vocal_desc(v_val)

    # ---------- 2) 面部静态线索 ----------
    smile_geo = np.asarray(face.get("smile_geo", np.full(n, np.nan)), dtype=float)
    bs_smile = np.asarray(face.get("bs_smile", np.full(n, np.nan)), dtype=float)
    bs_frown = np.asarray(face.get("bs_frown", np.full(n, np.nan)), dtype=float)
    bs_brow_down = np.asarray(face.get("bs_brow_down", np.full(n, np.nan)), dtype=float)
    bs_brow_inner = np.asarray(face.get("bs_brow_inner", np.full(n, np.nan)), dtype=float)
    mar = np.asarray(face.get("mar", np.full(n, np.nan)), dtype=float)

    geo_ok = vmask & np.isfinite(smile_geo) & np.isfinite(mar)
    use_bs = np.isfinite(bs_smile) & np.isfinite(bs_frown) & np.isfinite(bs_brow_down)
    fmask_bs = geo_ok & use_bs
    min_face = max(20, int(2.0 * fps))
    face_src = "blendshape+geometry" if int(fmask_bs.sum()) >= min_face else "geometry_only"
    fmask = fmask_bs if face_src == "blendshape+geometry" else geo_ok
    face_seconds = float(fmask.sum() / fps)

    smile_frac = 0.0
    neg_frac = 0.0
    smile_med = float("nan")
    smile_p90 = float("nan")
    neg_val_med = float("nan")
    if int(fmask.sum()) >= min_face:
        ge = smile_geo[fmask]
        if face_src == "blendshape+geometry":
            sm = bs_smile[fmask]
            smile_frames = (sm >= SMILE_BS_TH) & (ge >= SMILE_GEO_TH)
            neg_score = bs_frown[fmask] + bs_brow_down[fmask]
            neg_frames = (neg_score >= NEG_FRAME_TH) & (sm < 0.10)
            smile_med = float(np.median(sm))
            smile_p90 = float(np.percentile(sm, 90))
            neg_val_med = float(np.median(neg_score))
        else:
            smile_frames = ge >= 0.050
            neg_frames = np.zeros_like(smile_frames, dtype=bool)
        smile_frac = float(np.mean(smile_frames))
        neg_frac = float(np.mean(neg_frames))
    geo_med = float(np.median(smile_geo[fmask])) if int(fmask.sum()) >= min_face else float("nan")

    if smile_frac >= SMILE_FRAC_STRONG:
        face_desc = f"持续笑意（{smile_frac * 100:.0f}% 有效帧）"
    elif smile_frac >= SMILE_FRAC_SOME:
        face_desc = f"较多笑意（{smile_frac * 100:.0f}% 有效帧）"
    elif neg_frac >= NEG_FRAC_SOME:
        face_desc = f"偏皱眉/紧绷（{neg_frac * 100:.0f}% 有效帧）"
    else:
        face_desc = "未见持续笑意/皱眉"

    # ---------- 3) 静态失配评分（55%） ----------
    static_pts = 0.0
    static_dir = "neutral"
    smile_strong = smile_frac >= SMILE_FRAC_STRONG
    smile_some = smile_frac >= SMILE_FRAC_SOME
    neg_strong = neg_frac >= NEG_FRAC_STRONG
    neg_some = neg_frac >= NEG_FRAC_SOME
    if int(fmask.sum()) >= min_face:
        if smile_strong and v_val <= V_LOW_STRONG:
            static_pts, static_dir = 26.0, "smile_vs_low_dark_strong"
        elif smile_strong and v_val <= V_LOW_MILD:
            static_pts, static_dir = 20.0, "smile_vs_low_dark"
        elif smile_some and v_val <= V_LOW_STRONG:
            static_pts, static_dir = 18.0, "smile_vs_low_dark"
        elif smile_some and v_val <= V_LOW_MILD:
            static_pts, static_dir = 12.0, "smile_vs_low_dark_mild"
        elif neg_strong and v_val >= V_HIGH_STRONG:
            static_pts, static_dir = 22.0, "tense_face_vs_bright_voice"
        elif neg_some and v_val >= V_HIGH_MILD:
            static_pts, static_dir = 12.0, "tense_face_vs_bright_voice_mild"
        elif smile_some and v_val >= 0.25:
            static_pts, static_dir = -6.0, "smile_with_bright_voice"
        elif neg_some and v_val <= -0.25:
            static_pts, static_dir = -4.0, "tense_face_with_low_voice"
    static_score = float(np.clip(50.0 + static_pts, 5.0, 95.0))

    if static_dir.startswith("smile_vs_low_dark"):
        static_hl = "持续笑意，但歌声低沉偏暗：神态与情绪色彩失配"
        static_detail = (
            f"在 {face_seconds:.1f} s 有效人脸—有声帧中，{smile_frac * 100:.0f}% 的帧同时满足嘴角上扬 blendshape≥{SMILE_BS_TH:.2f} "
            f"与几何嘴角上移≥{SMILE_GEO_TH:.3f} 眼距（微笑中位 {('—' if not np.isfinite(smile_med) else f'{smile_med:.2f}')}，"
            f"嘴角上移中位 {geo_med:+.3f}）。同期浊音中位基频相当于 MIDI {midi_med:.1f}（约 {_note_name(midi_med)}，音区分 {register:+.2f}），"
            f"谱质心中位 {cent_med:.0f} Hz（明暗分 {brightness:+.2f}），声学情绪代理 V={v_val:+.2f}（{v_desc}）。"
            "表情呈积极笑意而声音处于低音区、偏暗，情绪色彩不一致：真人演唱会随情绪带入神态，若神态长期与歌声脱节，"
            "常见于「另配音轨/对口型」或声音情绪并非画面本人此刻唱出；只作旁证。"
        )
    elif static_dir.startswith("tense_face_vs_bright_voice"):
        static_hl = "神态偏紧绷/皱眉，但歌声明亮高扬：情绪色彩失配"
        static_detail = (
            f"在 {face_seconds:.1f} s 有效帧中，{neg_frac * 100:.0f}% 的帧呈皱眉/降眉（嘴角下撇+降眉指数中位 "
            f"{('—' if not np.isfinite(neg_val_med) else f'{neg_val_med:.2f}')}）且少见笑意；同期歌声 MIDI 中位 {midi_med:.1f}"
            f"（约 {_note_name(midi_med)}）、谱质心 {cent_med:.0f} Hz，声学情绪代理 V={v_val:+.2f}（{v_desc}）。"
            "神态偏负面/紧绷却配明亮高扬声线，方向不一致；也可能是投入、舞台风格或反讽演绎，仅作旁证。"
        )
    elif static_dir == "smile_with_bright_voice":
        static_hl = "持续笑意与明亮高扬声线同向"
        static_detail = (
            f"{smile_frac * 100:.0f}% 有效帧呈持续笑意；同期歌声 MIDI 中位 {midi_med:.1f}（约 {_note_name(midi_med)}）、"
            f"谱质心 {cent_med:.0f} Hz，V={v_val:+.2f}（{v_desc}）。神态与歌声情绪色彩同向，符合真人情绪联动，"
            "但 AI 视频也可以生成“笑脸+明亮歌声”，不能据此证明真实。"
        )
    elif static_dir == "tense_face_with_low_voice":
        static_hl = "紧绷神态与低沉偏暗声线同向"
        static_detail = (
            f"{neg_frac * 100:.0f}% 有效帧呈皱眉/降眉，同期 V={v_val:+.2f}（{v_desc}，MIDI {midi_med:.1f}、"
            f"谱质心 {cent_med:.0f} Hz），神态与歌声色彩同向；仅作弱支持。"
        )
    else:
        static_hl = "神态与歌声情绪色彩未见明显失配"
        static_detail = (
            f"有效人脸—有声帧 {face_seconds:.1f} s：持续笑意帧 {smile_frac * 100:.0f}%（阈值 ≥{SMILE_FRAC_SOME * 100:.0f}% 才计入），"
            f"皱眉/降眉帧 {neg_frac * 100:.0f}%；同期歌声 MIDI 中位 {midi_med:.1f}（约 {_note_name(midi_med)}）、"
            f"谱质心 {cent_med:.0f} Hz，声学情绪代理 V={v_val:+.2f}（{v_desc}）。未达到保守失配阈值，按中性处理。"
        )

    # ---------- 4) 动态同步评分（45%）：控制张口度后的笑意残差 vs 歌声情绪代理 ----------
    dyn_rho: float | None = None
    dyn_p: float | None = None
    dyn_n = 0
    dyn_score = 50.0
    dyn_note = ""
    dynamic_ok = False
    if face_src == "blendshape+geometry":
        face_raw = 0.65 * _fill_nan(bs_smile) + 0.35 * np.clip(_fill_nan(smile_geo) / 0.055, -1.0, 1.0)
    else:
        face_raw = np.clip(_fill_nan(smile_geo) / 0.055, -1.0, 1.0)
    mar_fill = _fill_nan(mar)
    res_face = _residualize(face_raw, mar_fill)
    # 动态比较只看有效人脸帧（且为浊音/有声帧）
    dm = vmask & geo_ok & np.isfinite(res_face)
    if face_src == "blendshape+geometry":
        dm = dm & use_bs
    min_dyn = max(30, int(4.0 * fps))
    if int(dm.sum()) >= min_dyn and (dm.sum() / fps) >= 4.0:
        midi_z = _z_masked(_fill_nan(midi_g), vmask)
        cent_log = np.log2(np.maximum(_fill_nan(cent_g), 50.0))
        cent_z = _z_masked(cent_log, vmask)
        voice_raw = 0.55 * midi_z + 0.45 * cent_z
        win = max(4, int(round(SMOOTH_S * fps)))
        fv = _smooth(np.where(np.isfinite(res_face), res_face, 0.0), win)
        vv = _smooth(np.where(np.isfinite(voice_raw), voice_raw, 0.0), win)
        fv = np.where(dm, fv, np.nan)
        vv = np.where(dm, vv, np.nan)
        f_std = float(np.nanstd(fv))
        v_std = float(np.nanstd(vv))
        if f_std < 0.012 or v_std < 0.15:
            dyn_note = "笑意动态或歌声明暗/高低起伏过小，动态同步按中性 50 处理。"
        else:
            st = _spearman(fv, vv, min_n=min_dyn)
            dyn_rho, dyn_p, dyn_n = st.get("rho"), st.get("p"), int(st.get("n") or 0)
            if dyn_rho is not None and dyn_p is not None:
                dynamic_ok = True
                if dyn_rho <= -0.50 and dyn_p < 0.001:
                    dyn_score = 72.0
                elif dyn_rho <= -0.35 and dyn_p < 0.01:
                    dyn_score = 63.0
                elif dyn_rho <= -0.22 and dyn_p < 0.05:
                    dyn_score = 56.0
                elif dyn_rho >= 0.35 and dyn_p < 0.01:
                    dyn_score = 42.0
                elif dyn_rho >= 0.20 and dyn_p < 0.05:
                    dyn_score = 46.0
                else:
                    dyn_score = 50.0
    else:
        dyn_note = "有效人脸—有声配对帧不足 4 秒，动态同步按中性 50 处理。"

    if dynamic_ok and dyn_rho is not None:
        if dyn_score >= 62:
            dyn_hl = "嘴角笑意变化与歌声明暗/高低走向相反（已控制张口度）"
            dyn_detail = (
                f"剔除张口度 mar 对嘴角的机械拉伸后，残余笑意动态与歌声情绪代理（0.55×音高 z + 0.45×谱质心 z，0.8 s 平滑）"
                f"的 Spearman ρ={dyn_rho:+.2f}（p={dyn_p:.2g}，n={dyn_n}，约 {dyn_n / fps:.1f} s）。"
                "正常演唱时神态与声音情绪通常同向起伏；显著反向（歌声变亮/升高时笑意反而收，或歌声变暗时笑意反而强）"
                "提示两套表达节奏可能不同步，作为动态失配旁证。"
            )
        elif dyn_score >= 56:
            dyn_hl = "嘴角笑意变化与歌声走向偏反向"
            dyn_detail = (
                f"控制张口度后，残余笑意动态与歌声情绪代理 Spearman ρ={dyn_rho:+.2f}（p={dyn_p:.2g}，n={dyn_n}）。"
                "存在弱反向关系，可能来自表演风格、遮挡或滤镜，仅作弱旁证。"
            )
        elif dyn_score <= 46:
            dyn_hl = "嘴角笑意随歌声明暗/高低同向变化"
            dyn_detail = (
                f"控制张口度后，残余笑意动态与歌声情绪代理 Spearman ρ={dyn_rho:+.2f}（p={dyn_p:.2g}，n={dyn_n}）。"
                "神态与歌声情绪同向起伏，符合真人情绪联动；但仅作旁证，不能证明不是 AI 生成。"
            )
        else:
            dyn_hl = "嘴角笑意变化与歌声走向处于常见范围"
            dyn_detail = (
                f"控制张口度后，残余笑意动态与歌声情绪代理 Spearman ρ={dyn_rho:+.2f}（p={dyn_p:.2g}，n={dyn_n}）。"
                "未达到反向阈值，按中性处理。"
            )
    else:
        dyn_hl = "动态同步中性（数据不足或起伏不足）"
        dyn_detail = dyn_note + (
            f"动态 rho={('—' if dyn_rho is None else f'{dyn_rho:+.2f}')}。"
        )

    score = float(np.clip(STATIC_WEIGHT * static_score + DYNAMIC_WEIGHT * dyn_score, 5.0, 95.0))

    if score >= 62:
        verdict, label = "suspicious", "神态与歌声情绪失配"
        headline = "神态与歌声情绪存在明显失配（笑意/紧绷与歌声低沉/明亮方向相反或不同步）"
    elif score >= 56:
        verdict, label = "weak", "神态—歌声情绪弱疑点"
        headline = "神态与歌声情绪存在弱失配"
    elif score <= 44:
        verdict, label = "natural", "神态与歌声情绪自然同向"
        headline = "神态与歌声情绪色彩同向、动态较自然"
    else:
        verdict, label = "normal", "神态与歌声情绪大致一致"
        headline = "神态与歌声情绪一致性处于常见范围"

    comps = [
        {
            "key": "affect_static_mismatch", "name": "神态—歌声情绪色彩",
            "weight": STATIC_WEIGHT, "score": round(static_score, 1),
            "weighted": round(static_score * STATIC_WEIGHT, 2),
            "level": ("ai" if static_score >= 58 else ("real" if static_score <= 42 else "neutral")),
            "headline": static_hl, "detail": static_detail,
            "direction": static_dir,
        },
        {
            "key": "affect_dynamic_coupling", "name": "表情—歌声情绪同步",
            "weight": DYNAMIC_WEIGHT, "score": round(dyn_score, 1),
            "weighted": round(dyn_score * DYNAMIC_WEIGHT, 2),
            "level": ("ai" if dyn_score >= 58 else ("real" if dyn_score <= 42 else "neutral")),
            "headline": dyn_hl, "detail": dyn_detail,
        },
    ]

    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    for c in comps:
        st = round(abs(c["score"] - 50.0) / 50.0, 2)
        item = {"title": f"{c['name']}：{c['headline']}", "detail": c["detail"], "strength": st, "key": c["key"]}
        if c["score"] >= 58:
            for_ai.append(item)
        elif c["score"] <= 42:
            for_real.append(item)
    for_ai.sort(key=lambda x: x["strength"], reverse=True)
    for_real.sort(key=lambda x: x["strength"], reverse=True)

    caveats = [
        "本项不是情绪识别或读心术：面部只用 MediaPipe 表情 blendshape（嘴角上扬/下撇、降眉等）与几何嘴角高度作为「积极/紧绷神态线索」，"
        "声音只用音区高低与音色明暗构造「声学情绪代理」，不识别“悲伤/开心”，也不知道歌词内容、性格、舞台设定或真实感受。",
        "真人在悲伤歌里保持微笑（营业微笑、紧张、习惯性表情）、在欢快歌里皱眉投入、闭眼、反讽/反差演绎都很常见；"
        "短片段、美颜滤镜、墨镜、刘海、侧脸、低头、手持麦遮挡、低分辨率、15 fps 抽帧、人声分离不净与混响都会造成假失配或漏检。",
        "音区与明暗阈值以 C4（MIDI 60）和 1300 Hz 为参考中点，未按性别、声部、语言、曲风、录音增益单独校准；"
        "中低音男声或暗音色本身不构成疑点，必须结合持续笑意/紧绷证据同时出现。",
        "动态同步先线性剔除张口度（mar）对嘴角的机械影响，但无法完全排除咬字、麦克风距离、镜头仰俯与面部追踪抖动；"
        "本模块只作旁证，不改写 AV 五分量、声画置信度与综合 AI 概率，必须与口型/元音/气口、音频模型及人工听审交叉验证。",
    ]

    metrics = {
        "face_source": face_src,
        "face_seconds": round(face_seconds, 2),
        "voice_seconds": round(voiced_seconds, 2),
        "smile_frames_pct": round(smile_frac * 100.0, 1),
        "tense_frames_pct": round(neg_frac * 100.0, 1),
        "smile_bs_median": None if not np.isfinite(smile_med) else round(smile_med, 3),
        "smile_bs_p90": None if not np.isfinite(smile_p90) else round(smile_p90, 3),
        "smile_geo_median_iod": None if not np.isfinite(geo_med) else round(geo_med, 4),
        "tense_face_score_median": None if not np.isfinite(neg_val_med) else round(neg_val_med, 3),
        "vocal_midi_median": round(midi_med, 1),
        "vocal_note": _note_name(midi_med),
        "vocal_centroid_median_hz": round(cent_med, 0),
        "vocal_register_score": round(register, 3),
        "vocal_brightness_score": round(brightness, 3),
        "vocal_valence_proxy": round(v_val, 3),
        "static_score": round(static_score, 1),
        "static_points": static_pts,
        "static_direction": static_dir,
        "dynamic_rho": dyn_rho,
        "dynamic_p": dyn_p,
        "dynamic_n": dyn_n,
        "dynamic_score": round(dyn_score, 1),
        "dynamic_control": "mouth_aspect_ratio_linear_residual",
        "thresholds": {
            "smile_bs": SMILE_BS_TH, "smile_geo_iod": SMILE_GEO_TH,
            "smile_frac_some": SMILE_FRAC_SOME, "smile_frac_strong": SMILE_FRAC_STRONG,
            "v_low_mild": V_LOW_MILD, "v_low_strong": V_LOW_STRONG,
            "v_high_mild": V_HIGH_MILD, "v_high_strong": V_HIGH_STRONG,
            "static_weight": STATIC_WEIGHT, "dynamic_weight": DYNAMIC_WEIGHT,
        },
        "note": "神态—歌声情绪一致性只作旁证，不单独定性，也不改写 AV 五分量、声画置信度与综合 AI 概率；需结合表演风格、遮挡、滤镜与人工听审复核。",
    }

    smile_v = "—" if not np.isfinite(smile_med) else f"{smile_med:.2f}"
    geo_v = "—" if not np.isfinite(geo_med) else f"{geo_med:+.3f}"
    metrics_cards = [
        {"label": "神态倾向",
         "value": (face_desc),
         "hint": (f"MediaPipe 表情 blendshape：持续笑意帧 {smile_frac * 100:.0f}% / 皱眉降眉帧 {neg_frac * 100:.0f}%；"
                  f"微笑中位 {smile_v}、嘴角上移 {geo_v} 眼距（blendshape≥{SMILE_BS_TH:.2f} 且几何≥{SMILE_GEO_TH:.3f} 才算笑意帧）")},
        {"label": "歌声情绪代理",
         "value": f"V={v_val:+.2f} · {v_desc}",
         "hint": (f"浊音中位 MIDI {midi_med:.1f}（约 {_note_name(midi_med)}，音区分 {register:+.2f}）· 谱质心 {cent_med:.0f} Hz（明暗分 {brightness:+.2f}）；"
                  "V=-1 低沉偏暗～+1 明亮高扬，是声学代理而非情绪识别")},
        {"label": "神态—歌声失配",
         "value": f"静态 {static_score:.0f} · 动态 {dyn_score:.0f}",
         "hint": (f"静态看整体笑意/紧绷与歌声低沉/明亮是否反向；动态看控制张口度后的笑意变化与歌声明暗/高低走向 "
                  f"ρ={('—' if dyn_rho is None else f'{dyn_rho:+.2f}')}"
                  f"（p={('—' if dyn_p is None else f'{dyn_p:.2g}')}）；仅作旁证不改分")},
    ]

    return {
        "available": True, "applicable": True, "verdict": verdict, "label": label,
        "headline": headline, "score": round(score, 1), "summary": headline,
        "components": comps, "metrics": metrics, "metrics_cards": metrics_cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
    }