"""歌曲/歌声专项：Demucs 人声分离 + （可选）SOFIA RawNet2 合成歌声检测。"""
from __future__ import annotations

import importlib.util
import logging
import os
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
import torch

from . import device as device_utils
from .audio_io import decode_audio
from .config import CACHE_DIR, MODELS_DIR, SR

log = logging.getLogger("voicetrace.singing")

os.environ.setdefault("TORCH_HOME", str(CACHE_DIR / "torch"))

_DEMUCS = None
_DEMUCS_DEVICE: str | None = None
_DEMUCS_LOCK = threading.Lock()
_SOFIA = None
_SOFIA_TRIED = False
_SOFIA_LOCK = threading.Lock()


def demucs_status() -> dict[str, Any]:
    """检查本机是否已具备 Demucs 人声分离所需的 Python 模块与本地权重（不触发下载）。"""
    has_module = False
    try:
        has_module = importlib.util.find_spec("demucs") is not None
    except Exception:  # noqa: BLE001
        has_module = False
    repo = CACHE_DIR / "demucs_repo"
    has_yaml = (repo / "htdemucs.yaml").exists()
    has_weights = any(repo.glob("*.th")) if repo.exists() else False
    missing: list[str] = []
    if not has_module:
        missing.append("Python 模块 demucs")
    if not has_yaml or not has_weights:
        missing.append("Demucs htdemucs 权重（.cache/demucs_repo）")
    return {
        "available": not missing,
        "module": has_module,
        "weights": bool(has_yaml and has_weights),
        "missing": missing,
    }


# --------------------------------------------------------------------------- #
# Demucs htdemucs 人声分离
# --------------------------------------------------------------------------- #
def _get_demucs(device: str | None = None, allow_cpu_fallback: bool = True):
    global _DEMUCS, _DEMUCS_DEVICE
    raw = str(device or "").strip().lower()
    if raw.startswith("cuda"):
        target = "cuda" if torch.cuda.is_available() else "cpu"
    elif raw.startswith("mps"):
        target = "mps" if device_utils.mps_available(torch) else "cpu"
    elif raw == "cpu":
        target = "cpu"
    else:
        target = device_utils.resolve_device("auto", torch)
    if _DEMUCS is not None and _DEMUCS_DEVICE == target:
        return _DEMUCS
    os.environ.setdefault("TORCH_HOME", str(CACHE_DIR / "torch"))
    from demucs.api import Separator
    repo = CACHE_DIR / "demucs_repo"
    # 其他模型加载器（如 bf16 画面模型 / transformers）可能改动全局默认 dtype；Demucs 必须在
    # float32 下重建并推理，否则会报 “Input type (float) and bias type (BFloat16) should be the same”
    # 并被误判为“人声分离不可用”，导致歌曲直接走混音路径、伴奏能量提示也丢失。
    prev_dtype = torch.get_default_dtype()
    try:
        torch.set_default_dtype(torch.float32)
        _DEMUCS = Separator(model="htdemucs", repo=repo if (repo / "htdemucs.yaml").exists() else None,
                            device=target, shifts=1, overlap=0.25, split=True, progress=False)
    except Exception:
        if target == "cpu" or not allow_cpu_fallback:
            raise
        log.warning("Demucs 在 %s 上初始化失败，回退 CPU 重试", target, exc_info=True)
        target = "cpu"
        _DEMUCS = Separator(model="htdemucs", repo=repo if (repo / "htdemucs.yaml").exists() else None,
                            device=target, shifts=1, overlap=0.25, split=True, progress=False)
    finally:
        torch.set_default_dtype(prev_dtype)
    try:
        _DEMUCS.model.to(dtype=torch.float32)
    except Exception:  # noqa: BLE001
        log.warning("demucs model float32 cast skipped", exc_info=True)
    _DEMUCS_DEVICE = target
    return _DEMUCS


# --------------------------------------------------------------------------- #
# 无伴奏 / 清唱提示（仅说明，不参与任何评分）
# --------------------------------------------------------------------------- #
def estimate_accompaniment_ratio(mix: np.ndarray, vocals: np.ndarray) -> float | None:
    """用分离前后能量估计伴奏占比（0=只有人声，1=几乎全是伴奏）。

    这是 Demucs 能量代理，不是音乐检测或音源识别：分离误差、混响、和声、
    重编码都会影响结果，仅用于提醒“清唱/无伴奏不等于真唱”。
    """
    try:
        mix_a = np.asarray(mix, dtype=np.float64).reshape(-1)
        voc_a = np.asarray(vocals, dtype=np.float64).reshape(-1)
        n = min(len(mix_a), len(voc_a))
        if n < 16:
            return None
        mix_power = float(np.mean(mix_a[:n] ** 2))
        voc_power = float(np.mean(voc_a[:n] ** 2))
        if not np.isfinite(mix_power) or not np.isfinite(voc_power) or mix_power < 1e-10:
            return None
        return float(np.clip(1.0 - voc_power / mix_power, 0.0, 1.0))
    except Exception:  # noqa: BLE001
        return None


