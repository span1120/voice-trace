"""声鉴 VoiceTrace · 极速轻量版（仅音频）后端。

只保留两件事：
1. 实时声音可疑度码表：麦克风 / 立体声混音 / VB-CABLE / VoiceMeeter / OBS 等虚拟跳线输入；
   约 0.5 秒起每 0.25 秒给出轻量声学可疑度（CPU 毫秒级），4 秒后双旗舰模型
   （AASIST4 + Spectra-AASIST3）在后台异步复核并接管主表盘。
2. 上传音频 / 视频文件：视频只提取声音、不分析画面；默认用双旗舰模型逐窗打分 + 轻量声学初筛，
   当内容识别为歌曲或原始混音上双旗舰分歧较大时，按需追加一次 Demucs 人声分离 + SOFIA 歌声专项 +
   双视角仲裁（与完整版同一套规则），让上传报告尽量接近完整版；实时码表不做人声分离，保持极速。
   输出一份可打印 / 可下载 HTML 的报告。

实时检测与文件报告都可在界面顶部选择使用 CPU 或显卡计算（NVIDIA CUDA / Apple Silicon MPS 可用时），选择会保存并在下次启动沿用。

不引入视频画面、修音、同曲鉴定、MediaPipe 等重模块；常规运行只依赖 core.live_suspicion 与
core.models 中 AASIST4 / Spectra 两个模型，歌曲复核按需导入 core.lite_review（Demucs / SOFIA）。
可直接由 `uvicorn lite_app:app` 启动。
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
import wave
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, File, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from core.config import (
    AASIST4_T,
    AASIST4_THRESHOLD,
    APP_VERSION,
    DATA_DIR,
    FFMPEG_CANDIDATES,
    SPECTRA_T,
    SPECTRA_THRESHOLD,
    SR,
    STATIC_DIR,
    WIN_SAMPLES,
)
from core.app_audio import list_audio_apps as _list_audio_apps, serve_app_audio_ws as _serve_app_audio_ws
from core.live_suspicion import (
    LIVE_FIRST_SCORE_SAMPLES,
    LIVE_HOP_SAMPLES,
    LIVE_SR,
    LIVE_WINDOW_SAMPLES,
    analyze_live_window,
    live_level,
)
from core.lite_kind import classify_singing_speech
from core.live_enhance import (
    LIVE_ALARM_OFF_PCT,
    LIVE_ALARM_ON_PCT,
    LIVE_SEPARATION_CONTEXT_SAMPLES,
    LIVE_SEPARATION_CONTEXT_SECONDS,
    LIVE_STABLE_WINDOW_COUNT,
    LiveScoreStabilizer,
    assess_vocal_activity,
    prepare_live_window,
)
from core.singing import live_separation_ready, warm_live_separator
from core.float_launcher import launch_float_window
from core.float_clips import (
    MAX_CLIP_BYTES as FLOAT_CLIP_MAX_BYTES,
    MAX_CLIP_SECONDS as FLOAT_CLIP_MAX_SECONDS,
    clips_dir as float_clips_dir,
    list_clips as float_list_clips,
    open_clips_dir as float_open_clips_dir,
    resolve_clip as float_resolve_clip,
    save_clip as float_save_clip,
)
from core import device as device_utils
from core import lite_review
from core import updater as vt_updater
from core.updater import UpdateError
from core.models import ModelManager, calibrate_p_fake, sigmoid, slice_windows

log = logging.getLogger("voicetrace.lite")

ROOT = Path(__file__).resolve().parent
LITE_JOBS_DIR = DATA_DIR / "lite_jobs"
LITE_JOBS_DIR.mkdir(parents=True, exist_ok=True)
LITE_LIVE_DIR = DATA_DIR / "lite_live"
LITE_LIVE_DIR.mkdir(parents=True, exist_ok=True)

LITE_MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024         # 2 GB 上限：本地读取，常见录像/演唱会视频可直接上传
LITE_SETTINGS_PATH = DATA_DIR / "lite_settings.json"   # 计算设备偏好（auto / cpu / cuda）
LITE_MAX_ANALYSIS_SECONDS = 600                  # 轻量版最多分析前 10 分钟
LITE_MAX_WINDOWS = 16                            # 文件报告最多取 16 个 4 秒窗口（CPU 友好）
LITE_CURVE_POINTS = 96                           # 快速初筛曲线最多 96 个点
LITE_MODEL_HOP_SECONDS = 1.5
LITE_WS_MAX_SECONDS = 15 * 60
LITE_FAKE_THRESHOLD = 50.0                       # 与完整版融合 AI 倾向 50% 分界一致
LITE_LIVE_FINAL_MIN_NEW_SECONDS = 0.75           # 停止时距上一窗至少新增 0.75 s 才补一窗，避免重复
LITE_LIVE_MIN_PARTIAL_SECONDS = 1.20             # 不足 4 s 的录音至少 1.2 s 才补一窗（循环补齐）
LITE_LIVE_KEEP_SESSIONS = 30                     # 仅保留最近 30 次实时检测的切片目录
LITE_LIVE_KEEP_HOURS = 72                        # 超过 72 小时的实时切片自动清理
LITE_REVIEW_DISAGREEMENT_PCT = 20.0              # 原始混音上 AASIST4 与 Spectra 相差 ≥20 个百分点 → 触发行人声分离复核
LITE_REVIEW_MIN_SECONDS = 1.0                    # 不足 1 秒不做歌曲复核（证据太短）
LITE_REVIEW_SINGING_MIN_CONF = 35.0              # 轻量唱歌识别置信度达到该值 → 触发复核
LIVE_CLIP_RE = re.compile(r"^w_\d{4}\.wav$")
LIVE_SESSION_RE = re.compile(r"^[0-9a-f]{12}$")
try:
    LITE_PORT = int(os.environ.get("VOICETRACE_PORT", "8766"))
except ValueError:
    LITE_PORT = 8766

FAST_COMPONENT_LABELS = {
    "hf_damping": "高频阻尼（4–8 kHz 能量收缩）",
    "spectral_purity": "频谱纯化（100–6000 Hz 过纯）",
    "periodicity": "周期过稳（基频自相关峰过高）",
    "prosody_regularity": "微韵律过稳（F0 抖动过小）",
}

@asynccontextmanager
async def _lite_lifespan(_app: FastAPI):
    # v1.45：启动后后台检查更新；安装版在空闲且开启自动更新时自动安装并重启
    try:
        vt_updater.start_auto_update_loop(
            ROOT, APP_VERSION, LITE_PORT, is_idle=_system_idle_for_update, startup_delay=10.0
        )
    except Exception as e:  # noqa: BLE001
        log.warning("极速版启动自动更新检查失败（不影响使用）：%s", e)
    yield
    try:
        vt_updater.stop_auto_update_loop()
    except Exception:  # noqa: BLE001
        pass


app = FastAPI(title="声鉴 VoiceTrace 极速轻量版", version=APP_VERSION, lifespan=_lite_lifespan)
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

manager = ModelManager()
MODEL_LOCK = threading.Lock()  # 文件任务与实时复核共享同一组模型，串行推理避免显存/内存峰值叠加


def _read_saved_device_pref() -> str:
    try:
        data = json.loads(LITE_SETTINGS_PATH.read_text(encoding="utf-8"))
        pref = str(data.get("device", "auto")).strip().lower()
        if pref in ("auto", "cpu", "gpu", "cuda", "mps", "显卡"):
            if pref in ("cuda", "mps", "gpu", "显卡"):
                return "gpu"
            return pref
    except Exception:  # noqa: BLE001
        pass
    return "auto"


def _save_device_pref(pref: str) -> None:
    try:
        LITE_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = LITE_SETTINGS_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"device": pref}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(LITE_SETTINGS_PATH)
    except Exception:  # noqa: BLE001
        log.warning("保存计算设备偏好失败", exc_info=True)


_device_pref = _read_saved_device_pref()


def _canonical_device_pref(pref: str) -> str:
    key = str(pref or "").strip().lower()
    if key in ("auto", "自动"):
        return "auto"
    if key == "cpu":
        return "cpu"
    if key in ("gpu", "显卡", "cuda", "mps"):
        return "gpu"
    raise ValueError("未知的计算设备选项，可选：auto / cpu / gpu")


def _gpu_available() -> bool:
    return bool(getattr(manager, "cuda_available", False) or getattr(manager, "mps_available", False))


def _resolve_device_pref(pref: str) -> str:
    key = _canonical_device_pref(pref)
    if key == "cpu":
        return "cpu"
    if key == "gpu":
        return device_utils.resolve_device("gpu", strict=True)
    return device_utils.resolve_device("auto")


def _active_device() -> str:
    backend = str(getattr(manager, "device", "cpu"))
    if backend.startswith("cuda"):
        return "cuda"
    if backend.startswith("mps"):
        return "mps"
    return "cpu"


def _active_device_label() -> str:
    if _active_device() in ("cuda", "mps"):
        return f"显卡 · {manager.gpu_name}"
    return "CPU"


def _short_gpu_name() -> str:
    name = str(getattr(manager, "gpu_name", "CPU") or "CPU")
    for prefix in ("NVIDIA GeForce ", "NVIDIA "):
        if name.startswith(prefix):
            name = name[len(prefix):]
    return name


def _device_options() -> list[dict[str, Any]]:
    gpu_ok = _gpu_available()
    gpu_label = "显卡（不可用）"
    if gpu_ok:
        gpu_label = f"显卡 · {_short_gpu_name()}"
    return [
        {"key": "auto", "label": "自动（显卡优先）" if gpu_ok else "自动（CPU）", "available": True},
        {"key": "cpu", "label": "CPU", "available": True},
        {"key": "gpu", "label": gpu_label, "available": gpu_ok},
    ]


def _device_payload() -> dict[str, Any]:
    active_gpu = _active_device() in ("cuda", "mps")
    return {
        "device_pref": _device_pref,
        "device": _active_device(),
        "device_label": _active_device_label(),
        "gpu": manager.gpu_name if active_gpu else "CPU",
        "gpu_hardware": manager.gpu_name,
        "gpu_vram_mb": int(getattr(manager, "gpu_vram_mb", 0) or 0),
        "cuda_available": bool(getattr(manager, "cuda_available", False)),
        "mps_available": bool(getattr(manager, "mps_available", False)),
        "gpu_available": _gpu_available(),
        "device_options": _device_options(),
        "torch_device": str(manager.device),
    }


def _apply_initial_device_pref() -> None:
    """启动时按已保存偏好（或自动优先显卡）确定推理设备。"""
    global _device_pref
    if _device_pref == "gpu" and not _gpu_available():
        # 保存的是显卡偏好但当前环境没有可用加速器：回退 CPU，不阻塞启动
        _device_pref = "cpu"
    try:
        target = _resolve_device_pref(_device_pref)
        if str(manager.device) != target:
            manager.set_device(target)
    except Exception:  # noqa: BLE001
        log.exception("初始化计算设备失败，回退 CPU")
        manager.set_device("cpu")
        _device_pref = "cpu"


def _switch_device_pref(pref: str) -> dict[str, Any]:
    """切换推理设备并预加载双旗舰模型；显卡/MPS 加载失败时自动回退 CPU。"""
    global _device_pref
    key = _canonical_device_pref(pref)
    if key == "gpu":
        if not getattr(manager, "cuda_available", False) and not getattr(manager, "mps_available", False):
            raise ValueError("当前环境没有可用的 CUDA 或 Apple MPS 加速器；请选择 CPU。")
        if getattr(manager, "cuda_available", False):
            device_utils.resolve_device("cuda", strict=True)
        else:
            device_utils.resolve_device("mps", strict=True)
    target = _resolve_device_pref(key)
    with MODEL_LOCK:
        manager.set_device(target)
        lite_review.reset_sofia_cache()
        load_errors: dict[str, str] = {}
        for k in ("aasist4", "spectra"):
            try:
                ok = manager.available(k)
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                load_errors[k] = manager.errors.get(k, "模型加载失败")
        if target != "cpu" and load_errors:
            # 显存不足 / 驱动异常 / MPS 算子不兼容等情况：自动回退 CPU，保证界面和检测仍可用
            detail = "；".join(f"{k}: {v}" for k, v in load_errors.items())
            try:
                manager.set_device("cpu")
                lite_review.reset_sofia_cache()
                for k in ("aasist4", "spectra"):
                    try:
                        manager.available(k)
                    except Exception:  # noqa: BLE001
                        pass
            except Exception:  # noqa: BLE001
                log.exception("回退 CPU 失败")
            _device_pref = "cpu"
            _save_device_pref("cpu")
            _tune_cpu_runtime()
            return {
                "ok": False,
                "warning": "显卡/MPS 加载模型失败，已自动回退 CPU（" + detail + "）",
                **_device_payload(),
            }
        _device_pref = key
        _save_device_pref(key)
        _tune_cpu_runtime()
        return {"ok": True, "warning": "", **_device_payload()}


_apply_initial_device_pref()

_jobs_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_LIVE_WS_LOCK = threading.Lock()
_LIVE_WS_COUNT = 0


def _system_idle_for_update() -> bool:
    """自动更新重启前确认没有正在上传鉴定的文件任务，也没有正在运行的实时检测。"""
    with _jobs_lock:
        if any(str(j.get("status") or "") in ("queued", "running") for j in _jobs.values()):
            return False
    with _LIVE_WS_LOCK:
        if _LIVE_WS_COUNT > 0:
            return False
    return True


def _tune_cpu_runtime() -> None:
    """CPU 跑双旗舰时给界面 / 采集留出核心：限制推理线程，避免低配机整机卡顿。"""
    if str(manager.device) != "cpu":
        return
    try:
        import torch  # noqa: PLC0415

        cpus = os.cpu_count() or 2
        threads = 1 if cpus <= 2 else min(4, cpus - 1)
        torch.set_num_threads(max(1, threads))
        try:
            torch.set_num_interop_threads(1)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass


_tune_cpu_runtime()


def _start_background_warmup() -> None:
    """应用启动后在后台预加载双旗舰；MPS/CUDA 加载失败时自动回退 CPU。"""
    def _warm() -> None:
        global _device_pref
        with MODEL_LOCK:
            load_errors: dict[str, str] = {}
            for key in ("aasist4", "spectra"):
                try:
                    ok = manager.available(key)
                except Exception:  # noqa: BLE001
                    ok = False
                if not ok:
                    load_errors[key] = manager.errors.get(key, "模型加载失败")
                    log.exception("lite warmup %s failed", key)
            target = _active_device()
            if target != "cpu" and load_errors:
                if all("FileNotFoundError" in str(e) for e in load_errors.values()):
                    return
                detail = "；".join(f"{k}: {v}" for k, v in load_errors.items())
                log.warning("加速设备预热模型失败，自动回退 CPU：%s", detail)
                try:
                    manager.set_device("cpu")
                    lite_review.reset_sofia_cache()
                    for key in ("aasist4", "spectra"):
                        try:
                            manager.available(key)
                        except Exception:  # noqa: BLE001
                            log.exception("CPU fallback warmup %s failed", key)
                    _device_pref = "cpu"
                    _save_device_pref("cpu")
                    _tune_cpu_runtime()
                except Exception:  # noqa: BLE001
                    log.exception("自动回退 CPU 失败")

    threading.Thread(target=_warm, name="vt-lite-warmup", daemon=True).start()


def _cleanup_old_live_sessions() -> None:
    """清理过旧 / 过多的实时切片目录；只动 lite_live 下自己生成的目录。"""
    try:
        dirs = [p for p in LITE_LIVE_DIR.iterdir() if p.is_dir()]
    except Exception:  # noqa: BLE001
        return
    cutoff = time.time() - LITE_LIVE_KEEP_HOURS * 3600
    dirs.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    for i, d in enumerate(dirs):
        try:
            old = d.stat().st_mtime < cutoff
            if old or i >= LITE_LIVE_KEEP_SESSIONS:
                shutil.rmtree(d, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass


def _write_wav_pcm16(path: Path, samples: np.ndarray, sr: int = SR) -> None:
    """把 16 kHz 单声道 float32 写成体积较小的 16-bit PCM WAV（约 32 KB/秒）。"""
    x = np.asarray(samples, dtype=np.float32).ravel()
    if not np.isfinite(x).all():
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    pcm = np.clip(np.rint(np.clip(x, -1.0, 1.0) * 32767.0), -32768, 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sr))
        wf.writeframes(pcm.tobytes())


# --------------------------------------------------------------------------- #
# 模型辅助
# --------------------------------------------------------------------------- #
def _model_files_ready() -> dict[str, bool]:
    assets = lite_review.review_assets()
    return {
        "aasist4": (ROOT / "models" / "AASIST4" / "model.safetensors").exists(),
        "spectra": (ROOT / "models" / "Spectra-AASIST3" / "model.safetensors").exists(),
        "review_demucs": bool(assets.get("demucs", {}).get("available")),
        "review_sofia": bool(assets.get("sofia")),
        "review_audioset": bool(assets.get("audioset")),
    }


def _score_window_models(windows: np.ndarray) -> dict[str, Any]:
    """对 (n, 64600) 的窗口矩阵跑双旗舰模型，返回逐窗与整段融合分数。"""
    windows = np.asarray(windows, dtype=np.float32)
    if windows.ndim == 1:
        windows = windows.reshape(1, -1)
    if windows.shape[1] != WIN_SAMPLES:
        raise ValueError(f"窗口长度应为 {WIN_SAMPLES}，实际 {windows.shape[1]}")
    errors: dict[str, str] = {}
    pa: np.ndarray | None = None
    ps: np.ndarray | None = None
    with MODEL_LOCK:
        try:
            la = manager.score_aasist4(windows)
            pa = np.array([calibrate_p_fake(float(x), AASIST4_THRESHOLD, AASIST4_T) for x in la], dtype=np.float64)
        except Exception as exc:  # noqa: BLE001
            log.exception("lite aasist4 failed")
            errors["aasist4"] = f"{type(exc).__name__}: {exc}"
        try:
            ls = manager.score_spectra(windows)
            ps = np.array([calibrate_p_fake(float(x), SPECTRA_THRESHOLD, SPECTRA_T) for x in ls], dtype=np.float64)
        except Exception as exc:  # noqa: BLE001
            log.exception("lite spectra failed")
            errors["spectra"] = f"{type(exc).__name__}: {exc}"
    if pa is None and ps is None:
        raise RuntimeError("双旗舰模型均不可用：" + "；".join(f"{k}: {v}" for k, v in errors.items()))

    weights = {}
    if pa is not None:
        weights["aasist4"] = 0.72
    if ps is not None:
        weights["spectra"] = 0.28
    wsum = sum(weights.values()) or 1.0
    n = len(windows)
    fused_logits = np.zeros(n, dtype=np.float64)
    for key, arr in (("aasist4", pa), ("spectra", ps)):
        if arr is None:
            continue
        p = np.clip(arr, 1e-4, 1.0 - 1e-4)
        fused_logits += (weights[key] / wsum) * np.log(p / (1.0 - p))
    fused = 1.0 / (1.0 + np.exp(-np.clip(fused_logits, -40.0, 40.0)))

    def _level(arr: np.ndarray) -> float:
        p = np.clip(arr, 1e-4, 1.0 - 1e-4)
        return float(100.0 * sigmoid(float(np.mean(np.log(p / (1.0 - p))))))

    model_level: dict[str, float] = {}
    if pa is not None:
        model_level["aasist4"] = _level(pa)
    if ps is not None:
        model_level["spectra"] = _level(ps)
    return {
        "aasist4": [round(float(x) * 100.0, 2) for x in pa] if pa is not None else None,
        "spectra": [round(float(x) * 100.0, 2) for x in ps] if ps is not None else None,
        "fused": [round(float(x) * 100.0, 2) for x in fused],
        "model_levels": model_level,
        "errors": errors,
    }


def _score_live_window(window: np.ndarray) -> dict[str, Any]:
    """单个 4.0375 s 实时窗口的双旗舰复核（与完整版 /ws/mic 相同的融合口径）。"""
    res = _score_window_models(window.reshape(1, -1))
    return {
        "p_ai": float(res["fused"][0]),
        "models": {k: float(v) for k, v in (("aasist4", (res["aasist4"] or [None])[0]), ("spectra", (res["spectra"] or [None])[0])) if v is not None},
        "errors": res["errors"],
    }


def _evaluate_live_window(
    window: np.ndarray,
    kind_audio: np.ndarray | None = None,
    context: np.ndarray | None = None,
    sep_device: str | None = None,
    use_separation: bool = False,
) -> dict[str, Any]:
    """实时复核一窗：可选 GPU 短窗人声分离 + 双旗舰 AI 倾向 + 说话/唱歌自动识别。"""
    prep = prepare_live_window(window, context, device=sep_device, use_separation=bool(use_separation))
    model_input = np.asarray(prep["audio"], dtype=np.float32).reshape(-1)
    res = _score_live_window(model_input)
    # 有分离人声时用干净人声做声型识别；未分离或分离失败时沿用旧口径
    kinput = model_input if prep["separated"] else (kind_audio if kind_audio is not None else window)
    try:
        kind = classify_singing_speech(kinput, SR)
    except Exception as exc:  # noqa: BLE001
        log.debug("lite kind classify failed: %s", exc)
        kind = {"active": False, "kind": "unknown", "label": "待识别", "short_label": "待识别", "confidence": 0.0, "score": 50.0, "features": {}}
    res["p_window"] = float(res["p_ai"])
    res["kind"] = kind
    res["separated"] = bool(prep["separated"])
    res["separation_ms"] = float(prep.get("separation_ms") or 0.0)
    res["vocal_share"] = prep.get("vocal_share")
    res["separation_reason"] = str(prep.get("reason") or "")
    return res


def _live_record_group(p_ai: float) -> str:
    """按完整版融合 AI 倾向 50% 分界归入：>=50 假唱表单，<50 真唱表单。"""
    return "fake" if float(p_ai) >= LITE_FAKE_THRESHOLD else "real"


# --------------------------------------------------------------------------- #
# 基础接口与前端
# --------------------------------------------------------------------------- #
def _health_payload() -> dict[str, Any]:
    return {
        "ok": True,
        "status": "ok",
        "ready": True,
        "edition": "lite",
        "version": APP_VERSION,
        "device": _active_device(),
        "device_pref": _device_pref,
        "device_label": _active_device_label(),
        "gpu": manager.gpu_name if _active_device() in ("cuda", "mps") else "CPU",
        "gpu_hardware": manager.gpu_name,
        "gpu_vram_mb": int(getattr(manager, "gpu_vram_mb", 0) or 0),
        "cuda_available": bool(getattr(manager, "cuda_available", False)),
        "mps_available": bool(getattr(manager, "mps_available", False)),
        "gpu_available": _gpu_available(),
        "models_ready": _model_files_ready(),
    }


@app.get("/")
def index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "lite.html"), media_type="text/html; charset=utf-8")


@app.get("/lite")
def index_lite() -> FileResponse:
    return index()


@app.get("/float")
def float_window_page() -> FileResponse:
    """实时检测悬浮窗（TOWER-07 立式声鉴塔）：独立置顶小窗，极速轻量版与完整版共用。"""
    return FileResponse(str(STATIC_DIR / "float.html"), media_type="text/html; charset=utf-8")


@app.post("/api/float/launch")
def api_float_launch(request: Request) -> dict[str, Any]:
    """打开原生置顶悬浮窗；源码运行时回退到浏览器独立小窗。"""
    try:
        port = int(request.url.port or os.environ.get("VOICETRACE_PORT") or 8766)
    except Exception:  # noqa: BLE001
        port = 8766
    host = (request.url.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost"):
        return {"ok": False, "mode": "browser", "fallback_url": "/float?standalone=1&form=case", "message": "在线访问请使用浏览器独立小窗模式。"}
    return launch_float_window(port, ROOT, edition="lite")


@app.get("/api/float/clips")
def api_float_clips_list() -> dict[str, Any]:
    """悬浮窗录音存档列表（最近 3 分钟滚动缓存 / 手动录制保存的 WAV）。"""
    return {
        "ok": True,
        "profile": "lite",
        "dir": str(float_clips_dir()),
        "max_seconds": int(FLOAT_CLIP_MAX_SECONDS),
        "clips": float_list_clips(),
    }


@app.post("/api/float/clips")
async def api_float_clips_save(file: UploadFile = File(...)):
    """保存悬浮窗缓存的最近一段音频为 WAV 文件。"""
    data = await file.read(FLOAT_CLIP_MAX_BYTES + 1)
    try:
        meta = float_save_clip(file.filename or "", data)
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=400)
    return {"ok": True, "clip": meta}


@app.post("/api/float/clips/open")
def api_float_clips_open() -> dict[str, Any]:
    """在系统文件管理器中打开录音保存目录。"""
    try:
        path = float_open_clips_dir()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"detail": f"无法打开保存目录：{e}"}, status_code=500)
    return {"ok": True, "dir": path}


@app.get("/api/float/clips/{filename}", response_model=None)
def api_float_clips_get(filename: str):
    path = float_resolve_clip(filename)
    if path is None:
        return JSONResponse({"detail": "录音文件不存在"}, status_code=404)
    return FileResponse(str(path), media_type="audio/wav", filename=path.name, headers={"Cache-Control": "no-store"})


@app.get("/favicon.ico")
def favicon():
    p = STATIC_DIR / "assets" / "favicon.ico"
    if p.exists():
        return FileResponse(str(p))
    return JSONResponse({"detail": "not found"}, status_code=404)


@app.get("/api/health")
def api_health() -> dict[str, Any]:
    return _health_payload()


@app.on_event("startup")
def _on_startup() -> None:
    _cleanup_old_live_sessions()
    _start_background_warmup()


@app.get("/api/lite/status")
def api_lite_status() -> dict[str, Any]:
    return {
        **_health_payload(),
        **_device_payload(),
        "loaded": sorted(manager._cache.keys()),  # noqa: SLF001 - 只读展示
        "limits": {
            "max_upload_mb": LITE_MAX_UPLOAD_BYTES // (1024 * 1024),
            "max_analysis_seconds": LITE_MAX_ANALYSIS_SECONDS,
            "max_windows": LITE_MAX_WINDOWS,
            "ws_max_seconds": LITE_WS_MAX_SECONDS,
            "live_fake_threshold_pct": LITE_FAKE_THRESHOLD,
            "live_model_hop_seconds": LITE_MODEL_HOP_SECONDS,
        },
    }


@app.get("/api/lite/device")
def api_lite_device() -> dict[str, Any]:
    return {"ok": True, **_device_payload()}


@app.post("/api/lite/device")
async def api_lite_set_device(payload: dict[str, Any]) -> JSONResponse:
    pref = str((payload or {}).get("device", "") or "").strip().lower()
    try:
        pref = _canonical_device_pref(pref)
    except ValueError:
        return JSONResponse({"detail": "未知的计算设备选项，可选：auto / cpu / gpu"}, status_code=400)
    try:
        res = await asyncio.to_thread(_switch_device_pref, pref)
        return JSONResponse(res)
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        log.exception("切换计算设备失败")
        return JSONResponse({"detail": f"切换计算设备失败：{exc}", **_device_payload()}, status_code=500)


@app.get("/api/lite/live/{session_id}/clips/{filename}", response_model=None)
def api_lite_live_clip(session_id: str, filename: str):
    """取回实时检测保存的 4 秒切片（16 kHz 单声道 WAV）。只允许访问本应用生成的目录与文件名。"""
    if not LIVE_SESSION_RE.fullmatch(session_id) or not LIVE_CLIP_RE.match(filename):
        return JSONResponse({"detail": "切片不存在"}, status_code=404)
    path = LITE_LIVE_DIR / session_id / filename
    try:
        resolved = path.resolve()
        base = (LITE_LIVE_DIR / session_id).resolve()
        if base not in resolved.parents or not resolved.is_file():
            return JSONResponse({"detail": "切片不存在"}, status_code=404)
    except Exception:  # noqa: BLE001
        return JSONResponse({"detail": "切片不存在"}, status_code=404)
    return FileResponse(str(resolved), media_type="audio/wav", headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------------------- #
# 音频解码（FFmpeg，不引入 librosa / soundfile）
# --------------------------------------------------------------------------- #
def _find_ffmpeg() -> str | None:
    for cand in FFMPEG_CANDIDATES:
        if cand.exists():
            return str(cand)
    try:
        import imageio_ffmpeg  # type: ignore
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:  # noqa: BLE001
        pass
    return shutil.which("ffmpeg")


def _decode_audio_to_16k(path: Path) -> tuple[np.ndarray, bool]:
    """用 ffmpeg 解码为 16 kHz 单声道 float32；返回 (samples, truncated)。"""
    ff = _find_ffmpeg()
    if not ff:
        raise RuntimeError("未找到 FFmpeg，无法解码音频文件")
    cmd = [
        ff, "-v", "error", "-nostdin", "-i", str(path),
        "-vn", "-ac", "1", "-ar", str(SR), "-t", str(LITE_MAX_ANALYSIS_SECONDS),
        "-f", "f32le", "pipe:1",
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    if proc.returncode != 0 or not proc.stdout:
        msg = proc.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise RuntimeError("无法从文件中提取声音（请确认文件包含有效音轨；视频只检测声音，静音视频或加密文件无法分析）：" + (msg[-1] if msg else "FFmpeg 无输出"))
    raw = proc.stdout[: len(proc.stdout) // 4 * 4]
    x = np.frombuffer(raw, dtype="<f4").astype(np.float32)
    x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
    x = np.clip(x, -2.0, 2.0)
    max_samples = LITE_MAX_ANALYSIS_SECONDS * SR
    truncated = len(x) >= max_samples - SR // 2
    return x[:max_samples], truncated


def _fast_curve(audio: np.ndarray) -> list[dict[str, Any]]:
    """对整段音频做 0.75 s 窗快速可疑度曲线（最多 96 个点）。"""
    n = len(audio)
    if n < int(0.25 * SR):
        return []
    dur = n / SR
    hop = max(0.25, dur / max(1, LITE_CURVE_POINTS - 1))
    ts = [0.5]
    t = 0.75
    while t < dur and len(ts) < LITE_CURVE_POINTS:
        ts.append(round(t, 2))
        t += hop
    out: list[dict[str, Any]] = []
    for t in ts:
        end = min(n, max(1, int(round(t * SR))))
        start = max(0, end - LIVE_WINDOW_SAMPLES)
        seg = audio[start:end]
        if len(seg) < int(0.10 * SR):
            continue
        r = analyze_live_window(seg, SR)
        out.append({
            "t": round(min(t, dur), 2),
            "pct": float(r["index"]),
            "active": bool(r["active"]),
            "components": r.get("components", {}),
        })
    return out


def _verdict_for(prob_pct: float) -> dict[str, str]:
    p = float(prob_pct)
    if p >= 70.0:
        return {"key": "high", "label": "高度倾向 AI / 合成", "summary": "双旗舰模型给出较高的 AI 倾向概率，建议结合原文件与上下文复核。"}
    if p >= 50.0:
        return {"key": "elevated", "label": "可疑偏高", "summary": "模型倾向 AI / 合成，但处于临界区间，建议结合原文件与其他证据复核。"}
    if p >= 30.0:
        return {"key": "mid", "label": "证据不足 / 需要人工复核", "summary": "模型未给出明显倾向，单凭本报告不足以判断，建议结合原文件与上下文复核。"}
    return {"key": "low", "label": "更倾向真实录音", "summary": "双旗舰模型更倾向真实录音，但任何检测工具都不能单独证明真人真唱。"}


def _plan_vocal_review(audio: np.ndarray, model_res: dict[str, Any]) -> dict[str, Any]:
    """判断一次上传是否需要额外的歌曲复核（内容为歌曲 / 双模型分歧大 / 更像唱歌）。"""
    levels = model_res.get("model_levels") or {}
    aas = levels.get("aasist4")
    spec = levels.get("spectra")
    if aas is None and model_res.get("aasist4"):
        aas = float(np.mean(model_res["aasist4"]))
    if spec is None and model_res.get("spectra"):
        spec = float(np.mean(model_res["spectra"]))
    disagreement = abs(float(aas) - float(spec)) if (aas is not None and spec is not None) else 0.0
    content = lite_review.classify_content(manager, audio, lock=MODEL_LOCK)
    try:
        hk = classify_singing_speech(audio, SR)
    except Exception:  # noqa: BLE001
        hk = {"active": False, "kind": "unknown", "label": "待识别", "confidence": 0.0, "score": 50.0}
    reasons: list[dict[str, str]] = []
    if content.get("content_type") == "song":
        src = "AST-AudioSet 内容识别" if content.get("source") == "audioset" else "内容识别"
        reasons.append({"key": "content_song", "label": f"{src}判定为歌曲 / 演唱"})
    if disagreement >= LITE_REVIEW_DISAGREEMENT_PCT:
        reasons.append({
            "key": "model_disagreement",
            "label": f"双旗舰在原始混音上分歧较大（AASIST4 {float(aas):.1f}% vs Spectra {float(spec):.1f}%，相差 {disagreement:.1f} 个百分点）",
        })
    if hk.get("active") and hk.get("kind") == "singing" and float(hk.get("confidence") or 0.0) >= LITE_REVIEW_SINGING_MIN_CONF:
        reasons.append({"key": "singing_heuristic", "label": f"轻量声学识别更像唱歌（置信度 {float(hk.get('confidence') or 0.0):.0f}）"})
    # 纯音乐（AST 判定 music）与完整版一致：不按人声歌曲路径复核；除非轻量识别提示确实有歌声
    if content.get("source") == "audioset" and content.get("content_type") == "music":
        reasons = [r for r in reasons if r["key"] == "singing_heuristic"]
    triggered = bool(reasons)
    return {
        "attempted": False,
        "ran": False,
        "triggered": triggered,
        "stage": "pending" if triggered else "skipped",
        "error": "",
        "reason": reasons[0]["key"] if reasons else "not_needed",
        "reason_label": "；".join(r["label"] for r in reasons) if reasons else "未检测到歌曲且双模型分歧不大，按原始混音结果给出",
        "reasons": reasons,
        "content": content,
        "heuristic": {k: hk.get(k) for k in ("active", "kind", "label", "confidence", "score")},
        "disagreement_pct": round(disagreement, 2),
        "mix_levels": {"aasist4": None if aas is None else round(float(aas), 2), "spectra": None if spec is None else round(float(spec), 2)},
    }


def _analysis_result(
    job_id: str,
    filename: str,
    audio: np.ndarray,
    truncated: bool,
    elapsed_s: float,
    *,
    source_path: Path | None = None,
    progress: Any = None,
) -> dict[str, Any]:
    n = len(audio)
    duration_s = round(n / SR, 2)
    starts = _lite_starts(audio)
    windows = slice_windows(audio, starts)
    model_res = _score_window_models(windows)
    fast_curve = _fast_curve(audio)

    # 逐窗快速声学初筛（取每个窗口最后 0.75 s）
    win_fast: list[dict[str, Any]] = []
    for s in starts:
        seg = audio[s + WIN_SAMPLES - LIVE_WINDOW_SAMPLES: s + WIN_SAMPLES]
        fres = analyze_live_window(seg, SR)
        win_fast.append(fres)

    fused = model_res["fused"]
    pa_list = model_res["aasist4"]
    ps_list = model_res["spectra"]
    win_rows: list[dict[str, Any]] = []
    for i, s in enumerate(starts):
        fres = win_fast[i]
        win_rows.append({
            "index": i,
            "start": round(s / SR, 2),
            "end": round((s + WIN_SAMPLES) / SR, 2),
            "p_ai_pct": fused[i],
            "aasist4_pct": pa_list[i] if pa_list is not None else None,
            "spectra_pct": ps_list[i] if ps_list is not None else None,
            "sofia_pct": None,
            "fast_index": float(fres["index"]),
            "fast_active": bool(fres["active"]),
        })
    # 与完整版 _view_summary 一致：先把逐窗融合概率转回对数几率，取均值后再过 sigmoid
    if fused:
        _fp = np.clip(np.asarray(fused, dtype=np.float64) / 100.0, 1e-4, 1.0 - 1e-4)
        _mean_logit = float(np.mean(np.log(_fp / (1.0 - _fp))))
        prob_pct = round(float(100.0 * sigmoid(_mean_logit)), 2)
    else:
        prob_pct = 0.0

    flags: list[str] = []
    if truncated:
        flags.append(f"音频超过 {LITE_MAX_ANALYSIS_SECONDS // 60} 分钟，仅分析前 {LITE_MAX_ANALYSIS_SECONDS // 60} 分钟。")
    if not win_fast or not any(r.get("active") for r in win_fast):
        flags.append("未检测到足够有效声音（可能音量过小或静音），结果仅供参考。")
    if len(starts) < 3:
        flags.append("音频较短（少于约 8 秒），证据有限，建议上传更完整的原文件。")
    if model_res["errors"]:
        flags.append("部分模型不可用：" + "；".join(model_res["errors"].keys()))

    final_levels = dict(model_res["model_levels"])
    review_info: dict[str, Any] = {
        "attempted": False, "ran": False, "triggered": False, "stage": "skipped", "error": "",
        "reason": "not_needed", "reason_label": "音频过短，未做歌曲复核",
    }
    review_weights: dict[str, float] | None = None
    if duration_s >= LITE_REVIEW_MIN_SECONDS:
        review_info = _plan_vocal_review(audio, model_res)
        if review_info.get("triggered"):
            assets = lite_review.review_assets()
            review_info["assets"] = {
                "demucs": bool(assets.get("demucs", {}).get("available")),
                "sofia": bool(assets.get("sofia")),
                "audioset": bool(assets.get("audioset")),
            }
            if source_path is None or not Path(source_path).exists():
                review_info.update({"attempted": True, "ran": False, "stage": "no_source",
                                    "error": "缺少原始上传文件，未执行人声分离复核"})
            elif not assets.get("demucs", {}).get("available"):
                missing = "、".join(assets.get("demucs", {}).get("missing") or ["Demucs"])
                review_info.update({"attempted": True, "ran": False, "stage": "unavailable",
                                    "error": f"缺少 {missing}"})
                flags.append("检测到歌曲/双模型分歧较大，但本机缺少歌曲复核组件（Demucs），当前按原始混音给出结果。")
            else:
                review_info["attempted"] = True
                workdir = LITE_JOBS_DIR / f"{job_id}_review_tmp"

                def _emit_review(ev: dict[str, Any]) -> None:
                    if progress:
                        try:
                            progress(int(ev.get("pct", 40) or 40), "review", str(ev.get("label") or "歌曲复核中…"))
                        except Exception:  # noqa: BLE001
                            pass

                try:
                    if progress:
                        progress(26, "review", "检测到歌曲 / 双模型分歧较大，正在启用人声分离复核…")
                    rv_res = lite_review.review_upload(
                        manager, Path(source_path), audio, starts, model_res, workdir,
                        device=_active_device(), enable_sofia=bool(assets.get("sofia")),
                        score_models_fn=_score_window_models, progress=_emit_review,
                        max_duration=LITE_MAX_ANALYSIS_SECONDS, pct0=30, pct1=68,
                    )
                except Exception as exc:  # noqa: BLE001
                    log.exception("lite vocal review failed")
                    rv_res = {"ran": False, "stage": "exception", "error": f"{type(exc).__name__}: {exc}"}
                finally:
                    try:
                        shutil.rmtree(workdir, ignore_errors=True)
                    except Exception:  # noqa: BLE001
                        pass
                if rv_res.get("ran"):
                    rv = rv_res["review"]
                    review_info.update(rv)
                    final_levels = dict(rv_res.get("levels") or final_levels)
                    review_weights = dict(rv_res.get("weights") or {})
                    prob_pct = float(rv_res["fused_pct"])
                    win_rows = lite_review.build_rows(
                        rv_res["outputs"], starts, lite_review.FUSION_WEIGHTS["song"], win_fast,
                        sr=SR, win_samples=WIN_SAMPLES,
                    )
                    if rv.get("mode") == "single-view-consensus":
                        flags.append("歌曲复核采用分离人声轨结果（单视角一致，需人工复核）。")
                    elif rv.get("mode") == "conflict-consensus":
                        flags.append("歌曲复核两视角冲突，已按完整版保守折中规则给出结果，建议人工复核。")
                else:
                    review_info.update({
                        "attempted": True, "ran": False,
                        "stage": str(rv_res.get("stage") or "failed"),
                        "error": str(rv_res.get("error") or "歌曲复核未完成"),
                    })
                    flags.append(f"歌曲复核未完成（{review_info['error']}），当前按原始混音给出结果。")

    verdict = _verdict_for(prob_pct)
    active_fast = [r for r in win_fast if r.get("active")]
    comp_means: dict[str, float] = {}
    for k in ("hf_damping", "spectral_purity", "periodicity", "prosody_regularity"):
        vals = [float(r.get("components", {}).get(k, 0.0)) for r in active_fast]
        comp_means[k] = round(float(np.mean(vals)), 1) if vals else 0.0
    fast_mean = round(float(np.mean([float(r["index"]) for r in active_fast])), 1) if active_fast else 0.0
    suspicious = sorted([w for w in win_rows if float(w.get("p_ai_pct", 0.0)) >= 60.0], key=lambda w: float(w["p_ai_pct"]), reverse=True)[:5]

    models_out: dict[str, Any] = {
        "aasist4": {"label": "AASIST4", "p_ai_pct": round(float(final_levels.get("aasist4", 0.0)), 2), "available": pa_list is not None or "aasist4" in final_levels},
        "spectra": {"label": "Spectra-AASIST3", "p_ai_pct": round(float(final_levels.get("spectra", 0.0)), 2), "available": ps_list is not None or "spectra" in final_levels},
    }
    if "sofia" in final_levels:
        models_out["sofia"] = {"label": "SOFIA-RawNet2（歌声专项）", "p_ai_pct": round(float(final_levels.get("sofia", 0.0)), 2), "available": True}
    review_used = bool(review_info.get("ran"))
    fused_weights = review_weights if (review_used and review_weights) else {"aasist4": 0.72, "spectra": 0.28}
    disclaimer = (
        "本报告由本地双旗舰语音伪造检测模型与轻量声学初筛生成，仅作统计性取证参考，不构成司法鉴定或公开指控依据；"
        "快速声学初筛是弱线索，不等同于模型 AI 概率。"
        + ("本文件已追加 Demucs 人声分离、SOFIA 歌声专项与双视角复核（仅上传文件按需启用，实时码表不启用人声分离）。" if review_used else "歌曲复核仅在内容识别为歌曲或双模型分歧较大时启用，未启用时按原始混音给出结果。")
    )
    return {
        "job_id": job_id,
        "filename": filename,
        "duration_s": duration_s,
        "analyzed_s": duration_s,
        "sample_rate": SR,
        "truncated": truncated,
        "ai_probability_pct": prob_pct,
        "verdict": verdict,
        "models": models_out,
        "window_count": len(win_rows),
        "windows": win_rows,
        "timeline": fast_curve,
        "fast_summary": {
            "mean_index": fast_mean,
            "active_windows": len(active_fast),
            "components": comp_means,
            "component_labels": FAST_COMPONENT_LABELS,
        },
        "suspicious_windows": suspicious,
        "flags": flags,
        "review": review_info,
        "elapsed_s": round(elapsed_s, 2),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "engine": {
            "version": APP_VERSION,
            "edition": "lite",
            "device": _active_device(),
            "device_label": _active_device_label(),
            "device_pref": _device_pref,
            "gpu": manager.gpu_name if _active_device() in ("cuda", "mps") else "CPU",
            "fused_weights": fused_weights,
            "review_used": review_used,
            "review_mode": review_info.get("mode") or "",
            "review_trigger": review_info.get("reason") or "",
            "window_seconds": round(WIN_SAMPLES / SR, 4),
            "hop_seconds": 1.0,
            "max_windows": LITE_MAX_WINDOWS,
        },
        "disclaimer": disclaimer,
    }


def _lite_starts(audio: np.ndarray) -> list[int]:
    n = len(audio)
    if n <= WIN_SAMPLES:
        return [0]
    hop = SR
    starts = list(range(0, n - WIN_SAMPLES + 1, hop))
    last = n - WIN_SAMPLES
    if starts[-1] != last:
        starts.append(last)
    if len(starts) > LITE_MAX_WINDOWS:
        idx = np.linspace(0, len(starts) - 1, LITE_MAX_WINDOWS).round().astype(int)
        starts = sorted(set(int(starts[i]) for i in idx))
    return starts


# --------------------------------------------------------------------------- #
# 上传文件任务
# --------------------------------------------------------------------------- #
def _sanitize_filename(name: str) -> str:
    base = os.path.basename(name or "audio")
    safe = "".join(ch if (ch.isalnum() or ch in "._- ()[]（）") else "_" for ch in base).strip()
    return (safe or "audio")[:120]


def _update_job(job_id: str, **kw: Any) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if job is not None:
            job.update(kw)


def _run_job(job_id: str, src_path: Path, filename: str) -> None:
    t0 = time.time()
    try:
        _update_job(job_id, status="running", stage="decoding", progress=8, message="正在解码（视频只提取声音，不分析画面）…")
        audio, truncated = _decode_audio_to_16k(src_path)
        if len(audio) < int(0.20 * SR):
            raise RuntimeError("有效音频不足 0.2 秒，请上传更完整的音频/视频文件")
        device_note = _active_device_label()
        _update_job(job_id, stage="models", progress=18, message=f"正在用双旗舰模型推理（{device_note}；首次加载约需数秒到数十秒）…")

        def _job_progress(pct: int, stage: str = "review", message: str = "") -> None:
            _update_job(job_id, stage=stage, progress=max(0, min(99, int(pct))), message=message)

        result = _analysis_result(job_id, filename, audio, truncated, 0.0, source_path=src_path, progress=_job_progress)
        result["elapsed_s"] = round(time.time() - t0, 2)
        _update_job(job_id, status="done", stage="done", progress=100, message="报告已生成", result=result)
        try:
            (LITE_JOBS_DIR / f"{job_id}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001
        log.exception("lite job %s failed", job_id)
        _update_job(job_id, status="error", stage="error", progress=100, message="分析失败", error=str(exc))
    finally:
        try:
            src_path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass


@app.post("/api/lite/analyze")
async def api_lite_analyze(file: UploadFile = File(...)) -> JSONResponse:
    filename = _sanitize_filename(file.filename or "audio")
    job_id = uuid.uuid4().hex[:12]
    suffix = Path(filename).suffix.lower()
    if len(suffix) > 10 or not suffix.startswith("."):
        suffix = ".bin"
    tmp_path = LITE_JOBS_DIR / f"{job_id}.upload{suffix}"
    total = 0
    try:
        with tmp_path.open("wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > LITE_MAX_UPLOAD_BYTES:
                    raise ValueError(f"文件超过 {LITE_MAX_UPLOAD_BYTES // (1024 * 1024)} MB 上限，请压缩或截取后再上传")
                f.write(chunk)
    except Exception as exc:  # noqa: BLE001
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        return JSONResponse({"detail": str(exc)}, status_code=400)
    finally:
        await file.close()
    if total == 0:
        tmp_path.unlink(missing_ok=True)
        return JSONResponse({"detail": "上传文件为空"}, status_code=400)

    with _jobs_lock:
        _jobs[job_id] = {
            "id": job_id, "status": "queued", "stage": "queued", "progress": 0,
            "message": "已接收文件，排队中…", "filename": filename, "file_size": total,
            "created_at": time.time(),
        }
    threading.Thread(target=_run_job, args=(job_id, tmp_path, filename), daemon=True).start()
    return JSONResponse({"job_id": job_id, "status": "queued", "filename": filename, "file_size": total}, status_code=202)


@app.get("/api/lite/jobs/{job_id}")
def api_lite_job(job_id: str) -> JSONResponse:
    with _jobs_lock:
        job = dict(_jobs[job_id]) if job_id in _jobs else None
    if job is None:
        p = LITE_JOBS_DIR / f"{job_id}.json"
        if p.exists():
            try:
                job = {"id": job_id, "status": "done", "stage": "done", "progress": 100, "message": "报告已生成", "result": json.loads(p.read_text(encoding="utf-8"))}
            except Exception:  # noqa: BLE001
                job = None
    if job is None:
        return JSONResponse({"detail": "任务不存在"}, status_code=404)
    return JSONResponse(job)


def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _bar(pct: float, color: str = "#22d3ee") -> str:
    p = max(0.0, min(100.0, float(pct)))
    return f'<div class="bar"><i style="width:{p:.1f}%;background:{color}"></i></div>'


def _render_lite_report_html(r: dict[str, Any]) -> str:
    v = r.get("verdict", {})
    win_rows = r.get("windows", [])
    comps = (r.get("fast_summary") or {}).get("components", {})
    comp_weights = {"hf_damping": 44, "spectral_purity": 26, "periodicity": 20, "prosody_regularity": 10}
    comp_html = ""
    for k, label in FAST_COMPONENT_LABELS.items():
        val = float(comps.get(k, 0.0))
        comp_html += f'<div class="comp"><div class="comp-head"><span>{_esc(label)}</span><b>{val:.0f}</b></div>{_bar(val, "#a78bfa")}<small>权重约 {comp_weights.get(k, 0)}% · 仅弱声学初筛</small></div>'

    def _pct_txt(x: Any) -> str:
        return "—" if x is None else f"{float(x):.1f}%"

    models = r.get("models", {}) or {}
    review = r.get("review") or {}
    review_used = bool(review.get("ran"))
    has_sofia = ("sofia" in models) or any(w.get("sofia_pct") is not None for w in win_rows)
    sofia_th = "<th>SOFIA</th>" if has_sofia else ""
    win_html = ""
    for w in win_rows:
        pa = _pct_txt(w.get("aasist4_pct"))
        ps = _pct_txt(w.get("spectra_pct"))
        sof = f'<td>{_pct_txt(w.get("sofia_pct"))}</td>' if has_sofia else ""
        cls = "hot" if float(w.get("p_ai_pct", 0)) >= 60 else ""
        win_html += (
            f'<tr class="{cls}"><td>{float(w["start"]):.2f}–{float(w["end"]):.2f} s</td><td><b>{float(w["p_ai_pct"]):.1f}%</b></td>'
            f'<td>{pa}</td><td>{ps}</td>{sof}<td>{float(w.get("fast_index", 0)):.0f}</td></tr>'
        )
    flags_html = "".join(f"<li>{_esc(x)}</li>" for x in (r.get("flags") or [])) or "<li>无</li>"

    model_html = ""
    for key, label in (("aasist4", "AASIST4"), ("spectra", "Spectra-AASIST3"), ("sofia", "SOFIA-RawNet2（歌声专项）")):
        m = models.get(key)
        if not m:
            continue
        if m.get("available"):
            model_html += f'<div class="model-row"><span>{_esc(label)}</span><b>{float(m.get("p_ai_pct", 0)):.1f}%</b>{_bar(m.get("p_ai_pct", 0), "#34d399")}</div>'
        else:
            model_html += f'<div class="model-row"><span>{_esc(label)}</span><b>不可用</b></div>'

    # 歌曲复核区块：触发原因 + 两个视角（原始混音 / 分离人声轨）对照
    review_html = ""
    if review:
        rv_views = review.get("views") or {}
        rows_view = ""
        for key, fallback in (("mix", "原始混音"), ("vocals", "分离人声轨")):
            vd = rv_views.get(key) or {}
            if not vd:
                continue
            vm = vd.get("models") or {}
            adopted = ""
            if review_used and review.get("mode") == "single-view-consensus" and key == "vocals":
                adopted = " <span class=\"badge\">本次采用</span>"
            elif review_used and review.get("mode") == "envelope" and key == "vocals":
                adopted = " <span class=\"badge\">参与包络合并</span>"
            rows_view += (
                f'<tr><td>{_esc(vd.get("label") or fallback)}{adopted}</td>'
                f'<td><b>{_pct_txt(vd.get("fused_p_ai_pct"))}</b></td>'
                f'<td>{_pct_txt((vm.get("aasist4") or {}).get("p_fake_pct"))}</td>'
                f'<td>{_pct_txt((vm.get("spectra") or {}).get("p_fake_pct"))}</td>'
                f'<td>{_pct_txt((vm.get("sofia") or {}).get("p_fake_pct"))}</td></tr>'
            )
        if review_used:
            status = f"已启用 · 本次采用：{_esc(review.get('chosen_label') or '')}（{_esc(review.get('mode_label') or '')}）"
        elif review.get("attempted"):
            status = f"未完成：{_esc(review.get('error') or '未知原因')}（当前按原始混音给出结果）"
        elif review.get("triggered"):
            status = "已触发，等待执行"
        else:
            status = "未启用（按原始混音给出结果）"
        accomp = review.get("accompaniment") or {}
        accomp_txt = ""
        if review_used and accomp.get("available"):
            accomp_txt = f"<p style=\"margin:8px 0 0\">伴奏能量估计：<b>{_esc(accomp.get('label') or '')}</b>{('（约 ' + f'{float(accomp.get("accompaniment_ratio_pct")):.1f}%') if accomp.get('accompaniment_ratio_pct') is not None else ''}）。{_esc(accomp.get('note') or '')}</p>"
        review_html = (
            "<h2>歌曲复核（按需启用：Demucs 人声分离 + SOFIA + 双视角）</h2>"
            f"<div class=\"note\"><b>触发：</b>{_esc(review.get('reason_label') or '未触发')}<br><b>状态：</b>{status}"
            + (f"<br><b>双视角结论：</b>{_esc(review.get('note') or '')}" if review_used and review.get('note') else "")
            + accomp_txt
            + "</div>"
            + (f"<table style=\"margin-top:10px\"><thead><tr><th>视角</th><th>视角融合</th><th>AASIST4</th><th>Spectra</th><th>SOFIA</th></tr></thead><tbody>{rows_view}</tbody></table>" if rows_view else "")
        )

    weights = (r.get("engine") or {}).get("fused_weights") or {"aasist4": 0.72, "spectra": 0.28}
    w_labels = {"aasist4": "AASIST4", "spectra": "Spectra-AASIST3", "sofia": "SOFIA"}
    weights_txt = " + ".join(f"{w_labels.get(k, k)}（权重 {float(w) * 100:.0f}%）" for k, w in weights.items() if float(w) > 0)
    if review_used:
        method_line = (
            f"歌曲复核权重：{weights_txt}；未分离混音与分离人声轨分别打分后，按完整版双视角规则仲裁"
            f"（门槛 {float(review.get('gate_threshold_pct') or 55):.0f}%、单视角一致 / 主模型+歌声专项 / 冲突保守折中）。"
        )
        hero_small = _esc((review.get("chosen_label") or "歌曲复核") + " · 融合 AI 倾向概率")
    else:
        method_line = "双旗舰模型：AASIST4（权重 0.72）+ Spectra-AASIST3（权重 0.28）；逐窗校准概率取对数几率加权，整段为各窗融合对数几率的均值再过 sigmoid（与完整版语音融合口径一致）。"
        hero_small = "双旗舰融合 AI 倾向概率（原始混音）"
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>声鉴 VoiceTrace 极速轻量版 · 音频检测报告</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;padding:28px;background:#f8fafc;color:#0f172a;font:14px/1.65 "Microsoft YaHei UI","Segoe UI",sans-serif}}
.wrap{{max-width:920px;margin:0 auto;background:#fff;border:1px solid #e2e8f0;border-radius:16px;padding:28px 32px}}
h1{{font-size:22px;margin:0 0 4px}}h2{{font-size:16px;margin:24px 0 10px;border-left:4px solid #14b8a6;padding-left:8px}}
.meta{{color:#64748b;font-size:12px;margin-bottom:18px}}.hero{{display:flex;gap:20px;align-items:center;padding:18px 20px;background:#f0fdfa;border:1px solid #99f6e4;border-radius:12px}}
.hero .big{{font-size:42px;font-weight:800;color:#0f766e;line-height:1}}.hero small{{color:#475569}}
.badge{{display:inline-block;padding:4px 10px;border-radius:99px;background:#ccfbf1;color:#0f766e;font-weight:700;font-size:13px}}
.model-row{{display:grid;grid-template-columns:190px 74px 1fr;gap:10px;align-items:center;margin:8px 0}}
.bar{{height:8px;background:#e2e8f0;border-radius:99px;overflow:hidden}}.bar i{{display:block;height:100%;border-radius:99px}}
.comp{{margin:10px 0}}.comp-head{{display:flex;justify-content:space-between;font-size:13px}}.comp small{{color:#94a3b8;font-size:11px}}
table{{width:100%;border-collapse:collapse;font-size:13px}}th,td{{border-bottom:1px solid #e2e8f0;padding:7px 8px;text-align:left}}th{{background:#f8fafc;color:#475569}}
tr.hot td{{background:#fff1f2}}ul{{margin:8px 0;padding-left:22px;color:#334155}}.note{{background:#f8fafc;border-radius:10px;padding:12px 14px;color:#475569;font-size:12.5px}}
@media print{{body{{background:#fff;padding:0}}.wrap{{border:0;padding:0}}}}
</style></head><body><div class="wrap">
<h1>声鉴 VoiceTrace 极速轻量版 · 音频检测报告</h1>
<div class="meta">文件：{_esc(r.get("filename"))} ｜ 时长：{float(r.get("duration_s", 0)):.2f} s ｜ 采样率：16 kHz 单声道 ｜ 生成时间：{_esc(r.get("created_at"))} ｜ v{_esc((r.get("engine") or {}).get("version", APP_VERSION))} · {_esc((r.get("engine") or {}).get("gpu", ""))}</div>
<div class="hero"><div><div class="big">{float(r.get("ai_probability_pct", 0)):.1f}%</div><small>{hero_small}</small></div><div><div class="badge">{_esc(v.get("label"))}</div><p style="margin:8px 0 0">{_esc(v.get("summary"))}</p></div></div>
<h2>模型分量</h2>{model_html}
{review_html}
<h2>快速声学初筛（弱线索，仅作辅助）</h2><div class="note">平均可疑度 <b>{float((r.get("fast_summary") or {}).get("mean_index", 0)):.1f}</b> / 100 · 有效窗口 {(r.get("fast_summary") or {}).get("active_windows", 0)} 个。快速初筛只是 0.75 s 短窗声学统计，不等同于模型 AI 概率。</div>{comp_html}
<h2>逐窗结果（{len(win_rows)} 个 4.04 s 窗口）</h2>
<table><thead><tr><th>时间范围</th><th>融合 AI 倾向</th><th>AASIST4</th><th>Spectra</th>{sofia_th}<th>快速初筛</th></tr></thead><tbody>{win_html}</tbody></table>
<h2>提示</h2><ul>{flags_html}</ul>
<h2>方法与局限</h2><div class="note">{_esc(r.get("disclaimer"))}<br>{method_line}音频最长分析前 {LITE_MAX_ANALYSIS_SECONDS // 60} 分钟、最多 {LITE_MAX_WINDOWS} 个窗口（长音频均匀抽样）；上传的视频只提取声音检测，不分析画面；实时码表不做人声分离；轻量版不含修音 / 画面 / 同曲鉴定模块，不能替代完整版取证。</div>
</div></body></html>"""


