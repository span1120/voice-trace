"""视频画面 AI 生成检测模块（逐帧多模型取证）。

模型选型（2026-12 本机实测筛选）：
- Smaug AI Image Detector（Abacus.AI，2026-10，Apache-2.0，439M）：
  嵌入 Gemma-2 视觉编码器 + 线性判别头，官方在 OpenFake Reddit AUC 0.973、Core 0.991，
  覆盖 Sora 2 / Veo 3 等视频生成帧；本机 11 张图片实测对 AI 生成图 99.99%、清晰真实照片 <0.1%。
  主判别权重 0.80。
- CommunityForensics DeepfakeDet-ViT（OpenSight / CVPR 2025，MIT，ViT-S/16 384，87MB）：
  4803 种生成器、270 万样本训练；本机实测对真实照片误报极低，但跨生成器召回不稳定，
  作为独立复核，权重 0.20（在 logit 空间与 Smaug 加权融合，缺失时自动归一化）。

已评估但弃用：
- prithivMLmods/AI-vs-Deepfake-vs-Real-Siglip2：本机 11 张公开图片实测把 10 张真实照片
  判为 AI/深伪（仅 1 张真实图被判 Real），误报不可接受，已从评分与界面移除。
- Mesmer AI Image Detector（2026，CC BY-NC-SA 4.0）：公开基准优于 Smaug，但需
  PE-Core-G14-448（7.5GB）+ PE-Core-L14-336（1.3GB）双骨干，与音频模型同机超出 16GB 显存，
  且为非商用许可，本版不内置。

人脸区域复核：OpenCV Haar 检出人脸并裁剪（外扩 30%），用主判别模型对人脸区域复算 AI 概率，
作为「人脸区域是否同样呈现 AI 线索」的旁证，不把它当作专门的换脸（Deepfake）鉴定结论。

v1.14 美颜/磨皮干扰评估（`core/beauty.py`）：直播美颜会压平皮肤纹理，使 Smaug 对人脸区域
给出 90%+ 的非特异性高分。逐帧以肤色掩膜计算「皮肤梯度中位 / 人脸强边缘 p95」与「平坦
皮肤占比」，汇总为 0–100 美颜/磨皮疑似指数；≥60 且有效人脸帧 ≥3 时，不把「人脸区域复核
偏高」当作局部 AI 人脸线索（保留原始分供复核）。该指数只解释干扰，不参与画面 AI 概率。

时序取证（描述性，不计分）：相邻采样帧 Farneback 光流回 warp 残差、直方图相关/切镜、清晰度波动。
"""
from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageOps

from .audio_io import find_ffmpeg, run_cmd
from .beauty import (
    BEAUTY_FLAT_THR_FACTOR,
    BEAUTY_MIN_SKIN_PIXELS,
    BEAUTY_NORM_WIDTH,
    assess_beauty_features,
    beauty_frame_score,
    beauty_label,
    resolve_face_clue,
)
from .config import MODELS_DIR

log = logging.getLogger("voicetrace.vision")

VISION_KEYS = ["smaug", "community_forensics"]
VISION_FILES = {
    "smaug": "Smaug-AI-Image-Detector",
    "community_forensics": "CommunityForensics-DeepfakeDet-ViT",
}
VISION_MODEL_CARDS: dict[str, dict[str, Any]] = {
    "smaug": {
        "key": "smaug", "name": "Smaug AI Image Detector", "org": "Abacus.AI", "release": "2026-10",
        "params": "439M", "backbone": "嵌入 Gemma-2 视觉编码器（去音频塔）+ 线性判别头，bf16",
        "benchmark": "官方：OpenFake Reddit AUC 0.973 / OpenFake Core 0.991；官方默认阈值 4.286（≈98.6%）下真实照片误报 0.4–3.0%；Mesmer 2026 基准将其列为实测最佳开源检测器之一",
        "role": "AI 生成画面主判别器（权重 0.80，3 个 528×528 裁剪取 logit 均值）",
        "role_label": "AI 生成画面主判别器", "weight": 0.80, "license": "Apache-2.0",
        "note": "本机 11 张公开图实测：AI 生成图 99.99%，清晰真实照片 0.01–0.08%（另 1 张手机猫图 80% 疑似内容农场 AI 图）",
    },
    "community_forensics": {
        "key": "community_forensics", "name": "CommunityForensics DeepfakeDet-ViT",
        "org": "OpenSight / 密歇根大学（CVPR 2025）", "release": "2024-11（2026-07 重生成权重）",
        "params": "ViT-S/16 · 384px（约 87MB）", "backbone": "ViT-Small，4803 种生成器、270 万张训练样本",
        "benchmark": "CommunityForensics（CVPR 2025）；权重经 2026-07 配置修正（num_labels=1、6 头、FFN 1536）",
        "role": "独立复核（权重 0.20，logit 空间融合，缺失自动归一化）", "role_label": "独立复核",
        "weight": 0.20, "license": "MIT",
        "note": "单 logit（sigmoid 为 AI 生成概率）；本机实测真实照片误报极低，但跨生成器召回不稳定，故只作次要复核",
    },
}
GEN_WEIGHTS = {"smaug": 0.80, "community_forensics": 0.20}
MAX_FRAMES = 12
FACE_MARGIN = 0.30


# --------------------------------------------------------------------------- #
# 图像预处理与概率工具
# --------------------------------------------------------------------------- #
def _smaug_views(img: Image.Image, crops: int = 3) -> list[Image.Image]:
    """复现 Smaug 官方推理裁剪：短边 576、528 裁剪，长边首/中/尾三处。"""
    img = ImageOps.exif_transpose(img).convert("RGB")
    w, h = img.size
    if min(w, h) > 576:
        s = 576.0 / min(w, h)
        img = img.resize((round(w * s), round(h * s)), Image.LANCZOS)
    elif min(w, h) < 528:
        s = 528.0 / min(w, h)
        img = img.resize((math.ceil(w * s), math.ceil(h * s)), Image.BICUBIC)
    w, h = img.size
    cx, cy = (w - 528) // 2, (h - 528) // 2
    if crops == 1:
        return [img.crop((cx, cy, cx + 528, cy + 528))]
    if w >= h:
        return [img.crop((x, cy, x + 528, cy + 528)) for x in (0, cx, w - 528)]
    return [img.crop((cx, y, cx + 528, y + 528)) for y in (0, cy, h - 528)]


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-min(x, 60.0)))
    z = math.exp(max(x, -60.0))
    return z / (1.0 + z)


def _logit(p: float, eps: float = 1e-4) -> float:
    p = max(eps, min(1.0 - eps, float(p)))
    return math.log(p / (1.0 - p))


def _fuse_logits(pairs: list[tuple[float, float]]) -> float:
    """[(prob, weight)]；权重自动归一化，返回融合后的概率。"""
    tot = sum(w for _, w in pairs if w > 0)
    if tot <= 0:
        return 0.5
    z = sum(w / tot * _logit(p) for p, w in pairs if w > 0)
    return _sigmoid(z)


