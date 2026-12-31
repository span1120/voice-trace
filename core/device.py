"""跨平台推理设备抽象：NVIDIA CUDA / Apple Silicon MPS / CPU。

Windows 与 Linux 沿用 CUDA 优先；macOS Apple Silicon 自动使用 MPS（Metal），
没有可用加速器或用户指定 CPU 时回退 CPU。
"""
from __future__ import annotations

import os
import platform
import subprocess
import sys
from typing import Any

_DEVICE_ALIASES = {
    "": "auto",
    "auto": "auto",
    "default": "auto",
    "自动": "auto",
    "gpu": "gpu",
    "accelerator": "gpu",
    "显卡": "gpu",
    "accelerated": "gpu",
    "cuda": "cuda",
    "nvidia": "cuda",
    "mps": "mps",
    "metal": "mps",
    "apple": "mps",
    "apple-gpu": "mps",
    "cpu": "cpu",
}


def normalize_pref(pref: Any) -> str:
    """把界面/环境变量中的设备偏好归一为 auto / cpu / cuda / mps / gpu。"""
    key = str(pref or "").strip().lower()
    if key not in _DEVICE_ALIASES:
        raise ValueError(f"未知的计算设备选项：{pref}（可选 auto / cpu / cuda / mps）")
    return _DEVICE_ALIASES[key]


def _torch(torch_mod: Any = None):
    if torch_mod is not None:
        return torch_mod
    import torch  # noqa: PLC0415
    return torch


def cuda_available(torch_mod: Any = None) -> bool:
    try:
        return bool(_torch(torch_mod).cuda.is_available())
    except Exception:  # noqa: BLE001
        return False


def mps_available(torch_mod: Any = None) -> bool:
    try:
        t = _torch(torch_mod)
        backend = getattr(t, "backends", None)
        mps = getattr(backend, "mps", None) if backend is not None else None
        if mps is None:
            return False
        return bool(mps.is_available()) and bool(mps.is_built())
    except Exception:  # noqa: BLE001
        return False


def backend_available(name: str, torch_mod: Any = None) -> bool:
    key = normalize_pref(name)
    if key == "cpu":
        return True
    if key == "cuda":
        return cuda_available(torch_mod)
    if key == "mps":
        return mps_available(torch_mod)
    if key == "gpu":
        return cuda_available(torch_mod) or mps_available(torch_mod)
    return True


def resolve_device(pref: Any = "auto", torch_mod: Any = None, *, strict: bool = False) -> str:
    """解析设备偏好。

    auto / gpu: CUDA 优先，其次 Apple MPS，最后 CPU。
    显式指定 cuda / mps 但不可用时：strict=True 抛错，否则回退 CPU。
    """
    key = normalize_pref(pref)
    if key == "cpu":
        return "cpu"
    if key == "cuda":
        if cuda_available(torch_mod):
            return "cuda"
        if strict:
            raise RuntimeError("当前安装的 PyTorch 不支持 CUDA（CPU 版），无法使用 NVIDIA 显卡计算")
        return "cpu"
    if key == "mps":
        if mps_available(torch_mod):
            return "mps"
        if strict:
            raise RuntimeError("当前设备不支持 Apple Metal / MPS 加速（需要 Apple Silicon Mac 与 macOS 12.3+）")
        return "cpu"
    if key == "gpu":
        if cuda_available(torch_mod):
            return "cuda"
        if mps_available(torch_mod):
            return "mps"
        if strict:
            raise RuntimeError("当前没有可用的 CUDA 或 Apple MPS 加速器")
        return "cpu"
    # auto
    if cuda_available(torch_mod):
        return "cuda"
    if mps_available(torch_mod):
        return "mps"
    return "cpu"


