"""VoiceTrace 可靠模型下载器（v1.32 重写）.

特点：
- 同时探测多个 Hugging Face 镜像，只使用真正可用、返回 HTTP 200/206 的镜像；
- 大文件按 8 MB 分块并发下载，每个分块单独落盘，断开后重跑可真正续传；
- 某个镜像失效、签名链接过期、限速或返回 404 时，自动切到其它镜像并重新解析；
- 校验文件总大小并把已确认文件尺寸写入 models/.download_manifest.json，
  重跑时可直接校验跳过，避免误把截断/损坏文件当成完整文件。

用法: python scripts/fast_download.py [group ...]
Groups: core, extra, vision, music, lite_review, all
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import os
import queue
import re
import shutil
import sys
import threading
import time
from pathlib import Path

import requests

# Windows 非中文代码页（如 CI 的 cp1252）下，日志里的中文可能触发 UnicodeEncodeError；
# 将现有 stdout/stderr 配置为遇到不可编码字符时替换，而不是中断下载或测试。
try:
    sys.stdout.reconfigure(errors="replace")
    sys.stderr.reconfigure(errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = ROOT / "models" / ".download_manifest.json"
USER_AGENT = "VoiceTrace-setup/1.32"


def _configured_mirrors() -> list[str]:
    raw = (os.environ.get("VOICETRACE_HF_MIRRORS") or os.environ.get("HF_ENDPOINT") or "").strip()
    out: list[str] = []
    for part in raw.split(","):
        m = part.strip().rstrip("/")
        if m and m not in out:
            out.append(m)
    for m in (
        "https://hf-mirror.com",
        "https://hf-mirror.net",
        "https://aifasthub.com",
        "https://huggingface.co",
    ):
        if m not in out:
            out.append(m)
    return out


MIRRORS = _configured_mirrors()
CHUNK = 8 * 1024 * 1024
WORKERS = max(1, min(16, int(os.environ.get("VOICETRACE_DL_WORKERS", "10") or "10")))
SMALL_LIMIT = 4 * 1024 * 1024
MAX_RETRIES = int(os.environ.get("VOICETRACE_DL_RETRIES", "40") or "40")
PROBE_TIMEOUT = (4, 8)
READ_TIMEOUT = (10, 60)

GROUPS = {
    "core": [
        ("lab260/AASIST4", "models/AASIST4",
         ["model.py", "config.json", "preprocessor_config.json", "README.md", "model.safetensors"]),
        ("lab260/Spectra-AASIST3", "models/Spectra-AASIST3",
         ["model.py", "config.json", "model.safetensors", "README.md", "implementation-notes.md"]),
        ("facebook/wav2vec2-xls-r-300m", "models/Spectra-AASIST3/_xlsr", ["config.json"]),
    ],
    "extra": [
        ("MattyB95/AST-ASVspoof5-Synthetic-Voice-Detection", "models/AST-ASVspoof5",
         ["config.json", "preprocessor_config.json", "model.safetensors"]),
        ("MIT/ast-finetuned-audioset-10-10-0.4593", "models/AST-AudioSet",
         ["config.json", "preprocessor_config.json", "model.safetensors"]),
        ("microsoft/wavlm-base-plus-sv", "models/wavlm-base-plus-sv",
         ["config.json", "preprocessor_config.json", "pytorch_model.bin"]),
    ],
    "vision": [
        ("abacusai/Smaug-AI-Image-Detector", "models/Smaug-AI-Image-Detector",
         ["config.json", "config_sentence_transformers.json", "modules.json", "model.safetensors",
          "processor_config.json", "sentence_bert_config.json", "smaug_image_detect.py",
          "tokenizer.json", "tokenizer_config.json", "chat_template.jinja",
          "1_Pooling/config.json", "2_Normalize/config.json", "3_Dense/config.json", "3_Dense/model.safetensors"]),
        ("buildborderless/CommunityForensics-DeepfakeDet-ViT", "models/CommunityForensics-DeepfakeDet-ViT",
         ["config.json", "preprocessor_config.json", "model.safetensors"]),
    ],
    "music": [
        ("AI-Music-Detection/ai_music_detection_large_60s", "models/AI-Music-Detection-AST60s",
         ["config.json", "model.safetensors"]),
    ],
    # 极速轻量版歌曲按需复核（内容识别 AST-AudioSet；完整版已在 extra 组下载过同一模型）
    "lite_review": [
        ("MIT/ast-finetuned-audioset-10-10-0.4593", "models/AST-AudioSet",
         ["config.json", "preprocessor_config.json", "model.safetensors"]),
    ],
}

print_lock = threading.Lock()


def log(msg: str) -> None:
    with print_lock:
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# v1.37 全局聚合进度（供安装器单一步骤展示多文件并行下载总进度）
# ---------------------------------------------------------------------------

_progress_lock = threading.Lock()
_progress = {
    "enabled": False,
    "total": 0,
    "done": 0,
    "files_total": 0,
    "files_done": 0,
    "last_emit": 0.0,
}


def reset_progress(enabled: bool | None = None) -> None:
    """重置聚合进度；enabled 省略时保留当前开关。"""
    with _progress_lock:
        if enabled is not None:
            _progress["enabled"] = bool(enabled)
        _progress["total"] = 0
        _progress["done"] = 0
        _progress["files_total"] = 0
        _progress["files_done"] = 0
        _progress["last_emit"] = 0.0


def _progress_emit(force: bool = False) -> None:
    line = ""
    with _progress_lock:
        if not _progress["enabled"]:
            return
        now = time.time()
        if not force and now - _progress["last_emit"] < 0.4:
            return
        _progress["last_emit"] = now
        done = int(_progress["done"])
        total = int(_progress["total"])
        if total > 0:
            done = min(done, total)
        line = (f"VT_PROGRESS {done} {total} "
                f"{int(_progress['files_done'])} {int(_progress['files_total'])}")
    # 独立打印，避免持锁做 I/O；带锁保证多线程不把一行拆开
    with print_lock:
        print(line, flush=True)


def _progress_register(size: int) -> None:
    if size <= 0:
        return
    with _progress_lock:
        _progress["total"] += int(size)
        _progress["files_total"] += 1
    _progress_emit()


def _progress_advance(n: int) -> None:
    if n <= 0:
        return
    with _progress_lock:
        _progress["done"] += int(n)
    _progress_emit()


def _progress_file_done() -> None:
    with _progress_lock:
        _progress["files_done"] += 1
    _progress_emit(force=True)


def url_for(repo: str, fn: str, mirror: str) -> str:
    return f"{mirror.rstrip('/')}/{repo}/resolve/main/{fn}"


def parse_content_range(value: str | None) -> tuple[int, int, int | None] | None:
    """解析 Content-Range: bytes start-end/total（total 可能是 *）。"""
    if not value:
        return None
    m = re.match(r"\s*bytes\s+(\d+)-(\d+)/(\d+|\*)\s*$", value)
    if not m:
        return None
    start, end = int(m.group(1)), int(m.group(2))
    total = None if m.group(3) == "*" else int(m.group(3))
    return start, end, total


def _request_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    h = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    if extra:
        h.update(extra)
    return h


# ---------------------------------------------------------------------------
# 本地尺寸清单
# ---------------------------------------------------------------------------

_manifest_lock = threading.Lock()


def _load_manifest() -> dict:
    try:
        data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _manifest_get(key: str) -> dict | None:
    with _manifest_lock:
        entry = _load_manifest().get(key)
        return entry if isinstance(entry, dict) else None


def _manifest_set(key: str, size: int, repo: str, fn: str) -> None:
    with _manifest_lock:
        data = _load_manifest()
        data[key] = {"size": int(size), "repo": repo, "fn": fn, "updated": int(time.time())}
        try:
            MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = MANIFEST_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, MANIFEST_PATH)
        except Exception:
            pass


def _check_local(dest: Path, key: str) -> bool:
    """本地文件是否与已记录的尺寸一致。"""
    if not dest.exists() or dest.stat().st_size <= 0:
        return False
    entry = _manifest_get(key)
    return bool(entry and int(entry.get("size", -1)) == dest.stat().st_size)


# ---------------------------------------------------------------------------
# 镜像探测与候选 URL
# ---------------------------------------------------------------------------

def _probe_one(mirror: str, repo: str, fn: str, timeout=PROBE_TIMEOUT) -> dict | None:
    """用 Range: bytes=0-0 探测镜像，返回可用信息；失败返回 None（不抛异常）。"""
    t0 = time.time()
    r = None
    try:
        r = requests.get(
            url_for(repo, fn, mirror),
            headers=_request_headers({"Range": "bytes=0-0"}),
            stream=True,
            timeout=timeout,
            allow_redirects=True,
        )
        if r.status_code not in (200, 206):
            return None
        size: int | None = None
        range_ok = False
        if r.status_code == 206:
            cr = parse_content_range(r.headers.get("Content-Range"))
            if cr and cr[2] is not None:
                size = cr[2]
                range_ok = cr[0] == 0
        else:
            cl = r.headers.get("Content-Length")
            if cl and cl.isdigit():
                size = int(cl)
        if not r.url:
            return None
        return {
            "mirror": mirror.rstrip("/"),
            "direct_url": r.url,
            "size": size,
            "range_ok": range_ok,
            "latency": time.time() - t0,
        }
    except Exception:
        return None
    finally:
        try:
            if r is not None:
                r.close()
        except Exception:
            pass


def resolve_all(repo: str, fn: str, rounds: int = 2, quiet: bool = False) -> tuple[list[dict], int]:
    """探测全部候选镜像，返回（按延迟排序的可用镜像列表, 文件大小）。

    任一镜像可用后再等一小段宽限时间收集其它快速镜像，不会为等待 GitHub
    官方站等慢/不可达镜像而每下载一个文件都卡十几秒。
    """
    mirrors = list(MIRRORS)
    last_errors: list[str] = []
    for round_no in range(max(1, rounds)):
        q: "queue.Queue[tuple[str, dict | None]]" = queue.Queue()
        for m in mirrors:
            def _worker(mirror: str = m) -> None:
                q.put((mirror, _probe_one(mirror, repo, fn)))
            threading.Thread(target=_worker, daemon=True).start()

        ok: list[dict] = []
        errors: list[str] = []
        pending = len(mirrors)
        deadline = time.time() + 14.0
        first_ok_at: float | None = None
        while pending > 0 and time.time() < deadline:
            wait = 0.25 if ok else max(0.05, deadline - time.time())
            try:
                m, info = q.get(timeout=min(wait, max(0.05, deadline - time.time())))
            except queue.Empty:
                if first_ok_at is not None and time.time() - first_ok_at >= 1.2:
                    break
                continue
            pending -= 1
            if info:
                ok.append(info)
                if first_ok_at is None:
                    first_ok_at = time.time()
            else:
                errors.append(f"{m}: 无响应/非 200")
            if first_ok_at is not None and time.time() - first_ok_at >= 1.2:
                break

        if ok:
            # 多数镜像报同一大小时取众数，避免个别坏镜像返回异常值
            sizes = [int(x["size"]) for x in ok if x.get("size") is not None]
            size = 0
            if sizes:
                counts: dict[int, int] = {}
                for s in sizes:
                    counts[s] = counts.get(s, 0) + 1
                size = max(counts.items(), key=lambda kv: (kv[1], kv[0]))[0]
            ok.sort(key=lambda x: (not x.get("range_ok"), x.get("latency", 99.0)))
            if not quiet:
                names = ", ".join(f"{x['mirror']}({x.get('latency', 0):.1f}s{',Range' if x.get('range_ok') else ''})" for x in ok)
                log(f"  可用镜像: {names}")
            return ok, size
        last_errors = errors
        if round_no + 1 < rounds:
            time.sleep(1.5)
    raise RuntimeError(f"所有下载源均不可用：{repo}/{fn}（{'; '.join(last_errors[-4:])}）")


# ---------------------------------------------------------------------------
# 小文件下载
# ---------------------------------------------------------------------------

def _download_small(repo: str, fn: str, dest: Path, resolved: list[dict], size: int) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    last_err: Exception | None = None
    for round_no in range(3):
        for item in resolved:
            try:
                r = requests.get(
                    item["direct_url"],
                    headers=_request_headers(),
                    timeout=(10, 90),
                    allow_redirects=True,
                )
                if r.status_code != 200:
                    raise RuntimeError(f"HTTP {r.status_code}")
                body = r.content
                if size > 0 and len(body) != size:
                    raise RuntimeError(f"大小不符：收到 {len(body)} 字节，期望 {size} 字节")
                if not body:
                    raise RuntimeError("响应为空")
                tmp.write_bytes(body)
                os.replace(tmp, dest)
                return
            except Exception as e:  # noqa: BLE001
                last_err = e
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
        if round_no < 2:
            time.sleep(1 + round_no)
    raise RuntimeError(f"小文件下载失败：{repo}/{fn}（{last_err}）")


# ---------------------------------------------------------------------------
# 大文件分块并发 + 断点续传
# ---------------------------------------------------------------------------

def _chunk_ranges(size: int, chunk: int | None = None) -> list[tuple[int, int, int]]:
    step = int(chunk or CHUNK)
    if size <= 0:
        return []
    return [(idx, start, min(start + step - 1, size - 1)) for idx, start in enumerate(range(0, size, step))]


def _cleanup_old_dest(dest: Path) -> None:
    try:
        if dest.exists():
            dest.unlink()
    except Exception:
        pass
    try:
        dest.with_name(dest.name + ".assembling").unlink(missing_ok=True)
    except Exception:
        pass


def _download_parallel(repo: str, fn: str, dest: Path, size: int,
                       resolved: list[dict], workers: int | None = None) -> None:
    workers = max(1, int(workers or WORKERS))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmpdir = dest.with_name(dest.name + ".vtdl")
    # 断点续传前确认临时目录确实属于同一文件、同一大小
    meta_file = tmpdir / "meta.json"
    meta = {"repo": repo, "fn": fn, "size": size}
    if tmpdir.exists():
        old_meta = None
        try:
            old_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            pass
        if old_meta != meta:
            shutil.rmtree(tmpdir, ignore_errors=True)
    tmpdir.mkdir(parents=True, exist_ok=True)
    try:
        meta_file.write_text(json.dumps(meta), encoding="utf-8")
    except Exception:
        pass

    chunks = _chunk_ranges(size)
    total_chunks = len(chunks)
    working = list(resolved)
    working_lock = threading.Lock()
    stop_event = threading.Event()
    resolve_lock = threading.Lock()
    refresh_epoch = {"value": 0}
    started = time.time()
    done_bytes = 0
    done_chunks = 0
    resumed_chunks = 0
    last_log_bytes = 0

    def chunk_path(idx: int) -> Path:
        return tmpdir / f"{idx:05d}.part"

    # 统计已下载分块（断点续传）
    for idx, start, end in chunks:
        p = chunk_path(idx)
        if p.exists() and p.stat().st_size == end - start + 1:
            done_bytes += end - start + 1
            done_chunks += 1
            resumed_chunks += 1
    if done_bytes > 0:
        _progress_advance(done_bytes)
    log(f"  {fn}: {size / 1048576:.1f} MB / {total_chunks} 块 / {workers} 线程"
        + (f"，已续传 {resumed_chunks} 块（{done_bytes / 1048576:.1f} MB）" if resumed_chunks else ""))

    def get_item(idx: int, attempt: int) -> dict:
        with working_lock:
            return working[(idx + attempt) % len(working)]

    def refresh_mirrors(attempt: int) -> None:
        nonlocal working
        # 同一轮并发失败时只重新探测一次
        with resolve_lock:
            if refresh_epoch["value"] >= attempt:
                return
            refresh_epoch["value"] = attempt
            try:
                fresh, fresh_size = resolve_all(repo, fn, rounds=1, quiet=True)
            except Exception as e:  # noqa: BLE001
                log(f"  重新解析下载源失败：{e}")
                return
            if fresh_size and fresh_size != size:
                raise RuntimeError(f"远端文件大小变化：{size} -> {fresh_size}")
            if fresh:
                with working_lock:
                    working = fresh
                log(f"  已刷新下载源：{', '.join(x['mirror'] for x in fresh[:3])}")

    def fetch_chunk(idx: int, start: int, end: int) -> None:
        nonlocal done_bytes, done_chunks, last_log_bytes
        want = end - start + 1
        cp = chunk_path(idx)
        if cp.exists() and cp.stat().st_size == want:
            return
        last_err: Exception | None = None
        for attempt in range(MAX_RETRIES):
            if stop_event.is_set():
                raise RuntimeError("其它分块失败，已停止")
            if attempt >= 3 and attempt % 3 == 0:
                try:
                    refresh_mirrors(attempt)
                except Exception as e:  # noqa: BLE001
                    last_err = e
            item = get_item(idx, attempt)
            try:
                rr = requests.get(
                    item["direct_url"],
                    headers=_request_headers({"Range": f"bytes={start}-{end}"}),
                    stream=True,
                    timeout=READ_TIMEOUT,
                    allow_redirects=True,
                )
                try:
                    if rr.status_code == 206:
                        cr = parse_content_range(rr.headers.get("Content-Range"))
                        if not cr or cr[0] != start or cr[1] != end:
                            raise RuntimeError(f"Content-Range 不符：{rr.headers.get('Content-Range')}")
                    elif rr.status_code == 200:
                        # 服务器忽略 Range：对分块下载无意义，换其它镜像
                        raise RuntimeError("下载源忽略 Range 请求")
                    else:
                        raise RuntimeError(f"HTTP {rr.status_code}")
                    buf = bytearray()
                    for b in rr.iter_content(256 * 1024):
                        if stop_event.is_set():
                            raise RuntimeError("其它分块失败，已停止")
                        if b:
                            buf.extend(b)
                            if len(buf) > want:
                                raise RuntimeError("响应超过请求分块大小")
                finally:
                    try:
                        rr.close()
                    except Exception:
                        pass
                if len(buf) != want:
                    raise RuntimeError(f"分块不完整：{len(buf)}/{want}")
                part_tmp = cp.with_name(cp.name + f".{threading.get_ident()}.tmp")
                part_tmp.write_bytes(bytes(buf))
                os.replace(part_tmp, cp)
                with working_lock:
                    done_bytes += want
                    done_chunks += 1
                    now = time.time()
                    if done_bytes == size or done_bytes - last_log_bytes >= 128 * 1048576 or now - started < 1 and done_chunks == 1:
                        last_log_bytes = done_bytes
                        speed = done_bytes / max(now - started, 1e-6) / 1048576
                        log(f"  {fn}: {done_bytes / 1048576:.0f}/{size / 1048576:.0f} MB "
                            f"({100 * done_bytes / size:.0f}%) {speed:.1f} MB/s")
                _progress_advance(want)
                return
            except Exception as e:  # noqa: BLE001
                last_err = e
                if isinstance(e, RuntimeError) and "远端文件大小变化" in str(e):
                    raise
                time.sleep(min(0.8 + 0.4 * (attempt % 5), 4.0))
        raise RuntimeError(f"分块 {idx + 1}/{total_chunks} 下载失败（{last_err}）")

    try:
        with cf.ThreadPoolExecutor(max_workers=min(workers, max(1, total_chunks))) as ex:
            futs = [ex.submit(fetch_chunk, idx, start, end) for idx, start, end in chunks]
            try:
                for fut in cf.as_completed(futs):
                    fut.result()
            except Exception:
                stop_event.set()
                # 取消尚未开始的分块，已写入磁盘的分块保留用于续传
                for f in futs:
                    f.cancel()
                raise
    except Exception:
        raise

    # 所有分块完成后顺序拼装并原子替换
    assembling = dest.with_name(dest.name + ".assembling")
    written = 0
    try:
        with open(assembling, "wb") as out:
            for idx, start, end in chunks:
                cp = chunk_path(idx)
                want = end - start + 1
                if not cp.exists() or cp.stat().st_size != want:
                    raise RuntimeError(f"拼装时发现分块 {idx} 缺失或不完整")
                with open(cp, "rb") as f:
                    shutil.copyfileobj(f, out, length=4 * 1024 * 1024)
                written += want
        if written != size:
            raise RuntimeError(f"拼装后大小不符：{written} != {size}")
        os.replace(assembling, dest)
    except Exception:
        try:
            assembling.unlink(missing_ok=True)
        except Exception:
            pass
        raise

    shutil.rmtree(tmpdir, ignore_errors=True)
    elapsed = time.time() - started
    log(f"  DONE {fn} ({size / 1048576:.1f} MB, {elapsed:.1f}s, {size / max(elapsed, 1e-6) / 1048576:.1f} MB/s)")


def _download_stream_fallback(repo: str, fn: str, dest: Path, resolved: list[dict]) -> int:
    """极端情况下所有镜像都不支持 Range：整文件流式下载（单线程，支持断点续传到 .part）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".stream.part")
    last_err: Exception | None = None
    for attempt in range(12):
        item = resolved[(attempt + 0) % len(resolved)]
        try:
            existing = part.stat().st_size if part.exists() else 0
            headers = _request_headers({"Range": f"bytes={existing}-"} if existing > 0 else None)
            r = requests.get(item["direct_url"], headers=headers, stream=True, timeout=READ_TIMEOUT, allow_redirects=True)
            try:
                if existing > 0 and r.status_code == 206:
                    mode = "ab"
                elif r.status_code == 200:
                    mode = "wb"
                    existing = 0
                else:
                    raise RuntimeError(f"HTTP {r.status_code}")
                with open(part, mode) as f:
                    for b in r.iter_content(1024 * 1024):
                        if b:
                            f.write(b)
            finally:
                r.close()
            total = part.stat().st_size if part.exists() else 0
            # 尝试通过重新探测确认完整大小；无大小信息时也接受非空文件
            if total > 0:
                try:
                    _, expect = resolve_all(repo, fn, rounds=1, quiet=True)
                except Exception:
                    expect = 0
                if expect <= 0 or total == expect:
                    os.replace(part, dest)
                    return total
                raise RuntimeError(f"流式下载大小不符：{total} != {expect}")
        except Exception as e:  # noqa: BLE001
            last_err = e
            time.sleep(min(1 + attempt, 5))
    raise RuntimeError(f"流式下载失败：{repo}/{fn}（{last_err}）")


