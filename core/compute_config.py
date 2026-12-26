"""声鉴 VoiceTrace · 算力模式配置（本机算力 / 远程算力 API）。

配置保存在 data/compute_settings.json（仅本机可读；API Key 以明文保存在本机文件，
界面接口只返回掩码）。环境变量可覆盖并锁定对应字段，适合公开部署或机房统一配置：

    VOICETRACE_COMPUTE_MODE=local|remote
    VOICETRACE_COMPUTE_API_URL=http://192.168.1.10:8766
    VOICETRACE_COMPUTE_API_KEY=xxxx

优先级：环境变量 > data/compute_settings.json > 默认值（local）。
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import DATA_DIR

log = logging.getLogger("voicetrace.compute_config")

SETTINGS_PATH = DATA_DIR / "compute_settings.json"
SETTINGS_VERSION = 1
_LOCK = threading.RLock()

ENV_MODE = "VOICETRACE_COMPUTE_MODE"
ENV_URL = "VOICETRACE_COMPUTE_API_URL"
ENV_KEY = "VOICETRACE_COMPUTE_API_KEY"

_KEEP = object()


class ComputeSettingsError(ValueError):
    """算力设置校验失败（面向用户的中文提示）。"""


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def normalize_api_url(raw: Any) -> str:
    """校验并规范化远程算力 API 根地址。

    允许 http/https、主机名/IP、端口与可选路径前缀（例如反向代理下的 /compute）；
    禁止内嵌账号密码、查询串和片段，避免 API Key 被带到非预期位置。
    """
    s = str(raw or "").strip()
    if not s:
        return ""
    if len(s) > 512:
        raise ComputeSettingsError("API 地址过长（最多 512 个字符）")
    if any(ch.isspace() for ch in s):
        raise ComputeSettingsError("API 地址不能包含空格")
    try:
        p = urlsplit(s)
    except Exception as e:  # noqa: BLE001
        raise ComputeSettingsError(f"API 地址格式不正确：{e}") from e
    if p.scheme.lower() not in ("http", "https"):
        raise ComputeSettingsError("API 地址必须以 http:// 或 https:// 开头")
    if not p.hostname:
        raise ComputeSettingsError("API 地址缺少主机名或 IP")
    if p.username or p.password:
        raise ComputeSettingsError("API 地址不要内嵌账号密码，请把 Key 填到 API Key 一栏")
    if p.query or p.fragment:
        raise ComputeSettingsError("API 地址不要带 ? 查询参数或 # 片段")
    try:
        _ = p.port  # 触发非法端口校验
    except ValueError as e:
        raise ComputeSettingsError(f"API 地址端口不合法：{e}") from e
    return s.rstrip("/")


def _normalize_mode(raw: Any, *, strict: bool = True) -> str:
    m = str(raw or "").strip().lower()
    if m in ("local", "remote"):
        return m
    if strict and m:
        raise ComputeSettingsError("算力模式只能是 local（本机算力）或 remote（远程算力 API）")
    return "local"


def _read_file() -> dict[str, Any]:
    try:
        if not SETTINGS_PATH.exists():
            return {}
        data = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:  # noqa: BLE001
        log.warning("读取 compute_settings.json 失败，按默认本机算力处理：%s", e)
        return {}


def load_settings() -> dict[str, Any]:
    """返回生效设置（含 api_key 明文，仅供服务端内部使用，禁止直接返回给前端）。"""
    with _LOCK:
        raw = _read_file()
        file_mode = _normalize_mode(raw.get("mode"), strict=False)
        file_url = str(raw.get("api_url") or "").strip().rstrip("/")
        file_key = str(raw.get("api_key") or "").strip()

        e_mode = _env(ENV_MODE).lower()
        e_url = _env(ENV_URL)
        e_key = _env(ENV_KEY)
        mode_locked = e_mode in ("local", "remote")
        url_locked = bool(e_url)
        key_locked = bool(e_key)

        mode = e_mode if mode_locked else file_mode
        if e_url:
            try:
                api_url = normalize_api_url(e_url)
            except ComputeSettingsError as e:
                log.warning("环境变量 %s 不合法，按未配置地址处理：%s", ENV_URL, e)
                api_url = ""
        else:
            api_url = file_url
        api_key = e_key if key_locked else file_key
        return {
            "mode": mode,
            "api_url": api_url,
            "api_key": api_key,
            "env_override": {"mode": mode_locked, "api_url": url_locked, "api_key": key_locked},
            "protected": bool(mode_locked or url_locked or key_locked),
            "file_exists": SETTINGS_PATH.exists(),
        }


def public_settings() -> dict[str, Any]:
    """可安全返回给浏览器/API 的设置视图（不包含 API Key 明文）。"""
    s = load_settings()
    key = s["api_key"]
    return {
        "mode": s["mode"],
        "api_url": s["api_url"],
        "has_key": bool(key),
        "key_hint": ("••••" + key[-4:]) if len(key) >= 4 else ("••••" if key else ""),
        "env_override": dict(s["env_override"]),
        "protected": bool(s["protected"]),
        "remote_ready": bool(s["mode"] == "remote" and s["api_url"] and key),
        "settings_file": str(SETTINGS_PATH),
    }


def update_settings(payload: dict[str, Any]) -> dict[str, Any]:
    """按前端表单更新设置并原子写盘；返回公开视图。"""
    if not isinstance(payload, dict):
        raise ComputeSettingsError("请求体必须是 JSON 对象")
    with _LOCK:
        cur = load_settings()
        ov = cur["env_override"]

        mode_raw = payload.get("mode")
        if mode_raw is None:
            mode = cur["mode"]
        else:
            mode = _normalize_mode(mode_raw)
        if ov["mode"] and mode != cur["mode"]:
            raise ComputeSettingsError(f"算力模式已被环境变量 {ENV_MODE} 固定为 {cur['mode']}，界面不能修改")

        if "api_url" in payload:
            api_url = normalize_api_url(payload.get("api_url"))
        else:
            api_url = cur["api_url"]
        if ov["api_url"] and api_url != cur["api_url"]:
            raise ComputeSettingsError(f"API 地址已被环境变量 {ENV_URL} 固定，界面不能修改")

        api_key = cur["api_key"]
        if payload.get("clear_key"):
            if ov["api_key"]:
                raise ComputeSettingsError(f"API Key 已被环境变量 {ENV_KEY} 固定，界面不能清除")
            api_key = ""
        new_key = payload.get("api_key")
        if isinstance(new_key, str) and new_key.strip():
            if ov["api_key"]:
                raise ComputeSettingsError(f"API Key 已被环境变量 {ENV_KEY} 固定，界面不能修改")
            api_key = new_key.strip()
            if len(api_key) > 512:
                raise ComputeSettingsError("API Key 过长（最多 512 个字符）")
            if any(ch in api_key for ch in "\r\n"):
                raise ComputeSettingsError("API Key 不能包含换行")

        if mode == "remote":
            if not api_url:
                raise ComputeSettingsError("切换远程算力前，请先填写远程算力节点的 API 地址")
            if not api_key:
                raise ComputeSettingsError("切换远程算力前，请先填写算力节点的 API Key")
        if not api_url and api_key and mode == "local":
            # 允许保留 Key 方便下次切回，但不允许只有 Key 没有地址时切远程（上方已拦截）
            pass

        to_save = {
            "version": SETTINGS_VERSION,
            "mode": mode,
            "api_url": api_url,
            "api_key": api_key,
            "updated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_PATH.with_name(SETTINGS_PATH.name + ".tmp")
        tmp.write_text(json.dumps(to_save, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, SETTINGS_PATH)
        try:
            os.chmod(SETTINGS_PATH, 0o600)
        except Exception:
            pass
        return public_settings()


def is_remote_mode() -> bool:
    return load_settings()["mode"] == "remote"