def _darwin_cpu_brand() -> str:
    try:
        out = subprocess.run(
            ["sysctl", "-n", "machdep.cpu.brand_string"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=2,
            text=True,
        )
        name = (out.stdout or "").strip()
        if name:
            return name
    except Exception:  # noqa: BLE001
        pass
    return "Apple Silicon"


def _physical_memory_mb() -> int:
    try:
        page = os.sysconf("SC_PAGE_SIZE")
        pages = os.sysconf("SC_PHYS_PAGES")
        if page > 0 and pages > 0:
            return int(round(page * pages / 1048576))
    except Exception:  # noqa: BLE001
        pass
    return 0


def gpu_info(torch_mod: Any = None) -> dict[str, Any]:
    """返回当前可用加速器信息；无加速器时 device_backend=cpu。"""
    t = _torch(torch_mod)
    if cuda_available(t):
        try:
            name = str(t.cuda.get_device_name(0))
            vram_mb = int(round(t.cuda.get_device_properties(0).total_memory / 1048576))
            return {
                "device_backend": "cuda",
                "gpu_available": True,
                "cuda_available": True,
                "mps_available": False,
                "gpu_name": name,
                "gpu_vram_mb": vram_mb,
                "memory_label": "显存",
            }
        except Exception:  # noqa: BLE001
            pass
    if mps_available(t):
        base = _darwin_cpu_brand()
        if base and "GPU" not in base.upper() and "Apple" in base:
            name = base
        else:
            name = f"{base} GPU" if base else "Apple Silicon GPU"
        mem = _physical_memory_mb()
        return {
            "device_backend": "mps",
            "gpu_available": True,
            "cuda_available": False,
            "mps_available": True,
            "gpu_name": name,
            "gpu_vram_mb": mem,
            "memory_label": "统一内存",
        }
    return {
        "device_backend": "cpu",
        "gpu_available": False,
        "cuda_available": False,
        "mps_available": False,
        "gpu_name": "CPU",
        "gpu_vram_mb": 0,
        "memory_label": "内存",
    }


def empty_cache(device: Any = "auto", torch_mod: Any = None) -> None:
    t = _torch(torch_mod)
    key = str(device or "").strip().lower()
    try:
        if key.startswith("cuda") or key == "auto":
            if cuda_available(t):
                t.cuda.empty_cache()
        if key.startswith("mps") or key == "auto":
            if mps_available(t):
                t.mps.empty_cache()
    except Exception:  # noqa: BLE001
        pass


def memory_info(device: Any = "auto", torch_mod: Any = None) -> dict[str, float]:
    """统一格式的加速器内存信息，供 /api/status 或调试接口使用。"""
    t = _torch(torch_mod)
    key = str(device or "").strip().lower()
    if key.startswith("cuda") and cuda_available(t):
        try:
            free_b, total_b = t.cuda.mem_get_info()
            return {
                "allocated_mb": round(t.cuda.memory_allocated() / 1048576, 1),
                "reserved_mb": round(t.cuda.memory_reserved() / 1048576, 1),
                "free_mb": round(free_b / 1048576, 1),
                "total_mb": round(total_b / 1048576, 1),
            }
        except Exception:  # noqa: BLE001
            pass
    if key.startswith("mps") and mps_available(t):
        try:
            allocated = round(t.mps.current_allocated_memory() / 1048576, 1)
            driver = round(t.mps.driver_allocated_memory() / 1048576, 1)
            total = _physical_memory_mb()
            return {
                "allocated_mb": allocated,
                "reserved_mb": driver,
                "free_mb": round(max(0, total - driver), 1) if total else 0.0,
                "total_mb": float(total),
            }
        except Exception:  # noqa: BLE001
            pass
    return {"allocated_mb": 0.0, "reserved_mb": 0.0, "free_mb": 0.0, "total_mb": 0.0}


def mps_built_on_this_host() -> bool:
    """仅用于诊断与日志：当前进程是否运行在支持 MPS 的 macOS 上。"""
    return sys.platform == "darwin" and platform.machine() in ("arm64", "aarch64") and mps_available()
