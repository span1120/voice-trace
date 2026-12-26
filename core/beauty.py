"""美颜 / 磨皮滤镜干扰评估（仅用于判断「人脸区域 AI 复核」是否可信，不是 AI 分数）。

背景
----
直播、短视频里的美颜 / 磨皮 / 瘦脸 / 美白会把皮肤纹理压平、抹掉毛孔与细小阴影，
使裁剪后的人脸在图像生成检测器（Smaug）眼里出现「过于干净、像合成图」的伪影，
从而把人脸区域 AI 概率抬高到 90%+。这类高分是滤镜/重编码造成的非特异性信号，
不能直接当作「局部换脸 / 数字人 / 局部重绘」的证据。

本模块只做可解释的轻量像素统计（不训练、不下载模型），输出 0–100「美颜 / 磨皮
疑似指数」：
1. 对 Haar 最大人脸框内做 YCrCb 肤色掩膜（只保留脸颊/额头等皮肤像素）；
2. 统一缩放到 256 px 宽，算皮肤像素的 Sobel 梯度中位数，与整张人脸框的
   强边缘 p95（眼睛、眉毛、唇线、发际、麦克风等）相比：
   `grad_ratio = median(|∇Y|_skin) / p95(|∇Y|_face)`；
   美颜磨皮越重，皮肤内部越平，grad_ratio 越小（同时眼睛/嘴唇仍然清晰）。
3. `flat_frac` = 皮肤像素中梯度低于 `max(1.2, 0.03 × p95)` 的占比；
   磨皮后大面积皮肤接近平坦。
4. `score = 100 × (0.60 × clip((0.22 − grad_ratio)/0.12, 0, 1)
                 + 0.40 × clip((flat_frac − 0.08)/0.17, 0, 1))`。
   ≥60 记为「美颜 / 磨皮滤镜疑似」，35–59 为「可能有轻度美颜 / 平滑」，<35 为
   「未见明显美颜 / 磨皮特征」。至少需要 3 个有效人脸帧才给结论，否则返回不可用。

重要边界
--------
- 这是对「皮肤被平滑」的像素启发式，不是美颜相机/美颜算法识别，也不是换脸鉴定。
- 舞台柔光、过曝、低分辨率、平台二次压缩、天生细腻皮肤、浓妆/遮瑕都可能降低
  grad_ratio 或抬高 flat_frac；侧脸、刘海、手持麦/手部遮挡、深肤色或强色光会
  让肤色掩膜不足，导致不可用或偏差。
- 指数高只能说明「人脸区域 AI 复核可能被美颜/磨皮干扰，不应单独当作 AI 人脸
  线索」；它不能证明人脸是真人，也不能排除带美颜滤镜的 AI 人脸。全画面图像
  生成概率由独立的逐帧融合模块给出，不因本模块改变。
"""
from __future__ import annotations

from typing import Any

import numpy as np

BEAUTY_VERSION = 1
BEAUTY_SUSPECTED_SCORE = 60.0
BEAUTY_POSSIBLE_SCORE = 35.0
BEAUTY_MIN_VALID_FRAMES = 3
BEAUTY_MIN_SKIN_PIXELS = 300
# 逐帧像素特征在 256 px 宽标准化人脸裁剪上测量
BEAUTY_NORM_WIDTH = 256
# 参考阈值（与 vision._extract_beauty_features 的像素计算配套）
BEAUTY_GRAD_RATIO_HIGH = 0.22
BEAUTY_GRAD_RATIO_SPAN = 0.12
BEAUTY_FLAT_LOW = 0.08
BEAUTY_FLAT_SPAN = 0.17
BEAUTY_FLAT_THR_FACTOR = 0.03


def _clip01(x: float) -> float:
    return float(max(0.0, min(1.0, x)))


def beauty_frame_score(grad_ratio: float, flat_frac: float) -> float:
    """由单帧 `grad_ratio` 与 `flat_frac` 计算该帧美颜/磨皮疑似分（0–100）。"""
    smooth = _clip01((BEAUTY_GRAD_RATIO_HIGH - float(grad_ratio)) / BEAUTY_GRAD_RATIO_SPAN)
    flat = _clip01((float(flat_frac) - BEAUTY_FLAT_LOW) / BEAUTY_FLAT_SPAN)
    return float(100.0 * (0.60 * smooth + 0.40 * flat))


def beauty_label(score: float | None, available: bool = True) -> str:
    if not available or score is None:
        return "美颜特征评估不可用（有效人脸帧不足）"
    if score >= BEAUTY_SUSPECTED_SCORE:
        return "美颜/磨皮滤镜疑似"
    if score >= BEAUTY_POSSIBLE_SCORE:
        return "可能有轻度美颜/平滑"
    return "未见明显美颜/磨皮特征"


