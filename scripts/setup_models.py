"""下载声鉴 VoiceTrace 所需全部模型权重与模型源码（幂等，可重复运行，断点续传）。

用法：
    .venv\\Scripts\\python.exe scripts\\setup_models.py            # 下载缺失文件
    .venv\\Scripts\\python.exe scripts\\setup_models.py --check    # 只检查本机是否就绪
    .venv\\Scripts\\python.exe scripts\\setup_models.py mediapipe  # 只处理指定分组（core/extra/vision/music/lite_review/sofia/mediapipe/demucs）

v1.32 改进：
- Hugging Face 大模型由 fast_download.py 自动探测可用镜像、分块并发、断点续传；
- SOFIA 源码/权重与 MediaPipe 模型优先从 Gitee/GitHub 发行版的
  VoiceTrace-Bootstrap-Assets.zip 获取，避免 raw.githubusercontent.com 与 Google Storage
  在部分网络下无法访问；失败时再回退到多 URL 直接下载；
- 所有小文件都校验精确字节数，并在最后重新扫描本地文件，避免“显示下载完成但实际缺失”。

说明：
- 模型权重不随本仓库分发，全部从各自上游下载；请遵守 THIRD_PARTY_NOTICES.md 中的许可限制。
- 国内网络可通过环境变量 VOICETRACE_HF_MIRRORS（逗号分隔）或 HF_ENDPOINT 自定义镜像。
"""
from __future__ import annotations

import concurrent.futures as cf
import os
import sys
import threading
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODELS = ROOT / "models"
sys.path.insert(0, str(ROOT / "scripts"))

os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "120")

import fast_download as fd  # noqa: E402

SOFIA_RAW_BASE = os.environ.get("SOFIA_RAW_BASE", "https://raw.githubusercontent.com/homura23/SOFIA/main").rstrip("/")
SOFIA_RAW_MIRRORS = [
    SOFIA_RAW_BASE,
    "https://raw.githubusercontent.com/homura23/SOFIA/main",
    "https://cdn.jsdelivr.net/gh/homura23/SOFIA@main",
    "https://raw.gitmirror.com/homura23/SOFIA/main",
]
SOFIA_FILES = [
    ("third_party/rawnet/model.py", "models/SOFIA/model.py", 8141),
    ("third_party/rawnet/model_config_RawNet.yaml", "models/SOFIA/model_config_RawNet.yaml", 343),
    ("checkpoint/sofia_V1_rawnet/sofia_V1_rawnet.pt", "models/SOFIA/sofia_rawnet.pt", 6343746),
    ("third_party/rawnet/epoch_49.pth", "models/SOFIA/epoch_49.pth", 70531737),
]
MEDIAPIPE_URLS = [
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task",
]
MEDIAPIPE_REL = "models/mediapipe/face_landmarker.task"
MEDIAPIPE_SIZE = 3758596

# Demucs htdemucs 人声分离权重（极速轻量版上传歌曲按需复核 / 完整版歌曲路径共用）
DEMUCS_DIR = ".cache/demucs_repo"
DEMUCS_WEIGHT_NAME = "955717e8-8726e21a.th"
DEMUCS_WEIGHT_REL = f"{DEMUCS_DIR}/{DEMUCS_WEIGHT_NAME}"
DEMUCS_WEIGHT_SIZE = 84141911
DEMUCS_WEIGHT_URLS = [
    u.strip() for u in os.environ.get(
        "VOICETRACE_DEMUCS_URLS",
        "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th",
    ).split(",") if u.strip()
]
DEMUCS_YAML_REL = f"{DEMUCS_DIR}/htdemucs.yaml"
DEMUCS_YAML_TEXT = "models: ['955717e8']\n"

# 发行版附带的小体积资源包（约 72 MB，含 SOFIA 4 个文件 + MediaPipe 模型）
BOOTSTRAP_ZIP_URLS = [
    "https://gitee.com/span98/voice-trace/releases/download/v1.41.0/VoiceTrace-Bootstrap-Assets.zip",
    "https://github.com/span1120/voice-trace/releases/download/v1.41.0/VoiceTrace-Bootstrap-Assets.zip",
    "https://github.com/span1120/voice-trace/releases/latest/download/VoiceTrace-Bootstrap-Assets.zip",
]

EXACT_SIZES: dict[str, int] = {
    dst_rel: expected for _, dst_rel, expected in SOFIA_FILES
}
EXACT_SIZES[MEDIAPIPE_REL] = MEDIAPIPE_SIZE


def _size(path: Path) -> int:
    return path.stat().st_size if path.exists() else 0


