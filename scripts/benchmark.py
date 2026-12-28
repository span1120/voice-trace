#!/usr/bin/env python3
"""声鉴 VoiceTrace · 可复现评测脚本（v1.29）。

用法示例：
    python scripts/benchmark.py --manifest labels.json --out results/run.json --md results/run.md
    python scripts/benchmark.py --root samples/ --labels labels.csv --out results/run.json

清单格式（JSON）：{"name": "...", "samples": [{"path": "a.wav", "label": "ai", "mode": "auto", "group": "直播", "notes": ""}]}
CSV 格式：表头 path,label[,group]；路径相对 --root，label 只能是 ai / real。

脚本只负责用当前版本的完整流水线复现结果与统计，不内置任何数据、不替代对外准确率口径。
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BENCH_SCHEMA = "voicetrace.benchmark.v1"
VALID_LABELS = {"ai": "AI 假唱/合成", "real": "真人"}
MODULE_KEYS = [
    "pitch", "physiology", "articulation", "environment", "prosody", "multivoice",
    "speech_song", "accent_tone", "mechanical_feel", "av_sync", "visual", "stage_effort",
]


class BenchmarkError(ValueError):
    """清单或参数不合法（可直接展示给用户）。"""


def _app_version() -> str:
    try:
        from core.config import APP_VERSION
        return str(APP_VERSION)
    except Exception:  # noqa: BLE001
        return "unknown"


def load_manifest(manifest_path: Path) -> dict[str, Any]:
    """读取 JSON 清单并把 path 解析为相对清单目录的绝对路径。"""
    p = Path(manifest_path)
    if not p.exists():
        raise BenchmarkError(f"找不到清单文件：{p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        raise BenchmarkError(f"清单不是有效的 JSON：{type(e).__name__}")
    if not isinstance(raw, dict) or not isinstance(raw.get("samples"), list):
        raise BenchmarkError("清单需要包含 samples 数组")
    base = p.resolve().parent
    samples = []
    seen: set[str] = set()
    for idx, it in enumerate(raw["samples"]):
        if not isinstance(it, dict):
            raise BenchmarkError(f"第 {idx + 1} 个样本不是对象")
        rel = str(it.get("path") or "").strip()
        if not rel:
            raise BenchmarkError(f"第 {idx + 1} 个样本缺少 path")
        label = str(it.get("label") or "").strip().lower()
        if label not in VALID_LABELS:
            raise BenchmarkError(f"第 {idx + 1} 个样本 label 必须是 ai 或 real，收到 {label!r}")
        abs_path = (base / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
        key = str(abs_path)
        if key in seen:
            raise BenchmarkError(f"样本路径重复：{rel}")
        seen.add(key)
        samples.append({
            "id": str(it.get("id") or f"S{idx + 1:03d}"),
            "path": key,
            "rel_path": rel,
            "label": label,
            "mode": str(it.get("mode") or "auto"),
            "group": str(it.get("group") or ""),
            "notes": str(it.get("notes") or ""),
        })
    if not samples:
        raise BenchmarkError("清单里没有样本")
    return {"name": str(raw.get("name") or p.stem), "samples": samples}


def load_csv(root: Path, labels_path: Path) -> dict[str, Any]:
    """读取 path,label[,group] CSV，路径相对 --root。"""
    r, lp = Path(root), Path(labels_path)
    if not lp.exists():
        raise BenchmarkError(f"找不到标签文件：{lp}")
    samples = []
    seen: set[str] = set()
    with lp.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = {str(x or "").strip().lower() for x in (reader.fieldnames or [])}
        if "path" not in fields or "label" not in fields:
            raise BenchmarkError("CSV 表头至少需要 path,label（可选 group）")
        for idx, row in enumerate(reader, start=2):
            rel = str(row.get("path") or row.get("Path") or "").strip()
            label = str(row.get("label") or row.get("Label") or "").strip().lower()
            if not rel:
                continue
            if label not in VALID_LABELS:
                raise BenchmarkError(f"CSV 第 {idx} 行 label 必须是 ai 或 real，收到 {label!r}")
            ap = (r / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
            key = str(ap)
            if key in seen:
                raise BenchmarkError(f"CSV 第 {idx} 行路径重复：{rel}")
            seen.add(key)
            samples.append({
                "id": f"S{len(samples) + 1:03d}",
                "path": key, "rel_path": rel, "label": label,
                "mode": str(row.get("mode") or row.get("Mode") or "auto"),
                "group": str(row.get("group") or row.get("Group") or ""), "notes": "",
            })
    if not samples:
        raise BenchmarkError("CSV 里没有有效样本")
    return {"name": lp.stem, "samples": samples}


def default_analyzer(source: Path, workdir: Path, filename: str, mode: str) -> dict[str, Any]:
    """用完整流水线分析单个样本（懒加载模型，避免导入脚本时就占显存）。"""
    from core.models import ModelManager
    from core.pipeline import process_file

    global _MANAGER
    if _MANAGER is None:
        _MANAGER = ModelManager()
    return process_file(
        source, workdir, filename, mode, _MANAGER,
        emit=lambda ev: None, job_id=uuid.uuid4().hex[:12], file_size=source.stat().st_size,
    )


_MANAGER = None


def summarize_result(result: dict[str, Any]) -> dict[str, Any]:
    sc = result.get("score") or {}
    verdict = result.get("verdict") or {}
    content = result.get("content") or {}
    audio = result.get("audio") or {}
    p = sc.get("p_ai")
    try:
        p = float(p) if p is not None else None
    except (TypeError, ValueError):
        p = None
    modules: dict[str, dict[str, Any]] = {}
    for key in MODULE_KEYS:
        m = result.get(key)
        if isinstance(m, dict):
            modules[key] = {
                "available": bool(m.get("available")),
                "applicable": bool(m.get("applicable")),
                "verdict": m.get("verdict"),
                "score": m.get("score"),
            }
    return {
        "p_ai": p,
        "verdict_key": verdict.get("key"),
        "verdict_label": verdict.get("label"),
        "content_type": content.get("content_type"),
        "duration_s": audio.get("duration"),
        "modules": modules,
    }


def _threshold_metrics(samples: list[dict[str, Any]], threshold: float) -> dict[str, Any]:
    tp = fn = fp = tn = 0
    for s in samples:
        if s.get("status") != "ok" or s.get("p_ai") is None:
            continue
        pred_ai = float(s["p_ai"]) >= threshold
        if s["label"] == "ai":
            if pred_ai:
                tp += 1
            else:
                fn += 1
        else:
            if pred_ai:
                fp += 1
            else:
                tn += 1
    scored = tp + fn + fp + tn
    acc = (tp + tn) / scored if scored else None
    tpr = tp / (tp + fn) if (tp + fn) else None
    tnr = tn / (tn + fp) if (tn + fp) else None
    bal = (tpr + tnr) / 2 if (tpr is not None and tnr is not None) else None
    return {
        "threshold": threshold,
        "scored": scored, "tp": tp, "fn": fn, "fp": fp, "tn": tn,
        "accuracy": acc, "ai_recall": tpr, "real_specificity": tnr, "balanced_accuracy": bal,
    }


def _auc(ai_scores: list[float], real_scores: list[float]) -> float | None:
    if not ai_scores or not real_scores:
        return None
    wins = 0.0
    for a in ai_scores:
        for r in real_scores:
            wins += 1.0 if a > r else (0.5 if a == r else 0.0)
    return wins / (len(ai_scores) * len(real_scores))


def compute_metrics(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """按样本明细计算阈值 50/65、AUC 与 Brier；无法评分/失败样本不计入分母但单独报告。"""
    ok = [s for s in samples if s.get("status") == "ok"]
    errors = [s for s in samples if s.get("status") != "ok"]
    scored = [s for s in ok if s.get("p_ai") is not None]
    unscorable = [s for s in ok if s.get("p_ai") is None]
    ai_scored = [float(s["p_ai"]) for s in scored if s["label"] == "ai"]
    real_scored = [float(s["p_ai"]) for s in scored if s["label"] == "real"]
    brier_vals = []
    for s in scored:
        y = 1.0 if s["label"] == "ai" else 0.0
        brier_vals.append((float(s["p_ai"]) / 100.0 - y) ** 2)
    mean_pct = lambda arr: (sum(arr) / len(arr)) if arr else None
    return {
        "counts": {
            "total": len(samples), "errors": len(errors), "unscorable": len(unscorable),
            "ai_total": sum(1 for s in samples if s["label"] == "ai"),
            "real_total": sum(1 for s in samples if s["label"] == "real"),
            "ai_scored": len(ai_scored), "real_scored": len(real_scored),
        },
        "auc": _auc(ai_scored, real_scored),
        "brier": (sum(brier_vals) / len(brier_vals)) if brier_vals else None,
        "mean_p_ai_pct": mean_pct(ai_scored),
        "mean_p_real_pct": mean_pct(real_scored),
        "thresholds": [_threshold_metrics(samples, 50.0), _threshold_metrics(samples, 65.0)],
        "small_sample_warning": len(scored) < 20,
    }


def run_samples(
    manifest: dict[str, Any],
    jobs_dir: Path,
    analyzer: Callable[[Path, Path, str, str], dict[str, Any]],
    keep_workdirs: bool = False,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """逐个样本运行分析器并汇总。analyzer 参数：(source, workdir, filename, mode) -> result dict。"""
    jobs_dir = Path(jobs_dir)
    jobs_dir.mkdir(parents=True, exist_ok=True)
    run_id = f"bench_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    samples_out: list[dict[str, Any]] = []
    started_all = time.time()
    for idx, sm in enumerate(manifest["samples"]):
        item = {
            "id": sm.get("id") or f"S{idx + 1:03d}",
            "rel_path": sm.get("rel_path") or sm["path"],
            "path": sm["path"], "label": sm["label"],
            "mode": sm.get("mode") or "auto", "group": sm.get("group") or "",
            "notes": sm.get("notes") or "",
            "status": "ok", "error": None, "elapsed_s": None,
            "p_ai": None, "verdict_key": None, "verdict_label": None,
            "content_type": None, "duration_s": None, "modules": {},
        }
        source = Path(sm["path"])
        workdir = jobs_dir / f"{run_id}_{idx + 1:03d}"
        if progress:
            progress(f"[{idx + 1}/{len(manifest['samples'])}] {item['id']} {item['label']} {item['rel_path']}")
        if not source.exists():
            item.update(status="error", error=f"文件不存在：{source}")
            samples_out.append(item)
            continue
        workdir.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        try:
            result = analyzer(source, workdir, source.name, item["mode"])
            if not isinstance(result, dict):
                raise TypeError("analyzer 返回结果不是 dict")
            item.update(summarize_result(result))
        except Exception as e:  # noqa: BLE001
            item.update(status="error", error=f"{type(e).__name__}: {e}")
        finally:
            item["elapsed_s"] = round(time.time() - t0, 3)
            if not keep_workdirs:
                shutil.rmtree(workdir, ignore_errors=True)
        samples_out.append(item)
    metrics = compute_metrics(samples_out)
    return {
        "schema": BENCH_SCHEMA,
        "app_version": _app_version(),
        "generated_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "manifest": manifest.get("name") or "",
        "elapsed_s": round(time.time() - started_all, 2),
        "metrics": metrics,
        "samples": samples_out,
    }


def _fmt_pct(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


def _fmt_num(v: float | None, digits: int = 3) -> str:
    return "—" if v is None else f"{v:.{digits}f}"


def report_markdown(report: dict[str, Any]) -> str:
    """把 benchmark 结果渲染成便于贴进 issue / 发行说明的 Markdown。"""
    m = report.get("metrics") or {}
    c = m.get("counts") or {}
    lines = [
        "# 声鉴 VoiceTrace · 可复现评测报告",
        "",
        f"- 生成时间：{report.get('generated_at', '—')}",
        f"- 软件版本：{report.get('app_version', '—')}",
        f"- 清单名称：{report.get('manifest', '—')}",
        f"- 样本：共 {c.get('total', 0)} 条（AI {c.get('ai_total', 0)} / 真人 {c.get('real_total', 0)}）；"
        f"可评分 AI {c.get('ai_scored', 0)} / 真人 {c.get('real_scored', 0)}；失败 {c.get('errors', 0)}；无法评分 {c.get('unscorable', 0)}",
        f"- 总耗时：{report.get('elapsed_s', '—')} s",
        "",
    ]
    if m.get("small_sample_warning"):
        lines.extend(["> ⚠ 可评分样本少于 20 条：本结果只适合冒烟测试/回归排查，**没有统计效力**，不能用于对外宣传准确率。", ""])
    lines.extend([
        "## 总体指标",
        "",
        "| 阈值 | 准确率 | AI 召回率 | 真人特异度 | 平衡准确率 | TP | FN | FP | TN |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ])
    for t in m.get("thresholds") or []:
        lines.append(
            f"| P(AI) ≥ {t['threshold']:.0f}% | {_fmt_pct(t.get('accuracy'))} | {_fmt_pct(t.get('ai_recall'))} | "
            f"{_fmt_pct(t.get('real_specificity'))} | {_fmt_pct(t.get('balanced_accuracy'))} | "
            f"{t.get('tp', 0)} | {t.get('fn', 0)} | {t.get('fp', 0)} | {t.get('tn', 0)} |"
        )
    lines.extend([
        "",
        f"- ROC AUC：{_fmt_num(m.get('auc'))}（适合看排序能力；小样本波动大）",
        f"- Brier 分数：{_fmt_num(m.get('brier'))}（越低越好）",
        f"- AI 样本平均 P(AI)：{_fmt_pct((m.get('mean_p_ai_pct') or 0) / 100 if m.get('mean_p_ai_pct') is not None else None)}",
        f"- 真人样本平均 P(AI)：{_fmt_pct((m.get('mean_p_real_pct') or 0) / 100 if m.get('mean_p_real_pct') is not None else None)}",
        "",
        "## 逐样本结果",
        "",
        "| # | 文件 | 标签 | 模式 | P(AI) | 结论 | 耗时 | 状态 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ])
    for s in report.get("samples") or []:
        p = "—" if s.get("p_ai") is None else f"{float(s['p_ai']):.1f}%"
        status = "正常" if s.get("status") == "ok" else f"失败：{s.get('error') or '未知错误'}"
        name = str(s.get("rel_path") or "").replace("|", "\\|")
        lines.append(
            f"| {s.get('id', '')} | {name} | {s.get('label', '')} | {s.get('mode', '')} | {p} | "
            f"{s.get('verdict_label') or '—'} | {s.get('elapsed_s', '—')} s | {status} |"
        )
    misses = [s for s in report.get("samples") or [] if s.get("status") == "ok" and s.get("p_ai") is not None and (
        (s.get("label") == "ai" and float(s["p_ai"]) < 50) or (s.get("label") == "real" and float(s["p_ai"]) >= 50)
    )]
    errors = [s for s in report.get("samples") or [] if s.get("status") != "ok"]
    lines.extend(["", "## 在 50% 阈值下误判 / 失败清单", ""])
    if not misses and not errors:
        lines.append("- 无")
    for s in misses:
        kind = "漏判（AI 被判低于 50%）" if s["label"] == "ai" else "误报（真人被判 ≥50%）"
        lines.append(f"- {s.get('id')} `{s.get('rel_path')}`：{kind}，P(AI)={float(s['p_ai']):.1f}%，结论={s.get('verdict_label') or '—'}")
    for s in errors:
        lines.append(f"- {s.get('id')} `{s.get('rel_path')}`：运行失败 — {s.get('error')}")
    lines.extend([
        "",
        "## 说明",
        "",
        "- 本报告由 `scripts/benchmark.py` 自动生成，完整 JSON 含每条的模型结论与旁证摘要；数据与原始音视频不入库。",
        "- 脚本只复现当前版本在指定样本上的表现，**不替代**独立、足量、授权样本上的正式评测，更不能改写对外“AI 假唱准确率高达 98%、真人检测率一般不超过 60%”的口径。",
        "- 阈值 50% 为连续分数的自然分界；65% 为较保守的“偏 AI”参考线。请结合置信度、模型分歧与人工复核使用。",
        "",
    ])
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="声鉴 VoiceTrace 可复现评测脚本（v1.29）")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--manifest", type=Path, help="JSON 清单路径（推荐）")
    src.add_argument("--root", type=Path, help="样本根目录（配合 --labels 使用）")
    ap.add_argument("--labels", type=Path, help="CSV 标签文件 path,label[,group]（相对 --root）")
    ap.add_argument("--jobs-dir", type=Path, default=ROOT / "data" / "bench_jobs", help="运行中间目录（默认 data/bench_jobs）")
    ap.add_argument("--out", type=Path, default=None, help="JSON 输出路径（默认 benchmarks/results/benchmark_<时间>.json）")
    ap.add_argument("--md", type=Path, default=None, help="Markdown 报告输出路径（可选）")
    ap.add_argument("--keep-workdirs", action="store_true", help="保留每个样本的中间产物（切片/报告，占磁盘）")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        if args.manifest:
            manifest = load_manifest(args.manifest)
        else:
            if not args.labels:
                raise BenchmarkError("使用 --root 时必须同时提供 --labels labels.csv")
            manifest = load_csv(args.root, args.labels)
    except BenchmarkError as e:
        print(f"清单错误：{e}", file=sys.stderr)
        return 2
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = args.out or (ROOT / "benchmarks" / "results" / f"benchmark_{ts}.json")
    report = run_samples(manifest, args.jobs_dir, default_analyzer, keep_workdirs=args.keep_workdirs, progress=lambda m: print(m, flush=True))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path = args.md
    if md_path is None:
        md_path = out_path.with_suffix(".md")
    md_path.parent.mkdir(parents=True, exist_ok=True)
    md_path.write_text(report_markdown(report), encoding="utf-8")
    m = report["metrics"]
    t50 = m["thresholds"][0]
    print(f"完成：{m['counts']['total']} 条样本，失败 {m['counts']['errors']}，无法评分 {m['counts']['unscorable']}")
    print(f"阈值 50%：准确率 {_fmt_pct(t50['accuracy'])} · AI 召回 {_fmt_pct(t50['ai_recall'])} · 真人特异度 {_fmt_pct(t50['real_specificity'])} · AUC {_fmt_num(m['auc'])}")
    print(f"JSON：{out_path}")
    print(f"Markdown：{md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())