# --------------------------------------------------------------------------- #
# 模型管理
# --------------------------------------------------------------------------- #
class VisionManager:
    def __init__(self, models_dir: Path | None = None):
        self.dir = Path(models_dir or MODELS_DIR)
        self._lock = threading.RLock()
        self._loaded: set[str] = set()
        self._errors: dict[str, str] = {}
        self._device = "cpu"
        self._torch = None
        self._smaug = None
        self._cf_proc = None
        self._cf_model = None
        self._cv = None
        self._cascade = None

    # -------- status / warmup -------- #
    def device(self) -> str:
        return self._device

    def status(self) -> dict[str, Any]:
        return {
            "loaded": sorted(self._loaded),
            "errors": dict(self._errors),
            "device": self._device,
            "available": bool(self._loaded),
            "models": {k: {"path": str(self.dir / VISION_FILES[k]),
                           "exists": (self.dir / VISION_FILES[k] / "config.json").exists()} for k in VISION_KEYS},
        }

    def warmup(self) -> None:
        for key in VISION_KEYS:
            try:
                self.load_model(key)
            except Exception as e:  # noqa: BLE001
                log.warning("vision model %s load failed: %s", key, e)

    def load_model(self, key: str) -> bool:
        with self._lock:
            if key in self._loaded:
                return True
            if key in self._errors and self._errors[key].startswith("SKIP"):
                return False
            try:
                self._ensure_torch()
                loader = self._load_smaug if key == "smaug" else (self._load_cf if key == "community_forensics" else None)
                if loader is None:
                    raise ValueError(f"unknown vision model {key}")
                try:
                    loader()
                except Exception as first_err:  # noqa: BLE001
                    # MPS/CUDA 算子不兼容、统一内存不足等情况：视觉模型整套回退 CPU 重试一次
                    if self._device == "cpu" or isinstance(first_err, FileNotFoundError):
                        raise
                    log.warning("vision model %s failed on %s (%s), retrying on CPU",
                                key, self._device, first_err)
                    self._device = "cpu"
                    self._smaug = None
                    self._cf_proc = None
                    self._cf_model = None
                    try:
                        from . import device as device_utils  # noqa: PLC0415

                        device_utils.empty_cache("auto", self._torch)
                    except Exception:  # noqa: BLE001
                        pass
                    loader()
                self._loaded.add(key)
                self._errors.pop(key, None)
                log.info("vision model %s loaded on %s", key, self._device)
                return True
            except Exception as e:  # noqa: BLE001
                msg = f"{type(e).__name__}: {e}"
                self._errors[key] = msg
                log.warning("vision model %s unavailable: %s", key, msg)
                return False

    def _ensure_torch(self):
        if self._torch is None:
            import torch
            from . import device as device_utils  # noqa: PLC0415

            self._torch = torch
            pref = os.environ.get("VOICETRACE_DEVICE", "auto")
            try:
                self._device = device_utils.resolve_device(pref, torch, strict=False)
            except Exception:  # noqa: BLE001
                self._device = "cpu"
        return self._torch

    def _model_dir(self, key: str) -> Path:
        p = self.dir / VISION_FILES[key]
        if not (p / "config.json").exists():
            raise FileNotFoundError(f"缺少模型目录或 config.json：{p}")
        return p

    def _load_smaug(self):
        path = self._model_dir("smaug")
        if not (path / "model.safetensors").exists():
            raise FileNotFoundError("缺少 Smaug 权重 model.safetensors")
        from sentence_transformers import SentenceTransformer
        torch = self._torch
        kwargs: dict[str, Any] = {}
        if self._device == "cuda":
            kwargs["model_kwargs"] = {"torch_dtype": torch.bfloat16}
        elif self._device == "mps":
            # MPS 上 Gemma-2 视觉编码器用 float16，避免 bfloat16 个别算子不支持导致失败
            kwargs["model_kwargs"] = {"torch_dtype": torch.float16}
        st = SentenceTransformer(str(path), device=self._device,
                                 config_kwargs={"audio_config": None}, **kwargs)
        try:
            ip = st[0].processor.image_processor
            ip.max_soft_tokens = getattr(ip, "image_seq_length", 140)
            ip.image_seq_length = 140
        except Exception as e:  # noqa: BLE001
            log.warning("smaug processor budget adjust failed: %s", e)
        st.eval()
        self._smaug = st

    def _load_cf(self):
        path = self._model_dir("community_forensics")
        from transformers import ViTForImageClassification, ViTImageProcessor
        self._cf_proc = ViTImageProcessor.from_pretrained(str(path), local_files_only=True)
        model = ViTForImageClassification.from_pretrained(str(path), local_files_only=True)
        model.to(self._device).eval()
        self._cf_model = model

    # -------- inference -------- #
    def _smaug_probs(self, images: list[Image.Image]) -> list[float]:
        torch = self._torch
        n = len(images)
        with torch.inference_mode():
            flat = [{"image": v} for img in images for v in _smaug_views(img, 3)]
            emb = self._smaug.encode(flat, batch_size=16, convert_to_tensor=True, show_progress_bar=False)
            vals = emb.detach().float().reshape(n, 3).cpu().numpy()
            probs = torch.sigmoid(torch.from_numpy(vals).mean(dim=1)).numpy()
        return [round(float(x), 5) for x in probs]

    def _cf_probs(self, images: list[Image.Image]) -> list[float]:
        torch = self._torch
        out: list[float] = []
        # 分小批，避免高分辨率帧一次性占满显存
        for i in range(0, len(images), 6):
            batch = images[i:i + 6]
            with torch.inference_mode():
                inputs = self._cf_proc(images=batch, return_tensors="pt")
                inputs = {k: v.to(self._device) for k, v in inputs.items()}
                logits = self._cf_model(**inputs).logits.float()
                if logits.shape[-1] == 1:
                    probs = torch.sigmoid(logits.reshape(-1)).cpu().numpy()
                else:
                    probs = torch.softmax(logits, dim=-1)[:, -1].cpu().numpy()
            out.extend(round(float(x), 5) for x in probs)
        return out

    def score_frames(self, frames: list[Image.Image], use_faces: bool = True) -> dict[str, Any]:
        """对 PIL 帧列表逐帧打分；返回各模型逐帧概率、人脸框与人脸区域 AI 概率。"""
        self._ensure_torch()
        n = len(frames)
        out: dict[str, Any] = {
            "smaug": {"available": False, "p": [None] * n},
            "community_forensics": {"available": False, "p": [None] * n},
            "faces": {"available": False, "boxes": [None] * n, "box_norm": [None] * n,
                      "face_ai": [None] * n, "count": 0},
        }
        if not self._loaded:
            out["error"] = "视觉模型均未加载：" + json.dumps(self._errors, ensure_ascii=False)
            return out
        rgb_frames = [ImageOps.exif_transpose(f).convert("RGB") for f in frames]

        if "smaug" in self._loaded:
            try:
                out["smaug"] = {"available": True, "p": self._smaug_probs(rgb_frames)}
            except Exception as e:  # noqa: BLE001
                log.exception("smaug scoring failed")
                out["smaug"] = {"available": False, "p": [None] * n, "error": f"{type(e).__name__}: {e}"}

        if "community_forensics" in self._loaded:
            try:
                out["community_forensics"] = {"available": True, "p": self._cf_probs(rgb_frames)}
            except Exception as e:  # noqa: BLE001
                log.exception("community_forensics scoring failed")
                out["community_forensics"] = {"available": False, "p": [None] * n, "error": f"{type(e).__name__}: {e}"}

        # 人脸检测 + 人脸区域 AI 复算（主模型可用时）
        if use_faces:
            try:
                boxes, norm_boxes = self._detect_faces(rgb_frames)
                crops: list[Image.Image] = []
                crop_idx: list[int] = []
                for i, box in enumerate(boxes):
                    if box is None:
                        continue
                    x, y, w, h = box
                    x0 = max(0, int(x - FACE_MARGIN * w))
                    y0 = max(0, int(y - FACE_MARGIN * h))
                    x1 = min(rgb_frames[i].width, int(x + w * (1 + FACE_MARGIN)))
                    y1 = min(rgb_frames[i].height, int(y + h * (1 + FACE_MARGIN)))
                    if x1 - x0 < 32 or y1 - y0 < 32:
                        continue
                    crops.append(rgb_frames[i].crop((x0, y0, x1, y1)))
                    crop_idx.append(i)
                face_ai: list[float | None] = [None] * n
                if crops:
                    if out["smaug"]["available"]:
                        probs = self._smaug_probs(crops)
                    elif out["community_forensics"]["available"]:
                        probs = self._cf_probs(crops)
                    else:
                        probs = []
                    for i, p in zip(crop_idx, probs):
                        face_ai[i] = p
                out["faces"] = {
                    "available": True,
                    "boxes": boxes,
                    "box_norm": norm_boxes,
                    "face_ai": face_ai,
                    "count": int(sum(1 for b in boxes if b is not None)),
                }
            except Exception as e:  # noqa: BLE001
                log.warning("face branch skipped: %s", e)
                out["faces"]["error"] = f"{type(e).__name__}: {e}"
        return out

    def _ensure_cascade(self):
        import cv2
        if self._cascade is None:
            xml = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
            cascade_path = str(xml)
            # OpenCV 的 FileStorage 在 Windows 上打不开含中文的路径（便携版目录即如此），
            # 文件存在时先复制到 ASCII 临时目录再加载，避免人脸区域复核被静默跳过。
            if xml.exists() and not str(xml).isascii():
                dst = Path(tempfile.gettempdir()) / "voicetrace_haarcascade_frontalface_default.xml"
                try:
                    if (not dst.exists()) or dst.stat().st_size != xml.stat().st_size:
                        dst.write_bytes(xml.read_bytes())
                    if dst.exists() and str(dst).isascii():
                        cascade_path = str(dst)
                except Exception as e:  # noqa: BLE001
                    log.info("haar cascade temp copy failed: %s", e)
            self._cascade = cv2.CascadeClassifier(cascade_path)
            if self._cascade.empty():
                raise RuntimeError("Haar 级联文件无法载入")
        return self._cascade

    def detect_faces_strict(self, frames: list[Image.Image]) -> tuple[list[list[int] | None], list[list[float] | None]]:
        """人脸检测；检测器不可用时抛出异常（与“正常检测但无人脸”区分开）。"""
        import cv2
        cascade = self._ensure_cascade()
        boxes: list[list[int] | None] = []
        norm: list[list[float] | None] = []
        for img in frames:
            arr = np.asarray(img)
            gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
            scale = 1.0
            if max(gray.shape[:2]) > 960:
                scale = 960.0 / max(gray.shape[:2])
                gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
            det = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(40, 40))
            if det is None or len(det) == 0:
                boxes.append(None); norm.append(None); continue
            det = sorted(det, key=lambda r: r[2] * r[3], reverse=True)
            x, y, w, h = [int(v / scale) for v in det[0]]
            boxes.append([x, y, w, h])
            norm.append([round(x / img.width, 4), round(y / img.height, 4),
                         round(w / img.width, 4), round(h / img.height, 4)])
        return boxes, norm

    def _detect_faces(self, frames: list[Image.Image]) -> tuple[list[list[int] | None], list[list[float] | None]]:
        try:
            return self.detect_faces_strict(frames)
        except Exception as e:  # noqa: BLE001
            log.info("face detector unavailable: %s", e)
            return [None] * len(frames), [None] * len(frames)