def _exact_ok(dest: Path, expected: int) -> bool:
    return dest.exists() and dest.stat().st_size == expected


def _missing_non_hf(groups: list[str] | None = None) -> list[str]:
    groups = groups or ["sofia", "mediapipe"]
    out: list[str] = []
    if "sofia" in groups:
        out += [dst for _, dst, expected in SOFIA_FILES if not _exact_ok(ROOT / dst, expected)]
    if "mediapipe" in groups:
        if not _exact_ok(ROOT / MEDIAPIPE_REL, MEDIAPIPE_SIZE):
            out.append(MEDIAPIPE_REL)
    if "demucs" in groups:
        if not _exact_ok(ROOT / DEMUCS_WEIGHT_REL, DEMUCS_WEIGHT_SIZE):
            out.append(DEMUCS_WEIGHT_REL)
        yaml_path = ROOT / DEMUCS_YAML_REL
        try:
            yaml_ok = yaml_path.exists() and yaml_path.read_text(encoding="utf-8").strip() == DEMUCS_YAML_TEXT.strip()
        except Exception:  # noqa: BLE001
            yaml_ok = False
        if not yaml_ok:
            out.append(DEMUCS_YAML_REL)
    return out


def _write_demucs_yaml() -> None:
    dest = ROOT / DEMUCS_YAML_REL
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(DEMUCS_YAML_TEXT, encoding="utf-8")


def _valid_zip(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            return zf.testzip() is None
    except Exception:
        return False


def _ensure_bootstrap_zip() -> Path | None:
    cache = ROOT / ".cache" / "bootstrap_assets"
    cache.mkdir(parents=True, exist_ok=True)
    zip_path = cache / "VoiceTrace-Bootstrap-Assets.zip"
    if zip_path.exists() and zip_path.stat().st_size > 50_000_000 and _valid_zip(zip_path):
        return zip_path
    try:
        if zip_path.exists():
            zip_path.unlink(missing_ok=True)
        fd.fetch_url(BOOTSTRAP_ZIP_URLS, zip_path, min_size=50_000_000, max_rounds=3)
        if _valid_zip(zip_path):
            return zip_path
        zip_path.unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001
        print(f"WARN 引导资源包下载失败，将回退到逐文件下载：{e}", flush=True)
    return None


def _extract_from_bootstrap(zip_path: Path, missing: list[str]) -> None:
    """从引导资源包中只解出缺失的文件，逐个校验精确大小。"""
    with zipfile.ZipFile(zip_path, "r") as zf:
        for rel in list(missing):
            expected = EXACT_SIZES[rel]
            members = [n for n in zf.namelist() if n.replace("\\", "/").endswith("/" + rel) or n.replace("\\", "/") == rel]
            if not members:
                print(f"WARN 引导资源包缺少 {rel}", flush=True)
                continue
            dest = ROOT / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".bootstrap.tmp")
            try:
                with zf.open(members[0], "r") as src, open(tmp, "wb") as out:
                    while True:
                        buf = src.read(1024 * 1024)
                        if not buf:
                            break
                        out.write(buf)
                if tmp.stat().st_size != expected:
                    print(f"WARN 引导资源包中 {rel} 大小不符：{tmp.stat().st_size} != {expected}", flush=True)
                    tmp.unlink(missing_ok=True)
                    continue
                os.replace(tmp, dest)
                print(f"OK   {rel}（从引导资源包解出，{expected / 1048576:.1f} MB）", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"WARN 解出 {rel} 失败：{type(e).__name__}: {e}", flush=True)
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass


