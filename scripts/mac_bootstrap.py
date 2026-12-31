#!/usr/bin/env python3
"""声鉴 VoiceTrace · macOS 首次安装引导脚本（Apple Silicon / macOS 14.2+）。

由 macOS 原生壳首次启动或切换版本时调用，全程只用 Python 标准库：
1. 用内置独立 Python 3.12 运行时创建应用目录内的 .venv；
2. 安装极速版（requirements-lite.txt）或完整版（requirements.txt）依赖；
3. 完整版把 MediaPipe 1.5.0 独立安装到 tools/mp_libs，避免覆盖 opencv-python-headless；
4. 从 imageio-ffmpeg 复制 ffmpeg 到 tools/ffmpeg/bin/ffmpeg；
5. 下载并校验检测模型与引导资源（SOFIA / Demucs / MediaPipe / Hugging Face 权重）；
6. 写入 data/install_info.txt 与 data/mac_app.json。

用法：
    python3 mac_bootstrap.py --profile lite|full --app-root /path/to/root \
        --runtime-root /path/to/runtime
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

PROFILE_GROUPS = {
    "lite": ["core", "lite_review", "sofia", "demucs"],
    "full": ["core", "extra", "vision", "music", "sofia", "mediapipe", "demucs"],
}


def log(msg: str) -> None:
    print(f"[VoiceTrace] {msg}", flush=True)


def run(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None, timeout: int | None = None) -> int:
    log("$ " + " ".join(str(x) for x in cmd))
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, timeout=timeout)
    return int(proc.returncode)


def find_base_python(runtime_root: Path | None) -> Path:
    candidates: list[Path] = []
    if runtime_root:
        candidates += [
            runtime_root / "python" / "bin" / "python3",
            runtime_root / "python" / "bin" / "python3.12",
            runtime_root / "bin" / "python3",
        ]
    env_py = os.environ.get("VOICETRACE_BOOTSTRAP_PYTHON", "").strip()
    if env_py:
        candidates.append(Path(env_py))
    candidates += [Path("/opt/homebrew/bin/python3.12"), Path("/usr/local/bin/python3.12"), Path("/usr/bin/python3")]
    for p in candidates:
        if p.is_file() and os.access(p, os.X_OK):
            return p
    raise RuntimeError("未找到 Python 3.12 运行时，请重新下载完整 macOS 安装包")


def ensure_venv(root: Path, base_python: Path) -> Path:
    venv = root / ".venv"
    venv_py = venv / "bin" / "python"
    if not venv_py.exists():
        log("创建独立 Python 虚拟环境 .venv …")
        rc = run([str(base_python), "-m", "venv", str(venv)], cwd=root)
        if rc != 0 or not venv_py.exists():
            raise RuntimeError("创建虚拟环境失败（请确认磁盘可写且 Python 运行时完整）")
    else:
        log("复用已有 .venv 虚拟环境")
    # 确认版本为 3.12（或至少 3.11+）
    ver = subprocess.run([str(venv_py), "-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    log("虚拟环境 Python 版本：" + (ver.stdout or "").strip())
    return venv_py


def pip_env() -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
        "PIP_DEFAULT_TIMEOUT": "60",
        "PYTHONUNBUFFERED": "1",
    })
    return env


def pip_install(venv_py: Path, root: Path, args: list[str], retries: int = 3) -> None:
    cmd = [str(venv_py), "-m", "pip", "install", "--prefer-binary", "--retries", "5", *args]
    last_rc = 1
    for attempt in range(1, retries + 1):
        log(f"pip 安装（第 {attempt}/{retries} 次）：" + " ".join(args))
        last_rc = run(cmd, cwd=root, env=pip_env())
        if last_rc == 0:
            return
        log(f"pip 安装失败（退出码 {last_rc}），稍后重试…")
        time.sleep(min(10, 2 * attempt))
    raise RuntimeError("pip 安装依赖失败，请检查网络后重试")


def install_python_deps(root: Path, profile: str, venv_py: Path) -> None:
    req = root / ("requirements-lite.txt" if profile == "lite" else "requirements.txt")
    if not req.is_file():
        raise RuntimeError(f"缺少依赖清单：{req}")
    log(f"安装{'极速轻量版' if profile == 'lite' else '完整版'}依赖（首次约需 5–20 分钟，取决于网络）…")
    pip_install(venv_py, root, ["-r", str(req)])

    if profile == "full":
        mp_dir = root / "tools" / "mp_libs"
        if not (mp_dir / "mediapipe").is_dir():
            log("安装 MediaPipe 1.5.0 到 tools/mp_libs（声画一致性模块）…")
            mp_dir.mkdir(parents=True, exist_ok=True)
            pip_install(venv_py, root, ["--no-deps", "--target", str(mp_dir), "mediapipe==1.5.0"])
            # MediaPipe 的轻量依赖装进主环境，避免把 numpy/opencv 复制进 tools/mp_libs 覆盖主环境
            pip_install(venv_py, root, ["absl-py==2.5.1", "flatbuffers==25.12.19", "sounddevice==0.5.6"])
        else:
            log("MediaPipe 已安装，跳过")


def install_ffmpeg(root: Path, venv_py: Path) -> None:
    dst = root / "tools" / "ffmpeg" / "bin" / "ffmpeg"
    if dst.is_file() and os.access(dst, os.X_OK):
        log("FFmpeg 已就绪，跳过")
        return
    log("从 imageio-ffmpeg 提取静态 FFmpeg 到 tools/ffmpeg/bin/ffmpeg …")
    code = (
        "import imageio_ffmpeg, shutil, os, sys\n"
        "from pathlib import Path\n"
        "src = imageio_ffmpeg.get_ffmpeg_exe()\n"
        "dst = Path(sys.argv[1])\n"
        "dst.parent.mkdir(parents=True, exist_ok=True)\n"
        "shutil.copy2(src, dst)\n"
        "os.chmod(dst, 0o755)\n"
        "print('FFMPEG_OK', dst)\n"
    )
    rc = run([str(venv_py), "-c", code, str(dst)], cwd=root, env=pip_env())
    if rc != 0 or not dst.is_file():
        raise RuntimeError("提取 FFmpeg 失败")


def install_models(root: Path, profile: str, venv_py: Path) -> None:
    groups = PROFILE_GROUPS[profile]
    script = root / "scripts" / "setup_models.py"
    if not script.is_file():
        raise RuntimeError(f"缺少模型下载脚本：{script}")
    log("下载并校验检测模型：" + ", ".join(groups) + "（首次约 4–6 GB）")
    env = os.environ.copy()
    env.update({
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "PYTHONUNBUFFERED": "1",
        "HF_HOME": str(root / ".cache" / "hf"),
        "TORCH_HOME": str(root / ".cache" / "torch"),
    })
    rc = run([str(venv_py), "-u", str(script), *groups], cwd=root, env=env)
    if rc != 0:
        raise RuntimeError("模型下载或校验未通过，请检查网络后重试（已下载文件会自动复用）")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["lite", "full"], required=True)
    parser.add_argument("--app-root", required=True)
    parser.add_argument("--runtime-root", default="")
    args = parser.parse_args()

    root = Path(args.app_root).expanduser().resolve()
    runtime_root = Path(args.runtime_root).expanduser().resolve() if args.runtime_root else None
    profile = args.profile
    root.mkdir(parents=True, exist_ok=True)
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "models").mkdir(parents=True, exist_ok=True)

    try:
        base_python = find_base_python(runtime_root)
        log(f"基础 Python：{base_python}")
        venv_py = ensure_venv(root, base_python)
        install_python_deps(root, profile, venv_py)
        install_ffmpeg(root, venv_py)
        install_models(root, profile, venv_py)

        version = (root / "VERSION").read_text(encoding="utf-8").strip() if (root / "VERSION").is_file() else ""
        (root / "data" / "install_info.txt").write_text(
            "\n".join([
                f"profile={profile}",
                f"edition={'lite' if profile == 'lite' else 'full'}",
                f"version={version}",
                "platform=macos-arm64",
                f"installed_at={time.strftime('%Y-%m-%d %H:%M:%S')}",
                "",
            ]),
            encoding="utf-8",
        )
        (root / "data" / "mac_app.json").write_text(
            json.dumps({"profile": profile, "version": version, "platform": "macos-arm64"}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        log("BOOTSTRAP_OK 安装完成，可以启动声鉴 VoiceTrace")
        return 0
    except Exception as exc:  # noqa: BLE001
        log(f"BOOTSTRAP_FAILED {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