def assess_beauty_features(frame_features: list[dict[str, Any] | None]) -> dict[str, Any]:
    """汇总逐帧美颜像素特征，输出可解释摘要。

    `frame_features` 每项为 `None` 或包含：
    `grad_ratio`、`flat_frac`、`skin_grad_med`、`face_edge_p95`、
    `skin_lum_mean`、`skin_px_ratio`、`face_width_px`（均来自 vision 的像素提取）。
    """
    valid: list[dict[str, Any]] = []
    per_frame: list[float | None] = []
    for feat in frame_features or []:
        if not feat:
            per_frame.append(None)
            continue
        try:
            gr = float(feat.get("grad_ratio"))
            ff = float(feat.get("flat_frac"))
        except (TypeError, ValueError):
            per_frame.append(None)
            continue
        if not (np.isfinite(gr) and np.isfinite(ff)):
            per_frame.append(None)
            continue
        sc = beauty_frame_score(gr, ff)
        per_frame.append(round(sc, 2))
        valid.append({**feat, "score": sc})

    total = len(frame_features or [])
    n = len(valid)
    base: dict[str, Any] = {
        "version": BEAUTY_VERSION,
        "available": False,
        "score": None,
        "label": beauty_label(None, available=False),
        "suspected": False,
        "level": "unavailable",
        "valid_frames": n,
        "total_frames": total,
        "per_frame_score": per_frame,
        "metrics": {
            "grad_ratio": None,
            "flat_frac": None,
            "skin_grad_med": None,
            "face_edge_p95": None,
            "skin_lum_mean": None,
            "skin_px_ratio": None,
            "face_width_px": None,
        },
        "thresholds": {
            "suspected_score": BEAUTY_SUSPECTED_SCORE,
            "possible_score": BEAUTY_POSSIBLE_SCORE,
            "min_valid_frames": BEAUTY_MIN_VALID_FRAMES,
            "grad_ratio_high": BEAUTY_GRAD_RATIO_HIGH,
            "flat_low": BEAUTY_FLAT_LOW,
        },
        "method": (
            "Haar 最大人脸框内 YCrCb 肤色掩膜（排除发丝/背景/唇缘）→ 统一缩放到 256 px 宽："
            "皮肤 Sobel 梯度中位 / 人脸强边缘 p95 = grad_ratio；皮肤平坦像素（梯度 < max(1.2, 0.03×p95)）占比 = flat_frac；"
            "美颜疑似分 = 100×(0.60×clip((0.22−grad_ratio)/0.12) + 0.40×clip((flat_frac−0.08)/0.17))。"
        ),
        "note": (
            "仅用于判断「人脸区域 AI 复核」是否受美颜/磨皮干扰，不参与画面 AI 概率，也不改写音频 AI 概率；"
            "不是美颜相机识别或换脸鉴定，不能证明或排除 AI 人脸。"
        ),
    }
    if n < BEAUTY_MIN_VALID_FRAMES:
        base["reason"] = f"有效肤色人脸帧不足（{n}/{BEAUTY_MIN_VALID_FRAMES} 帧），不给出美颜判断"
        return base

    def med(key: str) -> float:
        vals = [float(v[key]) for v in valid if v.get(key) is not None and np.isfinite(float(v[key]))]
        return float(np.median(vals)) if vals else 50.0

    score = float(np.median([v["score"] for v in valid]))
    suspected = bool(score >= BEAUTY_SUSPECTED_SCORE)
    level = "suspected" if suspected else ("possible" if score >= BEAUTY_POSSIBLE_SCORE else "not_obvious")
    base.update({
        "available": True,
        "score": round(score, 1),
        "label": beauty_label(score, available=True),
        "suspected": suspected,
        "level": level,
        "metrics": {
            "grad_ratio": round(med("grad_ratio"), 4),
            "flat_frac": round(med("flat_frac"), 4),
            "skin_grad_med": round(med("skin_grad_med"), 3),
            "face_edge_p95": round(med("face_edge_p95"), 2),
            "skin_lum_mean": round(med("skin_lum_mean"), 1),
            "skin_px_ratio": round(med("skin_px_ratio"), 4),
            "face_width_px": round(med("face_width_px"), 1),
        },
    })
    return base


def resolve_face_clue(p_ai_v: float, p_face_v: float | None, beauty_suspected: bool) -> dict[str, Any]:
    """决定画面判决与人脸复核是否可作为局部 AI 人脸线索。

    规则：
    - 全画面低于 50% 且人脸复核 ≥50%：只有在没有明显美颜/磨皮干扰时才置 `face_ai_clue`；
    - 若同时检出明显美颜/磨皮（`beauty_suspected=True`），保留全画面判决，并标记
      `face_review_confounded=True`，不把高人脸复核分当作局部 AI 线索；
    - 全画面 ≥50% 时维持全画面判决（`likely_ai`/`possible_ai`/`mixed` 等），不受影响。
    """
    if p_ai_v >= 85.0:
        verdict, label = "likely_ai", "高度疑似 AI 画面"
    elif p_ai_v >= 65.0:
        verdict, label = "possible_ai", "疑似 AI 画面"
    elif p_ai_v >= 35.0:
        verdict, label = "mixed", "画面证据混杂"
    elif p_ai_v >= 15.0:
        verdict, label = "likely_real", "倾向真实画面"
    else:
        verdict, label = "real", "高度倾向真实画面"
    face_high = bool(p_face_v is not None and float(p_face_v) >= 50.0)
    confounded = bool(face_high and beauty_suspected)
    clue = False
    if face_high and not beauty_suspected and p_ai_v < 50.0:
        verdict = "face_ai_clue"
        label = "全画面偏真实 · 人脸区域复核偏高" if p_ai_v < 35.0 else "全画面证据混杂 · 人脸区域复核偏高"
        clue = True
    return {
        "verdict": verdict,
        "label": label,
        "base_verdict": (
            "likely_ai" if p_ai_v >= 85.0 else
            "possible_ai" if p_ai_v >= 65.0 else
            "mixed" if p_ai_v >= 35.0 else
            "likely_real" if p_ai_v >= 15.0 else "real"
        ),
        "face_high": face_high,
        "face_ai_clue": clue,
        "face_review_confounded": confounded,
    }