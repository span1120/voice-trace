"""声鉴 VoiceTrace · 按应用监听声音（Windows 进程回环采集）。

作用：让「实时检测 / 录音后鉴定 / 悬浮窗」可以直接监听某个应用程序发到扬声器的声音，
不需要安装 VB-CABLE / VoiceMeeter 等虚拟声卡，也不占用麦克风。

实现要点：
1. 枚举应用：Core Audio 会话（IAudioSessionManager2）+ 可见顶层窗口，得到应用进程 PID、名称、
   窗口标题与是否正在发声；没有会话的窗口应用也列出（播放后即可接入）。
2. 采集：Windows 10 Build 20438+ / Windows 11 的进程回环接口
   ``ActivateAudioInterfaceAsync(VAD\\Process_Loopback)`` + ``IAudioClient``，按 PID（含子进程树）
   抓取该应用渲染到任意输出设备的声音，再由 WASAPI 自动重采样为 16 kHz 单声道 Float32。
3. 静音补流：被监听应用暂时不出声时按实时速度补零，保证实时码表、切片、表单时钟连续。

全部通过 ctypes 调用系统 COM/Win32 接口，不新增第三方依赖；非 Windows 或系统版本过低时
``supported()`` 返回 False，前端会隐藏/禁用应用声音选项。
"""
from __future__ import annotations

import asyncio
import ctypes
import os
import queue
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from ctypes import wintypes
from typing import Any, Callable, Iterator

import numpy as np

# WINFUNCTYPE 仅存在于 Windows；非 Windows 下用 CFUNCTYPE 占位，保证模块可在 Linux CI 导入。
_WINFUN = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

SAMPLE_RATE = 16000
CHUNK_FRAMES = 1024
# 进程回环需要 Windows 10 Build 20438+（Windows 11 全部支持）。
_MIN_BUILD = 20438

HRESULT = ctypes.c_long
ULONG = ctypes.c_ulong

# --------------------------------------------------------------------------- #
# 通用工具
# --------------------------------------------------------------------------- #


def _is_windows() -> bool:
    return os.name == "nt"


def _windows_build() -> int:
    if not _is_windows():
        return 0
    try:
        return int(sys.getwindowsversion().build)
    except Exception:  # noqa: BLE001
        return 0


def supported() -> tuple[bool, str]:
    """当前系统是否支持按应用进程回环采集。"""
    if not _is_windows():
        return False, "「监听应用声音」仅支持 Windows 10 2004 及以上 / Windows 11"
    build = _windows_build()
    if build < _MIN_BUILD:
        return False, f"当前 Windows Build {build} 不支持按应用回环采集，请使用 Windows 10 2004 及以上或 Windows 11"
    return True, ""


def _guid(text: str) -> Any:
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _gptr(guid: Any) -> ctypes.c_void_p:
    return ctypes.cast(guid, ctypes.c_void_p)


def _check(hr: int, what: str) -> None:
    if hr is not None and hr < 0:
        raise OSError(f"{what} 失败（HRESULT 0x{hr & 0xFFFFFFFF:08X}）")


def _ptr_value(ptr: Any) -> int:
    if isinstance(ptr, ctypes.c_void_p):
        return int(ptr.value or 0)
    if hasattr(ptr, "value") and isinstance(getattr(ptr, "value"), int):
        return int(ptr.value)
    return int(ptr)


def _com_call(ptr: Any, index: int, restype: Any, argtypes: list[Any], *args: Any) -> Any:
    addr = _ptr_value(ptr)
    if not addr:
        raise OSError("空 COM 指针")
    vtbl = ctypes.cast(addr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = _WINFUN(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
    return fn(addr, *args)


def _release(ptr: Any) -> None:
    if ptr:
        try:
            _com_call(ptr, 2, ULONG, [])
        except Exception:  # noqa: BLE001
            pass


def _qi(ptr: Any, iid_text: str) -> ctypes.c_void_p:
    iid = _guid(iid_text)
    out = ctypes.c_void_p()
    hr = _com_call(ptr, 0, HRESULT, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)], _gptr(iid), ctypes.byref(out))
    _check(hr, "QueryInterface")
    return out


