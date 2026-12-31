"""极速轻量版 · 上传文件的按需歌曲复核（Demucs 人声分离 + SOFIA + 双视角仲裁）。

定位：
- 实时码表不调用本模块，保持毫秒级快速初筛 + 后台双旗舰复核；
- 仅上传文件且触发条件成立时，才额外做一次人声分离复核，让轻量版在
  「AI 人声 + 伴奏」这类样本上尽量接近完整版结论：
  1) 内容识别（AST-AudioSet，若已安装）判定为歌曲；或
  2) 原始混音上 AASIST4 与 Spectra 两个独立骨干分歧较大；或
  3) 轻量唱歌识别提示更像唱歌。
- 复核口径直接复用完整版 core.dual_view（同一套权重 0.52/0.33/0.15、55% 门槛、
  单视角一致/主模型+歌声专项/冲突折中规则），避免两版结论口径漂移。

本模块不依赖 librosa / torchvision / mediapipe；Demucs 与 SOFIA 在函数内按需导入，
未安装时优雅降级，调用方继续给出原始混音结果并提示缺失组件。
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

from core.config import AUDIOSET_DIR, DUAL_VIEW_GATE, FUSION_WEIGHTS, MODELS_DIR, SR, WIN_SAMPLES
from core.dual_view import _build_dual_view
from core.models import sigmoid, slice_windows

log = logging.getLogger("voicetrace.lite_review")

_SOFIA_CACHE: dict[str, Any] = {}
_SOFIA_LOCK = threading.Lock()


# --------------------------------------------------------------------------- #
# 组件可用性 / 内容识别
# --------------------------------------------------------------------------- #
def review_assets() -> dict[str, Any]:
    """返回歌曲复核三个组件的就绪状态（只查本地文件与模块，不触发下载）。"""
    demucs: dict[str, Any] = {"available": False, "missing": ["core.singing 不可导入"]}
    sofia_ok = False
    try:
        from .singing import demucs_status, sofia_ready  # noqa: PLC0415

        demucs = demucs_status()
        sofia_ok = bool(sofia_ready())
    except Exception as exc:  # noqa: BLE001
        demucs = {"available": False, "missing": [f"core.singing: {exc}"]}
    audioset_ok = (AUDIOSET_DIR / "model.safetensors").exists()
    return {
        "demucs": demucs,
        "sofia": sofia_ok,
        "audioset": audioset_ok,
        "ready": bool(demucs.get("available")),
    }


def classify_content(manager: Any, audio16k: np.ndarray, lock: threading.Lock | None = None) -> dict[str, Any]:
    """可选内容识别：有 AST-AudioSet 就用（与完整版同一路由）；没有则返回 unknown 由调用方走分歧触发。"""
    if not (AUDIOSET_DIR / "model.safetensors").exists():
        return {"content_type": "unknown", "source": "unavailable", "error": "未安装 AST-AudioSet 模型"}
    try:
        if lock is not None:
            with lock:
                res = manager.tag_audioset(audio16k)
        else:
            res = manager.tag_audioset(audio16k)
        return {
            "content_type": str(res.get("content_type", "speech")),
            "source": "audioset",
            "singing": res.get("singing"),
            "music": res.get("music"),
            "speech": res.get("speech"),
            "top_tags": res.get("top_tags", [])[:5],
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("lite content classification failed: %s", exc)
        return {"content_type": "unknown", "source": "error", "error": f"{type(exc).__name__}: {exc}"}


# --------------------------------------------------------------------------- #
# SOFIA 歌声专项（按设备缓存，支持 CPU/显卡切换）
# --------------------------------------------------------------------------- #
def reset_sofia_cache() -> None:
    with _SOFIA_LOCK:
        _SOFIA_CACHE.clear()


def score_sofia(windows: np.ndarray, manager: Any) -> np.ndarray | None:
    """对 16 kHz / 4.0375 s 窗口跑 SOFIA RawNet2，返回 P(AI 合成歌声)；组件缺失返回 None。"""
    try:
        from .singing import sofia_ready  # noqa: PLC0415

        if not sofia_ready():
            return None
    except Exception:  # noqa: BLE001
        return None
    dev = str(getattr(manager, "device", "cpu"))
    with _SOFIA_LOCK:
        bundle = _SOFIA_CACHE.get(dev)
        if bundle is None:
            from .sofia_runtime import load_raw_net_sofia  # noqa: PLC0415

            bundle = load_raw_net_sofia(MODELS_DIR / "SOFIA", dev)
            _SOFIA_CACHE[dev] = bundle
    probs = bundle.predict(np.asarray(windows, dtype=np.float32))
    probs = np.asarray(probs, dtype=np.float64).reshape(-1)
    if probs.size != len(windows):
        raise RuntimeError(f"SOFIA 输出窗口数不符：{probs.size} != {len(windows)}")
    return probs


# --------------------------------------------------------------------------- #
# 概率结构 / 融合（与完整版 _run_speech_models / _view_summary 同口径）
# --------------------------------------------------------------------------- #
def _output_from_pcts(key: str, pcts: Any, method: str, *, is_prob: bool = False) -> dict[str, Any] | None:
    if pcts is None:
        return None
    p = np.asarray(pcts, dtype=np.float64).reshape(-1)
    if p.size == 0:
        return None
    p = p * 100.0 if is_prob else p
    p = np.clip(p / 100.0, 1e-4, 1.0 - 1e-4)
    lm = np.log(p / (1.0 - p))
    return {
        "available": True,
        "window_p": p.tolist(),
        "window_score": lm.tolist(),
        "p_fake": float(sigmoid(float(np.mean(lm)))),
        "score_mean": float(np.mean(lm)),
        "score_std": float(np.std(lm)),
        "threshold": None,
        "threshold_pct": None,
        "seconds": 0.0,
        "method": method,
    }


def outputs_from_pcts(
    aasist4_pct: Any,
    spectra_pct: Any,
    sofia_pct: Any = None,
    *,
    sofia_logodds: bool = False,
) -> dict[str, dict[str, Any]]:
    """把三模型的逐窗百分数/概率组装成完整版双视角模块认识的结构。

    aasist4_pct / spectra_pct 为百分数（0–100）；sofia_pct 默认同样为百分数，
    当 ``sofia_logodds=True`` 时视为 0–1 概率（SOFIA predict 的原始输出）。
    """
    out: dict[str, dict[str, Any]] = {}
    a = _output_from_pcts("aasist4", aasist4_pct, "lite-calibrated-logit-mean")
    if a is not None:
        out["aasist4"] = a
    s = _output_from_pcts("spectra", spectra_pct, "lite-calibrated-logit-mean")
    if s is not None:
        out["spectra"] = s
    if sofia_pct is not None:
        so = _output_from_pcts("sofia", sofia_pct, "lite-sofia-softmax-logodds-mean", is_prob=sofia_logodds)
        if so is not None:
            out["sofia"] = so
    return out


def fuse_outputs(outputs: dict[str, dict[str, Any]], weights: dict[str, float]) -> dict[str, Any] | None:
    """按权重对逐窗融合概率取对数几率加权；返回整段概率、逐窗概率、逐模型整段概率。"""
    active = [k for k in weights if k in outputs and outputs[k].get("window_p")]
    if not active:
        return None
    wsum = sum(float(weights[k]) for k in active) or 1.0
    norm = {k: round(float(weights[k]) / wsum, 4) for k in active}
    n = min(len(outputs[k]["window_p"]) for k in active)
    if n <= 0:
        return None
    fl = np.zeros(n, dtype=np.float64)
    for k in active:
        p = np.clip(np.asarray(outputs[k]["window_p"][:n], dtype=np.float64), 1e-4, 1.0 - 1e-4)
        fl += (float(weights[k]) / wsum) * np.log(p / (1.0 - p))
    per = 100.0 / (1.0 + np.exp(-np.clip(fl, -40.0, 40.0)))
    overall = 100.0 * float(sigmoid(float(np.mean(fl))))
    levels = {k: round(float(outputs[k]["p_fake"]) * 100.0, 2) for k in active}
    return {
        "fused_pct": round(overall, 2),
        "per_window_pct": [round(float(x), 2) for x in per],
        "levels": levels,
        "weights": norm,
        "active": active,
        "n_windows": int(n),
    }


def build_rows(
    outputs: dict[str, dict[str, Any]],
    starts: list[int],
    weights: dict[str, float],
    fast_list: list[dict[str, Any]] | None = None,
    fast_summary: list[dict[str, Any]] | None = None,
    *,
    sr: int = SR,
    win_samples: int = WIN_SAMPLES,
) -> list[dict[str, Any]]:
    """生成报告逐窗表格行（融合概率 + 各模型分量 + 可选快速初筛分量）。"""
    fused = fuse_outputs(outputs, weights)
    if fused is None:
        return []
    rows: list[dict[str, Any]] = []
    for i, s in enumerate(starts):
        if i >= fused["n_windows"]:
            break
        row: dict[str, Any] = {
            "index": i,
            "start": round(s / sr, 2),
            "end": round((s + win_samples) / sr, 2),
            "p_ai_pct": fused["per_window_pct"][i],
            "aasist4_pct": None,
            "spectra_pct": None,
            "sofia_pct": None,
        }
        for key, field in (("aasist4", "aasist4_pct"), ("spectra", "spectra_pct"), ("sofia", "sofia_pct")):
            arr = outputs.get(key, {}).get("window_p")
            if arr is not None and i < len(arr):
                row[field] = round(float(arr[i]) * 100.0, 2)
        rows.append(row)
    # 合并快速初筛（来自原始混音的 0.75 s 短窗统计，两视角共用）
    fast_src = fast_list if fast_list is not None else fast_summary
    if fast_src:
        for i, row in enumerate(rows):
            if i < len(fast_src):
                fr = fast_src[i] or {}
                row["fast_index"] = float(fr.get("index", 0.0))
                row["fast_active"] = bool(fr.get("active", False))
            else:
                row["fast_index"] = 0.0
                row["fast_active"] = False
    return rows


# --------------------------------------------------------------------------- #
# 复核主流程
# --------------------------------------------------------------------------- #
def review_upload(
    manager: Any,
    source_path: str | Path,
    audio16k: np.ndarray,
    starts: list[int],
    baseline_model_res: dict[str, Any],
    workdir: str | Path,
    *,
    device: str = "cpu",
    enable_sofia: bool = True,
    score_models_fn: Callable[[np.ndarray], dict[str, Any]] | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    max_duration: float | None = None,
    pct0: int = 30,
    pct1: int = 70,
    separate_fn: Callable[..., dict[str, Any]] | None = None,
    sofia_fn: Callable[[np.ndarray, Any], np.ndarray | None] | None = None,
) -> dict[str, Any]:
    """执行一次「分离人声 → 三模型双视角打分 → 双视角仲裁」。

    成功返回 ``{"ran": True, "review": {...}, "outputs": 选中视角原始结构,
    "fused_pct": ..., "levels": ..., "weights": ...}``；
    失败返回 ``{"ran": False, "stage": ..., "error": ...}`` 由调用方降级回原始混音结果。
    """
    t0 = time.time()
    progress = progress or (lambda _e: None)
    score_models_fn = score_models_fn or (lambda w: {})
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    weights = dict(FUSION_WEIGHTS["song"])

    # 1) 原始混音视角：沿用基线双模型概率，再补 SOFIA（若可用）
    mix_outputs = outputs_from_pcts(
        baseline_model_res.get("aasist4"),
        baseline_model_res.get("spectra"),
        None,
    )
    if not mix_outputs:
        return {"ran": False, "stage": "mix", "error": "原始混音双旗舰结果缺失，无法做双视角复核"}
    if enable_sofia:
        try:
            mix_windows = slice_windows(audio16k, starts)
            sp = (sofia_fn or score_sofia)(mix_windows, manager)
            if sp is not None:
                mix_outputs.update(outputs_from_pcts(None, None, sp, sofia_logodds=True))
        except Exception as exc:  # noqa: BLE001
            log.warning("lite review: mix SOFIA failed: %s", exc)

    # 2) Demucs 分离人声
    progress({"type": "progress", "stage": "separate", "pct": pct0, "label": "歌曲复核：Demucs 分离人声与伴奏…"})
    try:
        if separate_fn is None:
            from .singing import separate_vocals  # noqa: PLC0415

            sep = separate_vocals(
                source_path, workdir, emit=progress, pct0=pct0, pct1=pct1,
                device=device, max_duration=max_duration,
            )
        else:
            sep = separate_fn(source_path, workdir, progress, pct0, pct1, device=device, max_duration=max_duration)
    except Exception as exc:  # noqa: BLE001
        log.exception("lite review: vocal separation failed")
        return {"ran": False, "stage": "separate", "error": f"{type(exc).__name__}: {exc}"}
    if not sep or not sep.get("available") or sep.get("vocals16k") is None or len(sep["vocals16k"]) == 0:
        return {"ran": False, "stage": "separate", "error": (sep or {}).get("error") or "人声分离不可用"}

    vocals16k = np.asarray(sep["vocals16k"], dtype=np.float32)
    vocals_windows = slice_windows(vocals16k, starts)

    # 3) 分离人声视角：双旗舰 + SOFIA
    progress({"type": "progress", "stage": "vocals_models", "pct": max(pct1, 72), "label": "歌曲复核：对分离人声轨跑双旗舰模型…"})
    try:
        vres = score_models_fn(vocals_windows)
    except Exception as exc:  # noqa: BLE001
        log.exception("lite review: vocals scoring failed")
        return {"ran": False, "stage": "vocals_models", "error": f"{type(exc).__name__}: {exc}"}
    voc_outputs = outputs_from_pcts(vres.get("aasist4"), vres.get("spectra"), None)
    if not voc_outputs:
        return {"ran": False, "stage": "vocals_models", "error": "分离人声轨双旗舰模型均不可用"}
    sofia_ok = False
    if enable_sofia:
        try:
            progress({"type": "progress", "stage": "vocals_models", "pct": max(pct1, 78), "label": "歌曲复核：对分离人声轨跑 SOFIA 歌声专项…"})
            sp_v = (sofia_fn or score_sofia)(vocals_windows, manager)
            if sp_v is not None:
                voc_outputs.update(outputs_from_pcts(None, None, sp_v, sofia_logodds=True))
                sofia_ok = "sofia" in voc_outputs
        except Exception as exc:  # noqa: BLE001
            log.warning("lite review: vocals SOFIA failed: %s", exc)

    # 4) 双视角仲裁（与完整版同一函数、同一门槛与权重）
    dv, chosen = _build_dual_view(voc_outputs, mix_outputs, weights, DUAL_VIEW_GATE)
    if dv is None:
        return {"ran": False, "stage": "dual_view", "error": "双视角融合结果为空"}
    if chosen is None:
        chosen = voc_outputs
        chosen_view = "vocals"
        chosen_label = "分离人声轨（单视角一致）"
    elif dv.get("mode") == "envelope":
        chosen_view = "envelope"
        chosen_label = "双视角包络合并"
    else:
        chosen_view = "blended"
        chosen_label = "双视角保守折中"
    final = fuse_outputs(chosen, weights)
    if final is None:
        return {"ran": False, "stage": "fuse", "error": "选中视角融合失败"}

    accomp = None
    try:
        from .singing import summarize_accompaniment  # noqa: PLC0415

        accomp = summarize_accompaniment(sep.get("accompaniment_ratio"))
    except Exception:  # noqa: BLE001
        accomp = None

    review: dict[str, Any] = {
        "attempted": True,
        "ran": True,
        "used_vocals": True,
        "stage": "done",
        "error": "",
        "mode": dv.get("mode"),
        "mode_label": dv.get("mode_label"),
        "chosen_view": chosen_view,
        "chosen_label": chosen_label,
        "gate_passed": bool(dv.get("gate_passed")),
        "gate_threshold_pct": dv.get("gate_threshold_pct"),
        "weights": final["weights"],
        "views": dv.get("views") or {},
        "envelope_p_ai_pct": dv.get("envelope_p_ai_pct"),
        "consensus_p_ai_pct": dv.get("consensus_p_ai_pct"),
        "single_view_consensus": bool(dv.get("single_view_consensus")),
        "singing_specialist_consensus": bool(dv.get("singing_specialist_consensus")),
        "note": dv.get("note") or "",
        "sofia_used": bool(sofia_ok),
        "accompaniment": accomp,
        "elapsed_s": round(time.time() - t0, 2),
    }
    return {
        "ran": True,
        "review": review,
        "outputs": chosen,
        "fused_pct": final["fused_pct"],
        "per_window_pct": final["per_window_pct"],
        "levels": final["levels"],
        "weights": final["weights"],
        "active": final["active"],
        "n_windows": final["n_windows"],
    }


__all__ = [
    "review_assets",
    "classify_content",
    "reset_sofia_cache",
    "score_sofia",
    "outputs_from_pcts",
    "fuse_outputs",
    "build_rows",
    "review_upload",
]
