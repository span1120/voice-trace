"""互动辨假记录（v1.29）：校验、去噪、重算统计与 Markdown 导出。

互动记录只作为「线索」，不参与任何模型评分、综合概率或判决阈值。
本模块不依赖 Web 框架、不读写磁盘，可被 app.py 与单元测试直接复用。
"""
from __future__ import annotations

import datetime as dt
from typing import Any

INTERACTION_SCHEMA = "voicetrace.interaction.v1"
INTERACTION_MAX_BYTES = 256 * 1024
MAX_ITEMS = 100
MAX_NOTE = 6000
MAX_FIELD = 120

STATE_LABELS: dict[str, str] = {
    "normal": "正常 / 像真人",
    "abnormal": "发现异常",
    "unknown": "待复核",
    "done": "已记录",
}
# 只有这些状态有效；空串保留为「未测」。
VALID_STATES = set(STATE_LABELS) | {""}

DISCLAIMER = (
    "互动记录只是疑点线索，不是判决或分数；需结合原始音视频、检测报告与人工复核，"
    "不能作为公开指控、网暴或骚扰他人的依据。"
)


class InteractionRecordError(ValueError):
    """互动记录格式不合法（可直接展示给用户的中文原因）。"""


def _clip_text(value: Any, limit: int = MAX_FIELD) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\x00", " ").strip()
    if len(text) > limit:
        text = text[:limit]
    return text


def _now_iso(now: str | None = None) -> str:
    if now:
        return _clip_text(now, 40)
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _tone_for(abnormal_layers: list[dict[str, Any]]) -> str:
    if not abnormal_layers:
        return "low"
    if len(abnormal_layers) >= 3 and any(str(l.get("id")) in ("l2", "l3", "l4") or str(l.get("num")) in ("2", "3", "4") for l in abnormal_layers):
        return "high"
    return "mid"


