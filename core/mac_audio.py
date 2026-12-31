"""声鉴 VoiceTrace · macOS 按应用监听声音（Core Audio Process Tap，macOS 14.2+）。

通过 App 包内嵌的原生助手 ``VoiceTraceAudioHelper`` 调用 Core Audio Taps：
- ``--list``：列出正在运行的应用，并标记是否已接入音频（正在播放/曾打开音频会话）；
- ``--capture --pids ...``：对指定应用进程及其子进程创建私有 Process Tap + 聚合设备，
  把声音以 Float32 单声道、原生采样率从 stdout 输出，Python 侧流式重采样到 16 kHz。

不需要安装 BlackHole / Soundflower 等虚拟声卡，也不占用麦克风；首次采集时系统会弹出
「系统音频录制」权限提示（需要 Info.plist 中的 NSAudioCaptureUsageDescription）。
"""
from __future__ import annotations

import json
import math
import os
import platform
import select
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

import numpy as np

SAMPLE_RATE = 16000
CHUNK_FRAMES = 1024


def _helper_path() -> Path | None:
    candidates: list[Path] = []
    env = os.environ.get("VOICETRACE_AUDIO_HELPER", "").strip()
    if env:
        candidates.append(Path(env))
    try:
        exe = Path(sys.executable).resolve()
        candidates.append(exe.parent.parent / "Helpers" / "VoiceTraceAudioHelper.app" / "Contents" / "MacOS" / "VoiceTraceAudioHelper")
        candidates.append(exe.parent.parent / "Helpers" / "VoiceTraceAudioHelper")
        candidates.append(exe.parent / "VoiceTraceAudioHelper")
    except Exception:  # noqa: BLE001
        pass
    try:
        root = Path(__file__).resolve().parent.parent
        candidates.append(root / "mac" / ".build" / "release" / "VoiceTraceAudioHelper")
        candidates.append(root / "mac" / ".build" / "arm64-apple-macosx" / "release" / "VoiceTraceAudioHelper")
    except Exception:  # noqa: BLE001
        pass
    for p in candidates:
        try:
            if p.is_file() and os.access(p, os.X_OK):
                return p
        except Exception:  # noqa: BLE001
            continue
    return None


def supported() -> tuple[bool, str]:
    """当前 macOS 是否支持 Core Audio Process Tap 按应用采集。"""
    if sys.platform != "darwin":
        return False, "「监听应用声音」的 macOS 采集仅在 macOS 上可用"
    ver = platform.mac_ver()[0] or "0"
    try:
        major, minor = (int(x) for x in (ver.split(".") + ["0", "0"])[:2])
    except Exception:  # noqa: BLE001
        major, minor = 0, 0
    if (major, minor) < (14, 2):
        return False, f"当前 macOS {ver} 不支持 Core Audio Process Tap，需要 macOS 14.2 及以上（Sonoma 14.2+）"
    if platform.machine() not in ("arm64", "aarch64"):
        return False, "当前版本仅支持 Apple Silicon（M 系列芯片）Mac"
    if _helper_path() is None:
        return False, "未找到 VoiceTraceAudioHelper，请使用已安装的 macOS 应用版本"
    return True, ""


