#!/usr/bin/env python3
"""声鉴 VoiceTrace · 独立算力工具（不需要启动主软件 / Web 前端）。

用途：
  1. 只下载 / 检查模型，不运行任何界面：
         python voice_trace_compute.py download
         python voice_trace_compute.py check
  2. 把本机变成无界面算力节点，通过 API 把 GPU 算力借给别的 VoiceTrace：
         python voice_trace_compute.py serve --host 0.0.0.0 --port 8766
  3. 不开任何服务、命令行直接检测一个文件：
         python voice_trace_compute.py analyze "视频或音频.mp4"
  4. 查看版本与模型目录：
         python voice_trace_compute.py info

Windows 普通用户可直接使用算力套件里的：
  「仅下载模型.bat」「一键部署算力节点.bat」「启动算力节点.bat」。
"""
from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _fix_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _app_version() -> str:
    try:
        import re
        txt = (ROOT / "core" / "config.py").read_text(encoding="utf-8")
        m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', txt)
        return m.group(1) if m else "?"
    except Exception:
        return "?"


def _lan_ips() -> list[str]:
    ips: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                ips.append(ip)
        finally:
            s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def cmd_download(args: argparse.Namespace) -> int:
    script = ROOT / "scripts" / "setup_models.py"
    if not script.exists():
        print(f"[错误] 找不到模型下载脚本：{script}", file=sys.stderr)
        return 2
    argv = [sys.executable, "-u", str(script)]
    if args.check:
        argv.append("--check")
    argv.extend(args.groups or [])
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    print(f"[模型] 使用 Python: {sys.executable}")
    print(f"[模型] 目标目录: {ROOT / 'models'}")
    proc = subprocess.run(argv, cwd=str(ROOT), env=env)
    return int(proc.returncode)


