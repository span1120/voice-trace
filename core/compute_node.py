"""声鉴 VoiceTrace · 无界面算力节点（独立 API 服务）。

设计目标：带 NVIDIA 显卡的电脑可以只部署本文件 + core + 模型下载脚本，不启动主软件
（app.py / Web 前端），就能把本机 GPU 算力以 API 方式提供给一台或多台 VoiceTrace 使用，
替代低配电脑的本机算力。

安全与边界：
- 除 /healthz 外全部接口要求 `Authorization: Bearer <API Key>`；Key 由环境变量、
  --api-key 或自动生成并保存到 data/compute_node_key.txt。
- 单卡串行队列，避免并发爆显存；超限返回 503。
- 上传文件存入 data/compute_node/jobs/<id>/，默认 24 小时自动清理；接受方取回结果后
  会调用 DELETE 主动清理（失败也会被保留策略清理）。
- 实时麦克风需要流式逐窗打分，本节点不提供；远程模式请使用文件检测 / 同曲鉴定。
- 模型权重许可仍受各上游限制（见 MODELS.md / THIRD_PARTY_NOTICES.md，当前组合仅限非商业）。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import socket
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse

from .config import (
    APP_NAME,
    APP_VERSION,
    DATA_DIR,
    FFMPEG_CANDIDATES,
    MAX_DURATION,
    MAX_UPLOAD_MB as DEFAULT_MAX_UPLOAD_MB,
)
from .same_song import MAX_COMPARE_SECONDS, SameSongError
from .same_song_mix import SAME_MIX_ARTIFACT_NAMES
from .same_song_runner import run_same_song_compare

log = logging.getLogger("voicetrace.compute_node")

COMPUTE_API_VERSION = 1
SUPPORTED_ARTIFACTS = ("spectrogram.png", "visual_contact.png", "av_sync.png")
SAME_CONDITION_KEYS = {"same_device", "same_environment", "same_processing", "body_state_changed", "emotion_changed", "long_gap"}
KEY_FILENAME = "compute_node_key.txt"
JOB_ID_RE = re.compile(r"[a-f0-9]{6,20}")
EXT_RE = re.compile(r"\.[a-z0-9]{1,6}")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def resolve_api_key(explicit: str | None = None, key_file: str | Path | None = None) -> str:
    """解析节点 API Key：显式参数 > 环境变量 VOICETRACE_COMPUTE_KEY > 本地持久化文件 > 自动生成。"""
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    env = (os.environ.get("VOICETRACE_COMPUTE_KEY") or "").strip()
    if env:
        return env
    kf = Path(key_file) if key_file else (DATA_DIR / KEY_FILENAME)
    try:
        if kf.exists():
            saved = kf.read_text(encoding="utf-8").strip()
            if saved:
                return saved
        kf.parent.mkdir(parents=True, exist_ok=True)
        key = "vtc_" + secrets.token_urlsafe(24)
        kf.write_text(key + "\n", encoding="utf-8")
        try:
            os.chmod(kf, 0o600)
        except Exception:
            pass
        return key
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"无法读取或自动生成算力节点 API Key（{kf}）：{e}") from e


def _safe_name(filename: str, fallback: str = "upload.bin") -> str:
    name = Path(filename or fallback).name
    cleaned = re.sub(r"[^\w\u4e00-\u9fff.\-]+", "_", name)[-80:]
    return cleaned or fallback


def _safe_ext(filename: str) -> str:
    ext = Path(filename or "").suffix.lower()
    return ext if EXT_RE.fullmatch(ext) else ".bin"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024 * 4)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def _vision_status() -> dict[str, Any]:
    try:
        from .vision import VISION_MANAGER
        st = VISION_MANAGER.status()
        models = st.get("models") if isinstance(st.get("models"), dict) else {}
        # 不把节点本机文件路径暴露给远程调用方，只返回是否就绪
        return {
            "available": bool(st.get("available")),
            "loaded": st.get("loaded") or [],
            "errors": st.get("errors") or {},
            "device": st.get("device") or "",
            "models": {k: bool((v or {}).get("exists")) for k, v in models.items()},
        }
    except Exception as e:  # noqa: BLE001
        return {"available": False, "loaded": [], "errors": {"import": str(e)}}


def _av_status() -> dict[str, Any]:
    try:
        from . import av_sync as avm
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


def _parse_conditions(raw: str | dict[str, Any] | None) -> dict[str, bool]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        try:
            obj = json.loads(raw)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, f"conditions 不是合法 JSON：{e}") from e
    else:
        obj = raw
    if not isinstance(obj, dict):
        raise HTTPException(400, "conditions 必须是 JSON 对象")
    out: dict[str, bool] = {}
    for k, v in obj.items():
        if k not in SAME_CONDITION_KEYS:
            continue
        if not isinstance(v, bool):
            raise HTTPException(400, f"conditions.{k} 只能是 true / false")
        out[k] = v
    return out


def create_node_app(
    *,
    api_key: str | None = None,
    data_dir: str | Path | None = None,
    node_name: str | None = None,
    manager: Any = None,
    file_runner: Callable[..., dict[str, Any]] | None = None,
    same_song_runner: Callable[[dict[str, Any], Callable[[dict[str, Any]], None]], dict[str, Any]] | None = None,
    enable_warmup: bool = True,
    max_queue: int | None = None,
    retention_hours: float | None = None,
    max_upload_mb: int | None = None,
) -> FastAPI:
    """创建算力节点 FastAPI 应用（可注入 manager / runner 用于测试）。"""
    key = resolve_api_key(api_key)
    root = Path(data_dir or os.environ.get("VOICETRACE_COMPUTE_DATA_DIR") or (DATA_DIR / "compute_node"))
    jobs_dir = root / "jobs"
    jobs_dir.mkdir(parents=True, exist_ok=True)
    node_name = (node_name or os.environ.get("VOICETRACE_COMPUTE_NODE_NAME") or socket.gethostname()).strip() or "VoiceTrace-Node"
    max_queue_i = _env_int("VOICETRACE_COMPUTE_MAX_QUEUE", 8) if max_queue is None else int(max_queue)
    retention_h = _env_float("VOICETRACE_COMPUTE_RETENTION_HOURS", 24.0) if retention_hours is None else float(retention_hours)
    max_upload_mb_i = _env_int("VOICETRACE_COMPUTE_MAX_UPLOAD_MB", int(DEFAULT_MAX_UPLOAD_MB)) if max_upload_mb is None else int(max_upload_mb)
    max_upload_mb_i = max(1, max_upload_mb_i)
    max_upload_bytes = max_upload_mb_i * 1024 * 1024

    if manager is None:
        from .models import ModelManager
        manager = ModelManager()

    if file_runner is None:
        def _default_file_runner(source, workdir, filename, mode, emit, job_id, file_size):
            from .pipeline import process_file
            return process_file(source, workdir, filename, mode, manager, emit=emit, job_id=job_id, file_size=file_size)
        file_runner = _default_file_runner

    if same_song_runner is None:
        def _default_same_runner(st: dict[str, Any], emit: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
            return run_same_song_compare(
                same_id=st["id"], workdir=st["workdir"],
                src_a=st["source_a"], src_b=st["source_b"],
                filename_a=st["filename_a"], filename_b=st["filename_b"],
                file_size_a=st["file_size_a"], file_size_b=st["file_size_b"],
                sha_a=st["sha256_a"], sha_b=st["sha256_b"],
                ext_a=st["ext_a"], ext_b=st["ext_b"],
                conditions=st.get("conditions") or {},
                emit=emit, created_ts=st.get("created_at"),
            )
        same_song_runner = _default_same_runner

    state_lock = threading.RLock()
    gpu_slot = threading.BoundedSemaphore(1)
    stop_evt = threading.Event()
    jobs: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ #
    # 事件与任务
    # ------------------------------------------------------------------ #
    def _append_event(job_id: str, ev: dict[str, Any]) -> None:
        if not isinstance(ev, dict):
            return
        clean = dict(ev)
        # 结果本体不进入事件流（由 /result 单独取），避免轮询响应过大
        if clean.get("type") == "result":
            clean = {"type": "progress", "stage": "done", "pct": 100, "label": "完成"}
        clean.setdefault("ts", time.time())
        with state_lock:
            st = jobs.get(job_id)
            if not st:
                return
            lst = st.setdefault("events", [])
            lst.append(clean)
            if len(lst) > 800:
                del lst[: len(lst) - 800]

    def _run_file_job(job_id: str) -> None:
        with state_lock:
            st = jobs.get(job_id)
        if not st:
            return
        workdir = Path(st["workdir"])
        source = Path(st["source"])
        try:
            with gpu_slot:
                with state_lock:
                    st["status"] = "running"
                    st["started_at"] = time.time()
                emit = lambda ev: _append_event(job_id, ev)
                res = file_runner(source, workdir, st["filename"], st["mode"], emit, job_id, st["file_size"])
                rp = workdir / "result.json"
                if not rp.exists() and isinstance(res, dict):
                    tmp = workdir / "result.json.tmp"
                    tmp.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
                    os.replace(tmp, rp)
                with state_lock:
                    st["result"] = res
                    st["status"] = "done"
                    st["finished_at"] = time.time()
                _append_event(job_id, {"type": "progress", "stage": "done", "pct": 100, "label": "完成"})
        except Exception as e:  # noqa: BLE001
            log.exception("compute node job %s failed", job_id)
            with state_lock:
                st["status"] = "error"
                st["error"] = f"{type(e).__name__}: {e}"
                st["finished_at"] = time.time()
            _append_event(job_id, {"type": "error", "message": st["error"]})

    def _run_same_job(job_id: str) -> None:
        with state_lock:
            st = jobs.get(job_id)
        if not st:
            return
        try:
            with gpu_slot:
                with state_lock:
                    st["status"] = "running"
                    st["started_at"] = time.time()
                emit = lambda ev: _append_event(job_id, ev)
                res = same_song_runner(st, emit)
                rp = Path(st["workdir"]) / "result.json"
                if not rp.exists() and isinstance(res, dict):
                    tmp = rp.with_name("result.json.tmp")
                    tmp.write_text(json.dumps(res, ensure_ascii=False), encoding="utf-8")
                    os.replace(tmp, rp)
                with state_lock:
                    st["result"] = res
                    st["status"] = "done"
                    st["finished_at"] = time.time()
                _append_event(job_id, {"type": "progress", "stage": "done", "pct": 100, "label": "同曲鉴定完成"})
        except SameSongError as e:
            log.warning("compute node same-song %s rejected: %s", job_id, e)
            with state_lock:
                st["status"] = "error"
                st["error"] = str(e)
                st["finished_at"] = time.time()
            _append_event(job_id, {"type": "error", "message": str(e)})
        except Exception as e:  # noqa: BLE001
            log.exception("compute node same-song %s failed", job_id)
            with state_lock:
                st["status"] = "error"
                st["error"] = f"{type(e).__name__}: {e}"
                st["finished_at"] = time.time()
            _append_event(job_id, {"type": "error", "message": st["error"]})

    # ------------------------------------------------------------------ #
    # 鉴权与查询辅助
    # ------------------------------------------------------------------ #
    def _require_auth(authorization: str | None = Header(default=None, alias="Authorization")) -> None:
        if not authorization:
            raise HTTPException(401, "需要 Authorization: Bearer <API Key>", headers={"WWW-Authenticate": "Bearer"})
        parts = authorization.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            raise HTTPException(401, "Authorization 头格式应为 Bearer <API Key>", headers={"WWW-Authenticate": "Bearer"})
        token = parts[1].strip()
        if not hmac.compare_digest(token, key):
            raise HTTPException(401, "API Key 不正确", headers={"WWW-Authenticate": "Bearer"})

    auth = Depends(_require_auth)

    def _validate_job_id(job_id: str) -> str:
        if not JOB_ID_RE.fullmatch(job_id or ""):
            raise HTTPException(400, "invalid job id")
        return job_id

    def _get_state(job_id: str) -> dict[str, Any]:
        _validate_job_id(job_id)
        with state_lock:
            st = jobs.get(job_id)
        if st:
            return st
        wd = jobs_dir / job_id
        rp = wd / "result.json"
        if rp.exists():
            kind = "file"
            try:
                r = json.loads(rp.read_text(encoding="utf-8"))
                if isinstance(r, dict) and r.get("job_id") is None and r.get("reproduction_score") is not None:
                    kind = "same_song"
            except Exception:
                pass
            return {"id": job_id, "kind": kind, "status": "done", "workdir": str(wd), "events": [],
                    "created_at": rp.stat().st_mtime, "from_disk": True}
        raise HTTPException(404, "任务不存在或已过期清理")

    def _artifact_names_for(workdir: Path, kind: str = "file") -> list[str]:
        out = []
        if kind != "file":
            # v1.22：同曲鉴定回传拼合试听/人声/伴奏/反相差异 MP3（文件位于 compare/ 下）
            for name in SAME_MIX_ARTIFACT_NAMES:
                try:
                    p = workdir / "compare" / name
                    if p.exists() and p.stat().st_size > 1000:
                        out.append(name)
                except Exception:
                    pass
            return out
        for name in SUPPORTED_ARTIFACTS:
            try:
                p = workdir / name
                if p.exists() and p.stat().st_size > 0:
                    out.append(name)
            except Exception:
                pass
        return out

    def _status_payload(st: dict[str, Any]) -> dict[str, Any]:
        with state_lock:
            events = list(st.get("events") or [])
        wd = Path(st["workdir"])
        started, finished = st.get("started_at"), st.get("finished_at")
        elapsed = round(float(finished) - float(started), 2) if started and finished else None
        kind = st.get("kind") or "file"
        payload: dict[str, Any] = {
            "id": st["id"], "kind": kind, "status": st.get("status"),
            "error": st.get("error"), "events": events,
            "filename": st.get("filename"), "mode": st.get("mode"), "file_size": st.get("file_size"),
            "filename_a": st.get("filename_a"), "filename_b": st.get("filename_b"),
            "file_size_a": st.get("file_size_a"), "file_size_b": st.get("file_size_b"),
            "node_name": node_name, "version": APP_VERSION,
            "created_at": st.get("created_at"), "started_at": started, "finished_at": finished,
            "elapsed_seconds": elapsed,
            "artifact_names": _artifact_names_for(wd, "file" if kind == "file" else "same_song"),
        }
        return payload

    def _read_result(st: dict[str, Any]) -> dict[str, Any]:
        with state_lock:
            if st.get("result") is not None and st.get("status") == "done":
                return st["result"]
            status = st.get("status")
        rp = Path(st["workdir"]) / "result.json"
        if rp.exists():
            try:
                return json.loads(rp.read_text(encoding="utf-8"))
            except Exception as e:  # noqa: BLE001
                raise HTTPException(500, f"节点结果文件损坏：{e}") from e
        if status in ("queued", "running"):
            raise HTTPException(409, "结果尚未生成（任务进行中）")
        if status == "error":
            raise HTTPException(409, f"任务失败：{st.get('error') or '未知错误'}")
        raise HTTPException(404, "结果不存在")

    def _active_counts() -> tuple[int, int]:
        with state_lock:
            active = sum(1 for x in jobs.values() if x.get("status") == "running")
            queued = sum(1 for x in jobs.values() if x.get("status") == "queued")
        return active, queued

    async def _save_upload(upload: UploadFile, dest: Path) -> tuple[int, str]:
        dest.parent.mkdir(parents=True, exist_ok=True)
        total = 0
        h = hashlib.sha256()
        with open(dest, "wb") as f:
            while True:
                chunk = await upload.read(1024 * 1024 * 2)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_upload_bytes:
                    raise HTTPException(413, f"文件超过节点上限 {max_upload_mb_i} MB")
                h.update(chunk)
                f.write(chunk)
        return total, h.hexdigest()

    # ------------------------------------------------------------------ #
    # 预热与过期清理
    # ------------------------------------------------------------------ #
    def _warm() -> None:
        try:
            if hasattr(manager, "warmup"):
                manager.warmup(["aasist4", "spectra", "audioset", "wavlm_sv"])
            try:
                from .singing import sofia_ready, _load_sofia
                if sofia_ready():
                    _load_sofia(manager)
                    log.info("SOFIA-RawNet2 已预热")
            except Exception as e:  # noqa: BLE001
                log.warning("SOFIA warmup failed: %s", e)
            try:
                from .vision import VISION_MANAGER
                VISION_MANAGER.warmup()
                log.info("vision warmup: %s", VISION_MANAGER.status())
            except Exception as e:  # noqa: BLE001
                log.warning("vision warmup failed: %s", e)
            if hasattr(manager, "status"):
                log.info("warmup status: %s", manager.status())
        except Exception as e:  # noqa: BLE001
            log.warning("node warmup failed: %s", e)

    def _cleanup_once() -> int:
        if retention_h <= 0:
            return 0
        cutoff = time.time() - retention_h * 3600.0
        removed = 0
        try:
            dirs = list(jobs_dir.iterdir())
        except Exception:
            return 0
        for p in dirs:
            if not p.is_dir():
                continue
            with state_lock:
                st = jobs.get(p.name)
                if st and st.get("status") in ("queued", "running"):
                    continue
            try:
                if p.stat().st_mtime >= cutoff:
                    continue
                shutil.rmtree(p, ignore_errors=True)
                with state_lock:
                    jobs.pop(p.name, None)
                removed += 1
            except Exception as e:  # noqa: BLE001
                log.warning("cleanup %s failed: %s", p, e)
        return removed

    def _cleanup_loop() -> None:
        while not stop_evt.wait(300):
            try:
                n = _cleanup_once()
                if n:
                    log.info("compute node retention cleanup removed %d jobs (keep %sh)", n, retention_h)
            except Exception as e:  # noqa: BLE001
                log.warning("compute node cleanup failed: %s", e)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        jobs_dir.mkdir(parents=True, exist_ok=True)
        if enable_warmup:
            threading.Thread(target=_warm, daemon=True, name="vt-node-warmup").start()
        if retention_h > 0:
            try:
                _cleanup_once()
            except Exception as e:  # noqa: BLE001
                log.warning("startup cleanup failed: %s", e)
            threading.Thread(target=_cleanup_loop, daemon=True, name="vt-node-cleanup").start()
        log.info("compute node %s ready on data=%s (queue_max=%s retention=%sh upload=%sMB remote_api=1)",
                 node_name, root, max_queue_i, retention_h, max_upload_mb_i)
        yield
        stop_evt.set()

    app = FastAPI(
        title=f"{APP_NAME} 算力节点",
        version=APP_VERSION,
        description="VoiceTrace 无界面算力节点 API（Bearer API Key）",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )

    # ------------------------------------------------------------------ #
    # 路由
    # ------------------------------------------------------------------ #
    @app.get("/healthz")
    def healthz():
        return {"ok": True, "service": "voicetrace-compute-node", "version": APP_VERSION}

    @app.get("/api/v1/compute/health", dependencies=[auth])
    def compute_health():
        st = manager.status() if hasattr(manager, "status") else {"device": "unknown", "gpu": "unknown", "loaded": [], "files_ready": {}}
        vram = manager.vram_info() if hasattr(manager, "vram_info") else {}
        ff_ok = any(Path(p).exists() for p in FFMPEG_CANDIDATES) or bool(shutil.which("ffmpeg"))
        files_ready = st.get("files_ready") or {}
        active, queued = _active_counts()
        return {
            "ok": True,
            "service": "VoiceTrace Compute Node",
            "api_version": COMPUTE_API_VERSION,
            "name": APP_NAME,
            "version": APP_VERSION,
            "node_name": node_name,
            "device": st.get("device"),
            "gpu": st.get("gpu"),
            "vram": vram,
            "ffmpeg": ff_ok,
            "models": st,
            "ready": bool(files_ready.get("aasist4") and files_ready.get("spectra")),
            "vision": _vision_status(),
            "av_sync": _av_status(),
            "same_song": {"available": True, "max_seconds": float(MAX_COMPARE_SECONDS)},
            "queue": {"active": active, "queued": queued, "max_queue": max_queue_i},
            "limits": {"max_upload_mb": max_upload_mb_i, "max_duration_sec": MAX_DURATION},
            "capabilities": {
                "file_analysis": True,
                "same_song": True,
                "realtime_mic": False,
                "artifacts": list(SUPPORTED_ARTIFACTS),
            },
            "retention_hours": retention_h,
            "server_time": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        }

    @app.post("/api/v1/compute/jobs", dependencies=[auth])
    async def create_job(file: UploadFile = File(...), mode: str = Form("auto")):
        mode = mode if mode in ("auto", "speech", "song") else "auto"
        if max_queue_i > 0:
            active, queued = _active_counts()
            if active + queued >= max_queue_i:
                raise HTTPException(503, f"算力节点排队已满（最多 {max_queue_i} 个任务），请稍后再试")
        job_id = uuid.uuid4().hex[:12]
        workdir = jobs_dir / job_id
        workdir.mkdir(parents=True, exist_ok=True)
        original = file.filename or "upload.bin"
        safe = _safe_name(original)
        ext = _safe_ext(original)
        source = workdir / ("source" + ext)
        try:
            total, _sha = await _save_upload(file, source)
        except HTTPException:
            shutil.rmtree(workdir, ignore_errors=True)
            raise
        except Exception as e:  # noqa: BLE001
            shutil.rmtree(workdir, ignore_errors=True)
            raise HTTPException(500, f"保存上传文件失败：{e}") from e
        if total <= 0:
            shutil.rmtree(workdir, ignore_errors=True)
            raise HTTPException(400, "空文件")
        st = {
            "id": job_id, "kind": "file", "status": "queued", "created_at": time.time(),
            "filename": safe, "original_filename": original, "mode": mode, "file_size": total,
            "workdir": str(workdir), "source": str(source), "events": [],
        }
        with state_lock:
            jobs[job_id] = st
        threading.Thread(target=_run_file_job, args=(job_id,), daemon=True, name=f"node-job-{job_id}").start()
        return {"job_id": job_id, "status": "queued", "filename": safe, "mode": mode,
                "file_size": total, "node_name": node_name, "version": APP_VERSION}

    @app.post("/api/v1/compute/same-song", dependencies=[auth])
    async def create_same_song(file_a: UploadFile = File(...), file_b: UploadFile = File(...), conditions: str = Form("")):
        if max_queue_i > 0:
            active, queued = _active_counts()
            if active + queued >= max_queue_i:
                raise HTTPException(503, f"算力节点排队已满（最多 {max_queue_i} 个任务），请稍后再试")
        cond = _parse_conditions(conditions)
        same_id = uuid.uuid4().hex[:12]
        workdir = jobs_dir / same_id
        (workdir / "a").mkdir(parents=True, exist_ok=True)
        (workdir / "b").mkdir(parents=True, exist_ok=True)
        orig_a = file_a.filename or "upload_a.bin"
        orig_b = file_b.filename or "upload_b.bin"
        safe_a, safe_b = _safe_name(orig_a, "upload_a.bin"), _safe_name(orig_b, "upload_b.bin")
        ext_a, ext_b = _safe_ext(orig_a), _safe_ext(orig_b)
        dest_a, dest_b = workdir / "a" / ("source" + ext_a), workdir / "b" / ("source" + ext_b)
        try:
            size_a, sha_a = await _save_upload(file_a, dest_a)
            size_b, sha_b = await _save_upload(file_b, dest_b)
        except HTTPException:
            shutil.rmtree(workdir, ignore_errors=True)
            raise
        except Exception as e:  # noqa: BLE001
            shutil.rmtree(workdir, ignore_errors=True)
            raise HTTPException(500, f"保存上传文件失败：{e}") from e
        if size_a <= 0 or size_b <= 0:
            shutil.rmtree(workdir, ignore_errors=True)
            raise HTTPException(400, "A 段或 B 段为空文件")
        st = {
            "id": same_id, "kind": "same_song", "status": "queued", "created_at": time.time(),
            "workdir": str(workdir), "source_a": str(dest_a), "source_b": str(dest_b),
            "filename_a": safe_a, "filename_b": safe_b, "file_size_a": size_a, "file_size_b": size_b,
            "sha256_a": sha_a, "sha256_b": sha_b, "ext_a": ext_a, "ext_b": ext_b,
            "conditions": cond, "events": [],
        }
        with state_lock:
            jobs[same_id] = st
        threading.Thread(target=_run_same_job, args=(same_id,), daemon=True, name=f"node-same-{same_id}").start()
        return {"same_id": same_id, "status": "queued", "filename_a": safe_a, "filename_b": safe_b,
                "file_size_a": size_a, "file_size_b": size_b, "node_name": node_name, "version": APP_VERSION}

    @app.get("/api/v1/compute/jobs/{job_id}", dependencies=[auth])
    def job_status(job_id: str):
        return _status_payload(_get_state(job_id))

    @app.get("/api/v1/compute/jobs/{job_id}/result", dependencies=[auth])
    def job_result(job_id: str):
        return _read_result(_get_state(job_id))

    @app.get("/api/v1/compute/jobs/{job_id}/artifacts/{name}", dependencies=[auth])
    def job_artifact(job_id: str, name: str):
        _validate_job_id(job_id)
        if name not in SUPPORTED_ARTIFACTS:
            raise HTTPException(404, "不支持的产物")
        p = jobs_dir / job_id / name
        if not p.exists() or p.stat().st_size <= 0:
            raise HTTPException(404, "产物不存在")
        return FileResponse(str(p), media_type="image/png", headers={"Cache-Control": "private, max-age=600"})

    @app.delete("/api/v1/compute/jobs/{job_id}", dependencies=[auth])
    def delete_job(job_id: str):
        _validate_job_id(job_id)
        with state_lock:
            st = jobs.get(job_id)
            if st and st.get("status") in ("queued", "running"):
                raise HTTPException(409, "任务正在排队或运行，完成后才能清理")
            jobs.pop(job_id, None)
        wd = jobs_dir / job_id
        if wd.exists():
            shutil.rmtree(wd, ignore_errors=True)
        return {"ok": True}

    @app.get("/api/v1/compute/same-song/{same_id}", dependencies=[auth])
    def same_song_status(same_id: str):
        st = _get_state(same_id)
        if st.get("kind") != "same_song":
            raise HTTPException(404, "同曲鉴定任务不存在")
        return _status_payload(st)

    @app.get("/api/v1/compute/same-song/{same_id}/artifacts/{name}", dependencies=[auth])
    def same_song_artifact(same_id: str, name: str):
        """同曲鉴定拼合试听/分轨 MP3 产物（v1.22+）。"""
        st = _get_state(same_id)
        if st.get("kind") != "same_song":
            raise HTTPException(404, "同曲鉴定任务不存在")
        if name not in SAME_MIX_ARTIFACT_NAMES:
            raise HTTPException(404, "不支持的同曲分轨产物")
        p = Path(st["workdir"]) / "compare" / name
        if not p.exists() or p.stat().st_size <= 1000:
            raise HTTPException(404, "同曲分轨产物不存在")
        return FileResponse(str(p), media_type="audio/mpeg", headers={"Cache-Control": "private, max-age=600"})

    @app.get("/api/v1/compute/same-song/{same_id}/result", dependencies=[auth])
    def same_song_result(same_id: str):
        st = _get_state(same_id)
        if st.get("kind") != "same_song":
            raise HTTPException(404, "同曲鉴定任务不存在")
        return _read_result(st)

    @app.delete("/api/v1/compute/same-song/{same_id}", dependencies=[auth])
    def same_song_delete(same_id: str):
        st = _get_state(same_id)
        if st.get("kind") != "same_song":
            raise HTTPException(404, "同曲鉴定任务不存在")
        return delete_job(same_id)

    # 供测试与管理脚本读取的属性（不暴露给 HTTP）
    app.state.compute_node = {
        "api_key": key,
        "data_dir": str(root),
        "jobs_dir": str(jobs_dir),
        "node_name": node_name,
        "jobs": jobs,
        "manager": manager,
    }
    return app