@app.get("/api/lite/jobs/{job_id}/report.html", response_model=None)
def api_lite_report_html(job_id: str):
    with _jobs_lock:
        job = dict(_jobs[job_id]) if job_id in _jobs else None
    if job is None:
        p = LITE_JOBS_DIR / f"{job_id}.json"
        if p.exists():
            try:
                result = json.loads(p.read_text(encoding="utf-8"))
                job = {"status": "done", "result": result}
            except Exception:  # noqa: BLE001
                job = None
    if not job or job.get("status") != "done" or not job.get("result"):
        return JSONResponse({"detail": "报告尚未生成"}, status_code=404)
    return HTMLResponse(_render_lite_report_html(job["result"]))


# --------------------------------------------------------------------------- #
# v1.45 检测更新与自动更新（与完整版共用 core.updater）
# --------------------------------------------------------------------------- #
@app.get("/api/update/status")
def update_status():
    """轻量轮询：返回当前/最新版本、安装形态、自动更新设置与安装进度。"""
    return vt_updater.status(ROOT, APP_VERSION)


@app.post("/api/update/check")
def update_check():
    """主动向 Gitee / GitHub 检查最新 Release（带缓存与超时回退）。"""
    return vt_updater.check_for_update(ROOT, APP_VERSION, force=True)