def cmd_info(args: argparse.Namespace) -> int:
    from core.config import MODELS_DIR, ROOT as CFG_ROOT, SR
    print(f"声鉴 VoiceTrace 算力工具  v{_app_version()}")
    print(f"程序目录: {CFG_ROOT}")
    print(f"模型目录: {MODELS_DIR}")
    print(f"Python  : {sys.executable} ({sys.version.split()[0]})")
    print(f"采样率  : {SR} Hz")
    try:
        import torch
        print(f"PyTorch : {torch.__version__}  CUDA={torch.cuda.is_available()}  "
              f"GPU={torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU'}")
    except Exception as e:  # noqa: BLE001
        print(f"PyTorch : 不可用（{type(e).__name__}: {e}）")
    try:
        import fastapi, uvicorn, requests  # noqa: F401
        print("Web 依赖: fastapi / uvicorn / requests 已安装")
    except Exception as e:  # noqa: BLE001
        print(f"Web 依赖: 不完整（{e}）；算力节点需要 pip install -r requirements.txt")
    try:
        import contextlib
        import io
        sys.path.insert(0, str(ROOT / "scripts"))
        import setup_models as sm
        with contextlib.redirect_stdout(io.StringIO()):
            missing = list(sm.hf_models(True, sm.ALL_GROUPS)) + list(sm.sofia(True)) + list(sm.mediapipe(True))
        print(f"模型状态: {'全部就绪' if not missing else f'缺失 {len(missing)} 项（运行 download 补齐）'}")
    except Exception as e:  # noqa: BLE001
        print(f"模型状态: 检查失败（{e}）")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    try:
        import uvicorn
        from core.compute_node import create_node_app, resolve_api_key, KEY_FILENAME
        from core.config import DATA_DIR
    except Exception as e:  # noqa: BLE001
        print(f"[错误] 启动算力节点缺少依赖或文件：{type(e).__name__}: {e}", file=sys.stderr)
        print("请先运行 一键部署算力节点.bat，或在当前 Python 环境执行：pip install -r requirements.txt", file=sys.stderr)
        return 2
    bind_host = args.host or os.environ.get("VOICETRACE_COMPUTE_HOST") or "127.0.0.1"
    port = int(args.port or os.environ.get("VOICETRACE_COMPUTE_PORT") or 8766)
    key = resolve_api_key(args.api_key)
    key_file = DATA_DIR / KEY_FILENAME
    app = create_node_app(api_key=key, node_name=args.node_name, data_dir=args.data_dir)
    ver = _app_version()
    print("=" * 72)
    print(f"  声鉴 VoiceTrace 算力节点  v{ver}")
    print("=" * 72)
    print(f"  节点名称 : {app.state.compute_node['node_name']}")
    print(f"  监听地址 : http://{bind_host}:{port}")
    if bind_host in ("0.0.0.0", "::"):
        print(f"  本机访问 : http://127.0.0.1:{port}")
        for ip in _lan_ips():
            print(f"  局域网   : http://{ip}:{port}")
    else:
        print(f"  访问地址 : http://{bind_host}:{port}")
    src = "命令行/环境变量指定" if (args.api_key or os.environ.get("VOICETRACE_COMPUTE_KEY")) else f"自动生成并保存于 {key_file}"
    print(f"  API Key  : {key}   （{src}）")
    print("  健康检查 : curl -H \"Authorization: Bearer <API Key>\" http://127.0.0.1:%d/api/v1/compute/health" % port)
    print("  主软件   : 打开「算力设置」→ 填 API 地址与 API Key → 测试连接 → 保存并切换远程算力")
    print("  安全提醒 : 只监听局域网/可信网络；公网使用请套 HTTPS 反向代理或内网穿透并保持 Key 保密")
    print("  不支持   : 远程实时麦克风（需本机算力）；文件检测与同曲鉴定均支持")
    print("  停止服务 : 在本窗口按 Ctrl+C")
    print("=" * 72, flush=True)
    try:
        uvicorn.run(app, host=bind_host, port=port, log_level="info")
    except KeyboardInterrupt:
        pass
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    src = Path(args.input).expanduser().resolve()
    if not src.exists() or not src.is_file():
        print(f"[错误] 输入文件不存在：{src}", file=sys.stderr)
        return 2
    try:
        from core.models import ModelManager
        from core.pipeline import process_file
        from core.config import DATA_DIR, APP_VERSION
    except Exception as e:  # noqa: BLE001
        print(f"[错误] 加载检测引擎失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 2
    job_id = "cli" + time.strftime("%m%d%H%M%S")
    workdir = Path(args.workdir).expanduser().resolve() if args.workdir else (DATA_DIR / "compute_cli" / job_id)
    workdir.mkdir(parents=True, exist_ok=True)
    manager = ModelManager()
    print(f"[检测] v{APP_VERSION} · {src.name} ({src.stat().st_size / 1024 / 1024:.1f} MB) · 模式={args.mode}")
    print(f"[检测] 工作目录：{workdir}")

    def emit(ev: dict) -> None:
        if not isinstance(ev, dict) or ev.get("type") != "progress":
            return
        pct = ev.get("pct")
        pct_s = f"{float(pct):5.1f}%" if isinstance(pct, (int, float)) else "  …  "
        print(f"  [{pct_s}] {ev.get('label') or ev.get('stage') or ''}", flush=True)

    t0 = time.time()
    try:
        res = process_file(src, workdir, src.name, args.mode, manager, emit=emit, job_id=job_id, file_size=src.stat().st_size)
    except Exception as e:  # noqa: BLE001
        print(f"[错误] 检测失败：{type(e).__name__}: {e}", file=sys.stderr)
        return 1
    rp = workdir / "result.json"
    if args.out:
        out = Path(args.out).expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rp.read_text(encoding="utf-8"), encoding="utf-8")
        rp_display = out
    else:
        rp_display = rp
    verdict = res.get("verdict") or {}
    score = res.get("score") or {}
    p_ai = score.get("p_ai")
    if p_ai is None:
        p_ai = score.get("p_ai_after_music")
    if p_ai is None:
        p_ai = score.get("p_ai_audio_only")
    print("-" * 60)
    print(f"结论：{verdict.get('label') or verdict.get('headline') or '—'}")
    if p_ai is not None:
        try:
            print(f"综合 AI 概率：{float(p_ai):.2f}%")
        except Exception:
            pass
    if verdict.get("headline"):
        print(f"说明：{verdict.get('headline')}")
    print(f"耗时：{time.time() - t0:.1f} 秒")
    print(f"结果 JSON：{rp_display}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="voice_trace_compute.py",
        description="声鉴 VoiceTrace 独立算力工具：下载模型 / 无界面算力节点 API / 命令行检测（无需启动主软件）",
        epilog="示例：python voice_trace_compute.py download  |  serve --host 0.0.0.0 --port 8766  |  analyze 样本.mp4",
    )
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("download", help="只下载模型权重（不启动界面/节点）")
    d.add_argument("groups", nargs="*", help="可选分组：core extra vision music sofia mediapipe（默认全部）")
    d.add_argument("--check", action="store_true", help="只检查已有文件，不下载")
    d.set_defaults(func=cmd_download)

    c = sub.add_parser("check", help="检查模型是否齐全（等价于 download --check）")
    c.set_defaults(func=lambda _a: cmd_download(argparse.Namespace(groups=[], check=True)))

    i = sub.add_parser("info", help="查看版本、GPU、依赖与模型状态")
    i.set_defaults(func=cmd_info)

    s = sub.add_parser("serve", help="启动无界面算力节点（REST API，Bearer Key 鉴权）")
    s.add_argument("--host", default=None, help="监听地址，默认 127.0.0.1；局域网共享用 0.0.0.0")
    s.add_argument("--port", type=int, default=None, help="监听端口，默认 8766")
    s.add_argument("--api-key", default=None, help="指定 API Key；不填则读环境变量或自动生成保存")
    s.add_argument("--node-name", default=None, help="节点名称（显示在主软件算力设置中）")
    s.add_argument("--data-dir", default=None, help="任务临时目录，默认 data/compute_node")
    s.set_defaults(func=cmd_serve)

    a = sub.add_parser("analyze", help="命令行直接检测一个音视频文件（不启动 Web 服务）")
    a.add_argument("input", help="待检测的音频或视频文件路径")
    a.add_argument("--mode", choices=["auto", "speech", "song"], default="auto", help="内容模式，默认 auto")
    a.add_argument("--out", default=None, help="另存结果 JSON 到指定路径")
    a.add_argument("--workdir", default=None, help="指定工作目录（保存图谱、结果等），默认 data/compute_cli/<id>")
    a.set_defaults(func=cmd_analyze)
    return p


def main(argv: list[str] | None = None) -> int:
    _fix_console_encoding()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())