# --------------------------------------------------------------------------- #
# 应用枚举：Core Audio 会话 + 顶层窗口
# --------------------------------------------------------------------------- #

_IID_IMMDEVICE_ENUMERATOR = "A95664D2-9614-4F35-A746-DE8DB63617E6"
_CLSID_MMDEVICE_ENUMERATOR = "BCDE0395-E52F-467C-8E3D-C4579291692E"
_IID_IAUDIO_SESSION_MANAGER2 = "77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"
_IID_IAUDIO_SESSION_CONTROL2 = "BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"


def _open_default_render_sessions() -> list[tuple[int, int]]:
    """返回默认输出设备上的音频会话 [(pid, state)]；state: 0 空闲 1 正在发声 2 已过期。"""
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = HRESULT
    ole32.CoUninitialize.argtypes = []
    ole32.CoCreateInstance.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    ]
    ole32.CoCreateInstance.restype = HRESULT
    co_hr = ole32.CoInitializeEx(None, 0x0)  # COINIT_MULTITHREADED
    enumerator = ctypes.c_void_p()
    manager = ctypes.c_void_p()
    session_enum = ctypes.c_void_p()
    out: list[tuple[int, int]] = []
    try:
        clsid = _guid(_CLSID_MMDEVICE_ENUMERATOR)
        iid = _guid(_IID_IMMDEVICE_ENUMERATOR)
        hr = ole32.CoCreateInstance(
            _gptr(clsid), None, 23, _gptr(iid), ctypes.byref(enumerator)  # CLSCTX_ALL
        )
        _check(hr, "创建音频设备枚举器")
        device = ctypes.c_void_p()
        # IMMDeviceEnumerator vtable 4: GetDefaultAudioEndpoint(eRender=0, eConsole=0, &device)
        hr = _com_call(enumerator, 4, HRESULT, [ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)], 0, 0, ctypes.byref(device))
        _check(hr, "读取默认输出设备")
        try:
            iid_mgr = _guid(_IID_IAUDIO_SESSION_MANAGER2)
            # IMMDevice vtable 3: Activate(riid, CLSCTX_ALL, NULL, &mgr)
            hr = _com_call(device, 3, HRESULT, [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                           _gptr(iid_mgr), 23, None, ctypes.byref(manager))
            _check(hr, "打开音频会话管理器")
            # IAudioSessionManager2 vtable 5: GetSessionEnumerator(&session_enum)
            hr = _com_call(manager, 5, HRESULT, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(session_enum))
            _check(hr, "枚举音频会话")
            count = ctypes.c_int(0)
            # IAudioSessionEnumerator vtable 3: GetCount(int*)
            hr = _com_call(session_enum, 3, HRESULT, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(count))
            _check(hr, "读取音频会话数量")
            for i in range(max(0, count.value)):
                control = ctypes.c_void_p()
                # IAudioSessionEnumerator vtable 4: GetSession(index, IAudioSessionControl**)
                hr = _com_call(session_enum, 4, HRESULT, [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)], i, ctypes.byref(control))
                if hr < 0 or not control.value:
                    continue
                try:
                    ctl2 = _qi(control, _IID_IAUDIO_SESSION_CONTROL2)
                    try:
                        state = ctypes.c_int(0)
                        # IAudioSessionControl vtable 3: GetState
                        hr_s = _com_call(ctl2, 3, HRESULT, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(state))
                        if hr_s < 0 or state.value == 2:
                            continue
                        # IAudioSessionControl2 vtable 15: IsSystemSoundsSession
                        hr_sys = _com_call(ctl2, 15, HRESULT, [])
                        if hr_sys == 0:  # S_OK = 系统提示音
                            continue
                        pid = ctypes.c_uint32(0)
                        # IAudioSessionControl2 vtable 14: GetProcessId
                        hr_p = _com_call(ctl2, 14, HRESULT, [ctypes.POINTER(ctypes.c_uint32)], ctypes.byref(pid))
                        if hr_p < 0 or pid.value == 0:
                            continue
                        out.append((int(pid.value), int(state.value)))
                    finally:
                        _release(ctl2)
                finally:
                    _release(control)
        finally:
            _release(device)
    finally:
        _release(session_enum)
        _release(manager)
        _release(enumerator)
        if co_hr >= 0:
            try:
                ole32.CoUninitialize()
            except Exception:  # noqa: BLE001
                pass
    return out