VISION_MANAGER = VisionManager()


# --------------------------------------------------------------------------- #
# 视频抽帧、时序取证、联系表
# --------------------------------------------------------------------------- #
def extract_sampled_frames(video_path: str | Path, workdir: str | Path, duration: float | None = None,
                           max_frames: int = MAX_FRAMES) -> tuple[list[Image.Image], list[float], float]:
    """用 FFmpeg 在整段视频上均匀抽最多 max_frames 帧；返回 (frames, times, fps_used)。"""
    ff = find_ffmpeg()
    workdir = Path(workdir)
    frame_dir = workdir / "frames"
    frame_dir.mkdir(parents=True, exist_ok=True)
    for old in frame_dir.glob("frame_*.jpg"):
        try:
            old.unlink()
        except Exception:
            pass
    dur = float(duration or 0.0)
    if dur <= 0.1:
        raise RuntimeError("视频时长过短，无法抽帧")
    fps = max_frames / dur
    cmd = [ff, "-v", "error", "-nostdin", "-y", "-i", str(video_path), "-an", "-sn", "-dn",
           "-vf", f"fps={fps:.6f}", "-frames:v", str(max_frames), "-q:v", "2",
           str(frame_dir / "frame_%03d.jpg")]
    proc = run_cmd(cmd, timeout=300)
    files = sorted(frame_dir.glob("frame_*.jpg"))
    if not files:
        err = (proc.stderr or b"").decode("utf-8", "replace")[-300:]
        raise RuntimeError(f"FFmpeg 抽帧失败：{err}")
    frames: list[Image.Image] = []
    times: list[float] = []
    for i, f in enumerate(files[:max_frames]):
        try:
            img = Image.open(f).convert("RGB")
            img.load()
        except Exception:
            continue
        frames.append(img)
        times.append(round(min(dur - 0.01, (i + 0.5) / fps), 2) if dur > 0.2 else 0.0)
    if not frames:
        raise RuntimeError("抽出的视频帧无法解码")
    return frames, times, fps


