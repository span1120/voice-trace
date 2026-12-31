"""实时检测悬浮窗（默认 CASE-05 战术声鉴匣）的本地启动辅助。

网页端的「悬浮窗模式」按钮调用 ``/api/float/launch``：
- Windows 安装版 / 便携版：拉起 ``声鉴VoiceTrace.exe --float`` 原生 WinForms/WebView2 悬浮窗；
- macOS 原生 App 内：通过 ``voicetrace://float`` URL Scheme 通知 Swift 壳打开透明置顶 NSPanel；
- 源码运行或其他环境：返回浏览器独立小窗地址作为回退。
该模块只依赖标准库。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

_FLOAT_ARGS = ("--float",)


def float_exe_path(root: Path) -> Path | None:
    """查找承载原生悬浮窗的 WinForms 启动器（仅 Windows 安装版 / 便携版）。"""
    if sys.platform != "win32":
        return None
    for name in ("声鉴VoiceTrace.exe", "VoiceTraceFloat.exe"):
        p = root / name
        if p.is_file():
            return p
    return None


def _launch_macos_float(port: int, edition: str) -> dict[str, Any]:
    fallback = "/float?standalone=1&form=case"
    if os.environ.get("VOICETRACE_MAC_SHELL") != "1":
        return {
            "ok": False,
            "mode": "browser",
            "fallback_url": fallback,
            "message": "当前为 macOS 源码/命令行运行，改用浏览器独立小窗模式（安装 macOS 应用后可用原生置顶悬浮窗）。",
        }
    try:
        from .config import APP_VERSION  # noqa: PLC0415

        query = urlencode({"port": int(port), "edition": edition, "version": APP_VERSION})
        subprocess.Popen(
            ["/usr/bin/open", f"voicetrace://float?{query}"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "mode": "browser",
            "fallback_url": fallback,
            "message": f"macOS 原生悬浮窗启动失败，已回退为浏览器独立小窗：{exc}",
        }
    return {"ok": True, "mode": "native", "fallback_url": fallback, "port": int(port)}


def launch_float_window(port: int, root: Path, edition: str = "full") -> dict[str, Any]:
    """尝试启动原生置顶悬浮窗；失败时返回浏览器独立小窗的回退地址。"""
    fallback = "/float?standalone=1&form=case"
    if sys.platform == "darwin":
        return _launch_macos_float(int(port), edition)
    exe = float_exe_path(root)
    if exe is None:
        return {
            "ok": False,
            "mode": "browser",
            "fallback_url": fallback,
            "message": "当前为源码运行或未安装原生壳，改用浏览器独立小窗模式（同样可实时检测）。",
        }
    try:
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
            )
        env = os.environ.copy()
        env["VOICETRACE_FLOAT_PORT"] = str(int(port))
        subprocess.Popen(
            [str(exe), *_FLOAT_ARGS, f"--port={int(port)}"],
            cwd=str(root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "mode": "browser",
            "fallback_url": fallback,
            "message": f"原生悬浮窗启动失败，已回退为浏览器独立小窗：{exc}",
        }
    return {"ok": True, "mode": "native", "fallback_url": fallback, "port": int(port)}