def _process_name(pid: int) -> str:
    if pid <= 0:
        return ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
    except Exception:  # noqa: BLE001
        pass
    finally:
        kernel32.CloseHandle(handle)
    return ""


def _visible_windows() -> dict[int, str]:
    """可见顶层窗口 {pid: 标题}（同一进程取标题最长者）。"""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    EnumProc = _WINFUN(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    found: dict[int, str] = {}

    @EnumProc
    def _cb(hwnd: int, _lparam: int) -> bool:
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0 or length > 260:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = (buf.value or "").strip()
            if not title:
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value:
                old = found.get(pid.value, "")
                if len(title) > len(old):
                    found[pid.value] = title
        except Exception:  # noqa: BLE001
            return True
        return True

    try:
        user32.EnumWindows(_cb, 0)
    except Exception:  # noqa: BLE001
        pass
    return found


def _pid_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    if not _is_windows():
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = wintypes.DWORD(0)
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return code.value == 259  # STILL_ACTIVE
        return False
    finally:
        kernel32.CloseHandle(handle)


def _clean_name(name: str) -> str:
    return name[:-4] if name.lower().endswith(".exe") else name


def list_audio_apps() -> dict[str, Any]:
    """列出可监听的应用声音来源。"""
    ok, reason = supported()
    if not ok:
        return {"supported": False, "reason": reason, "apps": []}
    self_pid = os.getpid()
    win_titles = _visible_windows()
    name_cache: dict[int, str] = {}

    def pname(pid: int) -> str:
        if pid not in name_cache:
            name_cache[pid] = _process_name(pid) or f"应用 {pid}"
        return name_cache[pid]

    entries: dict[int, dict[str, Any]] = {}
    try:
        sessions = _open_default_render_sessions()
    except Exception:  # noqa: BLE001
        sessions = []

    # 同一 PID 可能有多个会话：取最活跃的状态（正在发声 > 空闲）。
    by_pid: dict[int, int] = {}
    for spid, sstate in sessions:
        if spid <= 0 or spid == self_pid:
            continue
        prev = by_pid.get(spid)
        if prev is None or sstate > prev:
            by_pid[spid] = sstate

    for spid, sstate in sorted(by_pid.items(), key=lambda kv: (-kv[1], kv[0])):
        proc_name = pname(spid)
        if proc_name.lower() in {"audiodg.exe"}:
            continue
        title = win_titles.get(spid, "")
        label = title or _clean_name(proc_name)
        entries[spid] = {
            "pid": spid,
            "name": _clean_name(proc_name),
            "exe": proc_name,
            "title": title,
            "label": label,
            "state": "active" if sstate == 1 else "inactive",
            "active": sstate == 1,
            "has_session": True,
        }

    # 窗口里出现、但当前还没有音频会话的应用也列出（先选应用、再开始播放即可接入）。
    for wpid, title in win_titles.items():
        if wpid <= 0 or wpid == self_pid or wpid in entries:
            continue
        proc_name = pname(wpid)
        if proc_name.lower() in {"applicationframehost.exe", "systemsettings.exe", "audiodg.exe"}:
            continue
        entries[wpid] = {
            "pid": wpid,
            "name": _clean_name(proc_name),
            "exe": proc_name,
            "title": title,
            "label": title or _clean_name(proc_name),
            "state": "window",
            "active": False,
            "has_session": False,
        }

    order = {"active": 0, "inactive": 1, "window": 2}
    apps = sorted(entries.values(), key=lambda a: (order.get(a["state"], 9), a["label"].lower(), a["pid"]))
    return {
        "supported": True,
        "reason": "",
        "apps": apps,
        "platform": "Windows " + str(_windows_build()),
    }


def describe_app(pid: int) -> dict[str, Any]:
    """在列表里查找某个 PID 的信息（找不到时返回带进程名的占位）。"""
    try:
        for a in list_audio_apps().get("apps", []):
            if int(a.get("pid", 0)) == int(pid):
                return a
    except Exception:  # noqa: BLE001
        pass
    exe = _process_name(pid) if pid > 0 else ""
    return {
        "pid": int(pid),
        "name": _clean_name(exe),
        "exe": exe,
        "title": "",
        "label": _clean_name(exe) or f"应用 {pid}",
        "state": "unknown",
        "active": False,
        "has_session": False,
    }


# --------------------------------------------------------------------------- #
# 进程回环采集（WASAPI process loopback）
# --------------------------------------------------------------------------- #

_IID_IAUDIO_CLIENT = "1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"
_IID_IAUDIO_CAPTURE_CLIENT = "C8ADBD64-E71E-48A0-A4DE-185C395CD317"
_VIRTUAL_DEVICE_PROCESS_LOOPBACK = "VAD\\Process_Loopback"
_VT_BLOB = 65

_AUDCLNT_SHAREMODE_SHARED = 0
_AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
_AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
_AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY = 0x08000000
_AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
_AUDCLNT_BUFFERFLAGS_SILENT = 0x2
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102


class _BLOB(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.ULONG), ("pBlobData", ctypes.c_void_p)]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wintypes.USHORT),
        ("wReserved1", wintypes.USHORT),
        ("wReserved2", wintypes.USHORT),
        ("wReserved3", wintypes.USHORT),
        ("blob", _BLOB),
    ]


