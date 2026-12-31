"""CPU / 显卡 / 混合计算模式的统一查询与切换逻辑（完整版与极速版共用）。"""
from __future__ import annotations

import contextlib
from typing import Any, Callable

from . import device as device_utils
from . import device_prefs


def gpu_available(manager: Any) -> bool:
    return bool(getattr(manager, "cuda_available", False) or getattr(manager, "mps_available", False))


def active_backend(manager: Any) -> str:
    backend = str(getattr(manager, "device", "cpu"))
    if backend.startswith("cuda"):
        return "cuda"
    if backend.startswith("mps"):
        return "mps"
    return "cpu"


def short_gpu_name(manager: Any) -> str:
    name = str(getattr(manager, "gpu_name", "CPU") or "CPU")
    for prefix in ("NVIDIA GeForce ", "NVIDIA "):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    name = name.strip() or "GPU"
    return name if len(name) <= 22 else name[:21] + "…"


def active_device_label(manager: Any) -> str:
    if active_backend(manager) in ("cuda", "mps"):
        return f"显卡 · {manager.gpu_name}"
    return "CPU"


def compute_label(manager: Any, pref: str) -> str:
    """悬浮窗/状态条用的简短计算标签。"""
    key = device_prefs.canonical_device_pref(pref)
    on_gpu = active_backend(manager) in ("cuda", "mps")
    short = short_gpu_name(manager)
    if key == "cpu":
        return "CPU"
    if key == "gpu":
        return f"显卡 · {short}" if on_gpu else "显卡（不可用）"
    # hybrid
    if on_gpu:
        return f"混合 · {short} + CPU"
    if gpu_available(manager):
        return "混合 · CPU 回退"
    return "混合 · 仅 CPU"


def device_options(manager: Any) -> list[dict[str, Any]]:
    gpu_ok = gpu_available(manager)
    short = short_gpu_name(manager)
    return [
        {
            "key": "hybrid",
            "label": "混合（显卡 + CPU 协同）" if gpu_ok else "混合（当前无显卡 · CPU 运行）",
            "available": True,
        },
        {"key": "cpu", "label": "CPU", "available": True},
        {"key": "gpu", "label": f"显卡 · {short}" if gpu_ok else "显卡（不可用）", "available": gpu_ok},
    ]


def device_payload(
    manager: Any,
    pref: str,
    *,
    version: str = "",
    switching: bool = False,
    remote: bool = False,
    remote_label: str = "",
) -> dict[str, Any]:
    key = device_prefs.canonical_device_pref(pref)
    if remote:
        label = remote_label or "远程算力"
        return {
            "ok": True,
            "remote": True,
            "version": version,
            "device_pref": "remote",
            "device": "remote",
            "device_label": label,
            "compute_label": label,
            "gpu": label,
            "gpu_hardware": label,
            "gpu_vram_mb": 0,
            "cuda_available": False,
            "mps_available": False,
            "gpu_available": False,
            "device_options": [],
            "torch_device": "remote",
            "switching": bool(switching),
        }
    backend = active_backend(manager)
    on_gpu = backend in ("cuda", "mps")
    return {
        "ok": True,
        "remote": False,
        "version": version,
        "device_pref": key,
        "device": backend,
        "device_label": active_device_label(manager),
        "compute_label": compute_label(manager, key),
        "gpu": manager.gpu_name if on_gpu else "CPU",
        "gpu_hardware": manager.gpu_name,
        "gpu_vram_mb": int(getattr(manager, "gpu_vram_mb", 0) or 0),
        "cuda_available": bool(getattr(manager, "cuda_available", False)),
        "mps_available": bool(getattr(manager, "mps_available", False)),
        "gpu_available": gpu_available(manager),
        "device_options": device_options(manager),
        "torch_device": str(manager.device),
        "switching": bool(switching),
    }


def resolve_target(manager: Any, pref: str) -> str:
    key = device_prefs.canonical_device_pref(pref)
    if key == "cpu":
        return "cpu"
    if key == "gpu":
        return device_utils.resolve_device("gpu", strict=True)
    return device_utils.resolve_device("auto")


def switch_device(
    manager: Any,
    pref: str,
    *,
    version: str = "",
    lock: Any = None,
    before_reload: Callable[[], None] | None = None,
    after_switch: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """切换推理设备并预加载双旗舰模型；显卡加载失败时自动回退 CPU。

    返回 payload（含 ok / warning / device_pref 等）；偏好由本函数持久化到
    device_prefs（加载失败回退 CPU 时保存为 cpu）。
    """
    key = device_prefs.canonical_device_pref(pref)
    if key == "gpu" and not gpu_available(manager):
        raise ValueError("当前环境没有可用的显卡加速（CUDA / Apple MPS）；请选择「混合」或「CPU」。")
    target = resolve_target(manager, key)
    lock_ctx = lock if lock is not None else contextlib.nullcontext()
    with lock_ctx:
        manager.set_device(target)
        if before_reload:
            before_reload()
        load_errors: dict[str, str] = {}
        for name in ("aasist4", "spectra"):
            try:
                ok = manager.available(name)
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                load_errors[name] = str(manager.errors.get(name, "模型加载失败"))
        if target != "cpu" and load_errors:
            detail = "；".join(f"{k}: {v}" for k, v in load_errors.items())
            try:
                manager.set_device("cpu")
                if before_reload:
                    before_reload()
                for name in ("aasist4", "spectra"):
                    try:
                        manager.available(name)
                    except Exception:  # noqa: BLE001
                        pass
            except Exception:  # noqa: BLE001
                pass
            effective = "cpu"
            device_prefs.save_device_pref(effective)
            if after_switch:
                after_switch()
            warning = (
                "显卡加载模型失败，已自动回退 CPU 并切换为 CPU 模式（" + detail + "）"
            )
            return {
                **device_payload(manager, effective, version=version),
                "ok": False,
                "warning": warning,
            }
        device_prefs.save_device_pref(key)
        if after_switch:
            after_switch()
        return {"ok": True, "warning": "", **device_payload(manager, key, version=version)}