def temporal_forensics(frames: list[Image.Image]) -> dict[str, Any]:
    """描述性时序取证：场景切换、光流 warp 残差、清晰度波动。不计入主分。"""
    n = len(frames)
    base: dict[str, Any] = {"available": False, "pairs": 0, "cuts": 0, "note": "需要至少 2 帧"}
    if n < 2:
        return base
    try:
        import cv2
    except Exception:
        return {**base, "note": "OpenCV 不可用，跳过时序取证"}
    try:
        grays, hists, sharp = [], [], []
        for img in frames:
            arr = np.asarray(img)
            h, w = arr.shape[:2]
            s = 480.0 / max(1, w)
            small = cv2.resize(arr, (480, max(2, int(round(h * s)))), interpolation=cv2.INTER_AREA) if w > 480 else arr
            gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
            grays.append(gray)
            hist = cv2.calcHist([gray], [0], None, [32], [0, 256]).reshape(-1)
            hist = hist / (np.sum(hist) + 1e-9)
            hists.append(hist)
            sharp.append(float(cv2.Laplacian(gray, cv2.CV_64F).var()))
        warp_maes, flow_mags, hist_corrs = [], [], []
        cuts = 0
        for i in range(n - 1):
            a, b = grays[i], grays[i + 1]
            if a.shape != b.shape:
                b = cv2.resize(b, (a.shape[1], a.shape[0]))
            hc = float(np.sum(np.sqrt(hists[i] * hists[i + 1])))
            hist_corrs.append(hc)
            if hc < 0.55:
                cuts += 1
                continue
            flow = cv2.calcOpticalFlowFarneback(a, b, None, 0.5, 4, 21, 3, 7, 1.5, 0)
            mag = np.sqrt(flow[..., 0] ** 2 + flow[..., 1] ** 2)
            flow_mags.append(float(np.median(mag)))
            h, w = a.shape
            gx, gy = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
            map_x = gx - flow[..., 0]
            map_y = gy - flow[..., 1]
            warped = cv2.remap(b.astype(np.float32), map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            m = 12
            diff = np.abs(warped[m:h - m, m:w - m] - a[m:h - m, m:w - m].astype(np.float32))
            warp_maes.append(float(np.mean(diff) / 255.0))
        sharp_arr = np.array(sharp, dtype=np.float64)
        sharp_cv = float(np.std(sharp_arr) / (np.mean(sharp_arr) + 1e-9)) if len(sharp_arr) else 0.0
        return {
            "available": True,
            "pairs": n - 1,
            "cuts": cuts,
            "flow_pairs": len(flow_mags),
            "flow_px_median": round(float(np.median(flow_mags)), 3) if flow_mags else None,
            "warp_mae_median": round(float(np.median(warp_maes)), 4) if warp_maes else None,
            "hist_corr_min": round(float(np.min(hist_corrs)), 3) if hist_corrs else None,
            "sharpness_cv": round(sharp_cv, 3),
            "note": "采样帧间隔较大，光流 warp 残差只描述跨帧外观一致性；正常剪辑/场景切换会抬高数值，不计入主分。",
        }
    except Exception as e:  # noqa: BLE001
        log.warning("temporal forensics failed: %s", e)
        return {**base, "note": f"时序取证失败：{type(e).__name__}: {e}"}


def _extract_beauty_features(frames: list[Image.Image], boxes: list[list[int] | None]) -> list[dict[str, Any] | None]:
    """逐帧提取人脸肤色区域的美颜/磨皮像素特征（仅解释人脸复核干扰，不参与画面 AI 概率）。"""
    n = len(frames)
    out: list[dict[str, Any] | None] = [None] * n
    try:
        import cv2
    except Exception:  # noqa: BLE001
        log.info("beauty filter probe skipped: OpenCV unavailable")
        return out
    for i, (img, box) in enumerate(zip(frames, boxes)):
        if box is None:
            continue
        try:
            arr = np.asarray(img.convert("RGB") if hasattr(img, "convert") else img)
            if arr.ndim != 3 or arr.shape[2] < 3:
                continue
            H, W = arr.shape[:2]
            x, y, w, h = [int(v) for v in box]
            x = max(0, x); y = max(0, y)
            w = min(w, W - x); h = min(h, H - y)
            if w < 48 or h < 48:
                continue
            # 轻微内缩，避开 Haar 框里的发际与背景；统一缩放到 256 px 宽，消除人脸大小差异
            fx0 = x + int(0.03 * w); fy0 = y + int(0.03 * h)
            fx1 = x + int(0.97 * w); fy1 = y + int(0.97 * h)
            crop = np.ascontiguousarray(arr[fy0:fy1, fx0:fx1, :3])
            if crop.shape[0] < 24 or crop.shape[1] < 24:
                continue
            s = BEAUTY_NORM_WIDTH / float(crop.shape[1])
            if abs(s - 1.0) > 0.05:
                new_h = max(24, int(round(crop.shape[0] * s)))
                crop = cv2.resize(crop, (BEAUTY_NORM_WIDTH, new_h),
                                  interpolation=cv2.INTER_AREA if s < 1.0 else cv2.INTER_CUBIC)
            gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY).astype(np.float32)
            ycrcb = cv2.cvtColor(crop, cv2.COLOR_RGB2YCrCb)
            Y, Cr, Cb = ycrcb[..., 0], ycrcb[..., 1], ycrcb[..., 2]
            ch, cw = gray.shape
            yy, xx = np.mgrid[0:ch, 0:cw]
            region = (xx > 0.15 * cw) & (xx < 0.85 * cw) & (yy > 0.12 * ch) & (yy < 0.92 * ch)
            mask = ((Y > 55) & (Cr > 133) & (Cr < 180) & (Cb > 80) & (Cb < 135)
                    & region & (gray > 40)).astype(np.uint8)
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
            mask = cv2.erode(mask, np.ones((3, 3), np.uint8), iterations=1)
            n_skin = int(mask.sum())
            if n_skin < BEAUTY_MIN_SKIN_PIXELS:
                continue
            m = mask.astype(bool)
            gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
            gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
            gm = np.sqrt(gx * gx + gy * gy) / 4.0
            skin_g = gm[m]
            g_med = float(np.median(skin_g))
            face_p95 = float(np.percentile(gm, 95))
            if not np.isfinite(g_med) or not np.isfinite(face_p95) or face_p95 <= 0.5:
                continue
            flat_thr = max(1.2, BEAUTY_FLAT_THR_FACTOR * face_p95)
            flat_frac = float(np.mean(skin_g < flat_thr))
            grad_ratio = g_med / max(1.0, face_p95)
            out[i] = {
                "grad_ratio": round(grad_ratio, 4),
                "flat_frac": round(flat_frac, 4),
                "skin_grad_med": round(g_med, 3),
                "face_edge_p95": round(face_p95, 2),
                "skin_lum_mean": round(float(np.mean(gray[m])), 1),
                "skin_px_ratio": round(n_skin / float(ch * cw), 4),
                "face_width_px": float(w),
            }
        except Exception as e:  # noqa: BLE001
            log.debug("beauty feature frame %d skipped: %s", i, e)
            continue
    return out


def _make_contact_sheet(frames: list[Image.Image], frame_rows: list[dict[str, Any]], out_path: str | Path,
                        title: str = "VISUAL FORENSICS · sampled frames") -> str:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    n = len(frames)
    cols = 4 if n > 4 else max(1, n)
    rows = int(math.ceil(n / cols))
    fig, axes = plt.subplots(rows, cols, figsize=(13.2, 3.15 * rows + 0.55), dpi=115)
    axes = np.atleast_1d(axes).reshape(-1)
    fig.patch.set_facecolor("#0a0f16")
    for i, ax in enumerate(axes):
        ax.set_facecolor("#0d141d")
        ax.set_xticks([]); ax.set_yticks([])
        for sp in ax.spines.values():
            sp.set_edgecolor("#253343"); sp.set_linewidth(0.8)
        if i >= n:
            ax.axis("off"); continue
        ax.imshow(frames[i])
        meta = frame_rows[i]
        p = float(meta.get("p_ai") or 0.0)
        col = "#ff6b6b" if p >= 50 else "#38d6c4"
        tag = "AI" if p >= 50 else "REAL"
        ttl = f"#{i + 1:02d}  {meta.get('time', 0):.2f}s  P(AI) {p:.1f}%  [{tag}]"
        if meta.get("face_ai") is not None:
            ttl += f"  face {meta['face_ai']:.0f}%"
        ax.set_title(ttl, fontsize=7.8, color=col, pad=4, fontweight="bold")
        bbox = meta.get("face_box")
        if bbox:
            x, y, w, h = bbox
            ax.add_patch(Rectangle((x, y), w, h, fill=False, edgecolor="#f5b85c", linewidth=1.2))
    fig.suptitle(title, color="#dce7f3", fontsize=11, fontweight="bold", x=0.012, ha="left", y=0.995)
    fig.tight_layout(rect=(0, 0, 1, 0.965))
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, facecolor="#0a0f16")
    plt.close(fig)
    return str(out_path)


def _unavailable_visual(reason: str, elapsed: float, info: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "available": False, "applicable": False, "verdict": "unavailable", "label": "画面检测不可用",
        "p_ai": None, "p_ai_generated": None, "p_face_ai": None, "face_ai_available": False,
        "headline": "视频画面 AI 检测未执行", "summary": reason, "reason": reason, "branch": "",
        "confidence": {"score": 0, "label": "无"},
        "models": [], "model_cards": [VISION_MODEL_CARDS[k] for k in VISION_KEYS],
        "frames": [], "timeline": [], "metrics": {}, "metrics_cards": [], "components": [],
        "explanations": {"for_ai": [], "against_ai": [], "caveats": []},
        "temporal": {"available": False},
        "faces": {"available": False, "frames_with_face": 0, "ratio": 0.0, "face_ai_mean": None, "face_ai_max": None},
        "beauty_filter": assess_beauty_features([]),
        "face_ai_review_confounded": False,
        "metadata_hints": [], "contact_url": None, "video": {}, "elapsed_seconds": round(elapsed, 2),
    }


def visual_unavailable(reason: str, elapsed: float = 0.0, info: dict[str, Any] | None = None) -> dict[str, Any]:
    """供流水线在异常时构造结构完整的不可用结果。"""
    return _unavailable_visual(reason, elapsed, info)


