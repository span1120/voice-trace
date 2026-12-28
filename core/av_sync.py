"""视频声画跨模态一致性取证（Audio-Visual Consistency Forensics）。

科学假设（可反驳）：
- 真实演唱/说话时，声带驱动的几个声学量会与可见的构音/表情动作在约 0–200 ms 内耦合：
    1) 音节能量包络 ↔ 口型开合幅度（1.5–6 Hz 音节频带）；
    2) 元音开口度（LPC 第一共振峰 F1 的帧间变化）↔ 下颌/口裂开合（inner-lip gap）；
    3) 基频 F0 与音量变化 ↔ 眉眼/唇形/头部动作（"声音牵动表情"）。
- 如果音轨是预录/AI 合成、画面表演者在对口型或"表演唱歌"，口型动作更可能由视觉节拍、
  记忆或夸张表演驱动，表现为：音节级同步弱、零延迟下口型与音量脱节或反向、
  表情动作系统性地先于声音（负延迟）、元音开口度与口型不匹配、呼吸气口与口型不合拍。

证据边界：
- 只做 2D 视频帧上的可见人脸关键点分析，**不是唇语识别**，不做身份/换脸认定；
- 手持麦克风遮挡嘴部、侧脸、低分辨率、强滤镜、镜头切换、整体音画偏移（编码/蓝牙延迟）
  都会影响口型关键点；因此结果只作为辅助维度，高置信时才对综合分做小幅 logit 调整；
- 纯音频、歌词录屏、远景无脸视频返回 applicable=false，不参与评分。
"""
from __future__ import annotations

import json
import logging
import math
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from .config import APP_VERSION, MODELS_DIR, ROOT
from .affect import analyze_affect_congruence
from .oral_state import analyze_oral_state, oral_unavailable
from .preparation import analyze_preparation, preparation_unavailable
from .technique_state import analyze_technique_state, technique_unavailable
from .consonant_posture import analyze_consonant_posture, consonant_posture_unavailable
from .breath_capacity import analyze_breath_capacity, breath_capacity_unavailable
from .mic_posture import analyze_mic_posture, mic_posture_unavailable
from .high_jump_posture import analyze_high_jump_posture, high_jump_posture_unavailable
from .stage_effort import analyze_stage_effort, stage_effort_unavailable

log = logging.getLogger("voicetrace.av_sync")

# --------------------------------------------------------------------------- #
# 资源与参数
# --------------------------------------------------------------------------- #
AV_MODEL_PATH = MODELS_DIR / "mediapipe" / "face_landmarker.task"
AV_MP_LIBS = ROOT / "tools" / "mp_libs"
AV_TARGET_FPS = 15.0
AV_MAX_FRAMES = 900
AV_MAX_ANALYZE_S = 60.0
AV_MIN_FACE_COVERAGE = 0.35
AV_MIN_FACE_WIDTH_PX = 44.0
AV_FUSION_WEIGHT = 0.35
AV_FUSION_MAX_LOGIT = 0.40
AV_MIN_CONFIDENCE_FOR_FUSION = 45.0

# 口周外轮廓（MediaPipe FaceMesh 478 点索引）
_LIP_POLY = [61, 185, 40, 39, 37, 0, 267, 269, 270, 409, 291, 375, 321, 405, 314, 17, 84, 181, 91, 146]
# 内唇轮廓：围成“口腔可见开口”的 18 个点；用于估计内口腔开口面积（不含舌头关键点）
_INNER_LIP_POLY = [78, 191, 80, 81, 82, 13, 312, 311, 310, 415, 308, 324, 318, 402, 14, 178, 88, 95]

_ROWS_NOTE = "MediaPipe Face Landmarker（478 点，视频模式）逐帧 15 fps，下采样到短边约 360 px 后推理"


# --------------------------------------------------------------------------- #
# MediaPipe Face Landmarker 单例（懒加载）
# --------------------------------------------------------------------------- #
_ENGINE_LOCK = threading.Lock()
_FACE_ENGINE = None
_FACE_ENGINE_ERROR: str | None = None
_TS_BASE_MS = 0


class _FaceEngine:
    """封装 FaceLandmarker；不调用 close()（其后台线程 join 会阻塞 ~40 s），
    以进程级单例复用并递增时间戳基准来重置跟踪状态。"""

    def __init__(self) -> None:
        if AV_MP_LIBS.exists() and str(AV_MP_LIBS) not in sys.path:
            sys.path.insert(0, str(AV_MP_LIBS))
        os.environ.setdefault("GLOG_minloglevel", "3")
        os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
        import mediapipe as mp  # type: ignore
        from mediapipe.tasks import python as mpt  # type: ignore
        from mediapipe.tasks.python import vision  # type: ignore

        # 用内存 buffer 而不是路径：MediaPipe 的 C++ 文件加载器在 Windows 上无法打开包含中文的路径，
        # 便携版目录（如「声鉴VoiceTrace-便携版」）下 model_asset_path 会报 FileNotFoundError。
        # 模型仅 3.7 MB，读入 bytes 交给 MediaPipe 由 C++ 内存解析，可彻底规避编码/路径问题。
        self._model_buffer = AV_MODEL_PATH.read_bytes()
        opts = vision.FaceLandmarkerOptions(
            base_options=mpt.BaseOptions(model_asset_buffer=self._model_buffer),
            running_mode=vision.RunningMode.VIDEO,
            num_faces=1,
            min_face_detection_confidence=0.5,
            min_face_presence_confidence=0.5,
            min_tracking_confidence=0.5,
            output_face_blendshapes=True,
        )
        self._lm = vision.FaceLandmarker.create_from_options(opts)
        self._mp = mp
        self._offset_ms = 0

    def new_session(self) -> None:
        # 时间戳向前跳 2 分钟，等价于重置跟踪器状态，避免上一段视频的跟踪残留
        self._offset_ms += 120000

    def detect(self, rgb: np.ndarray, t_ms: int):
        img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        return self._lm.detect_for_video(img, self._offset_ms + int(t_ms))


def _get_face_engine() -> _FaceEngine | None:
    global _FACE_ENGINE, _FACE_ENGINE_ERROR
    with _ENGINE_LOCK:
        if _FACE_ENGINE is not None:
            return _FACE_ENGINE
        if _FACE_ENGINE_ERROR:
            return None
        try:
            if not AV_MODEL_PATH.exists():
                raise FileNotFoundError(f"缺少人脸关键点模型：{AV_MODEL_PATH}")
            _FACE_ENGINE = _FaceEngine()
            return _FACE_ENGINE
        except Exception as e:  # noqa: BLE001
            _FACE_ENGINE_ERROR = f"{type(e).__name__}: {e}"
            log.warning("AV face landmarker unavailable: %s", _FACE_ENGINE_ERROR)
            return None


def av_unavailable(reason: str, elapsed: float = 0.0) -> dict[str, Any]:
    return {
        "available": False,
        "applicable": False,
        "verdict": "unavailable",
        "label": "声画一致性：不可用",
        "headline": "声画跨模态一致性分析不可用",
        "summary": reason,
        "reason": reason,
        "score": None,
        "av_p_ai": None,
        "confidence": {"score": 0.0, "label": "—"},
        "quality": {},
        "components": [],
        "metrics": {},
        "metrics_cards": [],
        "frames": [],
        "timeline": [],
        "breath": {"count": 0, "per_min": 0.0, "events": [], "note": ""},
        "live_context": {},
        "explanations": {"for_ai": [], "for_real": [], "caveats": [reason]},
        "suggested_logit_delta": 0.0,
        "fusion": {"weight": AV_FUSION_WEIGHT, "max_logit": AV_FUSION_MAX_LOGIT, "applied": False},
        "plot_url": None,
        "elapsed_seconds": round(elapsed, 2),
    }


def av_not_applicable(verdict: str, label: str, headline: str, summary: str, reason: str,
                      quality: dict[str, Any] | None = None, elapsed: float = 0.0) -> dict[str, Any]:
    out = av_unavailable(reason, elapsed)
    out.update({
        "available": True,
        "applicable": False,
        "verdict": verdict,
        "label": label,
        "headline": headline,
        "summary": summary,
        "quality": quality or {},
    })
    return out


# --------------------------------------------------------------------------- #
# 人脸关键点 → 口型/眉眼/头部特征
# --------------------------------------------------------------------------- #
def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _mouth_visual_features(P: list[tuple[float, float]], rgb: np.ndarray, iod: float) -> dict[str, float]:
    """内唇轮廓内的可见像素线索：暗腔比例 vs 亮组织（舌/牙齿）填充比例。

    MediaPipe 478 点没有舌头关键点；这里只回答一个像素级问题：
    「嘴唇已经明显张开时，内唇围成的区域里到底有多少是暗的口腔空腔，多少被亮色的
    舌体/牙齿/唇缘等填满？」归一化用同帧脸颊/鼻尖肤色亮度，降低灯光与美颜曝光差异。
    手持麦/手指遮住内唇时读数不可靠（暗色网罩可能被当成暗腔，亮色遮挡可能被当成组织），
    该局限在口腔模块中明确说明。
    """
    nan = float("nan")
    try:
        import cv2  # 视频路径已依赖 OpenCV
        h, w = rgb.shape[:2]
        poly = np.array([P[i] for i in _INNER_LIP_POLY], dtype=np.float32)
        mask = np.zeros((h, w), np.uint8)
        cv2.fillPoly(mask, [np.round(poly).astype(np.int32)], 255)
        area = int((mask > 0).sum())
        if area < 10:
            return {"cavity_ratio": nan, "tissue_ratio": nan, "mouth_rv": nan}
        mask_er = cv2.erode(mask, np.ones((3, 3), np.uint8), iterations=1)
        ys, xs = np.nonzero(mask_er > 0)
        if ys.size < 6:
            ys, xs = np.nonzero(mask > 0)
        if ys.size < 6:
            return {"cavity_ratio": nan, "tissue_ratio": nan, "mouth_rv": nan}
        vals = []
        rad = max(2, int(round(iod * 0.06)))
        for idx in (50, 280, 205, 425, 1):
            px, py = int(P[idx][0]), int(P[idx][1])
            patch = rgb[max(0, py - rad):min(h, py + rad + 1), max(0, px - rad):min(w, px + rad + 1)]
            if patch.size:
                vals.append(patch.reshape(-1, 3).astype(np.float32))
        if not vals:
            return {"cavity_ratio": nan, "tissue_ratio": nan, "mouth_rv": nan}
        skin_ref = np.median(np.concatenate(vals, axis=0), axis=0)
        skin_v = float(skin_ref.max())
        if not math.isfinite(skin_v) or skin_v < 40.0:
            return {"cavity_ratio": nan, "tissue_ratio": nan, "mouth_rv": nan}
        pix = rgb[ys, xs].astype(np.float32)
        v = pix.max(axis=1)
        rel = v / skin_v
        return {
            "cavity_ratio": round(float((rel < 0.45).mean()), 4),
            "tissue_ratio": round(float((rel >= 0.55).mean()), 4),
            "mouth_rv": round(float(np.median(rel)), 4),
        }
    except Exception:  # noqa: BLE001
        return {"cavity_ratio": nan, "tissue_ratio": nan, "mouth_rv": nan}


def _landmark_features(pts: list[Any], w: float, h: float, blendshapes: list[Any] | None = None,
                       rgb: np.ndarray | None = None) -> dict[str, float] | None:
    P = [(float(p.x) * w, float(p.y) * h) for p in pts]
    if len(P) < 400:
        return None
    iod = _dist(P[33], P[263])
    if iod < 4.0:
        return None
    fw = _dist(P[234], P[454]) + 1e-6
    inner_gap = _dist(P[13], P[14])
    lip_w = _dist(P[61], P[291])
    gap = inner_gap / iod
    mar = inner_gap / max(1e-6, lip_w)
    lipw = lip_w / iod
    outer_gap = _dist(P[0], P[17]) / iod
    jaw = _dist(P[1], P[152]) / iod
    eye_l = _dist(P[159], P[145]) / max(1e-6, _dist(P[33], P[133]))
    eye_r = _dist(P[386], P[374]) / max(1e-6, _dist(P[362], P[263]))
    # 眉眼间距：眉抬时眉 y 变小，eye_y - brow_y 变大 → 正值 = 抬眉
    brow = ((P[159][1] + P[386][1]) / 2.0 - (P[105][1] + P[334][1]) / 2.0) / iod
    def _poly_area(idxs: list[int]) -> float:
        xs = [P[i][0] for i in idxs]
        ys = [P[i][1] for i in idxs]
        return 0.5 * abs(sum(xs[i] * ys[(i + 1) % len(xs)] - xs[(i + 1) % len(xs)] * ys[i] for i in range(len(xs))))

    marea = _poly_area(_LIP_POLY) / (fw * fw)
    iaper = _poly_area(_INNER_LIP_POLY) / (fw * fw)
    roll = math.atan2(P[263][1] - P[33][1], P[263][0] - P[33][0])
    # 嘴角高度（几何笑脸线索）：嘴角相对内唇中心上移为正，按眼距归一；张嘴发“啊”时可能变负
    corner_y = (P[61][1] + P[291][1]) / 2.0
    center_y = (P[13][1] + P[14][1]) / 2.0
    smile_geo = (center_y - corner_y) / iod
    out = {
        "gap": round(gap, 5),
        "mar": round(mar, 5),
        "ogap": round(outer_gap, 5),
        "lipw": round(lipw, 5),
        "marea": round(marea, 6),
        "iaper": round(iaper, 6),
        "jaw": round(jaw, 5),
        "eye": round((eye_l + eye_r) / 2.0, 5),
        "brow": round(brow, 5),
        "smile_geo": round(smile_geo, 5),
        "cx": round(P[1][0] / w, 5),
        "cy": round(P[1][1] / h, 5),
        "roll": round(roll, 4),
        "face_w_px": round(fw, 1),
    }
    if rgb is not None:
        out.update(_mouth_visual_features(P, rgb, iod))
    # MediaPipe 52 项表情 blendshape（0–1）：与笑/皱眉/抬眉/眼裂/脸颊相关项
    bs: dict[str, float] = {}
    if blendshapes:
        for c in blendshapes:
            nm = getattr(c, "category_name", None)
            sc = getattr(c, "score", None)
            if nm is not None and sc is not None:
                bs[str(nm)] = float(sc)

    def _avg(*names: str) -> float:
        vals = [bs[n] for n in names if n in bs]
        return float(sum(vals) / len(vals)) if vals else float("nan")

    if len(bs) >= 30:
        out.update({
            "bs_ok": 1.0,
            "bs_smile": round(_avg("mouthSmileLeft", "mouthSmileRight"), 5),
            "bs_frown": round(_avg("mouthFrownLeft", "mouthFrownRight"), 5),
            "bs_brow_down": round(_avg("browDownLeft", "browDownRight"), 5),
            "bs_brow_inner": round(float(bs.get("browInnerUp", float("nan"))), 5),
            "bs_brow_outer": round(_avg("browOuterUpLeft", "browOuterUpRight"), 5),
            "bs_cheek": round(_avg("cheekSquintLeft", "cheekSquintRight"), 5),
            "bs_eye_squint": round(_avg("eyeSquintLeft", "eyeSquintRight"), 5),
            "bs_eye_wide": round(_avg("eyeWideLeft", "eyeWideRight"), 5),
            "bs_pucker": round(_avg("mouthPucker", "mouthPucker"), 5),
            "bs_jaw": round(float(bs.get("jawOpen", float("nan"))), 5),
        })
    else:
        out["bs_ok"] = 0.0
    return out