@app.post("/api/update/apply")
async def update_apply(request: Request):
    """一键下载、校验并覆盖为最新版，随后自动重启启动器与极速版引擎。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    target = str((body or {}).get("version") or "").strip() if isinstance(body, dict) else ""
    if not _system_idle_for_update():
        raise HTTPException(409, "当前有实时检测或文件鉴定正在进行，请先停止后再更新")
    try:
        port = int(request.url.port or LITE_PORT)
    except Exception:  # noqa: BLE001
        port = LITE_PORT
    try:
        res = await asyncio.to_thread(
            vt_updater.apply_update,
            ROOT,
            APP_VERSION,
            port,
            target or None,
            "manual",
            True,
        )
    except UpdateError as e:
        raise HTTPException(400, str(e)) from e
    log.info("lite update applied via API: %s", res)
    return res


@app.post("/api/update/settings")
async def update_settings(request: Request):
    """开关「启动时自动检查并自动安装更新」。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    updates: dict[str, Any] = {}
    if isinstance(body, dict) and "auto_update" in body:
        updates["auto_update"] = bool(body.get("auto_update"))
    settings = vt_updater.save_settings(ROOT, updates)
    return {"ok": True, "settings": settings, "install": vt_updater.detect_install_mode(ROOT)}


# --------------------------------------------------------------------------- #
# 按应用监听声音（Windows 进程回环：不需要安装虚拟声卡）
# --------------------------------------------------------------------------- #
@app.get("/api/audio/apps")
def api_audio_apps():
    return JSONResponse(_list_audio_apps())