def bootstrap_assets(check_only: bool, groups: list[str] | None = None) -> list[str]:
    """确保选中的 SOFIA / MediaPipe 小体积资源就绪；返回仍然缺失的相对路径。"""
    groups = groups or ["sofia", "mediapipe"]
    missing = _missing_non_hf(groups)
    if not missing or check_only:
        return missing
    zip_path = _ensure_bootstrap_zip()
    if zip_path:
        _extract_from_bootstrap(zip_path, missing)
        missing = _missing_non_hf(groups)
    if not missing:
        return []

    # 回退：逐文件多 URL 下载
    if "sofia" in groups:
        for src_rel, dst_rel, expected in SOFIA_FILES:
            dest = ROOT / dst_rel
            if _exact_ok(dest, expected):
                print(f"SKIP {dst_rel} ({expected / 1048576:.1f} MB)", flush=True)
                continue
            urls = [f"{base}/{src_rel}" for base in SOFIA_RAW_MIRRORS]
            try:
                fd.fetch_url(urls, dest, expected_size=expected, min_size=max(64, expected - 64), max_rounds=3)
                if _exact_ok(dest, expected):
                    print(f"OK   {dst_rel} ({expected / 1048576:.1f} MB)", flush=True)
                else:
                    print(f"WARN {dst_rel} 大小不符，已丢弃后重试", flush=True)
                    dest.unlink(missing_ok=True)
            except Exception as e:  # noqa: BLE001
                print(f"FAIL {dst_rel}: {type(e).__name__}: {e}", flush=True)

    if "mediapipe" in groups:
        dest = ROOT / MEDIAPIPE_REL
        if not _exact_ok(dest, MEDIAPIPE_SIZE):
            try:
                fd.fetch_url(MEDIAPIPE_URLS, dest, expected_size=MEDIAPIPE_SIZE,
                             min_size=MEDIAPIPE_SIZE - 64, max_rounds=3)
                if _exact_ok(dest, MEDIAPIPE_SIZE):
                    print(f"OK   {MEDIAPIPE_REL} ({MEDIAPIPE_SIZE / 1048576:.1f} MB)", flush=True)
                else:
                    dest.unlink(missing_ok=True)
            except Exception as e:  # noqa: BLE001
                print(f"FAIL {MEDIAPIPE_REL}: {type(e).__name__}: {e}", flush=True)
    if "demucs" in groups:
        dest = ROOT / DEMUCS_WEIGHT_REL
        if not _exact_ok(dest, DEMUCS_WEIGHT_SIZE):
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                fd.fetch_url(DEMUCS_WEIGHT_URLS, dest, expected_size=DEMUCS_WEIGHT_SIZE,
                             min_size=DEMUCS_WEIGHT_SIZE - 64, max_rounds=3)
                if _exact_ok(dest, DEMUCS_WEIGHT_SIZE):
                    print(f"OK   {DEMUCS_WEIGHT_REL} ({DEMUCS_WEIGHT_SIZE / 1048576:.1f} MB)", flush=True)
                else:
                    print(f"WARN {DEMUCS_WEIGHT_REL} 大小不符（{_size(dest)} != {DEMUCS_WEIGHT_SIZE}），已丢弃后重试", flush=True)
                    dest.unlink(missing_ok=True)
            except Exception as e:  # noqa: BLE001
                print(f"FAIL {DEMUCS_WEIGHT_REL}: {type(e).__name__}: {e}", flush=True)
        try:
            _write_demucs_yaml()
        except Exception as e:  # noqa: BLE001
            print(f"WARN 写入 {DEMUCS_YAML_REL} 失败：{type(e).__name__}: {e}", flush=True)
    return _missing_non_hf(groups)


def sofia(check_only: bool = False) -> list[str]:
    """兼容旧调用：只检查/下载 SOFIA 组资源。"""
    return bootstrap_assets(check_only, ["sofia"])


def mediapipe(check_only: bool = False) -> list[str]:
    """兼容旧调用：只检查/下载 MediaPipe 模型。"""
    return bootstrap_assets(check_only, ["mediapipe"])


def _file_workers() -> int:
    try:
        return max(1, min(8, int(os.environ.get("VOICETRACE_FILE_WORKERS", "4") or "4")))
    except Exception:
        return 4