def visual_no_face(reason: str, elapsed: float, info: dict[str, Any] | None = None,
                   probed: int = 0, method: str = "") -> dict[str, Any]:
    """视频抽帧预检没有任何可见人脸时，跳过画面检测的专用结果。"""
    out = _unavailable_visual(reason, elapsed, info)
    out.update({
        "verdict": "no_face",
        "label": "不适用：未检测到可见人脸",
        "headline": "未检测到可见人脸，已跳过视频画面检测",
        "summary": reason,
        "skipped": True,
        "skip_reason": "no_face",
        "faces": {
            "available": True, "frames_with_face": 0, "ratio": 0.0,
            "face_ai_mean": None, "face_ai_max": None,
            "method": "MediaPipe FaceLandmarker 人脸预检（未检出）" if method == "mediapipe"
                      else "OpenCV Haar 人脸预检（未检出）",
        },
        "face_probe": {"probed_frames": int(probed), "frames_with_face": 0, "method": method},
    })
    return out


def _probe_face_presence(frames: list[Image.Image], times: list[float],
                         mgr: VisionManager) -> dict[str, Any]:
    """在运行昂贵的画面 AI 模型之前先做一次人脸存在性预检。

    优先用 MediaPipe FaceLandmarker（对侧脸/舞台光更稳），失败时回退 OpenCV Haar。
    返回 available=False 表示检测器不可用——此时不跳过画面检测，按原流程继续。
    """
    n = len(frames)
    try:
        from .av_sync import _ENGINE_LOCK, _get_face_engine
        engine = _get_face_engine()
        if engine is not None:
            count = 0
            with _ENGINE_LOCK:
                engine.new_session()
                for i, img in enumerate(frames):
                    rgb = np.ascontiguousarray(np.asarray(img.convert("RGB"), dtype=np.uint8))
                    ts_ms = int(round(float(times[i] if i < len(times) else 0.0) * 1000.0))
                    res = engine.detect(rgb, ts_ms)
                    if getattr(res, "face_landmarks", None):
                        count += 1
            return {"available": True, "face_found": count > 0, "frames_with_face": count,
                    "probed": n, "method": "mediapipe"}
    except Exception as e:  # noqa: BLE001
        log.info("mediapipe face probe unavailable, fallback to haar: %s", e)
    try:
        boxes, _norm = mgr.detect_faces_strict(frames)
        count = int(sum(1 for b in boxes if b is not None))
        return {"available": True, "face_found": count > 0, "frames_with_face": count,
                "probed": n, "method": "haar"}
    except Exception as e:  # noqa: BLE001
        log.info("haar face probe unavailable: %s", e)
        return {"available": False, "face_found": None, "frames_with_face": 0,
                "probed": n, "method": "unavailable"}