class _PROCESS_LOOPBACK_PARAMS(ctypes.Structure):
    _fields_ = [("TargetProcessId", wintypes.DWORD), ("ProcessLoopbackMode", ctypes.c_int)]


class _ACTIVATION_PARAMS(ctypes.Structure):
    _fields_ = [("ActivationType", ctypes.c_int), ("ProcessLoopbackParams", _PROCESS_LOOPBACK_PARAMS)]


class _WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _Handler(ctypes.Structure):
    _fields_ = [("vtbl", ctypes.POINTER(ctypes.c_void_p))]


_CB_QI = _WINFUN(HRESULT, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
_CB_REF = _WINFUN(ULONG, ctypes.c_void_p)
_CB_COMPLETED = _WINFUN(HRESULT, ctypes.c_void_p, ctypes.c_void_p)


def _activate_process_loopback(pid: int, timeout: float = 6.0) -> ctypes.c_void_p:
    """同步等待 ActivateAudioInterfaceAsync 完成并返回 IAudioClient*。调用线程需已初始化 COM。"""
    mmdevapi = ctypes.WinDLL("mmdevapi")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32")

    mmdevapi.ActivateAudioInterfaceAsync.argtypes = [
        wintypes.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(_PROPVARIANT), ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    ]
    mmdevapi.ActivateAudioInterfaceAsync.restype = HRESULT
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.SetEvent.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    event = kernel32.CreateEventW(None, False, False, None)
    if not event:
        raise OSError("无法创建音频激活事件")
    state: dict[str, Any] = {"event": event, "op": None, "addr": 0}

    def _qi(_self: int, _riid: int, ppv: Any) -> int:
        try:
            if ppv:
                ppv[0] = state["addr"]
            return 0
        except Exception:  # noqa: BLE001
            return -2147467259  # E_FAIL

    def _addref(_self: int) -> int:
        return 2

    def _release_cb(_self: int) -> int:
        return 1

    def _completed(_self: int, operation: int) -> int:
        try:
            state["op"] = operation
            kernel32.SetEvent(state["event"])
        except Exception:  # noqa: BLE001
            pass
        return 0

    qi_cb = _CB_QI(_qi)
    add_cb = _CB_REF(_addref)
    rel_cb = _CB_REF(_release_cb)
    done_cb = _CB_COMPLETED(_completed)
    vtable = (ctypes.c_void_p * 4)(
        ctypes.cast(qi_cb, ctypes.c_void_p).value,
        ctypes.cast(add_cb, ctypes.c_void_p).value,
        ctypes.cast(rel_cb, ctypes.c_void_p).value,
        ctypes.cast(done_cb, ctypes.c_void_p).value,
    )
    handler = _Handler()
    handler.vtbl = ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p))
    state["addr"] = ctypes.addressof(handler)

    activation = _ACTIVATION_PARAMS()
    activation.ActivationType = 1  # AUDIOCLIENT_ACTIVATION_TYPE_PROCESS_LOOPBACK
    activation.ProcessLoopbackParams.TargetProcessId = int(pid)
    activation.ProcessLoopbackParams.ProcessLoopbackMode = 0  # INCLUDE_TARGET_PROCESS_TREE

    prop = _PROPVARIANT()
    prop.vt = _VT_BLOB
    prop.blob.cbSize = ctypes.sizeof(activation)
    prop.blob.pBlobData = ctypes.addressof(activation)

    op = ctypes.c_void_p()
    iid_client = _guid(_IID_IAUDIO_CLIENT)
    hr = mmdevapi.ActivateAudioInterfaceAsync(
        _VIRTUAL_DEVICE_PROCESS_LOOPBACK, _gptr(iid_client), ctypes.byref(prop), ctypes.addressof(handler), ctypes.byref(op)
    )
    if hr < 0:
        kernel32.CloseHandle(event)
        _check(hr, "启动进程音频回环")
    client = ctypes.c_void_p()
    try:
        wait = kernel32.WaitForSingleObject(event, int(timeout * 1000))
        if wait != _WAIT_OBJECT_0:
            raise TimeoutError("等待进程音频回环激活超时")
        if not op.value:
            op.value = state["op"] or 0
        if not op.value:
            raise OSError("进程音频回环未返回操作对象")
        act_hr = HRESULT(0)
        # IActivateAudioInterfaceAsyncOperation vtable 3: GetActivateResult(HRESULT*, IUnknown**)
        hr2 = _com_call(op, 3, HRESULT, [ctypes.POINTER(HRESULT), ctypes.POINTER(ctypes.c_void_p)],
                        ctypes.byref(act_hr), ctypes.byref(client))
        _check(hr2, "获取进程音频回环激活结果")
        _check(int(act_hr.value), "进程音频回环激活失败")
        if not client.value:
            raise OSError("进程音频回环未返回音频客户端")
    finally:
        if op.value:
            _release(op)
        kernel32.CloseHandle(event)
    return client


