"""声鉴 VoiceTrace · 检测更新与自动更新（v1.34）。

设计目标
--------
1. 已安装旧版本（便携版 / 一键在线安装版 / 源码部署）启动后自动检查 Gitee、GitHub
   最新 Release；本地开发 git 目录只提示、不覆盖，避免破坏工作区。
2. 发现新版本且处于安装模式时：
   - 自动下载对应版本的 `VoiceTrace-vX.Y.Z-open-source.zip`（优先 Gitee，失败回退 GitHub）；
   - 若发行版提供 `.sha256` 或正文哈希则强制校验；无论是否有哈希都校验 zip 结构与
     `core/config.py` 中的 APP_VERSION，防止错包/损坏包覆盖程序；
   - 只按白名单覆盖程序文件（app.py、core/、static/、scripts/、docs/ 等），绝不触碰
     data/、models/、tools/、runtime/、.venv/、.cache/、.git/、portable.json；
   - 覆盖前备份被替换文件，替换中途出错立即回滚；
   - 生成重启助手：等待 HTTP 响应返回后，停止旧引擎；若检测到 VoiceTrace 启动器则
     关闭旧启动器并重新启动 `声鉴VoiceTrace.exe --no-browser`，否则直接拉起 uvicorn。
3. 后台循环：启动后延迟检查一次，此后每 6 小时检查；设置开启且当前空闲（无检测任务）
   时自动安装并重启。用户也可在页面顶部点版本号手动检查、一键更新。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from urllib.parse import quote, unquote

import requests

from core.config import APP_VERSION, DATA_DIR, PUBLIC_MODE, ROOT

log = logging.getLogger("voicetrace.updater")

UPDATE_VERSION = APP_VERSION
GITEE_REPO = "span98/voice-trace"
GITHUB_REPO = "span1120/voice-trace"
GITEE_LATEST_API = f"https://gitee.com/api/v5/repos/{GITEE_REPO}/releases/latest"
GITEE_RELEASES_API = f"https://gitee.com/api/v5/repos/{GITEE_REPO}/releases"
GITHUB_LATEST_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_LATEST_PAGE = f"https://github.com/{GITHUB_REPO}/releases/latest"
GITEE_RELEASE_PAGE = f"https://gitee.com/{GITEE_REPO}/releases/tag/{{tag}}"
GITHUB_RELEASE_PAGE = f"https://github.com/{GITHUB_REPO}/releases/tag/{{tag}}"
USER_AGENT = f"VoiceTrace-Updater/{UPDATE_VERSION}"

# --------------------------------------------------------------------------- #
# 可测试的纯函数
# --------------------------------------------------------------------------- #


class UpdateError(RuntimeError):
    """更新流程中的可读错误。"""


def normalize_version(v: Any) -> str:
    """把 `v1.34.0` / `1.34.0` / `VoiceTrace-v1.34.0` 规范为 `1.34.0`。"""
    s = str(v or "").strip()
    m = re.search(r"v?(\d+(?:\.\d+){1,3})", s, flags=re.I)
    if not m:
        return ""
    parts = [str(int(x)) for x in m.group(1).split(".")]
    while len(parts) < 3:
        parts.append("0")
    return ".".join(parts[:3])


def version_tuple(v: Any) -> tuple[int, int, int]:
    norm = normalize_version(v)
    if not norm:
        return (0, 0, 0)
    a, b, c = (int(x) for x in norm.split("."))
    return (a, b, c)


def compare_versions(a: Any, b: Any) -> int:
    """返回 1 表示 a 比 b 新，-1 表示更旧，0 表示相同。"""
    ta, tb = version_tuple(a), version_tuple(b)
    return 1 if ta > tb else (-1 if ta < tb else 0)


def detect_install_mode(root: Path, public_mode: bool = PUBLIC_MODE) -> dict[str, Any]:
    """识别当前部署形态，决定能否自动覆盖更新以及重启方式。"""
    root = Path(root)
    if public_mode:
        return {
            "mode": "public",
            "label": "公开体验版",
            "can_apply": False,
            "auto_update_default": False,
            "restart": "none",
            "hint": "公开体验版由服务器统一维护，不支持在线自动更新。",
        }
    if sys.platform == "darwin" and (
        os.environ.get("VOICETRACE_MAC_SHELL") == "1" or (root / "data" / "mac_app.json").is_file()
    ):
        return {
            "mode": "mac_app",
            "label": "macOS 应用",
            "can_apply": True,
            "auto_update_default": True,
            "restart": "mac_shell",
            "hint": "自动更新会覆盖程序源码（不触碰模型、data 与运行环境），完成后由 macOS 应用壳自动重启检测引擎。",
        }
    exe = ""
    for name in ("声鉴VoiceTrace.exe", "VoiceTrace.exe"):
        if (root / name).is_file():
            exe = name
            break
    portable = (root / "portable.json").is_file()
    has_runtime = (root / "runtime" / "python" / "python.exe").is_file() or (root / "runtime" / "python" / "bin" / "python3").is_file()
    has_venv = (root / ".venv" / "Scripts" / "python.exe").is_file() or (root / ".venv" / "bin" / "python").is_file()
    if portable or (exe and has_runtime):
        return {
            "mode": "portable",
            "label": "便携版",
            "can_apply": True,
            "auto_update_default": True,
            "restart": "launcher",
            "exe": exe,
            "hint": "自动更新会覆盖程序文件（不触碰模型、data 与运行环境），完成后自动重启。",
        }
    if exe and (has_venv or (root / "app.py").is_file()):
        return {
            "mode": "installed",
            "label": "本机安装版",
            "can_apply": True,
            "auto_update_default": True,
            "restart": "launcher",
            "exe": exe,
            "hint": "自动更新会覆盖程序文件（不触碰模型、data 与运行环境），完成后自动重启。",
        }
    if (root / ".git").exists():
        return {
            "mode": "source_git",
            "label": "源码开发目录",
            "can_apply": False,
            "auto_update_default": False,
            "restart": "none",
            "hint": "当前是 git 源码目录：可自动检查新版本，但不会覆盖工作区，请用 git pull 更新。",
        }
    if has_venv or (root / "app.py").is_file():
        return {
            "mode": "source",
            "label": "源码部署",
            "can_apply": True,
            "auto_update_default": True,
            "restart": "server",
            "exe": exe,
            "hint": "自动更新会覆盖程序文件，完成后自动重启本地服务。",
        }
    return {
        "mode": "unknown",
        "label": "未知部署",
        "can_apply": False,
        "auto_update_default": False,
        "restart": "none",
        "hint": "无法识别安装目录，暂不支持自动更新；请前往发行页手动下载。",
    }


def detect_profile(root: Path) -> str:
    """识别安装配置：lite（极速轻量版）或 full（完整版）。"""
    root = Path(root)
    try:
        info = root / "data" / "install_info.txt"
        if info.is_file():
            for line in info.read_text(encoding="utf-8", errors="replace").splitlines():
                s = line.strip()
                if s.lower().startswith("profile="):
                    return "lite" if s.split("=", 1)[1].strip().lower() == "lite" else "full"
    except Exception:  # noqa: BLE001
        pass
    if (root / "lite_app.py").is_file() and not (root / "app.py").is_file():
        return "lite"
    return "full"


def pick_source_asset(assets: list[dict[str, Any]], version: str = "") -> dict[str, Any] | None:
    """从发行版附件中选出源码包（open-source.zip）。"""
    norm = normalize_version(version)
    cands = []
    for a in assets or []:
        name = str(a.get("name") or "").strip()
        url = str(a.get("url") or a.get("browser_download_url") or "").strip()
        if not url or not name.lower().endswith(".zip"):
            continue
        if "open-source" not in name.lower() and "源码" not in name:
            continue
        score = 0
        if norm and norm in name:
            score += 2
        if name.lower().startswith("voicetrace"):
            score += 1
        cands.append((score, {"name": name, "url": url, "size": int(a.get("size") or 0)}))
    if not cands:
        return None
    cands.sort(key=lambda x: -x[0])
    return cands[0][1]


def parse_sha256_text(text: str) -> str:
    m = re.search(r"\b([0-9a-fA-F]{64})\b", str(text or ""))
    return m.group(1).lower() if m else ""


def parse_sha256_for_asset(body: str, asset_name: str) -> str:
    """从 Gitee 发行版正文表格中解析指定附件的 SHA-256。"""
    lines = str(body or "").splitlines()
    for idx, line in enumerate(lines):
        if asset_name and asset_name in line:
            h = parse_sha256_text(line)
            if h:
                return h
            if idx + 1 < len(lines):
                h = parse_sha256_text(lines[idx + 1])
                if h:
                    return h
    return ""


def normalize_assets(raw: Any) -> list[dict[str, Any]]:
    out = []
    for a in raw or []:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name") or "").strip()
        url = str(a.get("browser_download_url") or a.get("download_url") or a.get("url") or "").strip()
        if not name or not url:
            # Gitee 某些接口将 name 放在 browser_download_url 的最后一段
            if url:
                name = url.rsplit("/", 1)[-1]
            else:
                continue
        out.append({
            "name": name,
            "url": url,
            "size": int(a.get("size") or 0),
            "digest": str(a.get("digest") or ""),
        })
    return out


def parse_release_payload(source: str, payload: dict[str, Any]) -> dict[str, Any]:
    tag = str(payload.get("tag_name") or payload.get("name") or "").strip()
    version = normalize_version(tag)
    assets = normalize_assets(payload.get("assets"))
    html_url = str(payload.get("html_url") or payload.get("url") or "").strip()
    if not html_url:
        html_url = (GITEE_RELEASE_PAGE if source == "gitee" else GITHUB_RELEASE_PAGE).format(tag=tag or f"v{version}")
    return {
        "source": source,
        "tag": tag or (f"v{version}" if version else ""),
        "version": version,
        "title": str(payload.get("name") or payload.get("title") or f"声鉴 VoiceTrace {tag}").strip(),
        "body": str(payload.get("body") or payload.get("description") or ""),
        "html_url": html_url,
        "published_at": str(payload.get("published_at") or payload.get("created_at") or ""),
        "assets": assets,
        "prerelease": bool(payload.get("prerelease")),
    }


def expected_sha_for_source(release: dict[str, Any], asset: dict[str, Any]) -> tuple[str, str]:
    """返回 (sha256, 来源说明)。找不到返回 ("", "")。"""
    name = str(asset.get("name") or "")
    # GitHub Release API 新字段 digest: "sha256:..."
    digest = str(asset.get("digest") or "")
    if digest.lower().startswith("sha256:"):
        h = parse_sha256_text(digest.split(":", 1)[1])
        if h:
            return h, "release-digest"
    for a in release.get("assets") or []:
        an = str(a.get("name") or "")
        if an in (name + ".sha256", name + ".sha256.txt", name + ".sha256sum"):
            return str(a.get("url") or ""), "sha256-asset"  # 由调用方下载文本
    h = parse_sha256_for_asset(release.get("body") or "", name)
    if h:
        return h, "release-body"
    return "", ""


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# 允许覆盖的白名单（安全边界：绝不碰 data/models/tools/runtime/.venv/.cache/.git/dist/portable.json）
ALLOWED_TOP_FILES = {
    "app.py",
    "lite_app.py",
    "voice_trace_compute.py",
    "VERSION",
    "README.md",
    "README_EN.md",
    "CHANGELOG.md",
    "RELEASE_NOTES.md",
    "ROADMAP.md",
    "TECHNICAL_REPORT.md",
    "CITATION.cff",
    "MODELS.md",
    "THIRD_PARTY_NOTICES.md",
    "THIRD_PARTY_LICENSES.md",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "GOVERNANCE.md",
    "SUPPORT.md",
    "LICENSE",
    "requirements.txt",
    "requirements-lite.txt",
    "requirements-dev.txt",
    "快速上手.txt",
    "配置清单.md",
    "开源与发布指南.md",
    "启动声鉴.bat",
    "停止声鉴.bat",
    "安装声鉴.bat",
    "一键安装并启动.bat",
    "安装到D盘并创建快捷方式.bat",
    "docker-compose.yml",
    "Dockerfile",
    ".env.example",
    ".gitignore",
}
ALLOWED_DIRS = {"core", "static", "scripts", "docs", "compute_kit", "deploy"}
SKIP_NAMES = {"__pycache__", ".DS_Store", "Thumbs.db"}
SKIP_SUFFIXES = {".pyc", ".pyo", ".log", ".pid"}


def validate_source_dir(source_root: Path, expected_version: str) -> str:
    """确认解压后的更新包完整且版本号与目标一致，返回包内版本号。"""
    source_root = Path(source_root)
    for rel in ("app.py", "core/config.py", "static/index.html", "static/app.js", "static/styles.css"):
        if not (source_root / rel).is_file():
            raise UpdateError(f"更新包不完整：缺少 {rel}")
    try:
        txt = (source_root / "core" / "config.py").read_text(encoding="utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001
        raise UpdateError(f"读取更新包版本失败：{e}") from e
    m = re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']', txt)
    if not m:
        raise UpdateError("更新包 core/config.py 中未找到 APP_VERSION")
    pkg_version = normalize_version(m.group(1))
    if expected_version and pkg_version != normalize_version(expected_version):
        raise UpdateError(f"更新包版本不匹配：期望 {normalize_version(expected_version)}，实际 {pkg_version or m.group(1)}")
    return pkg_version


def safe_extract_source_zip(zip_path: Path, dest_dir: Path, expected_version: str) -> Path:
    """安全解压源码 zip（防目录穿越/符号链接/zip 炸弹/超大解压体积），返回源码根目录。"""
    zip_path = Path(zip_path)
    dest_dir = Path(dest_dir)
    if dest_dir.exists():
        shutil.rmtree(dest_dir, ignore_errors=True)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()
    max_files = 8000
    max_total = 300 * 1024 * 1024
    total = 0
    count = 0
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except Exception as e:  # noqa: BLE001
        raise UpdateError(f"更新包不是有效的 zip：{e}") from e
    with zf:
        infos = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            while name.startswith("./"):
                name = name[2:]
            if not name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise UpdateError(f"更新包含非法路径：{info.filename}")
            parts = PurePosixPath(name).parts
            if any(p == ".." for p in parts):
                raise UpdateError(f"更新包含目录穿越路径：{info.filename}")
            # 符号链接：external_attr 高 16 位为 Unix mode，0o120000 表示软链
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                continue
            count += 1
            total += int(info.file_size or 0)
            if count > max_files or total > max_total:
                raise UpdateError("更新包体积或文件数量异常，已拒绝解压")
            infos.append((name, info))
        if not infos:
            raise UpdateError("更新包为空")
        first_parts = {PurePosixPath(n).parts[0] for n, _ in infos if len(PurePosixPath(n).parts) > 1}
        common_prefix = ""
        if len(first_parts) == 1 and all(len(PurePosixPath(n).parts) > 1 for n, _ in infos):
            common_prefix = next(iter(first_parts)) + "/"
        for name, info in infos:
            rel = name[len(common_prefix):] if common_prefix and name.startswith(common_prefix) else name
            rel = rel.strip("/")
            if not rel:
                continue
            pp = PurePosixPath(rel)
            if any(part in SKIP_NAMES for part in pp.parts):
                continue
            target = (dest_dir / Path(*pp.parts)).resolve()
            try:
                target.relative_to(dest_resolved)
            except ValueError as e:
                raise UpdateError(f"更新包路径越界：{rel}") from e
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst, length=1024 * 1024)
    source_root = dest_dir
    if not (source_root / "app.py").is_file():
        subdirs = [p for p in dest_dir.iterdir() if p.is_dir() and (p / "app.py").is_file()]
        if len(subdirs) == 1:
            source_root = subdirs[0]
        else:
            raise UpdateError("更新包中未找到 app.py")
    validate_source_dir(source_root, expected_version)
    return source_root


def collect_update_files(source_root: Path) -> list[str]:
    """按白名单收集需要覆盖的相对路径（posix）。"""
    source_root = Path(source_root)
    out: list[str] = []
    for name in sorted(ALLOWED_TOP_FILES):
        if (source_root / name).is_file():
            out.append(name)
    for d in sorted(ALLOWED_DIRS):
        base = source_root / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(source_root).parts
            if any(part in SKIP_NAMES for part in rel_parts):
                continue
            if any(part.startswith(".update_") for part in rel_parts):
                continue
            if p.suffix.lower() in SKIP_SUFFIXES:
                continue
            out.append("/".join(rel_parts))
    # 去重并保持稳定顺序
    return list(dict.fromkeys(out))


def apply_staged_source(source_root: Path, root: Path, backup_dir: Path, expected_version: str) -> dict[str, Any]:
    """把解压好的源码白名单覆盖到安装目录，带备份与失败回滚。"""
    source_root = Path(source_root)
    root = Path(root)
    backup_dir = Path(backup_dir)
    pkg_version = validate_source_dir(source_root, expected_version)
    rels = collect_update_files(source_root)
    if "app.py" not in rels or "core/config.py" not in rels:
        raise UpdateError("更新包缺少核心程序文件")
    if backup_dir.exists():
        shutil.rmtree(backup_dir, ignore_errors=True)
    backup_dir.mkdir(parents=True, exist_ok=True)
    applied: list[str] = []
    new_files: list[str] = []
    try:
        for rel in rels:
            src = source_root / Path(*PurePosixPath(rel).parts)
            dst = root / Path(*PurePosixPath(rel).parts)
            if dst.is_dir():
                raise UpdateError(f"目标路径是目录，无法覆盖：{rel}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            if dst.exists():
                bdst = backup_dir / Path(*PurePosixPath(rel).parts)
                bdst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bdst)
            else:
                new_files.append(rel)
            tmp = dst.with_name(dst.name + ".vtnew")
            shutil.copy2(src, tmp)
            os.replace(tmp, dst)
            applied.append(rel)
    except Exception as e:  # noqa: BLE001
        # 回滚已覆盖文件
        for rel in reversed(applied):
            dst = root / Path(*PurePosixPath(rel).parts)
            bsrc = backup_dir / Path(*PurePosixPath(rel).parts)
            try:
                if bsrc.exists():
                    shutil.copy2(bsrc, dst)
                elif rel in new_files and dst.exists():
                    dst.unlink()
            except Exception:  # noqa: BLE001
                log.warning("rollback failed for %s", rel)
        raise UpdateError(f"覆盖程序文件失败，已尝试回滚：{e}") from e
    return {"files": len(applied), "version": pkg_version, "backup_dir": str(backup_dir)}


# --------------------------------------------------------------------------- #
# 状态与设置
# --------------------------------------------------------------------------- #

_LOCK = threading.RLock()
_APPLY_LOCK = threading.Lock()
_MEM: dict[str, Any] = {"result": None, "ts": 0.0, "checked_monotonic": 0.0}
_PROGRESS: dict[str, Any] = {
    "active": False,
    "stage": "idle",
    "message": "",
    "percent": 0,
    "target_version": "",
    "error": "",
    "updated_at": "",
}
_AUTO_STOP = threading.Event()


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def _settings_path(root: Path) -> Path:
    return Path(root) / "data" / "update_settings.json"


def _state_path(root: Path) -> Path:
    return Path(root) / "data" / "update_state.json"


def _progress_path(root: Path) -> Path:
    return Path(root) / "data" / "update_progress.json"


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_settings(root: Path = ROOT) -> dict[str, Any]:
    mode = detect_install_mode(root)
    raw = _read_json(_settings_path(root), {})
    if not isinstance(raw, dict):
        raw = {}
    auto = raw.get("auto_update")
    if not isinstance(auto, bool):
        auto = bool(mode.get("auto_update_default"))
    return {
        "auto_update": auto,
        "auto_update_default": bool(mode.get("auto_update_default")),
        "can_toggle_auto": bool(mode.get("can_apply")),
        "auto_update_user_set": isinstance(raw.get("auto_update"), bool),
    }


def save_settings(root: Path, updates: dict[str, Any]) -> dict[str, Any]:
    mode = detect_install_mode(root)
    cur = load_settings(root)
    data = {"auto_update": cur["auto_update"]}
    if "auto_update" in updates:
        if mode.get("can_apply"):
            data["auto_update"] = bool(updates["auto_update"])
        else:
            data["auto_update"] = False
    _write_json(_settings_path(root), data)
    return load_settings(root)


def auto_update_enabled(root: Path = ROOT) -> bool:
    mode = detect_install_mode(root)
    if not mode.get("can_apply"):
        return False
    return bool(load_settings(root)["auto_update"])


def _set_progress(root: Path, **patch: Any) -> None:
    with _LOCK:
        _PROGRESS.update(patch)
        _PROGRESS["updated_at"] = _now_iso()
        snap = dict(_PROGRESS)
    try:
        _write_json(_progress_path(root), snap)
    except Exception:  # noqa: BLE001
        pass


def get_progress(root: Path = ROOT) -> dict[str, Any]:
    with _LOCK:
        prog = dict(_PROGRESS)
    if prog.get("stage") == "idle":
        persisted = _read_json(_progress_path(root), None)
        if isinstance(persisted, dict):
            prog = persisted
    return prog


# --------------------------------------------------------------------------- #
# 网络查询
# --------------------------------------------------------------------------- #


def _http_get_json(url: str, timeout: float = 6.0) -> dict[str, Any]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    r = requests.get(url, headers=headers, timeout=(3.5, timeout))
    if r.status_code >= 400:
        raise UpdateError(f"HTTP {r.status_code}")
    data = r.json()
    if not isinstance(data, dict):
        raise UpdateError("发行版接口返回格式异常")
    return data


def _fetch_github_release_web(timeout: float = 8.0) -> dict[str, Any]:
    """GitHub API 不可用（常见于未登录 API 限流）时，从公开发行页重定向识别最新版本。

    GitHub Release 附件路径是确定的：`releases/download/<tag>/VoiceTrace-<tag>-open-source.zip`
    及其 `.sha256`，因此只需解析 `/releases/latest` 最终跳转到的 tag，无需调用 API。
    """
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"}
    try:
        r = requests.get(GITHUB_LATEST_PAGE, headers=headers, timeout=(4.0, timeout), allow_redirects=True)
    except Exception as e:  # noqa: BLE001
        raise UpdateError(f"GitHub 发行页不可达：{e}") from e
    if r.status_code >= 400:
        raise UpdateError(f"GitHub 发行页 HTTP {r.status_code}")
    final_url = str(getattr(r, "url", "") or "")
    m = re.search(r"/releases/tag/([^/?#]+)", final_url)
    if not m:
        raise UpdateError("GitHub 发行页未跳转到具体版本标签")
    tag = unquote(m.group(1)).strip()
    version = normalize_version(tag)
    if not version:
        raise UpdateError(f"GitHub 发行页标签无法识别版本号：{tag}")
    tag_q = quote(tag, safe="")
    base = f"https://github.com/{GITHUB_REPO}/releases/download/{tag_q}"
    zip_name = f"VoiceTrace-{tag}-open-source.zip"
    sha_name = zip_name + ".sha256"
    assets = [
        {"name": zip_name, "url": f"{base}/{quote(zip_name, safe='')}", "size": 0, "digest": ""},
        {"name": sha_name, "url": f"{base}/{quote(sha_name, safe='')}", "size": 0, "digest": ""},
    ]
    return {
        "source": "github",
        "tag": tag,
        "version": version,
        "title": f"声鉴 VoiceTrace {tag}",
        "body": "",
        "html_url": final_url or GITHUB_RELEASE_PAGE.format(tag=quote(tag, safe="")),
        "published_at": "",
        "assets": assets,
        "prerelease": False,
    }


def _fetch_release(source: str, timeout: float = 6.0) -> dict[str, Any]:
    if source == "gitee":
        try:
            payload = _http_get_json(GITEE_LATEST_API, timeout=timeout)
        except Exception:  # noqa: BLE001
            # 某些时期 Gitee latest 接口不可用，退回 releases 列表第一条
            headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
            r = requests.get(GITEE_RELEASES_API, params={"page": 1, "per_page": 1}, headers=headers, timeout=(3.5, timeout))
            if r.status_code >= 400:
                raise UpdateError(f"Gitee HTTP {r.status_code}")
            arr = r.json()
            if not isinstance(arr, list) or not arr:
                raise UpdateError("Gitee 没有发行版")
            payload = arr[0]
    elif source == "github":
        try:
            payload = _http_get_json(GITHUB_LATEST_API, timeout=timeout)
        except Exception as e:  # noqa: BLE001
            log.info("github api unavailable (%s), trying public release page", e)
            return _fetch_github_release_web(timeout=max(timeout, 8.0))
        return parse_release_payload(source, payload)
    else:
        raise UpdateError(f"未知发行源：{source}")
    return parse_release_payload(source, payload)


def check_for_update(
    root: Path = ROOT,
    current_version: str = APP_VERSION,
    force: bool = False,
    timeout: float = 6.0,
    cache_seconds: float = 600.0,
) -> dict[str, Any]:
    """检查最新版本；带内存缓存与本地持久化，网络失败时返回可读错误而非抛异常。"""
    root = Path(root)
    mode = detect_install_mode(root)
    settings = load_settings(root)
    if os.environ.get("VOICETRACE_DISABLE_UPDATE", "").strip().lower() in ("1", "true", "yes", "on"):
        return {
            "ok": False,
            "disabled": True,
            "error": "已通过环境变量禁用更新检查",
            "current_version": normalize_version(current_version),
            "latest_version": "",
            "available": False,
            "install": mode,
            "settings": settings,
            "checked_at": _now_iso(),
            "release_url": "",
            "notes": "",
            "sources": [],
        }
    now = time.monotonic()
    with _LOCK:
        cached = _MEM.get("result")
        age = now - float(_MEM.get("checked_monotonic") or 0)
        if not force and isinstance(cached, dict) and age < cache_seconds and cached.get("current_version") == normalize_version(current_version):
            return cached
    if mode.get("mode") == "public":
        result = {
            "ok": True,
            "current_version": normalize_version(current_version),
            "latest_version": normalize_version(current_version),
            "available": False,
            "install": mode,
            "settings": settings,
            "checked_at": _now_iso(),
            "release_url": "",
            "notes": "",
            "sources": [],
            "message": "公开体验版由服务器统一维护",
        }
        with _LOCK:
            _MEM["result"] = result
            _MEM["checked_monotonic"] = now
        return result
    errors: list[str] = []
    releases: list[dict[str, Any]] = []
    for source in ("gitee", "github"):
        try:
            releases.append(_fetch_release(source, timeout=timeout))
        except Exception as e:  # noqa: BLE001
            errors.append(f"{source}: {e}")
            log.info("update check %s failed: %s", source, e)
    if not releases:
        # 网络不可用时，如果上次成功检查过，返回上次结果（标注缓存），方便页面展示
        prev = _read_json(_state_path(root), {})
        prev_result = prev.get("last_result") if isinstance(prev, dict) else None
        if isinstance(prev_result, dict):
            prev_result = dict(prev_result)
            prev_result.update({"ok": False, "stale": True, "error": "；".join(errors) or "检查更新失败（网络不可用）"})
            return prev_result
        return {
            "ok": False,
            "error": "；".join(errors) or "检查更新失败（网络不可用）",
            "current_version": normalize_version(current_version),
            "latest_version": "",
            "available": False,
            "install": mode,
            "settings": settings,
            "checked_at": _now_iso(),
            "release_url": "",
            "notes": "",
            "sources": [],
        }
    # 选版本号最高且非预发布的发行版（若都预发布则取最高）
    stable = [r for r in releases if not r.get("prerelease") and r.get("version")]
    pool = stable or [r for r in releases if r.get("version")]
    pool.sort(key=lambda r: version_tuple(r.get("version")), reverse=True)
    top = pool[0]
    latest = top["version"]
    cur = normalize_version(current_version)
    available = compare_versions(latest, cur) > 0
    sources_out = []
    for r in sorted(releases, key=lambda x: ({"gitee": 0, "github": 1}.get(x["source"], 9))):
        sources_out.append({
            "source": r["source"],
            "tag": r["tag"],
            "version": r["version"],
            "html_url": r["html_url"],
            "published_at": r["published_at"],
            "body": r["body"][:12000],
            "assets": r["assets"],
        })
    release_url = top["html_url"]
    notes = top["body"][:8000]
    result = {
        "ok": True,
        "current_version": cur,
        "latest_version": latest,
        "available": available,
        "install": mode,
        "settings": settings,
        "checked_at": _now_iso(),
        "release_url": release_url,
        "release_name": top.get("title") or f"声鉴 VoiceTrace v{latest}",
        "published_at": top.get("published_at") or "",
        "notes": notes,
        "sources": sources_out,
        "source": top["source"],
        "can_apply": bool(mode.get("can_apply") and available),
        "hash_available": bool(
            any(pick_source_asset(s.get("assets") or [], latest) and expected_sha_for_source(s, pick_source_asset(s.get("assets") or [], latest)) for s in sources_out)
        ),
    }
    with _LOCK:
        _MEM["result"] = result
        _MEM["ts"] = time.time()
        _MEM["checked_monotonic"] = now
    try:
        state = _read_json(_state_path(root), {})
        if not isinstance(state, dict):
            state = {}
        state["last_checked_at"] = result["checked_at"]
        state["last_result"] = {k: v for k, v in result.items() if k != "sources"}
        _write_json(_state_path(root), state)
    except Exception:  # noqa: BLE001
        pass
    return result


def status(root: Path = ROOT, current_version: str = APP_VERSION) -> dict[str, Any]:
    """页面轮询的轻量状态：当前/最新版本、设置、进度；不主动发起网络请求。"""
    root = Path(root)
    mode = detect_install_mode(root)
    settings = load_settings(root)
    with _LOCK:
        result = _MEM.get("result")
    if not isinstance(result, dict) or result.get("current_version") != normalize_version(current_version):
        prev = _read_json(_state_path(root), {})
        last = prev.get("last_result") if isinstance(prev, dict) else None
        if isinstance(last, dict) and last.get("current_version") == normalize_version(current_version):
            result = last
    prog = get_progress(root)
    state = _read_json(_state_path(root), {})
    if not isinstance(state, dict):
        state = {}
    installed = normalize_version(state.get("last_applied") or "")
    if installed and installed == normalize_version(current_version) and prog.get("stage") in ("installed", "restarting", "done"):
        prog = dict(prog)
        prog.update({"active": False, "stage": "done", "percent": 100, "message": f"已更新到 v{installed}", "error": ""})
    return {
        "ok": True,
        "current_version": normalize_version(current_version),
        "latest_version": normalize_version(result.get("latest_version")) if isinstance(result, dict) else "",
        "available": bool(result.get("available")) if isinstance(result, dict) else False,
        "checked_at": result.get("checked_at") if isinstance(result, dict) else "",
        "check_error": result.get("error", "") if isinstance(result, dict) and not result.get("ok") else "",
        "result": result if isinstance(result, dict) else None,
        "install": mode,
        "settings": settings,
        "progress": prog,
        "last_applied": state.get("last_applied") or "",
        "applied_at": state.get("applied_at") or "",
        "previous_version": state.get("previous_version") or "",
    }


# --------------------------------------------------------------------------- #
# 下载与自动更新执行
# --------------------------------------------------------------------------- #


def _download_file(url: str, dest: Path, timeout: float = 30.0, progress: Callable[[int, int], None] | None = None) -> Path:
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    headers = {"User-Agent": USER_AGENT}
    try:
        with requests.get(url, headers=headers, stream=True, timeout=(4.0, timeout)) as r:
            if r.status_code >= 400:
                raise UpdateError(f"下载失败 HTTP {r.status_code}")
            total = int(r.headers.get("Content-Length") or 0)
            got = 0
            last_cb = 0.0
            with part.open("wb") as f:
                for chunk in r.iter_content(64 * 1024):
                    if not chunk:
                        continue
                    f.write(chunk)
                    got += len(chunk)
                    if got > 200 * 1024 * 1024:
                        raise UpdateError("更新包超过 200 MB 上限")
                    if progress and time.monotonic() - last_cb > 0.25:
                        last_cb = time.monotonic()
                        progress(got, total)
        os.replace(part, dest)
        return dest
    except Exception:
        try:
            if part.exists():
                part.unlink()
        except Exception:  # noqa: BLE001
            pass
        raise


def _download_sha_text(url: str, timeout: float = 8.0) -> str:
    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=(3.5, timeout))
    if r.status_code >= 400:
        raise UpdateError(f"校验文件下载失败 HTTP {r.status_code}")
    return parse_sha256_text(r.text)


def _candidate_releases(root: Path, memo_result: dict[str, Any] | None, target_version: str, timeout: float = 6.0) -> list[dict[str, Any]]:
    """汇总可用于下载的发行源（优先已缓存结果，必要时补查 GitHub 作为回退）。"""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for s in (memo_result or {}).get("sources") or []:
        src = str(s.get("source") or "")
        if src and src not in seen:
            seen.add(src)
            out.append(s)
    if "github" not in seen:
        try:
            gh = _fetch_release("github", timeout=timeout)
            if normalize_version(gh.get("version")) == normalize_version(target_version):
                out.append({
                    "source": gh["source"], "tag": gh["tag"], "version": gh["version"],
                    "html_url": gh["html_url"], "published_at": gh["published_at"],
                    "body": gh["body"], "assets": gh["assets"],
                })
        except Exception as e:  # noqa: BLE001
            log.info("supplement github release failed: %s", e)
    # 仅保留版本匹配的源；按 gitee -> github 顺序尝试
    out = [s for s in out if normalize_version(s.get("version")) == normalize_version(target_version)]
    out.sort(key=lambda s: ({"gitee": 0, "github": 1}.get(str(s.get("source")), 9)))
    return out


def apply_update(
    root: Path = ROOT,
    current_version: str = APP_VERSION,
    port: int = 8765,
    target_version: str | None = None,
    trigger: str = "manual",
    schedule_restart: bool = True,
) -> dict[str, Any]:
    """下载、校验并安装更新，随后安排自动重启。调用前请确认当前空闲（后台自动更新会检查）。"""
    root = Path(root)
    mode = detect_install_mode(root)
    if mode.get("mode") == "public":
        raise UpdateError("公开体验版不支持在线更新，请由服务器管理员更新")
    if not mode.get("can_apply"):
        raise UpdateError(mode.get("hint") or "当前部署模式不支持在线自动更新")
    if os.environ.get("VOICETRACE_DISABLE_UPDATE", "").strip().lower() in ("1", "true", "yes", "on"):
        raise UpdateError("当前环境已禁用更新")
    if not _APPLY_LOCK.acquire(blocking=False):
        raise UpdateError("已有更新任务正在进行，请稍候")
    try:
        with _LOCK:
            memo = _MEM.get("result")
        if not isinstance(memo, dict):
            memo = check_for_update(root, current_version, force=True)
        if memo.get("disabled"):
            raise UpdateError(memo.get("error") or "更新检查已禁用")
        if not memo.get("ok") and not memo.get("sources"):
            raise UpdateError(memo.get("error") or "无法连接更新服务器，请检查网络后重试")
        latest = normalize_version(target_version or memo.get("latest_version"))
        if not latest:
            raise UpdateError("无法确定目标版本号")
        cur = normalize_version(current_version)
        if compare_versions(latest, cur) <= 0:
            raise UpdateError(f"当前已是最新版本 v{cur}")
        if not memo.get("sources") or normalize_version(memo.get("latest_version")) != latest:
            memo = check_for_update(root, current_version, force=True)
        candidates = _candidate_releases(root, memo, latest)
        if not candidates:
            raise UpdateError("发行版中没有找到可用于该版本的源码更新包（open-source.zip）")
        updates_dir = root / "data" / "updates"
        updates_dir.mkdir(parents=True, exist_ok=True)
        staging = root / "data" / ".update_staging"
        backup_dir = root / "data" / f".update_backup_v{latest}"
        _set_progress(root, active=True, stage="preparing", message=f"准备更新到 v{latest}…", percent=2, target_version=latest, error="")
        last_error = "没有可用的下载源"
        source_root: Path | None = None
        used_source = ""
        hash_verified = False
        for rel in candidates:
            asset = pick_source_asset(rel.get("assets") or [], latest)
            if not asset:
                last_error = f"{rel.get('source')} 发行版缺少 open-source.zip"
                continue
            src_name = rel.get("source") or "unknown"
            _set_progress(root, stage="downloading", message=f"正在从 {src_name} 下载 v{latest} 程序包…", percent=6)
            zip_path = updates_dir / f"VoiceTrace-v{latest}-open-source.from-{src_name}.zip"
            try:
                def _cb(got: int, total: int) -> None:
                    if total > 0:
                        pct = 6 + min(60, int(got / total * 60))
                        _set_progress(root, stage="downloading", message=f"正在下载 v{latest} 程序包… {got // 1024} / {total // 1024} KB", percent=pct)
                    else:
                        _set_progress(root, stage="downloading", message=f"正在下载 v{latest} 程序包… {got // 1024} KB", percent=25)
                _download_file(asset["url"], zip_path, progress=_cb)
                # 哈希校验：同源 .sha256 附件 / digest / 发行版正文
                expected_sha = ""
                sha_note = ""
                try:
                    exp, note = expected_sha_for_source(rel, asset)
                    if exp and exp.startswith("http"):
                        expected_sha = _download_sha_text(exp)
                        sha_note = "sha256-asset"
                    elif exp:
                        expected_sha = exp
                        sha_note = note
                except Exception as e:  # noqa: BLE001
                    log.info("fetch sha256 failed: %s", e)
                actual_sha = _sha256_file(zip_path)
                if expected_sha:
                    if actual_sha != expected_sha:
                        raise UpdateError(f"SHA-256 校验失败（{src_name}）")
                    hash_verified = True
                _set_progress(root, stage="extracting", message="正在校验更新包结构与版本号…", percent=70)
                source_root = safe_extract_source_zip(zip_path, staging, latest)
                used_source = src_name
                break
            except UpdateError as e:
                last_error = f"{src_name}: {e}"
                log.warning("update source %s failed: %s", src_name, e)
                continue
            except Exception as e:  # noqa: BLE001
                last_error = f"{src_name}: {e}"
                log.warning("update source %s error: %s", src_name, e)
                continue
        if source_root is None:
            _set_progress(root, active=False, stage="error", message="更新失败", percent=0, error=last_error, target_version=latest)
            raise UpdateError(f"更新失败：{last_error}")
        _set_progress(root, stage="installing", message=f"正在安装 v{latest}（保留模型、data 与运行环境）…", percent=82)
        info = apply_staged_source(source_root, root, backup_dir, latest)
        try:
            shutil.rmtree(staging, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass
        # 清理过旧的备份目录，仅保留最近一次
        try:
            for p in (root / "data").glob(".update_backup_v*"):
                if p.is_dir() and p != backup_dir:
                    shutil.rmtree(p, ignore_errors=True)
        except Exception:  # noqa: BLE001
            pass
        # 更新状态文件
        state = _read_json(_state_path(root), {})
        if not isinstance(state, dict):
            state = {}
        state.update({
            "last_applied": latest,
            "previous_version": cur,
            "applied_at": _now_iso(),
            "trigger": trigger,
            "source": used_source,
            "hash_verified": hash_verified,
            "files": info.get("files", 0),
            "backup_dir": str(backup_dir),
        })
        _write_json(_state_path(root), state)
        restarting = False
        restart_note = "更新已安装，请关闭并重新打开声鉴 VoiceTrace"
        if schedule_restart:
            try:
                rinfo = schedule_restart_helper(root, port=port, mode=mode)
                restarting = bool(rinfo.get("spawned"))
                restart_note = rinfo.get("message") or restart_note
                state["restart_scheduled"] = restarting
                state["restart_pid"] = rinfo.get("helper_pid")
                state["restart_at"] = _now_iso()
                _write_json(_state_path(root), state)
            except Exception as e:  # noqa: BLE001
                log.warning("schedule restart failed: %s", e)
                restart_note = f"更新已安装，但自动重启未能启动（{e}），请手动关闭并重新打开软件"
        _set_progress(
            root,
            active=False,
            stage="restarting" if restarting else "installed",
            message=restart_note,
            percent=100 if restarting else 96,
            target_version=latest,
            error="",
        )
        # 让内存缓存失效
        with _LOCK:
            _MEM["result"] = None
            _MEM["checked_monotonic"] = 0.0
        return {
            "ok": True,
            "installed_version": latest,
            "previous_version": cur,
            "restarting": restarting,
            "restart_required": not restarting,
            "message": restart_note,
            "source": used_source,
            "hash_verified": hash_verified,
            "files": info.get("files", 0),
            "backup_dir": str(backup_dir),
            "helper_pid": rinfo.get("helper_pid") if schedule_restart and "rinfo" in locals() else None,
        }
    except UpdateError as e:
        _set_progress(root, active=False, stage="error", message="更新失败", error=str(e))
        raise
    except Exception as e:  # noqa: BLE001
        log.exception("apply_update unexpected error")
        _set_progress(root, active=False, stage="error", message="更新失败", error=str(e))
        raise UpdateError(f"更新失败：{e}") from e
    finally:
        _APPLY_LOCK.release()


def _ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _find_python_for_restart(root: Path, mode: str) -> Path | None:
    root = Path(root)
    cands = []
    if mode == "portable":
        cands += [
            root / "runtime" / "python" / "python.exe",
            root / "runtime" / "python" / "bin" / "python3",
            root / ".venv" / "Scripts" / "python.exe",
            root / ".venv" / "bin" / "python",
        ]
    else:
        cands += [
            root / ".venv" / "Scripts" / "python.exe",
            root / ".venv" / "bin" / "python",
            root / "runtime" / "python" / "python.exe",
            root / "runtime" / "python" / "bin" / "python3",
        ]
    for p in cands:
        if p.is_file():
            return p
    try:
        cur = Path(sys.executable)
        if cur.is_file():
            return cur
    except Exception:  # noqa: BLE001
        pass
    return None


def _build_restart_script() -> str:
    """生成 Windows PowerShell 重启助手（纯 ASCII，避免编码差异）。"""
    return r'''param(
  [int]$OldPid = 0,
  [int]$Port = 8765,
  [string]$Root = '',
  [string]$PythonExe = '',
  [string]$ExePath = '',
  [string]$Mode = 'source',
  [string]$AppModule = 'app:app'
)
$ErrorActionPreference = 'SilentlyContinue'
Start-Sleep -Milliseconds 2300
function Get-ListenerPid([int]$p) {
  try {
    $c = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction Stop | Select-Object -First 1
    if ($c -and $c.OwningProcess) { return [int]$c.OwningProcess }
  } catch {}
  try {
    $lines = netstat.exe -ano -p tcp | Select-String -Pattern (":" + $p + "\s+.*LISTENING\s+(\d+)")
    foreach ($m in $lines) {
      if ($m.Matches.Count -gt 0) { return [int]$m.Matches[0].Groups[1].Value }
    }
  } catch {}
  return -1
}
function Test-VoiceTracePython([int]$procId) {
  if ($procId -le 0) { return $false }
  try {
    $p = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $procId) -ErrorAction Stop
    if (-not $p -or -not $p.Name) { return $false }
    if ($p.Name -notmatch '^pythonw?\.exe$') { return $false }
    $cmd = [string]$p.CommandLine
    return ($cmd -match 'uvicorn' -and $cmd -match '(lite_)?app:app')
  } catch { return $false }
}
$launcher = $null
if ($OldPid -gt 0) {
  try {
    $old = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $OldPid) -ErrorAction Stop
    if ($old -and $old.ParentProcessId) {
      $parent = Get-CimInstance Win32_Process -Filter ("ProcessId=" + [int]$old.ParentProcessId) -ErrorAction Stop
      if ($parent -and $parent.Name -match 'VoiceTrace') { $launcher = $parent }
    }
  } catch {}
}
$listener = Get-ListenerPid $Port
if ($listener -gt 0 -and (Test-VoiceTracePython $listener)) {
  Stop-Process -Id $listener -Force -ErrorAction SilentlyContinue
} elseif ($OldPid -gt 0 -and (Test-VoiceTracePython $OldPid)) {
  Stop-Process -Id $OldPid -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 600
# Wait until port is released (max 5 s)
for ($i = 0; $i -lt 25; $i++) {
  $lp = Get-ListenerPid $Port
  if ($lp -le 0) { break }
  if (Test-VoiceTracePython $lp) { Stop-Process -Id $lp -Force -ErrorAction SilentlyContinue }
  Start-Sleep -Milliseconds 200
}
if (($Mode -eq 'portable' -or $Mode -eq 'installed') -and $launcher -and $ExePath -and (Test-Path -LiteralPath $ExePath)) {
  Stop-Process -Id ([int]$launcher.ProcessId) -Force -ErrorAction SilentlyContinue
  Start-Sleep -Milliseconds 500
  Start-Process -FilePath $ExePath -ArgumentList @('--no-browser', ("--port=" + $Port)) -WorkingDirectory $Root | Out-Null
  exit 0
}
if (-not $PythonExe -or -not (Test-Path -LiteralPath $PythonExe)) { exit 1 }
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$env:HF_HUB_OFFLINE = '1'
$env:TRANSFORMERS_OFFLINE = '1'
$env:HF_HUB_DISABLE_TELEMETRY = '1'
$env:HF_HOME = Join-Path $Root '.cache\hf'
$env:TORCH_HOME = Join-Path $Root '.cache\torch'
$env:MPLCONFIGDIR = Join-Path $Root 'data\.mplconfig'
$env:NUMBA_CACHE_DIR = Join-Path $Root 'data\.numba_cache'
$env:PYTHONPATH = $Root + [IO.Path]::PathSeparator + (Join-Path $Root 'tools\mp_libs')
$env:VOICETRACE_PORT = "$Port"
if (Test-Path Env:PYTHONHOME) { Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue }
$outLog = Join-Path $Root 'data\server.out.log'
$errLog = Join-Path $Root 'data\server.err.log'
try { Set-Content -LiteralPath $outLog -Value '' -Encoding UTF8 } catch {}
try { Set-Content -LiteralPath $errLog -Value '' -Encoding UTF8 } catch {}
Start-Process -FilePath $PythonExe -ArgumentList @('-m','uvicorn',$AppModule,'--host','127.0.0.1','--port',"$Port") -WorkingDirectory $Root -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog | Out-Null
'''


def _sh_quote(value: Any) -> str:
    return "'" + str(value).replace("'", "'\"'\"'") + "'"


def _schedule_restart_darwin(
    root: Path,
    port: int,
    mode_name: str,
    old_pid: int | None,
    profile: str,
) -> dict[str, Any]:
    """macOS 重启助手：等待接口返回后停止旧 uvicorn；App 壳模式由 Swift 壳自动拉起，源码模式用 nohup 重启。"""
    python_exe = _find_python_for_restart(root, mode_name)
    shell_managed = os.environ.get("VOICETRACE_MAC_SHELL") == "1" or mode_name == "mac_app"
    if not shell_managed and not python_exe:
        return {"spawned": False, "message": "缺少 Python 运行环境，请手动重新打开声鉴 VoiceTrace", "helper_pid": None}
    app_module = "lite_app:app" if profile == "lite" else "app:app"
    script_path = root / "data" / "_restart_after_update.sh"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    out_log = root / "data" / "server.out.log"
    err_log = root / "data" / "server.err.log"
    script = f"""#!/bin/sh