def _verdict_for(total: int, tested: int, abnormal: int, abnormal_layers: list[dict[str, Any]]) -> str:
    names = "、".join(f"第 {l.get('num')} 层「{l.get('tag')}」" for l in abnormal_layers)
    if tested == 0:
        return "还没有记录。先做第 0 层（保存原文件、观察基线），再做第 1 层轻互动——不要一上来就逼改词改调。"
    if abnormal == 0:
        if tested < max(1, total // 2):
            return f"已记录 {tested}/{total} 项，暂未发现异常。样本还少，先按顺序补齐第 1–3 层；不要用“没异常”直接判真人。"
        return f"已记录 {tested}/{total} 项，暂未发现异常。互动全过不代表一定是真人——高配实时生成也可能通过常规测试；请结合原文件与检测台，保留不确定性。"
    if len(abnormal_layers) >= 3 and any(str(l.get("id")) in ("l2", "l3", "l4") or str(l.get("num")) in ("2", "3", "4") for l in abnormal_layers):
        return (
            f"在 {len(abnormal_layers)} 个不同层级发现异常（{names}）。跨 3 个独立层异常值得保存原文件、记下时间点并送检测台与同曲鉴定复核；"
            "仍不要仅凭互动记录公开指控。"
        )
    if len(abnormal_layers) >= 2:
        return (
            f"在 {len(abnormal_layers)} 个层级发现异常（{names}）。已有跨层线索，但还差一层独立验证："
            "请补齐第 2–4 层的对照测试，再决定是否升级取证。"
        )
    return (
        f"目前异常集中在 {names or '当前层'}。单层异常可能是链路延迟、听错、紧张、设备或遮挡；"
        "按提示重复一次，并进入下一层交叉验证。"
    )


def normalize_interaction_record(payload: Any, now: str | None = None) -> dict[str, Any]:
    """校验并规范化互动记录；任何统计数字都根据 items 重新计算，不信任客户端 summary。"""
    if not isinstance(payload, dict):
        raise InteractionRecordError("互动记录必须是 JSON 对象")
    schema = _clip_text(payload.get("schema"), 64)
    if schema and schema != INTERACTION_SCHEMA:
        raise InteractionRecordError(f"互动记录格式不支持：{schema}")
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise InteractionRecordError("互动记录里没有可识别的测试项（items）")
    if len(raw_items) > MAX_ITEMS:
        raise InteractionRecordError(f"互动测试项过多（最多 {MAX_ITEMS} 项）")

    items: list[dict[str, str]] = []
    states: dict[str, str] = {}
    layer_order: list[str] = []
    layer_map: dict[str, dict[str, Any]] = {}
    seen_ids: set[str] = set()

    for idx, raw in enumerate(raw_items):
        if not isinstance(raw, dict):
            raise InteractionRecordError(f"第 {idx + 1} 项格式错误")
        item_id = _clip_text(raw.get("id") or f"item{idx + 1:02d}", 32)
        if not item_id or item_id in seen_ids:
            raise InteractionRecordError(f"第 {idx + 1} 项的 id 为空或重复")
        seen_ids.add(item_id)
        tid = _clip_text(raw.get("tid") or item_id.upper(), 12)
        name = _clip_text(raw.get("name") or f"测试项 {idx + 1}", 80)
        layer_id = _clip_text(raw.get("layer_id") or "l0", 16)
        layer_num = _clip_text(raw.get("layer_num") if raw.get("layer_num") is not None else layer_id.replace("l", ""), 8)
        layer_tag = _clip_text(raw.get("layer_tag") or "互动测试", 48)
        raw_state = raw.get("state")
        if raw_state is None:
            raw_state = (payload.get("states") or {}).get(item_id, "") if isinstance(payload.get("states"), dict) else ""
        state = _clip_text(raw_state, 16).lower()
        if state not in VALID_STATES:
            state = "unknown"
        item = {
            "id": item_id, "tid": tid, "name": name,
            "layer_id": layer_id, "layer_num": layer_num, "layer_tag": layer_tag,
            "state": state,
        }
        items.append(item)
        if state:
            states[item_id] = state
        if layer_id not in layer_map:
            layer_order.append(layer_id)
            layer_map[layer_id] = {
                "id": layer_id, "num": layer_num, "tag": layer_tag,
                "total": 0, "done": 0, "tested": 0, "abnormal": 0, "unknown": 0,
            }
        stat = layer_map[layer_id]
        stat["total"] += 1
        if state:
            stat["tested"] += 1
            stat["done"] += 1
        if state == "abnormal":
            stat["abnormal"] += 1
        if state == "unknown":
            stat["unknown"] += 1

    layer_stats = [layer_map[lid] for lid in layer_order]
    completed_layers = sum(1 for l in layer_stats if l["total"] > 0 and l["done"] == l["total"])
    abnormal_layers = [l for l in layer_stats if l["abnormal"] > 0 and l["num"] not in ("0",) and l["id"] != "l0"]
    tested = sum(1 for it in items if it["state"])
    abnormal = sum(1 for it in items if it["state"] == "abnormal")
    unknown = sum(1 for it in items if it["state"] == "unknown")
    abnormal_items = [
        {"id": it["id"], "tid": it["tid"], "name": it["name"], "layer_num": it["layer_num"], "layer_tag": it["layer_tag"]}
        for it in items if it["state"] == "abnormal"
    ]
    total = len(items)
    tone = _tone_for(abnormal_layers)
    summary = {
        "total": total,
        "tested": tested,
        "abnormal": abnormal,
        "unknown": unknown,
        "completed_layers": completed_layers,
        "layer_count": len(layer_stats),
        "abnormal_layers": len(abnormal_layers),
        "tone": tone,
        "cross_layer": len(abnormal_layers) >= 2,
        "strong_cross_layer": len(abnormal_layers) >= 3 and tone == "high",
        "verdict": _verdict_for(total, tested, abnormal, abnormal_layers),
        "layer_stats": layer_stats,
        "abnormal_items": abnormal_items,
    }
    created_at = _clip_text(payload.get("created_at"), 40) or _now_iso(now)
    updated_at = _clip_text(payload.get("updated_at"), 40) or created_at
    return {
        "schema": INTERACTION_SCHEMA,
        "app_version": _clip_text(payload.get("app_version"), 24),
        "created_at": created_at,
        "updated_at": updated_at,
        "note": _clip_text(payload.get("note"), MAX_NOTE),
        "items": items,
        "states": states,
        "summary": summary,
    }


def interaction_summary_text(record: dict[str, Any]) -> str:
    """一行中文统计，用于结果卡片与打印报告标题。"""
    rec = record if isinstance(record, dict) else {}
    summary = rec.get("summary") if isinstance(rec.get("summary"), dict) else {}
    total = int(summary.get("total") or 0)
    tested = int(summary.get("tested") or 0)
    abnormal = int(summary.get("abnormal") or 0)
    unknown = int(summary.get("unknown") or 0)
    completed = int(summary.get("completed_layers") or 0)
    layer_count = int(summary.get("layer_count") or 0)
    return f"已测 {tested}/{total} 项 · 异常 {abnormal} 项 · 待复核 {unknown} 项 · 完成 {completed}/{layer_count} 层"


def render_interaction_markdown(record: dict[str, Any]) -> str:
    """把规范化后的互动记录渲染为 Markdown（只描述观察，不给真伪判决）。"""
    rec = record if isinstance(record, dict) else {}
    summary = rec.get("summary") if isinstance(rec.get("summary"), dict) else {}
    lines: list[str] = [
        "# 声鉴 VoiceTrace · 互动辨假记录",
        "",
        f"- 生成时间：{rec.get('updated_at') or rec.get('created_at') or '—'}",
        f"- 统计：{interaction_summary_text(rec)}",
        f"- 分级提示：{summary.get('verdict') or '—'}",
        "",
        "## 逐层结果",
    ]
    layer_stats = summary.get("layer_stats") if isinstance(summary.get("layer_stats"), list) else []
    items = rec.get("items") if isinstance(rec.get("items"), list) else []
    for layer in layer_stats:
        lid = layer.get("id")
        lines.append("")
        lines.append(f"### 第 {layer.get('num')} 层 · {layer.get('tag')}（{int(layer.get('done') or 0)}/{int(layer.get('total') or 0)}）")
        for it in items:
            if it.get("layer_id") != lid:
                continue
            label = STATE_LABELS.get(it.get("state") or "", "未测")
            lines.append(f"- {it.get('tid') or it.get('id')} {it.get('name')}：{label}")
    note = str(rec.get("note") or "").strip()
    lines.extend(["", "## 备注（时间点 / 对方原话 / 画面）", "", note or "（无）", "", "## 声明", "", DISCLAIMER])
    return "\n".join(lines) + "\n"