def _per_file_workers(file_workers: int) -> int:
    """多个文件并行时控制单文件分块线程数，避免总连接数失控。"""
    raw = (os.environ.get("VOICETRACE_DL_WORKERS") or "").strip()
    if raw:
        try:
            return max(1, min(16, int(raw)))
        except Exception:
            pass
    try:
        total = max(4, int(os.environ.get("VOICETRACE_DL_TOTAL_CONNECTIONS", "24") or "24"))
    except Exception:
        total = 24
    return max(2, min(10, total // max(1, file_workers)))


def hf_models(check_only: bool, groups: list[str]) -> list[str]:
    """通过 fast_download 下载 core/extra/vision/music 组模型。

    v1.37：多个权重文件并行下载（默认 4 个文件同时进行），每个文件内部继续
    8 MB 分块并发；单文件分块线程数按总连接预算自动收敛（默认约 24 连接）。
    """
    missing: list[str] = []
    tasks: list[tuple[str, str, str, str]] = []
    for group in groups:
        if group not in fd.GROUPS:
            continue
        for repo, rel_dir, files in fd.GROUPS[group]:
            for fn in files:
                key = f"{rel_dir}/{fn}"
                dest = ROOT / rel_dir / fn
                if check_only:
                    if not dest.exists() or dest.stat().st_size <= 0:
                        missing.append(key)
                    else:
                        entry = fd._manifest_get(key)  # noqa: SLF001
                        if entry and int(entry.get("size", -1)) != dest.stat().st_size:
                            missing.append(key)
                    continue
                tasks.append((repo, rel_dir, fn, key))
    if check_only or not tasks:
        return missing

    # 大权重优先启动，避免小配置文件占满工作线程后让大文件排队
    def _rank(task: tuple[str, str, str, str]) -> int:
        fn = task[2].lower()
        if fn in ("model.safetensors", "pytorch_model.bin"):
            return 0
        if fn.endswith((".safetensors", ".bin", ".pt", ".pth")):
            return 1
        return 2

    tasks.sort(key=_rank)
    fw = min(_file_workers(), len(tasks))
    pw = _per_file_workers(fw)
    fd.log(f"并发下载模型：{fw} 个文件同时进行，每文件最多 {pw} 个分块线程（共约 {fw * pw} 连接）")

    def _one(task: tuple[str, str, str, str]) -> tuple[str, Exception | None]:
        repo, rel_dir, fn, key = task
        try:
            fd.fetch(repo, rel_dir, fn, workers=pw)
            return key, None
        except Exception as e:  # noqa: BLE001
            fd.log(f"FAIL {repo}/{fn}: {type(e).__name__}: {e}")
            return key, e

    with cf.ThreadPoolExecutor(max_workers=fw) as ex:
        futs = [ex.submit(_one, t) for t in tasks]
        for fut in cf.as_completed(futs):
            key, err = fut.result()
            if err is not None:
                missing.append(key)
    return missing


def verify_local(selected: list[str]) -> list[str]:
    """最终本地核对，返回真实缺失/尺寸不符的列表。"""
    missing: list[str] = []
    for g in selected:
        if g in fd.GROUPS:
            for repo, rel_dir, files in fd.GROUPS.get(g, []):
                for fn in files:
                    key = f"{rel_dir}/{fn}"
                    dest = ROOT / rel_dir / fn
                    if not dest.exists() or dest.stat().st_size <= 0:
                        missing.append(key)
                    else:
                        entry = fd._manifest_get(key)  # noqa: SLF001
                        if entry and int(entry.get("size", -1)) != dest.stat().st_size:
                            missing.append(key)
        elif g in ("sofia", "mediapipe", "demucs"):
            missing += _missing_non_hf([g])
    return sorted(set(missing))


ALL_GROUPS = ["core", "extra", "vision", "music", "sofia", "mediapipe"]
SELECTED: list[str] = ALL_GROUPS


def main() -> int:
    global SELECTED
    args: list[str] = []
    for a in sys.argv[1:]:
        if a.startswith("--"):
            continue
        # 兼容 PowerShell -ModelGroups core,extra,vision 以单字符串传入
        args.extend([p.strip() for p in a.split(",") if p.strip()])
    check_only = "--check" in sys.argv[1:]
    SELECTED = args or ALL_GROUPS
    fd.reset_progress(enabled=True)

    missing: list[str] = []
    hf_groups = [g for g in SELECTED if g in fd.GROUPS]
    non_hf_groups = [g for g in ("sofia", "mediapipe", "demucs") if g in SELECTED]

    # v1.37：引导资源包（SOFIA / MediaPipe）与 Hugging Face 权重并行获取
    boot_thread: threading.Thread | None = None
    boot_missing: list[str] = []
    boot_error: list[BaseException] = []
    if non_hf_groups and not check_only:
        def _boot_worker() -> None:
            try:
                boot_missing.extend(bootstrap_assets(False, non_hf_groups))
            except BaseException as e:  # noqa: BLE001
                boot_error.append(e)

        boot_thread = threading.Thread(target=_boot_worker, name="bootstrap-assets", daemon=True)
        boot_thread.start()

    missing += hf_models(check_only, hf_groups)
    if boot_thread is not None:
        boot_thread.join()
        for e in boot_error:
            print(f"WARN 引导资源任务异常：{type(e).__name__}: {e}", flush=True)
        missing += boot_missing
    elif non_hf_groups:
        missing += bootstrap_assets(check_only, non_hf_groups)

    # 无论下载还是检查，最后都按真实本地文件再核对一次
    missing = verify_local(SELECTED)

    missing = sorted(set(missing))
    print("\n=== 模型就绪检查 ===", flush=True)
    if missing:
        print(f"仍缺少 {len(missing)} 个文件：", flush=True)
        for m in missing:
            print("  - " + m, flush=True)
        return 1
    print("全部模型文件就绪。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