# ---------------------------------------------------------------------------
# 对外接口：fetch(repo, rel_dir, fn)
# ---------------------------------------------------------------------------

def fetch(repo: str, rel_dir: str, fn: str, workers: int | None = None):
    dest = ROOT / rel_dir / fn
    key = f"{rel_dir}/{fn}"
    if _check_local(dest, key):
        size = dest.stat().st_size
        _progress_register(size)
        _progress_advance(size)
        _progress_file_done()
        log(f"SKIP {key} ({size / 1048576:.1f} MB，已校验)")
        return

    resolved, size = resolve_all(repo, fn)
    if dest.exists() and dest.stat().st_size > 0 and size > 0 and dest.stat().st_size == size:
        _manifest_set(key, size, repo, fn)
        _progress_register(size)
        _progress_advance(size)
        _progress_file_done()
        log(f"SKIP {key} ({size / 1048576:.1f} MB，远端尺寸一致)")
        return
    if dest.exists() and dest.stat().st_size != size:
        log(f"  发现不完整或大小不符的旧文件，重新下载：{key}")
        _cleanup_old_dest(dest)
    mirror_names = ", ".join(x["mirror"] for x in resolved[:2])
    log(f"GET {repo}/{fn} -> {key} ({size / 1048576:.2f} MB，{mirror_names})")
    if size <= 0:
        got = _download_stream_fallback(repo, fn, dest, resolved)
        _manifest_set(key, got, repo, fn)
        _progress_register(got)
        _progress_advance(got)
        _progress_file_done()
        log(f"OK {key}")
        return
    _progress_register(size)
    if size <= SMALL_LIMIT:
        _download_small(repo, fn, dest, resolved, size)
        _progress_advance(size)
    elif any(x.get("range_ok") for x in resolved):
        working = [x for x in resolved if x.get("range_ok")]
        _download_parallel(repo, fn, dest, size, working, workers=workers)
    else:
        _download_stream_fallback(repo, fn, dest, resolved)
        _progress_advance(size)
    if not dest.exists() or dest.stat().st_size != size:
        raise RuntimeError(f"下载完成但大小校验失败：{key}")
    _manifest_set(key, size, repo, fn)
    _progress_file_done()
    log(f"OK {key}")