@app.websocket("/ws/app-audio")
async def ws_app_audio(ws: WebSocket, pid: int = 0):
    await ws.accept()
    await _serve_app_audio_ws(ws, int(pid or 0))


# --------------------------------------------------------------------------- #
# 实时麦克风 / 虚拟跳线 WebSocket（速度优先 + 双旗舰后台复核）
# --------------------------------------------------------------------------- #
@app.websocket("/ws/mic")
async def ws_mic(ws: WebSocket):
    global _LIVE_WS_COUNT
    await ws.accept()
    with _LIVE_WS_LOCK:
        _LIVE_WS_COUNT += 1
    send_lock = asyncio.Lock()

    async def send_safe(payload: dict[str, Any]) -> None:
        try:
            async with send_lock:
                await ws.send_json(payload)
        except Exception as exc:  # noqa: BLE001
            log.debug("lite ws_mic send skipped: %s", exc)

    _cleanup_old_live_sessions()
    session_id = uuid.uuid4().hex[:12]
    session_dir = LITE_LIVE_DIR / session_id
    session_dir.mkdir(parents=True, exist_ok=True)

    rolling = np.zeros(0, dtype=np.float32)
    total_samples = 0
    fast_scored = 0
    samples_since_fast = 0
    fast_ema: float | None = None
    model_scored = 0
    samples_since_model = 0
    model_busy = False
    model_task: asyncio.Task[Any] | None = None
    stabilizer = LiveScoreStabilizer()
    context_ring = np.zeros(0, dtype=np.float32)
    sep_ready = live_separation_ready(_active_device())
    live_sep_enabled = bool(sep_ready.get("available"))
    live_sep_device = str(sep_ready.get("device") or _active_device())
    warm_task: asyncio.Task[Any] | None = None
    separation_warned = False
    last_window_end_sample = 0
    kind_updates = 0
    samples_since_kind = 0
    closing = False
    counts = {"real": 0, "fake": 0, "total": 0, "ignored": 0}
    recent_kind: dict[str, Any] = {
        "active": False, "kind": "unknown", "label": "待识别", "short_label": "待识别",
        "confidence": 0.0, "score": 50.0,
    }

    def _kind_public(k: dict[str, Any]) -> dict[str, Any]:
        return {
            "active": bool(k.get("active")),
            "kind": k.get("kind") or "unknown",
            "label": k.get("label") or "待识别",
            "confidence": round(float(k.get("confidence") or 0.0), 1),
            "score": round(float(k.get("score") or 50.0), 1),
        }

    async def run_model_window(
        window: np.ndarray,
        clip_audio: np.ndarray,
        start_t: float,
        end_t: float,
        idx: int,
        fast_pct: float | None,
        fast_active: bool,
        context: np.ndarray | None = None,
        partial: bool = False,
    ) -> None:
        nonlocal model_busy, live_sep_enabled, warm_task, separation_warned
        t0 = time.time()
        try:
            try:
                raw_kind = await asyncio.to_thread(classify_singing_speech, window, SR)
            except Exception as exc:  # noqa: BLE001
                log.debug("lite live kind precheck failed: %s", exc)
                raw_kind = {"active": False, "kind": "unknown", "label": "待识别", "short_label": "待识别",
                            "confidence": 0.0, "score": 50.0, "features": {}}
            active, inactive_reason = assess_vocal_activity(window, raw_kind)
            if not active:
                stab = stabilizer.update(None, active=False)
                counts["ignored"] += 1
                ev = {
                    "index": idx,
                    "start": round(max(0.0, float(start_t)), 2),
                    "end": round(end_t, 2),
                    "p_ai": round(float(stab["p_ai"]), 2),
                    "p_window": None,
                    "active": False,
                    "hold": bool(stab["hold"]),
                    "alarm": bool(stab["alarm"]),
                    "score_windows": int(stab["score_windows"]),
                    "models": {},
                    "latency_ms": round((time.time() - t0) * 1000),
                    "fast_pct": round(float(fast_pct), 1) if fast_pct is not None else None,
                    "fast_active": bool(fast_active),
                    "source": "flagship",
                    "session_id": session_id,
                    "partial": bool(partial),
                    "separated": False,
                    "separation_ms": 0.0,
                    "vocal_share": None,
                    "inactive_reason": inactive_reason,
                    "kind": _kind_public(raw_kind),
                    "record": None,
                }
                await send_safe({"type": "mic_window", **ev})
                return
            if live_sep_enabled and warm_task is not None:
                try:
                    wr = await warm_task
                except Exception as exc:  # noqa: BLE001
                    wr = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
                warm_task = None
                if not wr.get("available"):
                    live_sep_enabled = False
                    if not separation_warned:
                        separation_warned = True
                        await send_safe({"type": "mic_error", "fatal": False, "message": f"实时人声分离不可用，已回退原始混音复核：{wr.get('reason') or '未知原因'}"})
            use_sep = bool(live_sep_enabled and not partial)
            res = await asyncio.to_thread(_evaluate_live_window, window, clip_audio, context, live_sep_device, use_sep)
            if use_sep and not res.get("separated"):
                live_sep_enabled = False
                if not separation_warned:
                    separation_warned = True
                    await send_safe({"type": "mic_error", "fatal": False, "message": f"实时人声分离失败，已回退原始混音复核：{res.get('separation_reason') or '未知原因'}"})
            kind = res.get("kind") or raw_kind
            if not kind.get("active"):
                stab = stabilizer.update(None, active=False)
                counts["ignored"] += 1
                ev = {
                    "index": idx,
                    "start": round(max(0.0, float(start_t)), 2),
                    "end": round(end_t, 2),
                    "p_ai": round(float(stab["p_ai"]), 2),
                    "p_window": None,
                    "active": False,
                    "hold": bool(stab["hold"]),
                    "alarm": bool(stab["alarm"]),
                    "score_windows": int(stab["score_windows"]),
                    "models": res.get("models", {}),
                    "latency_ms": round((time.time() - t0) * 1000),
                    "fast_pct": round(float(fast_pct), 1) if fast_pct is not None else None,
                    "fast_active": bool(fast_active),
                    "source": "flagship",
                    "session_id": session_id,
                    "partial": bool(partial),
                    "separated": bool(res.get("separated")),
                    "separation_ms": round(float(res.get("separation_ms") or 0.0), 1),
                    "vocal_share": res.get("vocal_share"),
                    "inactive_reason": str(kind.get("label") or "未检测到有效人声"),
                    "kind": _kind_public(kind),
                    "record": None,
                }
                recent_kind.update(_kind_public(kind))
                await send_safe({"type": "mic_window", **ev})
                return
            p_window = float(res.get("p_window", res["p_ai"]))
            stab = stabilizer.update(p_window, active=True)
            p_ai = float(stab["p_ai"])
            record: dict[str, Any] | None = None
            actual_len = int(len(clip_audio))
            clip_duration = actual_len / SR
            if actual_len > 0:
                clip_name = f"w_{idx:04d}.wav"
                clip_path = session_dir / clip_name
                try:
                    await asyncio.to_thread(_write_wav_pcm16, clip_path, clip_audio, SR)
                except Exception as exc:  # noqa: BLE001
                    log.warning("lite live clip save failed: %s", exc)
                    clip_path = None  # type: ignore[assignment]
                if clip_path is not None:
                    group = _live_record_group(p_ai)
                    verdict = _verdict_for(p_ai)
                    record = {
                        "id": idx,
                        "session_id": session_id,
                        "group": group,
                        "kind": kind.get("kind") or "speech",
                        "kind_label": kind.get("label") or ("唱歌" if kind.get("kind") == "singing" else "说话"),
                        "kind_confidence": round(float(kind.get("confidence") or 0.0), 1),
                        "kind_score": round(float(kind.get("score") or 50.0), 1),
                        "url": f"/api/lite/live/{session_id}/clips/{clip_name}",
                        "start": round(max(0.0, float(start_t)), 2),
                        "end": round(max(0.0, float(start_t) + clip_duration), 2),
                        "window_end": round(float(end_t), 2),
                        "duration_s": round(clip_duration, 2),
                        "partial": bool(partial),
                        "p_ai": round(p_ai, 2),
                        "p_window": round(p_window, 2),
                        "alarm": bool(stab["alarm"]),
                        "separated": bool(res.get("separated")),
                        "separation_ms": round(float(res.get("separation_ms") or 0.0), 1),
                        "models": res.get("models", {}),
                        "verdict_key": verdict["key"],
                        "verdict_label": verdict["label"],
                        "recorded_at": datetime.now().strftime("%H:%M:%S"),
                    }
                    counts[group] += 1
                    counts["total"] += 1
            ev = {
                "index": idx,
                "start": round(max(0.0, start_t), 2),
                "end": round(end_t, 2),
                "p_ai": round(p_ai, 2),
                "p_window": round(p_window, 2),
                "active": True,
                "hold": False,
                "alarm": bool(stab["alarm"]),
                "score_windows": int(stab["score_windows"]),
                "models": res.get("models", {}),
                "latency_ms": round((time.time() - t0) * 1000),
                "fast_pct": round(float(fast_pct), 1) if fast_pct is not None else None,
                "fast_active": bool(fast_active),
                "source": "flagship",
                "session_id": session_id,
                "partial": bool(partial),
                "separated": bool(res.get("separated")),
                "separation_ms": round(float(res.get("separation_ms") or 0.0), 1),
                "vocal_share": res.get("vocal_share"),
                "inactive_reason": "",
                "kind": _kind_public(kind),
                "record": record,
            }
            recent_kind.update(_kind_public(kind))
            await send_safe({"type": "mic_window", **ev})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("lite mic flagship window failed: %s", exc)
            await send_safe({"type": "mic_error", "fatal": False, "message": f"旗舰模型复核暂时失败，将在下一窗口自动重试：{exc}"})
        finally:
            model_busy = False

    async def cancel_model_tasks() -> None:
        nonlocal model_busy, model_task
        task = model_task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        model_task = None
        model_busy = False

    async def schedule_model_window(
        window: np.ndarray,
        clip_audio: np.ndarray,
        start_t: float,
        partial: bool = False,
        context: np.ndarray | None = None,
    ) -> bool:
        nonlocal model_busy, model_scored, model_task
        if model_busy:
            return False
        model_scored += 1
        idx_now = model_scored - 1
        model_busy = True
        end_t = start_t + len(window) / SR
        model_task = asyncio.create_task(run_model_window(
            window.copy(), clip_audio.copy(), start_t, end_t, idx_now,
            fast_ema if fast_ema is not None else 0.0,
            bool(fast_ema is not None and fast_ema > 0.0),
            context.copy() if context is not None else window.copy(),
            partial,
        ))
        return True

    async def finish_session(reason: str = "user") -> None:
        nonlocal closing, model_busy, model_scored, last_window_end_sample
        if closing:
            return
        closing = True
        task = model_task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=45.0)
            except asyncio.TimeoutError:
                await cancel_model_tasks()
            except Exception:  # noqa: BLE001
                pass
        # 收起尾：把停止前尚未复核的新增声音补成一窗（若新增不足 0.75 s 则不重复打分）
        extra = total_samples - last_window_end_sample
        if total_samples > 0 and not model_busy:
            if model_scored == 0:
                if total_samples >= int(LITE_LIVE_MIN_PARTIAL_SECONDS * SR):
                    actual = rolling[:total_samples].copy()
                    if len(actual) >= WIN_SAMPLES:
                        window = actual[-WIN_SAMPLES:].copy()
                        start_t = (total_samples - WIN_SAMPLES) / SR
                        partial = False
                    else:
                        reps = WIN_SAMPLES // max(len(actual), 1) + 1
                        window = np.tile(actual, reps)[:WIN_SAMPLES].astype(np.float32)
                        start_t = 0.0
                        partial = True
                    if await schedule_model_window(window, actual, start_t, partial, context_ring):
                        last_window_end_sample = total_samples
                        await model_task  # type: ignore[misc]
            elif extra >= int(LITE_LIVE_FINAL_MIN_NEW_SECONDS * SR) and total_samples >= WIN_SAMPLES:
                window = rolling[-WIN_SAMPLES:].copy()
                start_t = (total_samples - WIN_SAMPLES) / SR
                if await schedule_model_window(window, window, start_t, False, context_ring):
                    last_window_end_sample = total_samples
                    await model_task  # type: ignore[misc]
        summary = {
            "duration_s": round(total_samples / SR, 2),
            "real": counts["real"],
            "fake": counts["fake"],
            "total": counts["total"],
            "ignored": counts["ignored"],
        }
        await send_safe({
            "type": "mic_stopped",
            "reason": reason,
            "session_id": session_id,
            "summary": summary,
            "counts": {k: counts[k] for k in ("real", "fake", "total")},
        })

    try:
        if live_sep_enabled:
            warm_task = asyncio.create_task(asyncio.to_thread(warm_live_separator, live_sep_device))
        await send_safe({
            "type": "mic_ready", "sample_rate": SR,
            "window_seconds": WIN_SAMPLES / SR, "hop_seconds": LITE_MODEL_HOP_SECONDS,
            "mode": "speedometer",
            "session_id": session_id,
            "fake_threshold_pct": LITE_FAKE_THRESHOLD,
            "max_seconds": LITE_WS_MAX_SECONDS,
            "fast_window_ms": int(LIVE_WINDOW_SAMPLES / LIVE_SR * 1000),
            "fast_hop_ms": int(LIVE_HOP_SAMPLES / LIVE_SR * 1000),
            "fast_first_ms": int(LIVE_FIRST_SCORE_SAMPLES / LIVE_SR * 1000),
            "model_hop_seconds": LITE_MODEL_HOP_SECONDS,
            "live_separation": bool(live_sep_enabled),
            "live_separation_device": live_sep_device if live_sep_enabled else "",
            "separation_context_seconds": LIVE_SEPARATION_CONTEXT_SECONDS,
            "stabilize_windows": LIVE_STABLE_WINDOW_COUNT,
            "alarm_on_pct": LIVE_ALARM_ON_PCT,
            "alarm_off_pct": LIVE_ALARM_OFF_PCT,
        })
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                raw = msg["bytes"]
                if len(raw) < 4:
                    continue
                raw = raw[: len(raw) // 4 * 4]
                x = np.frombuffer(raw, dtype="<f4").astype(np.float32)
                if not np.isfinite(x).all():
                    x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
                x = np.clip(x, -2.0, 2.0)
                total_samples += len(x)
                rolling = np.concatenate([rolling, x]) if len(rolling) else x.copy()
                context_ring = np.concatenate([context_ring, x]) if len(context_ring) else x.copy()
                if len(context_ring) > LIVE_SEPARATION_CONTEXT_SAMPLES:
                    context_ring = context_ring[-LIVE_SEPARATION_CONTEXT_SAMPLES:].copy()
                samples_since_fast += len(x)
                samples_since_model += len(x)
                samples_since_kind += len(x)

                # ---- 1) 速度优先：0.5 s 起每 0.25 s 一次轻量声学可疑度 ----
                if total_samples >= LIVE_FIRST_SCORE_SAMPLES and (fast_scored == 0 or samples_since_fast >= LIVE_HOP_SAMPLES):
                    t_fast = time.perf_counter()
                    fw = rolling[-min(len(rolling), LIVE_WINDOW_SAMPLES):].copy()
                    fres = analyze_live_window(fw, LIVE_SR)
                    fast_latency = (time.perf_counter() - t_fast) * 1000.0
                    if fres["active"]:
                        raw_idx = float(fres["index"])
                        alpha = 0.68 if (fast_ema is None or raw_idx >= fast_ema) else 0.25
                        fast_ema = raw_idx if fast_ema is None else fast_ema + alpha * (raw_idx - fast_ema)
                        fast_pct = round(float(fast_ema), 1)
                    else:
                        fast_ema = 0.0
                        fast_pct = 0.0
                    lvl_key, lvl_label = live_level(float(fast_pct))
                    await send_safe({
                        "type": "mic_fast", "seq": fast_scored, "t": round(total_samples / SR, 2),
                        "pct": fast_pct, "raw_pct": round(float(fres["index"]), 1),
                        "active": bool(fres["active"]), "voiced": bool(fres.get("voiced", False)),
                        "level": lvl_key, "label": lvl_label, "rms_db": fres.get("rms_db"),
                        "components": fres.get("components", {}), "features": fres.get("features", {}),
                        "latency_ms": round(fast_latency, 1), "source": "acoustic_fast",
                    })
                    fast_scored += 1
                    samples_since_fast = 0

                # ---- 1.5) 自动识别当前更像唱歌还是说话（约 5 ms，每 1.5 s 更新标签） ----
                if total_samples >= int(1.5 * SR) and (kind_updates == 0 or samples_since_kind >= int(1.5 * SR)):
                    try:
                        seg_kind = rolling[-min(len(rolling), WIN_SAMPLES):].copy()
                        kres = await asyncio.to_thread(classify_singing_speech, seg_kind, SR)
                    except Exception as exc:  # noqa: BLE001
                        log.debug("lite kind update failed: %s", exc)
                        kres = {"active": False, "kind": "unknown", "label": "待识别", "confidence": 0.0, "score": 50.0}
                    recent_kind.update(_kind_public(kres))
                    await send_safe({"type": "mic_kind", "t": round(total_samples / SR, 2), **_kind_public(kres)})
                    kind_updates += 1
                    samples_since_kind = 0

                # ---- 2) 双旗舰后台复核：每 1.5 s 一窗；有本人声才保存切片入表单 ----
                if len(rolling) >= WIN_SAMPLES and (model_scored == 0 or samples_since_model >= int(LITE_MODEL_HOP_SECONDS * SR)) and not model_busy:
                    if model_scored == 0:
                        window = rolling[:WIN_SAMPLES].copy()
                        start_t = 0.0
                        window_end_sample = WIN_SAMPLES
                        sched_ctx = context_ring[:WIN_SAMPLES].copy() if len(context_ring) >= WIN_SAMPLES else context_ring.copy()
                    else:
                        window = rolling[-WIN_SAMPLES:].copy()
                        start_t = max(0.0, (total_samples - WIN_SAMPLES) / SR)
                        window_end_sample = total_samples
                        sched_ctx = context_ring.copy()
                    last_window_end_sample = window_end_sample
                    if await schedule_model_window(window, window, start_t, False, sched_ctx):
                        samples_since_model = 0
                        rolling = rolling[-WIN_SAMPLES:].copy()

                if total_samples > LITE_WS_MAX_SECONDS * SR and not closing:
                    await send_safe({
                        "type": "mic_error", "fatal": False, "limit": True,
                        "message": "单次实时检测最长 15 分钟，正在自动关闭检测并保存本次切片…",
                    })
                    await finish_session("limit")
                    break
            elif msg.get("text"):
                try:
                    cmd = json.loads(msg["text"])
                except Exception:  # noqa: BLE001
                    cmd = {"type": msg["text"]}
                typ = cmd.get("type")
                if typ == "ping":
                    await send_safe({"type": "pong"})
                elif typ == "reset":
                    await cancel_model_tasks()
                    session_id = uuid.uuid4().hex[:12]
                    session_dir = LITE_LIVE_DIR / session_id
                    session_dir.mkdir(parents=True, exist_ok=True)
                    rolling = np.zeros(0, dtype=np.float32)
                    context_ring = np.zeros(0, dtype=np.float32)
                    stabilizer.reset()
                    total_samples = 0
                    fast_scored = 0
                    samples_since_fast = 0
                    fast_ema = None
                    model_scored = 0
                    samples_since_model = 0
                    last_window_end_sample = 0
                    kind_updates = 0
                    samples_since_kind = 0
                    counts = {"real": 0, "fake": 0, "total": 0, "ignored": 0}
                    recent_kind.update({"active": False, "kind": "unknown", "label": "待识别", "confidence": 0.0, "score": 50.0})
                    await send_safe({"type": "mic_reset", "session_id": session_id})
                elif typ == "stop":
                    await finish_session("user")
                    break
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        log.warning("lite ws_mic error: %s", exc)
    finally:
        await cancel_model_tasks()
        with _LIVE_WS_LOCK:
            _LIVE_WS_COUNT = max(0, _LIVE_WS_COUNT - 1)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("lite_app:app", host="127.0.0.1", port=LITE_PORT, log_level="info")