PORT={int(port)}
OLD_PID={int(old_pid if old_pid is not None else os.getpid())}
ROOT={_sh_quote(root)}
PY={_sh_quote(python_exe or "")}
APP_MODULE={_sh_quote(app_module)}
SHELL_MANAGED={'1' if shell_managed else '0'}
sleep 2.3

kill_vt_pid() {{
  pid="$1"
  [ -z "$pid" ] && return 0
  [ "$pid" -le 1 ] && return 0
  cmd=$(ps -p "$pid" -o command= 2>/dev/null || true)
  case "$cmd" in
    *uvicorn*app:app*|*python*uvicorn*) kill "$pid" 2>/dev/null || true ;;
  esac
}}

LISTENERS=$(lsof -tiTCP:"$PORT" -sTCP:LISTEN 2>/dev/null || true)
for pid in $LISTENERS; do kill_vt_pid "$pid"; done
if [ "$OLD_PID" -gt 1 ]; then kill_vt_pid "$OLD_PID"; fi
sleep 0.6
i=0
while [ "$i" -lt 25 ]; do
  STILL=$(lsof -tiTCP:"$PORT" -sTCP:LISTEN 2>/dev/null || true)
  if [ -z "$STILL" ]; then break; fi
  for pid in $STILL; do kill_vt_pid "$pid"; done
  sleep 0.2
  i=$((i + 1))