# ---------------------------------------------------------------------------
# 通用多 URL 断点下载（供 bootstrap 资源包 / SOFIA 权重使用）
# ---------------------------------------------------------------------------

def fetch_url(urls: list[str] | str, dest: Path, expected_size: int | None = None,
              min_size: int = 1024, timeout=READ_TIMEOUT, max_rounds: int = 4) -> int:
    """从多个候选 URL 下载单个文件到 dest，失败自动换下一个源并续传到 .part。"""
    if isinstance(urls, str):
        urls = [urls]
    urls = [u for u in urls if u]
    dest = Path(dest)
    if dest.exists() and dest.stat().st_size > 0:
        if (expected_size and dest.stat().st_size == expected_size) or (
                not expected_size and dest.stat().st_size >= min_size):
            return dest.stat().st_size
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    last_err: Exception | None = None
    for round_no in range(max(1, max_rounds)):
        for url in urls:
            try:
                existing = part.stat().st_size if part.exists() else 0
                if expected_size and existing > expected_size:
                    part.unlink(missing_ok=True)
                    existing = 0
                headers = _request_headers({"Range": f"bytes={existing}-"} if existing > 0 else None)
                r = requests.get(url, headers=headers, stream=True, timeout=timeout, allow_redirects=True)
                try:
                    if existing > 0 and r.status_code == 206:
                        mode = "ab"
                    elif r.status_code == 200:
                        mode = "wb"
                        existing = 0
                    else:
                        raise RuntimeError(f"HTTP {r.status_code}")
                    with open(part, mode) as f:
                        for b in r.iter_content(1024 * 256):
                            if b:
                                f.write(b)
                finally:
                    r.close()
                got = part.stat().st_size if part.exists() else 0
                if expected_size and got != expected_size:
                    raise RuntimeError(f"大小不符：{got} != {expected_size}")
                if got < min_size:
                    raise RuntimeError(f"文件过小：{got} 字节")
                os.replace(part, dest)
                return got
            except Exception as e:  # noqa: BLE001
                last_err = e
        if round_no + 1 < max_rounds:
            time.sleep(1 + round_no)
    raise RuntimeError(f"下载失败：{urls[0] if urls else '(无 URL)'}（{last_err}）")


def main() -> int:
    reset_progress(enabled=True)
    which = sys.argv[1:] or ["all"]
    groups = list(GROUPS.keys()) if "all" in which else which
    failed: list[str] = []
    for g in groups:
        if g not in GROUPS:
            print(f"未知分组：{g}", flush=True)
            continue
        for repo, rel_dir, files in GROUPS[g]:
            for fn in files:
                try:
                    fetch(repo, rel_dir, fn)
                except Exception as e:  # noqa: BLE001
                    log(f"FAILED {repo}/{fn}: {type(e).__name__}: {e}")
                    failed.append(f"{rel_dir}/{fn}")
    if failed:
        log(f"有 {len(failed)} 个文件下载失败，重新运行本脚本会从断点继续：{', '.join(failed[:5])}"
            + (" ..." if len(failed) > 5 else ""))
        return 1
    log("ALL DONE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())