def summarize_accompaniment(ratio: float | None) -> dict[str, Any]:
    """把伴奏能量占比转换为稳定的文案结构，不改变任何评分。"""
    base_note = ("清唱/无伴奏只说明没有伴奏掩蔽，不等于真唱：部分 AI 可以直接生成干声、"
                 "去除伴奏或重新渲染人声，仍需结合模型指纹、声画、口型与原始文件复核。")
    if ratio is None or not np.isfinite(ratio):
        return {"available": False, "level": "unknown", "label": "无法估计伴奏占比",
                "likely_vocal_only": False, "accompaniment_ratio_pct": None,
                "note": "未能估计伴奏能量占比；清唱/无伴奏不等于真唱，不要因为听起来是清唱或没有伴奏就当作真人证据。"}
    pct = round(float(np.clip(ratio, 0.0, 1.0)) * 100.0, 1)
    if ratio <= 0.10:
        return {"available": True, "level": "vocal_only_suspected", "label": "疑似无伴奏 / 清唱",
                "likely_vocal_only": True, "accompaniment_ratio_pct": pct,
                "note": f"Demucs 分离能量估计伴奏仅占约 {pct:.1f}%。{base_note}"}
    if ratio <= 0.22:
        return {"available": True, "level": "light_accompaniment", "label": "伴奏能量偏弱（可能清唱 / 轻伴奏）",
                "likely_vocal_only": True, "accompaniment_ratio_pct": pct,
                "note": f"Demucs 分离能量估计伴奏约占 {pct:.1f}%，可能是清唱或很轻的伴奏。{base_note}"}
    return {"available": True, "level": "accompaniment_present", "label": "检测到伴奏能量",
            "likely_vocal_only": False, "accompaniment_ratio_pct": pct,
            "note": f"Demucs 分离能量估计伴奏约占 {pct:.1f}%。即使存在伴奏，也要注意部分 AI 可以单独输出干声或去除伴奏；清唱本身不作为真人证据。"}