def _pid_still_running(pid: int) -> bool:
    """进程是否仍在运行；无权限查询时按仍在运行处理（避免误报）。"""
    if not _is_windows():
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        return ctypes.get_last_error() == 5  # 拒绝访问：假定仍在运行
    try:
        code = wintypes.DWORD(0)
        if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return code.value == 259
        return True
    finally:
        kernel32.CloseHandle(handle)


@dataclass
class _CaptureState:
    capture_client: ctypes.c_void_p
    audio_client: ctypes.c_void_p
    sample_event: Any
    stop_event: threading.Event


def _stream_impl(
    pid: int,
    stop_event: threading.Event,
    on_ready: Callable[[], None] | None = None,
) -> Iterator[np.ndarray]:
    """在当前线程执行进程回环采集，持续 yield 16 kHz 单声道 Float32 块（含静音补流）。"""
    ok, reason = supported()
    if not ok:
        raise RuntimeError(reason)
    if not _pid_still_running(pid):
        raise ProcessLookupError("被监听的应用程序已退出")

    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = HRESULT
    ole32.CoUninitialize.argtypes = []
    co_hr = ole32.CoInitializeEx(None, 0x0)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    audio_client = ctypes.c_void_p()
    capture_client = ctypes.c_void_p()
    sample_event = None
    started = False
    try:
        try:
            audio_client = _activate_process_loopback(pid)
        except Exception as exc:
            raise RuntimeError(f"无法接入该应用的音频回环：{exc}") from exc

        wfx = _WAVEFORMATEX()
        wfx.wFormatTag = 3  # WAVE_FORMAT_IEEE_FLOAT
        wfx.nChannels = 1
        wfx.nSamplesPerSec = SAMPLE_RATE
        wfx.wBitsPerSample = 32
        wfx.nBlockAlign = 4
        wfx.nAvgBytesPerSec = SAMPLE_RATE * 4
        wfx.cbSize = 0

        flags = (
            _AUDCLNT_STREAMFLAGS_LOOPBACK
            | _AUDCLNT_STREAMFLAGS_EVENTCALLBACK
            | _AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
            | _AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY
        )
        # IAudioClient vtable 3: Initialize(shareMode, streamFlags, hnsBufferDuration, hnsPeriodicity, format, sessionGuid)
        hr = _com_call(
            audio_client, 3, HRESULT,
            [ctypes.c_int, wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong, ctypes.POINTER(_WAVEFORMATEX), ctypes.c_void_p],
            _AUDCLNT_SHAREMODE_SHARED, flags, 2_000_000, 0, ctypes.byref(wfx), None,
        )
        if hr < 0:
            # 部分驱动要求固定缓冲区；再尝试 0（由音频引擎决定）与 100ms。
            for dur in (0, 1_000_000):
                hr = _com_call(
                    audio_client, 3, HRESULT,
                    [ctypes.c_int, wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong, ctypes.POINTER(_WAVEFORMATEX), ctypes.c_void_p],
                    _AUDCLNT_SHAREMODE_SHARED, flags, dur, 0, ctypes.byref(wfx), None,
                )
                if hr >= 0:
                    break
        _check(hr, "初始化进程回环音频流")

        iid_cap = _guid(_IID_IAUDIO_CAPTURE_CLIENT)
        # IAudioClient vtable 14: GetService(riid, void**)
        hr = _com_call(audio_client, 14, HRESULT, [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                       _gptr(iid_cap), ctypes.byref(capture_client))
        _check(hr, "获取音频采集客户端")

        sample_event = kernel32.CreateEventW(None, False, False, None)
        if not sample_event:
            raise OSError("无法创建音频采样事件")
        # IAudioClient vtable 13: SetEventHandle(handle)
        hr = _com_call(audio_client, 13, HRESULT, [wintypes.HANDLE], sample_event)
        _check(hr, "绑定音频采样事件")
        # IAudioClient vtable 10: Start()
        hr = _com_call(audio_client, 10, HRESULT, [])
        _check(hr, "启动进程回环采集")
        started = True
        if on_ready is not None:
            try:
                on_ready()
            except Exception:  # noqa: BLE001
                pass

        chunk_bytes = CHUNK_FRAMES * 4
        pending = np.zeros(0, dtype=np.float32)
        t0 = time.monotonic()
        emitted_frames = 0
        last_exit_check = t0
        silent_gap = int(0.08 * SAMPLE_RATE)

        while not stop_event.is_set():
            wait_ms = 30
            wr = kernel32.WaitForSingleObject(sample_event, wait_ms)
            if wr == _WAIT_OBJECT_0:
                while not stop_event.is_set():
                    next_packets = ctypes.c_uint32(0)
                    # IAudioCaptureClient vtable 5: GetNextPacketSize(UINT32*)
                    hr = _com_call(capture_client, 5, HRESULT, [ctypes.POINTER(ctypes.c_uint32)], ctypes.byref(next_packets))
                    if hr < 0:
                        _check(hr, "读取音频包大小")
                    if next_packets.value == 0:
                        break
                    data_ptr = ctypes.c_void_p()
                    frames = ctypes.c_uint32(0)
                    flags_out = ctypes.c_uint32(0)
                    # IAudioCaptureClient vtable 3: GetBuffer(BYTE**, UINT32*, DWORD*, UINT64*, UINT64*)
                    hr = _com_call(
                        capture_client, 3, HRESULT,
                        [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
                         ctypes.c_void_p, ctypes.c_void_p],
                        ctypes.byref(data_ptr), ctypes.byref(frames), ctypes.byref(flags_out), None, None,
                    )
                    if hr < 0:
                        _check(hr, "读取音频数据")
                    n = int(frames.value)
                    try:
                        if n > 0:
                            if (flags_out.value & _AUDCLNT_BUFFERFLAGS_SILENT) or not data_ptr.value:
                                part = np.zeros(n, dtype=np.float32)
                            else:
                                arr = (ctypes.c_float * n).from_address(int(data_ptr.value))
                                part = np.ctypeslib.as_array(arr).copy()
                            pending = np.concatenate((pending, part)) if pending.size else part
                    finally:
                        # IAudioCaptureClient vtable 4: ReleaseBuffer(UINT32)
                        _com_call(capture_client, 4, HRESULT, [ctypes.c_uint32], n)
            # 发出完整的定长块
            while pending.size >= CHUNK_FRAMES and not stop_event.is_set():
                chunk = pending[:CHUNK_FRAMES].copy()
                pending = pending[CHUNK_FRAMES:]
                emitted_frames += CHUNK_FRAMES
                yield chunk
            # 被监听应用暂时不出声：按实时速度补静音，保持码表、计时与录音时间轴连续
            if pending.size == 0 and not stop_event.is_set():
                elapsed_frames = int((time.monotonic() - t0) * SAMPLE_RATE)
                while elapsed_frames - emitted_frames >= CHUNK_FRAMES and not stop_event.is_set():
                    emitted_frames += CHUNK_FRAMES
                    yield np.zeros(CHUNK_FRAMES, dtype=np.float32)
            # 限制异常积压（例如应用刚启动时的一次性突发），避免越听越延迟
            if pending.size > SAMPLE_RATE * 2:
                pending = pending[-SAMPLE_RATE:]
            now = time.monotonic()
            if now - last_exit_check >= 0.8:
                last_exit_check = now
                if not _pid_still_running(pid):
                    raise ProcessLookupError("被监听的应用程序已退出")
            # 若本轮到数据不足一块且距上次静音补流尚不到 80ms，短暂休眠避免空转
            if wr != _WAIT_OBJECT_0 and pending.size < CHUNK_FRAMES:
                time.sleep(0.01)
    finally:
        if started:
            try:
                _com_call(audio_client, 11, HRESULT, [])  # IAudioClient::Stop
            except Exception:  # noqa: BLE001
                pass
        _release(capture_client)
        _release(audio_client)
        if sample_event:
            kernel32.CloseHandle(sample_event)
        if co_hr >= 0:
            try:
                ole32.CoUninitialize()
            except Exception:  # noqa: BLE001
                pass


def stream_process_audio(
    pid: int,
    stop_event: threading.Event,
    on_ready: Callable[[], None] | None = None,
) -> Iterator[np.ndarray]:
    """迭代指定 PID 的 16 kHz 单声道 Float32 音频块（1024 帧/块，静音时补零）。"""
    return _stream_impl(int(pid), stop_event, on_ready)


# --------------------------------------------------------------------------- #
# FastAPI WebSocket 桥接：把后端抓到的 PCM 二进制推给浏览器
# --------------------------------------------------------------------------- #


async def serve_app_audio_ws(ws: Any, pid: int) -> None:
    """供 FastAPI 端点调用：推送 ``app_audio_ready`` JSON，随后二进制 Float32 块。"""
    ok, reason = supported()
    if not ok:
        try:
            await ws.send_json({"type": "app_audio_error", "message": reason})
            await ws.close()
        except Exception:  # noqa: BLE001
            pass
        return
    if not pid or not _pid_still_running(pid):
        try:
            await ws.send_json({"type": "app_audio_error", "message": "所选应用不存在或已退出，请刷新应用列表后重选。"})
            await ws.close()
        except Exception:  # noqa: BLE001
            pass
        return

    info = await asyncio.to_thread(describe_app, pid)
    stop_event = threading.Event()
    q: "queue.Queue[tuple[str, Any]]" = queue.Queue(maxsize=64)
    loop = asyncio.get_running_loop()

    def producer() -> None:
        def _ready() -> None:
            try:
                q.put_nowait(("ready", None))
            except Exception:  # noqa: BLE001
                pass

        try:
            gen = stream_process_audio(pid, stop_event, on_ready=_ready)
            for chunk in gen:
                if stop_event.is_set():
                    break
                while not stop_event.is_set():
                    try:
                        q.put(("chunk", chunk), timeout=0.25)
                        break
                    except queue.Full:
                        continue
        except ProcessLookupError as exc:
            if not stop_event.is_set():
                try:
                    q.put(("error", str(exc) or "被监听的应用程序已退出"), timeout=0.5)
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            if not stop_event.is_set():
                try:
                    q.put(("error", f"无法监听该应用的声音：{exc}"), timeout=0.5)
                except Exception:  # noqa: BLE001
                    pass
        finally:
            if not stop_event.is_set():
                try:
                    q.put(("done", None), timeout=0.5)
                except Exception:  # noqa: BLE001
                    pass

    thread = threading.Thread(target=producer, name=f"vt-app-audio-{pid}", daemon=True)
    thread.start()
    try:
        while True:
            try:
                kind, payload = await asyncio.to_thread(q.get, True, 0.2)
            except queue.Empty:
                if not thread.is_alive():
                    break
                continue
            if kind == "ready":
                await ws.send_json({
                    "type": "app_audio_ready",
                    "pid": pid,
                    "name": info.get("label") or info.get("name") or f"应用 {pid}",
                    "sample_rate": SAMPLE_RATE,
                })
            elif kind == "chunk":
                try:
                    await ws.send_bytes(payload.tobytes())
                except Exception:  # noqa: BLE001
                    break
            elif kind == "error":
                try:
                    await ws.send_json({"type": "app_audio_error", "message": str(payload)})
                except Exception:  # noqa: BLE001
                    pass
                break
            elif kind == "done":
                break
    finally:
        stop_event.set()
        thread.join(timeout=2.5)
        try:
            if thread.is_alive():
                # 不阻塞事件循环：最后尝试关闭一次
                await ws.close()
        except Exception:  # noqa: BLE001
            pass
        finally:
            # 确保 producer 能尽快退出：如果仍阻塞在队列上，清空队列
            try:
                while True:
                    q.get_nowait()
            except Exception:  # noqa: BLE001
                pass
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass


def parse_app_option(value: str) -> tuple[int, str]:
    """解析前端下拉值 ``app:<pid>|<urlencoded label>`` -> (pid, label)。"""
    raw = str(value or "")
    if not raw.startswith("app:"):
        return 0, ""
    body = raw[4:]
    pid_part, _, label_part = body.partition("|")
    try:
        pid = int(pid_part)
    except Exception:  # noqa: BLE001
        pid = 0
    if pid <= 0:
        return 0, ""
    try:
        from urllib.parse import unquote
        label = unquote(label_part or "")
    except Exception:  # noqa: BLE001
        label = label_part or ""
    return pid, label


# --------------------------------------------------------------------------- #
# macOS：Core Audio Process Tap 委托（app_audio 作为跨平台统一入口）
# --------------------------------------------------------------------------- #
if sys.platform == "darwin":
    from . import mac_audio as _mac_audio  # noqa: E402

    def supported() -> tuple[bool, str]:  # type: ignore[no-redef]
        return _mac_audio.supported()

    def list_audio_apps() -> dict[str, Any]:  # type: ignore[no-redef]
        return _mac_audio.list_audio_apps()

    def describe_app(pid: int) -> dict[str, Any]:  # type: ignore[no-redef]
        return _mac_audio.describe_app(pid)

    def stream_process_audio(  # type: ignore[no-redef]
        pid: int,
        stop_event: threading.Event,
        on_ready: Callable[[], None] | None = None,
    ) -> Iterator[np.ndarray]:
        return _mac_audio.stream_process_audio(pid, stop_event, on_ready)