def _extract_face_series(video_path: str | Path, duration: float) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """逐帧抽取人脸关键点特征；返回 (rows, meta)。

    rows 每项：{"t", "ok", ...features}；"ok"=0 表示该采样帧未检出人脸。
    """
    import cv2  # 局部导入，避免无视频任务时增加启动成本

    meta: dict[str, Any] = {
        "sampled_frames": 0, "face_frames": 0, "probe_frames": 0, "probe_faces": 0,
        "video_fps": None, "video_width": None, "video_height": None, "scale": None,
        "analyzed_seconds": 0.0, "frame_step": None, "tracker": _ROWS_NOTE,
    }
    engine = _get_face_engine()
    if engine is None:
        raise RuntimeError(_FACE_ENGINE_ERROR or "MediaPipe Face Landmarker 不可用")
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError("无法打开视频文件")
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    if not (5.0 <= fps <= 240.0):
        fps = 30.0
    W = float(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0.0)
    H = float(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0.0)
    if W <= 0 or H <= 0:
        cap.release()
        raise RuntimeError("无法读取视频分辨率")
    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    dur = float(duration or (frame_count / fps if frame_count else 0.0))
    analyze_s = min(dur, AV_MAX_ANALYZE_S) if dur > 0 else AV_MAX_ANALYZE_S
    step = max(1, int(round(fps / AV_TARGET_FPS)))
    if frame_count and frame_count / step > AV_MAX_FRAMES:
        step = int(math.ceil(frame_count / AV_MAX_FRAMES))
    scale = min(1.0, max(0.40, 360.0 / max(1.0, min(W, H))))
    meta.update({"video_fps": round(fps, 3), "video_width": int(W), "video_height": int(H),
                 "scale": round(scale, 3), "analyzed_seconds": round(analyze_s, 2),
                 "frame_step": int(step)})

    # 1) 快速探测：每秒 ≤1 帧，最多 20 帧；全无脸则提前判定不适用（歌词录屏/风景等）
    with _ENGINE_LOCK:
        engine.new_session()
        probe_stride = max(step, int(round(fps)))
        probe_faces = 0
        probe_n = 0
        idx = 0
        while probe_n < 20:
            ok, frame = cap.read()
            if not ok:
                break
            t = idx / fps
            if t > analyze_s:
                break
            if idx % probe_stride == 0:
                small = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 0.999 else frame
                rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                res = engine.detect(rgb, int(round(t * 1000)))
                probe_n += 1
                if res.face_landmarks:
                    probe_faces += 1
            idx += 1
        meta["probe_frames"] = probe_n
        meta["probe_faces"] = probe_faces
    cap.release()
    if probe_faces == 0 and probe_n >= min(6, max(2, int(analyze_s))):
        return [], meta

    # 2) 正式逐帧抽取（15 fps）
    cap = cv2.VideoCapture(str(video_path))
    rows: list[dict[str, Any]] = []
    with _ENGINE_LOCK:
        engine.new_session()
        idx = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            t = idx / fps
            if t > analyze_s + 1e-6:
                break
            if idx % step == 0:
                small = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 0.999 else frame
                rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
                res = engine.detect(rgb, int(round(t * 1000)))
                if res.face_landmarks:
                    bs = res.face_blendshapes[0] if getattr(res, "face_blendshapes", None) else None
                    # 内唇区域像素线索（暗腔 vs 舌/牙齿填充）与几何/表情同帧计算
                    f = _landmark_features(res.face_landmarks[0], small.shape[1], small.shape[0], bs, rgb)
                    if f:
                        rows.append({"t": round(t, 3), "ok": 1, **f})
                    else:
                        rows.append({"t": round(t, 3), "ok": 0})
                else:
                    rows.append({"t": round(t, 3), "ok": 0})
            idx += 1
    cap.release()
    valid = [r for r in rows if r.get("ok")]
    meta["sampled_frames"] = len(rows)
    meta["face_frames"] = len(valid)
    meta["face_coverage"] = round(len(valid) / max(1, len(rows)), 3)
    widths = [r["face_w_px"] / max(1e-6, scale) for r in valid]
    meta["face_width_px_median"] = round(float(np.median(widths)), 1) if widths else 0.0
    meta["face_width_px_p10"] = round(float(np.percentile(widths, 10)), 1) if widths else 0.0
    return rows, meta