done

if [ "$SHELL_MANAGED" = "1" ]; then
  exit 0
fi
if [ -z "$PY" ] || [ ! -x "$PY" ]; then exit 1; fi
export PYTHONIOENCODING=utf-8
export PYTHONUTF8=1
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1
export HF_HUB_DISABLE_TELEMETRY=1
export HF_HOME="$ROOT/.cache/hf"
export TORCH_HOME="$ROOT/.cache/torch"
export MPLCONFIGDIR="$ROOT/data/.mplconfig"
export NUMBA_CACHE_DIR="$ROOT/data/.numba_cache"
export PYTHONPATH="$ROOT:$ROOT/tools/mp_libs"
export VOICETRACE_PORT="$PORT"
export PYTORCH_ENABLE_MPS_FALLBACK=1
unset PYTHONHOME
mkdir -p "$ROOT/data"
cd "$ROOT" || exit 1
: > {_sh_quote(out_log)}
: > {_sh_quote(err_log)}
nohup "$PY" -m uvicorn "$APP_MODULE" --host 127.0.0.1 --port "$PORT" >> {_sh_quote(out_log)} 2>> {_sh_quote(err_log)} </dev/null &
"""
    script_path.write_text(script, encoding="utf-8")
    try:
        os.chmod(script_path, 0o755)
    except Exception:  # noqa: BLE001
        pass
    p = subprocess.Popen(
        ["/bin/sh", str(script_path)],
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        start_new_session=True,
    )
    msg = "更新已安装，正在自动重启并加载新版本…"
    if shell_managed:
        msg = "更新已安装，正在重启检测引擎并加载新版本…"
    return {"spawned": True, "helper_pid": p.pid, "message": msg, "script": str(script_path)}


def schedule_restart_helper(
    root: Path = ROOT,
    port: int = 8765,
    mode: dict[str, Any] | None = None,
    old_pid: int | None = None,
) -> dict[str, Any]:
    """写入并启动重启助手；不支持的平台或缺少环境时返回 spawned=False（前端提示手动重启）。"""
    root = Path(root)
    if sys.platform == "darwin":
        mode_info = mode or detect_install_mode(root)
        return _schedule_restart_darwin(
            root, int(port), str(mode_info.get("mode") or "source"), old_pid, detect_profile(root)
        )
    if os.name != "nt":
        return {"spawned": False, "message": "当前系统不支持自动重启，请手动重启声鉴服务完成更新", "helper_pid": None}
    mode_info = mode or detect_install_mode(root)
    mode_name = str(mode_info.get("mode") or "source")
    python_exe = _find_python_for_restart(root, mode_name)
    exe_path = ""
    for name in ("声鉴VoiceTrace.exe", "VoiceTrace.exe"):
        if (root / name).is_file():
            exe_path = str(root / name)
            break
    if mode_name in ("portable", "installed") and not exe_path and not python_exe:
        return {"spawned": False, "message": "缺少可执行文件，请手动重新打开软件", "helper_pid": None}
    script_path = root / "data" / "_restart_after_update.ps1"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(_build_restart_script(), encoding="utf-8-sig")
    ps = shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh") or "powershell.exe"
    args = [
        ps, "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(script_path),
        "-OldPid", str(int(old_pid if old_pid is not None else os.getpid())),
        "-Port", str(int(port)),
        "-Root", str(root),
        "-PythonExe", str(python_exe or ""),
    ]
    if exe_path:
        args += ["-ExePath", str(exe_path)]
    args += ["-Mode", mode_name, "-AppModule", ("lite_app:app" if detect_profile(root) == "lite" else "app:app")]
    creationflags = 0
    # 注意：powershell.exe 在 DETACHED_PROCESS 下会直接退出不执行脚本；
    # 使用 CREATE_NO_WINDOW 隐藏窗口更可靠。
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        creationflags |= subprocess.CREATE_NO_WINDOW
    if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        creationflags |= subprocess.CREATE_NEW_PROCESS_GROUP
    p = subprocess.Popen(
        args,
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
    )
    msg = "更新已安装，正在自动重启并加载新版本…"
    if mode_name in ("portable", "installed") and exe_path:
        msg = "更新已安装，正在自动重启启动器与检测引擎…"
    return {"spawned": True, "helper_pid": p.pid, "message": msg, "script": str(script_path)}


# --------------------------------------------------------------------------- #
# 后台自动检查 / 自动更新
# --------------------------------------------------------------------------- #


def start_auto_update_loop(
    root: Path = ROOT,
    current_version: str = APP_VERSION,
    port: int = 8765,
    is_idle: Callable[[], bool] | None = None,
    startup_delay: float = 5.0,
    interval_seconds: float = 6 * 3600,
) -> threading.Thread | None:
    """启动后台自动检查线程。公开版、禁用环境变量或已有线程时不启动。"""
    if PUBLIC_MODE or os.environ.get("VOICETRACE_DISABLE_UPDATE", "").strip().lower() in ("1", "true", "yes", "on"):
        return None
    if _AUTO_STOP.is_set():
        return None
    mode = detect_install_mode(root)

    def _loop() -> None:
        if _AUTO_STOP.wait(max(0.0, float(startup_delay))):
            return
        while not _AUTO_STOP.is_set():
            try:
                res = check_for_update(root, current_version, force=False)
                if res.get("available") and mode.get("can_apply") and auto_update_enabled(root):
                    idle = True if is_idle is None else bool(is_idle())
                    if idle:
                        log.info("auto update: installing v%s (current v%s)", res.get("latest_version"), current_version)
                        out = apply_update(
                            root=root,
                            current_version=current_version,
                            port=port,
                            target_version=res.get("latest_version"),
                            trigger="auto",
                            schedule_restart=True,
                        )
                        log.info("auto update result: %s", out)
                        if out.get("restarting"):
                            return
                    else:
                        log.info("auto update: v%s available, waiting for idle", res.get("latest_version"))
            except UpdateError as e:
                log.warning("auto update failed: %s", e)
            except Exception as e:  # noqa: BLE001
                log.warning("auto update loop error: %s", e)
            if _AUTO_STOP.wait(float(interval_seconds)):
                return

    t = threading.Thread(target=_loop, daemon=True, name="vt-updater")
    t.start()
    return t


def stop_auto_update_loop() -> None:
    _AUTO_STOP.set()


def reset_memory_cache() -> None:
    """测试辅助：清空内存缓存与进度。"""
    with _LOCK:
        _MEM["result"] = None
        _MEM["ts"] = 0.0
        _MEM["checked_monotonic"] = 0.0
        _PROGRESS.update({
            "active": False, "stage": "idle", "message": "", "percent": 0,
            "target_version": "", "error": "", "updated_at": "",
        })
    _AUTO_STOP.clear()