def separate_vocals(
    input_path: str | Path,
    workdir: str | Path,
    emit: Callable[[dict[str, Any]], None] | None = None,
    pct0: int = 17,
    pct1: int = 38,
    device: str | None = None,
    max_duration: float | None = None,
) -> dict[str, Any]:
    """用 Demucs htdemucs 分离人声，返回 16 kHz 单声道人声与 44.1 kHz 全带人声（单声道）。

    device 可显式指定 ``cpu`` / ``cuda`` / ``mps``（极速版与完整版按用户设备偏好传入）；缺省沿用旧行为
    （有 CUDA/MPS 用加速器，否则 CPU）。加速器初始化或推理失败时自动回退 CPU。
    max_duration 限制只解码并分离前 N 秒（极速版上传上限 10 分钟）。
    """
    workdir = Path(workdir)
    emit = emit or (lambda e: None)
    raw_dev = str(device or "").strip().lower()
    if raw_dev.startswith("cuda"):
        use_device = "cuda" if torch.cuda.is_available() else "cpu"
    elif raw_dev.startswith("mps"):
        use_device = "mps" if device_utils.mps_available(torch) else "cpu"
    elif raw_dev == "cpu":
        use_device = "cpu"
    else:
        use_device = device_utils.resolve_device("auto", torch)
    try:
        wav = decode_audio(input_path, sr=44100, channels=2, max_duration=max_duration)  # (2, N)
    except Exception as e:  # noqa: BLE001
        return {"available": False, "error": f"人声分离前解码失败：{e}"}
    if wav.ndim == 1:
        wav = np.stack([wav, wav])
    if wav.shape[1] < 44100 * 0.5:
        return {"available": False, "error": "音频过短，无法进行人声分离"}
    # 30 分钟上限，避免极端长音频占满显存/内存
    max_len = 44100 * 1800
    if wav.shape[1] > max_len:
        wav = wav[:, :max_len]
    total_len = wav.shape[1]

    with _DEMUCS_LOCK:
        last_pct = [pct0 + 2]

        def cb(d: dict[str, Any]) -> None:
            try:
                if d.get("state") == "end" and d.get("audio_length"):
                    frac = float(d.get("segment_offset", 0)) / float(d.get("audio_length", 1))
                    frac = min(max(frac, 0.0), 1.0)
                    pct = pct0 + 3 + int((pct1 - pct0 - 5) * frac)
                    if pct >= last_pct[0] + 2 or pct >= pct1 - 2:
                        last_pct[0] = pct
                        emit({"type": "progress", "stage": "separate", "pct": pct,
                              "label": f"Demucs 分离人声 {int(frac*100)}%"})
            except Exception:
                pass

        attempts = [use_device, "cpu"] if use_device != "cpu" else ["cpu"]
        mono: np.ndarray | None = None
        last_error: str = ""
        for attempt_dev in attempts:
            emit({"type": "progress", "stage": "separate", "pct": pct0 + 2, "label": "Demucs 加载 htdemucs 并分离人声…"})
            try:
                sep = _get_demucs(attempt_dev)
            except Exception as e:  # noqa: BLE001
                last_error = f"Demucs 加载失败：{type(e).__name__}: {e}"
                log.exception("load demucs failed on %s", attempt_dev)
                continue
            sep_dev = _DEMUCS_DEVICE or attempt_dev
            try:
                sep.update_parameter(device=sep_dev, callback=cb, progress=False)
                t = torch.from_numpy(wav.astype(np.float32))
                # htdemucs 的 shifts=1 会在 0–0.5 s 内随机平移波形，不固定随机种子时同一文件两次分离结果不同，
                # 足以让下游模型分数浮动 3–6 个百分点。这里固定种子保证同一文件重复检测结果可复现。
                random.seed(20261225)
                with torch.inference_mode():
                    _origin, stems = sep.separate_tensor(t, sr=44100)
                vocals = stems.get("vocals")
                if vocals is None:
                    last_error = "Demucs 未返回 vocals 音轨"
                else:
                    mono = vocals.mean(dim=0).float().cpu().numpy().astype(np.float32)
                    break
            except Exception as e:  # noqa: BLE001
                last_error = f"Demucs 分离失败：{type(e).__name__}: {e}"
                log.exception("demucs separation failed on %s", sep_dev)
            finally:
                device_utils.empty_cache(sep_dev, torch)
            if sep_dev != "cpu":
                log.warning("Demucs 在 %s 上失败，自动回退 CPU 重试：%s", sep_dev, last_error)
        if mono is None:
            return {"available": False, "error": last_error or "Demucs 分离失败"}

    # 太长时只保留 30 分钟（与解码上限一致）
    mono = mono[:max_len]
    rms = float(np.sqrt(np.mean(mono.astype(np.float64) ** 2) + 1e-12))
    if rms < 1e-4 or not np.isfinite(mono).all():
        return {"available": False, "error": "分离出的人声轨近乎静音（可能没有可辨认的人声）"}
    # 44.1k -> 16k：有理数重采样 160/441
    from scipy.signal import resample_poly
    vocals16 = resample_poly(mono.astype(np.float64), 160, 441).astype(np.float32)
    accomp_ratio = estimate_accompaniment_ratio(wav.mean(axis=0), mono)
    # 保存供调试/回放
    try:
        import soundfile as sf
        sf.write(str(workdir / "vocals_44k_mono.wav"), np.clip(mono, -1, 1), 44100, subtype="PCM_16")
    except Exception:
        pass
    emit({"type": "progress", "stage": "separate", "pct": pct1, "label": "人声分离完成，进入多模型推理"})
    return {
        "available": True, "vocals16k": vocals16, "vocals_full": mono, "vocals_full_sr": 44100,
        "vocals_rms": rms, "source_samples_44k": total_len,
        "accompaniment_ratio": None if accomp_ratio is None else round(float(accomp_ratio), 4),
    }


def live_separation_ready(device: str | None = None) -> dict[str, Any]:
    """实时人声分离能力检查：仅在 Demucs 可用且本机有加速器（CUDA / MPS）时启用。"""
    status = demucs_status()
    raw = str(device or "").strip().lower()
    if raw.startswith("cuda"):
        target = "cuda" if torch.cuda.is_available() else "cpu"
    elif raw.startswith("mps"):
        target = "mps" if device_utils.mps_available(torch) else "cpu"
    elif raw in ("cpu", ""):
        target = device_utils.resolve_device("auto", torch) if raw == "" else "cpu"
    else:
        target = device_utils.resolve_device("auto", torch)
    accelerator = target in ("cuda", "mps")
    return {
        "available": bool(status["available"] and accelerator),
        "device": target,
        "demucs": status,
        "reason": "" if status["available"] and accelerator else (
            "；".join(status.get("missing") or []) or "当前计算设备为 CPU，实时人声分离已关闭以保持低延迟"
        ),
    }