def _run_helper_json(args: list[str], timeout: float = 6.0) -> dict[str, Any]:
    helper = _helper_path()
    if helper is None:
        raise RuntimeError("未找到 VoiceTraceAudioHelper")
    proc = subprocess.run(
        [str(helper), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    out = (proc.stdout or "").strip()
    if proc.returncode != 0:
        detail = (proc.stderr or out or f"退出码 {proc.returncode}").strip()
        raise RuntimeError(detail)
    try:
        data = json.loads(out.splitlines()[-1]) if out else {}
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"解析音频助手输出失败：{exc}") from exc
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(str(data.get("error")))
    return data if isinstance(data, dict) else {}


def list_audio_apps() -> dict[str, Any]:
    ok, reason = supported()
    if not ok:
        return {"supported": False, "reason": reason, "apps": []}
    try:
        data = _run_helper_json(["--list"])
    except Exception as exc:  # noqa: BLE001
        return {"supported": False, "reason": f"读取 macOS 应用音频列表失败：{exc}", "apps": []}
    apps: list[dict[str, Any]] = []
    for item in data.get("apps") or []:
        try:
            pid = int(item.get("pid") or 0)
        except Exception:  # noqa: BLE001
            continue
        if pid <= 0 or pid == os.getpid():
            continue
        name = str(item.get("name") or f"应用 {pid}").strip() or f"应用 {pid}"
        active = bool(item.get("active"))
        apps.append({
            "pid": pid,
            "name": name,
            "exe": str(item.get("bundle_id") or name),
            "title": "",
            "label": name,
            "bundle_id": str(item.get("bundle_id") or ""),
            "state": "active" if active else "window",
            "active": active,
            "has_session": active,
        })
    apps.sort(key=lambda a: (0 if a["active"] else 1, a["label"].lower(), a["pid"]))
    return {
        "supported": True,
        "reason": "",
        "apps": apps,
        "platform": f"macOS {platform.mac_ver()[0]}",
        "note": "首次选择应用开始监听时，系统会请求「系统音频录制」权限；请选择要监听的应用并播放声音。",
    }


def describe_app(pid: int) -> dict[str, Any]:
    try:
        for a in list_audio_apps().get("apps", []):
            if int(a.get("pid", 0)) == int(pid):
                return a
    except Exception:  # noqa: BLE001
        pass
    return {
        "pid": int(pid),
        "name": f"应用 {pid}",
        "exe": "",
        "title": "",
        "label": f"应用 {pid}",
        "state": "unknown",
        "active": False,
        "has_session": False,
    }


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:  # noqa: BLE001
        return False


def _descendant_pids(root_pid: int) -> list[int]:
    """包含 root_pid 及其所有子进程：兼容 Chrome/Electron 等由 helper 进程发声的应用。"""
    edges: dict[int, list[int]] = {}
    try:
        out = subprocess.run(
            ["ps", "-axo", "pid=,ppid="],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3,
            text=True,
        ).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2:
                try:
                    p, pp = int(parts[0]), int(parts[1])
                except ValueError:
                    continue
                edges.setdefault(pp, []).append(p)
    except Exception:  # noqa: BLE001
        pass
    seen = {int(root_pid)}
    queue = [int(root_pid)]
    while queue:
        cur = queue.pop()
        for child in edges.get(cur, []):
            if child not in seen:
                seen.add(child)
                queue.append(child)
    return sorted(seen)


class _StreamingResampler:
    """把原生采样率（通常 44.1/48 kHz）流式重采样到 16 kHz，带 32 样本重叠避免块边界爆音。"""

    def __init__(self, src_rate: int) -> None:
        self.src_rate = int(src_rate or SAMPLE_RATE)
        if self.src_rate == SAMPLE_RATE:
            self.up, self.down = 1, 1
        else:
            g = math.gcd(SAMPLE_RATE, self.src_rate)
            self.up = SAMPLE_RATE // g
            self.down = self.src_rate // g
        self._tail = np.zeros(0, dtype=np.float32)

    def process(self, samples: np.ndarray) -> np.ndarray:
        arr = np.asarray(samples, dtype=np.float32).reshape(-1)
        if arr.size == 0:
            return arr
        if self.src_rate == SAMPLE_RATE:
            return arr
        from scipy.signal import resample_poly  # noqa: PLC0415

        data = np.concatenate([self._tail, arr]) if self._tail.size else arr
        out = resample_poly(data.astype(np.float64), self.up, self.down).astype(np.float32)
        if self._tail.size:
            skip = int(round(self._tail.size * self.up / self.down))
            if skip < out.size:
                out = out[skip:]
            else:
                out = np.zeros(0, dtype=np.float32)
        # 保留最后 32 个输入样本作为下一块的重叠，并保持输出连续
        self._tail = data[-32:].copy() if data.size >= 32 else data.copy()
        return out


def _read_first_line(fd: int, proc: subprocess.Popen, stop_event: threading.Event, timeout: float = 20.0) -> tuple[bytes, bytes]:
    """读取助手第一行状态 JSON，返回 (line, 该行之后已经读到的二进制数据)。"""
    buf = bytearray()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not stop_event.is_set():
        try:
            r, _, _ = select.select([fd], [], [], 0.1)
        except Exception:  # noqa: BLE001
            break
        if not r:
            if proc.poll() is not None:
                break
            continue
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        buf.extend(chunk)
        idx = buf.find(b"\n")
        if idx >= 0:
            return bytes(buf[:idx]), bytes(buf[idx + 1:])
    return bytes(buf), b""


def stream_process_audio(
    pid: int,
    stop_event: threading.Event,
    on_ready: Callable[[], None] | None = None,
) -> Iterator[np.ndarray]:
    """迭代指定 PID（含子进程树）的 16 kHz 单声道 Float32 音频块（1024 帧/块）。"""
    ok, reason = supported()
    if not ok:
        raise RuntimeError(reason)
    if not _pid_alive(int(pid)):
        raise ProcessLookupError("被监听的应用程序已退出")
    helper = _helper_path()
    assert helper is not None
    pids = _descendant_pids(int(pid))
    proc = subprocess.Popen(
        [str(helper), "--capture", "--pids", ",".join(str(x) for x in pids)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
    )
    out_fd = proc.stdout.fileno() if proc.stdout is not None else -1
    try:
        line_bytes, raw_remaining = _read_first_line(out_fd, proc, stop_event)
        text = line_bytes.decode("utf-8", errors="replace").strip()
        if text.startswith("READY"):
            try:
                meta = json.loads(text[5:].strip() or "{}")
            except Exception:  # noqa: BLE001
                meta = {}
            src_rate = int(meta.get("sample_rate") or 48000)
        elif text.startswith("ERROR"):
            try:
                msg = json.loads(text[5:].strip() or "{}").get("message") or text
            except Exception:  # noqa: BLE001
                msg = text
            raise RuntimeError(str(msg))
        else:
            err_tail = b""
            try:
                if proc.stderr is not None:
                    proc.stderr.close()
                proc.wait(timeout=1)
            except Exception:  # noqa: BLE001
                pass
            detail = text or (err_tail.decode("utf-8", errors="replace") if err_tail else f"音频助手退出码 {proc.returncode}")
            raise RuntimeError(f"无法开始采集应用声音：{detail}")
        if on_ready is not None:
            try:
                on_ready()
            except Exception:  # noqa: BLE001
                pass

        resampler = _StreamingResampler(src_rate)
        byte_buf = bytearray(raw_remaining)
        pending = np.zeros(0, dtype=np.float32)
        t0 = time.monotonic()
        emitted_frames = 0
        last_data_t = t0
        last_exit_check = t0
        eof = False

        while not stop_event.is_set():
            if not eof:
                try:
                    r, _, _ = select.select([out_fd], [], [], 0.05)
                except Exception:  # noqa: BLE001
                    r = []
                if r:
                    try:
                        chunk = os.read(out_fd, 16384)
                    except OSError:
                        chunk = b""
                    if chunk:
                        byte_buf.extend(chunk)
                        last_data_t = time.monotonic()
                    else:
                        eof = True
            usable = len(byte_buf) - (len(byte_buf) % 4)
            if usable > 0:
                arr = np.frombuffer(bytes(byte_buf[:usable]), dtype="<f4").astype(np.float32)
                del byte_buf[:usable]
                res = resampler.process(arr)
                if res.size:
                    pending = np.concatenate([pending, res]) if pending.size else res
            while pending.size >= CHUNK_FRAMES and not stop_event.is_set():
                yield pending[:CHUNK_FRAMES].copy()
                pending = pending[CHUNK_FRAMES:]
                emitted_frames += CHUNK_FRAMES

            now = time.monotonic()
            # 应用静音期间助手仍持续输出零样本；若助手短暂无数据，则按实时速度补静音保持码表连续
            if pending.size == 0 and not stop_event.is_set() and (now - last_data_t) >= 0.08:
                elapsed_frames = int((now - t0) * SAMPLE_RATE)
                while elapsed_frames - emitted_frames >= CHUNK_FRAMES and not stop_event.is_set():
                    emitted_frames += CHUNK_FRAMES
                    yield np.zeros(CHUNK_FRAMES, dtype=np.float32)
            if pending.size > SAMPLE_RATE * 2:
                pending = pending[-SAMPLE_RATE:]

            if now - last_exit_check >= 0.8:
                last_exit_check = now
                if proc.poll() is not None and eof:
                    break
                if not _pid_alive(int(pid)):
                    raise ProcessLookupError("被监听的应用程序已退出")
            if eof:
                if proc.poll() is not None:
                    break
        if eof and not stop_event.is_set() and proc.poll() not in (0, None):
            detail = ""
            try:
                if proc.stderr is not None:
                    detail = proc.stderr.read().decode("utf-8", errors="replace").strip()
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError(f"应用音频采集中断：{detail or ('退出码 ' + str(proc.returncode))}")
    finally:
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1.5)
                except Exception:  # noqa: BLE001
                    proc.kill()
        except Exception:  # noqa: BLE001
            pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:  # noqa: BLE001
                pass
