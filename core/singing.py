"""歌曲/歌声专项：Demucs 人声分离 + （可选）SOFIA RawNet2 合成歌声检测。"""
from __future__ import annotations

import logging
import os
import random
import threading
from pathlib import Path
from typing import Any, Callable

import numpy as np
import torch

from .audio_io import decode_audio
from .config import CACHE_DIR, MODELS_DIR, SR

log = logging.getLogger("voicetrace.singing")

os.environ.setdefault("TORCH_HOME", str(CACHE_DIR / "torch"))

_DEMUCS = None
_DEMUCS_LOCK = threading.Lock()
_SOFIA = None
_SOFIA_TRIED = False
_SOFIA_LOCK = threading.Lock()


# --------------------------------------------------------------------------- #
# Demucs htdemucs 人声分离
# --------------------------------------------------------------------------- #
def _get_demucs():
    global _DEMUCS
    if _DEMUCS is not None:
        return _DEMUCS
    os.environ.setdefault("TORCH_HOME", str(CACHE_DIR / "torch"))
    from demucs.api import Separator
    device = "cuda" if torch.cuda.is_available() else "cpu"
    repo = CACHE_DIR / "demucs_repo"
    _DEMUCS = Separator(model="htdemucs", repo=repo if (repo / "htdemucs.yaml").exists() else None,
                        device=device, shifts=1, overlap=0.25, split=True, progress=False)
    return _DEMUCS


def separate_vocals(
    input_path: str | Path,
    workdir: str | Path,
    emit: Callable[[dict[str, Any]], None] | None = None,
    pct0: int = 17,
    pct1: int = 38,
) -> dict[str, Any]:
    """用 Demucs htdemucs 分离人声，返回 16 kHz 单声道人声与 44.1 kHz 全带人声（单声道）。"""
    workdir = Path(workdir)
    emit = emit or (lambda e: None)
    try:
        wav = decode_audio(input_path, sr=44100, channels=2)  # (2, N)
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
        emit({"type": "progress", "stage": "separate", "pct": pct0 + 2, "label": "Demucs 加载 htdemucs 并分离人声…"})
        try:
            sep = _get_demucs()
        except Exception as e:  # noqa: BLE001
            log.exception("load demucs failed")
            return {"available": False, "error": f"Demucs 加载失败：{e}"}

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

        try:
            device = "cuda" if torch.cuda.is_available() else "cpu"
            sep.update_parameter(device=device, callback=cb, progress=False)
            t = torch.from_numpy(wav.astype(np.float32))
            # htdemucs 的 shifts=1 会在 0–0.5 s 内随机平移波形，不固定随机种子时同一文件两次分离结果不同，
            # 足以让下游模型分数浮动 3–6 个百分点。这里固定种子保证同一文件重复检测结果可复现。
            random.seed(20261225)
            with torch.inference_mode():
                _origin, stems = sep.separate_tensor(t, sr=44100)
            vocals = stems.get("vocals")
            if vocals is None:
                return {"available": False, "error": "Demucs 未返回 vocals 音轨"}
            mono = vocals.mean(dim=0).float().cpu().numpy().astype(np.float32)
        except Exception as e:  # noqa: BLE001
            log.exception("demucs separation failed")
            return {"available": False, "error": f"Demucs 分离失败：{type(e).__name__}: {e}"}
        finally:
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

    # 太长时只保留 30 分钟（与解码上限一致）
    mono = mono[:max_len]
    rms = float(np.sqrt(np.mean(mono.astype(np.float64) ** 2) + 1e-12))
    if rms < 1e-4 or not np.isfinite(mono).all():
        return {"available": False, "error": "分离出的人声轨近乎静音（可能没有可辨认的人声）"}
    # 44.1k -> 16k：有理数重采样 160/441
    from scipy.signal import resample_poly
    vocals16 = resample_poly(mono.astype(np.float64), 160, 441).astype(np.float32)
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