"""Fast multi-connection downloader for Hugging Face files via reachable mirrors.

Usage: python scripts/fast_download.py [group ...]
Groups: core, extra, vision, music, all
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import sys
import threading
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
_env_mirrors = (os.environ.get("VOICETRACE_HF_MIRRORS") or os.environ.get("HF_ENDPOINT") or "").strip()
MIRRORS = [m.strip().rstrip("/") for m in _env_mirrors.split(",") if m.strip()]
for _m in ("https://hf-mirror.net", "https://aifasthub.com", "https://hf-mirror.com", "https://huggingface.co"):
    if _m not in MIRRORS:
        MIRRORS.append(_m)
del _env_mirrors, _m
CHUNK = 8 * 1024 * 1024
WORKERS = 12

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
}

print_lock = threading.Lock()


def log(msg: str):
    with print_lock:
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def url_for(repo: str, fn: str, mirror: str) -> str:
    return f"{mirror}/{repo}/resolve/main/{fn}"


def head_size_and_url(repo: str, fn: str):
    last = None
    for m in MIRRORS:
        try:
            r = requests.get(url_for(repo, fn, m), stream=True, timeout=25, allow_redirects=True)
            if r.status_code == 200:
                size = int(r.headers.get("Content-Length", "0"))
                final = r.url
                r.close()
                return size, m, final
            r.close()
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"cannot resolve {repo}/{fn}: {last}")


def download_small(repo: str, fn: str, dest: Path):
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(6):
        m = MIRRORS[attempt % len(MIRRORS)]
        try:
            r = requests.get(url_for(repo, fn, m), timeout=60)
            if r.status_code == 200 and r.content:
                dest.write_bytes(r.content)
                return len(r.content)
        except Exception:
            pass
        time.sleep(1)
    raise RuntimeError(f"small download failed: {repo}/{fn}")


def download_parallel(repo: str, fn: str, dest: Path, size: int, workers: int = WORKERS) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    # Preallocate
    with open(part, "wb") as f:
        f.truncate(size)

    # Resolve a signed final URL once per worker family; if it expires, re-resolve.
    chunks = [(s, min(s + CHUNK - 1, size - 1)) for s in range(0, size, CHUNK)]
    done = 0
    started = time.time()
    lock = threading.Lock()
    resolved_urls = []
    for i in range(workers):
        m = MIRRORS[i % len(MIRRORS)]
        r = requests.get(url_for(repo, fn, m), stream=True, timeout=30, allow_redirects=True)
        if r.status_code != 200:
            raise RuntimeError(f"resolve failed {r.status_code}")
        resolved_urls.append(r.url)
        r.close()
    log(f"  {fn}: {size/1048576:.0f} MB in {len(chunks)} chunks, {workers} workers")

    def fetch(idx: int, start: int, end: int):
        nonlocal done
        for attempt in range(8):
            url = resolved_urls[(idx + attempt) % len(resolved_urls)]
            try:
                rr = requests.get(url, headers={"Range": f"bytes={start}-{end}"}, stream=True, timeout=90)
                if rr.status_code not in (200, 206):
                    raise RuntimeError(f"HTTP {rr.status_code}")
                buf = bytearray()
                for b in rr.iter_content(1024 * 256):
                    if b:
                        buf += b
                rr.close()
                if len(buf) != end - start + 1:
                    # 200 means server ignored Range; fall back to fresh resolve
                    raise RuntimeError(f"short read {len(buf)} vs {end-start+1}")
                with open(part, "r+b") as f:
                    f.seek(start)
                    f.write(buf)
                with lock:
                    done += len(buf)
                    if done % (128 * 1048576) < (end - start + 1) or done == size:
                        sp = done / max(time.time() - started, 1e-6) / 1048576
                        log(f"  {fn}: {done/1048576:.0f}/{size/1048576:.0f} MB ({100*done/size:.0f}%) {sp:.1f} MB/s")
                return
            except Exception as e:  # noqa: BLE001
                if attempt == 7:
                    raise
                # refresh signed URL for this worker slot
                try:
                    m = MIRRORS[(idx + attempt + 1) % len(MIRRORS)]
                    r2 = requests.get(url_for(repo, fn, m), stream=True, timeout=30, allow_redirects=True)
                    if r2.status_code == 200:
                        resolved_urls[(idx + attempt) % len(resolved_urls)] = r2.url
                    r2.close()
                except Exception:
                    pass
                time.sleep(1 + attempt)

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(fetch, i, s, e) for i, (s, e) in enumerate(chunks)]
        for f in cf.as_completed(futs):
            f.result()
    os.replace(part, dest)
    log(f"  DONE {fn} ({size/1048576:.0f} MB, {time.time()-started:.1f}s)")


def fetch(repo: str, rel_dir: str, fn: str):
    dest = ROOT / rel_dir / fn
    if dest.exists() and dest.stat().st_size > 0:
        # verify size if possible
        try:
            size, _, _ = head_size_and_url(repo, fn)
            if dest.stat().st_size == size:
                log(f"SKIP {rel_dir}/{fn} ({size/1048576:.1f} MB)")
                return
        except Exception:
            pass
    size, mirror, final = head_size_and_url(repo, fn)
    log(f"GET {repo}/{fn} -> {dest.relative_to(ROOT)} ({size/1048576:.2f} MB via {mirror})")
    if size <= 4 * 1024 * 1024:
        download_small(repo, fn, dest)
    else:
        download_parallel(repo, fn, dest, size)
    log(f"OK {dest.relative_to(ROOT)}")


def main():
    which = sys.argv[1:] or ["all"]
    groups = []
    if "all" in which:
        groups = list(GROUPS.keys())
    else:
        groups = which
    for g in groups:
        for repo, rel_dir, files in GROUPS[g]:
            for fn in files:
                try:
                    fetch(repo, rel_dir, fn)
                except Exception as e:  # noqa: BLE001
                    log(f"FAILED {repo}/{fn}: {e}")
    log("ALL DONE")


if __name__ == "__main__":
    main()