def analyze_video_visual(
    video_path: str | Path,
    workdir: str | Path,
    job_id: str,
    info: dict[str, Any] | None = None,
    manager: VisionManager | None = None,
    max_frames: int = MAX_FRAMES,
) -> dict[str, Any]:
    """视频画面取证总入口：抽帧 → 多模型逐帧 → 人脸区域复核 → 时序 → 聚合解释 + 联系表。"""
    t0 = time.time()
    mgr = manager or VISION_MANAGER
    info = info or {}
    workdir = Path(workdir)
    if not info.get("is_video") and not info.get("has_video"):
        return _unavailable_visual("音频文件没有视频轨道，画面检测不适用。", time.time() - t0, info)
    try:
        frames, times, _fps_used = extract_sampled_frames(video_path, workdir, info.get("duration"), max_frames=max_frames)
    except Exception as e:  # noqa: BLE001
        log.exception("extract frames failed")
        return _unavailable_visual(f"视频抽帧失败：{type(e).__name__}: {e}", time.time() - t0, info)
    n = len(frames)
    # 先做人脸预检：整段抽样帧都没有可见人脸时，按规则跳过画面检测，也不加载图像模型
    probe = _probe_face_presence(frames, times, mgr)
    if probe.get("available") and not probe.get("face_found"):
        reason = (
            f"均匀抽取的 {n} 帧中均未检测到可见人脸，按规则跳过视频画面检测；"
            "本片段只做声音检测，不输出画面 AI 概率，也不会因“画面无脸”加减分。"
        )
        return visual_no_face(reason, time.time() - t0, info, probed=n, method=str(probe.get("method") or ""))
    if not mgr.status().get("available"):
        mgr.warmup()
    if not mgr.status().get("available"):
        errs = mgr.status().get("errors", {})
        return _unavailable_visual("视觉模型尚未就绪（" + ("; ".join(f"{k}: {v}" for k, v in errs.items()) or "权重未加载") + "）。",
                                   time.time() - t0, info)
    try:
        raw = mgr.score_frames(frames, use_faces=True)
    except Exception as e:  # noqa: BLE001
        log.exception("vision scoring failed")
        return _unavailable_visual(f"视觉模型推理失败：{type(e).__name__}: {e}", time.time() - t0, info)

    sm = raw.get("smaug", {})
    cf = raw.get("community_forensics", {})
    fc = raw.get("faces", {})
    sm_ok = bool(sm.get("available"))
    cf_ok = bool(cf.get("available"))
    if not (sm_ok or cf_ok):
        return _unavailable_visual("所有视觉模型推理均失败：" + json.dumps({k: raw.get(k, {}).get("error") for k in ("smaug", "community_forensics")}, ensure_ascii=False)[:300],
                                   time.time() - t0, info)

    boxes_all = fc.get("boxes", [None] * n) if fc.get("available") else [None] * n
    beauty_features = _extract_beauty_features(frames, boxes_all) if fc.get("available") else [None] * n

    frames_out: list[dict[str, Any]] = []
    for i in range(n):
        p_sm = sm["p"][i] if sm_ok else None
        p_cf = cf["p"][i] if cf_ok else None
        p_face = fc.get("face_ai", [None] * n)[i] if fc.get("available") else None
        gen_pairs = []
        if p_sm is not None:
            gen_pairs.append((p_sm, GEN_WEIGHTS["smaug"]))
        if p_cf is not None:
            gen_pairs.append((p_cf, GEN_WEIGHTS["community_forensics"]))
        p_gen = _fuse_logits(gen_pairs) if gen_pairs else 0.5
        has_face = bool(boxes_all[i] is not None)
        bf = beauty_features[i] if i < len(beauty_features) else None
        b_score = beauty_frame_score(bf["grad_ratio"], bf["flat_frac"]) if bf else None
        frames_out.append({
            "index": i + 1,
            "time": round(float(times[i]), 2),
            "p_ai": round(p_gen * 100.0, 2),
            "p_ai_generated": round(p_gen * 100.0, 2),
            "p_face_ai": None if p_face is None else round(p_face * 100.0, 2),
            "smaug": None if p_sm is None else round(p_sm * 100.0, 2),
            "community_forensics": None if p_cf is None else round(p_cf * 100.0, 2),
            "beauty_score": None if b_score is None else round(b_score, 2),
            "beauty_grad_ratio": None if bf is None else bf.get("grad_ratio"),
            "beauty_flat_frac": None if bf is None else bf.get("flat_frac"),
            "has_face": has_face,
            "face_box": boxes_all[i],
            "flag": "suspicious" if p_gen >= 0.5 else "low",
        })

    def agg_logit(key: str) -> float | None:
        vals = [f[key] for f in frames_out if f[key] is not None]
        if not vals:
            return None
        z = float(np.mean([_logit(v / 100.0) for v in vals]))
        return _sigmoid(z) * 100.0

    p_sm_v = agg_logit("smaug")
    p_cf_v = agg_logit("community_forensics")
    p_face_v = agg_logit("p_face_ai")
    p_ai_v = agg_logit("p_ai")
    p_ai_v = float(p_ai_v if p_ai_v is not None else 50.0)
    frame_vals = [f["p_ai"] for f in frames_out]
    n_above = sum(1 for v in frame_vals if v >= 50.0)
    face_frames = int(fc.get("count", 0)) if fc.get("available") else 0
    face_vals = [f["p_face_ai"] for f in frames_out if f["p_face_ai"] is not None]
    beauty = assess_beauty_features(beauty_features)
    beauty_suspected = bool(beauty.get("available") and beauty.get("suspected"))
    face_clue = resolve_face_clue(p_ai_v, p_face_v, beauty_suspected)
    verdict, label = face_clue["verdict"], face_clue["label"]
    face_high = bool(face_clue["face_high"])
    face_review_confounded = bool(face_clue["face_review_confounded"])

    # 分支描述
    if p_ai_v >= 50.0:
        if face_review_confounded:
            branch = (f"全画面呈现 AI 生成线索；人脸区域复核偏高（{p_face_v:.1f}%），但检测到明显美颜/磨皮特征"
                      f"（疑似指数 {beauty.get('score')}/100），人脸复核不作为独立佐证")
        elif face_vals and p_face_v is not None and p_face_v >= 50.0:
            branch = "全画面与人脸区域均呈现 AI 生成线索"
        elif face_vals and p_face_v is not None and p_face_v < 35.0:
            branch = "全画面呈现 AI 生成线索，但人脸区域未呈现（可能人脸为真实素材、经 AI 背景/风格化合成，或人脸裁剪分辨率不足）"
        elif not face_vals:
            branch = "全画面呈现 AI 生成线索（未检出可用于复核的人脸）"
        else:
            branch = "全画面呈现 AI 生成线索，人脸区域结果居中"
    else:
        if face_review_confounded:
            branch = (f"全画面未达 AI 阈值；人脸区域复核偏高（{p_face_v:.1f}%），但检测到明显美颜/磨皮特征"
                      f"（疑似指数 {beauty.get('score')}/100），更可能来自滤镜平滑而非 AI 人脸，不单独作为局部人脸线索")
        elif face_vals and p_face_v is not None and p_face_v >= 50.0:
            branch = "全画面未达 AI 阈值，但人脸区域呈现较强 AI 线索（可能存在局部人脸合成/替换，建议放大复核并排除美颜/小脸放大伪影）"
        elif face_vals and p_face_v is not None and p_face_v < 50.0:
            branch = "全画面与人脸区域均未呈现明显 AI 线索"
        else:
            branch = "全画面未呈现明显 AI 线索（未检出可用于复核的人脸）"

    # 模型一致度：Smaug、CF 与最终判决方向是否一致；人脸分支只统计有脸帧，受美颜干扰时不计入一致度
    side_ai = p_ai_v >= 50.0
    agree_flags: list[bool] = []
    if p_sm_v is not None:
        agree_flags.append((p_sm_v >= 50.0) == side_ai)
    if p_cf_v is not None:
        agree_flags.append((p_cf_v >= 50.0) == side_ai)
    if face_vals and p_face_v is not None and not face_review_confounded:
        agree_flags.append((p_face_v >= 50.0) == side_ai)
    model_agree = float(np.mean(agree_flags)) if agree_flags else 0.5
    frame_agree = max(n_above, n - n_above) / max(1, n)
    n_models = int(sm_ok) + int(cf_ok)
    conf = 18.0 + 36.0 * model_agree + 22.0 * frame_agree + 14.0 * min(1.0, n / 8.0) + 8.0 * min(1.0, n_models / 2.0)
    if 35.0 <= p_ai_v < 65.0:
        conf -= 8.0
    if n_models < 2:
        conf -= 10.0
    conf = float(max(18.0, min(95.0, conf)))
    conf_label = "高" if conf >= 78 else ("中" if conf >= 58 else "低")

    # 模型明细
    model_entries = []
    for key in VISION_KEYS:
        card = VISION_MODEL_CARDS[key]
        ok = bool(raw.get(key, {}).get("available"))
        val = p_sm_v if key == "smaug" else p_cf_v
        model_entries.append({
            "key": key, "name": card["name"], "role": card["role"], "role_label": card["role_label"],
            "available": ok, "p_ai": None if val is None else round(val, 2),
            "weight": card["weight"], "license": card["license"], "org": card["org"],
            "release": card["release"], "params": card["params"], "benchmark": card["benchmark"],
            "backbone": card["backbone"], "note": card["note"],
            "error": raw.get(key, {}).get("error"),
        })

    faces_info = {
        "available": bool(fc.get("available")),
        "frames_with_face": face_frames,
        "ratio": round(face_frames / max(1, n), 3),
        "face_ai_mean": round(float(np.mean(face_vals)), 2) if face_vals else None,
        "face_ai_max": round(float(np.max(face_vals)), 2) if face_vals else None,
        "beauty_suspected": beauty_suspected,
        "beauty_score": beauty.get("score"),
        "face_review_confounded": face_review_confounded,
        "method": "OpenCV Haar 人脸检测（最大人脸，外扩 30% 裁剪）→ Smaug 复算 AI 概率；同步对肤色区域做美颜/磨皮干扰评估",
    }

    temporal = temporal_forensics(frames)

    # 容器标签关键词（仅旁证，不计分）
    hints: list[str] = []
    tags = info.get("tags") or {}
    kw = ["sora", "veo", "runway", "gen-3", "gen3", "kling", "pika", "midjourney", "stable diffusion", "sdxl",
          "flux", "comfyui", "seedance", "jimeng", "即梦", "可灵", "luma", "hailuo", "minimax", "wan2", "hunyuanvideo",
          "openai", "google ai", "meta ai", "deforum", "animatediff", "aigc", "ai生成", "ai generated"]
    for k, v in tags.items():
        low = str(v).lower()
        if any(x in low for x in kw):
            hints.append(f"容器标签 {k} = {str(v)[:80]}")

    # 证据链
    for_ai: list[dict[str, str]] = []
    against: list[dict[str, str]] = []
    if p_ai_v >= 50.0:
        bits = []
        if p_sm_v is not None:
            bits.append(f"Smaug 主判别 {p_sm_v:.1f}%（权重 0.80）")
        if p_cf_v is not None:
            bits.append(f"CommunityForensics 复核 {p_cf_v:.1f}%（权重 0.20）")
        for_ai.append({
            "title": "逐帧融合 AI 生成概率超过阈值",
            "detail": f"全片 logit 聚合 P(AI) = {p_ai_v:.1f}%；" + "；".join(bits)
                      + f"。{n_above}/{n} 帧 ≥50%。Smaug 在 OpenFake Reddit 上 AUC 0.973，覆盖 Sora 2 / Veo 3 等视频生成帧。",
        })
        if face_vals and p_face_v is not None and p_face_v >= 50.0 and not face_review_confounded:
            for_ai.append({
                "title": "人脸区域同样呈现 AI 线索",
                "detail": f"检出人脸的 {face_frames}/{n} 帧中，对人脸裁剪区域复算的 AI 概率聚合为 {p_face_v:.1f}%（均值 {faces_info['face_ai_mean']}%，最高 {faces_info['face_ai_max']}%），与全画面结论一致，排除「只有背景是 AI、人脸为真实素材」的常见情况。",
            })
        elif face_review_confounded:
            for_ai.append({
                "title": "画面 AI 线索来自全画面（人脸复核受美颜干扰，不计为独立佐证）",
                "detail": f"全画面融合 P(AI) = {p_ai_v:.1f}%；人脸区域复核 {p_face_v:.1f}% 偏高，但美颜/磨皮疑似指数 {beauty.get('score')}/100（{beauty.get('label')}），该高分可由滤镜平滑解释，不作为额外 AI 人脸证据。",
            })
        if n_above == n:
            for_ai.append({
                "title": "全片帧间高度一致",
                "detail": f"抽样的 {n} 帧全部 ≥50%（逐帧范围 {min(frame_vals):.1f}%–{max(frame_vals):.1f}%），不是由个别异常帧拉高均分。",
            })
        if hints:
            for_ai.append({
                "title": "容器元数据出现 AI 生成器线索",
                "detail": "；".join(hints[:4]) + "。标签可被转码/剪辑软件重写或清空，仅作旁证，不参与评分。",
            })
    else:
        bits = []
        if p_sm_v is not None:
            bits.append(f"Smaug {p_sm_v:.1f}%")
        if p_cf_v is not None:
            bits.append(f"CommunityForensics {p_cf_v:.1f}%")
        bits.append(f"逐帧均值 {float(np.mean(frame_vals)):.1f}%，范围 {min(frame_vals):.1f}%–{max(frame_vals):.1f}%")
        against.append({
            "title": "融合 AI 概率未达 50% 阈值",
            "detail": "；".join(bits) + f"；仅 {n_above}/{n} 帧 ≥50%，画面未呈现稳定的生成模型指纹。",
        })
        # 只有人脸区域本身也不偏 AI 时，才能作为「反证」；若人脸区域 >=50%，它是 AI 线索（见下方 for_ai）
        if face_review_confounded:
            against.append({
                "title": "人脸区域复核偏高，但更可能来自美颜/磨皮滤镜",
                "detail": f"检出人脸的 {face_frames}/{n} 帧中人脸裁剪区域 AI 复核为 {p_face_v:.1f}%（均值 {faces_info['face_ai_mean']}%，最高 {faces_info['face_ai_max']}%），"
                          f"但皮肤平滑特征明显：美颜/磨皮疑似指数 {beauty.get('score')}/100（{beauty.get('label')}；"
                          f"皮肤梯度比 {beauty['metrics']['grad_ratio']}、平坦皮肤占比 {beauty['metrics']['flat_frac']}）。"
                          "该高分可由滤镜压平皮肤纹理造成，不能单独当作 AI 人脸线索。",
            })
        elif face_vals and p_face_v is not None and p_face_v < 50.0:
            against.append({
                "title": "人脸区域复核未提示 AI 生成",
                "detail": f"检出人脸的 {face_frames}/{n} 帧中，人脸裁剪区域 AI 概率聚合为 {p_face_v:.1f}%（均值 {faces_info['face_ai_mean']}%，最高 {faces_info['face_ai_max']}%）。",
            })
        if p_ai_v < 35.0:
            against.append({
                "title": "多模型方向一致倾向真实",
                "detail": f"模型一致度 {model_agree * 100:.0f}%、帧间一致度 {frame_agree * 100:.0f}%；未出现扩散/视频生成常见的跨帧结构不一致或高频伪影。",
            })
    if face_vals and p_face_v is not None and p_face_v >= 50.0 and p_ai_v < 50.0 and not face_review_confounded:
        for_ai.append({
            "title": "人脸区域复核偏高（局部 AI 线索）",
            "detail": f"全画面融合概率只有 {p_ai_v:.1f}%（背景/界面/衣服等大面积区域更像真实），但检出人脸的 {face_frames}/{n} 帧中人脸裁剪区域 AI 概率聚合为 {p_face_v:.1f}%（均值 {faces_info['face_ai_mean']}%，最高 {faces_info['face_ai_max']}%），复核偏高。"
                      f"未检出明显美颜/磨皮特征（{beauty.get('label') if beauty.get('available') else '有效人脸帧不足，未评估'}）；可能是局部换脸/局部重绘/数字人驱动，也可能是小脸裁剪后放大、舞台柔光、浓妆或平台压缩带来的伪影，建议对照采样帧联系表放大原帧人工核验。该线索只作画面旁证，不直接改写音频 AI 概率。",
        })

    caveats = [
        "画面检测对视频均匀抽帧后逐帧套用图像检测模型（Smaug 主判别 0.80 + CommunityForensics 复核 0.20，logit 空间加权融合），再叠加人脸区域复核与时序旁证；它不读取音轨，与声音 AI 判定相互独立。",
        "Smaug 官方 AUC 0.973（OpenFake Reddit）等基准成绩不代表对本机任意视频的保证；Mesmer 2026 基准指出 Smaug 对最新闭源生成器的召回仍明显低于其专用双骨干模型（6 个新生成器 61.3% vs 90.7% @1%FPR），且对 AI 局部编辑（19.1%）与快速转码/压缩更弱。",
        "已实测淘汰 prithivMLmods/AI-vs-Deepfake-vs-Real-Siglip2 三分类模型：本机 11 张公开图片中 10 张真实照片被其判为 AI（7 张）或深伪（3 张），误报不可接受，未纳入评分。",
        "人脸区域复核是用主判别器对 Haar 裁剪人脸复算 AI 概率，用于验证「全画面高 + 人脸也高」的一致性，不是专门的换脸（Deepfake）鉴定；未检出人脸时不提供该分支，纯换脸视频存在漏检可能。",
        "美颜/磨皮干扰评估（v1.14）用肤色掩膜的皮肤梯度比与平坦皮肤占比给出 0–100 疑似指数（≥60 且有效人脸帧 ≥3 时，不把「人脸区域复核偏高」当作局部 AI 线索）；它是像素启发式，不是美颜相机识别或换脸鉴定——舞台柔光、过曝、低分辨率、平台二次压缩、天生细腻皮肤、浓妆、侧脸/刘海/手持麦遮挡都可能影响取值。指数高只说明人脸复核可能被滤镜干扰，不能证明人脸是真人，也不能排除带美颜滤镜的 AI 人脸；全画面 AI 概率不因该指数改变。",
        "低分辨率（长边 <480px）、强压缩、直播推流二次编码、3D 动画/CG、重度美颜滤镜、插画/海报风格都可能引起误报或漏检；时序指标仅作描述性旁证，不计入主分。",
    ]

    # 组件拆解（各自独立 0–100，不强行相加）
    components = [
        {"key": "smaug", "name": "Smaug 主判别", "score": round(p_sm_v, 1) if p_sm_v is not None else 0.0, "max": 100,
         "detail": "权重 0.80 · 3×528×528 裁剪 · OpenFake Reddit AUC 0.973"},
        {"key": "community_forensics", "name": "CommunityForensics 复核", "score": round(p_cf_v, 1) if p_cf_v is not None else 0.0, "max": 100,
         "detail": "权重 0.20 · 4803 种生成器训练 · 独立 ViT-S/384"},
        {"key": "face_region", "name": "人脸区域 AI 复核", "score": round(p_face_v, 1) if p_face_v is not None else 0.0, "max": 100,
         "detail": ("检出人脸 %d/%d 帧 · 最大人脸外扩 30%% 裁剪 → Smaug 复算" % (face_frames, n)) if face_vals else "未检出可用于复核的人脸"},
        {"key": "frame_consistency", "name": "帧间一致度", "score": round(frame_agree * 100.0, 1), "max": 100,
         "detail": f"{max(n_above, n - n_above)}/{n} 帧与最终方向一致 · 逐帧 {min(frame_vals):.1f}%–{max(frame_vals):.1f}%"},
    ]
    if beauty.get("available"):
        bm = beauty["metrics"]
        components.append({
            "key": "beauty_filter", "name": "美颜/磨皮滤镜疑似（干扰旁证，不参与画面 AI 概率）",
            "score": beauty["score"], "max": 100,
            "detail": f"{beauty['label']} · 皮肤梯度比 {bm['grad_ratio']} · 平坦皮肤占比 {bm['flat_frac']} · 有效人脸帧 {beauty['valid_frames']}/{n}",
        })

    if face_review_confounded:
        headline = (f"{label}（画面 AI 概率 {p_ai_v:.1f}%）；人脸区域复核 {p_face_v:.1f}% 考虑为美颜/磨皮干扰，"
                    f"不单独作为 AI 人脸线索")
    elif face_clue["face_ai_clue"]:
        headline = f"全画面偏真实（画面 AI 概率 {p_ai_v:.1f}%），但人脸区域复核偏高（{p_face_v:.1f}%），需排除美颜/放大伪影"
    else:
        headline = f"{label}（画面 AI 概率 {p_ai_v:.1f}%）"
    mean_frame = float(np.mean(frame_vals))
    frame_span = f"{min(frame_vals):.1f}%–{max(frame_vals):.1f}%"
    if face_review_confounded:
        face_sentence = (f"人脸区域 AI 复核原始值 {p_face_v:.1f}%（{face_frames}/{n} 帧检出人脸），"
                         f"但美颜/磨皮疑似指数 {beauty.get('score')}/100，复核偏高更可能来自滤镜平滑，不单独作为 AI 人脸线索。")
    elif face_vals and p_face_v is not None:
        face_sentence = f"人脸区域 AI 复核 {p_face_v:.1f}%（{face_frames}/{n} 帧检出人脸）。"
    else:
        face_sentence = "未检出可用于复核的人脸。"
    if beauty.get("available"):
        beauty_sentence = f"美颜/磨皮疑似指数 {beauty['score']}/100（{beauty['label']}，有效人脸帧 {beauty['valid_frames']}/{n}）。"
    else:
        beauty_sentence = f"美颜/磨皮评估不可用（{beauty.get('reason', '有效人脸帧不足')}）。"
    summary = (
        f"均匀抽取 {n} 帧（约每 {info.get('duration', 0) / max(1, n):.2f} s 一帧）逐帧取证："
        f"Smaug {('%.1f%%' % p_sm_v) if p_sm_v is not None else '不可用'}、CommunityForensics {('%.1f%%' % p_cf_v) if p_cf_v is not None else '不可用'}"
        f" → 融合画面 AI 概率 {p_ai_v:.1f}%；{n_above}/{n} 帧 ≥50%（逐帧均值 {mean_frame:.1f}%，范围 {frame_span}）。"
        + face_sentence + beauty_sentence
        + f"{branch}。"
    )
    metrics = {
        "frames": n, "frames_above_half": n_above,
        "p_ai": round(p_ai_v, 2),
        "p_ai_generated": round(p_ai_v, 2),
        "p_smaug": round(p_sm_v, 2) if p_sm_v is not None else None,
        "p_community_forensics": round(p_cf_v, 2) if p_cf_v is not None else None,
        "p_face_ai": round(p_face_v, 2) if p_face_v is not None else None,
        "face_ai_available": bool(face_vals),
        "beauty_filter_available": bool(beauty.get("available")),
        "beauty_filter_score": beauty.get("score"),
        "beauty_filter_label": beauty.get("label"),
        "beauty_filter_suspected": beauty_suspected,
        "face_ai_review_confounded": face_review_confounded,
        "frame_mean": round(mean_frame, 2), "frame_min": round(float(min(frame_vals)), 2),
        "frame_max": round(float(max(frame_vals)), 2), "frame_std": round(float(np.std(frame_vals)), 2),
        "model_agreement": round(model_agree * 100.0, 1), "frame_agreement": round(frame_agree * 100.0, 1),
        "frames_with_face": face_frames, "face_ratio": faces_info["ratio"],
        "face_ai_mean": faces_info["face_ai_mean"], "face_ai_max": faces_info["face_ai_max"],
        "temporal_warp_mae": temporal.get("warp_mae_median"), "temporal_cuts": temporal.get("cuts"),
    }
    beauty_card = {
        "label": "美颜/磨皮滤镜评估（干扰旁证）",
        "value": (f"{beauty['score']:.0f}/100 · {beauty['label']}" if beauty.get("available") else "不可用"),
        "hint": (
            (f"有效人脸帧 {beauty['valid_frames']}/{n} · 皮肤梯度比 {beauty['metrics']['grad_ratio']} · 平坦皮肤占比 {beauty['metrics']['flat_frac']} · 不参与画面 AI 概率，仅解释人脸复核是否受滤镜干扰"
             if beauty.get("available") else
             f"{beauty.get('reason', '有效人脸帧不足')} · 至少需 3 个有效肤色人脸帧")
        ),
    }
    metrics_cards = [
        {"label": "抽样帧", "value": f"{n} 帧 · 每 {info.get('duration', 0) / max(1, n):.2f} s 一帧",
         "hint": f"视频 {info.get('width')}×{info.get('height')} · {info.get('fps')} fps · {info.get('video_codec')}"},
        {"label": "Smaug 主判别", "value": f"{p_sm_v:.1f}%" if p_sm_v is not None else "不可用",
         "hint": "权重 0.80 · 3 个 528×528 裁剪 logit 均值 · OpenFake Reddit AUC 0.973 / Core 0.991"},
        {"label": "CommunityForensics 复核", "value": f"{p_cf_v:.1f}%" if p_cf_v is not None else "不可用",
         "hint": "权重 0.20 · ViT-S/384 · 4803 种生成器 270 万样本 · 缺失时自动归一化"},
        {"label": "人脸区域 AI 复核", "value": (f"{p_face_v:.1f}% · {face_frames}/{n} 帧检出人脸" if face_vals and p_face_v is not None else "未检出人脸"),
         "hint": ("原始复核分；检测到明显美颜/磨皮，该分不单独作为 AI 人脸线索（见下卡）" if face_review_confounded else
                  "Haar 最大人脸外扩 30% 裁剪后用 Smaug 复算；仅验证人脸区域是否同样呈现 AI 线索")},
        beauty_card,
        {"label": "帧间一致度", "value": f"{n_above}/{n} 帧 ≥50% · 模型一致度 {model_agree * 100:.0f}%",
         "hint": f"逐帧范围 {frame_span}，标准差 {metrics['frame_std']} 个百分点"},
        {"label": "时序取证（描述）", "value": (f"warp 残差 {temporal.get('warp_mae_median')} · 切换 {temporal.get('cuts')} 次" if temporal.get("available") else "不可用"),
         "hint": "光流 warp 残差仅描述跨帧外观一致性，不计入主分"},
    ]

    contact_path = workdir / "visual_contact.png"
    contact_url = None
    try:
        _make_contact_sheet(frames, frames_out, contact_path)
        contact_url = f"/api/jobs/{job_id}/visual_contact.png"
    except Exception as e:  # noqa: BLE001
        log.warning("contact sheet failed: %s", e)

    timeline = [{"t": f["time"], "p_ai": f["p_ai"], "p_face": f["p_face_ai"], "p_smaug": f["smaug"],
                 "p_cf": f["community_forensics"], "beauty": f["beauty_score"]} for f in frames_out]
    return {
        "available": True, "applicable": True, "verdict": verdict, "label": label,
        "headline": headline, "summary": summary, "branch": branch,
        "p_ai": round(p_ai_v, 2), "p_ai_generated": round(p_ai_v, 2),
        "p_face_ai": round(p_face_v, 2) if p_face_v is not None else None,
        "face_ai_available": bool(face_vals),
        "confidence": {"score": round(conf, 1), "label": conf_label},
        "models": model_entries,
        "model_cards": [VISION_MODEL_CARDS[k] for k in VISION_KEYS],
        "frames": frames_out, "timeline": timeline, "metrics": metrics, "metrics_cards": metrics_cards,
        "components": components,
        "explanations": {"for_ai": for_ai, "against_ai": against, "caveats": caveats},
        "temporal": temporal, "faces": faces_info, "beauty_filter": beauty,
        "face_ai_review_confounded": face_review_confounded, "face_ai_clue": bool(face_clue["face_ai_clue"]),
        "metadata_hints": hints,
        "contact_url": contact_url,
        "video": {
            "duration": info.get("duration"), "width": info.get("width"), "height": info.get("height"),
            "fps": info.get("fps"), "video_codec": info.get("video_codec"),
            "sampled_frames": n, "frame_interval_s": round(info.get("duration", 0) / max(1, n), 2) if info.get("duration") else None,
        },
        "elapsed_seconds": round(time.time() - t0, 2),
    }