# --------------------------------------------------------------------------- #
# 声学特征：RMS / 谱质心 / 起始强度 / LPC F1-F2 / CREPE F0 / 气口
# --------------------------------------------------------------------------- #
def _lpc_formants(y16: np.ndarray, sr: int = 16000, hop: int = 160, win: int = 400, order: int = 12):
    """帧级 LPC 共振峰估计（Levinson-Durbin + 求根），返回 F1/F2（Hz，无效为 NaN）。"""
    n_frames = 1 + max(0, (len(y16) - win) // hop)
    f1 = np.full(n_frames, np.nan)
    f2 = np.full(n_frames, np.nan)
    if len(y16) < win + 10:
        return f1, f2
    y = np.append(y16[0], y16[1:] - 0.97 * y16[:-1])
    ham = np.hamming(win)
    nfft = 1024
    for i in range(n_frames):
        seg = y[i * hop:i * hop + win]
        if len(seg) < win or float(np.sqrt(np.mean(seg ** 2))) < 1e-4:
            continue
        seg = seg * ham
        S = np.fft.rfft(seg, nfft)
        r = np.fft.irfft(S * np.conj(S))[:order + 1]
        if r[0] <= 0:
            continue
        a = np.zeros(order + 1)
        a[0] = 1.0
        e = float(r[0])
        for k in range(1, order + 1):
            acc = float(r[k] + np.dot(a[1:k], r[k - 1:0:-1]))
            ref = acc / (e + 1e-12)
            a_new = a.copy()
            a_new[1:k] = a[1:k] - ref * a[k - 1:0:-1]
            a_new[k] = -ref
            a = a_new
            e *= max(1e-9, 1.0 - ref * ref)
            if e <= 1e-12:
                break
        roots = np.roots(a)
        roots = roots[np.imag(roots) > 1e-4]
        if len(roots) == 0:
            continue
        freqs = np.angle(roots) * sr / (2.0 * np.pi)
        bw = -0.5 * (sr / (2.0 * np.pi)) * np.log(np.abs(roots) + 1e-12)
        cand = sorted(float(f) for f, b in zip(freqs, bw) if 180.0 < f < 3800.0 and b < 450.0)
        f1c = [f for f in cand if 200.0 <= f <= 1300.0]
        if f1c:
            v1 = f1c[0]
            f1[i] = v1
            f2c = [f for f in cand if max(700.0, v1 + 180.0) <= f <= 3500.0]
            if f2c:
                f2[i] = f2c[0]
    return f1, f2


def _extract_audio_features(audio: np.ndarray, sr: int, max_s: float) -> dict[str, Any]:
    """返回 10 ms 网格上的声学特征与气口事件。"""
    import librosa
    from .pitch import _track_f0

    y = np.asarray(audio, dtype=np.float32).reshape(-1)
    if y.size == 0:
        raise RuntimeError("没有可分析的音频")
    if sr != 16000:
        y = librosa.resample(y, orig_sr=sr, target_sr=16000).astype(np.float32)
        sr = 16000
    if len(y) > int(max_s * sr):
        y = y[: int(max_s * sr)]
    hop = 160  # 10 ms
    rms = librosa.feature.rms(y=y, frame_length=400, hop_length=hop, center=True)[0]
    db = 20.0 * np.log10(np.maximum(rms, 1e-6))
    S = np.abs(librosa.stft(y, n_fft=1024, hop_length=hop))
    cent = librosa.feature.spectral_centroid(S=S, sr=sr)[0]
    flat = librosa.feature.spectral_flatness(S=S)[0]
    onset = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    # v1.23 辅音声学标记：3–8 kHz（16 kHz 采样下上限 8 kHz）高频能量占比，擦音/塞擦音时显著抬升
    _freqs = librosa.fft_frequencies(sr=sr, n_fft=1024)
    _P = S * S
    _band = _P[_freqs >= 80.0].sum(axis=0) + 1e-12
    _hf_mask = _freqs >= 3000.0
    hf_ratio = _P[_hf_mask].sum(axis=0) / _band
    _lo_mask = (_freqs >= 80.0) & (_freqs < 1200.0)
    low_ratio = _P[_lo_mask].sum(axis=0) / _band
    f1, f2 = _lpc_formants(y, sr=sr, hop=hop)
    try:
        f0, pd, tracker = _track_f0(y, sr)
    except Exception as e:  # noqa: BLE001
        log.warning("AV F0 track failed: %s", e)
        f0 = np.full(len(db), np.nan)
        pd = np.zeros(len(db))
        tracker = "unavailable"
    n = min(len(db), len(cent), len(flat), len(onset), len(hf_ratio), len(low_ratio),
            len(f1), len(f2), len(f0), len(pd))
    db = db[:n].astype(float)
    cent = cent[:n].astype(float)
    flat = flat[:n].astype(float)
    onset = onset[:n].astype(float)
    hf_ratio = hf_ratio[:n].astype(float)
    low_ratio = low_ratio[:n].astype(float)
    f1 = np.asarray(f1[:n], dtype=float)
    f2 = np.asarray(f2[:n], dtype=float)
    f0 = np.asarray(f0[:n], dtype=float)
    pd = np.asarray(pd[:n], dtype=float)
    midi = np.full(n, np.nan)
    okf = np.isfinite(f0) & (f0 > 0)
    midi[okf] = 69.0 + 12.0 * np.log2(np.maximum(f0[okf], 1e-3) / 440.0)
    voiced = (pd >= 0.35) & np.isfinite(midi)
    # 共振峰只在浊音帧保留，避免擦音/气声/分离噪声污染 F1
    f1[~voiced] = np.nan
    f2[~voiced] = np.nan
    t = np.arange(n) * hop / sr

    # 气口事件：非浊音、能量高于底噪、高频噪声/高谱平坦度、后面紧跟浊音起唱
    nf = float(np.percentile(db, 10)) if n else -60.0
    breaths: list[dict[str, Any]] = []
    unv = ~voiced
    i = 0
    while i < n:
        if unv[i]:
            j = i
            while j < n and unv[j]:
                j += 1
            dur = (j - i) * hop / sr
            if 0.06 <= dur <= 0.60:
                seg_db = float(np.mean(db[i:j]))
                seg_flat = float(np.mean(flat[i:j]))
                seg_cent = float(np.mean(cent[i:j]))
                next_voiced = bool(voiced[j:min(n, j + 60)].any())
                if next_voiced and seg_db > nf + 6.0 and seg_db > -46.0 and seg_cent > 1800.0 and seg_flat >= 0.045:
                    breaths.append({
                        "time": round(float(t[i]), 2),
                        "duration": round(float(dur), 2),
                        "mean_db": round(seg_db, 1),
                        "flatness": round(seg_flat, 3),
                        "centroid_hz": round(seg_cent, 0),
                    })
            i = j
        else:
            i += 1
    return {
        "t": t, "db": db, "cent": cent, "flat": flat, "onset": onset,
        "hf_ratio": hf_ratio, "low_ratio": low_ratio,
        "f1": f1, "f2": f2, "midi": midi, "voiced": voiced, "pd": pd,
        "noise_floor_db": round(nf, 1), "f0_tracker": tracker,
        "breath_events": breaths,
    }


# --------------------------------------------------------------------------- #
# 统计与同步工具
# --------------------------------------------------------------------------- #
def _z(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    m = np.nanmean(x) if np.isfinite(x).any() else 0.0
    s = np.nanstd(x) if np.isfinite(x).any() else 0.0
    return (x - m) / (s + 1e-9)


def _fill_nan(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=float).copy()
    ok = np.isfinite(x)
    if ok.sum() < 2:
        return np.zeros_like(x)
    return np.interp(np.arange(len(x)), np.where(ok)[0], x[ok])


def _interp_to(t_src: np.ndarray, v_src: np.ndarray, t_dst: np.ndarray, max_gap: float = 0.45) -> np.ndarray:
    v = np.asarray(v_src, dtype=float)
    ok = np.isfinite(v)
    if ok.sum() < 2:
        return np.full(len(t_dst), np.nan)
    tt = np.asarray(t_src, float)[ok]
    vv = v[ok]
    out = np.interp(t_dst, tt, vv)
    idx = np.searchsorted(tt, t_dst)
    left = np.clip(idx - 1, 0, len(tt) - 1)
    right = np.clip(idx, 0, len(tt) - 1)
    gap = np.abs(tt[right] - tt[left])
    out[gap > max_gap] = np.nan
    return out


def _smooth(x: np.ndarray, win: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    if win <= 1 or len(x) < win:
        return x
    k = np.ones(int(win), dtype=float) / float(win)
    return np.convolve(x, k, mode="same")


def _xcorr(audio: np.ndarray, visual: np.ndarray, fps: float, max_lag_s: float = 0.40,
           positive_only: bool = False) -> dict[str, Any] | None:
    """互相关：r(k) = corr(audio[t], visual[t+k])；lag_ms>0 表示视觉滞后于声音（正常方向）。"""
    a = np.asarray(audio, dtype=float)
    v = np.asarray(visual, dtype=float)
    ok = np.isfinite(a) & np.isfinite(v)
    if ok.sum() < max(30, int(fps * 2.0)):
        return None
    az = _z(a[ok])
    vz = _z(v[ok])
    n = len(az)
    max_k = max(1, int(round(max_lag_s * fps)))
    zero = float(np.mean(az * vz))
    best_r, best_lag = -9.0 if positive_only else 0.0, 0.0
    best_abs = -1.0
    for k in range(-min(max_k, n - 10), min(max_k, n - 10) + 1):
        if k >= 0:
            r = float(np.mean(az[:n - k] * vz[k:]))
        else:
            r = float(np.mean(az[-k:] * vz[:n + k]))
        if positive_only:
            if r > best_r:
                best_r, best_lag = r, k / fps * 1000.0
        elif abs(r) > best_abs:
            best_abs = abs(r)
            best_r, best_lag = r, k / fps * 1000.0
    if positive_only and best_r < -8:
        best_r, best_lag = zero, 0.0
    return {
        "zero": round(zero, 3),
        "best": round(best_r, 3),
        "lag_ms": int(round(best_lag)),
        "n": int(ok.sum()),
    }


def _positive_best(a: np.ndarray, b: np.ndarray, fps: float, max_lag_s: float = 0.35) -> tuple[float, float]:
    """仅搜索正相关最大值（音节级同步不应为负）。返回 (r, lag_ms)。"""
    res = _xcorr(a, b, fps, max_lag_s=max_lag_s, positive_only=True)
    if res is None:
        return 0.0, 0.0
    return float(res["best"]), float(res["lag_ms"])


def _positive_any_lag(audio: np.ndarray, visual: np.ndarray, fps: float, max_lag_s: float = 0.50) -> dict[str, Any] | None:
    """在 ±max_lag_s 内寻找正相关最大值（用于“表情先于声音”方向性假设，负相关不计票）。"""
    a = np.asarray(audio, dtype=float)
    v = np.asarray(visual, dtype=float)
    ok = np.isfinite(a) & np.isfinite(v)
    if ok.sum() < max(30, int(fps * 2.0)):
        return None
    az = _z(a[ok])
    vz = _z(v[ok])
    n = len(az)
    max_k = max(1, int(round(max_lag_s * fps)))
    best_r, best_lag = -9.0, 0.0
    for k in range(-min(max_k, n - 10), min(max_k, n - 10) + 1):
        if k >= 0:
            r = float(np.mean(az[:n - k] * vz[k:]))
        else:
            r = float(np.mean(az[-k:] * vz[:n + k]))
        if r > best_r:
            best_r, best_lag = r, k / fps * 1000.0
    return {"zero": round(float(np.mean(az * vz)), 3), "best": round(best_r, 3),
            "lag_ms": int(round(best_lag)), "n": int(ok.sum())}


def _surrogate_p(audio_bp: np.ndarray, visual_bp: np.ndarray, fps: float, obs_r: float,
                 trials: int = 120, max_lag_s: float = 0.35) -> dict[str, Any]:
    """循环移位替代检验：保留自相关结构，破坏声画时间对齐。"""
    a = _z(_fill_nan(audio_bp))
    v = _z(_fill_nan(visual_bp))
    n = len(a)
    min_shift = int(max(1.5, 2.0) * fps)
    if n <= 2 * min_shift + 10:
        return {"p": None, "z": None, "trials": 0, "null_mean": None, "null_std": None, "note": "时长不足，未做替代检验"}
    rng = np.random.default_rng(20261225)
    null: list[float] = []
    for _ in range(trials):
        shift = int(rng.integers(min_shift, n - min_shift))
        vr = np.roll(v, shift)
        r, _ = _positive_best(a, vr, fps, max_lag_s=max_lag_s)
        null.append(r)
    arr = np.asarray(null, dtype=float)
    mu, sd = float(np.mean(arr)), float(np.std(arr))
    p = float((np.sum(arr >= obs_r) + 1) / (len(arr) + 1))
    z = float((obs_r - mu) / (sd + 1e-6))
    return {"p": round(p, 4), "z": round(z, 2), "trials": int(trials),
            "null_mean": round(mu, 3), "null_std": round(sd, 3),
            "note": "对视觉序列做 2–6 s 随机循环移位 120 次，统计正相关最大值的替代分布；p<0.05 表示同步不易由偶然/自相关解释"}


def _spearman(x: np.ndarray, y: np.ndarray) -> dict[str, Any]:
    from scipy.stats import spearmanr
    ok = np.isfinite(x) & np.isfinite(y)
    n = int(ok.sum())
    if n < 30:
        return {"rho": None, "p": None, "n": n}
    res = spearmanr(x[ok], y[ok])
    return {"rho": round(float(res.statistic), 3), "p": float(f"{res.pvalue:.3g}"), "n": n}


def _bandpass(x: np.ndarray, fps: float, lo: float = 1.5, hi: float = 6.0) -> np.ndarray:
    from scipy import signal
    x = _z(_fill_nan(x))
    if len(x) < 12:
        return x
    hi_eff = min(hi, fps * 0.45)
    if hi_eff <= lo + 0.2:
        return x
    sos = signal.butter(2, [lo, hi_eff], btype="band", fs=fps, output="sos")
    try:
        return signal.sosfiltfilt(sos, x)
    except Exception:
        return x


def _lag_label(lag_ms: float | None) -> str:
    if lag_ms is None:
        return "—"
    if abs(lag_ms) <= 40:
        return "零延迟"
    if lag_ms > 0:
        return f"视觉滞后 {lag_ms:.0f} ms"
    return f"视觉领先 {-lag_ms:.0f} ms"


def _fmt_time(t: float) -> str:
    t = max(0.0, float(t))
    return f"{t:.1f}s"


# --------------------------------------------------------------------------- #
# 评分：声画不一致指数（0=高度一致，100=明显脱节）
# --------------------------------------------------------------------------- #
def _score_syllable(r: float | None, lag_ms: float | None) -> tuple[float, str, str]:
    if r is None or lag_ms is None:
        return 50.0, "证据不足", "neutral"
    if r >= 0.30 and -120 <= lag_ms <= 180:
        return 16.0, f"音节级同步强（r={r:.2f}，{_lag_label(lag_ms)}）", "real"
    if r >= 0.20 and -120 <= lag_ms <= 200:
        return 28.0, f"音节级同步中等（r={r:.2f}，{_lag_label(lag_ms)}）", "real"
    if r >= 0.12 and -140 <= lag_ms <= 230:
        return 42.0, f"音节级同步偏弱（r={r:.2f}，{_lag_label(lag_ms)}）", "neutral"
    if r < 0.08:
        return 68.0, f"音节级同步很弱（r={r:.2f}）", "ai"
    if lag_ms < -140 or lag_ms > 260:
        return 64.0, f"同步相关偏位（r={r:.2f}，{_lag_label(lag_ms)}），动作与声音节拍错位", "ai"
    return 52.0, f"音节级同步不明确（r={r:.2f}，{_lag_label(lag_ms)}）", "neutral"


def _score_zero_lag(r0: float | None) -> tuple[float, str, str]:
    if r0 is None:
        return 50.0, "证据不足", "neutral"
    if r0 <= -0.12:
        return 78.0, f"零延迟下口型开合与音量变化呈负相关（r={r0:.2f}）：声音变大时口型反而闭合，不符合声音驱动口型", "ai"
    if r0 >= 0.30:
        return 20.0, f"零延迟口型开合与音量变化强正相关（r={r0:.2f}）", "real"
    if r0 >= 0.15:
        return 34.0, f"零延迟口型开合与音量变化中等正相关（r={r0:.2f}）", "real"
    if r0 <= 0.02:
        return 58.0, f"零延迟口型开合与音量变化几乎无关（r={r0:.2f}）", "neutral"
    return 46.0, f"零延迟口型开合与音量变化弱正相关（r={r0:.2f}）", "neutral"


def _score_vowel(v: dict[str, Any], mismatch: float | None) -> tuple[float, str, str]:
    rho, p, n = v.get("rho"), v.get("p"), v.get("n", 0)
    if rho is None or n < 30:
        return 50.0, "元音耦合证据不足", "neutral"
    mm = f"，极端不匹配帧 {mismatch:.0f}%" if mismatch is not None else ""
    if rho >= 0.35 and p < 0.01:
        return 16.0, f"元音开口度（F1）与口型开合强正相关（ρ={rho:.2f}，p={p:.1e}，n={n}{mm}）", "real"
    if rho >= 0.20 and p < 0.05:
        return 28.0, f"元音开口度（F1）与口型开合中等正相关（ρ={rho:.2f}，p={p:.1e}，n={n}{mm}）", "real"
    if rho >= 0.10 and p < 0.05:
        return 40.0, f"元音开口度（F1）与口型开合弱正相关（ρ={rho:.2f}，p={p:.2g}，n={n}{mm}）", "neutral"
    if rho <= -0.15 and p < 0.05:
        return 62.0, f"元音开口度（F1）与口型开合显著负相关（ρ={rho:.2f}，p={p:.1e}，n={n}{mm}）", "ai"
    if rho < 0.10 and p > 0.10:
        return 64.0, f"元音开口度（F1）与口型开合无显著相关（ρ={rho:.2f}，p={p:.2g}，n={n}{mm}）", "ai"
    return 50.0, f"元音开口度与口型耦合不明确（ρ={rho:.2f}，p={p:.2g}，n={n}{mm}）", "neutral"


def _score_anticipation(votes: int, details: list[str], has_data: bool = True) -> tuple[float, str, str]:
    if votes >= 2:
        return 76.0, f"{votes} 项表情/唇形动作系统性地先于声音变化（{'; '.join(details[:3])}），更像“预判/表演”而非声音牵动表情", "ai"
    if votes == 1:
        return 60.0, f"1 项表情动作先于声音（{details[0]}），证据有限", "neutral"
    if has_data:
        return 46.0, "未观察到表情/唇形动作系统性先于声音（4 对特征均无正向提前票）", "neutral"
    return 50.0, "表情时序证据不足", "neutral"


def _score_effort_coupling(midi: np.ndarray, mouth: np.ndarray, brow: np.ndarray, eye: np.ndarray,
                           rms: np.ndarray, fps: float) -> tuple[float, str, str, dict[str, Any]]:
    """音高—表情/口型耦合：唱高音时口型是否更张开、眉眼是否更用力，而非只跟着音量走。

    在 4 Hz 时间线上做 Spearman 相关，避免逐帧自相关把显著性放大。
    返回 (score 0–100 越高越异常, headline, evidence, metrics)。
    """
    step = max(1, int(round(fps / 4.0)))
    m = midi[::step]
    mo = mouth[::step]
    br = brow[::step]
    ey = eye[::step]
    rm = rms[::step]
    st_mp = _spearman(m, mo)
    st_bp = _spearman(m, br)
    st_ep = _spearman(m, ey)
    st_mr = _spearman(rm, mo)
    st_br = _spearman(rm, br)
    metrics: dict[str, Any] = {
        "mouth_pitch": st_mp, "brow_pitch": st_bp, "eye_pitch": st_ep,
        "mouth_rms": st_mr, "brow_rms": st_br,
    }
    score = 50.0
    flags: list[str] = []
    notes: list[str] = []

    def valid(st: dict[str, Any]) -> bool:
        return st.get("rho") is not None and st.get("p") is not None

    if valid(st_mp):
        r, p = st_mp["rho"], st_mp["p"]
        if p < 0.05:
            if r <= -0.35:
                score += 22.0; flags.append(f"口型与音高强负相关（ρ={r:+.2f}，p={p:.2g}，n={st_mp['n']}）：音越高口型反而越闭合")
            elif r <= -0.20:
                score += 14.0; flags.append(f"口型与音高负相关（ρ={r:+.2f}，p={p:.2g}，n={st_mp['n']}）：高音时口型反而收小")
            elif r <= -0.10:
                score += 8.0; notes.append(f"口型与音高弱负相关（ρ={r:+.2f}，p={p:.2g}）")
            elif r >= 0.35:
                score -= 10.0; notes.append(f"口型与音高强正相关（ρ={r:+.2f}，p={p:.2g}）：高音时口型明显更张开")
            elif r >= 0.20:
                score -= 5.0; notes.append(f"口型与音高正相关（ρ={r:+.2f}，p={p:.2g}）")
        else:
            notes.append(f"口型与音高相关不显著（ρ={r:+.2f}，p={p:.2g}）")
    else:
        notes.append("口型—音高样本不足")

    if valid(st_bp):
        r, p = st_bp["rho"], st_bp["p"]
        if p < 0.05:
            if r <= -0.35:
                score += 16.0; flags.append(f"眉眼用力与音高强负相关（ρ={r:+.2f}，p={p:.2g}，n={st_bp['n']}）：音越高眉眼反而越松")
            elif r <= -0.20:
                score += 10.0; flags.append(f"眉眼用力与音高负相关（ρ={r:+.2f}，p={p:.2g}，n={st_bp['n']}）：高音时抬眉/睁眼反而减少")
            elif r <= -0.10:
                score += 5.0; notes.append(f"眉眼与音高弱负相关（ρ={r:+.2f}，p={p:.2g}）")
            elif r >= 0.25:
                score -= 6.0; notes.append(f"眉眼与音高正相关（ρ={r:+.2f}，p={p:.2g}）")
        else:
            notes.append(f"眉眼与音高相关不显著（ρ={r:+.2f}，p={p:.2g}）")

    any_neg = bool(flags)
    if any_neg and valid(st_mr) and st_mr["p"] < 0.05 and st_mr["rho"] >= 0.30:
        score += 6.0
        flags.append(f"但口型与音量同向（ρ={st_mr['rho']:+.2f}，p={st_mr['p']:.2g}）：口型在跟随响度而不是跟随音高")
    if any_neg and valid(st_br) and st_br["p"] < 0.05 and st_br["rho"] >= 0.45:
        score += 4.0
        flags.append(f"眉眼也主要跟随音量（ρ={st_br['rho']:+.2f}，p={st_br['p']:.2g}）")

    score = float(np.clip(score, 5.0, 95.0))
    if score >= 70:
        headline = "表情/口型与音高反向、只跟随音量（表演式动作）"
    elif score >= 58:
        headline = "表情/口型未随音高协同变化"
    elif score <= 40:
        headline = "表情/口型随音高同向变化"
    else:
        headline = "音高—表情耦合不明确"

    def _fmt(st: dict[str, Any], name: str) -> str:
        if not valid(st):
            return f"{name}：样本不足（n={st.get('n', 0)}）"
        return f"{name} ρ={st['rho']:+.2f}（p={st['p']:.2g}，n={st['n']}）"

    evidence = (
        "在 4 Hz 声画时间线上做 Spearman 相关："
        + "；".join([
            _fmt(st_mp, "口型开合—音高"), _fmt(st_bp, "抬眉—音高"), _fmt(st_ep, "眼裂—音高"),
            _fmt(st_mr, "口型开合—音量"), _fmt(st_br, "抬眉—音量"),
        ]) + "。"
        + ("实测异常：" + "；".join(flags) + "。" if flags else "")
        + (("其他：" + "；".join(notes) + "。") if notes else "")
        + "生理上，音越高往往需要更强的声门下压、环甲肌拉长声带与更多面中部/眉眼参与；但弱混声、假声、气声或刻意收口唱高音也会让相关偏负/偏弱，"
          "因此该分量与音节同步、元音开口度一起看，不单独定性。手持麦遮挡口周时口型类相关系数会失真，应优先参考眉眼—音高。"
    )
    metrics["flags"] = flags
    return score, headline, evidence, metrics


def _confidence(meta: dict[str, Any], score_pairs: int, analyzed_s: float) -> dict[str, Any]:
    cov = float(meta.get("face_coverage") or 0.0)
    fw = float(meta.get("face_width_px_median") or 0.0)
    n = int(meta.get("sampled_frames") or 0)
    pts = 16.0 + 26.0 * cov
    if fw >= 90:
        pts += 12.0
    elif fw >= 65:
        pts += 7.0
    if analyzed_s >= 10.0:
        pts += 10.0
    elif analyzed_s >= 5.0:
        pts += 5.0
    if n >= 150:
        pts += 8.0
    elif n >= 80:
        pts += 4.0
    if score_pairs >= 2:
        pts += 8.0
    # 2D 单目、常见手持麦克风遮挡口周、滤镜与压缩：置信度上限保守封顶 64
    pts = min(pts * 0.84, 64.0)
    label = "中高" if pts >= 60 else ("中" if pts >= 42 else "低")
    return {"score": round(float(pts), 1), "label": label}


def _verdict(score: float) -> tuple[str, str, str]:
    if score <= 32:
        return "consistent", "声画高度一致", "real"
    if score <= 44:
        return "likely_consistent", "声画基本一致", "real"
    if score < 56:
        return "mixed", "声画证据混合", "neutral"
    if score < 68:
        return "inconsistent_suspected", "声画存在不一致疑点", "ai_soft"
    return "inconsistent", "声画明显脱节", "ai"


# --------------------------------------------------------------------------- #
# 主分析入口
# --------------------------------------------------------------------------- #
def _analyze_expression_dynamics(rows: list[dict[str, Any]], fps: float, analyze_s: float) -> dict[str, Any]:
    """表情微动态（辅助）：眨眼规律性、上半脸参与度、上下半脸协同/脱节。基于同一批人脸关键点，不额外跑模型。"""
    t0 = time.time()
    valid = [r for r in rows if r.get("ok") and r.get("eye") is not None and r.get("brow") is not None and r.get("gap") is not None]
    out_na = {
        "available": False, "applicable": False, "verdict": "not_applicable", "label": "证据不足",
        "headline": "表情微动态证据不足", "summary": "有效人脸帧不足，无法统计眨眼与上下半脸协同。", "score": None,
        "components": [], "metrics": {}, "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": []}, "elapsed_seconds": 0.0,
    }
    if len(valid) < max(20, int(fps * 3.0)):
        return out_na
    eye = np.array([float(r["eye"]) for r in valid], dtype=float)
    brow = np.array([float(r["brow"]) for r in valid], dtype=float)
    gap = np.array([float(r["gap"]) for r in valid], dtype=float)
    t = np.array([float(r["t"]) for r in valid], dtype=float)
    dur = max(1.0, float(t[-1] - t[0]) + 1.0 / max(1.0, fps))
    fps_eff = max(1.0, len(valid) / dur)

    # 眨眼：眼裂相对局部中位基线下沉 >60%，持续 1–6 帧（约 0.07–0.40 s）
    win = max(5, int(round(1.2 * fps_eff)))
    eye_med = np.array([np.median(eye[max(0, i - win // 2): i + win // 2 + 1]) for i in range(len(eye))])
    low = eye < 0.40 * eye_med
    runs: list[tuple[int, int]] = []
    i = 0
    while i < len(low):
        if low[i]:
            j = i
            while j < len(low) and low[j]:
                j += 1
            if 1 <= (j - i) <= 4:
                pre = eye[max(0, i - 2):i]
                post = eye[j:min(len(eye), j + 2)]
                if (len(pre) and float(np.max(pre)) > 0.70 * eye_med[i]) and (len(post) and float(np.max(post)) > 0.70 * eye_med[min(len(eye) - 1, j)]):
                    runs.append((i, j))
            i = j
        else:
            i += 1
    blink_times = np.array([t[(a + b) // 2] for a, b in runs], dtype=float)
    n_blinks = len(blink_times)
    blink_rate = float(n_blinks / dur * 60.0)
    blink_cv = None
    if n_blinks >= 3:
        bi = np.diff(blink_times)
        bi = bi[bi > 0.15]
        if len(bi) >= 2:
            blink_cv = float(np.std(bi) / (np.mean(bi) + 1e-9))

    def _cv(x: np.ndarray) -> float:
        return float(np.std(x) / (abs(np.mean(x)) + 1e-9))

    def _rng(x: np.ndarray) -> float:
        return float(np.percentile(x, 95) - np.percentile(x, 5))

    brow_rng, eye_rng, mouth_rng = _rng(brow), _rng(eye), _rng(gap)
    brow_cv, eye_cv, mouth_cv = _cv(brow), _cv(eye), _cv(gap)
    bm = _spearman(brow, gap)
    em = _spearman(eye, gap)

    # ① 眨眼自然度（30%）
    c_blink = 50.0
    if dur >= 15.0:
        if n_blinks == 0:
            c_blink += 5.0
        elif n_blinks >= 4 and blink_cv is not None and blink_cv < 0.20:
            c_blink += 14.0
        elif n_blinks >= 3 and blink_cv is not None and 0.28 <= blink_cv <= 0.95:
            c_blink -= 5.0
    c_blink = float(np.clip(c_blink, 5, 95))

    # ② 上半脸参与度（35%）：嘴在动但眉/眼几乎不动
    c_upper = 50.0
    mouth_active = mouth_cv >= 0.09
    if mouth_active and brow_rng < 0.055 and eye_rng < 0.12:
        c_upper += 14.0
    elif brow_rng < 0.060 and eye_rng < 0.15 and mouth_active:
        c_upper += 7.0
    elif brow_rng >= 0.09 or eye_rng >= 0.25:
        c_upper -= 5.0
    c_upper = float(np.clip(c_upper, 5, 95))

    # ③ 上下半脸协同（35%）
    c_coupl = 50.0
    bp, ep = bm.get("p"), em.get("p")
    br, er = bm.get("rho"), em.get("rho")
    if br is not None and er is not None:
        if br >= 0.18 and er >= 0.18 and (bp or 1) < 0.05 and (ep or 1) < 0.05:
            c_coupl -= 8.0
        elif br <= -0.15 or er <= -0.15:
            if (bp is not None and bp < 0.05) or (ep is not None and ep < 0.05):
                c_coupl += 10.0
        elif abs(br) < 0.05 and abs(er) < 0.05 and mouth_active:
            c_coupl += 6.0
    c_coupl = float(np.clip(c_coupl, 5, 95))

    score = float(np.clip(0.30 * c_blink + 0.35 * c_upper + 0.35 * c_coupl, 5, 95))
    meta = [
        ("blink_naturalness", "眨眼自然度", 0.30, c_blink,
         f"约 {n_blinks} 次眨眼 / {dur:.1f} s（{blink_rate:.1f} 次/分钟），眨眼间隔 CV={('—' if blink_cv is None else f'{blink_cv:.2f}')}",
         "真人眨眼间隔随机、受注意力/情绪调制；数字人/对口型视频可能不眨眼、固定间隔或与表情脱钩。"),
        ("upper_face_participation", "上半脸参与度", 0.35, c_upper,
         f"抬眉幅度 {brow_rng:.3f}（CV {brow_cv:.2f}），眼裂幅度 {eye_rng:.3f}（CV {eye_cv:.2f}），口型 CV {mouth_cv:.2f}",
         "真实演唱时眉眼、面中部与下颌常共同参与；只有嘴动、上半脸几乎冻结更像只驱动口型的数字人或对口型。"),
        ("face_coordination", "上下半脸协同", 0.35, c_coupl,
         f"抬眉—口型 ρ={('—' if br is None else f'{br:+.2f}')}（p={('—' if bp is None else f'{bp:.2g}')}），眼裂—口型 ρ={('—' if er is None else f'{er:+.2f}')}（p={('—' if ep is None else f'{ep:.2g}')}）",
         "表情由同一套神经肌肉驱动时上下半脸多呈同向激活；若显著反向或互不相关且口型持续活动，提示表情可能是分离动画/对嘴表演。"),
    ]
    comps: list[dict[str, Any]] = []
    for key, name, w, val, detail, why in meta:
        lvl = "ai" if val >= 58 else ("real" if val <= 42 else "neutral")
        hl = ("异常：偏机械/隔离" if val >= 64 else "弱异常" if val >= 56 else "自然/协同" if val <= 44 else "常见范围")
        comps.append({"key": key, "name": name, "weight": w, "score": round(val, 1), "weighted": round(val * w, 1),
                      "level": lvl, "headline": hl, "detail": detail + " " + why})

    if score >= 62:
        verdict, label, headline = "suspicious", "表情微动态异常", "表情微动态存在异常（眨眼/上半脸参与/协同偏离自然演唱）"
    elif score >= 54:
        verdict, label, headline = "weak", "表情微动态弱疑点", "表情微动态存在弱疑点"
    elif score <= 44:
        verdict, label, headline = "natural", "表情微动态自然", "表情微动态呈现较自然的眨眼与上下半脸协同"
    else:
        verdict, label, headline = "normal", "表情微动态常见", "表情微动态处于常见范围"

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
        "表情微动态只基于 2D 人脸关键点，不是微表情情感识别或身份认定；美颜滤镜、墨镜、刘海、手持麦遮挡、侧脸、低分辨率会让眼/眉关键点失真。",
        "15 帧/秒的抽帧与缓动平滑会削弱眨眼与细微表情；短片段（<15 s）里 0 次或 1 次眨眼完全可能是正常个体差异，不能据此判假。",
        "表演风格差异极大：投入闭眼、面无表情、舞蹈动作大、刻意瞪眼都会影响上半脸与眨眼统计。",
        "仅作解释与旁证，不直接改写综合 AI 概率，也不单独定性；需与声画一致性、音轨与画面检测联合解读。",
    ]
    return {
        "available": True, "applicable": True, "verdict": verdict, "label": label,
        "headline": headline, "score": round(score, 1), "components": comps,
        "metrics": {"analyzed_seconds": round(dur, 2), "blinks": n_blinks, "blink_rate_per_min": round(blink_rate, 1),
                    "blink_interval_cv": None if blink_cv is None else round(blink_cv, 3),
                    "brow_range": round(brow_rng, 4), "eye_range": round(eye_rng, 4), "mouth_range": round(mouth_rng, 4),
                    "brow_cv": round(brow_cv, 3), "eye_cv": round(eye_cv, 3), "mouth_cv": round(mouth_cv, 3),
                    "rho_brow_mouth": br, "p_brow_mouth": bp, "rho_eye_mouth": er, "p_eye_mouth": ep},
        "metrics_cards": [
            {"label": "眨眼", "value": f"{n_blinks} 次 · {blink_rate:.1f} 次/分钟", "hint": f"间隔 CV={('—' if blink_cv is None else f'{blink_cv:.2f}')}（≥3 次才可评规律性）"},
            {"label": "上半脸参与", "value": f"抬眉幅度 {brow_rng:.3f} · 眼裂幅度 {eye_rng:.3f}", "hint": f"抬眉 CV {brow_cv:.2f} · 眼裂 CV {eye_cv:.2f} · 口型 CV {mouth_cv:.2f}"},
            {"label": "上下半脸协同", "value": f"ρ眉—嘴={('—' if br is None else f'{br:+.2f}')} · ρ眼—嘴={('—' if er is None else f'{er:+.2f}')}", "hint": "Spearman；同向激活为自然，显著反向/全无相关为脱节"},
        ],
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "elapsed_seconds": round(time.time() - t0, 2),
    }


def _analyze_prosody_expression(
    t_grid: np.ndarray,
    fps: float,
    midi_g: np.ndarray,
    db_g: np.ndarray,
    cent_g: np.ndarray,
    brow_v: np.ndarray,
    eye_v: np.ndarray,
    voiced_g: np.ndarray,
    noise_floor_db: float,
) -> dict[str, Any]:
    """语气—表情跨模态匹配（辅助）：慢变语气强度 vs 上半脸响应、语气反差 vs 表情幅度。

    与已有「音高—表情/口型」不同：这里把音高、响度、谱质心（明亮度）合成为语气强度，
    看整体语气起伏是否带动抬眉/眼裂，并检查「语气很夸张但表情几乎不动」或反过来的幅度失配。
    只作旁证，不改 AV 五分量权重与综合概率。
    """
    t0 = time.time()
    out_na = {
        "available": False, "applicable": False, "verdict": "not_applicable", "label": "证据不足",
        "headline": "语气—表情匹配证据不足", "summary": "有效人脸与浊音帧不足，无法比较语气与表情。", "score": None,
        "components": [], "metrics": {}, "metrics_cards": [],
        "explanations": {"for_ai": [], "for_real": [], "caveats": []}, "elapsed_seconds": 0.0,
    }
    n = len(t_grid)
    if n < 24 or fps <= 0 or np.isfinite(cent_g).sum() < 10:
        return out_na
    active = (
        voiced_g & np.isfinite(midi_g) & np.isfinite(db_g) & np.isfinite(cent_g)
        & np.isfinite(brow_v) & np.isfinite(eye_v)
        & (db_g > float(noise_floor_db) + 4.0)
    )
    dur = float(n / fps)
    if int(active.sum()) < max(20, int(3.0 * fps)) or float(active.sum() / fps) < 2.0:
        return out_na

    # 复合语气强度：音高 + 响度 + 明亮度（谱质心取对数）；上半脸表情：抬眉 + 眼裂
    cent_log = np.log2(np.maximum(cent_g, 50.0))
    P = _z(_fill_nan(midi_g)) + _z(_fill_nan(db_g)) + _z(_fill_nan(cent_log))
    U = _z(_fill_nan(brow_v)) + _z(_fill_nan(eye_v))
    pu = _spearman(P[active], U[active])
    bc = _spearman(cent_log[active], brow_v[active])
    rho, pval = pu.get("rho"), pu.get("p")
    n_pairs = int(pu.get("n") or int(active.sum()))

    def _rng(x: np.ndarray, m: np.ndarray, q=(95, 5)) -> float | None:
        xx = x[m & np.isfinite(x)]
        if len(xx) < 10:
            return None
        return float(np.percentile(xx, q[0]) - np.percentile(xx, q[1]))

    midi_rng = _rng(midi_g, active)
    db_rng = _rng(db_g, active)
    cent_rng = _rng(cent_log, active)
    brow_rng = _rng(brow_v, active)
    eye_rng = _rng(eye_v, active)

    def _roll_rng(x: np.ndarray, win_s: float = 1.0, step_s: float = 0.25) -> float | None:
        win = max(4, int(round(win_s * fps)))
        step = max(1, int(round(step_s * fps)))
        vals: list[float] = []
        for i in range(0, len(x) - win + 1, step):
            seg = x[i:i + win]
            seg = seg[np.isfinite(seg)]
            if len(seg) >= max(4, int(win * 0.6)):
                vals.append(float(np.percentile(seg, 95) - np.percentile(seg, 5)))
        return float(np.median(vals)) if vals else None

    p_roll = _roll_rng(P)
    u_roll = _roll_rng(U)
    face_scale = None
    voice_scale = None
    if brow_rng is not None and eye_rng is not None:
        face_scale = 0.5 * brow_rng / 0.08 + 0.5 * eye_rng / 0.30
    if midi_rng is not None and db_rng is not None and cent_rng is not None:
        voice_scale = 0.4 * midi_rng / 10.0 + 0.3 * db_rng / 18.0 + 0.3 * cent_rng / 2.0

    # ① 语气强度—眉眼响应（55%）
    c_coup = 50.0
    if rho is not None and pval is not None and dur >= 3.0:
        if rho <= -0.45 and pval < 0.001:
            c_coup += 18.0
        elif rho <= -0.32 and pval < 0.01:
            c_coup += 9.0
        elif rho <= -0.24 and pval < 0.05:
            c_coup += 3.0
        elif rho >= 0.35 and pval < 0.05:
            c_coup -= 12.0
        elif rho >= 0.20 and pval < 0.05:
            c_coup -= 8.0
        elif abs(rho) < 0.06 and dur >= 8.0:
            c_coup += 3.0
    c_coup = float(np.clip(c_coup, 5, 95))

    # ② 语气反差—表情幅度匹配（45%）：只罚极端失配
    c_range = 50.0
    if face_scale is not None and voice_scale is not None and brow_rng is not None and eye_rng is not None:
        if voice_scale >= 1.55 and face_scale <= 0.42:
            c_range += 14.0
        elif voice_scale >= 1.35 and face_scale <= 0.52:
            c_range += 8.0
        elif face_scale >= 1.55 and voice_scale <= 0.50:
            c_range += 12.0
        elif face_scale >= 1.35 and voice_scale <= 0.65:
            c_range += 6.0
        elif voice_scale >= 0.85 and face_scale >= 0.65:
            c_range -= 4.0
    c_range = float(np.clip(c_range, 5, 95))

    score = float(np.clip(0.55 * c_coup + 0.45 * c_range, 5, 95))
    weights = [("prosody_face_coupling", "语气强度—眉眼响应", 0.55), ("prosody_face_range_match", "语气反差—表情幅度匹配", 0.45)]
    raw = {"prosody_face_coupling": c_coup, "prosody_face_range_match": c_range}
    comps: list[dict[str, Any]] = []
    for key, name, w in weights:
        val = float(raw[key])
        lvl = "ai" if val >= 58 else ("real" if val <= 42 else "neutral")
        if key == "prosody_face_coupling":
            if rho is None:
                hl = "语气—眉眼相关无法计算"
                detail = "有效配对帧不足，本分项按中性 50 处理。"
            elif val >= 62:
                hl = "语气越强，眉眼反而越收/越平（显著负相关）"
                detail = (f"复合语气强度（音高+响度+明亮度）与上半脸（抬眉+眼裂）Spearman ρ={rho:+.2f}（p={pval:.2g}，n={n_pairs}）。"
                          "真实用力演唱常伴随眉眼更参与；显著反向可能提示表情与声音按两套节奏表演。")
            elif val >= 56:
                hl = "语气强度与眉眼响应偏弱或反向"
                detail = (f"复合语气强度与上半脸 Spearman ρ={rho:+.2f}（p={pval:.2g}，n={n_pairs}）。"
                          "负相关或近零可能来自表演风格、遮挡或滤镜，仅作弱旁证。")
            elif val <= 42:
                hl = "语气越强，眉眼参与越明显（显著同向）"
                detail = (f"复合语气强度与上半脸 Spearman ρ={rho:+.2f}（p={pval:.2g}，n={n_pairs}），"
                          "呈现声音强度带动眉眼表达的同向关系。")
            else:
                hl = "语气强度与眉眼响应处于常见范围"
                detail = (f"复合语气强度（音高+响度+明亮度）与上半脸 Spearman ρ={('—' if rho is None else f'{rho:+.2f}')}"
                          f"（p={('—' if pval is None else f'{pval:.2g}')}，n={n_pairs}）。")
            if bc.get("rho") is not None:
                _bcp_txt = "—" if bc.get("p") is None else f"{bc.get('p'):.2g}"
                detail += f" 其中明亮度—抬眉 ρ={bc['rho']:+.2f}（p={_bcp_txt}）。"
        else:
            if face_scale is None or voice_scale is None:
                hl = "语气/表情幅度不足，无法比较"
                detail = "有效音域或眉眼幅度不足，本分项按中性 50 处理。"
            elif val >= 62:
                hl = "语气起伏与表情幅度明显失配"
                detail = (f"语音动态尺度 {voice_scale:.2f}（音域 {midi_rng:.1f} 半音 / 响度 {db_rng:.1f} dB / 亮度 {cent_rng:.2f} 八度）"
                          f" vs 表情尺度 {face_scale:.2f}（抬眉幅度 {brow_rng:.3f} / 眼裂幅度 {eye_rng:.3f}）。"
                          + ("语气很夸张但上半脸几乎不动。" if voice_scale > face_scale else "表情很夸张但语气起伏很小。")
                          + " 只作旁证；表演风格、镜头滤镜与遮挡会显著影响。")
            elif val >= 56:
                hl = "语气与表情幅度偏不匹配"
                detail = (f"语音动态尺度 {voice_scale:.2f} vs 表情尺度 {face_scale:.2f}；"
                          f"抬眉幅度 {brow_rng:.3f}、眼裂幅度 {eye_rng:.3f}。")
            else:
                hl = "语气与表情幅度基本匹配" if val <= 46 else "语气与表情幅度处于常见范围"
                detail = (f"语音动态尺度 {voice_scale:.2f}（音域 {midi_rng:.1f} 半音 / 响度 {db_rng:.1f} dB / 亮度 {cent_rng:.2f} 八度）"
                          f" vs 表情尺度 {face_scale:.2f}（抬眉幅度 {brow_rng:.3f} / 眼裂幅度 {eye_rng:.3f}）；"
                          "只按极端失配加分，常见波动不加分。")
        comps.append({"key": key, "name": name, "weight": w, "score": round(val, 1), "weighted": round(val * w, 1),
                      "level": lvl, "headline": hl, "detail": detail})

    if score >= 62:
        verdict, label, headline = "suspicious", "语气—表情失配", "语气与表情存在明显失配（语气强度/反差未带动上半脸）"
    elif score >= 56:
        verdict, label, headline = "weak", "语气—表情弱疑点", "语气与表情存在弱失配"
    elif score <= 44:
        verdict, label, headline = "natural", "语气—表情自然", "语气强度与眉眼表情呈现较自然的同向关系"
    else:
        verdict, label, headline = "normal", "语气—表情常见", "语气与表情匹配处于常见范围"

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
        "语气—表情匹配只把音高、响度、谱质心合成为「语气强度」，把抬眉/眼裂合成为「表情强度」，不是情绪识别或读心术，无法知道实际想表达什么语气。",
        "真人的表情会受性格、训练、舞台风格、闭眼投入、看歌词/提词器影响；面无表情唱高音或夸张表情配平缓歌声都可能出现，不能单凭失配判假。",
        "MediaPipe 只追踪 2D 关键点，美颜瘦脸、墨镜、刘海、手持麦遮挡、侧脸、低分辨率与 15 fps 抽帧都会削弱抬眉/眼裂信号，导致幅度被低估或相关被稀释。",
        "本项与「音高—表情/口型」「表情微动态」使用同一批关键点但关注慢变语气—表情匹配；只作旁证、不改 AV 五分量权重与综合 AI 概率。",
    ]
    metrics = {
        "analyzed_seconds": round(dur, 2), "paired_frames": n_pairs,
        "rho_prosody_upper": rho, "p_prosody_upper": pval,
        "rho_brow_brightness": bc.get("rho"), "p_brow_brightness": bc.get("p"),
        "voice_scale": None if voice_scale is None else round(voice_scale, 3),
        "face_scale": None if face_scale is None else round(face_scale, 3),
        "midi_range_st": None if midi_rng is None else round(midi_rng, 2),
        "db_range_db": None if db_rng is None else round(db_rng, 1),
        "brightness_range_oct": None if cent_rng is None else round(cent_rng, 2),
        "brow_range": None if brow_rng is None else round(brow_rng, 4),
        "eye_range": None if eye_rng is None else round(eye_rng, 4),
        "rolling_prosody_range": None if p_roll is None else round(p_roll, 3),
        "rolling_upper_face_range": None if u_roll is None else round(u_roll, 3),
        "note": "语气—表情匹配只作旁证，不单独定性，也不改写 AV 五分量与综合概率；必须结合遮挡、滤镜与表演风格复核。",
    }
    metrics_cards = [
        {"label": "语气—眉眼同步", "value": (f"ρ={rho:+.2f}" if rho is not None else "—"),
         "hint": (f"复合语气强度（音高+响度+亮度） vs 上半脸（抬眉+眼裂）；p={('—' if pval is None else f'{pval:.2g}')}，n={n_pairs}；负值=语气越强眉眼越收")},
        {"label": "语气 vs 表情幅度", "value": (f"语音 {voice_scale:.2f} · 表情 {face_scale:.2f}" if voice_scale is not None and face_scale is not None else "—"),
         "hint": (f"音域 {('—' if midi_rng is None else f'{midi_rng:.1f}')} st / 响度 {('—' if db_rng is None else f'{db_rng:.1f}')} dB / 亮度 {('—' if cent_rng is None else f'{cent_rng:.2f}')} 八度 vs 抬眉 {('—' if brow_rng is None else f'{brow_rng:.3f}')} / 眼裂 {('—' if eye_rng is None else f'{eye_rng:.3f}')}；仅极端失配加分")},
        {"label": "明亮度—抬眉", "value": (f"ρ={bc['rho']:+.2f}" if bc.get("rho") is not None else "—"),
         "hint": ("谱质心（明亮/紧张度）与抬眉 Spearman，p="
                  + ("—" if bc.get("p") is None else f"{bc.get('p'):.2g}")
                  + "；负值=声音越亮眉越松")},
    ]
    return {
        "available": True, "applicable": True, "verdict": verdict, "label": label,
        "headline": headline, "score": round(score, 1), "components": comps,
        "metrics": metrics, "metrics_cards": metrics_cards,
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "elapsed_seconds": round(time.time() - t0, 2),
    }


def analyze_av_sync(
    video_path: str | Path,
    workdir: str | Path,
    job_id: str,
    info: dict[str, Any],
    audio16k: np.ndarray | None = None,
    vocals_path: str | Path | None = None,
    content: dict[str, Any] | None = None,
    visual: dict[str, Any] | None = None,
    emit=None,
) -> dict[str, Any]:
    """对视频做声画一致性分析。纯音频 / 无脸 / 工具缺失返回 applicable=false。"""
    t0 = time.time()
    workdir = Path(workdir)
    content = content or {}
    if not (info.get("is_video") or info.get("has_video")):
        return av_unavailable("纯音频文件，没有视频画面可做声画一致性分析。", time.time() - t0)

    # 1) 人脸关键点时序
    if emit:
        emit({"type": "progress", "stage": "av", "pct": 95,
              "label": "声画一致性：MediaPipe 478 点人脸关键点·口型与表情时序"})
    try:
        rows, meta = _extract_face_series(video_path, float(info.get("duration") or 0.0))
    except Exception as e:  # noqa: BLE001
        log.exception("AV face extraction failed")
        return av_unavailable(f"人脸关键点分析失败：{type(e).__name__}: {e}", time.time() - t0)

    if not rows:
        return av_not_applicable(
            "no_face", "不适用：未检测到可见人脸",
            "画面中没有稳定可见的人脸，无法做口型/表情—声音耦合分析",
            "本片段是歌词界面录屏、风景或人物过小/不可见。声画一致性只对画面中能稳定检出人脸的演唱片段生效；"
            "该结果不参与综合评分，也不会因为“看不到脸”而加减分。",
            "抽帧探测未检出人脸（可能为歌词/UI 录屏、远景或遮挡）",
            quality=meta, elapsed=time.time() - t0,
        )
    valid = [r for r in rows if r.get("ok")]
    cov = float(meta.get("face_coverage") or (len(valid) / max(1, len(rows))))
    if cov < AV_MIN_FACE_COVERAGE or len(valid) < 30 or float(meta.get("face_width_px_median") or 0.0) < AV_MIN_FACE_WIDTH_PX:
        return av_not_applicable(
            "low_face_quality", "不适用：人脸可见度不足",
            "画面中人脸可见帧比例或尺寸不足，无法稳定分析口型",
            f"有效人脸帧 {len(valid)}/{len(rows)}（{cov * 100:.0f}%），人脸宽度中位约 {meta.get('face_width_px_median')} px。"
            "口型/表情关键点不可靠时宁可不给结论，也不猜测；本结果不参与综合评分。",
            "人脸覆盖率低于 35% 或人脸过小（<44 px）",
            quality=meta, elapsed=time.time() - t0,
        )

    # 2) 声学特征（歌曲优先用分离人声轨；语音/无分离则用 16k 原音）
    audio_src = "mix"
    y = None
    sr = 16000
    vp = Path(vocals_path) if vocals_path else None
    if vp is not None and vp.exists() and content.get("used_vocals"):
        try:
            import soundfile as sf
            y, sr = sf.read(str(vp), always_2d=False)
            y = np.asarray(y, dtype=np.float32)
            if y.ndim > 1:
                y = y.mean(axis=1)
            audio_src = "vocals"
        except Exception as e:  # noqa: BLE001
            log.warning("AV vocals load failed: %s", e)
            y = None
    if y is None:
        if audio16k is None:
            return av_unavailable("没有可用的音频轨做声画分析。", time.time() - t0)
        y = np.asarray(audio16k, dtype=np.float32)
        sr = 16000
        audio_src = "mix"

    analyze_s = min(float(meta.get("analyzed_seconds") or 60.0), float(info.get("duration") or 60.0))
    try:
        A = _extract_audio_features(y, sr, analyze_s)
    except Exception as e:  # noqa: BLE001
        log.exception("AV audio features failed")
        return av_unavailable(f"声学特征提取失败：{type(e).__name__}: {e}", time.time() - t0)

    # 3) 统一时间网格（按实际视频帧间隔）
    tv = np.array([r["t"] for r in rows], dtype=float)
    if len(tv) < 5:
        return av_not_applicable("too_short", "不适用：视频过短", "视频过短，无法做声画同步分析",
                                 "有效时长不足 2 秒。", "视频过短", quality=meta, elapsed=time.time() - t0)
    fps = max(6.0, min(20.0, (len(tv) - 1) / max(1e-3, tv[-1] - tv[0])))
    dur = min(tv[-1] + 1.0 / fps, analyze_s)
    t_grid = np.arange(0.0, max(2.0, dur), 1.0 / fps)

    def vseries(key: str, smooth_s: float = 0.08) -> np.ndarray:
        arr = np.array([r.get(key, np.nan) if r.get("ok") else np.nan for r in rows], dtype=float)
        ok = np.isfinite(arr)
        if ok.sum() < 3:
            return np.full(len(t_grid), np.nan)
        g = _interp_to(tv[ok], arr[ok], t_grid, max_gap=0.40)
        return _smooth(g, max(1, int(round(smooth_s * fps))))

    gap_v = vseries("gap")
    mar_v = vseries("mar")
    marea_v = vseries("marea")
    lipw_v = vseries("lipw")
    jaw_v = vseries("jaw")
    eye_v = vseries("eye")
    brow_v = vseries("brow")
    cx_v = vseries("cx", 0.02)
    cy_v = vseries("cy", 0.02)
    # 神态—歌声情绪一致性：MediaPipe 表情 blendshape 与嘴角几何高度
    bs_smile_v = vseries("bs_smile", 0.20)
    bs_frown_v = vseries("bs_frown", 0.15)
    bs_brow_down_v = vseries("bs_brow_down", 0.15)
    bs_brow_inner_v = vseries("bs_brow_inner", 0.15)
    smile_geo_v = vseries("smile_geo", 0.20)
    # 口腔状态—发声开口一致性：内唇开口面积 + 下颌张开（blendshape）
    iaper_v = vseries("iaper", 0.08)
    jawopen_v = vseries("bs_jaw", 0.08)
    # v1.13 口腔可见空腔：内唇区域内暗腔像素比例与亮组织（舌/牙齿）填充比例
    cavity_v = vseries("cavity_ratio", 0.12)
    tissue_v = vseries("tissue_ratio", 0.12)
    # v1.21 技巧—口颌状态：高音吃力相关的挤眼/面颊收紧 blendshape
    bs_eye_squint_v = vseries("bs_eye_squint", 0.15)
    bs_cheek_v = vseries("bs_cheek", 0.15)
    # v1.23 辅音口型—声学失配：圆唇 blendshape 用于排除圆唇元音（u/o）造成的收窄
    bs_pucker_v = vseries("bs_pucker", 0.08)

    has_mouth = np.isfinite(gap_v) & np.isfinite(marea_v) & np.isfinite(mar_v)
    mouth_open = np.where(has_mouth, _z(_fill_nan(gap_v)) + _z(_fill_nan(marea_v)) + _z(_fill_nan(mar_v)), np.nan)

    tA = A["t"]
    db_g = _interp_to(tA, A["db"], t_grid, max_gap=0.25)
    onset_g = _interp_to(tA, A["onset"], t_grid, max_gap=0.25)
    f1_g = _interp_to(tA, A["f1"], t_grid, max_gap=0.20) if np.isfinite(A["f1"]).sum() > 20 else np.full(len(t_grid), np.nan)
    f2_g = _interp_to(tA, A["f2"], t_grid, max_gap=0.20) if np.isfinite(A["f2"]).sum() > 20 else np.full(len(t_grid), np.nan)
    midi_g = _interp_to(tA, A["midi"], t_grid, max_gap=0.20) if np.isfinite(A["midi"]).sum() > 20 else np.full(len(t_grid), np.nan)
    cent_g = _interp_to(tA, A["cent"], t_grid, max_gap=0.25) if np.isfinite(A["cent"]).sum() > 20 else np.full(len(t_grid), np.nan)
    voiced_g = _interp_to(tA, A["voiced"].astype(float), t_grid, max_gap=0.20) >= 0.5
    rms_z = _z(_fill_nan(db_g))
    onset_z = _z(_fill_nan(onset_g))

    # 4) 指标
    mouth_energy = _xcorr(rms_z, mouth_open, fps, max_lag_s=0.40)
    mouth_onset = _xcorr(onset_z, mouth_open, fps, max_lag_s=0.40)
    # 音节频带（1.5–6 Hz）：RMS 与 onset 各自求正相关最大值，取较强的一项
    mouth_bp = _bandpass(mouth_open, fps)
    rms_bp = _bandpass(rms_z, fps)
    onset_bp = _bandpass(onset_z, fps)
    r_syll_rms, lag_syll_rms = _positive_best(rms_bp, mouth_bp, fps, max_lag_s=0.35)
    r_syll_onset, lag_syll_onset = _positive_best(onset_bp, mouth_bp, fps, max_lag_s=0.35)
    # 候选选择：若某一候选的延迟落在生理合理窗（-120..+180 ms）且正相关与最大值相差 <0.05，
    # 优先取合理窗内的候选，避免把“近零延迟的弱相关”误判为“大幅错位”。
    cands = [("rms", r_syll_rms, lag_syll_rms), ("onset", r_syll_onset, lag_syll_onset)]
    max_r = max(c[1] for c in cands)
    plausible = [c for c in cands if -120 <= c[2] <= 180 and c[1] >= max_r - 0.05]
    chosen = max(plausible, key=lambda c: c[1]) if plausible else max(cands, key=lambda c: c[1])
    syll_src, syll_r, syll_lag = chosen
    syll_bp_audio = rms_bp if syll_src == "rms" else onset_bp
    surrogate = _surrogate_p(syll_bp_audio, mouth_bp, fps, syll_r)

    # 元音开口度：F1 ↔ gap（只在浊音且有声学/视觉值的帧）
    vowel_good = voiced_g & np.isfinite(f1_g) & np.isfinite(gap_v) & np.isfinite(db_g) & (db_g > A["noise_floor_db"] + 4.0)
    vowel_stat = _spearman(gap_v, f1_g) if vowel_good.sum() >= 30 else {"rho": None, "p": None, "n": int(vowel_good.sum())}
    # 用同一 good 掩码重算 Spearman（_spearman 内部只看有限值，f1 非浊音已是 NaN，因此一致）
    vowel_mismatch = None
    if vowel_good.sum() >= 45:
        g_vals = gap_v[vowel_good]
        f_vals = f1_g[vowel_good]
        qg = np.percentile(g_vals, [33, 67])
        qf = np.percentile(f_vals, [33, 67])
        open_audio = f_vals >= qf[1]
        closed_audio = f_vals <= qf[0]
        mism = int((open_audio & (g_vals <= qg[0])).sum() + (closed_audio & (g_vals >= qg[1])).sum())
        vowel_mismatch = round(100.0 * mism / max(1, int(vowel_good.sum())), 1)
    lip_rounding = _spearman(lipw_v, f2_g) if (voiced_g & np.isfinite(f2_g) & np.isfinite(lipw_v)).sum() >= 30 else {"rho": None, "p": None, "n": 0}

    # 表情/唇形提前量（弱证据）：4 个候选对的最佳 |r| 是否落在视觉领先 ≥250 ms
    expr_brow = _positive_any_lag(midi_g, brow_v, fps, max_lag_s=0.50)
    expr_eye = _positive_any_lag(midi_g, -_fill_nan(eye_v), fps, max_lag_s=0.50) if np.isfinite(eye_v).sum() > 5 else None
    lip_f2 = _positive_any_lag(f2_g, lipw_v, fps, max_lag_s=0.50) if np.isfinite(f2_g).sum() > 20 else None
    mouth_rms_full = _positive_any_lag(rms_z, mouth_open, fps, max_lag_s=0.50)
    anticipation_details: list[str] = []
    for label, item in [("眉眼-音高", expr_brow), ("眼裂-音高", expr_eye), ("唇宽-F2", lip_f2), ("口型-音量", mouth_rms_full)]:
        # 只有“预期方向为正”的相关且视觉显著领先（≥250 ms）才计票；负相关/边缘伪峰不计
        if item and item["best"] >= 0.15 and item["lag_ms"] <= -250:
            anticipation_details.append(f"{label} 领先 {-item['lag_ms']} ms（r={item['best']:.2f}）")
    anticipation_votes = len(anticipation_details)

    # 头部动作 & 口周/上半脸动作能量（描述）
    cx_f, cy_f = _fill_nan(cx_v), _fill_nan(cy_v)
    dt = 1.0 / fps
    head_speed = np.hypot(np.diff(cx_f), np.diff(cy_f)) / dt
    head_motion_rel = float(np.median(head_speed)) if len(head_speed) else 0.0
    mouth_motion = float(np.mean(np.abs(np.diff(_fill_nan(gap_v))))) if np.isfinite(gap_v).sum() > 3 else 0.0
    upper_motion = float(np.mean(np.abs(np.diff(_fill_nan(eye_v))) + np.abs(np.diff(_fill_nan(brow_v))))) if np.isfinite(eye_v).sum() > 3 else 0.0

    # 气口
    b_events = A["breath_events"]
    b_per_min = len(b_events) / max(1e-3, analyze_s / 60.0)

    # 5) 评分
    c_syll, h_syll, ev_syll = _score_syllable(syll_r, syll_lag)
    c_zero, h_zero, ev_zero = _score_zero_lag(mouth_energy["zero"] if mouth_energy else None)
    c_vowel, h_vowel, ev_vowel = _score_vowel(vowel_stat, vowel_mismatch)
    c_antic, h_antic, ev_antic = _score_anticipation(
        anticipation_votes, anticipation_details,
        has_data=any(x is not None for x in (expr_brow, expr_eye, lip_f2, mouth_rms_full)),
    )
    c_effort, h_effort, ev_effort, effort_metrics = _score_effort_coupling(
        midi_g, mouth_open, brow_v, eye_v, rms_z, fps,
    )
    # 五分量权重：把原四分量按 0.85 等比缩放，新增“音高—表情/口型耦合”0.15。
    components = [
        {"key": "syllable_sync", "name": "音节级口型—能量同步", "score": round(c_syll, 1), "weight": 0.30,
         "weighted": round(c_syll * 0.30, 2), "headline": h_syll, "evidence": ev_syll,
         "detail": (f"将口型开合（inner-lip gap / 眼距 与口唇面积的标准化合成）和人声能量包络做 1.5–6 Hz 带通后，"
                    f"在 ±350 ms 内搜索正相关峰值：r={syll_r:.3f}（来源 {syll_src}，{_lag_label(syll_lag)}，"
                    f"替代检验 p={surrogate.get('p')}，z={surrogate.get('z')}）。"
                    "真实演唱的音节重音通常与口型开合在 0–150 ms 内同向变化；r 接近 0 或视觉明显领先更像“对节拍做口型”。")},
        {"key": "zero_lag_energy", "name": "零延迟口型—音量关系", "score": round(c_zero, 1), "weight": 0.17,
         "weighted": round(c_zero * 0.17, 2), "headline": h_zero, "evidence": ev_zero,
         "detail": (f"未做时间偏移时，口型开合与平滑人声 RMS 的相关系数 r0={mouth_energy['zero'] if mouth_energy else None}；"
                    f"最佳绝对相关 r={mouth_energy['best'] if mouth_energy else None}（{_lag_label(mouth_energy['lag_ms'] if mouth_energy else None)}），"
                    f"起始强度 onset 的零延迟相关为 {mouth_onset['zero'] if mouth_onset else None}。"
                    "正常演唱中音量增大通常伴随口型张开；负相关或近零提示口型与声音脱节。")},
        {"key": "vowel_openness", "name": "元音开口度—口型匹配", "score": round(c_vowel, 1), "weight": 0.25,
         "weighted": round(c_vowel * 0.25, 2), "headline": h_vowel, "evidence": ev_vowel,
         "detail": (f"在浊音帧上用 12 阶 LPC 估计第一共振峰 F1（开口元音 F1 高、闭口元音 F1 低），"
                    f"与口型开合 gap 做 Spearman 相关：ρ={vowel_stat.get('rho')}，p={vowel_stat.get('p')}，n={vowel_stat.get('n')}；"
                    f"按 F1 三分位与 gap 三分位交叉定义为“极端不匹配”的帧占 {vowel_mismatch if vowel_mismatch is not None else '—'}%。"
                    "开口音应张嘴、闭口音应收口；若口型与 F1 不相关，说明画面口型不是由这段声音的元音驱动的。")},
        {"key": "effort_coupling", "name": "音高—表情/口型耦合", "score": round(c_effort, 1), "weight": 0.15,
         "weighted": round(c_effort * 0.15, 2), "headline": h_effort, "evidence": ev_effort,
         "detail": ev_effort},
        {"key": "anticipation", "name": "表情/动作提前量", "score": round(c_antic, 1), "weight": 0.13,
         "weighted": round(c_antic * 0.13, 2), "headline": h_antic, "evidence": ev_antic,
         "detail": ("检查眉眼-音高、眼裂-音高、唇宽-F2、口型-音量 4 对特征的最佳相关延迟；"
                    f"视觉领先 ≥250 ms 的项数 {anticipation_votes}。"
                    + (f"证据：{'; '.join(anticipation_details)}。" if anticipation_details else "未发现系统性提前。")
                    + "真实演唱中表情由正在发出的声音带动，允许 0–200 ms 的神经/肌肉延迟；系统性提前常见于看节拍预判式对口型。"
                    "注意：短时、方向与即将到来的音高/元音目标一致的口颌/唇形预动（协同发音准备）由 v1.16「预备动作—协同发音」旁证模块单独评估；"
                    "本分量只针对跨大范围、与当前目标无关的泛化视觉领先，不把局部构音预备当作 AI 证据。")},
    ]
    av_score = float(sum(c["weighted"] for c in components))
    # 元音/唇形一致性作为描述项，不加分
    av_score = float(np.clip(av_score, 5.0, 95.0))
    verdict_key, verdict_label, tone = _verdict(av_score)
    sig_count = 0
    if vowel_stat.get("p") is not None and vowel_stat["p"] < 0.05:
        sig_count += 1
    if surrogate.get("p") is not None and surrogate["p"] < 0.05:
        sig_count += 1
    if mouth_energy and abs(mouth_energy["zero"]) >= 0.12:
        sig_count += 1
    conf = _confidence(meta, sig_count, analyze_s)

    # 6) 与综合分的保守融合建议（logit 空间，上限 ±0.40 logit）
    av_p = av_score / 100.0
    delta = 0.0
    if abs(av_score - 50.0) >= 6.0 and conf["score"] >= AV_MIN_CONFIDENCE_FOR_FUSION:
        raw_delta = AV_FUSION_WEIGHT * (math.log(max(1e-4, min(1 - 1e-4, av_p)) / (1.0 - max(1e-4, min(1 - 1e-4, av_p)))) - 0.0)
        delta = float(np.clip(raw_delta, -AV_FUSION_MAX_LOGIT, AV_FUSION_MAX_LOGIT))
        if conf["score"] < 58.0:
            delta *= 0.6
    delta = round(delta, 4)

    # 7) 解释与摘要
    for_ai: list[dict[str, Any]] = []
    for_real: list[dict[str, Any]] = []
    for c in components:
        item = {"title": f"{c['name']}：{c['headline']}", "detail": c["detail"], "strength": round(abs(c["score"] - 50) / 50.0, 2), "key": c["key"]}
        if c["score"] >= 58:
            for_ai.append(item)
        elif c["score"] <= 42:
            for_real.append(item)
    # 补充描述项
    if mouth_energy and mouth_onset:
        if mouth_onset["zero"] <= -0.10:
            for_ai.append({
                "title": f"音节起始与口型变化不同步（零延迟 r={mouth_onset['zero']:.2f}）",
                "detail": "人声 onset 强度与口型开合的零延迟相关为负，说明音节起音时口型往往正在闭合或未张开，不符合“声音一起、口型即开”。",
                "strength": 0.45, "key": "onset_zero",
            })
        elif mouth_onset["zero"] >= 0.18:
            for_real.append({
                "title": f"音节起始与口型开合同步（零延迟 r={mouth_onset['zero']:.2f}）",
                "detail": "人声 onset 强度与口型开合的零延迟相关为正，音节起音与张嘴动作同向。",
                "strength": 0.35, "key": "onset_zero",
            })
    if lip_rounding.get("rho") is not None:
        rr = lip_rounding["rho"]
        if rr >= 0.20 and lip_rounding["p"] is not None and lip_rounding["p"] < 0.05:
            for_real.append({
                "title": f"唇形圆展与 F2 同向（ρ={rr:.2f}）",
                "detail": "F2 越高（前元音/展唇）唇宽越大，F2 越低（后元音/圆唇）唇宽越窄；该相关性仅作描述，不参与评分。",
                "strength": 0.30, "key": "lip_rounding",
            })
        elif rr <= -0.20 and lip_rounding["p"] is not None and lip_rounding["p"] < 0.05:
            for_ai.append({
                "title": f"唇形圆展与 F2 反向（ρ={rr:.2f}）",
                "detail": "理论上展唇对应高 F2、圆唇对应低 F2；该片段呈反向相关，提示口型与元音不匹配（但 F2 估计在强伴奏/混响下噪声较大，仅作弱旁证）。",
                "strength": 0.30, "key": "lip_rounding",
            })
    for_ai.sort(key=lambda x: x.get("strength", 0), reverse=True)
    for_real.sort(key=lambda x: x.get("strength", 0), reverse=True)

    caveats = [
        "声画一致性只分析 2D 可见人脸关键点与声学特征的相关关系，不是唇语识别，也不能证明画面人物身份或换脸。",
        "手持麦克风/手部遮挡口周、侧脸、强美颜滤镜、低分辨率、镜头切换与俯仰角都会让口型关键点失真；口周遮挡时口型类指标应降权看待。",
        "整体音画偏移（平台转码、录屏、蓝牙耳机延迟）会让所有特征系统性领先/滞后；本模块会报告各项最佳延迟，若所有项同向且幅度相近，优先怀疑整体偏移而非假唱。",
        "演唱风格差异大：抒情慢歌口型幅度小、说唱/快歌口型密集、刻意夸张表演都可能导致同步相关偏低；本维度只作为辅助证据，不单独定性 AI 假唱。",
        "尚未在带人工标注真/假口型的大规模演唱视频数据集上评测；权重与阈值来自声学—构音生理约束与本机小样本工程校准。",
    ]
    if any(v.get("p") is not None and v["p"] < 0.05 for v in [vowel_stat]):
        caveats.append("检测到口周遮挡/压缩等限制时相关性会被低估；如结果与人工听审冲突，请用未压缩原始视频复核。")
    caveats.append(
        "音高—表情/口型耦合是相关证据：弱混声/假声/气声唱高音时口型可能收小、眉眼可能放松，手持麦遮挡口型也会让口型—音高相关失真；"
        "该分量仅在同时满足负相关显著、且口型/眉眼主要随音量变化时才给较高异常分，绝不单独定性。"
    )

    # 摘要 headline/summary
    headline = f"声画一致性指数 {av_score:.0f}/100 · {verdict_label}"
    sig_parts = []
    if vowel_stat.get("rho") is not None:
        sig_parts.append(f"F1—口型 ρ={vowel_stat['rho']:.2f}（p={vowel_stat['p']:.2g}）")
    sig_parts.append(f"音节同步 r={syll_r:.2f}/{_lag_label(syll_lag)}")
    if mouth_energy:
        sig_parts.append(f"零延迟口型—音量 r={mouth_energy['zero']:.2f}")
    if anticipation_votes:
        sig_parts.append(f"{anticipation_votes} 项表情提前于声音")
    if effort_metrics.get("mouth_pitch", {}).get("rho") is not None or effort_metrics.get("brow_pitch", {}).get("rho") is not None:
        _mp = effort_metrics.get("mouth_pitch", {}).get("rho")
        _bp = effort_metrics.get("brow_pitch", {}).get("rho")
        sig_parts.append(
            "音高—表情/口型："
            + (f"口型 ρ={_mp:+.2f}" if _mp is not None else "口型 —")
            + " / " + (f"抬眉 ρ={_bp:+.2f}" if _bp is not None else "抬眉 —")
        )
    if audio_src == "vocals":
        sig_parts.append("声学以分离人声轨为准")
    summary = ("；".join(sig_parts) + "。"
               + ("口型与声音的耦合在多项指标上一致，更像声音驱动表情的真实演唱。" if av_score <= 44 else
                  "指标方向不一致，声画证据混合，请结合口型遮挡、表演风格与整体音画偏移综合判断。" if av_score < 56 else
                  "多项指标显示口型/表情与声音脱节或提前，提示声画可能不同源（预录/合成音轨对口型或表演式假唱），但只作辅助证据。"))
    if delta < -0.02:
        summary += f" 该结果使综合 AI 概率保守下调（logit {delta:+.2f}）。"
    elif delta > 0.02:
        summary += f" 该结果使综合 AI 概率保守上调（logit {delta:+.2f}）。"
    else:
        summary += " 声画证据未触发综合分调整（±0.02 logit 以内或置信度不足）。"

    # 8) 时间线 & 帧（供前端绘图）
    timeline = []
    step_t = max(1, int(round(fps / 4.0)))  # 4 Hz
    for i in range(0, len(t_grid), step_t):
        timeline.append({
            "t": round(float(t_grid[i]), 2),
            "mouth": round(float(_fill_nan(mouth_open)[i]), 2) if has_mouth.any() else None,
            "rms": round(float(rms_z[i]), 2) if np.isfinite(rms_z[i]) else None,
            "f1": round(float(f1_g[i]), 1) if np.isfinite(f1_g[i]) else None,
            "midi": round(float(midi_g[i]), 2) if np.isfinite(midi_g[i]) else None,
            "brow": round(float(brow_v[i]), 4) if np.isfinite(brow_v[i]) else None,
            "eye": round(float(eye_v[i]), 4) if np.isfinite(eye_v[i]) else None,
        })
    frames_out = []
    for r in valid[::max(1, int(round(fps / 2.0)))]:
        frames_out.append({"t": r["t"], "gap": r["gap"], "mar": r["mar"], "lipw": r["lipw"],
                           "eye": r["eye"], "brow": r["brow"], "cx": r["cx"], "cy": r["cy"]})
    frames_out = frames_out[:240]

    metrics = {
        "audio_source": audio_src,
        "f0_tracker": A["f0_tracker"],
        "rms_noise_floor_db": A["noise_floor_db"],
        "rms_dynamic_range_db": round(float(np.percentile(A["db"], 90) - np.percentile(A["db"], 10)), 1),
        "voiced_ratio": round(float(np.mean(A["voiced"])), 3),
        "mouth_energy": mouth_energy,
        "mouth_onset": mouth_onset,
        "syllable_sync": {"r": round(syll_r, 3), "lag_ms": int(round(syll_lag)), "source": syll_src,
                          "r_rms": round(r_syll_rms, 3), "lag_rms_ms": int(round(lag_syll_rms)),
                          "r_onset": round(r_syll_onset, 3), "lag_onset_ms": int(round(lag_syll_onset)),
                          "surrogate": surrogate},
        "vowel_openness": {**vowel_stat, "mismatch_pct": vowel_mismatch},
        "lip_rounding": lip_rounding,
        "effort_coupling": effort_metrics,
        "expression": {"brow_midi": expr_brow, "eye_midi": expr_eye,
                       "anticipation_votes": anticipation_votes, "anticipation_details": anticipation_details},
        "head_motion_rel": round(float(head_motion_rel), 4),
        "mouth_motion_energy": round(mouth_motion, 5),
        "upper_motion_energy": round(upper_motion, 5),
        "camera_temporal": (visual or {}).get("temporal") or {},
    }
    metrics_cards = [
        {"label": "人脸覆盖", "value": f"{len(valid)}/{len(rows)} 帧（{cov * 100:.0f}%）",
         "hint": f"人脸宽度中位 {meta.get('face_width_px_median')} px · 分析 {analyze_s:.1f} s"},
        {"label": "音节级同步", "value": f"r={syll_r:.2f} · {_lag_label(syll_lag)}",
         "hint": f"1.5–6 Hz 带通，来源 {syll_src}；替代检验 p={surrogate.get('p')}，z={surrogate.get('z')}"},
        {"label": "零延迟口型—音量", "value": f"r={mouth_energy['zero']:.2f}" if mouth_energy else "—",
         "hint": f"最佳绝对相关 r={mouth_energy['best']:.2f}（{_lag_label(mouth_energy['lag_ms'])}）" if mouth_energy else "证据不足"},
        {"label": "音高—表情/口型", "value": (
            f"ρ口型={effort_metrics['mouth_pitch']['rho']:+.2f} · ρ抬眉={effort_metrics['brow_pitch']['rho']:+.2f}"
            if effort_metrics.get("mouth_pitch", {}).get("rho") is not None and effort_metrics.get("brow_pitch", {}).get("rho") is not None
            else (f"ρ口型={effort_metrics['mouth_pitch']['rho']:+.2f}" if effort_metrics.get("mouth_pitch", {}).get("rho") is not None
                  else (f"ρ抬眉={effort_metrics['brow_pitch']['rho']:+.2f}" if effort_metrics.get("brow_pitch", {}).get("rho") is not None else "证据不足"))
        ), "hint": ("4 Hz 时间线 Spearman；负值=音越高口型/眉眼越收/越松；"
                    f"口型—音量 ρ={effort_metrics.get('mouth_rms', {}).get('rho', '—')} · 抬眉—音量 ρ={effort_metrics.get('brow_rms', {}).get('rho', '—')}；手持麦遮挡口周时降权")},
        {"label": "元音开口度匹配", "value": (f"ρ={vowel_stat['rho']:.2f}（p={vowel_stat['p']:.2g}）" if vowel_stat.get("rho") is not None else "证据不足"),
         "hint": (f"LPC F1 与口型开合 Spearman · 极端不匹配 {vowel_mismatch if vowel_mismatch is not None else '—'}% · n={vowel_stat.get('n')}")},
        {"label": "表情提前量", "value": f"{anticipation_votes} 项视觉领先 ≥250 ms" if anticipation_votes else "未发现系统性提前",
         "hint": ("；".join(anticipation_details) if anticipation_details else "眉眼/唇形/口型最佳延迟均不早于声音")},
        {"label": "气口事件", "value": f"{len(b_events)} 次 / {b_per_min:.1f} 次每分钟",
         "hint": "基于 CREPE 周期性 <0.35、高谱质心/谱平坦度、后接浊音起唱的非浊音段；Demucs 分离会削弱气声，仅作描述"},
        {"label": "头部动作", "value": f"相对速度中位 {head_motion_rel:.3f} /s",
         "hint": f"口型动作能量 {mouth_motion:.4f} · 上半脸动作能量 {upper_motion:.4f}（描述性，不计分）"},
    ]
    expr_dyn = _analyze_expression_dynamics(rows, fps, analyze_s)
    if expr_dyn.get("available"):
        metrics["expression_dynamics"] = expr_dyn.get("metrics")
        _edm = expr_dyn.get("metrics") or {}
        _bm = _edm.get("rho_brow_mouth")
        metrics_cards.append({"label": "眨眼与表情协同",
                              "value": f"{_edm.get('blinks', 0)} 次眨眼 · ρ眉—嘴={('—' if _bm is None else f'{_bm:+.2f}')}",
                              "hint": f"表情微动态指数 {expr_dyn['score']:.0f}/100（上半脸参与/协同，仅旁证不改分）"})
    pros_expr = _analyze_prosody_expression(t_grid, fps, midi_g, db_g, cent_g, brow_v, eye_v, voiced_g, A["noise_floor_db"])
    if pros_expr.get("available"):
        metrics["prosody_expression"] = pros_expr.get("metrics")
        _pem = pros_expr.get("metrics") or {}
        _pr = _pem.get("rho_prosody_upper")
        _pp = _pem.get("p_prosody_upper")
        metrics_cards.append({"label": "语气—表情匹配",
                              "value": f"ρ={('—' if _pr is None else f'{_pr:+.2f}')} · 指数 {pros_expr['score']:.0f}/100",
                              "hint": f"复合语气强度 vs 上半脸 Spearman（p={('—' if _pp is None else f'{_pp:.2g}')}）；仅旁证不改分"})
    affect_cong = analyze_affect_congruence(
        t_grid, fps,
        face={"bs_smile": bs_smile_v, "bs_frown": bs_frown_v,
              "bs_brow_down": bs_brow_down_v, "bs_brow_inner": bs_brow_inner_v,
              "smile_geo": smile_geo_v, "mar": mar_v},
        vocal={"midi_g": midi_g, "cent_g": cent_g, "db_g": db_g, "voiced_g": voiced_g,
               "raw_midi": A["midi"], "raw_cent": A["cent"], "raw_db": A["db"],
               "raw_voiced": A["voiced"], "noise_floor_db": A["noise_floor_db"]},
    )
    if affect_cong.get("available"):
        metrics["affect_congruence"] = affect_cong.get("metrics")
        _acm = affect_cong.get("metrics") or {}
        _adr = _acm.get("dynamic_rho")
        metrics_cards.append({"label": "神态—歌声情绪",
                              "value": f"静态 {_acm.get('static_score', '—')} · 动态 {('—' if _adr is None else f'ρ={_adr:+.2f}')} · 指数 {affect_cong['score']:.0f}/100",
                              "hint": "持续笑意/紧绷 vs 歌声低沉/明亮（静态）+ 控制张口度后的笑意变化与歌声明暗/高低同步（动态）；仅旁证不改分"})

    # 口腔状态—发声开口一致性：洪亮/高亮/高音时内口腔应打开；用可见开口 + 张口时可见暗腔像素近似（不含舌头关键点）
    try:
        oral_state = analyze_oral_state(
            t_grid, fps, db_g, cent_g, midi_g, voiced_g,
            gap_v, iaper_v, jawopen_v, A["noise_floor_db"],
            cavity_ratio=cavity_v, tissue_ratio=tissue_v,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("AV oral state analysis failed")
        oral_state = oral_unavailable(f"口腔状态分析异常：{type(e).__name__}: {e}")
    if oral_state.get("available"):
        metrics["oral_state"] = oral_state.get("metrics")
        _osm = oral_state.get("metrics") or {}
        _cav_txt = (
            f" · 张口空腔不足 {_osm.get('visible_cavity_blocked_pct', 0):.0f}%（{_osm.get('visible_cavity_blocked_seconds', 0):.2f} s）"
            if _osm.get("visible_cavity_available") else " · 像素空腔未启用"
        )
        metrics_cards.append({"label": "口腔状态—发声开口",
                              "value": f"高需求失配 {_osm.get('mismatch_pct', 0):.1f}%{_cav_txt} · 指数 {oral_state['score']:.0f}/100",
                              "hint": "洪亮/高亮/高音需求帧中嘴几乎未张开的占比，以及嘴唇已明显张开但内唇区域可见暗腔不足的占比；像素亮度近似内口腔空腔，不含舌头关键点，仅旁证不改分"})

    # v1.16 预备动作—协同发音：快速音高跃迁/元音转换前，口颌与唇形是否提前进入目标方向
    try:
        preparation = analyze_preparation(
            t_grid, fps, midi_g, db_g, voiced_g, gap_v, iaper_v, jawopen_v, A["noise_floor_db"],
            f1_g=f1_g, f2_g=f2_g, lipw=lipw_v,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("AV preparation analysis failed")
        preparation = preparation_unavailable(f"预备动作—协同发音分析异常：{type(e).__name__}: {e}")
    if preparation.get("available"):
        metrics["preparation"] = preparation.get("metrics")
        _prm = preparation.get("metrics") or {}
        metrics_cards.append({
            "label": "预备动作—协同发音",
            "value": (f"提前起势 {_prm.get('total_passed', 0)}/{_prm.get('total_assessable', 0)} 次"
                      f" · 指数 {preparation['score']:.0f}/100"),
            "hint": (
                "快速音高跃迁/元音转换前，口颌或唇形是否提前 1 帧以上朝目标方向起势（音高跃迁准备 + 元音转换预动）；"
                "不能识别翘舌/平舌或直接追踪舌头，非音乐专业初学真人也可能缺少预备；仅旁证不改分"
            ),
        })

    # v1.21 歌唱技巧—口颌/面部状态：强颤音时口唇/下颌可见微抖；高音用力时口颌打开/面部吃力
    try:
        technique_state = analyze_technique_state(
            t_grid, fps, A["t"], A["midi"], A["voiced"],
            lipw_v, gap_v, jawopen_v, jawopen_v, iaper_v,
            bs_brow_down_v, bs_frown_v, bs_eye_squint_v, bs_cheek_v,
            midi_g, db_g, cent_g, voiced_g, A["noise_floor_db"],
        )
    except Exception as e:  # noqa: BLE001
        log.exception("AV technique state analysis failed")
        technique_state = technique_unavailable(f"歌唱技巧—口颌状态分析异常：{type(e).__name__}: {e}")
    if technique_state.get("available"):
        metrics["technique_state"] = technique_state.get("metrics")
        _tsm = technique_state.get("metrics") or {}
        metrics_cards.append({
            "label": "技巧—口颌状态",
            "value": (
                f"颤音 {_tsm.get('vibrato_visual_pass', 0)}/{_tsm.get('vibrato_visual_assessable', 0)} 可见微抖 · "
                f"高音 {_tsm.get('high_note_pass', 0)}/{_tsm.get('high_note_assessable', 0)} 有反应 · "
                f"指数 {technique_state['score']:.0f}/100"
            ),
            "hint": "强颤音段口唇/下颌是否同频微抖、高音用力段口颌/面部是否更吃力；MediaPipe 看不到喉部，仅以口唇/下颌代理，15 fps/闭口音/假声易漏检，仅旁证不改分",
        })

    # v1.23 辅音口型—声学失配：齿音/唇音/舌音发声体态出现，但同期音频没有对应辅音声学标记
    try:
        consonant_posture = analyze_consonant_posture(
            t_grid, fps,
            gap_v, lipw_v, jawopen_v, bs_pucker_v, tissue_v, cavity_v,
            A["t"], A["db"], A["voiced"], A["flat"], A["cent"], A["onset"], A["hf_ratio"],
            noise_floor_db=A["noise_floor_db"], audio_source=audio_src,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("AV consonant posture analysis failed")
        consonant_posture = consonant_posture_unavailable(f"辅音口型—声学失配分析异常：{type(e).__name__}: {e}")
    if consonant_posture.get("available") and consonant_posture.get("applicable"):
        metrics["consonant_posture"] = consonant_posture.get("metrics")
        _cpm = consonant_posture.get("metrics") or {}
        metrics_cards.append({
            "label": "辅音口型—声学失配",
            "value": (
                f"失配 {_cpm.get('mismatch_total', 0)}/{_cpm.get('assessable_total', 0)} 次"
                f"（{_cpm.get('labial_mismatched', 0)} 唇 / {_cpm.get('dental_mismatched', 0)} 齿 / "
                f"{_cpm.get('lingual_mismatched', 0)} 舌代理，{float(_cpm.get('mismatch_seconds') or 0):.2f} s）"
                f" · 指数 {consonant_posture['score']:.0f}/100"
            ),
            "hint": (
                "持续演唱中画面出现闭唇/展唇窄口/中性唇短暂收窄，同期音频却缺能量凹陷、起音、高频擦音或非浊音噪声；"
                "478 点看不到舌头，舌音仅为可见口型代理，15 fps/遮挡/滤镜/去齿音易漏检，仅旁证不改分"
            ),
        })

    # v1.24 气口—超长句/超长音生理一致性：检测超常连续演唱、气口缺失/短促与画面气口不对应
    try:
        breath_capacity = analyze_breath_capacity(
            A, rows, meta,
            audio_source=audio_src,
            duration_s=analyze_s,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("AV breath capacity analysis failed")
        breath_capacity = breath_capacity_unavailable(f"气口—长句长音生理一致性分析异常：{type(e).__name__}: {e}")
    if breath_capacity.get("available") and breath_capacity.get("applicable"):
        metrics["breath_capacity"] = breath_capacity.get("metrics")
        _bcm = breath_capacity.get("metrics") or {}
        metrics_cards.append({
            "label": "气口—长句长音",
            "value": (
                f"最长连续 {float(_bcm.get('longest_run_s') or 0):.1f} s · "
                f"最长单音 {float(_bcm.get('longest_note_s') or 0):.1f} s · "
                f"最长支撑比 {_bcm.get('support_ratio_max') if _bcm.get('support_ratio_max') is not None else '—'} "
                f"· 指数 {breath_capacity['score']:.0f}/100"
            ),
            "hint": (
                "连续演唱超常/持续单音 + 段前气口缺失或短促 + 画面可见吸气与音频停顿/连续长音是否对应；"
                "只在无换气超长段或气口明显失配时启用，画面只看口周张开/下颌代理，仅旁证不改分"
            ),
        })

    # v1.26 麦克风类型—持握姿态—近讲声学一致性：像手持/遮挡下脸时，近讲声学是否支持
    try:
        mic_posture = analyze_mic_posture(
            rows, t_grid, fps, gap_v, iaper_v, jawopen_v, A,
            audio_source=audio_src,
            duration_s=analyze_s,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("AV mic posture analysis failed")
        mic_posture = mic_posture_unavailable(f"麦克风持握—近讲声学一致性分析异常：{type(e).__name__}: {e}")
    if mic_posture.get("available") and mic_posture.get("applicable"):
        metrics["mic_posture"] = mic_posture.get("metrics")
        _mpm = mic_posture.get("metrics") or {}
        metrics_cards.append({
            "label": "麦克风持握—近讲一致",
            "value": (
                f"遮挡代理 {float(_mpm.get('hold_proxy_ratio') or 0) * 100:.0f}% · "
                f"近讲支持 {float(_mpm.get('near_field_support') or 0):.0f}/100 · "
                f"指数 {mic_posture['score']:.0f}/100"
            ),
            "hint": (
                "持续演唱帧出现手持麦/手挡下脸式遮挡代理，同时低/高频近讲支持不足时提示持握—近讲矛盾；"
                "不识别麦克风型号，侧脸/低头/手挡脸也会触发，仅旁证不改分；请回放切片并对照人工持握/指向清单"
            ),
        })

    # v1.26 高跳跃音/快字—口型响应速度与微颤：快速上跳/快走句是否及时张口、持续调制段是否有可见微颤
    try:
        high_jump_posture = analyze_high_jump_posture(
            t_grid, fps, gap_v, iaper_v, jawopen_v, A,
            audio_source=audio_src,
            duration_s=analyze_s,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("AV high jump posture analysis failed")
        high_jump_posture = high_jump_posture_unavailable(f"高跳跃音/快字口型响应分析异常：{type(e).__name__}: {e}")
    if high_jump_posture.get("available") and high_jump_posture.get("applicable"):
        metrics["high_jump_posture"] = high_jump_posture.get("metrics")
        _hjm = high_jump_posture.get("metrics") or {}
        metrics_cards.append({
            "label": "高跳跃音/快字—口型响应",
            "value": (
                f"高跳 {_hjm.get('jump_failed', 0)}/{_hjm.get('jump_assessable', 0)} 次失败 · "
                f"快字偏平 {_hjm.get('fast_run_failed', 0)}/{_hjm.get('fast_run_assessable', 0)} 段 · "
                f"微颤缺 {_hjm.get('micro_tremor_failed', 0)}/{_hjm.get('micro_tremor_assessable', 0)} 段 · "
                f"指数 {high_jump_posture['score']:.0f}/100"
            ),
            "hint": (
                "0.28 s 内上跳 ≥3.5 半音的高跳跃音、1.2 s 内 ≥4 次音高切换的快走句，检查口颌是否及时充分开口；"
                "4–8 Hz 持续调制段检查口颌可见微颤；闭口音/假声/15 fps 抽帧/滤镜会漏检，仅旁证不改分"
            ),
        })

    # v1.27 舞台动作—气息稳定性与高音表情：大幅动作却气息超稳、高难段不收敛、高音区眉眼缺协同
    try:
        stage_effort = analyze_stage_effort(
            rows, t_grid, fps, gap_v, iaper_v, jawopen_v, A,
            audio_source=audio_src,
            duration_s=analyze_s,
        )
    except Exception as e:  # noqa: BLE001
        log.exception("AV stage effort analysis failed")
        stage_effort = stage_effort_unavailable(f"舞台动作—气息稳定性与高音表情分析异常：{type(e).__name__}: {e}")
    if stage_effort.get("available") and stage_effort.get("applicable"):
        metrics["stage_effort"] = stage_effort.get("metrics")
        _stm = stage_effort.get("metrics") or {}
        _delta = _stm.get("high_motion_delta")
        _delta_txt = ("—" if _delta is None else f"{float(_delta) * 100:+.0f}")
        metrics_cards.append({
            "label": "动作—气息 / 高音表情",
            "value": (
                f"大幅动作×超稳 {_stm.get('suspicious_window_count', 0)}/{_stm.get('valid_window_count', 0)} 窗 · "
                f"高难段动作Δ {_delta_txt} · 高音眉眼参与 {_stm.get('high_effort_present_events', 0)}/{_stm.get('high_effort_events', 0)} 段 · "
                f"指数 {stage_effort['score']:.0f}/100"
            ),
            "hint": (
                "2.4 s 窗内头部平移/摆幅/倾角/尺度代理动作强度 ≥56 且气息稳定度 ≥72 记可疑；"
                "高难段（相对本曲高音）动作不降反增、高音区平脸/只皱眉/眼周一不协同才是表演式用力；"
                "头动看不到全身、表情看不到眼球微动，滤镜/舞者/耳返/压缩会干扰，仅旁证不改分"
            ),
        })

    # 9) 绘图（失败不影响主结果）
    plot_url = None
    try:
        plot_path = workdir / "av_sync.png"
        _make_av_plot(plot_path, t_grid, mouth_open, rms_z, gap_v, f1_g, midi_g, brow_v, eye_v,
                      vowel_stat, syll_r, syll_lag, mouth_energy, audio_src)
        plot_url = f"/api/jobs/{job_id}/av_sync.png"
    except Exception as e:  # noqa: BLE001
        log.warning("AV plot failed: %s", e)

    return {
        "available": True,
        "applicable": True,
        "verdict": verdict_key,
        "label": verdict_label,
        "tone": tone,
        "headline": headline,
        "summary": summary,
        "score": round(av_score, 1),
        "av_p_ai": round(av_p, 3),
        "confidence": conf,
        "quality": meta,
        "components": components,
        "expression_dynamics": expr_dyn,
        "prosody_expression": pros_expr,
        "affect_congruence": affect_cong,
        "oral_state": oral_state,
        "preparation": preparation,
        "technique_state": technique_state,
        "consonant_posture": consonant_posture,
        "breath_capacity": breath_capacity,
        "mic_posture": mic_posture,
        "high_jump_posture": high_jump_posture,
        "stage_effort": stage_effort,
        "metrics": metrics,
        "metrics_cards": metrics_cards,
        "frames": frames_out,
        "timeline": timeline,
        "breath": {"count": len(b_events), "per_min": round(b_per_min, 1), "events": b_events[:12],
                   "note": "气口事件由人声轨非浊音段（低周期性、高谱质心/谱平坦度、后接起唱）估计；Demucs 分离会弱化气声，仅作现场/真人旁证，不计分。"},
        "live_context": {
            "noise_floor_db": A["noise_floor_db"],
            "dynamic_range_db": round(float(np.percentile(A["db"], 90) - np.percentile(A["db"], 10)), 1),
            "head_motion_rel": round(float(head_motion_rel), 4),
            "camera_temporal": (visual or {}).get("temporal") or {},
            "note": "现场不稳定性（噪声底、动态范围、头部/镜头运动）与录音室级干净音轨的对比仅作描述，不单独计分。",
        },
        "explanations": {"for_ai": for_ai, "for_real": for_real, "caveats": caveats},
        "suggested_logit_delta": delta,
        "fusion": {
            "weight": AV_FUSION_WEIGHT, "max_logit": AV_FUSION_MAX_LOGIT,
            "applied": bool(abs(delta) > 0.02),
            "confidence_gate": AV_MIN_CONFIDENCE_FOR_FUSION,
            "note": "仅在声画依赖指数偏离 50 超过 6 且置信度 ≥45 时，以 logit 空间权重 0.35 调整综合分，并截断在 ±0.40 logit；证据混合或置信度不足时不调整。",
        },
        "plot_url": plot_url,
        "elapsed_seconds": round(time.time() - t0, 2),
    }


# --------------------------------------------------------------------------- #
# 图表
# --------------------------------------------------------------------------- #
def _make_av_plot(path: Path, t: np.ndarray, mouth, rms, gap, f1, midi, brow, eye,
                  vowel_stat, syll_r, syll_lag, mouth_energy, audio_src) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    bg, fg, grid = "#0b1020", "#e8f1ff", "#243049"
    cyan, amber, violet, rose = "#4cc9f0", "#ffb703", "#b388ff", "#ff6b6b"
    fig, axes = plt.subplots(3, 1, figsize=(11.5, 8.6), facecolor=bg)
    fig.suptitle("AUDIO-VISUAL CONSISTENCY · mouth / vowel / expression", color=fg, fontsize=13, fontweight="bold", x=0.02, ha="left")

    def style(ax, title: str):
        ax.set_facecolor(bg)
        ax.tick_params(colors="#9fb3d1", labelsize=8)
        ax.set_title(title, color=fg, fontsize=10, loc="left")
        for sp in ax.spines.values():
            sp.set_color(grid)
        ax.grid(True, color=grid, alpha=0.45, linewidth=0.6)

    # (1) syllable coupling
    ax = axes[0]
    style(ax, f"1) Mouth opening vs vocal energy  (syllable-band r={syll_r:.2f}, lag={syll_lag:+.0f} ms; source={audio_src})")
    m = _fill_nan(np.asarray(mouth, float))
    r = np.asarray(rms, float)
    ax.plot(t, _z(m), color=cyan, lw=1.2, label="mouth opening (z)")
    ax.plot(t, _z(_fill_nan(r)), color=amber, lw=1.1, alpha=0.9, label="vocal RMS (z)")
    if mouth_energy:
        ax.text(0.995, 0.94, f"zero-lag r={mouth_energy['zero']:.2f}  best r={mouth_energy['best']:.2f} @ {mouth_energy['lag_ms']:+d} ms",
                transform=ax.transAxes, ha="right", va="top", color="#cfe1ff", fontsize=8)
    ax.set_xlim(float(t[0]), float(t[-1]))
    ax.legend(loc="upper left", fontsize=7.5, facecolor=bg, edgecolor=grid, labelcolor="#cfe1ff", framealpha=0.8)

    # (2) vowel scatter
    ax = axes[1]
    rho = vowel_stat.get("rho")
    pv = vowel_stat.get("p")
    style(ax, f"2) Vowel openness: LPC F1 vs mouth gap  (Spearman rho={rho if rho is not None else '—'}, p={pv if pv is not None else '—'})")
    ok = np.isfinite(f1) & np.isfinite(gap)
    if ok.sum() > 5:
        sc = ax.scatter(f1[ok], gap[ok], c=t[ok], cmap="viridis", s=14, alpha=0.8, edgecolors="none")
        # 线性趋势线（仅视觉辅助）
        try:
            coef = np.polyfit(f1[ok], gap[ok], 1)
            xs = np.linspace(float(np.min(f1[ok])), float(np.max(f1[ok])), 50)
            ax.plot(xs, np.polyval(coef, xs), color=rose, lw=1.4, ls="--", label="linear trend")
            ax.legend(loc="upper left", fontsize=7.5, facecolor=bg, edgecolor=grid, labelcolor="#cfe1ff", framealpha=0.8)
        except Exception:
            pass
    ax.set_xlabel("F1 (Hz) of voiced frames", color="#9fb3d1", fontsize=8)
    ax.set_ylabel("mouth gap / inter-ocular", color="#9fb3d1", fontsize=8)

    # (3) pitch & expression
    ax = axes[2]
    style(ax, "3) F0 (MIDI) vs upper-face expression  (brow raise / eye aperture, z-scored)")
    mg = np.asarray(midi, float)
    ax.plot(t, _z(_fill_nan(mg)), color=rose, lw=1.2, label="F0 MIDI (z)")
    ax.plot(t, _z(_fill_nan(-np.asarray(eye, float))), color=violet, lw=1.0, alpha=0.85, label="eye closure (-eye, z)")
    ax.plot(t, _z(_fill_nan(np.asarray(brow, float))), color=cyan, lw=1.0, alpha=0.8, label="brow raise (z)")
    ax.set_xlim(float(t[0]), float(t[-1]))
    ax.set_xlabel("time (s)", color="#9fb3d1", fontsize=8)
    ax.legend(loc="upper left", fontsize=7.5, facecolor=bg, edgecolor=grid, labelcolor="#cfe1ff", framealpha=0.8, ncol=3)

    fig.tight_layout(rect=[0, 0, 1, 0.96])
    fig.savefig(path, dpi=140, facecolor=bg)
    plt.close(fig)


# --------------------------------------------------------------------------- #
# 维度卡片（供 scoring / 前端 / 报告）
# --------------------------------------------------------------------------- #
def build_av_dimension(av: dict[str, Any]) -> dict[str, Any]:
    applicable = bool(av.get("applicable"))
    score = av.get("score")
    if not applicable or score is None:
        level = "na"
    elif score >= 58:
        level = "ai"
    elif score <= 38:
        level = "real"
    else:
        level = "neutral"
    metrics = []
    for m in av.get("metrics_cards") or []:
        metrics.append({"label": m.get("label", ""), "value": m.get("value", "—"), "hint": m.get("hint", "")})
    comp_txt = "；".join(f"{c['name']} {c['score']:.0f}/100（权重 {int(c['weight'] * 100)}%）" for c in (av.get("components") or []))
    return {
        "id": "av_consistency",
        "name": "声画跨模态一致性",
        "icon": "visual",
        "applicable": applicable,
        "ai_score": float(score) if score is not None else None,
        "level": level,
        "headline": av.get("headline") or av.get("label") or "声画一致性",
        "summary": av.get("summary") or av.get("reason", ""),
        "metrics": metrics,
        "rationale": ("真实演唱/说话时，音节能量、元音开口度（F1）与基频会驱动口型开合、唇形圆展与眉眼动作在 0–200 ms 内耦合；"
                      "如果口型由节拍预判/表演驱动，表现为音节级同步弱、零延迟口型-音量脱节或反向、表情系统性先于声音、元音开口与口型不匹配。"
                      f"评分按证据强度加权：{comp_txt}。声画指数越高=越不一致；仅作辅助维度，置信度足够时对综合分做上限 ±0.40 logit 的保守调整。"),
        "caveats": "；".join((av.get("explanations") or {}).get("caveats", [])[:3]),
        "is_forensic": True,
    }