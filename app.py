"""声鉴 VoiceTrace · FastAPI 服务入口。

启动：.venv\\Scripts\\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8765
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import math
import os
import re
import shutil
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from core.audio_io import decode_audio, find_ffmpeg, probe_media, run_cmd, write_wav
from core.app_audio import list_audio_apps as _list_audio_apps, serve_app_audio_ws as _serve_app_audio_ws
from core.evidence_clips import EVIDENCE_CLIPS_VERSION, attach_evidence_clips, find_source_file
from core.segment_review import SEGMENT_REVIEW_VERSION, build_segment_review
from core.interaction_record import (
    INTERACTION_MAX_BYTES,
    InteractionRecordError,
    interaction_summary_text,
    normalize_interaction_record,
)
from core.config import (
    ACCESS_CODE,
    APP_NAME,
    APP_VERSION,
    COOKIE_SECURE,
    DATA_DIR,
    DEMOS_DIR,
    FFMPEG_CANDIDATES,
    HOST,
    JOBS_DIR,
    MAX_DURATION,
    MAX_QUEUE,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_MB,
    MODEL_CARDS,
    MODELS_DIR,
    PORT,
    PUBLIC_MODE,
    RATE_PER_HOUR,
    RETENTION_HOURS,
    ROOT,
    STATIC_DIR,
    TRUST_PROXY,
    WIN_SAMPLES,
    SR,
)
from core.models import ModelManager, calibrate_p_fake, sigmoid
from core import compute_device as compute_utils
from core import device_prefs
from core.live_suspicion import (
    LIVE_FIRST_SCORE_SAMPLES,
    LIVE_HOP_SAMPLES,
    LIVE_SR,
    LIVE_WINDOW_SAMPLES,
    analyze_live_window,
    live_level,
)
from core.tactical_flaw import TACTICAL_FLAW_BOUNDARY, split_tactical_observations
from core.lite_kind import classify_singing_speech
from core.live_enhance import (
    LIVE_ALARM_OFF_PCT,
    LIVE_ALARM_ON_PCT,
    LIVE_ALARM_RECENT_WINDOWS,
    LIVE_SEPARATION_CONTEXT_SAMPLES,
    LIVE_SEPARATION_CONTEXT_SECONDS,
    LIVE_SINGING_CONFIRM_WINDOWS,
    LIVE_STABLE_WINDOW_COUNT,
    LiveScoreStabilizer,
    append_live_trace,
    assess_vocal_activity,
    prepare_live_window,
)
from core.singing import live_separation_ready, warm_live_separator
from core.float_launcher import launch_float_window
from core.float_clips import (
    MAX_CLIP_BYTES as FLOAT_CLIP_MAX_BYTES,
    MAX_CLIP_SECONDS as FLOAT_CLIP_MAX_SECONDS,
    clips_dir as float_clips_dir,
    list_clips as float_list_clips,
    open_clips_dir as float_open_clips_dir,
    resolve_clip as float_resolve_clip,
    save_clip as float_save_clip,
)
from core.pipeline import finalize_quick_from_array, process_file, _run_speech_models
from core.same_song import (
    SAME_SONG_VERSION,
    SameSongError,
    compare_takes,
    MAX_COMPARE_SECONDS as SAME_SONG_MAX_SECONDS,
)
from core.same_song_mix import (
    SAME_MIX_ARTIFACT_NAMES,
    SAME_MIX_TRACK_ORDER,
    build_same_song_mix,
)
from core.config import AASIST4_THRESHOLD, AASIST4_T, SPECTRA_THRESHOLD, SPECTRA_T
from core.compute_config import (
    ComputeSettingsError,
    load_settings as load_compute_settings,
    normalize_api_url,
    public_settings as public_compute_settings,
    update_settings as update_compute_settings,
)
from core.compute_client import (
    ComputeClientError,
    RemoteComputeClient,
    probe_health as probe_remote_health,
    rewrite_remote_same_result,
    run_remote_file_job,
)
from core import updater as vt_updater
from core.updater import UpdateError

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
log = logging.getLogger("voicetrace.app")

manager = ModelManager()
_device_pref = device_prefs.read_device_pref()
_device_switching = False


def _compute_is_remote() -> bool:
    try:
        return str(load_compute_settings().get("mode") or "local") == "remote"
    except Exception:  # noqa: BLE001
        return False


def _full_device_payload() -> dict[str, Any]:
    if _compute_is_remote():
        return compute_utils.device_payload(
            manager, "hybrid", version=APP_VERSION, switching=_device_switching,
            remote=True, remote_label="远程算力",
        )
    return compute_utils.device_payload(
        manager, _device_pref, version=APP_VERSION, switching=_device_switching
    )


def _apply_full_initial_device_pref() -> None:
    """启动时应用已保存的 CPU / 显卡 / 混合偏好；VOICETRACE_DEVICE 环境变量优先。"""
    global _device_pref
    env_pref = str(os.environ.get("VOICETRACE_DEVICE", "") or "").strip()
    if env_pref:
        try:
            _device_pref = device_prefs.canonical_device_pref(env_pref)
        except ValueError:
            _device_pref = "hybrid"
    if _device_pref == "gpu" and not compute_utils.gpu_available(manager):
        _device_pref = "cpu"
        if not env_pref:
            device_prefs.save_device_pref("cpu")
    try:
        target = compute_utils.resolve_target(manager, _device_pref)
        if str(manager.device) != target:
            manager.set_device(target)
    except Exception:  # noqa: BLE001
        log.exception("完整版初始化计算设备失败，回退 CPU")
        manager.set_device("cpu")
        _device_pref = "cpu"
        if not env_pref:
            device_prefs.save_device_pref("cpu")


_apply_full_initial_device_pref()


def _switch_full_device_pref(pref: str) -> dict[str, Any]:
    global _device_pref, _device_switching
    if _compute_is_remote():
        raise ValueError("当前为远程算力模式，请先在「算力设置」切回本机算力，再切换 CPU / 显卡 / 混合。")
    key = device_prefs.canonical_device_pref(pref)
    _device_switching = True
    try:
        res = compute_utils.switch_device(manager, key, version=APP_VERSION)
        _device_pref = str(res.get("device_pref") or "cpu")
        return res
    finally:
        _device_switching = False

MAIN_LOOP: asyncio.AbstractEventLoop | None = None
JOB_STATE: dict[str, dict[str, Any]] = {}
JOB_EVENTS: dict[str, list[dict[str, Any]]] = {}
WS_CONNS: dict[str, set[WebSocket]] = {}
MIC_CONNS: set[WebSocket] = set()
SAME_SONG_DIR: Path = DATA_DIR / "same_song"
SAME_STATE: dict[str, dict[str, Any]] = {}
SAME_EVENTS: dict[str, list[dict[str, Any]]] = {}
SAME_LOCK = threading.Lock()
# 同曲鉴定默认最多取每条音轨前 6 分钟（另加少量余量供解码/淡入淡出），避免超长录屏 Demucs 耗时过久
SAME_TRIM_SECONDS = float(SAME_SONG_MAX_SECONDS) + 5.0
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".ts", ".3gp", ".mpg", ".mpeg"}
BROWSER_VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v"}
ALLOWED_EXT = {
    ".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".aiff", ".aif", ".amr", ".ape",
    ".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".ts", ".flv", ".3gp", ".wmv", ".mpeg", ".mpg",
}

# 公开体验版运行约束（本地模式默认全部关闭/不限）
_JOB_SLOT = threading.BoundedSemaphore(1)   # 全局串行占用 GPU：多任务排队，避免并发爆显存
_CLIP_LOCKS: dict[str, threading.Lock] = {}
_CLIP_LOCKS_GUARD = threading.Lock()
_SEGMENT_GUARD = threading.Lock()
_SEGMENT_ACTIVE: set[str] = set()           # 正在生成独立复检版本（真唱版/假唱版）的父任务 ID
_RESULT_WRITE_LOCK = threading.RLock()      # 同一任务 result.json 的原子写保护
_RATE_LOCK = threading.Lock()
_RATE_HITS: dict[str, list[float]] = {}
_ACCESS_TOKEN = hashlib.sha256(("vt-access:" + ACCESS_CODE).encode("utf-8")).hexdigest()[:32] if ACCESS_CODE else ""
_UPDATE_LOOP_STARTED = False


def _system_idle_for_update() -> bool:
    """自动更新重启前确认没有正在运行或排队的检测任务，也没有实时麦克风检测。"""
    with _SEGMENT_GUARD:
        if _SEGMENT_ACTIVE:
            return False
    if MIC_CONNS:
        return False
    for st in list(JOB_STATE.values()):
        if isinstance(st, dict) and st.get("status") in ("queued", "running"):
            return False
    for st in list(SAME_STATE.values()):
        if isinstance(st, dict) and st.get("status") in ("queued", "running"):
            return False
    return True


def _client_ip(request: Request) -> str:
    """取客户端 IP；仅当明确配置 TRUST_PROXY=1（位于 Caddy/Nginx 后）才信任 X-Forwarded-For。"""
    if TRUST_PROXY:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[0].strip()
        real = request.headers.get("x-real-ip", "")
        if real:
            return real.strip()
    return request.client.host if request.client else "unknown"


def _is_authed(request: Request) -> bool:
    if not _ACCESS_TOKEN:
        return True
    if request.cookies.get("vt_session") == _ACCESS_TOKEN:
        return True
    code = request.headers.get("x-access-code", "")
    return bool(code) and code.strip() == ACCESS_CODE


def _ws_authed(ws: WebSocket) -> bool:
    if not _ACCESS_TOKEN:
        return True
    if ws.cookies.get("vt_session") == _ACCESS_TOKEN:
        return True
    code = ws.query_params.get("code", "") or ws.headers.get("x-access-code", "")
    return bool(code) and code.strip() == ACCESS_CODE


def _rate_retry_after(ip: str) -> int:
    """若该 IP 本小时配额已用完，返回需等待的秒数；否则返回 0。"""
    if RATE_PER_HOUR <= 0:
        return 0
    now = time.time()
    with _RATE_LOCK:
        hits = [t for t in _RATE_HITS.get(ip, []) if now - t < 3600]
        _RATE_HITS[ip] = hits
        if len(hits) >= RATE_PER_HOUR:
            return max(1, int(3600 - (now - hits[0])) + 1)
    return 0


def _rate_record(ip: str) -> None:
    if RATE_PER_HOUR <= 0:
        return
    with _RATE_LOCK:
        _RATE_HITS.setdefault(ip, []).append(time.time())


def _active_same_count() -> int:
    return sum(1 for s in SAME_STATE.values() if s.get("status") in ("queued", "running"))


def _active_job_count() -> int:
    # 单文件检测与同曲鉴定共用同一 GPU 串行队列与排队上限
    return (sum(1 for s in JOB_STATE.values() if s.get("status") in ("queued", "running"))
            + _active_same_count())


def _cleanup_expired_jobs() -> int:
    """删除超过保留期的历史任务目录（公开模式默认 24 小时），返回删除数量。"""
    if RETENTION_HOURS <= 0:
        return 0
    cutoff = time.time() - RETENTION_HOURS * 3600
    removed = 0
    active = {jid for jid, s in JOB_STATE.items() if s.get("status") in ("queued", "running")}
    active |= {sid for sid, s in SAME_STATE.items() if s.get("status") in ("queued", "running")}
    for base, state_map, events_map in (
        (JOBS_DIR, JOB_STATE, JOB_EVENTS),
        (SAME_SONG_DIR, SAME_STATE, SAME_EVENTS),
    ):
        try:
            entries = list(base.iterdir())
        except OSError:
            continue
        for p in entries:
            if not p.is_dir() or p.name in active or not re.fullmatch(r"[a-f0-9]{6,20}", p.name):
                continue
            try:
                mtime = p.stat().st_mtime
                if mtime < cutoff:
                    shutil.rmtree(p, ignore_errors=True)
                    state_map.pop(p.name, None)
                    events_map.pop(p.name, None)
                    removed += 1
            except OSError:
                continue
    # 清理内存中已完成且超过保留期的任务状态（结果仍从磁盘按需读取）
    for state_map, events_map in ((JOB_STATE, JOB_EVENTS), (SAME_STATE, SAME_EVENTS)):
        for jid in list(state_map.keys()):
            s = state_map[jid]
            if s.get("status") in ("done", "error") and (s.get("finished_at") or s.get("created_at") or 0) < cutoff:
                state_map.pop(jid, None)
                events_map.pop(jid, None)
    return removed


def _cleanup_loop(stop_evt: threading.Event) -> None:
    while not stop_evt.wait(300):
        try:
            n = _cleanup_expired_jobs()
            if n:
                log.info("retention cleanup removed %d expired jobs (keep %dh)", n, RETENTION_HOURS)
        except Exception as e:  # noqa: BLE001
            log.warning("retention cleanup failed: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global MAIN_LOOP
    MAIN_LOOP = asyncio.get_running_loop()
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    SAME_SONG_DIR.mkdir(parents=True, exist_ok=True)
    DEMOS_DIR.mkdir(parents=True, exist_ok=True)
    # 后台加载权重，缩短首个任务等待时间；远程算力模式不加载本机模型（低配电脑无需占用显存）
    try:
        _boot_settings = load_compute_settings()
    except Exception as e:  # noqa: BLE001
        log.warning("读取算力设置失败，按本机算力启动：%s", e)
        _boot_settings = {"mode": "local", "api_url": "", "api_key": ""}
    if _boot_settings["mode"] == "remote":
        log.info("compute mode=remote (%s)：跳过本机模型预热，离线任务将交给远程算力节点", _boot_settings.get("api_url") or "未配置地址")
    else:
        def _warm():
            try:
                manager.warmup(["aasist4", "spectra", "audioset", "wavlm_sv"])
                try:
                    from core.singing import sofia_ready, _load_sofia
                    if sofia_ready():
                        _load_sofia(manager)
                        log.info("SOFIA-RawNet2 已预热")
                except Exception as e:  # noqa: BLE001
                    log.warning("SOFIA warmup failed: %s", e)
                try:
                    from core.vision import VISION_MANAGER
                    VISION_MANAGER.warmup()
                    log.info("vision warmup: %s", VISION_MANAGER.status())
                except Exception as e:  # noqa: BLE001
                    log.warning("vision warmup failed: %s", e)
                log.info("warmup status: %s", manager.status())
            except Exception as e:  # noqa: BLE001
                log.warning("warmup failed: %s", e)
        threading.Thread(target=_warm, daemon=True, name="vt-warmup").start()
    cleanup_stop = threading.Event()
    if RETENTION_HOURS > 0:
        try:
            _cleanup_expired_jobs()
        except Exception as e:  # noqa: BLE001
            log.warning("startup cleanup failed: %s", e)
        threading.Thread(target=_cleanup_loop, args=(cleanup_stop,), daemon=True, name="vt-cleanup").start()
        log.info("public=%s access_code=%s rate_per_hour=%s max_queue=%s retention_hours=%s max_upload_mb=%s max_duration_s=%s",
                 PUBLIC_MODE, bool(ACCESS_CODE), RATE_PER_HOUR, MAX_QUEUE, RETENTION_HOURS, MAX_UPLOAD_MB, MAX_DURATION)
    # v1.34：启动后后台检查更新；安装版在空闲且开启自动更新时自动安装并重启
    try:
        vt_updater.start_auto_update_loop(
            ROOT, APP_VERSION, PORT, is_idle=_system_idle_for_update, startup_delay=6.0
        )
    except Exception as e:  # noqa: BLE001
        log.warning("启动自动更新检查失败（不影响使用）：%s", e)
    yield
    try:
        vt_updater.stop_auto_update_loop()
    except Exception:  # noqa: BLE001
        pass
    cleanup_stop.set()


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def access_gate(request: Request, call_next):
    """设置了 VOICETRACE_ACCESS_CODE 时保护 API；页面/静态资源与口令接口放行。"""
    if _ACCESS_TOKEN:
        path = request.url.path
        public_paths = ("/", "/float", "/api/public-config", "/api/auth", "/favicon.ico", "/static/")
        if path.startswith("/static/") or path in public_paths:
            return await call_next(request)
        if path.startswith("/api/") or path.startswith("/ws/"):
            if not _is_authed(request):
                return JSONResponse({"detail": "需要访问口令"}, status_code=401)
    return await call_next(request)


# --------------------------------------------------------------------------- #
# 工具
# --------------------------------------------------------------------------- #
def _emit_threadsafe(job_id: str, event: dict[str, Any]) -> None:
    JOB_EVENTS.setdefault(job_id, []).append(event)
    loop = MAIN_LOOP
    if loop is None:
        return
    try:
        loop.call_soon_threadsafe(lambda: asyncio.create_task(_broadcast(job_id, event)))
    except Exception:
        pass


async def _broadcast(job_id: str, event: dict[str, Any]) -> None:
    conns = list(WS_CONNS.get(job_id, set()))
    dead = []
    for ws in conns:
        try:
            await ws.send_json(event)
        except Exception:
            dead.append(ws)
    for ws in dead:
        WS_CONNS.get(job_id, set()).discard(ws)


def _ensure_playback(job_dir: Path, source: Path) -> Path:
    out = job_dir / "playback.mp3"
    if out.exists() and out.stat().st_size > 1000:
        return out
    try:
        ff = find_ffmpeg()
        proc = run_cmd([ff, "-y", "-v", "error", "-nostdin", "-i", str(source), "-vn", "-sn", "-dn",
                        "-map", "0:a:0", "-c:a", "libmp3lame", "-q:a", "4", str(out)], timeout=300)
        if proc.returncode == 0 and out.exists() and out.stat().st_size > 1000:
            return out
    except Exception as e:  # noqa: BLE001
        log.warning("playback transcode failed: %s", e)
    try:
        if out.exists():
            out.unlink()
    except Exception:
        pass
    # 兜底：直接返回源文件（由调用方按后缀给 media type）
    return source


# --------------------------------------------------------------------------- #
# v1.33 真假切换分段：真唱候选版 / 假唱候选版独立复检
# --------------------------------------------------------------------------- #
def _persist_job_result(job_id: str, result: dict[str, Any]) -> None:
    """原子写入 result.json，并同步内存中的任务结果。

    Windows 上并发读取 result.json 的瞬间（浏览器轮询 / 历史列表）可能让
    os.replace 抛出 WinError 32；这里做数次短退避重试，避免后台任务因瞬时占用中断。
    """
    with _RESULT_WRITE_LOCK:
        workdir = JOBS_DIR / job_id
        workdir.mkdir(parents=True, exist_ok=True)
        tmp = workdir / "result.json.tmp"
        dest = workdir / "result.json"
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        last_err: Exception | None = None
        for attempt in range(30):
            try:
                os.replace(tmp, dest)
                last_err = None
                break
            except PermissionError as e:
                last_err = e
                time.sleep(0.04 + min(0.08, attempt * 0.01))
        if last_err is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise last_err
        st = JOB_STATE.get(job_id)
        if st is not None:
            st["result"] = result


def _load_job_result_any(job_id: str) -> dict[str, Any] | None:
    st = JOB_STATE.get(job_id)
    if st and isinstance(st.get("result"), dict):
        return st["result"]
    return _load_result_from_disk(job_id)


def _segment_fallback_clip(job_id: str, start: float, end: float, is_video: bool) -> dict[str, Any]:
    st = round(max(0.0, float(start)), 1)
    en = round(max(st + 0.5, float(end)), 1)
    q = f"start={st:.1f}&end={en:.1f}"
    base = f"/api/jobs/{job_id}/evidence-clip"
    audio_url = f"{base}?kind=audio&{q}"
    video_url = f"{base}?kind=video&{q}" if is_video else None
    poster_url = f"{base}?kind=poster&{q}" if is_video else None
    return {
        "start": st, "end": en, "duration": round(en - st, 1),
        "label": f"{int(st // 60):02d}:{st % 60:04.1f}–{int(en // 60):02d}:{en % 60:04.1f}",
        "kind": "video" if is_video else "audio", "is_video": bool(is_video),
        "video_url": video_url, "audio_url": audio_url, "poster_url": poster_url,
        "download_url": (video_url or audio_url), "fallback": True,
    }


def _build_segment_version_media(source: Path, segments: list[dict[str, Any]], dest: Path, is_video: bool) -> Path:
    """把同类候选片段按原时间顺序拼接成一个可独立检测的媒体文件。

    - 视频源：trim/atrim + concat 滤镜，输出 H.264 + AAC 的 MP4（保留原画面与原声）。
    - 纯音频源：atrim + concat，输出 44.1 kHz 立体声 PCM WAV。
    """
    segs: list[tuple[float, float]] = []
    for s in segments or []:
        try:
            a, b = float(s.get("start")), float(s.get("end"))
        except Exception:
            continue
        if not (math.isfinite(a) and math.isfinite(b)):
            continue
        a = max(0.0, a)
        b = max(a, b)
        if b - a >= 0.2:
            segs.append((round(a, 3), round(b, 3)))
    if not segs:
        raise RuntimeError("该版本没有可拼接的时间片段")
    if len(segs) > 80:
        raise RuntimeError(f"该版本片段过多（{len(segs)} 段），请缩短素材后重试")
    dest.parent.mkdir(parents=True, exist_ok=True)
    ff = find_ffmpeg()
    tmp = dest.with_name(dest.stem + ".tmp" + dest.suffix)
    try:
        if tmp.exists():
            tmp.unlink()
    except Exception:
        pass
    parts: list[str] = []
    labels: list[str] = []
    for i, (a, b) in enumerate(segs):
        if is_video:
            parts.append(f"[0:v:0]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
            parts.append(f"[0:a:0]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{i}]")
            labels.append(f"[v{i}][a{i}]")
        else:
            parts.append(f"[0:a:0]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{i}]")
            labels.append(f"[a{i}]")
    n = len(segs)
    if is_video:
        filt = ";".join(parts) + f";{''.join(labels)}concat=n={n}:v=1:a=1[vout][aout]"
        cmd = [
            ff, "-y", "-v", "error", "-nostdin", "-i", str(source),
            "-filter_complex", filt, "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
            "-movflags", "+faststart", str(tmp),
        ]
    else:
        filt = ";".join(parts) + f";{''.join(labels)}concat=n={n}:v=0:a=1[aout]"
        cmd = [
            ff, "-y", "-v", "error", "-nostdin", "-i", str(source),
            "-filter_complex", filt, "-map", "[aout]",
            "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(tmp),
        ]
    proc = run_cmd(cmd, timeout=600)
    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size < 500:
        err = ""
        try:
            err = (proc.stderr or proc.stdout or "")[-400:]
        except Exception:
            pass
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise RuntimeError(f"FFmpeg 截取/拼接分段失败：{err.strip() or '未知错误'}")
    os.replace(tmp, dest)
    return dest


def _make_segment_version_view(
    child_result: dict[str, Any], key: str, label: str, version_meta: dict[str, Any],
) -> dict[str, Any]:
    """从独立复检子结果提取结果页双版本卡片所需的最小视图（含子任务自己的切片索引）。"""
    sc = child_result.get("score") if isinstance(child_result.get("score"), dict) else {}
    vd = child_result.get("verdict") if isinstance(child_result.get("verdict"), dict) else {}
    conf = sc.get("confidence") if isinstance(sc.get("confidence"), dict) else {}
    ex = child_result.get("explanations") if isinstance(child_result.get("explanations"), dict) else {}
    audio = child_result.get("audio") if isinstance(child_result.get("audio"), dict) else {}
    info = audio.get("info") if isinstance(audio.get("info"), dict) else {}
    is_video = bool(info.get("is_video") or info.get("has_video"))
    try:
        p_ai = float(sc.get("p_ai")) if sc.get("p_ai") is not None else None
    except Exception:
        p_ai = None
    try:
        confidence = float(conf.get("score")) if conf.get("score") is not None else None
    except Exception:
        confidence = None
    highlights: list[dict[str, Any]] = []
    ai_items = ex.get("for_ai") if isinstance(ex.get("for_ai"), list) else []
    real_items = ex.get("for_real") if isinstance(ex.get("for_real"), list) else []
    for side, items in (("ai", ai_items[:3]), ("real", [x for x in real_items if isinstance(x, dict) and not x.get("tactical_prone")][:2])):
        for it in items:
            if not isinstance(it, dict):
                continue
            clip = it.get("clip") if isinstance(it.get("clip"), dict) else None
            if not clip:
                continue
            highlights.append({
                "side": side,
                "title": str(it.get("title") or "未命名证据"),
                "detail": str(it.get("detail") or ""),
                "clip": clip,
            })
    if not highlights:
        # 兜底：用子结果时间轴峰值窗口做一个可回放切片，保证任何版本都有可听/可看的证据入口
        tl = child_result.get("timeline") if isinstance(child_result.get("timeline"), list) else []
        best = None
        for w in tl:
            if not isinstance(w, dict):
                continue
            try:
                p = float(w.get("p_ai"))
                s, e = float(w.get("start")), float(w.get("end"))
            except Exception:
                continue
            if e > s and (best is None or p > best[0]):
                best = (p, s, e)
        if best is None:
            for s in (version_meta.get("source_segments") or []):
                try:
                    a, b = float(s.get("start")), float(s.get("end"))
                except Exception:
                    continue
                if b > a:
                    best = (0.0, a, min(b, a + 8.0))
                    break
        if best is not None:
            c = _segment_fallback_clip(child_result.get("job_id") or "", best[1], min(best[2], best[1] + 12.0), is_video)
            highlights.append({
                "side": "ai" if key == "ai" else "real",
                "title": "独立复检重点窗口（按子结果峰值/片段时间定位）",
                "detail": "子结果未返回结构化证据条目，按时间轴峰值窗口绑定切片供人工回放。",
                "clip": c,
            })
    child_id = child_result.get("job_id") or ""
    ec = child_result.get("evidence_clips") if isinstance(child_result.get("evidence_clips"), dict) else {}
    return {
        "key": key,
        "label": label,
        "job_id": child_id,
        "hash": f"#/result/{child_id}",
        "report_url": f"/api/jobs/{child_id}/report.html",
        "result_url": f"/api/jobs/{child_id}/result",
        "filename": child_result.get("filename") or "",
        "duration": audio.get("duration"),
        "created_at": child_result.get("created_at"),
        "p_ai": round(p_ai, 1) if p_ai is not None else None,
        "confidence": {"score": confidence, "label": conf.get("label") or ""},
        "verdict": {
            "key": vd.get("key") or "", "label": vd.get("label") or "—",
            "tone": vd.get("tone") or "neutral", "headline": vd.get("headline") or "",
            "recommendation": vd.get("recommendation") or "",
        },
        "summary": ex.get("summary") or vd.get("headline") or "",
        "highlights": highlights[:5],
        "evidence_clips": ec,
        "highlight_count": len(highlights),
        "suspicious_windows": sum(1 for w in (child_result.get("timeline") or []) if isinstance(w, dict) and float(w.get("p_ai") or 0) >= 78),
        "window_count": len(child_result.get("timeline") or []),
        "segment_count": len(version_meta.get("source_segments") or []),
        "engine": child_result.get("engine") or {},
        "note": "这是把同类候选片段按原顺序拼接后重跑的独立复检结果，不是连续原视频时间轴；拼接边界可能影响分数，切片时间以子版本内部时间为准。",
    }


def _segment_worker(parent_id: str) -> None:
    """后台依次生成「真唱候选版」与「假唱候选版」的独立复检。"""
    parent_dir = JOBS_DIR / parent_id
    parent_result = _load_job_result_any(parent_id)
    if not isinstance(parent_result, dict):
        with _SEGMENT_GUARD:
            _SEGMENT_ACTIVE.discard(parent_id)
        return
    sr = parent_result.get("segment_review") if isinstance(parent_result.get("segment_review"), dict) else {}
    versions = sr.get("versions") if isinstance(sr.get("versions"), list) else []
    source = find_source_file(parent_dir)
    audio = parent_result.get("audio") if isinstance(parent_result.get("audio"), dict) else {}
    info = audio.get("info") if isinstance(audio.get("info"), dict) else {}
    is_video = bool(info.get("is_video") or info.get("has_video"))
    sr["status"] = "running"
    sr["started_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    sr["error"] = None
    _persist_job_result(parent_id, parent_result)
    try:
        if source is None:
            raise RuntimeError("父任务源文件不存在，无法截取分段")
        for v in versions:
            if not isinstance(v, dict) or v.get("status") == "done" and v.get("view"):
                continue
            key = str(v.get("key") or "")
            label = str(v.get("label") or key)
            segs = v.get("segments") if isinstance(v.get("segments"), list) else []
            v["error"] = None
            v["view"] = None
            v["job_id"] = None
            v["status"] = "building"
            v["progress_label"] = "正在截取并拼接片段…"
            _persist_job_result(parent_id, parent_result)
            if not segs:
                v["status"] = "error"
                v["error"] = "该版本没有可用片段"
                _persist_job_result(parent_id, parent_result)
                continue
            child_id = uuid.uuid4().hex[:12]
            child_dir = JOBS_DIR / child_id
            child_dir.mkdir(parents=True, exist_ok=True)
            ext = ".mp4" if is_video else ".wav"
            child_source = child_dir / ("source" + ext)
            try:
                _build_segment_version_media(source, segs, child_source, is_video)
            except Exception as e:  # noqa: BLE001
                log.warning("segment media build failed for %s/%s: %s", parent_id, key, e)
                v["status"] = "error"
                v["error"] = f"截取拼接失败：{e}"
                shutil.rmtree(child_dir, ignore_errors=True)
                _persist_job_result(parent_id, parent_result)
                continue

            stem = re.sub(r"[^\w\u4e00-\u9fff.\-]+", "_", Path(str(parent_result.get("filename") or "audio")).stem)[-50:] or "audio"
            child_filename = f"{stem} - {label}{ext}"
            child_size = child_source.stat().st_size if child_source.exists() else 0
            child_state = {
                "id": child_id, "status": "queued", "filename": child_filename,
                "original_filename": child_filename, "file_size": child_size, "mode": "auto",
                "created_at": time.time(), "workdir": str(child_dir), "source": str(child_source),
                "is_segment_child": True, "parent_job_id": parent_id, "segment_version_key": key,
            }
            JOB_STATE[child_id] = child_state
            JOB_EVENTS[child_id] = []
            v["job_id"] = child_id
            v["status"] = "queued"
            v["progress_label"] = "排队等待算力…"
            _persist_job_result(parent_id, parent_result)

            def _emit_child(ev: dict[str, Any], cid: str = child_id) -> None:
                _emit_threadsafe(cid, ev)

            try:
                with _JOB_SLOT:
                    child_state["status"] = "running"
                    child_state["started_at"] = time.time()
                    v["status"] = "running"
                    v["progress_label"] = "正在独立复检…"
                    _persist_job_result(parent_id, parent_result)
                    settings = load_compute_settings()
                    if settings.get("mode") == "remote":
                        child_r = run_remote_file_job(
                            job_id=child_id, workdir=child_dir, source=child_source,
                            filename=child_filename, mode="auto", settings=settings, emit=_emit_child,
                        )
                    else:
                        child_r = process_file(
                            child_source, child_dir, child_filename, "auto", manager,
                            emit=_emit_child, job_id=child_id, file_size=child_size,
                        )
                    _ensure_playback(child_dir, child_source)
                version_meta = {
                    "parent_job_id": parent_id,
                    "version_key": key,
                    "version_label": label,
                    "source_segments": [
                        {"segment_id": s.get("segment_id"), "start": s.get("start"),
                         "end": s.get("end"), "duration": s.get("duration")}
                        for s in segs
                    ],
                    "source_segment_total_s": round(sum(float(s.get("duration") or 0.0) for s in segs), 2),
                    "boundary_uncertainty_s": 2.0,
                    "note": "拼接片段独立复检版本；切片时间为本版本内部时间，不等同父文件连续时间轴。",
                }
                child_r["segment_version_of"] = version_meta
                _persist_job_result(child_id, child_r)
                child_state["status"] = "done"
                child_state["result"] = child_r
                child_state["finished_at"] = time.time()
                _emit_child({"type": "result", "pct": 100, "result": child_r})
                v["status"] = "done"
                v["error"] = None
                v["progress_label"] = "独立复检完成"
                v["finished_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                v["view"] = _make_segment_version_view(child_r, key, label, version_meta)
                _persist_job_result(parent_id, parent_result)
            except Exception as e:  # noqa: BLE001
                log.exception("segment version %s/%s failed", parent_id, key)
                child_state["status"] = "error"
                child_state["error"] = f"{type(e).__name__}: {e}"
                child_state["finished_at"] = time.time()
                _emit_child({"type": "error", "message": child_state["error"]})
                v["status"] = "error"
                v["error"] = f"独立复检失败：{type(e).__name__}: {e}"
                v["progress_label"] = ""
                _persist_job_result(parent_id, parent_result)
    except Exception as e:  # noqa: BLE001
        log.exception("segment worker failed for %s", parent_id)
        sr["error"] = f"{type(e).__name__}: {e}"
        for v in versions:
            if isinstance(v, dict) and v.get("status") != "done":
                v["status"] = "error"
                v["error"] = f"独立复检中断：{type(e).__name__}: {e}"
                v.pop("progress", None)
    finally:
        # 兜底：任何仍停留在排队/构建/运行中的版本都不能遗留为“永远生成中”
        for v in versions:
            if isinstance(v, dict) and v.get("status") in ("pending", "queued", "building", "running"):
                if not (v.get("status") == "pending" and not sr.get("error")):
                    v["status"] = "error"
                    v["error"] = v.get("error") or "独立复检未能完成，请重新生成"
                v.pop("progress", None)
        statuses = [str(v.get("status") or "") for v in versions if isinstance(v, dict)]
        if statuses and all(s == "done" for s in statuses):
            sr["status"] = "done"
        elif any(s == "done" for s in statuses):
            sr["status"] = "partial"
        elif not statuses:
            sr["status"] = "idle"
        else:
            sr["status"] = "error"
        sr["completed_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            _persist_job_result(parent_id, parent_result)
        except Exception as e:  # noqa: BLE001
            log.warning("persist segment review final status failed: %s", e)
        with _SEGMENT_GUARD:
            _SEGMENT_ACTIVE.discard(parent_id)


def _start_segment_review(parent_id: str, auto: bool = False) -> dict[str, Any]:
    """启动（或复用）父任务的分段独立复检后台线程，返回最新 segment_review。"""
    with _SEGMENT_GUARD:
        r = _load_job_result_any(parent_id)
        if not isinstance(r, dict):
            raise RuntimeError("结果不存在")
        sr = r.get("segment_review")
        if not isinstance(sr, dict):
            sr = build_segment_review(r, job_id=parent_id)
            r["segment_review"] = sr
        if not sr.get("mixed") or not isinstance(sr.get("versions"), list) or not sr.get("versions"):
            raise RuntimeError("未检出可拆分的真假切换候选段，本报告不提供双版本独立鉴定")
        if parent_id in _SEGMENT_ACTIVE:
            return sr
        versions = [v for v in sr["versions"] if isinstance(v, dict)]
        # 上一次进程已退出：running/building 都是遗留状态，重置为可重跑
        for v in versions:
            if v.get("status") in ("running", "building", "queued"):
                v["status"] = "pending"
                v["job_id"] = None
                v["error"] = None
                v["progress_label"] = ""
        if all(v.get("status") == "done" and v.get("view") for v in versions):
            return sr
        sr["status"] = "queued"
        sr["auto"] = bool(auto)
        sr["error"] = None
        _SEGMENT_ACTIVE.add(parent_id)
        _persist_job_result(parent_id, r)
    try:
        t = threading.Thread(target=_segment_worker, args=(parent_id,), daemon=True, name=f"seg-{parent_id}")
        t.start()
    except Exception:
        with _SEGMENT_GUARD:
            _SEGMENT_ACTIVE.discard(parent_id)
            sr["status"] = "error"
            sr["error"] = "后台线程启动失败"
        raise
    return sr


def _segment_review_for_client(parent_id: str, r: dict[str, Any]) -> dict[str, Any]:
    """返回给前端的 segment_review：补齐运行中版本的实时进度，并处理服务重启后的遗留状态。"""
    sr = r.get("segment_review")
    if not isinstance(sr, dict) or not sr.get("version"):
        try:
            sr = build_segment_review(r, job_id=parent_id)
            r["segment_review"] = sr
            _persist_job_result(parent_id, r)
        except Exception:
            return {"version": SEGMENT_REVIEW_VERSION, "available": False, "mixed": False,
                    "status": "error", "versions": [], "segments": [], "runs": [], "caveats": []}
    versions = sr.get("versions") if isinstance(sr.get("versions"), list) else []
    with _SEGMENT_GUARD:
        active = parent_id in _SEGMENT_ACTIVE
    changed = False
    for v in versions:
        if not isinstance(v, dict):
            continue
        st = str(v.get("status") or "")
        if st not in ("pending", "queued", "building", "running"):
            v.pop("progress", None)
            continue
        cid = v.get("job_id")
        cs = JOB_STATE.get(cid) if cid else None
        # 没有活跃后台线程却停留在 queued/building/running：一定是服务重启或线程异常中断的遗留状态
        if not active and st in ("queued", "building", "running"):
            v["status"] = "error"
            v["error"] = "独立鉴定中断或服务已重启，请重新点击「生成双版本独立鉴定」"
            v.pop("progress", None)
            changed = True
            continue
        if st == "building":
            v["progress"] = {"pct": 0, "status": "building",
                             "label": str(v.get("progress_label") or "正在截取并拼接片段…")}
        elif cs is not None:
            evs = JOB_EVENTS.get(cid, [])
            last = None
            for e in reversed(evs):
                if isinstance(e, dict) and e.get("type") == "progress":
                    last = e
                    break
            pct = 0
            try:
                pct = int(round(float((last or {}).get("pct") or 0)))
            except Exception:
                pct = 0
            lbl = str((last or {}).get("label") or ("独立复检排队中…" if cs.get("status") in ("queued", "running") else "处理中…"))
            if st == "building" and last is None:
                lbl = "正在截取并拼接片段…"
            v["progress"] = {"pct": pct, "status": cs.get("status") or st, "label": lbl}
        elif active:
            v["progress"] = {"pct": 0, "status": st, "label": str(v.get("progress_label") or "准备中…")}
        elif st in ("pending",):
            v["progress"] = {"pct": 0, "status": "pending", "label": "等待开始…"}
    if changed:
        statuses = [str(v.get("status") or "") for v in versions if isinstance(v, dict)]
        if statuses and all(s == "done" for s in statuses):
            sr["status"] = "done"
        elif any(s == "done" for s in statuses):
            sr["status"] = "partial"
        else:
            sr["status"] = "error"
        try:
            _persist_job_result(parent_id, r)
        except Exception:
            pass
    return sr


def _clip_lock(key: str) -> threading.Lock:
    with _CLIP_LOCKS_GUARD:
        lk = _CLIP_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _CLIP_LOCKS[key] = lk
        return lk


def _clip_cache_file(job_dir: Path, kind: str, start: float, end: float) -> Path:
    ext = {"video": "mp4", "audio": "mp3", "poster": "jpg"}.get(kind, "bin")
    return job_dir / "clips" / f"{kind}_{int(round(start * 10)):06d}_{int(round(end * 10)):06d}.{ext}"


def _ensure_evidence_clip(job_dir: Path, source: Path, kind: str, start: float, end: float, is_video: bool) -> Path:
    """按需用 FFmpeg 生成证据切片并缓存到 <job>/clips/。失败时抛出 RuntimeError。"""
    out = _clip_cache_file(job_dir, kind, start, end)
    if out.exists() and out.stat().st_size > 500:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.2, float(end) - float(start))
    ff = find_ffmpeg()
    tmp = out.with_name(out.stem + f".tmp{out.suffix}")
    try:
        if tmp.exists():
            tmp.unlink()
    except Exception:
        pass
    if kind == "video":
        if not is_video:
            raise RuntimeError("该任务不是视频文件，无法生成视频切片")
        cmd = [
            ff, "-y", "-v", "error", "-nostdin",
            "-ss", f"{start:.3f}", "-i", str(source), "-t", f"{dur:.3f}",
            "-map", "0:v:0", "-map", "0:a:0?",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ac", "2",
            "-movflags", "+faststart", "-avoid_negative_ts", "make_zero", str(tmp),
        ]
    elif kind == "poster":
        if not is_video:
            raise RuntimeError("该任务不是视频文件，无法提取关键帧")
        mid = (float(start) + float(end)) / 2.0
        cmd = [
            ff, "-y", "-v", "error", "-nostdin",
            "-ss", f"{mid:.3f}", "-i", str(source), "-frames:v", "1",
            "-vf", "scale=720:-2", "-q:v", "4", str(tmp),
        ]
    elif kind == "audio":
        pb = job_dir / "playback.mp3"
        inp = pb if (pb.exists() and pb.stat().st_size > 1000) else source
        cmd = [
            ff, "-y", "-v", "error", "-nostdin",
            "-ss", f"{start:.3f}", "-i", str(inp), "-t", f"{dur:.3f}",
            "-vn", "-map", "0:a:0", "-c:a", "libmp3lame", "-q:a", "4", str(tmp),
        ]
    else:
        raise RuntimeError(f"不支持的切片类型：{kind}")
    proc = run_cmd(cmd, timeout=240)
    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size <= 300:
        err = ""
        try:
            err = (proc.stderr or proc.stdout or "")[-400:]
        except Exception:
            pass
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        raise RuntimeError(f"FFmpeg 生成证据切片失败（{kind} {start:.1f}–{end:.1f} s）：{err.strip() or '未知错误'}")
    os.replace(tmp, out)
    return out


INTERACTION_RECORD_FILE = "interaction_record.json"


def attach_interaction_record(workdir: Path, result: Any) -> Any:
    """把任务目录中的互动辨假记录（若存在）附加到检测结果；失败不影响检测。"""
    if not isinstance(result, dict) or result.get("interaction_record"):
        return result
    p = workdir / INTERACTION_RECORD_FILE
    if not p.exists():
        return result
    try:
        record = normalize_interaction_record(json.loads(p.read_text(encoding="utf-8")))
        result["interaction_record"] = record
    except Exception as e:  # noqa: BLE001
        log.warning("attach interaction record failed for %s: %s", workdir.name, e)
    return result


def _job_thread(job_id: str, source: Path, filename: str, mode: str, file_size: int):
    workdir = JOBS_DIR / job_id
    state = JOB_STATE[job_id]
    try:
        with _JOB_SLOT:
            state["status"] = "running"
            state["started_at"] = time.time()
            settings = load_compute_settings()
            if settings.get("mode") == "remote":
                result = run_remote_file_job(
                    job_id=job_id, workdir=workdir, source=source, filename=filename, mode=mode,
                    settings=settings, emit=lambda ev: _emit_threadsafe(job_id, ev),
                )
            else:
                result = process_file(
                    source, workdir, filename, mode, manager,
                    emit=lambda ev: _emit_threadsafe(job_id, ev),
                    job_id=job_id, file_size=file_size,
                )
            _ensure_playback(workdir, source)
            attach_interaction_record(workdir, result)
    except Exception as e:  # noqa: BLE001
        log.exception("job %s failed", job_id)
        state["status"] = "error"
        state["error"] = f"{type(e).__name__}: {e}"
        state["finished_at"] = time.time()
        _emit_threadsafe(job_id, {"type": "error", "message": state["error"]})
        return
    try:
        tmp = workdir / "result.json.tmp"
        tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, workdir / "result.json")
    except Exception as e:  # noqa: BLE001
        log.warning("persist result with interaction record failed for %s: %s", job_id, e)
    state["status"] = "done"
    state["result"] = result
    state["finished_at"] = time.time()
    _emit_threadsafe(job_id, {"type": "result", "pct": 100, "result": result})
    # v1.33：本机/远程私有部署下，检测到疑似真假切换后自动在后台生成两版独立复检；
    # 公开体验版不自动追加算力消耗，结果页仍提供显式按钮。
    try:
        sr = result.get("segment_review") if isinstance(result, dict) else None
        if (not PUBLIC_MODE and isinstance(sr, dict) and sr.get("mixed")
                and not (isinstance(result, dict) and result.get("segment_version_of"))):
            _start_segment_review(job_id, auto=True)
    except Exception as e:  # noqa: BLE001
        log.warning("auto segment review failed for %s: %s", job_id, e)


def _same_event(same_id: str, event: dict[str, Any]) -> None:
    ev = dict(event)
    ev.setdefault("ts", time.time())
    with SAME_LOCK:
        SAME_EVENTS.setdefault(same_id, []).append(ev)


def _same_relay(same_id: str, which: str, p0: int, p1: int):
    """把 separate_vocals 内部的 17–38% 进度重映射到 A/B 各自的区间。"""
    def relay(ev: dict[str, Any]) -> None:
        if not isinstance(ev, dict) or ev.get("type") != "progress":
            return
        try:
            raw = float(ev.get("pct") or 17.0)
        except Exception:
            raw = 17.0
        frac = (raw - 17.0) / 21.0
        frac = max(0.0, min(1.0, frac))
        pct = int(round(p0 + frac * (p1 - p0)))
        label = str(ev.get("label") or "人声分离中…")
        label = label.replace("Demucs 加载 htdemucs 并分离人声…", "Demucs 加载模型并分离人声…")
        label = label.replace("，进入多模型推理", "")
        _same_event(same_id, {"type": "progress", "stage": f"separate_{which}", "pct": pct,
                              "label": f"{which.upper()} 段：{label}"})
    return relay


def _trim_media_for_same(src: Path, dst: Path, max_seconds: float) -> Path | None:
    """为同曲鉴定截取前 max_seconds 秒并统一为 44.1 kHz 双声道 WAV；失败返回 None。"""
    try:
        ff = find_ffmpeg()
        cmd = [ff, "-y", "-v", "error", "-nostdin", "-i", str(src), "-t", f"{max_seconds:.1f}",
               "-vn", "-sn", "-dn", "-map", "0:a:0", "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", str(dst)]
        proc = run_cmd(cmd, timeout=600)
        if proc.returncode == 0 and dst.exists() and dst.stat().st_size > 2000:
            return dst
    except Exception as e:  # noqa: BLE001
        log.warning("trim for same-song failed: %s", e)
    try:
        if dst.exists():
            dst.unlink()
    except Exception:
        pass
    return None


def _ensure_same_playback(dest_dir: Path, src: Path, max_seconds: float) -> Path:
    """生成前 max_seconds 秒的 mp3 供浏览器播放/定位；失败返回原始源文件。"""
    out = dest_dir / "playback.mp3"
    if out.exists() and out.stat().st_size > 1000:
        return out
    try:
        ff = find_ffmpeg()
        cmd = [ff, "-y", "-v", "error", "-nostdin", "-i", str(src), "-t", f"{max_seconds:.1f}",
               "-vn", "-sn", "-dn", "-map", "0:a:0", "-c:a", "libmp3lame", "-q:a", "4", str(out)]
        proc = run_cmd(cmd, timeout=600)
        if proc.returncode == 0 and out.exists() and out.stat().st_size > 1000:
            return out
    except Exception as e:  # noqa: BLE001
        log.warning("same-song playback transcode failed: %s", e)
    try:
        if out.exists():
            out.unlink()
    except Exception:
        pass
    return src


def _same_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024 * 4)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _same_media_entry(info: dict[str, Any], filename: str, size: int, sha: str, stored_ext: str) -> dict[str, Any]:
    is_video = bool(info.get("has_video") or info.get("is_video"))
    ext = (stored_ext or Path(filename).suffix or "").lower()
    vcodec = str(info.get("video_codec") or "").lower()
    # 浏览器原生 <video> 只对常见封装 + 开放/通用编码稳妥；HEVC 等编码退回 mp3 试听，
    # 避免「原视频直接播放」在小众编码上黑屏且没有声音。
    browser_video = bool(is_video and ext in BROWSER_VIDEO_EXTS and vcodec in {"h264", "vp8", "vp9", "av1"})
    try:
        dur = float(info.get("duration") or 0.0)
    except Exception:
        dur = 0.0
    return {
        "filename": filename,
        "size_bytes": int(size),
        "sha256": sha,
        "duration": round(dur, 2),
        "is_video": is_video,
        "browser_video": browser_video,
        "width": info.get("width"),
        "height": info.get("height"),
        "audio_codec": info.get("audio_codec"),
        "video_codec": info.get("video_codec"),
    }


def _same_song_thread(same_id: str) -> None:
    workdir = SAME_SONG_DIR / same_id
    state = SAME_STATE[same_id]
    try:
        with _JOB_SLOT:
            state["status"] = "running"
            state["started_at"] = time.time()
            conditions = state.get("conditions") or {}
            src_a = Path(state["source_a"])
            src_b = Path(state["source_b"])
            settings = load_compute_settings()
            if settings.get("mode") == "remote":
                api_url = str(settings.get("api_url") or "")
                _same_event(same_id, {"type": "progress", "stage": "remote", "pct": 1,
                                      "label": f"远程算力 API：正在把 A/B 两段原文件上传到 {api_url} …"})
                client = RemoteComputeClient(api_url, str(settings.get("api_key") or ""))
                sub = client.submit_same_song(src_a, src_b, state["filename_a"], state["filename_b"], conditions)
                remote_sid = str(sub["same_id"])
                _same_event(same_id, {"type": "progress", "stage": "remote", "pct": 3,
                                      "label": f"远程算力：已提交同曲鉴定 {remote_sid}，等待节点分离人声与比较…"})
                status_payload, remote_res = client.wait_same_song(
                    remote_sid, on_event=lambda ev: _same_event(same_id, ev))
                _same_event(same_id, {"type": "progress", "stage": "playback", "pct": 88,
                                      "label": "远程结果已取回，正在本机生成本地试听音频…"})
                # v1.22：节点若附带拼合试听/人声/伴奏分轨（MP3），先下载到本机 compare/ 目录。
                downloaded_compare: set[str] = set()
                for name in (status_payload.get("artifact_names") or []):
                    if name not in SAME_MIX_ARTIFACT_NAMES:
                        continue
                    try:
                        client.download_same_artifact(remote_sid, name, workdir / "compare" / name)
                        downloaded_compare.add(name)
                    except Exception as e:  # noqa: BLE001
                        log.warning("远程同曲分轨下载失败 %s/%s: %s", remote_sid, name, e)
                info_a = probe_media(src_a)
                info_b = probe_media(src_b)
                if not info_a.get("audio_codec") and not info_a.get("duration"):
                    raise RuntimeError("A 段文件没有检测到可解码的音轨")
                if not info_b.get("audio_codec") and not info_b.get("duration"):
                    raise RuntimeError("B 段文件没有检测到可解码的音轨")
                files = {
                    "a": _same_media_entry(info_a, state["filename_a"], state["file_size_a"], state["sha256_a"], state["ext_a"]),
                    "b": _same_media_entry(info_b, state["filename_b"], state["file_size_b"], state["sha256_b"], state["ext_b"]),
                }
                result = rewrite_remote_same_result(remote_res, remote_sid, same_id)
                result["files"] = files
                result["created_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                result["created_ts"] = state["created_at"]
                result["compare_seconds_limit"] = float(SAME_SONG_MAX_SECONDS)
                result["compute"] = {
                    "backend": "remote",
                    "api_url": api_url,
                    "node_name": status_payload.get("node_name") or "",
                    "remote_same_id": remote_sid,
                    "remote_elapsed_seconds": status_payload.get("elapsed_seconds"),
                    "outputs_deleted_on_node": None,
                }
                try:
                    _ensure_same_playback(workdir / "a", src_a, SAME_TRIM_SECONDS)
                    _ensure_same_playback(workdir / "b", src_b, SAME_TRIM_SECONDS)
                except Exception as e:  # noqa: BLE001
                    log.warning("same-song playback failed: %s", e)
                # 拼合试听/分轨元数据：节点已回传则校正本地是否存在，否则本地降级生成（无分离人声时仅原曲拼合）。
                saved_mix = result.get("stem_audio")
                saved_ok = False
                if isinstance(saved_mix, dict) and isinstance(saved_mix.get("tracks"), dict):
                    for key, entry in saved_mix["tracks"].items():
                        if not isinstance(entry, dict) or not entry.get("available"):
                            continue
                        fn = f"{key}.mp3"
                        if fn in downloaded_compare and (workdir / "compare" / fn).exists():
                            entry["url"] = f"/api/same-song/{same_id}/compare/{key}"
                        else:
                            entry["available"] = False
                            entry["url"] = None
                            entry["reason"] = "远程节点未回传该分轨文件（请将算力节点升级到 v1.22+）"
                    main_keys = ("mix_both", "vocals_aligned_both", "vocals_both", "accomp_both", "vocal_diff")
                    saved_ok = any(bool((saved_mix["tracks"].get(k) or {}).get("available")) for k in main_keys)
                    if saved_ok:
                        saved_mix["available"] = True
                        result["stem_audio"] = saved_mix
                if not saved_ok:
                    try:
                        _same_event(same_id, {"type": "progress", "stage": "stem_mix", "pct": 90,
                                              "label": "远程节点未回传分轨，正在本机生成原曲拼合试听…"})
                        result["stem_audio"] = build_same_song_mix(
                            same_dir=workdir, result=result, source_a=src_a, source_b=src_b,
                            emit=lambda ev: _same_event(same_id, ev),
                            max_seconds=float(SAME_SONG_MAX_SECONDS),
                        )
                    except Exception as e:  # noqa: BLE001
                        log.warning("remote same-song local stem mix fallback failed: %s", e)
                        result["stem_audio"] = {"available": False, "reason": f"拼合试听生成失败：{type(e).__name__}: {e}"}
                tmp = workdir / "result.json.tmp"
                tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, workdir / "result.json")
                state["status"] = "done"
                state["result"] = result
                state["finished_at"] = time.time()
                _same_event(same_id, {"type": "result", "pct": 100, "label": "同曲鉴定完成", "result": result})
                deleted_on_node = False
                try:
                    client.delete_same_job(remote_sid)
                    deleted_on_node = True
                except Exception as e:  # noqa: BLE001
                    log.info("远程同曲鉴定清理请求失败（节点会按保留时间自动清理）：%s", e)
                state["result"] = result
                result["compute"]["outputs_deleted_on_node"] = deleted_on_node
                try:
                    tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
                    os.replace(tmp, workdir / "result.json")
                except Exception:  # noqa: BLE001
                    pass
                return
            _same_event(same_id, {"type": "progress", "stage": "prepare", "pct": 4, "label": "读取两段文件信息，确认音轨与时长…"})
            info_a = probe_media(src_a)
            info_b = probe_media(src_b)
            if not info_a.get("audio_codec") and not info_a.get("duration"):
                raise RuntimeError("A 段文件没有检测到可解码的音轨")
            if not info_b.get("audio_codec") and not info_b.get("duration"):
                raise RuntimeError("B 段文件没有检测到可解码的音轨")
            files = {
                "a": _same_media_entry(info_a, state["filename_a"], state["file_size_a"], state["sha256_a"], state["ext_a"]),
                "b": _same_media_entry(info_b, state["filename_b"], state["file_size_b"], state["sha256_b"], state["ext_b"]),
            }
            _same_event(same_id, {"type": "progress", "stage": "prepare", "pct": 8, "label": "文件信息已确认，开始准备比较…"})
            sha_a, sha_b = state["sha256_a"], state["sha256_b"]
            duplicate_bytes = bool(sha_a and sha_a == sha_b)

            stems = {
                "a": {"used": "pending", "error": None},
                "b": {"used": "pending", "error": None},
            }
            if duplicate_bytes:
                _same_event(same_id, {"type": "progress", "stage": "compare", "pct": 35,
                                      "label": "检测到两段文件 SHA-256 完全一致，跳过人声分离…"})
                trim_a = _trim_media_for_same(src_a, workdir / "a" / "trim.wav", SAME_TRIM_SECONDS)
                trim_b = _trim_media_for_same(src_b, workdir / "b" / "trim.wav", SAME_TRIM_SECONDS)
                xa = decode_audio(trim_a or src_a, sr=SR, channels=1, max_duration=float(SAME_SONG_MAX_SECONDS))
                xb = decode_audio(trim_b or src_b, sr=SR, channels=1, max_duration=float(SAME_SONG_MAX_SECONDS))
                stems = {"a": {"used": "skipped_duplicate_file", "error": None}, "b": {"used": "skipped_duplicate_file", "error": None}}
            else:
                xa = xb = None
                for which, src, p0, p1 in (("a", src_a, 10, 35), ("b", src_b, 36, 62)):
                    _same_event(same_id, {"type": "progress", "stage": f"separate_{which}", "pct": p0,
                                          "label": f"{which.upper()} 段：准备分离人声（Demucs）…"})
                    trim = _trim_media_for_same(src, workdir / which / "trim.wav", SAME_TRIM_SECONDS)
                    sep_input = trim or src
                    # 先解码混音：既作人声分离失败时的回退，也用来判断分离结果是否「近乎静音」
                    mix_x = decode_audio(sep_input, sr=SR, channels=1, max_duration=float(SAME_SONG_MAX_SECONDS))
                    mix_rms = float(np.sqrt(np.mean(mix_x.astype(np.float64) ** 2) + 1e-12))
                    try:
                        from core.singing import separate_vocals
                        sep = separate_vocals(sep_input, workdir / which, emit=_same_relay(same_id, which, p0, p1), pct0=p0, pct1=p1)
                    except Exception as e:  # noqa: BLE001
                        log.warning("same-song separate %s failed: %s", which, e)
                        sep = {"available": False, "error": f"{type(e).__name__}: {e}"}
                    if sep.get("available") and sep.get("vocals16k") is not None:
                        x = np.asarray(sep["vocals16k"][: int(SAME_SONG_MAX_SECONDS * SR)], dtype=np.float32)
                        v_rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2) + 1e-12))
                        if v_rms < max(0.0015, 0.02 * mix_rms):
                            # Demucs 对纯音乐/纯器乐或某些合成音会把「人声」判成近乎静音，
                            # 这种输出没法做音高/音色比对，必须退回混音并标注弱旁证。
                            sep = {"available": False, "error": f"分离出的人声过弱（人声 RMS {v_rms:.4f}，混音 RMS {mix_rms:.4f}）"}
                        else:
                            stems[which] = {"used": "demucs_vocals", "error": None}
                            if which == "a":
                                xa = x
                            else:
                                xb = x
                    if not (sep.get("available") and sep.get("vocals16k") is not None):
                        err = str(sep.get("error") or "未知错误")
                        stems[which] = {"used": "mix_fallback", "error": err}
                        _same_event(same_id, {"type": "progress", "stage": f"separate_{which}", "pct": p1,
                                              "label": f"{which.upper()} 段人声分离不可用，退回原始混音比较（伴奏重合会抬高一致度）"})
                        if which == "a":
                            xa = mix_x
                        else:
                            xb = mix_x
                    _same_event(same_id, {"type": "progress", "stage": f"separate_{which}", "pct": p1,
                                          "label": f"{which.upper()} 段人声准备完成"})
                if xa is None or xb is None:
                    raise RuntimeError("未能获得可比较的音频（解码或人声分离失败）")

            _same_event(same_id, {"type": "progress", "stage": "compare", "pct": 68,
                                  "label": "对齐两段旋律，逐帧比较音高、节奏、音色、动态与波形…"})
            result = compare_takes(
                xa, xb, SR,
                file_sha256_a=sha_a, file_sha256_b=sha_b,
                max_seconds=float(SAME_SONG_MAX_SECONDS),
                conditions=conditions,
            )
            stem_fallback = any(v.get("used") == "mix_fallback" for v in stems.values())
            if stem_fallback:
                caveat = " 注意：本次至少有一段人声分离失败，退回原始混音比较，相同伴奏/混音可能抬高一致度，只能作弱旁证。"
                result["verdict"]["detail"] = str(result["verdict"].get("detail") or "") + caveat
                result["limitations"].insert(0, "本次至少一段未能分离人声，退回原始混音比较：相同伴奏、修音与混音会抬高一致度，本结果只能作弱旁证。")
                if isinstance(result.get("limits"), dict):
                    result["limits"]["stem_fallback"] = True

            _same_event(same_id, {"type": "progress", "stage": "playback", "pct": 88, "label": "生成 A/B 两段试听音频…"})
            try:
                _ensure_same_playback(workdir / "a", src_a, SAME_TRIM_SECONDS)
                _ensure_same_playback(workdir / "b", src_b, SAME_TRIM_SECONDS)
            except Exception as e:  # noqa: BLE001
                log.warning("same-song playback failed: %s", e)

            result["id"] = same_id
            result["created_at"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
            result["created_ts"] = state["created_at"]
            result["files"] = files
            result["stems"] = stems
            result["compare_seconds_limit"] = float(SAME_SONG_MAX_SECONDS)
            _same_event(same_id, {"type": "progress", "stage": "stem_mix", "pct": 90,
                                  "label": "生成双歌拼合试听、人声/伴奏分轨与人声反相差异音频…"})
            try:
                result["stem_audio"] = build_same_song_mix(
                    same_dir=workdir, result=result, source_a=src_a, source_b=src_b,
                    emit=lambda ev: _same_event(same_id, ev),
                    max_seconds=float(SAME_SONG_MAX_SECONDS),
                )
            except Exception as e:  # noqa: BLE001
                log.warning("same-song stem mix failed: %s", e)
                result["stem_audio"] = {"available": False, "reason": f"拼合试听生成失败：{type(e).__name__}: {e}"}
            tmp = workdir / "result.json.tmp"
            tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, workdir / "result.json")
            state["status"] = "done"
            state["result"] = result
            state["finished_at"] = time.time()
            _same_event(same_id, {"type": "result", "pct": 100, "label": "同曲鉴定完成", "result": result})
    except SameSongError as e:
        log.warning("same-song %s rejected: %s", same_id, e)
        state["status"] = "error"
        state["error"] = str(e)
        state["finished_at"] = time.time()
        _same_event(same_id, {"type": "error", "message": str(e)})
    except Exception as e:  # noqa: BLE001
        log.exception("same-song %s failed", same_id)
        state["status"] = "error"
        state["error"] = f"{type(e).__name__}: {e}"
        state["finished_at"] = time.time()
        _same_event(same_id, {"type": "error", "message": state["error"]})


def _load_same_from_disk(same_id: str) -> dict[str, Any] | None:
    p = SAME_SONG_DIR / same_id / "result.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _load_result_from_disk(job_id: str) -> dict[str, Any] | None:
    p = JOBS_DIR / job_id / "result.json"
    if not p.exists():
        return None
    try:
        r = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    ec = r.get("evidence_clips") if isinstance(r, dict) else None
    need_attach = not (isinstance(ec, dict) and int(ec.get("version") or 0) >= EVIDENCE_CLIPS_VERSION)
    if need_attach:
        try:
            attach_evidence_clips(r, job_id, JOBS_DIR / job_id, find_source_file(JOBS_DIR / job_id))
        except Exception as e:  # noqa: BLE001
            log.warning("attach clips for old job %s failed: %s", job_id, e)
    attach_interaction_record(JOBS_DIR / job_id, r)
    return r


def _summarize_job(result: dict[str, Any]) -> dict[str, Any]:
    verdict = result.get("verdict", {})
    sc = result.get("score", {})
    return {
        "id": result.get("job_id"),
        "filename": result.get("filename"),
        "created_at": result.get("created_at"),
        "duration": result.get("audio", {}).get("duration"),
        "content_type": result.get("content", {}).get("content_type"),
        "type_label": result.get("content", {}).get("type_label"),
        "p_ai": sc.get("p_ai"),
        "verdict_key": verdict.get("key"),
        "verdict_label": verdict.get("label"),
        "verdict_tone": verdict.get("tone"),
        "confidence": sc.get("confidence", {}).get("score"),
        "is_video": result.get("audio", {}).get("info", {}).get("is_video", False),
        "live": result.get("content", {}).get("live", False),
        "has_spectrogram": bool(result.get("spectrogram_ok")),
        "pitch_score": (result.get("pitch") or {}).get("score") if (result.get("pitch") or {}).get("available") else None,
        "pitch_label": (result.get("pitch") or {}).get("label") if (result.get("pitch") or {}).get("available") else None,
        "visual_p_ai": (result.get("visual") or {}).get("p_ai") if (result.get("visual") or {}).get("available") else None,
        "visual_label": (result.get("visual") or {}).get("label") if (result.get("visual") or {}).get("available") else None,
        "has_visual": bool((result.get("visual") or {}).get("available")),
        "av_score": (result.get("av_sync") or {}).get("score") if (result.get("av_sync") or {}).get("applicable") else None,
        "av_label": (result.get("av_sync") or {}).get("label") if (result.get("av_sync") or {}).get("available") else None,
        "av_applicable": bool((result.get("av_sync") or {}).get("applicable")),
        "av_adjusted": bool(((result.get("score") or {}).get("av_adjustment") or {}).get("applied")),
        "p_ai_audio_only": (result.get("score") or {}).get("p_ai_audio_only"),
        "has_interaction_record": bool(result.get("interaction_record")),
        "interaction_abnormal": int(((result.get("interaction_record") or {}).get("summary") or {}).get("abnormal") or 0),
    }


def _demo_manifest() -> list[dict[str, Any]]:
    p = DEMOS_DIR / "demos.json"
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []


# --------------------------------------------------------------------------- #
# 页面与基础 API
# --------------------------------------------------------------------------- #
@app.get("/")
def index():
    f = STATIC_DIR / "index.html"
    if not f.exists():
        return HTMLResponse("<h1>声鉴 VoiceTrace</h1><p>前端尚未构建。</p>", status_code=200)
    return FileResponse(str(f), media_type="text/html; charset=utf-8")


@app.get("/float")
def float_window_page():
    """实时检测悬浮窗（TOWER-07 立式声鉴塔）：独立小窗页面，完整版与极速轻量版共用。"""
    f = STATIC_DIR / "float.html"
    if not f.exists():
        return HTMLResponse("<h1>声鉴 VoiceTrace · 实时检测悬浮窗</h1><p>悬浮窗页面尚未构建。</p>", status_code=200)
    return FileResponse(str(f), media_type="text/html; charset=utf-8")


@app.post("/api/float/launch")
def api_float_launch(request: Request):
    """打开原生置顶悬浮窗；源码运行时回退到浏览器独立小窗。"""
    try:
        port = int(request.url.port or PORT)
    except Exception:  # noqa: BLE001
        port = int(PORT)
    host = (request.url.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost"):
        return {"ok": False, "mode": "browser", "fallback_url": "/float?standalone=1&form=case", "message": "在线访问请使用浏览器独立小窗模式。"}
    return launch_float_window(port, ROOT)


@app.get("/api/float/clips")
def api_float_clips_list():
    """悬浮窗录音存档列表（最近 3 分钟滚动缓存 / 手动录制保存的 WAV）。"""
    return {
        "ok": True,
        "profile": "full",
        "dir": str(float_clips_dir()),
        "max_seconds": int(FLOAT_CLIP_MAX_SECONDS),
        "clips": float_list_clips(),
    }


@app.post("/api/float/clips")
async def api_float_clips_save(file: UploadFile = File(...)):
    """保存悬浮窗缓存的最近一段音频为 WAV 文件。"""
    data = await file.read(FLOAT_CLIP_MAX_BYTES + 1)
    try:
        meta = float_save_clip(file.filename or "", data)
    except ValueError as e:
        return JSONResponse({"detail": str(e)}, status_code=400)
    return {"ok": True, "clip": meta}


@app.post("/api/float/clips/open")
def api_float_clips_open():
    """在系统文件管理器中打开录音保存目录。"""
    try:
        path = float_open_clips_dir()
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"detail": f"无法打开保存目录：{e}"}, status_code=500)
    return {"ok": True, "dir": path}


@app.get("/api/float/clips/{filename}", response_model=None)
def api_float_clips_get(filename: str):
    path = float_resolve_clip(filename)
    if path is None:
        return JSONResponse({"detail": "录音文件不存在"}, status_code=404)
    return FileResponse(str(path), media_type="audio/wav", filename=path.name, headers={"Cache-Control": "no-store"})


@app.get("/favicon.ico")
def favicon():
    ico = STATIC_DIR / "assets" / "favicon.ico"
    if ico.exists():
        return FileResponse(str(ico), media_type="image/x-icon")
    ico = STATIC_DIR / "favicon.svg"
    if ico.exists():
        return FileResponse(str(ico), media_type="image/svg+xml")
    return JSONResponse({}, status_code=204)


def _vision_status() -> dict[str, Any]:
    try:
        from core.vision import VISION_MANAGER
        return VISION_MANAGER.status()
    except Exception as e:  # noqa: BLE001
        return {"available": False, "loaded": [], "errors": {"import": str(e)}}


def _av_status() -> dict[str, Any]:
    try:
        from core import av_sync as avm
        return {
            "available": bool(avm.AV_MODEL_PATH.exists() and avm.AV_MP_LIBS.exists()),
            "model": bool(avm.AV_MODEL_PATH.exists()),
            "libs": bool(avm.AV_MP_LIBS.exists()),
            "loaded": avm._FACE_ENGINE is not None,
            "error": avm._FACE_ENGINE_ERROR,
            "tracker": "MediaPipe Face Landmarker 478 pts · 15 fps",
        }
    except Exception as e:  # noqa: BLE001
        return {"available": False, "error": f"{type(e).__name__}: {e}"}


_REMOTE_HEALTH_CACHE: dict[str, Any] = {"key": None, "ts": 0.0, "value": None}
_REMOTE_HEALTH_LOCK = threading.Lock()


def _remote_probe_summary(settings: dict[str, Any], ttl: float = 4.5, timeout: float = 2.2) -> dict[str, Any]:
    """探测远程算力节点并做短缓存；任何异常都转为 ok=False，绝不影响本机健康接口。"""
    api_url = str(settings.get("api_url") or "")
    api_key = str(settings.get("api_key") or "")
    ckey = (api_url, api_key)
    now = time.time()
    with _REMOTE_HEALTH_LOCK:
        if _REMOTE_HEALTH_CACHE.get("key") == ckey and (now - float(_REMOTE_HEALTH_CACHE.get("ts") or 0)) < ttl:
            return dict(_REMOTE_HEALTH_CACHE["value"])
    summary: dict[str, Any]
    try:
        h = probe_remote_health(api_url, api_key, timeout=timeout)
        models = h.get("models") if isinstance(h.get("models"), dict) else {}
        summary = {
            "ok": True,
            "error": None,
            "api_url": api_url,
            "node_name": h.get("node_name") or "远程算力节点",
            "gpu": h.get("gpu") or "未知显卡",
            "device": h.get("device") or "",
            "version": h.get("version") or "",
            "ready": bool(h.get("ready")),
            "ffmpeg": bool(h.get("ffmpeg")),
            "models_loaded": models.get("loaded") or [],
            "models_errors": models.get("errors") or {},
            "queue": h.get("queue") or {},
            "limits": h.get("limits") or {},
            "capabilities": h.get("capabilities") or {},
            "vram": h.get("vram") or {},
            "latency_ms": h.get("__latency_ms"),
            "retention_hours": h.get("retention_hours"),
            "checked_at": now,
        }
    except Exception as e:  # noqa: BLE001
        summary = {
            "ok": False,
            "error": str(e),
            "api_url": api_url,
            "node_name": "",
            "gpu": "",
            "device": "",
            "version": "",
            "ready": False,
            "ffmpeg": False,
            "models_loaded": [],
            "models_errors": {},
            "queue": {},
            "limits": {},
            "capabilities": {},
            "vram": {},
            "latency_ms": None,
            "retention_hours": None,
            "checked_at": now,
        }
    with _REMOTE_HEALTH_LOCK:
        _REMOTE_HEALTH_CACHE["key"] = ckey
        _REMOTE_HEALTH_CACHE["ts"] = now
        _REMOTE_HEALTH_CACHE["value"] = dict(summary)
    return summary


@app.get("/api/public-config")
def public_config(request: Request):
    if RETENTION_HOURS > 0:
        privacy = (f"公开体验版：文件仅用于本次 AI 检测，上传内容与检测记录将在 {RETENTION_HOURS} 小时后自动删除；"
                   "请勿上传非本人所有或含敏感信息的材料。检测结果仅供辅助参考，不构成法律或事实认定的唯一依据。")
    else:
        try:
            _cmode = load_compute_settings()["mode"]
        except Exception:  # noqa: BLE001
            _cmode = "local"
        if _cmode == "remote":
            privacy = "远程算力模式：文件会发送到你自行配置的远程算力节点分析；本机只保存结果与日志，不会上传到官方服务器。"
        else:
            privacy = "本机版：文件只保存在这台电脑上，不会上传到云端。检测结果仅供辅助参考。"
    try:
        _cmode = load_compute_settings()["mode"]
    except Exception:  # noqa: BLE001
        _cmode = "local"
    return {
        "public": PUBLIC_MODE,
        "access_required": bool(ACCESS_CODE),
        "authed": _is_authed(request),
        "max_upload_mb": MAX_UPLOAD_MB,
        "max_duration_sec": MAX_DURATION,
        "rate_per_hour": RATE_PER_HOUR,
        "queue_limit": MAX_QUEUE,
        "retention_hours": RETENTION_HOURS,
        "privacy_text": privacy,
        "version": APP_VERSION,
        "compute_mode": _cmode,
    }


@app.post("/api/auth")
async def auth_access(request: Request):
    if not ACCESS_CODE:
        return {"ok": True}
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    code = str((body or {}).get("code") or "").strip() if isinstance(body, dict) else ""
    if not code or not hmac.compare_digest(code, ACCESS_CODE):
        raise HTTPException(401, "访问口令不正确")
    resp = JSONResponse({"ok": True})
    resp.set_cookie("vt_session", _ACCESS_TOKEN, max_age=30 * 24 * 3600, httponly=True,
                    samesite="lax", secure=COOKIE_SECURE, path="/")
    return resp


# --------------------------------------------------------------------------- #
# 计算模式（CPU / 显卡 / 混合）——悬浮窗与状态条随时切换
# --------------------------------------------------------------------------- #
@app.get("/api/compute")
def api_compute_get() -> dict[str, Any]:
    """返回当前计算偏好、实际后端、可选模式与版本。"""
    return _full_device_payload()


@app.post("/api/compute")
async def api_compute_set(payload: dict[str, Any]) -> JSONResponse:
    """切换 CPU / 显卡 / 混合；成功前预加载双旗舰模型，失败自动回退 CPU。"""
    pref = str((payload or {}).get("device", "") or (payload or {}).get("mode", "") or "").strip()
    try:
        pref = device_prefs.canonical_device_pref(pref)
    except ValueError:
        return JSONResponse({"detail": "未知的计算设备选项，可选：hybrid（混合）/ cpu / gpu"}, status_code=400)
    if _compute_is_remote():
        return JSONResponse({"detail": "当前为远程算力模式，请先在「算力设置」切回本机算力，再切换 CPU / 显卡 / 混合。"}, status_code=409)
    try:
        res = await asyncio.to_thread(_switch_full_device_pref, pref)
        return JSONResponse(res)
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        log.exception("完整版切换计算模式失败")
        return JSONResponse({"detail": f"切换计算模式失败：{exc}", **_full_device_payload()}, status_code=500)


# --------------------------------------------------------------------------- #
# v1.34 更新检测与自动更新
# --------------------------------------------------------------------------- #
@app.get("/api/update/status")
def update_status():
    """轻量轮询：返回当前/最新版本、安装形态、自动更新设置与安装进度。"""
    return vt_updater.status(ROOT, APP_VERSION)


@app.post("/api/update/check")
def update_check():
    """主动向 Gitee / GitHub 检查最新 Release（带缓存与超时回退）。"""
    return vt_updater.check_for_update(ROOT, APP_VERSION, force=True)


@app.post("/api/update/apply")
async def update_apply(request: Request):
    """下载并安装新版本（仅本地安装形态），随后由重启助手自动重启服务。"""
    if PUBLIC_MODE:
        raise HTTPException(403, "公开体验版不支持在线更新")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    target = str((body or {}).get("version") or "").strip() if isinstance(body, dict) else ""
    if not _system_idle_for_update():
        raise HTTPException(409, "当前有检测任务正在进行，请等待完成后再更新")
    port = request.url.port or PORT
    try:
        res = await asyncio.to_thread(
            vt_updater.apply_update,
            ROOT,
            APP_VERSION,
            port,
            target or None,
            "manual",
            True,
        )
    except UpdateError as e:
        raise HTTPException(400, str(e)) from e
    log.info("update applied via API: %s", res)
    return res


@app.post("/api/update/settings")
async def update_settings(request: Request):
    """开关「自动检查并安装更新」。"""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    updates: dict[str, Any] = {}
    if isinstance(body, dict) and "auto_update" in body:
        updates["auto_update"] = bool(body.get("auto_update"))
    settings = vt_updater.save_settings(ROOT, updates)
    return {"ok": True, "settings": settings, "install": vt_updater.detect_install_mode(ROOT)}


@app.get("/api/health")
def health():
    try:
        settings = load_compute_settings()
    except Exception as e:  # noqa: BLE001
        log.warning("读取算力设置失败：%s", e)
        settings = {"mode": "local", "api_url": "", "api_key": ""}
    if settings["mode"] == "remote":
        remote = _remote_probe_summary(settings)
        models_stub = {
            "device": "remote_api",
            "gpu": remote.get("gpu") or "远程算力",
            "loaded": remote.get("models_loaded") or [],
            "files_ready": {},
            "errors": remote.get("models_errors") or {},
            "load_seconds": {},
        }
        return {
            "ok": True,
            "name": APP_NAME,
            "version": APP_VERSION,
            "device": "remote_api",
            "device_pref": "remote",
            "compute_label": "远程算力",
            "gpu": remote.get("gpu") or "远程算力",
            "vram": {},
            "ffmpeg": True,
            "models": models_stub,
            "ready": bool(remote.get("ok") and remote.get("ready")),
            "vision": {"available": False, "loaded": [], "errors": {}, "remote": True},
            "av_sync": {"available": False, "remote": True},
            "same_song": {"available": True, "version": SAME_SONG_VERSION, "max_seconds": float(SAME_SONG_MAX_SECONDS), "remote": True},
            "model_cards": MODEL_CARDS,
            "server_time": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "compute_mode": "remote",
            "compute": {"mode": "remote", "api_url": settings.get("api_url") or "", "remote": remote},
        }
    st = manager.status()
    vram = manager.vram_info()
    ff_ok = any(Path(p).exists() for p in FFMPEG_CANDIDATES)
    return {
        "ok": True,
        "name": APP_NAME,
        "version": APP_VERSION,
        "device": st["device"],
        "device_pref": _device_pref,
        "compute_label": compute_utils.compute_label(manager, _device_pref),
        "gpu": st["gpu"],
        "vram": vram,
        "ffmpeg": ff_ok,
        "models": st,
        "ready": bool(st["files_ready"].get("aasist4") and st["files_ready"].get("spectra")),
        "vision": _vision_status(),
        "av_sync": _av_status(),
        "same_song": {"available": True, "version": SAME_SONG_VERSION, "max_seconds": float(SAME_SONG_MAX_SECONDS)},
        "model_cards": MODEL_CARDS,
        "server_time": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "compute_mode": "local",
        "compute": {"mode": "local"},
    }


@app.post("/api/warmup")
def warmup():
    try:
        settings = load_compute_settings()
    except Exception:  # noqa: BLE001
        settings = {"mode": "local"}
    if settings["mode"] == "remote":
        remote = _remote_probe_summary(settings)
        return {"ok": True, "remote": True, "status": {"device": "remote_api", "gpu": remote.get("gpu") or "远程算力"},
                "detail": "当前为远程算力模式，无需本机预热；任务由远程算力节点执行"}
    st = manager.warmup(["aasist4", "spectra", "audioset", "wavlm_sv"])
    try:
        from core.singing import sofia_ready, _load_sofia
        if sofia_ready():
            _load_sofia(manager)
    except Exception as e:  # noqa: BLE001
        log.warning("SOFIA warmup failed: %s", e)
    try:
        from core.vision import VISION_MANAGER
        VISION_MANAGER.warmup()
    except Exception as e:  # noqa: BLE001
        log.warning("vision warmup failed: %s", e)
    return {"ok": True, "status": st}


# --------------------------------------------------------------------------- #
# 算力设置：本机算力 / 远程算力 API（把低配电脑的离线检测交给独立算力节点）
# --------------------------------------------------------------------------- #
@app.get("/api/compute/settings")
def get_compute_settings():
    return public_compute_settings()


@app.post("/api/compute/settings")
async def set_compute_settings(request: Request):
    if PUBLIC_MODE:
        raise HTTPException(403, "公开体验版请通过环境变量 VOICETRACE_COMPUTE_* 配置算力，界面不保存设置")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        raise HTTPException(400, "请求体必须是 JSON 对象")
    try:
        update_compute_settings(body)
    except ComputeSettingsError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "settings": public_compute_settings()}


@app.post("/api/compute/test")
async def test_compute_settings(request: Request):
    if PUBLIC_MODE:
        raise HTTPException(403, "公开体验版请通过环境变量配置算力，界面不测试连接")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    if not isinstance(body, dict):
        raise HTTPException(400, "请求体必须是 JSON 对象")
    saved = load_compute_settings()
    try:
        url = normalize_api_url(body.get("api_url") if body.get("api_url") is not None else saved.get("api_url"))
    except ComputeSettingsError as e:
        return {"ok": False, "detail": str(e)}
    if not url:
        return {"ok": False, "detail": "请先填写远程算力节点的 API 地址"}
    key = str(body.get("api_key") or "").strip()
    if not key:
        # 只有测试地址与已保存地址完全一致时才复用本机保存的 Key，绝不把 Key 发给新地址
        if url == saved.get("api_url"):
            key = str(saved.get("api_key") or "")
    if not key:
        return {"ok": False, "detail": "请填写远程算力节点的 API Key（可在节点启动窗口或节点 data/compute_node_key.txt 查看）"}
    try:
        h = probe_remote_health(url, key, timeout=6.0)
    except ComputeClientError as e:
        return {"ok": False, "detail": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "detail": f"测试连接失败：{type(e).__name__}: {e}"}
    models = h.get("models") if isinstance(h.get("models"), dict) else {}
    ready = bool(h.get("ready"))
    detail = f"已连接节点「{h.get('node_name') or '未命名'}」 · {h.get('gpu') or '未知显卡'} · v{h.get('version') or '?'}"
    if not ready:
        detail += " · 注意：节点模型文件不完整，请先在节点运行 download / 一键部署"
    elif not h.get("ffmpeg"):
        detail += " · 注意：节点未检测到 FFmpeg，部分媒体可能无法解码"
    queue = h.get("queue") or {}
    if isinstance(queue, dict) and (queue.get("active") or queue.get("queued")):
        detail += f" · 当前队列 {queue.get('active', 0)} 运行 / {queue.get('queued', 0)} 等待"
    return {
        "ok": True,
        "detail": detail,
        "health": {
            "ok": True,
            "api_version": h.get("api_version"),
            "node_name": h.get("node_name"),
            "version": h.get("version"),
            "gpu": h.get("gpu"),
            "device": h.get("device"),
            "vram": h.get("vram") or {},
            "ready": ready,
            "ffmpeg": bool(h.get("ffmpeg")),
            "models_loaded": models.get("loaded") or [],
            "queue": queue,
            "limits": h.get("limits") or {},
            "capabilities": h.get("capabilities") or {},
            "retention_hours": h.get("retention_hours"),
            "latency_ms": h.get("__latency_ms"),
        },
    }


@app.get("/api/demos")
def list_demos():
    out = []
    for d in _demo_manifest():
        item = dict(d)
        item["audio_url"] = f"/api/demos/{d['id']}/audio"
        if d.get("report_id"):
            item["report_url"] = f"/api/jobs/{d['report_id']}/result"
        out.append(item)
    return {"demos": out}


@app.get("/api/demos/{demo_id}/audio")
def demo_audio(demo_id: str):
    if not re.fullmatch(r"[a-zA-Z0-9_\-]+", demo_id):
        raise HTTPException(400, "invalid demo id")
    for ext in (".mp3", ".wav", ".m4a"):
        p = DEMOS_DIR / f"{demo_id}{ext}"
        if p.exists():
            mt = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4"}[ext]
            return FileResponse(str(p), media_type=mt, filename=p.name)
    raise HTTPException(404, "demo audio not found")


# --------------------------------------------------------------------------- #
# 上传与任务
# --------------------------------------------------------------------------- #
@app.post("/api/jobs")
async def create_job(
    request: Request,
    file: UploadFile = File(...),
    mode: str = Form("auto"),
    interaction_record: UploadFile | None = File(None),
):
    mode = mode if mode in ("auto", "speech", "song") else "auto"
    ip = _client_ip(request)
    if MAX_QUEUE > 0 and _active_job_count() >= MAX_QUEUE:
        raise HTTPException(503, f"当前排队任务已满（最多 {MAX_QUEUE} 个），请稍后再试")
    wait_s = _rate_retry_after(ip)
    if wait_s > 0:
        mins = max(1, (wait_s + 59) // 60)
        raise HTTPException(429, f"本小时体验次数已用完（每小时 {RATE_PER_HOUR} 次），请约 {mins} 分钟后再试")
    filename = file.filename or "upload.bin"
    ext = Path(filename).suffix.lower()
    if ext and ext not in ALLOWED_EXT:
        # 不直接按后缀拒绝：容器可能没有扩展名；只对明显不支持的提示
        log.info("unusual extension: %s", ext)
    job_id = uuid.uuid4().hex[:12]
    workdir = JOBS_DIR / job_id
    workdir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^\w\u4e00-\u9fff.\-]+", "_", Path(filename).name)[-80:] or "upload.bin"
    source = workdir / ("source" + (ext if re.fullmatch(r"\.[a-z0-9]{1,6}", ext) else ".bin"))
    total = 0
    try:
        with open(source, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024 * 2)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"文件超过 {MAX_UPLOAD_MB} MB 上限")
                f.write(chunk)
    except HTTPException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(workdir, ignore_errors=True)
        raise HTTPException(500, f"保存上传文件失败：{e}")
    if total == 0:
        shutil.rmtree(workdir, ignore_errors=True)
        raise HTTPException(400, "空文件")
    interaction_saved: dict[str, Any] | None = None
    if interaction_record is not None:
        try:
            raw_ir = await interaction_record.read(INTERACTION_MAX_BYTES + 1)
            if not raw_ir:
                raise InteractionRecordError("互动记录文件为空")
            if len(raw_ir) > INTERACTION_MAX_BYTES:
                raise InteractionRecordError(f"互动记录超过 {INTERACTION_MAX_BYTES // 1024} KB 上限")
            try:
                payload_ir = json.loads(raw_ir.decode("utf-8-sig"))
            except Exception as e:  # noqa: BLE001
                raise InteractionRecordError(f"不是有效的 JSON 文件（{type(e).__name__}）")
            interaction_saved = normalize_interaction_record(payload_ir)
            (workdir / INTERACTION_RECORD_FILE).write_text(
                json.dumps(interaction_saved, ensure_ascii=False), encoding="utf-8"
            )
        except InteractionRecordError as e:
            shutil.rmtree(workdir, ignore_errors=True)
            raise HTTPException(400, f"互动记录无效：{e}")
        except Exception as e:  # noqa: BLE001
            log.warning("save interaction record failed: %s", e)
            shutil.rmtree(workdir, ignore_errors=True)
            raise HTTPException(400, "互动记录读取失败，请重新导出后再试")
    _rate_record(ip)
    state = {
        "id": job_id, "status": "queued", "filename": safe_name, "original_filename": filename,
        "file_size": total, "mode": mode, "created_at": time.time(), "workdir": str(workdir),
        "source": str(source),
    }
    JOB_STATE[job_id] = state
    JOB_EVENTS[job_id] = []
    t = threading.Thread(target=_job_thread, args=(job_id, source, safe_name, mode, total), daemon=True, name=f"job-{job_id}")
    t.start()
    return {"job_id": job_id, "status": "queued", "filename": safe_name, "mode": mode, "file_size": total,
            "has_interaction_record": bool(interaction_saved)}


@app.get("/api/jobs")
def list_jobs(limit: int = 30):
    if PUBLIC_MODE:
        # 公开体验版不暴露全站历史：每个人只看到自己当前报告链接，避免泄露他人上传内容
        return {"jobs": [], "public_mode": True}
    items = []
    if JOBS_DIR.exists():
        for p in JOBS_DIR.iterdir():
            if not p.is_dir():
                continue
            rp = p / "result.json"
            if not rp.exists():
                continue
            try:
                r = json.loads(rp.read_text(encoding="utf-8"))
                if isinstance(r, dict) and r.get("segment_version_of"):
                    continue  # 分段独立复检子任务不混入历史列表，随父报告访问
                items.append(_summarize_job(r))
            except Exception:
                continue
    items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    return {"jobs": items[: max(1, min(limit, 100))]}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    state = JOB_STATE.get(job_id)
    if state:
        return {
            "id": job_id, "status": state["status"], "filename": state.get("filename"),
            "file_size": state.get("file_size"), "mode": state.get("mode"),
            "error": state.get("error"), "events": JOB_EVENTS.get(job_id, []),
            "result": state.get("result"),
        }
    result = _load_result_from_disk(job_id)
    if result:
        return {"id": job_id, "status": "done", "filename": result.get("filename"), "events": [], "result": result}
    raise HTTPException(404, "任务不存在")


@app.get("/api/jobs/{job_id}/result")
def job_result(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    state = JOB_STATE.get(job_id)
    if state and state.get("result"):
        return state["result"]
    r = _load_result_from_disk(job_id)
    if not r:
        raise HTTPException(404, "结果尚未生成")
    return r


@app.get("/api/jobs/{job_id}/audio")
def job_audio(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    workdir = JOBS_DIR / job_id
    pb = workdir / "playback.mp3"
    if pb.exists() and pb.stat().st_size > 1000:
        return FileResponse(str(pb), media_type="audio/mpeg")
    # 尝试现转码
    srcs = list(workdir.glob("source.*"))
    if not srcs:
        raise HTTPException(404, "源文件不存在")
    out = _ensure_playback(workdir, srcs[0])
    if out.suffix.lower() == ".mp3" and out.exists():
        return FileResponse(str(out), media_type="audio/mpeg")
    return FileResponse(str(out), media_type="application/octet-stream")


@app.get("/api/jobs/{job_id}/recording.wav")
def job_recording_wav(job_id: str, download: int = Query(0)):
    """v1.36：实时麦克风任务的完整录音 WAV（用于保存 / 剪辑另存为）。"""
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    result = _load_job_result_any(job_id)
    if not result:
        raise HTTPException(404, "结果尚未生成")
    if not bool((result.get("content") or {}).get("live")):
        raise HTTPException(404, "该任务没有实时录音文件")
    wav = JOBS_DIR / job_id / "source.wav"
    if not wav.exists():
        raise HTTPException(404, "实时录音文件不存在或已删除")
    if download:
        return FileResponse(str(wav), media_type="audio/wav", filename="VoiceTrace-live-recording.wav")
    return FileResponse(str(wav), media_type="audio/wav")


@app.get("/api/jobs/{job_id}/evidence-clip")
def job_evidence_clip(
    job_id: str,
    kind: str = Query("audio"),
    start: float = Query(0.0),
    end: float = Query(0.0),
    download: int = Query(0),
):
    """按需生成并返回某条证据对应的视频切片 / 音频切片 / 关键帧。"""
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    kind = (kind or "audio").lower()
    if kind not in ("video", "audio", "poster"):
        raise HTTPException(400, "kind 仅支持 video / audio / poster")
    start_raw, end_raw = float(start), float(end)
    if not (math.isfinite(start_raw) and math.isfinite(end_raw)) or start_raw < 0 or end_raw <= start_raw:
        raise HTTPException(400, "无效的切片时间范围")
    workdir = JOBS_DIR / job_id
    source = find_source_file(workdir)
    if source is None:
        raise HTTPException(404, "源文件不存在，无法生成证据切片")
    state = JOB_STATE.get(job_id)
    r = (state.get("result") if state else None) or _load_result_from_disk(job_id) or {}
    info = (r.get("audio") or {}).get("info") or {}
    vid_exts = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".ts", ".3gp", ".mpg", ".mpeg"}
    is_video = bool(info.get("is_video") or info.get("has_video") or source.suffix.lower() in vid_exts)
    if kind in ("video", "poster") and not is_video:
        raise HTTPException(400, "纯音频任务没有视频画面，只能生成音频切片")
    try:
        duration = float((r.get("audio") or {}).get("duration") or info.get("duration") or 0.0)
    except Exception:
        duration = 0.0
    st = round(max(0.0, start_raw), 1)
    en = round(max(st + 0.2, end_raw), 1)
    if dur_cap := (duration if math.isfinite(duration) and duration > 0 else 0.0):
        if st >= dur_cap - 0.05:
            raise HTTPException(400, "切片起点超出音频时长")
        en = min(en, round(dur_cap + 0.05, 1))
    if en - st > 30.0:
        en = round(st + 30.0, 1)
    if en <= st:
        raise HTTPException(400, "无效的切片时间范围")
    lk = _clip_lock(f"{job_id}:{kind}:{st:.1f}:{en:.1f}")
    with lk:
        try:
            path = _ensure_evidence_clip(workdir, source, kind, st, en, is_video)
        except Exception as e:  # noqa: BLE001
            log.warning("evidence clip failed for %s: %s", job_id, e)
            raise HTTPException(500, f"证据切片生成失败：{e}") from e
    media = {"video": "video/mp4", "audio": "audio/mpeg", "poster": "image/jpeg"}[kind]
    fname = f"evidence-{kind}-{st:.1f}-{en:.1f}.{ {'video': 'mp4', 'audio': 'mp3', 'poster': 'jpg'}[kind] }"
    headers = {"Cache-Control": "private, max-age=3600"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="{fname}"'
    return FileResponse(str(path), media_type=media, headers=headers)


# --------------------------------------------------------------------------- #
# v1.33 真假切换分段：状态查询 / 生成双版本独立复检
# --------------------------------------------------------------------------- #
@app.get("/api/jobs/{job_id}/segment-review")
def job_segment_review(job_id: str):
    """返回整片的分段审阅与双版本独立鉴定状态（含运行中版本进度）。"""
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    r = _load_job_result_any(job_id)
    if not r:
        raise HTTPException(404, "结果不存在")
    sr = _segment_review_for_client(job_id, r)
    return {"job_id": job_id, "segment_review": sr}


@app.post("/api/jobs/{job_id}/segment-review/run")
async def job_segment_review_run(job_id: str, request: Request):
    """启动「真人真唱候选版 + AI 假唱候选版」两版独立复检（后台串行占用 GPU 队列）。"""
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    r = _load_job_result_any(job_id)
    if not r:
        raise HTTPException(404, "结果不存在")
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    force = bool(body.get("force")) if isinstance(body, dict) else False
    sr = r.get("segment_review")
    if not isinstance(sr, dict) or not sr.get("mixed"):
        if not isinstance(sr, dict) or not sr.get("version"):
            sr = build_segment_review(r, job_id=job_id)
            r["segment_review"] = sr
            _persist_job_result(job_id, r)
        raise HTTPException(400, "未检出可拆分的真假切换候选段，本报告不提供双版本独立鉴定")
    if force:
        with _SEGMENT_GUARD:
            if job_id in _SEGMENT_ACTIVE:
                raise HTTPException(409, "双版本独立鉴定正在生成中，请等待完成")
            old_children = []
            for v in (sr.get("versions") or []):
                if isinstance(v, dict):
                    if v.get("job_id"):
                        old_children.append(str(v["job_id"]))
                    v.update({"status": "pending", "job_id": None, "view": None, "error": None,
                              "progress_label": "", "finished_at": None})
                    v.pop("progress", None)
            sr["status"] = "idle"
            sr["error"] = None
            _persist_job_result(job_id, r)
            for cid in old_children:
                JOB_STATE.pop(cid, None)
                JOB_EVENTS.pop(cid, None)
                if re.fullmatch(r"[a-f0-9]{6,20}", cid):
                    shutil.rmtree(JOBS_DIR / cid, ignore_errors=True)
    try:
        sr = _start_segment_review(job_id, auto=False)
    except HTTPException:
        raise
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    r2 = _load_job_result_any(job_id) or r
    return {"ok": True, "job_id": job_id, "segment_review": _segment_review_for_client(job_id, r2)}


# --------------------------------------------------------------------------- #
# 同曲鉴定：上传两段同一首歌的不同时期录音/录屏，比较「模板级复现」程度
# --------------------------------------------------------------------------- #
SAME_CONDITION_KEYS = {"same_device", "same_environment", "same_processing", "body_state_changed", "emotion_changed", "long_gap"}


def _parse_same_conditions(raw: str) -> dict[str, bool]:
    if not raw or not raw.strip():
        return {}
    try:
        obj = json.loads(raw)
    except Exception:
        raise HTTPException(400, "conditions 不是合法的 JSON")
    if not isinstance(obj, dict):
        raise HTTPException(400, "conditions 必须是 JSON 对象")
    out: dict[str, bool] = {}
    for k, v in obj.items():
        if k not in SAME_CONDITION_KEYS or v is None:
            continue
        if not isinstance(v, bool):
            raise HTTPException(400, f"conditions.{k} 只能是 true / false")
        out[k] = v
    return out


@app.post("/api/same-song")
async def create_same_song(
    request: Request,
    file_a: UploadFile = File(...),
    file_b: UploadFile = File(...),
    conditions: str = Form(""),
):
    if MAX_QUEUE > 0 and _active_job_count() >= MAX_QUEUE:
        raise HTTPException(503, f"当前排队任务已满（最多 {MAX_QUEUE} 个），请稍后再试")
    ip = _client_ip(request)
    wait_s = _rate_retry_after(ip)
    if wait_s > 0:
        mins = max(1, (wait_s + 59) // 60)
        raise HTTPException(429, f"本小时体验次数已用完（每小时 {RATE_PER_HOUR} 次），请约 {mins} 分钟后再试")
    cond_dict = _parse_same_conditions(conditions or "")

    same_id = uuid.uuid4().hex[:12]
    workdir = SAME_SONG_DIR / same_id
    (workdir / "a").mkdir(parents=True, exist_ok=True)
    (workdir / "b").mkdir(parents=True, exist_ok=True)

    def _prep(upload: UploadFile, which: str) -> tuple[str, str, Path, str]:
        filename = upload.filename or f"upload_{which}.bin"
        ext = Path(filename).suffix.lower()
        stored_ext = ext if re.fullmatch(r"\.[a-z0-9]{1,6}", ext) else ".bin"
        safe_name = re.sub(r"[^\w\u4e00-\u9fff.\-]+", "_", Path(filename).name)[-80:] or f"upload_{which}.bin"
        dest = workdir / which / ("source" + stored_ext)
        return filename, safe_name, dest, stored_ext

    _, name_a, dest_a, ext_a = _prep(file_a, "a")
    _, name_b, dest_b, ext_b = _prep(file_b, "b")

    async def _save(upload: UploadFile, dest: Path) -> tuple[int, str]:
        total = 0
        h = hashlib.sha256()
        with open(dest, "wb") as f:
            while True:
                chunk = await upload.read(1024 * 1024 * 2)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"单个文件超过 {MAX_UPLOAD_MB} MB 上限")
                h.update(chunk)
                f.write(chunk)
        return total, h.hexdigest()

    try:
        size_a, sha_a = await _save(file_a, dest_a)
        size_b, sha_b = await _save(file_b, dest_b)
    except HTTPException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(workdir, ignore_errors=True)
        raise HTTPException(500, f"保存上传文件失败：{e}")
    if size_a == 0 or size_b == 0:
        shutil.rmtree(workdir, ignore_errors=True)
        raise HTTPException(400, "A 段或 B 段为空文件，请重新选择")
    _rate_record(ip)
    state = {
        "id": same_id, "status": "queued", "created_at": time.time(), "workdir": str(workdir),
        "filename_a": name_a, "filename_b": name_b,
        "file_size_a": size_a, "file_size_b": size_b,
        "sha256_a": sha_a, "sha256_b": sha_b,
        "source_a": str(dest_a), "source_b": str(dest_b), "ext_a": ext_a, "ext_b": ext_b,
        "conditions": cond_dict,
    }
    SAME_STATE[same_id] = state
    with SAME_LOCK:
        SAME_EVENTS[same_id] = []
    t = threading.Thread(target=_same_song_thread, args=(same_id,), daemon=True, name=f"same-{same_id}")
    t.start()
    return {
        "id": same_id, "status": "queued", "filename_a": name_a, "filename_b": name_b,
        "file_size_a": size_a, "file_size_b": size_b, "conditions": cond_dict,
    }


@app.get("/api/same-song/{same_id}")
def same_song_status(same_id: str):
    if not re.fullmatch(r"[a-f0-9]{6,20}", same_id):
        raise HTTPException(400, "invalid same-song id")
    state = SAME_STATE.get(same_id)
    if state:
        return {
            "id": same_id, "status": state.get("status"),
            "filename_a": state.get("filename_a"), "filename_b": state.get("filename_b"),
            "file_size_a": state.get("file_size_a"), "file_size_b": state.get("file_size_b"),
            "error": state.get("error"), "events": SAME_EVENTS.get(same_id, []),
            "result": state.get("result"),
        }
    result = _load_same_from_disk(same_id)
    if result:
        return {"id": same_id, "status": "done", "events": [], "result": result,
                "filename_a": (result.get("files") or {}).get("a", {}).get("filename"),
                "filename_b": (result.get("files") or {}).get("b", {}).get("filename")}
    raise HTTPException(404, "同曲鉴定任务不存在或已过期清理")


@app.get("/api/same-song/{same_id}/result")
def same_song_result(same_id: str):
    if not re.fullmatch(r"[a-f0-9]{6,20}", same_id):
        raise HTTPException(400, "invalid same-song id")
    state = SAME_STATE.get(same_id)
    if state and state.get("result"):
        return state["result"]
    result = _load_same_from_disk(same_id)
    if not result:
        raise HTTPException(404, "同曲鉴定结果尚未生成")
    return result


def _same_find_source(workdir: Path, which: str) -> Path | None:
    d = workdir / which
    try:
        for p in sorted(d.glob("source.*")):
            if p.is_file() and p.stat().st_size > 0:
                return p
    except OSError:
        pass
    return None


@app.get("/api/same-song/{same_id}/media/{which}")
def same_song_media(same_id: str, which: str):
    if not re.fullmatch(r"[a-f0-9]{6,20}", same_id):
        raise HTTPException(400, "invalid same-song id")
    which = which.lower()
    if which not in ("a", "b"):
        raise HTTPException(400, "which 仅支持 a / b")
    workdir = SAME_SONG_DIR / same_id
    if not workdir.exists():
        raise HTTPException(404, "任务文件不存在或已过期清理")
    state = SAME_STATE.get(same_id) or {}
    result = state.get("result") or _load_same_from_disk(same_id) or {}
    entry = (result.get("files") or {}).get(which) or {}
    src = Path(state[f"source_{which}"]) if state.get(f"source_{which}") else _same_find_source(workdir, which)
    if entry.get("browser_video") and src is not None and src.exists():
        ext = src.suffix.lower()
        media = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}.get(ext, "video/mp4")
        return FileResponse(str(src), media_type=media, headers={"Cache-Control": "private, max-age=1800"})
    pb = workdir / which / "playback.mp3"
    if not (pb.exists() and pb.stat().st_size > 1000):
        if src is None or not src.exists():
            raise HTTPException(404, "源文件不存在或已过期清理")
        pb = _ensure_same_playback(workdir / which, src, SAME_TRIM_SECONDS)
    if pb.exists() and pb.stat().st_size > 1000:
        media = "audio/mpeg" if pb.suffix.lower() == ".mp3" else "application/octet-stream"
        return FileResponse(str(pb), media_type=media, headers={"Cache-Control": "private, max-age=1800"})
    raise HTTPException(404, "试听音频尚未生成")


@app.get("/api/same-song/{same_id}/audio/{which}")
def same_song_audio(same_id: str, which: str):
    """返回试听 mp3（默认最多前 6 分钟；即使源文件是视频）。"""
    if not re.fullmatch(r"[a-f0-9]{6,20}", same_id):
        raise HTTPException(400, "invalid same-song id")
    which = which.lower()
    if which not in ("a", "b"):
        raise HTTPException(400, "which 仅支持 a / b")
    workdir = SAME_SONG_DIR / same_id / which
    pb = workdir / "playback.mp3"
    if not (pb.exists() and pb.stat().st_size > 1000):
        src = _same_find_source(workdir, which)
        if src is None:
            raise HTTPException(404, "源文件不存在或已过期清理")
        pb = _ensure_same_playback(workdir, src, SAME_TRIM_SECONDS)
    if pb.exists() and pb.stat().st_size > 1000:
        return FileResponse(str(pb), media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=1800"})
    raise HTTPException(404, "试听音频尚未生成")


@app.get("/api/same-song/{same_id}/compare/{track}")
def same_song_compare_track(same_id: str, track: str):
    """同曲拼合试听/人声伴奏分轨/反相差异音频（v1.22）。"""
    if not re.fullmatch(r"[a-f0-9]{6,20}", same_id):
        raise HTTPException(400, "invalid same-song id")
    track = (track or "").lower()
    if track not in SAME_MIX_TRACK_ORDER:
        raise HTTPException(400, "不支持的同曲分轨名称")
    p = SAME_SONG_DIR / same_id / "compare" / f"{track}.mp3"
    if not (p.exists() and p.stat().st_size > 1000):
        raise HTTPException(404, "该拼合/分轨音频不存在或人声分离不可用")
    return FileResponse(str(p), media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=1800"})


@app.get("/api/jobs/{job_id}/spectrogram.png")
def job_spectrogram(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    p = JOBS_DIR / job_id / "spectrogram.png"
    if not p.exists():
        raise HTTPException(404, "频谱图不存在")
    return FileResponse(str(p), media_type="image/png")


@app.get("/api/jobs/{job_id}/visual_contact.png")
def job_visual_contact(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    p = JOBS_DIR / job_id / "visual_contact.png"
    if not p.exists():
        raise HTTPException(404, "画面联系表不存在")
    return FileResponse(str(p), media_type="image/png")


@app.get("/api/jobs/{job_id}/av_sync.png")
def job_av_sync(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    p = JOBS_DIR / job_id / "av_sync.png"
    if not p.exists():
        raise HTTPException(404, "声画一致性图不存在")
    return FileResponse(str(p), media_type="image/png")


@app.get("/api/jobs/{job_id}/report.html")
def job_report_html(job_id: str):
    """服务端渲染的独立取证报告（用于打印/保存 PDF 或离线归档）。"""
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    state = JOB_STATE.get(job_id)
    r = state.get("result") if state else None
    r = r or _load_result_from_disk(job_id)
    if not r:
        raise HTTPException(404, "结果不存在")
    html = _render_report_html(r, job_id)
    return HTMLResponse(html, headers={"Content-Disposition": f'inline; filename="voicetrace-report-{job_id}.html"'})


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str):
    if PUBLIC_MODE:
        raise HTTPException(403, "公开体验版不支持手动删除，任务到期会自动清理")
    if not re.fullmatch(r"[a-f0-9]{6,20}", job_id):
        raise HTTPException(400, "invalid job id")
    # 级联清理该父任务的分段独立复检子任务，避免遗留占用磁盘
    try:
        _r0 = _load_job_result_any(job_id) or {}
        for _v in ((_r0.get("segment_review") or {}).get("versions") or []):
            _cid = str((_v or {}).get("job_id") or "") if isinstance(_v, dict) else ""
            if _cid and re.fullmatch(r"[a-f0-9]{6,20}", _cid) and _cid != job_id:
                shutil.rmtree(JOBS_DIR / _cid, ignore_errors=True)
                JOB_STATE.pop(_cid, None)
                JOB_EVENTS.pop(_cid, None)
    except Exception:
        pass
    p = JOBS_DIR / job_id
    if p.exists():
        shutil.rmtree(p, ignore_errors=True)
    JOB_STATE.pop(job_id, None)
    JOB_EVENTS.pop(job_id, None)
    return {"ok": True}


# --------------------------------------------------------------------------- #
# WebSocket：文件任务实时进度
# --------------------------------------------------------------------------- #
@app.websocket("/ws/jobs/{job_id}")
async def ws_job(ws: WebSocket, job_id: str):
    if not _ws_authed(ws):
        await ws.close(code=4401)
        return
    await ws.accept()
    WS_CONNS.setdefault(job_id, set()).add(ws)
    try:
        snapshot = list(JOB_EVENTS.get(job_id, []))
        state = JOB_STATE.get(job_id)
        status = state.get("status") if state else ("done" if (JOBS_DIR / job_id / "result.json").exists() else "unknown")
        await ws.send_json({"type": "snapshot", "status": status, "events": snapshot})
        if state and state.get("result"):
            await ws.send_json({"type": "result", "result": state["result"]})
        elif status == "unknown":
            r = _load_result_from_disk(job_id)
            if r:
                await ws.send_json({"type": "result", "result": r})
        while True:
            msg = await ws.receive_text()
            if msg == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        log.debug("ws_job closed: %s", e)
    finally:
        WS_CONNS.get(job_id, set()).discard(ws)


# --------------------------------------------------------------------------- #
# WebSocket：麦克风实时检测
# --------------------------------------------------------------------------- #
def _score_live_window(window: np.ndarray) -> dict[str, Any]:
    """对单个 4.04 s 窗口做双旗舰模型推理，返回实时融合结果（供麦克风使用）。"""
    starts = [0]
    outs, errors = _run_speech_models(manager, window, starts, lambda e: None, 0, 100, enable_sofia=False, content_type="speech")
    weights = {"aasist4": 0.72, "spectra": 0.28}
    active = [k for k in weights if k in outs]
    wsum = sum(weights[k] for k in active) or 1.0
    L = 0.0
    for k in active:
        p = min(max(float(outs[k]["window_p"][0]), 1e-4), 1 - 1e-4)
        L += (weights[k] / wsum) * float(np.log(p / (1 - p)))
    p_ai = sigmoid(L)
    return {
        "p_ai": round(p_ai * 100, 2),
        "models": {k: round(float(outs[k]["window_p"][0]) * 100, 2) for k in active},
        "errors": errors,
    }


def _evaluate_live_window_full(
    window: np.ndarray,
    context: np.ndarray | None = None,
    sep_device: str | None = None,
    use_separation: bool = False,
) -> dict[str, Any]:
    """完整版实时复核一窗：可选 GPU 短窗人声分离 + 双旗舰 + 声型识别。"""
    prep = prepare_live_window(window, context, device=sep_device, use_separation=bool(use_separation))
    model_input = np.asarray(prep["audio"], dtype=np.float32).reshape(-1)
    res = _score_live_window(model_input)
    try:
        kind = classify_singing_speech(model_input, SR)
    except Exception as exc:  # noqa: BLE001
        log.debug("live kind classify failed: %s", exc)
        kind = {"active": False, "kind": "unknown", "label": "待识别", "short_label": "待识别",
                "confidence": 0.0, "score": 50.0, "features": {}}
    res["p_window"] = float(res["p_ai"])
    res["kind"] = kind
    res["separated"] = bool(prep["separated"])
    res["separation_ms"] = float(prep.get("separation_ms") or 0.0)
    res["vocal_share"] = prep.get("vocal_share")
    res["separation_reason"] = str(prep.get("reason") or "")
    return res


LIVE_MODEL_HOP_SECONDS = 0.75  # 双旗舰模型复核步长（4.04 秒滑窗，约 0.75 秒推进一窗；后台异步，不阻塞音频接收）


@app.get("/api/audio/apps")
def api_audio_apps():
    return JSONResponse(_list_audio_apps())


@app.websocket("/ws/app-audio")
async def ws_app_audio(ws: WebSocket, pid: int = 0):
    """按应用监听声音：浏览器连接后接收 16 kHz 单声道 Float32 PCM 块，再送入 /ws/mic 分析。"""
    if not _ws_authed(ws):
        await ws.close(code=4401)
        return
    await ws.accept()
    await _serve_app_audio_ws(ws, int(pid or 0))


@app.websocket("/ws/mic")
async def ws_mic(ws: WebSocket):
    if not _ws_authed(ws):
        await ws.close(code=4401)
        return
    await ws.accept()
    try:
        _mic_mode = load_compute_settings().get("mode")
    except Exception:  # noqa: BLE001
        _mic_mode = "local"
    if _mic_mode == "remote":
        await ws.send_json({"type": "error", "message": "当前为远程算力模式：实时麦克风仍需本机算力，请上传文件检测，或在「算力设置」切回本机算力。"})
        await ws.close(code=4009)
        return
    MIC_CONNS.add(ws)
    send_lock = asyncio.Lock()

    async def send_safe(payload: dict[str, Any]) -> None:
        try:
            async with send_lock:
                await ws.send_json(payload)
        except Exception as exc:  # noqa: BLE001
            log.debug("ws_mic send skipped: %s", exc)

    rolling = np.zeros(0, dtype=np.float32)
    chunks: list[np.ndarray] = []
    total_samples = 0
    fast_scored = 0
    samples_since_fast = 0
    fast_ema: float | None = None
    model_scored = 0
    samples_since_model = 0
    model_busy = False
    model_tasks: set[asyncio.Task[Any]] = set()
    window_events: list[dict[str, Any]] = []
    kind_updates = 0
    samples_since_kind = 0
    recent_kind: dict[str, Any] = {
        "active": False, "kind": "unknown", "label": "待识别", "short_label": "待识别",
        "confidence": 0.0, "score": 50.0,
    }
    stabilizer = LiveScoreStabilizer(burst_guard=True)
    trace_session = uuid.uuid4().hex[:8]
    context_ring = np.zeros(0, dtype=np.float32)
    _dev_raw = str(getattr(manager, "device", "cpu") or "cpu")
    _live_dev = "cuda" if _dev_raw.startswith("cuda") else ("mps" if _dev_raw.startswith("mps") else "cpu")
    _sep_ready = live_separation_ready(_live_dev)
    live_sep_enabled = bool(_sep_ready.get("available"))
    live_sep_device = str(_sep_ready.get("device") or _live_dev)
    warm_task: asyncio.Task[Any] | None = None
    separation_warned = False

    def _kind_public(k: dict[str, Any]) -> dict[str, Any]:
        return {
            "active": bool(k.get("active")),
            "kind": k.get("kind") or "unknown",
            "label": k.get("label") or "待识别",
            "confidence": round(float(k.get("confidence") or 0.0), 1),
            "score": round(float(k.get("score") or 50.0), 1),
        }

    async def run_model_window(
        window: np.ndarray,
        start_t: float,
        end_t: float,
        idx: int,
        fast_pct: float | None,
        fast_active: bool,
        context: np.ndarray | None = None,
        partial: bool = False,
    ) -> None:
        nonlocal model_busy, live_sep_enabled, warm_task, separation_warned
        t0 = time.time()
        try:
            try:
                raw_kind = await asyncio.to_thread(classify_singing_speech, window, SR)
            except Exception as exc:  # noqa: BLE001
                log.debug("live kind precheck failed: %s", exc)
                raw_kind = {"active": False, "kind": "unknown", "label": "待识别", "short_label": "待识别",
                            "confidence": 0.0, "score": 50.0, "features": {}}
            active, inactive_reason = assess_vocal_activity(window, raw_kind)
            if not active:
                stab = stabilizer.update(None, active=False)
                ev = {
                    "index": idx, "start": round(max(0.0, start_t), 2), "end": round(end_t, 2),
                    "p_ai": round(float(stab["p_ai"]), 2), "p_window": None,
                    "active": False, "hold": bool(stab["hold"]), "alarm": bool(stab["alarm"]),
                    "score_windows": int(stab["score_windows"]),
                    "models": {}, "latency_ms": round((time.time() - t0) * 1000),
                    "fast_pct": round(float(fast_pct), 1) if fast_pct is not None else None,
                    "fast_active": bool(fast_active), "source": "flagship",
                    "kind": _kind_public(raw_kind), "inactive_reason": inactive_reason,
                    "separated": False, "separation_ms": 0.0, "vocal_share": None,
                }
                append_live_trace(trace_session, ev)
                window_events.append(ev)
                await send_safe({"type": "mic_window", **ev})
                return
            warm_ready = True
            if live_sep_enabled and warm_task is not None:
                try:
                    # 预加载只等很短时间：模型冷加载慢时先用原始混音出首窗结果，避免首个数值拖到十几秒；
                    # 预加载继续在后台进行，后续窗口就绪后自动切回人声分离。
                    wr = await asyncio.wait_for(asyncio.shield(warm_task), timeout=0.8)
                except asyncio.TimeoutError:
                    warm_ready = False
                    wr = {}
                except Exception as exc:  # noqa: BLE001
                    wr = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
                if warm_ready:
                    warm_task = None
                    if not wr.get("available"):
                        live_sep_enabled = False
                        if not separation_warned:
                            separation_warned = True
                            await send_safe({"type": "mic_error", "fatal": False, "message": f"实时人声分离不可用，已回退原始混音复核：{wr.get('reason') or '未知原因'}"})
            use_sep = bool(live_sep_enabled and warm_ready and not partial)
            res = await asyncio.to_thread(_evaluate_live_window_full, window, context, live_sep_device, use_sep)
            if use_sep and not res.get("separated"):
                live_sep_enabled = False
                if not separation_warned:
                    separation_warned = True
                    await send_safe({"type": "mic_error", "fatal": False, "message": f"实时人声分离失败，已回退原始混音复核：{res.get('separation_reason') or '未知原因'}"})
            kind = res.get("kind") or raw_kind
            if not kind.get("active"):
                stab = stabilizer.update(None, active=False)
                ev = {
                    "index": idx, "start": round(max(0.0, start_t), 2), "end": round(end_t, 2),
                    "p_ai": round(float(stab["p_ai"]), 2), "p_window": None,
                    "active": False, "hold": bool(stab["hold"]), "alarm": bool(stab["alarm"]),
                    "score_windows": int(stab["score_windows"]),
                    "models": res.get("models", {}), "latency_ms": round((time.time() - t0) * 1000),
                    "fast_pct": round(float(fast_pct), 1) if fast_pct is not None else None,
                    "fast_active": bool(fast_active), "source": "flagship",
                    "kind": _kind_public(kind), "inactive_reason": str(kind.get("label") or "未检测到有效人声"),
                    "separated": bool(res.get("separated")),
                    "separation_ms": round(float(res.get("separation_ms") or 0.0), 1),
                    "vocal_share": res.get("vocal_share"),
                }
                recent_kind.update(_kind_public(kind))
                append_live_trace(trace_session, ev)
                window_events.append(ev)
                await send_safe({"type": "mic_window", **ev})
                return
            p_window = float(res.get("p_window", res["p_ai"]))
            stab = stabilizer.update(p_window, active=True, kind_name=str(kind.get("kind") or ""))
            p_ai = float(stab["p_ai"])
            ev = {
                "index": idx, "start": round(max(0.0, start_t), 2), "end": round(end_t, 2),
                "p_ai": round(p_ai, 2), "p_window": round(p_window, 2),
                "active": True, "hold": False, "alarm": bool(stab["alarm"]),
                "pending": bool(stab.get("pending")),
                "score_windows": int(stab["score_windows"]),
                "models": res["models"],
                "latency_ms": round((time.time() - t0) * 1000),
                "fast_pct": round(float(fast_pct), 1) if fast_pct is not None else None,
                "fast_active": bool(fast_active),
                "source": "flagship",
                "separated": bool(res.get("separated")),
                "separation_ms": round(float(res.get("separation_ms") or 0.0), 1),
                "vocal_share": res.get("vocal_share"),
                "inactive_reason": "",
                "kind": _kind_public(kind),
            }
            recent_kind.update(_kind_public(kind))
            append_live_trace(trace_session, ev)
            window_events.append(ev)
            await send_safe({"type": "mic_window", **ev})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("mic flagship window failed: %s", exc)
            await send_safe({"type": "mic_error", "fatal": False, "message": f"旗舰模型复核暂时失败，将在下一窗口自动重试：{exc}"})
        finally:
            model_busy = False

    async def cancel_model_tasks() -> None:
        nonlocal model_busy
        for task in list(model_tasks):
            task.cancel()
        if model_tasks:
            await asyncio.gather(*list(model_tasks), return_exceptions=True)
            model_tasks.clear()
        model_busy = False

    try:
        if live_sep_enabled:
            warm_task = asyncio.create_task(asyncio.to_thread(warm_live_separator, live_sep_device))
        await send_safe({
            "type": "mic_ready", "sample_rate": SR,
            "window_seconds": WIN_SAMPLES / SR, "hop_seconds": LIVE_MODEL_HOP_SECONDS,
            "mode": "speedometer",
            "fast_window_ms": int(LIVE_WINDOW_SAMPLES / LIVE_SR * 1000),
            "fast_hop_ms": int(LIVE_HOP_SAMPLES / LIVE_SR * 1000),
            "fast_first_ms": int(LIVE_FIRST_SCORE_SAMPLES / LIVE_SR * 1000),
            "model_hop_seconds": LIVE_MODEL_HOP_SECONDS,
            "live_separation": bool(live_sep_enabled),
            "live_separation_device": live_sep_device if live_sep_enabled else "",
            "separation_context_seconds": LIVE_SEPARATION_CONTEXT_SECONDS,
            "stabilize_windows": LIVE_STABLE_WINDOW_COUNT,
            "alarm_on_pct": LIVE_ALARM_ON_PCT,
            "alarm_off_pct": LIVE_ALARM_OFF_PCT,
            "alarm_recent_windows": LIVE_ALARM_RECENT_WINDOWS,
            "singing_confirm_windows": LIVE_SINGING_CONFIRM_WINDOWS,
        })
        append_live_trace(trace_session, {
            "type": "ready", "source": "full", "device": _live_dev,
            "live_separation": bool(live_sep_enabled), "live_separation_device": live_sep_device,
            "hop_seconds": LIVE_MODEL_HOP_SECONDS,
            "alarm_on_pct": LIVE_ALARM_ON_PCT, "alarm_off_pct": LIVE_ALARM_OFF_PCT,
            "singing_confirm_windows": LIVE_SINGING_CONFIRM_WINDOWS,
        })
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                raw = msg["bytes"]
                if len(raw) < 4:
                    continue
                raw = raw[: len(raw) // 4 * 4]
                x = np.frombuffer(raw, dtype="<f4").astype(np.float32)
                if not np.isfinite(x).all():
                    x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
                x = np.clip(x, -2.0, 2.0)
                chunks.append(x.copy())
                total_samples += len(x)
                rolling = np.concatenate([rolling, x]) if len(rolling) else x.copy()
                context_ring = np.concatenate([context_ring, x]) if len(context_ring) else x.copy()
                if len(context_ring) > LIVE_SEPARATION_CONTEXT_SAMPLES:
                    context_ring = context_ring[-LIVE_SEPARATION_CONTEXT_SAMPLES:].copy()
                samples_since_fast += len(x)
                samples_since_model += len(x)
                samples_since_kind += len(x)

                # ---- 1) 速度优先：0.5 s 起每 0.25 s 一次轻量声学可疑度 ----
                if total_samples >= LIVE_FIRST_SCORE_SAMPLES and (fast_scored == 0 or samples_since_fast >= LIVE_HOP_SAMPLES):
                    t_fast = time.perf_counter()
                    fw = rolling[-min(len(rolling), LIVE_WINDOW_SAMPLES):].copy()
                    fres = analyze_live_window(fw, LIVE_SR)
                    fast_latency = (time.perf_counter() - t_fast) * 1000.0
                    if fres["active"]:
                        raw_idx = float(fres["index"])
                        alpha = 0.68 if (fast_ema is None or raw_idx >= fast_ema) else 0.25
                        fast_ema = raw_idx if fast_ema is None else fast_ema + alpha * (raw_idx - fast_ema)
                        fast_pct = round(float(fast_ema), 1)
                    else:
                        fast_ema = 0.0
                        fast_pct = 0.0
                    lvl_key, lvl_label = live_level(float(fast_pct))
                    await send_safe({
                        "type": "mic_fast",
                        "seq": fast_scored,
                        "t": round(total_samples / SR, 2),
                        "pct": fast_pct,
                        "raw_pct": round(float(fres["index"]), 1),
                        "active": bool(fres["active"]),
                        "voiced": bool(fres.get("voiced", False)),
                        "level": lvl_key,
                        "label": lvl_label,
                        "rms_db": fres.get("rms_db"),
                        "components": fres.get("components", {}),
                        "features": fres.get("features", {}),
                        "latency_ms": round(fast_latency, 1),
                        "source": "acoustic_fast",
                    })
                    fast_scored += 1
                    samples_since_fast = 0

                # ---- 1.5) 自动识别当前更像唱歌还是说话（悬浮窗模式与轻量版共用标签口径） ----
                if total_samples >= int(1.5 * SR) and (kind_updates == 0 or samples_since_kind >= int(1.5 * SR)):
                    try:
                        seg_kind = rolling[-min(len(rolling), WIN_SAMPLES):].copy()
                        kres = await asyncio.to_thread(classify_singing_speech, seg_kind, SR)
                    except Exception as exc:  # noqa: BLE001
                        log.debug("mic kind update failed: %s", exc)
                        kres = {"active": False, "kind": "unknown", "label": "待识别", "confidence": 0.0, "score": 50.0}
                    recent_kind.update(_kind_public(kres))
                    await send_safe({"type": "mic_kind", "t": round(total_samples / SR, 2), **_kind_public(kres)})
                    kind_updates += 1
                    samples_since_kind = 0

                # ---- 2) 4 秒窗口就绪后：后台异步双旗舰复核，绝不阻塞接收/码表 ----
                if len(rolling) >= WIN_SAMPLES and (model_scored == 0 or samples_since_model >= int(LIVE_MODEL_HOP_SECONDS * SR)) and not model_busy:
                    if model_scored == 0 and len(rolling) > WIN_SAMPLES:
                        window = rolling[:WIN_SAMPLES].copy()
                        start_t = 0.0
                        sched_ctx = context_ring[:WIN_SAMPLES].copy() if len(context_ring) >= WIN_SAMPLES else context_ring.copy()
                    else:
                        window = rolling[-WIN_SAMPLES:].copy()
                        start_t = (total_samples - WIN_SAMPLES) / SR
                        sched_ctx = context_ring.copy()
                    idx_now = model_scored
                    model_scored += 1
                    samples_since_model = 0
                    model_busy = True
                    task = asyncio.create_task(run_model_window(
                        window, start_t, start_t + WIN_SAMPLES / SR, idx_now,
                        fast_ema if fast_ema is not None else 0.0, bool(fast_ema is not None and fast_ema > 0.0),
                        sched_ctx, False,
                    ))
                    model_tasks.add(task)
                    task.add_done_callback(model_tasks.discard)
                    rolling = rolling[-WIN_SAMPLES:].copy()

                if total_samples > 15 * 60 * SR:
                    await send_safe({"type": "mic_error", "message": "单次实时检测最长 15 分钟，请停止并开始新会话"})
            elif msg.get("text"):
                try:
                    cmd = json.loads(msg["text"])
                except Exception:
                    cmd = {"type": msg["text"]}
                typ = cmd.get("type")
                if typ == "ping":
                    await send_safe({"type": "pong"})
                elif typ == "reset":
                    await cancel_model_tasks()
                    rolling = np.zeros(0, dtype=np.float32)
                    context_ring = np.zeros(0, dtype=np.float32)
                    stabilizer.reset()
                    chunks = []
                    total_samples = 0
                    fast_scored = 0
                    samples_since_fast = 0
                    fast_ema = None
                    model_scored = 0
                    samples_since_model = 0
                    window_events = []
                    kind_updates = 0
                    samples_since_kind = 0
                    recent_kind.update({"active": False, "kind": "unknown", "label": "待识别", "confidence": 0.0, "score": 50.0})
                    await send_safe({"type": "mic_reset"})
                elif typ == "stop":
                    await cancel_model_tasks()
                    if not chunks:
                        await send_safe({"type": "mic_error", "message": "还没有收到麦克风音频"})
                        continue
                    full = np.concatenate(chunks)
                    chunks = [full]
                    if len(full) < int(4.05 * SR):
                        await send_safe({"type": "mic_error", "message": "录音不足 4.1 秒，暂无法生成完整取证报告（快速可疑度已实时显示）；请继续录制至少 4.1 秒后再停止。"})
                        continue
                    await send_safe({"type": "mic_finalizing", "message": "采集结束。正在对整段录音做滑窗复算与完整取证；本次本地录音仍可保存或剪辑另存为…", "duration": round(len(full) / SR, 2)})
                    job_id = uuid.uuid4().hex[:12]
                    workdir = JOBS_DIR / job_id
                    try:
                        result = await asyncio.to_thread(
                            finalize_quick_from_array, full, manager, job_id, "麦克风实时录音.wav", "speech", lambda e: None, workdir
                        )
                        write_wav(workdir / "source.wav", full, SR)
                        _ensure_playback(workdir, workdir / "source.wav")
                        JOB_STATE[job_id] = {"id": job_id, "status": "done", "filename": "麦克风实时录音.wav", "file_size": len(full) * 4, "mode": "speech", "created_at": time.time(), "result": result}
                        JOB_EVENTS[job_id] = []
                        await send_safe({"type": "mic_result", "job_id": job_id, "result": result, "window_events": window_events})
                    except Exception as e:  # noqa: BLE001
                        log.exception("mic finalize failed")
                        await send_safe({"type": "mic_error", "message": f"生成报告失败：{e}"})
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        log.warning("ws_mic error: %s", e)
    finally:
        await cancel_model_tasks()
        MIC_CONNS.discard(ws)


# --------------------------------------------------------------------------- #
# 独立报告 HTML
# --------------------------------------------------------------------------- #
def _esc(s: Any) -> str:
    import html
    return html.escape(str(s if s is not None else ""))


def _render_report_html(r: dict[str, Any], job_id: str) -> str:
    v = r.get("verdict", {})
    sc = r.get("score", {})
    ex = r.get("explanations", {})
    models = r.get("models", [])
    dims = r.get("dimensions", [])
    info = r.get("audio", {}).get("info", {})
    p = sc.get("p_ai")
    tone = v.get("tone", "neutral")
    color = {"ai": "#ff5c5c", "ai_soft": "#ff9f43", "real": "#22d3a6", "real_soft": "#4fd1c5", "neutral": "#e8b84b"}.get(tone, "#e8b84b")
    spec_url = f"/api/jobs/{job_id}/spectrogram.png" if r.get("spectrogram_ok") else ""
    rows_models = "".join(
        f"<tr><td><b>{_esc(m['name'])}</b><br><span class='muted'>{_esc(m.get('role_label',''))}</span></td>"
        f"<td class='mono'>{_esc(m.get('p_fake_pct'))}%</td><td class='mono'>{_esc(m.get('score_mean'))}</td>"
        f"<td class='mono'>{_esc(m.get('threshold')) if m.get('threshold') is not None else 'softmax'}</td>"
        f"<td>{'AI' if m.get('p_fake_pct',0)>=50 else '真实'}</td><td class='mono'>{_esc(m.get('seconds'))} s</td></tr>"
        for m in models
    )
    # ---- 歌曲双视角交叉取证 ----
    dv = r.get("dual_view") or {}
    dual_view_html = ""
    if dv.get("applicable"):
        dv_views = dv.get("views") or {}
        dv_rows = ""
        for vkey in ("vocals", "mix"):
            vw = dv_views.get(vkey) or {}
            mdet = " · ".join(
                f"{_esc((MODEL_CARDS.get(k) or {}).get('name', k))} {_esc(m.get('p_fake_pct'))}%"
                f"（{_esc(m.get('windows_above_half'))}/{_esc(m.get('n_windows'))} 窗 ≥50%）"
                for k, m in (vw.get("models") or {}).items()
            )
            dv_rows += (
                f"<tr><td><b>{_esc(vw.get('label') or vkey)}</b></td>"
                f"<td class='mono'>{_esc(vw.get('fused_p_ai_pct'))}%</td><td>{mdet}</td></tr>"
            )
        dv_mode = dv.get("mode") or ("envelope" if dv.get("gate_passed") else "legacy")
        if dv_mode == "envelope":
            dv_state = "已启用逐模型 logit 包络合并（证据上界估计）"
        elif dv_mode == "single-view-consensus":
            dv_state = "未过门槛，但人声轨 AASIST4/Spectra 双骨干一致，保留人声轨单视角判定"
        elif dv_mode == "conflict-consensus":
            dv_state = "未过门槛，双视角冲突：按原始混音 65% / 分离人声 35% 保守折中，不做单视角定罪"
        else:
            dv_state = "未同时达到门槛，本次仍以分离人声轨主判"
        dual_view_html = (
            "<div class='card' style='border-left:4px solid #4f9cff'>"
            "<b>歌曲双视角交叉取证（原始混音 vs 分离人声）</b>"
            f"<p>{_esc(dv.get('note'))}</p>"
            f"<table><tr><th>视角</th><th>视角融合 P(AI)</th><th>逐模型 P(AI)</th></tr>{dv_rows}</table>"
            f"<p class='muted'>门槛：两个视角自身融合均 ≥{_esc(dv.get('gate_threshold_pct'))}% 才启用包络合并；当前状态：{dv_state}。"
            f"当前权重：{_esc(json.dumps(dv.get('weights') or {}, ensure_ascii=False))}。"
            "包络合并只放大「两个视角互相印证」的 AI 证据；双视角冲突时按混音 0.65 / 人声 0.35 保守折中，避免把 Demucs 分离伪影当成 AI 证据。</p></div>"
        )
    rows_dims = "".join(
        f"<tr><td><b>{_esc(d['name'])}</b></td><td>{_esc(d.get('headline',''))}<br><span class='muted'>{_esc(d.get('summary',''))}</span>"
        + (f"<div class='metrics'>{''.join(f'<span><i>{_esc(x['label'])}</i> {_esc(x['value'])}</span>' for x in d.get('metrics', [])[:7])}</div>" if d.get('metrics') else "")
        + f"</td><td class='mono'>{_esc(d.get('ai_score') if d.get('ai_score') is not None else '—')}</td></tr>"
        for d in dims
    )
    def _clip_ref_html(x: dict[str, Any]) -> str:
        c = x.get("clip") if isinstance(x, dict) else None
        if not isinstance(c, dict):
            return ""
        parts = []
        dl = c.get("download_url") or c.get("audio_url") or ""
        if dl:
            parts.append(f"<a href='{_esc(dl)}&amp;download=1'>下载{'视频' if c.get('is_video') else '音频'}切片</a>")
        if c.get("is_video"):
            if c.get("audio_url"):
                parts.append(f"<a href='{_esc(c.get('audio_url'))}' target='_blank' rel='noopener'>听音频切片</a>")
            if c.get("poster_url"):
                parts.append(f"<a href='{_esc(c.get('poster_url'))}' target='_blank' rel='noopener'>关键帧</a>")
        gid = str(c.get("group") or "")
        gsize = int(c.get("group_size") or 1)
        prefix = f"切片 {_esc(gid)} · " if gid else ""
        share = f" · <b>同切片共 {gsize} 条疑点/反证</b>" if gsize > 1 else ""
        return (
            f"<div class='clip-ref'>{prefix}证据切片 {_esc(c.get('label', ''))}（{_esc(c.get('duration', '—'))} s{share}）："
            + " · ".join(parts) + "</div>"
        )

    reasons_ai = "".join(
        f"<li><b>{_esc(x['title'])}</b><br>{_esc(x['detail'])}{_clip_ref_html(x)}</li>" for x in ex.get("for_ai", [])
    )
    _real_core, _real_prone = split_tactical_observations(ex.get("for_real", []))
    reasons_real = "".join(
        f"<li><b>{_esc(x['title'])}</b><br>{_esc(x['detail'])}{_clip_ref_html(x)}</li>" for x in _real_core
    )
    reasons_observations = ""
    if _real_prone:
        _obs_items = "".join(
            f"<li><b>{_esc(x['title'])}</b>（观察，不计作真唱证据）<br>{_esc(x['detail'])}{_clip_ref_html(x)}</li>"
            for x in _real_prone
        )
        reasons_observations = (
            "<div class='card' style='border-left:4px solid #8fa4b8'>"
            "<b>易被 AI 战术模仿的局部破绽（观察，不计作真唱证据）</b>"
            f"<p class='muted' style='margin:6px 0 0'>{_esc(TACTICAL_FLAW_BOUNDARY['proof_note'])}。</p>"
            f"<ul>{_obs_items}</ul></div>"
        )
    # v1.19 同切片证据索引：同一时间窗的多条疑点/反证聚合展示（不再按组播放；结果页为悬浮窗独立播放+旁注）
    _ec = r.get("evidence_clips") or {}
    _shared_groups = [g for g in (_ec.get("groups") or []) if int(g.get("evidence_count") or 1) > 1]
    if _shared_groups:
        _grows = ""
        for g in _shared_groups:
            _members = "；".join(
                f"{_esc(m.get('scope'))}·{_esc(m.get('side_label') or m.get('side'))}：{_esc(m.get('title'))}"
                for m in (g.get("members") or [])
            )
            _links = []
            if g.get("video_url"):
                _links.append(f"<a href='{_esc(g['video_url'])}' target='_blank' rel='noopener'>播放视频切片</a>")
                _links.append(f"<a href='{_esc(g['video_url'])}&amp;download=1'>下载视频切片</a>")
            if g.get("audio_url"):
                _links.append(f"<a href='{_esc(g['audio_url'])}' target='_blank' rel='noopener'>{'听音频切片' if g.get('is_video') else '播放音频切片'}</a>")
                _links.append(f"<a href='{_esc(g['audio_url'])}&amp;download=1'>下载音频切片</a>")
            if g.get("poster_url"):
                _links.append(f"<a href='{_esc(g['poster_url'])}' target='_blank' rel='noopener'>关键帧</a>")
            _fb = int(g.get("fallback_count") or 0)
            _fb_note = f"<br><span class='muted'>其中 {_fb} 条无独立时间范围，统一回放时间轴高疑窗</span>" if _fb else ""
            _grows += (
                f"<tr><td><b>{_esc(g.get('id'))}</b></td><td class='mono'>{_esc(g.get('label'))}<br>{_esc(g.get('duration'))} s{_fb_note}</td>"
                f"<td><b>{_esc(g.get('evidence_count'))} 条同切片</b><br><span class='muted'>{_members}</span></td>"
                f"<td>{' · '.join(_links)}</td></tr>"
            )
        _merged = int(_ec.get("merged_duplicates") or 0)
        clip_groups_html = (
            "<h2>同切片证据索引（同一时间窗的疑点/反证注释）</h2>"
            f"<p class='muted'>共 {_ec.get('count', 0)} 条证据绑定切片，按同一时间窗归并为 {_ec.get('group_count', 0)} 组"
            f"（起止各相差 ≤0.35 s 视为同一段），其中 {len(_shared_groups)} 组包含多条疑点/反证（合并 {_merged} 个重复切片）。"
            "分组仅用于复用切片与聚合注释，不再按组播放：结果页点击任意证据的播放按钮，会在屏幕右下角悬浮窗独立播放该切片，"
            "并在旁边同步列出同切片的全部疑点/反证，播放到对应时间范围时自动高亮。静态报告保留每条证据自己的播放/下载链接与下方索引，便于打印归档与逐条追溯。</p>"
            f"<table><tr><th style='width:56px'>索引</th><th style='width:150px'>切片区间</th><th>同切片的疑点与反证</th><th style='width:210px'>播放 / 下载</th></tr>{_grows}</table>"
        )
    else:
        clip_groups_html = ""
    limits = "".join(f"<li>{_esc(x)}</li>" for x in ex.get("limitations", []))
    timeline = r.get("timeline") or []
    rows_windows = "".join(
        f"<tr><td class='mono'>{i + 1:02d}</td><td class='mono'>{_esc(w.get('start'))}–{_esc(w.get('end'))} s</td>"
        f"<td class='mono'>{_esc(w.get('p_ai'))}%</td><td class='mono'>{_esc(w.get('fused_logit'))}</td>"
        + "".join(f"<td class='mono'>{_esc((w.get('models') or {}).get(m.get('key'), '—'))}%</td>" for m in models)
        + f"<td>{'高度可疑' if w.get('flag') == 'suspicious' else ('倾向真实' if w.get('flag') == 'low' else '混合')}</td></tr>"
        for i, w in enumerate(timeline)
    )
    model_heads = "".join(f"<th>{_esc(m.get('name'))}</th>" for m in models)
    conf = sc.get("confidence") or {}
    parts = conf.get("parts") or {}
    conf_line = ""
    if parts:
        pen_txt = "".join(f"；{p.get('label')}: {p.get('delta'):+.0f}" for p in parts.get("penalties", []))
        conf_line = (
            f"<div class='muted' style='margin-top:4px'>置信度拆解：基础 {_esc(parts.get('base_pts'))} + 一致度 {_esc(parts.get('agreement_pts'))}"
            f" + 判决边际 {_esc(parts.get('margin_pts'))} + 素材质量 {_esc(parts.get('quality_pts'))}{_esc(pen_txt)}"
            f" = {_esc(parts.get('unclipped'))} → 裁剪后 {_esc(parts.get('clipped'))}</div>"
        )
    unc = sc.get("uncertainty") or {}
    sens = sc.get("sensitivity") or []
    trace_line = ""
    if unc.get("n_windows") or sens:
        bits = []
        if unc.get("n_windows"):
            bits.append(
                f"窗口 logit 均值 {unc.get('mean_logit'):+.3f}，窗口间标准差 {unc.get('std_logit')}，描述性正态波动带 "
                f"{unc.get('band_low_pct')}%–{unc.get('band_high_pct')}%（重叠窗不独立，非严格置信区间）"
            )
        if sens:
            bits.append("留一模型敏感度：" + "；".join(f"去掉 {s.get('name')} 后 {s.get('p_ai_pct')}%" for s in sens))
        trace_line = "<div class='muted' style='margin-top:4px'>" + _esc("；".join(bits)) + "</div>"
    report_keys: list[str] = []
    for k in [m.get("key") for m in r.get("models", [])] + ["audioset", "wavlm_sv"] + (["sofia"] if r.get("content", {}).get("sofia_available") else []):
        if k and k in MODEL_CARDS and k not in report_keys and MODEL_CARDS[k].get("role") != "rejected":
            report_keys.append(k)
    model_notes = "".join(
        f"<p><b>{_esc(c.get('name'))}</b>（{_esc(c.get('release'))}，{_esc(c.get('params'))}）：{_esc(c.get('backbone'))}；{_esc(c.get('benchmark'))}；许可：{_esc(c.get('license'))}。</p>"
        for k in report_keys
        for c in [MODEL_CARDS[k]]
    )
    # ---- 修音检测章节 ----
    pitch = r.get("pitch") or {}
    pitch_html = ""
    if pitch.get("available") and pitch.get("score") is not None:
        pscore = float(pitch.get("score") or 0)
        pconf = pitch.get("confidence") or {}
        pex = pitch.get("explanation") or {}
        pcolor = "#ff6b6b" if pscore >= 70 else ("#22d3a6" if pscore < 30 else "#e8b84b")
        pcomps = "".join(
            "<div style='margin-bottom:8px'><div style='display:flex;justify-content:space-between;font-size:12.5px'>"
            f"<b>{_esc(c.get('name'))}</b><span class='mono'>{_esc(c.get('score'))} / {_esc(c.get('max'))}</span></div>"
            "<div class='bar'><i style='width:"
            f"{max(0.0, min(100.0, float(c.get('score') or 0) / max(1.0, float(c.get('max') or 100)) * 100)):.0f}%'></i></div>"
            f"<div class='muted'>{_esc(c.get('detail'))}</div></div>"
            for c in pitch.get("components", [])
        )
        pmetrics = "".join(
            f"<tr><td><b>{_esc(m.get('label'))}</b></td><td>{_esc(m.get('value'))}</td><td class='muted'>{_esc(m.get('hint'))}</td></tr>"
            for m in pitch.get("metrics_cards", [])
        )
        snaps = pitch.get("snap_events") or []
        psnap = "".join(
            f"<tr><td class='mono'>{i+1:02d}</td><td class='mono'>{_esc(e.get('time'))} s</td>"
            f"<td class='mono'>{_esc(e.get('from_midi'))} → {_esc(e.get('to_midi'))}</td>"
            f"<td class='mono'>{_esc(e.get('from_hz'))} → {_esc(e.get('to_hz'))} Hz</td>"
            f"<td class='mono'>{_esc(e.get('jump_cents'))} 音分</td><td class='mono'>{_esc(e.get('transition_ms'))} ms</td>"
            f"<td>{'落回半音附近' if e.get('near_semitone') else '偏离半音'}</td></tr>"
            for i, e in enumerate(snaps)
        )
        psnap_table = (
            "<table><tr><th>#</th><th>时间</th><th>MIDI 音高</th><th>频率</th><th>跃迁幅度</th><th>过渡时长</th><th>落点</th></tr>"
            f"{psnap}</table>" if psnap else "<p class='muted'>未检出满足条件的阶梯瞬跳事件。</p>"
        )
        p_for = "".join(f"<li><b>{_esc(x.get('title'))}</b><br>{_esc(x.get('detail'))}</li>" for x in pex.get("for_corrected", []))
        p_against = "".join(f"<li><b>{_esc(x.get('title'))}</b><br>{_esc(x.get('detail'))}</li>" for x in pex.get("against", []))
        hist = pitch.get("histogram") or {}
        hc, hv = hist.get("centers") or [], hist.get("counts_pct") or []
        hist_txt = "；".join(
            f"{float(hc[i]):+.1f} 音分 {float(hv[i]):.1f}%"
            for i in range(min(len(hc), len(hv))) if float(hv[i]) >= 2.0
        )[:400]
        pitch_html = (
            f"<h2>修音（音高校正）痕迹检测</h2>"
            f"<div class='card' style='border-left:4px solid {pcolor}'>"
            f"<div style='display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap'>"
            f"<div><span class='muted'>修音痕迹指数</span><div class='score-sm' style='color:{pcolor}'>{pscore:.1f} <span style='font-size:14px' class='muted'>/ 100</span></div></div>"
            f"<div><span class='tag'>结论：{_esc(pitch.get('label'))}</span><span class='tag'>置信度 {_esc(pconf.get('score'))} / 100（{_esc(pconf.get('label'))}）</span>"
            f"<span class='tag'>{'基于分离人声轨' if pitch.get('source') == 'vocals' else '基于混音音轨'}</span><span class='tag'>{_esc(pitch.get('tracker') or '')}</span></div></div>"
            f"<div class='bar' style='height:10px;margin:10px 0'><i style='width:{pscore:.0f}%;background:{pcolor}'></i></div>"
            f"<div style='font-weight:600;margin:6px 0 4px'>{_esc(pitch.get('headline'))}</div><div>{_esc(pitch.get('summary'))}</div></div>"
            f"<div class='grid2'><div class='card'><b>评分拆解（各自独立 0–满分）</b>{pcomps}</div>"
            f"<div class='card'><b>实测指标</b><table>{pmetrics}</table></div></div>"
            f"<div class='card'><b>阶梯瞬跳事件表（≤55 ms 完成 15%→85% 音高跃迁）</b>{psnap_table}</div>"
            f"<p class='muted'>半音残差分布（占比 ≥2% 的区间）：{_esc(hist_txt or '无分布数据')}</p>"
            f"<div class='ev'><div class='box'><b>支持「经过修音」的证据</b><ul>{p_for or '<li>无</li>'}</ul></div>"
            f"<div class='box'><b>支持「自然演唱 / 未硬修音」的反证</b><ul>{p_against or '<li>无</li>'}</ul></div></div>"
            f"<p class='muted'>修音检测基于 F0 轨迹（CREPE）的启发式信号取证，尚未在版权标注修音数据集评测；{'；'.join(pex.get('caveats', []))}</p>"
        )

    # ---- 人声生理约束筛查章节 ----
    ph = r.get("physiology") or {}

    def _aux_block_html(title: str, blk: dict, score_label: str) -> str:
        if not (blk.get("available") and blk.get("applicable")):
            return ""
        try:
            s = float(blk.get("score") or 0)
        except Exception:
            s = 0.0
        col = "#ff6b6b" if blk.get("verdict") == "suspicious" else ("#e8b84b" if blk.get("verdict") == "weak" else "#22d3a6")
        exp = blk.get("explanations") or {}
        comps = "".join(
            "<div style='margin-bottom:9px'><div style='display:flex;justify-content:space-between;font-size:12.5px'>"
            f"<b>{_esc(c.get('name'))}（权重 {float(c.get('weight') or 0) * 100:.0f}%）</b>"
            f"<span class='mono'>{float(c.get('score') or 0):.1f} / 100</span></div>"
            f"<div class='bar'><i style='width:{max(0.0, min(100.0, float(c.get('score') or 0))):.0f}%'></i></div>"
            f"<div style='font-weight:600;margin-top:3px'>{_esc(c.get('headline'))}</div>"
            f"<div class='muted'>{_esc(c.get('detail'))}</div></div>"
            for c in blk.get("components", [])
        )
        mets = "".join(
            f"<tr><td><b>{_esc(m.get('label'))}</b></td><td>{_esc(m.get('value'))}</td><td class='muted'>{_esc(m.get('hint'))}</td></tr>"
            for m in blk.get("metrics_cards", [])
        )
        for_ai = "".join(f"<li><b>{_esc(x.get('title'))}</b><br>{_esc(x.get('detail'))}</li>" for x in (exp.get("for_ai") or [])[:4])
        cav = "".join(f"<li>{_esc(x)}</li>" for x in (exp.get("caveats") or []))
        src = blk.get("source") or (blk.get("metrics") or {}).get("source") or ""
        src_tag = "基于分离人声轨" if src == "vocals" else ("基于原始混音" if src == "mix" else ("麦克风实时音频" if src == "mic" else "人脸关键点"))
        return (
            f"<h2>{_esc(title)}</h2>"
            f"<div class='card' style='border-left:4px solid {col}'>"
            f"<div style='display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap'>"
            f"<div><span class='muted'>{_esc(score_label)}</span><div class='score-sm' style='color:{col}'>{s:.1f} <span style='font-size:14px' class='muted'>/ 100</span></div></div>"
            f"<div><span class='tag'>结论：{_esc(blk.get('label'))}</span><span class='tag'>{_esc(src_tag)}</span><span class='tag'>不直接参与概率融合</span></div></div>"
            f"<div class='bar' style='height:10px;margin:10px 0'><i style='width:{s:.0f}%;background:{col}'></i></div>"
            f"<div style='font-weight:600;margin:6px 0 4px'>{_esc(blk.get('headline'))}</div><div>{_esc(blk.get('summary'))}</div></div>"
            f"<div class='grid2'><div class='card'><b>分量（0–100 异常倾向，50 为中性）</b>{comps}</div>"
            f"<div class='card'><b>实测指标</b><table>{mets}</table></div></div>"
            f"<div class='card'><b>达到阈值的线索</b><ul>{for_ai or '<li>未达到异常阈值（不能反推为真人/自然）。</li>'}</ul></div>"
            f"<div class='card'><b>局限与复核建议</b><ul>{cav or '<li>无额外限制。</li>'}</ul></div>"
        )

    articulation_html = _aux_block_html("发音/咬字动力学（音节节奏 / 元音空间与共振峰 / 辅音对比度）", r.get("articulation") or {}, "咬字动力学异常指数")
    environment_html = _aux_block_html("录音环境与现场痕迹（房间尾音 / 近讲爆破音 / 动态与底噪）", r.get("environment") or {}, "环境合成感指数")
    expression_html = _aux_block_html("表情微动态（眨眼规律性 / 上半脸参与度 / 上下半脸协同）", (r.get("av_sync") or {}).get("expression_dynamics") or {}, "表情微动态异常指数")
    prosody_html = _aux_block_html("语气与共鸣动力学（短时反差 / 共鸣跳变候选 / 高低音换声区音色锁定）", r.get("prosody") or {}, "语气与共鸣异常指数")
    prosody_expr_html = _aux_block_html("语气—表情匹配（语气强度—眉眼响应 / 语气反差—表情幅度匹配）", (r.get("av_sync") or {}).get("prosody_expression") or {}, "语气—表情失配指数")
    affect_html = _aux_block_html("神态—歌声情绪一致性（持续笑意/紧绷 vs 歌声低沉/明亮；控制张口度的笑意—歌声动态同步）", (r.get("av_sync") or {}).get("affect_congruence") or {}, "神态—歌声情绪失配指数")
    oral_html = _aux_block_html("口腔状态—发声开口一致性（洪亮/高亮发声时内唇开口面积、内唇间距、下颌张开度，以及张口时可见内口腔空腔是否跟得上；像素近似，非舌头追踪）", (r.get("av_sync") or {}).get("oral_state") or {}, "口腔开口失配指数")
    prep_html = _aux_block_html("预备动作—协同发音（快速音高跃迁前口颌准备 / 元音转换前唇形预动；不能识别翘平舌或直接追踪舌头，仅旁证不改分）", (r.get("av_sync") or {}).get("preparation") or {}, "预备不足倾向指数")
    mv_html = _aux_block_html("多声源旁证（同时双声重叠 / 无气口极速双音色交替；真实双人合唱、和声、约德尔、口技可能误报，仅旁证不改分）", r.get("multivoice") or {}, "多声源旁证指数")
    tech_html = _aux_block_html("技巧—口颌状态（强颤音时口唇/下颌可见微抖；高音用力时口颌打开/面部吃力；看不到喉部与声带，仅旁证不改分）", (r.get("av_sync") or {}).get("technique_state") or {}, "技巧—口颌失配指数")
    cons_html = _aux_block_html("齿音/唇音/舌音口型—声学失配（持续演唱中短时闭唇/展唇窄口/中性唇收窄，同期音频缺少能量凹陷、起音、高频擦音或非浊音标记；478 点看不到舌头，舌音仅为可见口型代理，仅旁证不改分）", (r.get("av_sync") or {}).get("consonant_posture") or {}, "辅音口型—声学失配指数")
    _cs = (r.get("av_sync") or {}).get("consonant_posture") or {}
    if _cs.get("available") and _cs.get("applicable") and (_cs.get("events") or []):
        _cs_rows = []
        for _e in (_cs.get("events") or [])[:16]:
            _a, _b = float(_e.get("start") or 0), float(_e.get("end") or 0)
            _href = f"/api/jobs/{job_id}/evidence-clip?kind=video&start={_a:.1f}&end={_b:.1f}"
            _vis = (f"{_e.get('visual_cue', '')} · 内唇间距 {_e.get('gap_min', '—')}（上下文 {_e.get('gap_context_median', '—')}）"
                    f" · 唇宽 z {_e.get('lipw_z_peak', '—')}（Δ{_e.get('lipw_delta', '—')}）")
            if _e.get("tissue_ratio_mean") is not None:
                _vis += f" · 组织 {float(_e.get('tissue_ratio_mean') or 0) * 100:.0f}% / 暗腔 {float(_e.get('cavity_ratio_mean') or 0) * 100:.0f}%"
            if _e.get("mismatch"):
                _aud = (f"能量凹陷 {_e.get('audio_db_dip', '—')} dB · 起音 z {_e.get('audio_onset_peak_z', '—')}"
                        f" · 高频占比 {float(_e.get('audio_hf_ratio_max') or 0) * 100:.1f}%（基线 {float(_e.get('audio_hf_ratio_base') or 0) * 100:.1f}%）"
                        f" · 非浊音 {float(_e.get('audio_unvoiced_frac') or 0) * 100:.0f}% · 平坦度Δ {_e.get('audio_flat_jump', '—')}")
                _tag = "失配"
            else:
                _aud = "检出：" + ("、".join(_e.get("acoustic_markers") or []) or "—")
                _tag = "匹配"
            _cs_rows.append(
                f"<tr><td><b>{_esc(_e.get('category_label') or '')} · {_tag}</b></td>"
                f"<td>{_a:.2f}–{_b:.2f} s（{float(_e.get('duration') or 0):.2f} s）<br><small><a href='{_href}' target='_blank' rel='noopener'>切片 {_a:.1f}–{_b:.1f} s</a></small></td>"
                f"<td>{_esc(_vis)}</td><td>{_esc(_aud)}</td></tr>"
            )
        cons_html += (
            "<div class='card'><b>辅音口型—声学事件表（失配优先；点击切片可同时核对口型与声音）</b>"
            "<table><tr><th>类型 / 判定</th><th>时间范围 / 证据切片</th><th>画面口型体态读数</th><th>同期音频辅音标记</th></tr>"
            + "".join(_cs_rows) + "</table></div>"
        )
    breath_html = _aux_block_html("气口—长句长音生理一致性（≥12 s 超长连续乐句 / ≥10 s 持续单音 + 段前气口缺失或短促 + 画面气口与音频是否对应；仅分析前 60 秒，口周张开不是肺活量测量，仅旁证不改分）", (r.get("av_sync") or {}).get("breath_capacity") or {}, "气口—长句长音旁证指数")
    _bc = (r.get("av_sync") or {}).get("breath_capacity") or {}
    if _bc.get("available") and _bc.get("applicable") and (_bc.get("events") or []):
        _bc_info = (r.get("audio") or {}).get("info") or {}
        _bc_video = bool(_bc_info.get("is_video") or _bc_info.get("has_video"))
        _bc_kind = "video" if _bc_video else "audio"
        _bc_status = {
            "no_breath_window": "段前无换气停顿", "short_pause": "段前停顿/气口过短",
            "short_visual_breath": "画面吸气短促/偏浅", "pause_no_visible_breath": "停顿短且未见张口吸气",
            "pause_video_unclear": "停顿短且画面气口不可辨", "supported_visible_breath": "可见深吸气（有支撑）",
            "moderate_visual_breath": "可见中等吸气", "unknown_start": "片段开头，无前文",
        }
        _bc_rows = []
        for _e in (_bc.get("events") or [])[:16]:
            _tr = _e.get("time_range") if isinstance(_e.get("time_range"), list) else [0, 0]
            _a, _b = float(_tr[0] or 0), float(_tr[1] or 0)
            _href = f"/api/jobs/{job_id}/evidence-clip?kind={_bc_kind}&start={_a:.1f}&end={_b:.1f}"
            _etype = _e.get("type") or ""
            _is_mis = _etype in ("visual_gasp_audio_continuous", "audio_breath_no_visual")
            if _etype == "long_note":
                _badge = "持续单音"
                _aud = f"{_e.get('detail', '')}（中位 MIDI {_e.get('pitch_median_midi', '—')}，波动 {_e.get('pitch_range_st', '—')} 半音）"
            elif _etype == "visual_gasp_audio_continuous":
                _badge = "持续长音中画面疑似张口吸气，但音频毫不中断"
                _aud = f"{_e.get('detail', '')}（能量凹陷仅 {_e.get('audio_db_dip', '—')} dB）"
            elif _etype == "audio_breath_no_visual":
                _badge = "音频有吸气声，但画面口型基本闭合"
                _aud = str(_e.get("detail") or "")
            else:
                _badge = "超长连续乐句"
                _aud = str(_e.get("detail") or "")
            _sup_txt = "—"
            if not _is_mis:
                _sup = _e.get("support") or {}
                _vb = _sup.get("video_breath") or {}
                _parts = [_bc_status.get(_sup.get("status"), "气口支撑可疑")]
                if _sup.get("pre_gap_s") is not None:
                    _parts.append(f"段前停顿 {float(_sup.get('pre_gap_s') or 0):.2f} s")
                if _sup.get("support_ratio_audio") is not None:
                    _parts.append(f"音频支撑比 {float(_sup.get('support_ratio_audio') or 0):.0f}:1")
                if _sup.get("support_ratio_visual") is not None:
                    _parts.append(f"画面支撑比 {float(_sup.get('support_ratio_visual') or 0):.0f}:1")
                if _vb.get("present"):
                    _parts.append(f"可见吸气半宽 {_vb.get('half_width_s', '—')} s / {_vb.get('peak_exc', '—')}σ")
                elif _vb.get("evaluated"):
                    _parts.append("未见清晰吸气口型")
                else:
                    _parts.append("画面口型不可评估")
                _sup_txt = " · ".join(_parts)
            _bc_rows.append(
                f"<tr><td><b>{_esc(_badge)}</b></td>"
                f"<td>{_a:.2f}–{_b:.2f} s（{float(_e.get('duration_s') or 0):.1f} s）<br><small><a href='{_href}' target='_blank' rel='noopener'>切片 {_a:.1f}–{_b:.1f} s</a></small></td>"
                f"<td>{_esc(_aud)}</td><td>{_esc(_sup_txt)}</td></tr>"
            )
        breath_html += (
            "<div class='card'><b>气口—长句长音事件表（每条均附原视频/音频切片，点击回放核对气口与长音）</b>"
            "<table><tr><th>类型</th><th>时间范围 / 证据切片</th><th>音频/画面读数</th><th>气口与支撑</th></tr>"
            + "".join(_bc_rows) + "</table></div>"
        )
    mic_html = _aux_block_html("麦克风类型—持握姿态—近讲声学一致性（持续演唱帧出现手持麦/手挡下脸式遮挡代理时，80–1200 Hz / 3–8 kHz 能量比与人声余量是否支持近讲；不识别麦克风型号，仅旁证不改分）", (r.get("av_sync") or {}).get("mic_posture") or {}, "持握—近讲不一致指数")
    _mp = (r.get("av_sync") or {}).get("mic_posture") or {}
    if _mp.get("available") and _mp.get("applicable"):
        _mp_info = (r.get("audio") or {}).get("info") or {}
        _mp_kind = "video" if (_mp_info.get("is_video") or _mp_info.get("has_video")) else "audio"
        _mp_rows = []
        for _e in (_mp.get("events") or [])[:16]:
            _tr = _e.get("time_range") if isinstance(_e.get("time_range"), list) else [0, 0]
            _a, _b = float(_tr[0] or 0), float(_tr[1] or 0)
            _href = f"/api/jobs/{job_id}/evidence-clip?kind={_mp_kind}&start={_a:.1f}&end={_b:.1f}"
            _tag = "持握—近讲不一致" if _e.get("type") == "mic_posture_mismatch" else "持握—近讲一致"
            _mp_rows.append(
                f"<tr><td><b>{_tag}</b></td>"
                f"<td>{_a:.2f}–{_b:.2f} s<br><small><a href='{_href}' target='_blank' rel='noopener'>切片 {_a:.1f}–{_b:.1f} s</a></small></td>"
                f"<td>遮挡代理 {float(_e.get('hold_proxy_ratio') or 0) * 100:.0f}% · 近讲支持 {float(_e.get('near_field_support') or 0):.0f}/100</td>"
                f"<td>{_esc(_e.get('detail') or '')}</td></tr>"
            )
        _cues = ((_mp.get("metrics") or {}).get("manual_cues") or [])
        _cue_html = "".join(f"<li>{_esc(c)}</li>" for c in _cues)
        mic_html += (
            "<div class='card'><b>麦克风持握—近讲事件表（点击切片回放核对麦头方向、握姿与声音是否靠前贴耳）</b>"
            + ("<table><tr><th>判定</th><th>时间范围 / 证据切片</th><th>读数</th><th>说明</th></tr>" + "".join(_mp_rows) + "</table>" if _mp_rows else "")
            + (f"<div style='margin-top:8px'><b>人工持握/指向核对清单（软件不识别麦克风型号，须人耳人眼复核）</b><ul>{_cue_html}</ul></div>" if _cue_html else "")
            + "</div>"
        )
    hj_html = _aux_block_html("高跳跃音/快字—口型响应速度与微颤（0.28 s 内上跳 ≥3.5 半音的起跳与 1.2 s 内 ≥4 次音高切换的快走句，检查口颌是否及时充分开口；4–8 Hz 持续调制段检查可见微颤；478 点/15 fps 限制，仅旁证不改分）", (r.get("av_sync") or {}).get("high_jump_posture") or {}, "高跳跃音/快字口型失配指数")
    _hj = (r.get("av_sync") or {}).get("high_jump_posture") or {}
    if _hj.get("available") and _hj.get("applicable") and (_hj.get("events") or []):
        _hj_info = (r.get("audio") or {}).get("info") or {}
        _hj_kind = "video" if (_hj_info.get("is_video") or _hj_info.get("has_video")) else "audio"
        _hj_rows = []
        for _e in (_hj.get("events") or [])[:18]:
            _tr = _e.get("time_range") if isinstance(_e.get("time_range"), list) else [0, 0]
            _a, _b = float(_tr[0] or 0), float(_tr[1] or 0)
            _href = f"/api/jobs/{job_id}/evidence-clip?kind={_hj_kind}&start={_a:.1f}&end={_b:.1f}"
            _tag = "口型响应失败" if _e.get("verdict") == "failed" else "口型响应通过"
            _kind_txt = {"jump": "高跳跃音", "fast_run": "快走句/快字", "micro_tremor": "持续调制微颤"}.get(_e.get("type"), _e.get("type") or "")
            _hj_rows.append(
                f"<tr><td><b>{_esc(_kind_txt)} · {_tag}</b></td>"
                f"<td>{_a:.2f}–{_b:.2f} s<br><small><a href='{_href}' target='_blank' rel='noopener'>切片 {_a:.1f}–{_b:.1f} s</a></small></td>"
                f"<td>{_esc(_e.get('title') or '')}</td><td>{_esc(_e.get('detail') or '')}</td></tr>"
            )
        hj_html += (
            "<div class='card'><b>高跳跃音/快字口型事件表（每条均附原视频切片，点击回放逐帧核对起跳口型与微颤）</b>"
            "<table><tr><th>类型 / 判定</th><th>时间范围 / 证据切片</th><th>摘要</th><th>读数与说明</th></tr>"
            + "".join(_hj_rows) + "</table></div>"
        )
    stage_html = _aux_block_html("舞台动作—气息稳定性与高音表情（2.4 s 窗：头部平移/摆幅/倾角/尺度代理运动强度 ≥56 且气息/音高稳定度 ≥72 记可疑；高难段按相对音高自动估计；高音区看闭眼/挤眼/面颊/皱眉/下颌协同；看不到全身与眼球微动，仅旁证不改分）", (r.get("av_sync") or {}).get("stage_effort") or {}, "动作—气息/高音表情旁证指数")
    _se = (r.get("av_sync") or {}).get("stage_effort") or {}
    if _se.get("available") and _se.get("applicable") and (_se.get("events") or []):
        _se_info = (r.get("audio") or {}).get("info") or {}
        _se_kind = "video" if (_se_info.get("is_video") or _se_info.get("has_video")) else "audio"
        _se_rows = []
        for _e in (_se.get("events") or [])[:20]:
            _tr = _e.get("time_range") if isinstance(_e.get("time_range"), list) else [0, 0]
            _a, _b = float(_tr[0] or 0), float(_tr[1] or 0)
            _href = f"/api/jobs/{job_id}/evidence-clip?kind={_se_kind}&start={_a:.1f}&end={_b:.1f}"
            _etype = _e.get("type") or ""
            if _etype == "motion_breath_mismatch":
                _badge = "大幅动作×气息超稳" + ("（强）" if _e.get("strong") else "")
                _read = (
                    f"动作强度 {float(_e.get('motion_intensity') or 0):.0f}/100 · 稳定度 {float(_e.get('vocal_stability') or 0):.0f}/100 · "
                    f"音高慢漂移 {float(_e.get('pitch_drift_st') or 0):.3f} 半音 · 响度慢漂移 {float(_e.get('db_drift_db') or 0):.3f} dB · "
                    f"平移速度 P75 {float(_e.get('speed_p75') or 0):.3f}/s · 摆幅 P90 {float(_e.get('sway_p90') or 0):.3f} · 倾角 {float(_e.get('tilt_range') or 0):.2f} rad"
                )
            elif _etype == "high_demand_motion_nonretraction":
                _badge = "高难段动作不收敛"
                _read = f"高难段动作 {float(_e.get('motion_intensity') or 0):.0f}/100 vs 常规 {float(_e.get('baseline_motion') or 0):.0f}/100"
            else:
                _badge = str(_e.get("title") or "高音区表情")
                _read = (
                    f"闭眼/眼裂 {('—' if _e.get('z_eye_close') is None else format(float(_e.get('z_eye_close')), '+.2f'))} z · "
                    f"挤眼 {('—' if _e.get('z_eye_squint') is None else format(float(_e.get('z_eye_squint')), '+.2f'))} · "
                    f"面颊 {('—' if _e.get('z_cheek') is None else format(float(_e.get('z_cheek')), '+.2f'))} · "
                    f"皱眉 {('—' if _e.get('z_brow_down') is None else format(float(_e.get('z_brow_down')), '+.2f'))} · "
                    f"下颌 {('—' if _e.get('z_jaw') is None else format(float(_e.get('z_jaw')), '+.2f'))}"
                )
            _se_rows.append(
                f"<tr><td><b>{_esc(_badge)}</b></td>"
                f"<td>{_a:.2f}–{_b:.2f} s<br><small><a href='{_href}' target='_blank' rel='noopener'>切片 {_a:.1f}–{_b:.1f} s</a></small></td>"
                f"<td>{_esc(_read)}</td><td>{_esc(_e.get('detail') or '')}</td></tr>"
            )
        stage_html += (
            "<div class='card'><b>动作—气息 / 高音表情事件表（每条均附原视频切片，点击回放核对动作幅度、气息起伏与眉眼/面颊状态）</b>"
            "<table><tr><th>类型 / 判定</th><th>时间范围 / 证据切片</th><th>读数</th><th>说明</th></tr>"
            + "".join(_se_rows) + "</table></div>"
        )
    ss_html = _aux_block_html("唱—说声学差异（同段里的候选唱段 vs 说段：混响尾音/底噪、MFCC 音色分布与谱质心、响度；自动分段非语音识别，仅旁证不改分）", r.get("speech_song") or {}, "唱—说声学断层指数")
    accent_html = _aux_block_html("口音—语气拟态一致性（表层音高/响度/明亮度韵律 vs 共振峰/起音构音细节 vs 响度—发声音色联动；不识别口音/情绪/歌词，仅旁证不改分）", r.get("accent_tone") or {}, "口音—语气拟态旁证指数")
    _at = r.get("accent_tone") or {}
    if _at.get("available") and _at.get("applicable") and (_at.get("events") or []):
        _at_info = (r.get("audio") or {}).get("info") or {}
        _at_kind = "video" if (_at_info.get("is_video") or _at_info.get("has_video")) else "audio"
        _at_rows = []
        for _e in (_at.get("events") or [])[:12]:
            _tr = _e.get("time_range") if isinstance(_e.get("time_range"), list) else [0, 0]
            _a, _b = float(_tr[0] or 0), float(_tr[1] or 0)
            _href = f"/api/jobs/{job_id}/evidence-clip?kind={_at_kind}&start={_a:.1f}&end={_b:.1f}"
            _at_rows.append(
                f"<tr><td><b>{_esc(_e.get('label') or '')}</b></td>"
                f"<td>{_a:.2f}–{_b:.2f} s（{float(_e.get('duration_s') or 0):.2f} s）<br><small><a href='{_href}' target='_blank' rel='noopener'>切片 {_a:.1f}–{_b:.1f} s</a></small></td>"
                f"<td>{_esc(_e.get('detail') or '')}</td></tr>"
            )
        accent_html += (
            "<div class='card'><b>口音—语气拟态脱耦事件表（每条均附原视频/音频切片，点击回放核对腔调与咬字是否同步）</b>"
            "<table><tr><th>类型</th><th>时间范围 / 证据切片</th><th>读数与说明</th></tr>"
            + "".join(_at_rows) + "</table></div>"
        )
    mechanical_html = _aux_block_html("廉价 AI 声学机械感（2–7 kHz 过纯高频谐波 / 4–8 Hz 固定正弦颤音或零微扰平直音 / 持续段力度包络死平；针对廉价声码器式机械感，高级 AI 可伪装，仅旁证不改分）", r.get("mechanical_feel") or {}, "声学机械感旁证指数")
    _mf = r.get("mechanical_feel") or {}
    if _mf.get("available") and _mf.get("applicable") and (_mf.get("events") or []):
        _mf_info = (r.get("audio") or {}).get("info") or {}
        _mf_kind = "video" if (_mf_info.get("is_video") or _mf_info.get("has_video")) else "audio"
        _mf_rows = []
        for _e in (_mf.get("events") or [])[:16]:
            _tr = _e.get("time_range") if isinstance(_e.get("time_range"), list) else [0, 0]
            _a, _b = float(_tr[0] or 0), float(_tr[1] or 0)
            _href = f"/api/jobs/{job_id}/evidence-clip?kind={_mf_kind}&start={_a:.1f}&end={_b:.1f}"
            _mf_rows.append(
                f"<tr><td><b>{_esc(_e.get('label') or '')}</b></td>"
                f"<td>{_a:.2f}–{_b:.2f} s（{float(_e.get('duration_s') or 0):.2f} s）<br><small><a href='{_href}' target='_blank' rel='noopener'>切片 {_a:.1f}–{_b:.1f} s</a></small></td>"
                f"<td>{_esc(_e.get('detail') or '')}</td></tr>"
            )
        mechanical_html += (
            "<div class='card'><b>声学机械感事件表（每条均附原视频/音频切片，点击回放核对声码器式金属音、固定颤音、平直音高或死平力度）</b>"
            "<table><tr><th>类型</th><th>时间范围 / 证据切片</th><th>读数与说明</th></tr>"
            + "".join(_mf_rows) + "</table></div>"
        )
    _mv = r.get("multivoice") or {}
    if _mv.get("available") and _mv.get("applicable") and (_mv.get("events") or []):
        _mv_info = (r.get("audio") or {}).get("info") or {}
        _mv_video = bool(_mv_info.get("is_video") or _mv_info.get("has_video"))
        _mv_kind = "video" if _mv_video else "audio"
        _mv_rows = []
        for _e in (_mv.get("events") or [])[:14]:
            _dual = _e.get("kind") == "dual_pitch"
            _tr = _e.get("time_range") if isinstance(_e.get("time_range"), list) else None
            if _tr and len(_tr) == 2:
                _tr_s, _tr_e = float(_tr[0]), float(_tr[1])
                _clip_href = f"/api/jobs/{job_id}/evidence-clip?kind={_mv_kind}&start={_tr_s:.1f}&end={_tr_e:.1f}"
                _range_txt = (f"<a href='{_clip_href}' target='_blank' rel='noopener'>切片 {_tr_s:.2f}–{_tr_e:.2f} s</a>")
            else:
                _range_txt = "—"
            if _dual:
                _read = (f"主基频 {float(_e.get('f1_hz') or 0):.1f} Hz / 第二基频 {float(_e.get('f2_hz') or 0):.1f} Hz · "
                         f"音程 {float(_e.get('interval_st') or 0):+.1f} 半音 · 残差谐波占比 {float(_e.get('harmonic_share') or 0) * 100:.0f}%")
                _kind_txt = "同时双声重叠"
            else:
                _read = (f"{int(_e.get('switches') or 0)} 次切换（2.2 s 内最多 {int(_e.get('peak_switches') or 0)} 次）· "
                         f"单段中位 {_e.get('median_run_ms', '—')} ms · 簇距 d={float(_e.get('cluster_distance') or 0):.2f} · "
                         f"内部最长非浊音间隙 {_e.get('max_internal_gap_ms', '—')} ms")
                _kind_txt = "无气口极速换声"
            _mv_rows.append(
                f"<tr><td>{_kind_txt}</td><td>{float(_e.get('onset') or 0):.2f}–{float(_e.get('end') or 0):.2f} s<br>"
                f"<small>{_range_txt}</small></td><td>{_esc(_e.get('label') or '')}</td><td>{_esc(_read)}</td></tr>"
            )
        mv_html += (
            "<div class='card'><b>多声源可疑片段（点击切片回放核对，视频任务为带画面与原声的 MP4）</b>"
            "<table><tr><th>类型</th><th>可疑区间 / 证据切片</th><th>摘要</th><th>关键读数</th></tr>"
            + "".join(_mv_rows) + "</table></div>"
        )
    physiology_html = ""
    if ph.get("available") and ph.get("applicable"):
        phs = float(ph.get("score") or 0)
        phcolor = "#ff6b6b" if ph.get("verdict") == "suspicious" else ("#e8b84b" if ph.get("verdict") == "weak" else "#22d3a6")
        phexp = ph.get("explanations") or {}
        phcomps = "".join(
            "<div style='margin-bottom:9px'><div style='display:flex;justify-content:space-between;font-size:12.5px'>"
            f"<b>{_esc(c.get('name'))}（权重 {float(c.get('weight') or 0) * 100:.0f}%）</b>"
            "<span class='mono'>"
            f"{float(c.get('score') or 0):.1f} / 100</span></div>"
            f"<div class='bar'><i style='width:{max(0.0, min(100.0, float(c.get('score') or 0))):.0f}%'></i></div>"
            f"<div style='font-weight:600;margin-top:3px'>{_esc(c.get('headline'))}</div>"
            f"<div class='muted'>{_esc(c.get('detail'))}</div></div>"
            for c in ph.get("components", [])
        )
        phmetrics = "".join(
            f"<tr><td><b>{_esc(m.get('label'))}</b></td><td>{_esc(m.get('value'))}</td><td class='muted'>{_esc(m.get('hint'))}</td></tr>"
            for m in ph.get("metrics_cards", [])
        )
        ph_for = "".join(f"<li><b>{_esc(x.get('title'))}</b><br>{_esc(x.get('detail'))}</li>" for x in phexp.get("for_ai", []))
        ph_cav = "".join(f"<li>{_esc(x)}</li>" for x in phexp.get("caveats", []))
        physiology_html = (
            f"<h2>人声生理约束筛查（跨音区音色 / 大动态音色统一 / 音高—力量 / 气口）</h2>"
            f"<div class='card' style='border-left:4px solid {phcolor}'>"
            f"<div style='display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap'>"
            f"<div><span class='muted'>生理约束异常指数</span><div class='score-sm' style='color:{phcolor}'>{phs:.1f} <span style='font-size:14px' class='muted'>/ 100</span></div></div>"
            f"<div><span class='tag'>结论：{_esc(ph.get('label'))}</span>"
            f"<span class='tag'>{'基于分离人声轨' if ph.get('source') == 'vocals' else '基于混音音轨'}</span>"
            f"<span class='tag'>不直接参与概率融合</span></div></div>"
            f"<div class='bar' style='height:10px;margin:10px 0'><i style='width:{phs:.0f}%;background:{phcolor}'></i></div>"
            f"<div style='font-weight:600;margin:6px 0 4px'>{_esc(ph.get('headline'))}</div><div>{_esc(ph.get('summary'))}</div></div>"
            f"<div class='grid2'><div class='card'><b>生理约束分量（0–100 异常倾向，50 为中性）</b>{phcomps}</div>"
            f"<div class='card'><b>实测指标</b><table>{phmetrics}</table></div></div>"
            f"<div class='card'><b>达到阈值的生理约束线索</b><ul>{ph_for or '<li>未达到生理约束异常阈值（不能反推为真人演唱）。</li>'}</ul></div>"
            f"<div class='card'><b>局限与复核建议</b><ul>{ph_cav or '<li>无额外限制。</li>'}</ul></div>"
        )

    # ---- 视频画面 AI 检测章节 ----
    visual = r.get("visual") or {}
    visual_html = ""
    if visual.get("available"):
        vp = float(visual.get("p_ai") or 0)
        vconf = visual.get("confidence") or {}
        vex = visual.get("explanations") or {}
        vcolor = "#ff6b6b" if vp >= 65 else ("#22d3a6" if vp <= 35 else "#e8b84b")
        vcomps = "".join(
            "<div style='margin-bottom:8px'><div style='display:flex;justify-content:space-between;font-size:12.5px'>"
            f"<b>{_esc(c.get('name'))}</b><span class='mono'>{_esc(c.get('score'))} / {_esc(c.get('max'))}</span></div>"
            "<div class='bar'><i style='width:"
            f"{max(0.0, min(100.0, float(c.get('score') or 0) / max(1.0, float(c.get('max') or 100)) * 100)):.0f}%'></i></div>"
            f"<div class='muted'>{_esc(c.get('detail'))}</div></div>"
            for c in visual.get("components", [])
        )
        vmodels = "".join(
            f"<tr><td><b>{_esc(m.get('name'))}</b><br><span class='muted'>{_esc(m.get('org',''))} · {_esc(m.get('license',''))} · 权重 {_esc(m.get('weight'))}</span></td>"
            f"<td>{_esc(m.get('role_label') or m.get('role') or '')}</td>"
            f"<td class='mono'>{(_esc(m.get('p_ai')) + '%') if (m.get('available') and m.get('p_ai') is not None) else '不可用'}</td>"
            f"<td class='muted'>{_esc(m.get('benchmark',''))}<br>{_esc(m.get('note',''))}</td></tr>"
            for m in visual.get("models", [])
        )
        vframes = "".join(
            f"<tr><td class='mono'>{int(f.get('index') or 0):02d}</td><td class='mono'>{_esc(f.get('time'))} s</td>"
            f"<td class='mono'>{_esc(f.get('p_ai'))}%</td><td class='mono'>{(_esc(f.get('smaug')) + '%') if f.get('smaug') is not None else '—'}</td>"
            f"<td class='mono'>{(_esc(f.get('community_forensics')) + '%') if f.get('community_forensics') is not None else '—'}</td>"
            f"<td class='mono'>{(_esc(f.get('p_face_ai')) + '%') if f.get('p_face_ai') is not None else ('—' if f.get('has_face') else '未检出人脸')}</td>"
            f"<td class='mono'>{((str(int(round(float(f.get('beauty_score'))))) + ' · 疑似') if float(f.get('beauty_score')) >= 60 else str(int(round(float(f.get('beauty_score')))))) if f.get('beauty_score') is not None else '—'}</td>"
            f"<td>{'≥50%' if f.get('flag') == 'suspicious' else '&lt;50%'}</td></tr>"
            for f in visual.get("frames", [])
        )
        bf = visual.get("beauty_filter") or {}
        bmet = bf.get("metrics") or {}
        vconfounded = bool(visual.get("face_ai_review_confounded"))
        if bf.get("available"):
            vbeauty_val = f"{_esc(bf.get('score'))} / 100 · {_esc(bf.get('label'))}"
            vbeauty_metric = (f"有效人脸帧 {_esc(bf.get('valid_frames'))}/{len(visual.get('frames') or [])} · "
                              f"皮肤梯度比 {_esc(bmet.get('grad_ratio'))}（越低越平滑）· 平坦皮肤占比 {_esc(bmet.get('flat_frac'))}（越高越像磨皮）· "
                              f"皮肤平均亮度 {_esc(bmet.get('skin_lum_mean'))}")
        else:
            vbeauty_val = "评估不可用"
            vbeauty_metric = _esc(bf.get("reason") or "有效肤色人脸帧不足（至少需 3 帧）")
        if vconfounded:
            vbeauty_note = (f"本次检出明显美颜/磨皮特征，且人脸区域原始复核偏高（{_esc(visual.get('p_face_ai'))}%）：按规则不把该复核分当作局部 AI 人脸线索，"
                            "避免把滤镜/磨皮误判为 AI 人脸；画面结论仍由全画面融合概率给出。")
        elif bf.get("available") and bf.get("suspected"):
            vbeauty_note = "本次检出明显美颜/磨皮特征：若人脸区域复核偏高，更可能来自滤镜平滑，不能单独当作 AI 人脸线索；全画面 AI 概率不因本项改变。"
        else:
            vbeauty_note = ("本项只用于判断「人脸区域 AI 复核」是否受美颜/磨皮干扰，不参与画面 AI 概率，也不是美颜相机识别或换脸鉴定——"
                            "指数高不能证明是真人，也不能排除带美颜滤镜的 AI 人脸。舞台柔光、过曝、低分辨率、平台压缩、天生细腻皮肤、浓妆、侧脸/刘海/手持麦遮挡都可能影响取值。")
        vbeauty_html = (
            "<div class='card'><b>美颜/磨皮滤镜评估（干扰旁证，不参与画面 AI 概率）</b>"
            f"<div style='font-weight:700;margin:4px 0 2px'>{vbeauty_val}</div>"
            f"<div class='muted'>{vbeauty_metric}</div>"
            f"<p style='margin:6px 0 2px'>{vbeauty_note}</p>"
            f"<p class='muted' style='font-size:11.5px'>{_esc(bf.get('method') or '')} "
            "阈值：≥60「美颜/磨皮滤镜疑似」· 35–59「可能有轻度美颜/平滑」· &lt;35「未见明显美颜/磨皮特征」。</p></div>"
        )
        vmetrics = "".join(
            f"<tr><td><b>{_esc(m.get('label'))}</b></td><td>{_esc(m.get('value'))}</td><td class='muted'>{_esc(m.get('hint'))}</td></tr>"
            for m in visual.get("metrics_cards", [])
        )
        v_for = "".join(f"<li><b>{_esc(x.get('title'))}</b><br>{_esc(x.get('detail'))}</li>" for x in vex.get("for_ai", []))
        v_against = "".join(f"<li><b>{_esc(x.get('title'))}</b><br>{_esc(x.get('detail'))}</li>" for x in vex.get("against_ai", []))
        v_hints = "".join(f"<li>{_esc(x)}</li>" for x in visual.get("metadata_hints", []))
        v_cav = "".join(f"<li>{_esc(x)}</li>" for x in vex.get("caveats", []))
        contact_html = ""
        if visual.get("contact_url"):
            cp = JOBS_DIR / job_id / "visual_contact.png"
            if cp.exists():
                try:
                    b64 = base64.b64encode(cp.read_bytes()).decode("ascii")
                    contact_html = (
                        "<div class='card'><b>采样帧联系表（时间 · 概率 · 人脸框）</b>"
                        f"<img src='data:image/png;base64,{b64}' style='width:100%;border-radius:10px;margin-top:8px;border:1px solid #1e2c3b'>"
                        "<p class='muted'>每格左上为帧号与时间，右上为融合 P(AI) 与判定；橙色框为 Haar 检出的最大人脸（外扩 30% 后送入 Smaug 复核）。</p></div>"
                    )
                except Exception:  # noqa: BLE001
                    contact_html = ""
        visual_html = (
            f"<h2>视频画面 AI 检测（逐帧视觉取证）</h2>"
            f"<div class='card' style='border-left:4px solid {vcolor}'>"
            f"<div style='display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap'>"
            f"<div><span class='muted'>画面 AI 概率</span><div class='score-sm' style='color:{vcolor}'>{vp:.1f}%</div></div>"
            f"<div><span class='tag'>结论：{_esc(visual.get('label'))}</span><span class='tag'>置信度 {_esc(vconf.get('score'))} / 100（{_esc(vconf.get('label'))}）</span>"
            f"<span class='tag'>模型：Smaug 0.80 + CommunityForensics 0.20</span><span class='tag'>耗时 {_esc(visual.get('elapsed_seconds'))} s</span></div></div>"
            f"<div class='bar' style='height:10px;margin:10px 0'><i style='width:{max(0.0, min(100.0, vp)):.0f}%;background:{vcolor}'></i></div>"
            f"<div style='font-weight:600;margin:6px 0 4px'>{_esc(visual.get('headline'))}</div><div>{_esc(visual.get('summary'))}</div></div>"
            f"<div class='grid2'><div class='card'><b>评分拆解（各自独立 0–100，不求和）</b>{vcomps}</div>"
            f"<div class='card'><b>核心指标</b><table>{vmetrics}</table></div></div>"
            f"{vbeauty_html}"
            f"<div class='card'><b>模型阵容与实测备注</b><table><tr><th>模型</th><th>角色</th><th>AI 概率</th><th>依据与本机实测</th></tr>{vmodels}</table></div>"
            f"<div class='card'><b>逐帧明细表（{len(visual.get('frames') or [])} 帧）</b><table><tr><th>#</th><th>时间</th><th>融合 P(AI)</th><th>Smaug</th><th>CommunityForensics</th><th>人脸原始 P(AI)</th><th>美颜疑似</th><th>判定</th></tr>{vframes}</table></div>"
            f"{contact_html}"
            f"<div class='ev'><div class='box'><b>支持「画面疑似 AI」的证据</b><ul>{v_for or '<li>无</li>'}</ul></div>"
            f"<div class='box'><b>支持「真实画面」的反证</b><ul>{v_against or '<li>无</li>'}</ul></div></div>"
            + (f"<div class='card'><b>容器元数据线索（仅旁证，不计分）</b><ul>{v_hints}</ul></div>" if v_hints else "")
            + f"<div class='card'><b>画面检测局限与复核建议</b><ul>{v_cav}</ul></div>"
        )

    # ---- 声画跨模态一致性章节 ----
    av = r.get("av_sync") or {}
    av_html = ""
    if av.get("available"):
        av_ex = av.get("explanations") or {}
        if av.get("applicable"):
            asc = float(av.get("score") or 0)
            aconf = av.get("confidence") or {}
            afus = av.get("fusion") or {}
            acolor = "#ff6b6b" if asc >= 56 else ("#22d3a6" if asc <= 44 else "#e8b84b")
            acomps = ""
            for c in av.get("components") or []:
                csc = float(c.get("score") or 0)
                acomps += (
                    "<div style='margin-bottom:8px'><div style='display:flex;justify-content:space-between;font-size:12.5px'>"
                    f"<b>{_esc(c.get('name'))}（权重 {float(c.get('weight') or 0) * 100:.0f}%）</b>"
                    f"<span class='mono'>{_esc(c.get('score'))} / 100 不一致</span></div>"
                    f"<div class='bar'><i style='width:{max(0.0, min(100.0, csc)):.0f}%'></i></div>"
                    f"<div class='muted'><b>{_esc(c.get('headline'))}</b>　{_esc(c.get('detail'))}</div></div>"
                )
            ametrics = "".join(
                f"<tr><td><b>{_esc(m.get('label'))}</b></td><td>{_esc(m.get('value'))}</td><td class='muted'>{_esc(m.get('hint'))}</td></tr>"
                for m in av.get("metrics_cards", [])
            )
            a_for = "".join(f"<li><b>{_esc(x.get('title'))}</b><br>{_esc(x.get('detail'))}</li>" for x in av_ex.get("for_ai", []))
            a_against = "".join(f"<li><b>{_esc(x.get('title'))}</b><br>{_esc(x.get('detail'))}</li>" for x in av_ex.get("for_real", []))
            a_cav = "".join(f"<li>{_esc(x)}</li>" for x in av_ex.get("caveats", []))
            if afus.get("applied"):
                delta_pct = float(afus.get("p_after_av_pct") or 0) - float(afus.get("p_audio_only_pct") or 0)
                afus_line = (
                    f"综合 AI 概率由音频原分 {_esc(afus.get('p_audio_only_pct'))}% 经声画证据保守调整 "
                    f"{delta_pct:+.1f} 个百分点（logit {float(afus.get('logit_delta') or 0):+.3f}）→ {_esc(afus.get('p_after_av_pct'))}%"
                )
            else:
                afus_line = (
                    f"声画证据未调整综合分（音频原分 {_esc(afus.get('p_audio_only_pct'))}%；声画指数需偏离 50 超过 6 分且置信度 ≥45 才触发，上限 ±0.40 logit）"
                )
            breath_events = (av.get("breath") or {}).get("events") or []
            breath_rows = "".join(
                f"<tr><td class='mono'>{i+1:02d}</td><td class='mono'>{_esc(e.get('time'))} s</td><td class='mono'>{_esc(e.get('duration'))} s</td>"
                f"<td class='mono'>{_esc(e.get('mean_db'))} dB</td><td class='mono'>{_esc(e.get('flatness'))}</td><td class='mono'>{_esc(e.get('centroid_hz'))} Hz</td></tr>"
                for i, e in enumerate(breath_events)
            )
            breath_table = (
                "<table><tr><th>#</th><th>时间</th><th>持续</th><th>平均能量</th><th>谱平坦度</th><th>谱质心</th></tr>"
                f"{breath_rows}</table>" if breath_rows else "<p class='muted'>未检出满足条件的气口事件。</p>"
            )
            aq = av.get("quality") or {}
            am = av.get("metrics") or {}
            plot_html = ""
            pp = JOBS_DIR / job_id / "av_sync.png"
            if pp.exists():
                try:
                    ab64 = base64.b64encode(pp.read_bytes()).decode("ascii")
                    plot_html = (
                        "<div class='card'><b>声画对齐三联图（本次视频逐帧计算）</b>"
                        f"<img src='data:image/png;base64,{ab64}' style='width:100%;border-radius:10px;margin-top:8px;border:1px solid #1e2c3b'>"
                        "<p class='muted'>上：口型开合（标准化）与人声能量；中：浊音帧 F1 与口型开合散点；下：F0（MIDI）与眉眼动作。全部来自本次分析，非示意图。</p></div>"
                    )
                except Exception:  # noqa: BLE001
                    plot_html = ""
            av_html = (
                f"<h2>声画跨模态一致性（口型 / 元音 / 表情 vs 声音）</h2>"
                f"<div class='card' style='border-left:4px solid {acolor}'>"
                f"<div style='display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap'>"
                f"<div><span class='muted'>声画不一致指数</span><div class='score-sm' style='color:{acolor}'>{asc:.0f} <span style='font-size:14px' class='muted'>/ 100</span></div></div>"
                f"<div><span class='tag'>结论：{_esc(av.get('label'))}</span><span class='tag'>置信度 {_esc(aconf.get('score'))} / 100（{_esc(aconf.get('label'))}）</span>"
                f"<span class='tag'>{'声学基于分离人声轨' if am.get('audio_source') == 'vocals' else '声学基于原始混音'}</span>"
                f"<span class='tag'>人脸 {_esc(aq.get('face_frames'))}/{_esc(aq.get('sampled_frames'))} 帧（{float(aq.get('face_coverage') or 0) * 100:.0f}%）</span></div></div>"
                f"<div class='bar' style='height:10px;margin:10px 0'><i style='width:{asc:.0f}%;background:{acolor}'></i></div>"
                f"<div style='font-weight:600;margin:6px 0 4px'>{_esc(av.get('headline'))}</div><div>{_esc(av.get('summary'))}</div>"
                f"<div class='muted' style='margin-top:6px'>{afus_line}</div></div>"
                f"<div class='grid2'><div class='card'><b>四项评分拆解（0–100，100=声画明显脱节）</b>{acomps}</div>"
                f"<div class='card'><b>核心指标</b><table>{ametrics}</table></div></div>"
                f"{plot_html}"
                f"<div class='ev'><div class='box'><b>支持「声画不一致 / 疑似对口型或配音」的旁证</b><ul>{a_for or '<li>无</li>'}</ul></div>"
                f"<div class='box'><b>支持「声音驱动口型与表情」的反证</b><ul>{a_against or '<li>无</li>'}</ul></div></div>"
                f"<div class='card'><b>呼吸气口与现场旁证（仅描述，不计分）</b>"
                f"<p class='muted'>检出 {_esc((av.get('breath') or {}).get('count'))} 次疑似气口（{_esc((av.get('breath') or {}).get('per_min'))} 次/分钟）。{_esc((av.get('breath') or {}).get('note'))}"
                f" 噪声底 {_esc(am.get('rms_noise_floor_db'))} dB · 人声动态范围 {_esc(am.get('rms_dynamic_range_db'))} dB · 浊音占比 {float(am.get('voiced_ratio') or 0) * 100:.0f}% · 头部相对速度中位 {_esc(am.get('head_motion_rel'))}/s · 口型动作能量 {_esc(am.get('mouth_motion_energy'))} vs 上半脸 {_esc(am.get('upper_motion_energy'))}。</p>"
                f"{breath_table}</div>"
                f"<div class='card'><b>声画一致性的局限与复核建议</b><ul>{a_cav}</ul></div>"
            )
        else:
            aq = av.get("quality") or {}
            av_html = (
                f"<h2>声画跨模态一致性：不适用</h2>"
                f"<div class='card' style='border-left:4px solid #8194a8'>"
                f"<b>{_esc(av.get('label'))}</b><p>{_esc(av.get('summary'))}</p>"
                f"<p class='muted'>抽帧 {_esc(aq.get('probe_frames') or aq.get('sampled_frames') or 0)} 帧 · 检出人脸帧 {_esc(aq.get('face_frames') or 0)} · 人脸覆盖率 {float(aq.get('face_coverage') or 0) * 100:.0f}%。"
                "本片段未参与综合评分，不会因为“没有脸”而加减分；若视频中确实有可见人脸（非歌词/UI 录屏），请上传未裁剪的原始视频重试。</p></div>"
            )

    av_adj = sc.get("av_adjustment") or {}
    av_adj_line = ""
    if av_adj.get("applied"):
        av_adj_line = (
            f"<div class='muted' style='margin-top:4px'>音视频融合：音频校准分 {_esc(sc.get('p_ai_after_music', sc.get('p_ai_audio_only')))}% → "
            f"声画一致性（{_esc(av_adj.get('av_score'))}/100 不一致）保守调整 {float(av_adj.get('delta_pct') or 0):+.1f} 个百分点"
            f"（logit {float(av_adj.get('logit_delta') or 0):+.3f}）→ AV 后 {_esc(av_adj.get('p_after_av_pct', sc.get('p_ai')))}%</div>"
        )
    cc_adj = sc.get("consensus_calibration") or {}
    consensus_line = ""
    if cc_adj.get("applied"):
        consensus_line = (
            f"<div class='muted' style='margin-top:4px'>v1.9 跨源强一致校准（{_esc(cc_adj.get('matched'))}）："
            f"旧融合分 {_esc(cc_adj.get('before_pct'))}% 低于多源证据下限 {float(cc_adj.get('floor_pct') or 0):.0f}%，"
            f"按证据下限校准为 {_esc(cc_adj.get('after_pct'))}%（不重复加 logit；AASIST4 / Spectra / SOFIA / 整曲 AST-Music 核对值见证据栏）</div>"
        )
    acc = r.get("content", {}).get("accompaniment") if isinstance(r.get("content", {}).get("accompaniment"), dict) else {}
    acapella_html = ""
    if acc.get("available") and acc.get("likely_vocal_only"):
        acapella_html = (
            "<div class='card' style='border-left:4px solid #e8b84b'>"
            f"<b>疑似无伴奏 / 清唱提示"
            + (f"：伴奏能量估计约 {float(acc.get('accompaniment_ratio_pct')):.1f}%，仅作提示" if acc.get('accompaniment_ratio_pct') is not None else f"：{_esc(acc.get('label') or '疑似清唱')}")
            + "</b>"
            f"<p style='margin:6px 0 0'>{_esc(acc.get('note') or '')}</p>"
            "<p class='muted' style='margin-top:6px'>清唱不等于真唱：AI 可以生成干声、去除伴奏或重新渲染人声；本提示不参与任何评分或判决。</p>"
            "</div>"
        )
    score_html = f"{p:.1f}%" if p is not None else "—"
    _tac = r.get("tactical_flaw") if isinstance(r.get("tactical_flaw"), dict) else {}
    _tac_applies = bool(_tac.get("applies", r.get("content", {}).get("content_type") != "music"))
    tactical_html = ""
    if _tac_applies:
        _prone_n = int(_tac.get("prone_count") or 0)
        tactical_html = (
            "<div class='card' style='border-left:4px solid #e8b84b'>"
            "<b>战术性破绽 ≠ 真唱</b>"
            f"<p style='margin:6px 0 0'>{_esc(TACTICAL_FLAW_BOUNDARY['note'])}</p>"
            f"<p class='muted' style='margin-top:6px'>{_esc(TACTICAL_FLAW_BOUNDARY['rule'])}"
            + (f" 本次有 {_prone_n} 条局部破音/小瑕疵/自然表象观察已降级展示，不计入真唱反证。" if _prone_n else "")
            + " 本边界不参与任何评分、置信度或判决。</p></div>"
        )
    interaction_html = ""
    _ir = r.get("interaction_record") or {}
    _irs = _ir.get("summary") if isinstance(_ir, dict) else None
    if isinstance(_irs, dict) and int(_irs.get("total") or 0) > 0:
        _layer_rows = "".join(
            f"<tr><td><b>第 {_esc(l.get('num'))} 层 · {_esc(l.get('tag'))}</b></td>"
            f"<td class='mono'>{int(l.get('done') or 0)}/{int(l.get('total') or 0)}</td>"
            f"<td class='mono'>{int(l.get('abnormal') or 0)}</td><td class='mono'>{int(l.get('unknown') or 0)}</td></tr>"
            for l in (_irs.get("layer_stats") or [])
        )
        _ab_items = _irs.get("abnormal_items") or []
        _ab_html = ("<ul>" + "".join(
            f"<li><b>{_esc(it.get('tid'))} {_esc(it.get('name'))}</b>（第 {_esc(it.get('layer_num'))} 层 · {_esc(it.get('layer_tag'))}）</li>"
            for it in _ab_items
        ) + "</ul>") if _ab_items else "<p class='muted'>未记录到“发现异常”项；这不等于证明对方是真人。</p>"
        _ir_note = str(_ir.get("note") or "").strip()
        interaction_html = (
            "<h2>互动辨假记录（附带 · 仅作线索，不计分）</h2>"
            "<div class='card' style='border-left:4px solid #e8b84b'>"
            f"<div><b>{_esc(interaction_summary_text(_ir))}</b> · 记录时间 {_esc(_ir.get('updated_at') or _ir.get('created_at') or '—')}</div>"
            f"<p class='muted' style='margin:6px 0'>{_esc(_irs.get('verdict') or '')}</p>"
            f"<table><tr><th>层级</th><th>已测</th><th>异常</th><th>待复核</th></tr>{_layer_rows}</table>"
            f"<div style='margin-top:10px'><b>异常项</b>{_ab_html}</div>"
            + (f"<div style='margin-top:8px'><b>观察备注：</b><div style='white-space:pre-wrap'>{_esc(_ir_note)}</div></div>" if _ir_note else "")
            + "<p class='muted' style='margin-top:8px'>互动记录只描述现场观察到的线索，不参与模型评分；需结合原始音视频、检测台与同曲鉴定复核，不能仅凭互动记录公开指控。</p>"
            "</div>"
        )
    # ---- v1.33 真假切换分段与双版本独立复检 ----
    _sr = r.get("segment_review") if isinstance(r.get("segment_review"), dict) else {}
    segment_html = ""
    if _sr.get("version"):
        _seg_color = {"ai": "#ff7f6e", "live": "#38d6c4", "uncertain": "#e8b84b"}.get(_sr.get("tone") or "", "#8fa4b8")
        if _sr.get("mixed"):
            _seg_color = "#ffb454"
        _seg_rows = "".join(
            f"<tr><td class='mono'><b>{_esc(s.get('id'))}</b></td><td>{_esc(s.get('label'))}</td>"
            f"<td class='mono'>{_esc(s.get('start'))}–{_esc(s.get('end'))} s</td><td class='mono'>{_esc(s.get('duration'))} s</td>"
            f"<td class='mono'>{_esc(s.get('mean_p'))}% / {_esc(s.get('max_p'))}% / {_esc(s.get('min_p'))}%</td>"
            f"<td>{_esc(s.get('windows', '—'))}</td></tr>"
            for s in (_sr.get("segments") or []) if isinstance(s, dict)
        )
        _switches = "、".join(
            f"{_esc(e.get('time'))} s（{_esc(e.get('label'))}，±{_esc(e.get('uncertainty_s', 2))} s）"
            for e in (_sr.get("switch_events") or []) if isinstance(e, dict)
        ) or "无"
        _ver_rows = ""
        for _v in (_sr.get("versions") or []):
            if not isinstance(_v, dict):
                continue
            _view = _v.get("view") if isinstance(_v.get("view"), dict) else None
            _segs_txt = "、".join(
                f"{_esc(s.get('segment_id'))} {_esc(s.get('start'))}–{_esc(s.get('end'))} s"
                for s in (_v.get("segments") or []) if isinstance(s, dict)
            )
            if _view:
                _hl = ""
                for h in (_view.get("highlights") or []):
                    c = h.get("clip") if isinstance(h, dict) else None
                    if not isinstance(c, dict):
                        continue
                    links = []
                    if c.get("video_url"):
                        links.append(f"<a href='{_esc(c['video_url'])}' target='_blank' rel='noopener'>看视频切片</a>")
                        links.append(f"<a href='{_esc(c['video_url'])}&amp;download=1'>下载</a>")
                    if c.get("audio_url"):
                        links.append(f"<a href='{_esc(c['audio_url'])}' target='_blank' rel='noopener'>{'听音频切片' if c.get('is_video') else '听音频切片'}</a>")
                        links.append(f"<a href='{_esc(c['audio_url'])}&amp;download=1'>下载音频</a>")
                    _hl += f"<li><b>{_esc(h.get('title'))}</b>（{_esc(c.get('label'))}）：{' · '.join(links)}<br><span class='muted'>{_esc(h.get('detail'))}</span></li>"
                _view_html = (
                    f"<b>{_esc(_view.get('label'))}</b>：P(AI) <b>{_esc(_view.get('p_ai'))}%</b> · {_esc((_view.get('verdict') or {}).get('label'))}"
                    f" · 置信度 {_esc((_view.get('confidence') or {}).get('score'))}/100 · 拼接 {_esc(_view.get('segment_count'))} 段"
                    f" · <a href='{_esc(_view.get('report_url'))}' target='_blank' rel='noopener'>打开独立报告</a>"
                    f"<div class='muted'>{_esc(_view.get('summary'))}</div>"
                    + (f"<ul>{_hl}</ul>" if _hl else "")
                )
            else:
                _view_html = f"状态：{_esc(_v.get('status'))}" + (f"（{_esc(_v.get('error'))}）" if _v.get("error") else "")
            _ver_rows += (
                f"<tr><td><b>{_esc(_v.get('label'))}</b><br><span class='muted'>{_segs_txt}</span></td>"
                f"<td class='mono'>{_esc(_v.get('total_s'))} s / {_esc(_v.get('coverage_pct'))}%</td>"
                f"<td class='mono'>估算 {_esc(_v.get('estimate_p_ai_pct'))}%</td><td>{_view_html}</td></tr>"
            )
        segment_html = (
            f"<h2>真假切换分段审阅（v1.33）</h2>"
            f"<div class='card' style='border-left:4px solid {_seg_color}'>"
            f"<b>{_esc(_sr.get('label'))}</b>"
            f"<p>{_esc(_sr.get('summary'))}</p>"
            f"<p class='muted'>切换候选（{_esc(_sr.get('switch_count', 0))} 次）：{_switches}。分段依据 4.04 s 重叠窗、1 s 步长；边界不确定约 ±2 s，本模块不修改整片 P(AI)、置信度、判决或主证据链。</p></div>"
            + (f"<table><tr><th>段号</th><th>类型</th><th>区间</th><th>时长</th><th>均值 / 峰值 / 谷值</th><th>窗数</th></tr>{_seg_rows}</table>" if _seg_rows else "")
            + (f"<h2>双版本独立复检</h2><p class='muted'>两版均为「同类候选片段按原时间顺序拼接 → 重跑完整检测流程」的独立结果；可分别打开独立报告查看全部证据、模型与逐窗细节。低疑段不等于已证实真人真唱，拼接结果也不完全等同连续现场原声。</p><table><tr><th style='width:210px'>版本 / 来源片段</th><th style='width:110px'>拼接时长</th><th style='width:95px'>起始估算</th><th>独立复检结果与切片</th></tr>{_ver_rows}</table>" if _ver_rows else "")
            + ("<div class='card'><b>边界与局限</b><ul>" + "".join(f"<li>{_esc(x)}</li>" for x in (_sr.get("caveats") or [])) + "</ul></div>" if _sr.get("caveats") else "")
        )
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>声鉴取证报告 · {_esc(r.get('filename'))}</title>
<style>
body{{margin:0;background:#080c12;color:#dce7f3;font-family:"Microsoft YaHei UI","PingFang SC","Noto Sans SC",system-ui,sans-serif;line-height:1.7}}
.wrap{{max-width:1040px;margin:0 auto;padding:38px 30px 60px}}
header{{display:flex;justify-content:space-between;align-items:flex-start;border-bottom:1px solid #1d2a38;padding-bottom:18px;margin-bottom:24px}}
.brand{{font-size:22px;font-weight:800;letter-spacing:1px}} .brand span{{color:#38d6c4}}
.muted{{color:#8194a8;font-size:12.5px}} .mono{{font-family:Consolas,"JetBrains Mono",monospace}}
.clip-ref{{margin-top:5px;font-size:12px;color:#8fb4d6;line-height:1.7}} .clip-ref a{{color:#4f9cff;text-decoration:underline;text-underline-offset:2px}}
.hero{{border:1px solid #223244;background:linear-gradient(135deg,#0f1823,#0b1119);border-radius:16px;padding:26px 28px;margin-bottom:22px}}
.score{{font-size:58px;font-weight:900;color:{color};line-height:1.1}} .label{{display:inline-block;background:{color}22;color:{color};border:1px solid {color}66;border-radius:99px;padding:4px 14px;font-weight:700;margin:8px 0}}
h2{{font-size:17px;margin:28px 0 12px;border-left:3px solid #38d6c4;padding-left:10px}}
table{{width:100%;border-collapse:collapse;font-size:13px}} th,td{{text-align:left;border-bottom:1px solid #1b2836;padding:9px 8px;vertical-align:top}} th{{color:#8da2b8;font-weight:600;background:#0c141d}}
.metrics{{margin-top:6px;display:flex;flex-wrap:wrap;gap:6px 14px}} .metrics span{{font-size:12px;color:#aab9c9}} .metrics i{{font-style:normal;color:#6f8398}}
ul{{margin:6px 0;padding-left:20px}} li{{margin-bottom:7px}}
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:12px}} .card{{border:1px solid #223244;border-radius:12px;padding:14px 16px;background:#0c141d;margin:10px 0}}
.score-sm{{font-size:34px;font-weight:900;line-height:1.15;margin-top:2px}} .tag{{display:inline-block;border:1px solid #2c4258;border-radius:99px;padding:2px 9px;font-size:12px;margin:2px 4px 2px 0}}
.bar{{height:7px;background:#1a2836;border-radius:99px;overflow:hidden;margin:4px 0}} .bar i{{display:block;height:100%;background:linear-gradient(90deg,#38d6c4,#ff7c7c)}}
.ev{{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:10px}} .ev .box{{border:1px solid #223244;border-radius:12px;padding:12px 14px;background:#0c141d}}
.foot{{margin-top:34px;padding-top:14px;border-top:1px solid #1b2836;font-size:12px;color:#70849a}}
@media (max-width:760px){{.grid2,.ev{{grid-template-columns:1fr}}}}
@media print{{body{{background:#fff;color:#111}} .hero{{background:#f7f8fa}} h2{{border-color:#333}} th{{background:#eee;color:#111}} .muted,.metrics span,.foot{{color:#555}} .wrap{{padding:0}} .card,.ev .box{{background:#fafafa}}}}
</style></head><body><div class="wrap">
<header><div><div class="brand">声鉴 <span>VoiceTrace</span></div><div class="muted">多模型音视频取证报告 · 音轨 + 修音 + 画面 AI + 声画一致性 · 统计性判断，不等同于司法鉴定</div></div>
<div class="muted" style="text-align:right">报告编号 {_esc(job_id)}<br>{_esc(r.get('created_at'))}</div></header>
<div class="hero"><div class="muted">文件 {_esc(r.get('filename'))} · 时长 {_esc(r.get('audio',{}).get('duration'))} s · {_esc(r.get('content',{}).get('type_label'))}</div>
<div class="score">{score_html}</div><div class="label">{_esc(v.get('label'))}</div>
<div style="font-weight:600;margin:6px 0 4px">{_esc(ex.get('why_title'))}</div><div>{_esc(ex.get('summary'))}</div>
<div class="muted" style="margin-top:10px">置信度 {_esc(sc.get('confidence',{}).get('score'))} / 100（{_esc(sc.get('confidence',{}).get('label'))}） · 模型分歧 {_esc(sc.get('model_spread_pct'))} 个百分点 · 分析耗时 {_esc(r.get('elapsed_seconds'))} s · 引擎 {_esc(r.get('engine',{}).get('gpu'))}</div>{conf_line}{trace_line}{av_adj_line}{consensus_line}</div>
{acapella_html}
{tactical_html}
{interaction_html}
{segment_html}
{clip_groups_html}
<h2>支持「疑似 AI」的证据</h2><p class="muted">每条证据均绑定对应的原始时间范围与证据切片：视频任务可下载带原画面与原声的 MP4 切片、独立音频切片与关键帧；纯音频任务提供 MP3 切片。切片按需从原始文件截取（1–15 s），首次点击可能等待 1–3 秒；相同/近似窗口的共享切片已归纳到上方「证据切片归纳」，每条证据下方只标组号与共用条数。</p><ul>{reasons_ai or '<li>无</li>'}</ul>
<h2>支持「真人 / 自然演唱」的线索（旁证，非定性）</h2><ul>{reasons_real or '<li>无</li>'}</ul>{reasons_observations}
<h2>多模型独立判别</h2><table><tr><th>模型</th><th>AI 概率</th><th>平均得分</th><th>阈值</th><th>判决</th><th>耗时</th></tr>{rows_models}</table>
{dual_view_html}
<p class="muted">融合公式：{_esc(ex.get('formula',''))}；权重：{_esc(json.dumps(sc.get('weights',{}), ensure_ascii=False))}</p>
{f'<h2>逐窗口证据表（{len(timeline)} 窗 · 4.04 s 窗）</h2><table><tr><th>#</th><th>时间窗</th><th>融合 P(AI)</th><th>融合 logit</th>{model_heads}<th>标记</th></tr>{rows_windows}</table><p class="muted">融合 logit = logit(融合 P(AI))，&gt;0 倾向 AI；模型原始 logit 可在 JSON 报告与网页结果页查看。</p>' if rows_windows else ''}
{pitch_html}
{physiology_html}
{articulation_html}
{environment_html}
{prosody_html}
{expression_html}
{prosody_expr_html}
{affect_html}
{oral_html}
{prep_html}
{tech_html}
{cons_html}
{breath_html}
{mic_html}
{hj_html}
{stage_html}
{mv_html}
{ss_html}
{accent_html}
{mechanical_html}
<h2>多维取证证据矩阵</h2><table><tr><th style="width:150px">维度</th><th>实测与解释</th><th style="width:90px">AI/异常倾向</th></tr>{rows_dims}</table>
<p class="muted">声学维度分数越高越偏 AI；声画跨模态一致性的分数越高表示口型/表情与声音越不一致（仅作辅助，置信度足够时对综合分做上限 ±0.40 logit 的保守调整）。</p>
{f'<h2>法证频谱图</h2><img src="{spec_url}" style="width:100%;border:1px solid #1e2c3b;border-radius:12px">' if spec_url else ''}
{visual_html}
{av_html}
<h2>局限与使用边界</h2><ul>{limits}</ul>
<h2>模型依据</h2>{model_notes}
<div class="foot">本报告由 声鉴 VoiceTrace 自动生成；评分是概率性取证判断，不能单独作为法律、人事或处罚依据。清唱/无伴奏只说明没有伴奏掩蔽，不等于真唱：部分 AI 可以生成干声、去除伴奏或重新渲染人声，请勿把清唱当作真人证据。AASIST4 与 Spectra-AASIST3 权重采用 CC BY-NC 4.0，仅限非商业用途；画面检测模型 Smaug（Apache-2.0）与 CommunityForensics（MIT）请遵循各自上游条款。视频画面检测只判断画面是否 AI 生成；声画一致性仅在检出稳定人脸时分析 2D 关键点与声音的时序耦合，不是唇语识别，不做换脸或身份认定，也不单凭声画不一致断言 AI 假唱。</div>
</div></body></html>"""


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host=HOST, port=PORT, log_level="info")