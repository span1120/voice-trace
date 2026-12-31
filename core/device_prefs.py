"""计算设备偏好的持久化（CPU / 显卡 / 混合），完整版与极速版共用。

偏好写入 ``data/device_settings.json``；旧版本保存在 ``data/lite_settings.json``
里的 device 字段会作为兼容回退读取。``hybrid``（混合）是自动调度：
双旗舰模型与实时人声分离优先使用显卡，音频采集/预处理/特征仍由 CPU 完成；
显卡不可用或加载失败时自动回退 CPU。
"""
from __future__ import annotations

import json
import logging
from typing import Any

from .config import DATA_DIR

log = logging.getLogger("voicetrace.device_prefs")

SETTINGS_PATH = DATA_DIR / "device_settings.json"
LEGACY_SETTINGS_PATH = DATA_DIR / "lite_settings.json"
DEFAULT_PREF = "hybrid"
VALID_PREFS = ("hybrid", "cpu", "gpu")


def canonical_device_pref(value: Any) -> str:
    """归一界面/配置中的设备偏好：hybrid（也接受 auto/自动/混合） / cpu / gpu。"""
    key = str(value if value is not None else "").strip().lower()
    if key in ("", "auto", "hybrid", "自动", "混合", "混合模式", "自动（显卡优先）"):
        return "hybrid"
    if key == "cpu":
        return "cpu"
    if key in ("gpu", "显卡", "cuda", "mps"):
        return "gpu"
    raise ValueError("未知的计算设备选项，可选：hybrid（混合）/ cpu / gpu")


def read_device_pref() -> str:
    for path in (SETTINGS_PATH, LEGACY_SETTINGS_PATH):
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("device") is not None:
                    return canonical_device_pref(data.get("device"))
        except Exception:  # noqa: BLE001
            log.warning("读取计算设备偏好失败：%s", path, exc_info=True)
    return DEFAULT_PREF


def save_device_pref(pref: str) -> None:
    key = canonical_device_pref(pref)
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"device": key}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(SETTINGS_PATH)
    except Exception:  # noqa: BLE001
        log.warning("保存计算设备偏好失败", exc_info=True)