def warm_live_separator(device: str | None = None) -> dict[str, Any]:
    """预加载实时 Demucs（只允许加速器，失败时不回退 CPU，避免实时会话被慢速 CPU 拖住）。"""
    ready = live_separation_ready(device)
    if not ready["available"]:
        return ready
    target = str(ready["device"])
    try:
        with _DEMUCS_LOCK:
            _get_demucs(target, allow_cpu_fallback=False)
        return {"available": True, "device": target, "demucs": ready.get("demucs", {}), "reason": ""}
    except Exception as exc:  # noqa: BLE001
        log.warning("live Demucs warmup failed on %s: %s", target, exc, exc_info=True)
        return {"available": False, "device": target, "demucs": ready.get("demucs", {}),
                "reason": f"实时人声分离加载失败：{type(exc).__name__}: {exc}"}


def separate_vocals_live(
    context_16k: np.ndarray,
    target_samples: int,
    device: str | None = None,
) -> dict[str, Any]:
    """实时短窗人声分离：对末尾 ``target_samples`` 之前的上下文做 Demucs，只返回目标窗的人声。

    ``context_16k`` 建议给 6–8 秒（末尾为本次 4.04 秒打分窗），更多上下文能减少 Demucs 在窗边界处的
    音质损失。该函数只走加速器（CUDA / MPS），不做 CPU 回退；失败时抛错，由调用方退回原始混音。
    """
    ready = live_separation_ready(device)
    if not ready["available"]:
        raise RuntimeError(ready.get("reason") or "实时人声分离不可用")
    target_dev = str(ready["device"])
    x = np.asarray(context_16k, dtype=np.float32).ravel()
    target_samples = int(target_samples)
    if x.size < target_samples:
        x = np.concatenate([np.zeros(target_samples - x.size, dtype=np.float32), x])
    # 上限 10 秒，避免异常调用占满显存；末尾才是本次打分窗
    max_ctx = 10 * SR
    if x.size > max_ctx:
        x = x[-max_ctx:]
    target = x[-target_samples:].astype(np.float32)
    t0 = time.perf_counter()
    try:
        from scipy.signal import resample_poly

        up = resample_poly(x.astype(np.float64), 441, 160).astype(np.float32)
        stereo = np.stack([up, up]).astype(np.float32)
        with _DEMUCS_LOCK:
            sep = _get_demucs(target_dev, allow_cpu_fallback=False)
            sep.update_parameter(device=target_dev, progress=False)
            # 固定种子，避免 shifts 随机平移导致同一窗口两次分离结果漂移
            random.seed(20261225)
            with torch.inference_mode():
                _origin, stems = sep.separate_tensor(torch.from_numpy(stereo), sr=44100)
            vocals_t = stems.get("vocals")
            if vocals_t is None:
                raise RuntimeError("Demucs 未返回 vocals 音轨")
            mono44 = vocals_t.mean(dim=0).float().cpu().numpy().astype(np.float32)
        down = resample_poly(mono44.astype(np.float64), 160, 441).astype(np.float32)
        if down.size < target_samples:
            down = np.concatenate([np.zeros(target_samples - down.size, dtype=np.float32), down])
        vocals = down[-target_samples:].astype(np.float32)
    finally:
        device_utils.empty_cache(target_dev, torch)
    mix_rms = float(np.sqrt(np.mean(target.astype(np.float64) ** 2) + 1e-12))
    voc_rms = float(np.sqrt(np.mean(vocals.astype(np.float64) ** 2) + 1e-12))
    return {
        "available": True,
        "audio": vocals,
        "device": target_dev,
        "context_s": round(x.size / SR, 2),
        "separation_ms": round((time.perf_counter() - t0) * 1000.0, 1),
        "mix_rms": round(mix_rms, 5),
        "vocal_rms": round(voc_rms, 5),
        "vocal_share": round(voc_rms / max(mix_rms, 1e-6), 3),
    }


# --------------------------------------------------------------------------- #
# SOFIA RawNet2（可选）
# --------------------------------------------------------------------------- #
def sofia_ready() -> bool:
    base = MODELS_DIR / "SOFIA"
    p1 = base / "sofia_rawnet.pt"
    p2 = base / "epoch_49.pth"
    return p1.exists() and p2.exists() and (base / "model.py").exists() and (base / "model_config_RawNet.yaml").exists()


def _load_sofia(manager):
    global _SOFIA, _SOFIA_TRIED
    if _SOFIA is not None:
        return _SOFIA
    with _SOFIA_LOCK:
        if _SOFIA is not None:
            return _SOFIA
        if not sofia_ready():
            return None
        from .sofia_runtime import load_raw_net_sofia
        _SOFIA = load_raw_net_sofia(MODELS_DIR / "SOFIA", manager.device)
        return _SOFIA


def score_sofia_windows(windows: np.ndarray, manager) -> np.ndarray | None:
    """输入 (N, 64600) 的 16 kHz 人声窗口，返回每个窗口的 P(AI 合成歌声)。"""
    model_bundle = _load_sofia(manager)
    if model_bundle is None:
        return None
    return model_bundle.predict(windows)