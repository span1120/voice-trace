"""战术性破绽边界（v1.31）：局部不完美不是真唱证据。

高级 AI 假唱会故意漏出破音、走音、沙哑、喘息、笑场或微小瑕疵，用少量
「不完美」伪装真人。本模块不新增声学模型，也不改动任何评分公式；它只做
两件事：

1. 为结果提供统一的「战术性破绽 ≠ 真唱」边界说明（进入 JSON 与局限）；
2. 扫描各模块的「真人侧线索」，把依赖局部破音/小瑕疵/自然抖动等现象的
   条目标记为 ``tactical_prone``，降权到观察级别，禁止其进入「真唱反证」
   摘要与优先复核，但仍保留切片追溯，方便人工回放核对。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

TACTICAL_FLAW_BOUNDARY: dict[str, Any] = {
    "available": True,
    "label": "战术性破绽 ≠ 真唱",
    "short": "战术性破绽",
    "note": (
        "部分 AI 假唱会故意漏出破音、走音、沙哑、喘息、笑场、微小瑕疵或战术性停顿，"
        "用少量「不完美」伪装真人。真实演唱也会有瑕疵，但个别破音、小问题或一次失误"
        "只说明这一处不完美，不能作为真人或真唱的证据——高级 AI 可以故意「演」出破绽。"
    ),
    "rule": (
        "易被战术模仿的局部不完美只作观察记录，不进入真唱反证、不计分；"
        "请继续结合模型指纹、全曲音色/共鸣一致性、发声生理约束、口型声画同步、"
        "气口与原始文件完整性综合判断。"
    ),
    "proof_note": "易被 AI 战术模仿的局部破绽：仅作观察，不能作为真唱 / 真人证据",
}

# 只匹配「局部不完美 / 自然表象」这类容易被 AI 故意演出来的线索；
# 不匹配模型概率、双视角校准等统计型反向线索。
_TACTICAL_FLAW_RE = re.compile(
    r"破音|走音|跑调|沙哑|破嗓|瑕疵|微瑕|不完美|小失误|小问题|唱错|口误|笑场|"
    r"呛咳|咳嗽|喘气|喘声|喘息|自然抖动|轻微抖动|微小抖动|轻微不稳|嗓音不稳|"
    r"尾音不稳|故意.{0,6}(?:破|错|抖|哑)"
)

# 明确说明「不算证据 / 不等于 / 不能作为」的边界句不应被误标为真人侧线索。
_BOUNDARY_NEGATION_RE = re.compile(r"不能作为|不等于|不算|并非.{0,6}证据|不是.{0,4}证据|请勿把")


def _item_text(item: dict[str, Any]) -> str:
    return f"{item.get('title') or ''} {item.get('detail') or ''}"


def is_tactical_flaw_prone(title: Any = "", detail: Any = "") -> bool:
    """该条「真人侧线索」是否只是在描述局部破音/小瑕疵/自然抖动。

    命中时返回 True：它只能作为观察，不能被当作真唱反证。
    """
    text = f"{title or ''} {detail or ''}".strip()
    if not text:
        return False
    if _BOUNDARY_NEGATION_RE.search(text):
        return False
    return bool(_TACTICAL_FLAW_RE.search(text))


def mark_tactical_prone(item: dict[str, Any], strength_cap: float = 0.08) -> bool:
    """就地标注一条证据；返回是否被标记为战术易模仿观察。"""
    if not isinstance(item, dict):
        return False
    if item.get("tactical_prone"):
        return True
    if not is_tactical_flaw_prone(item.get("title"), item.get("detail")):
        return False
    item["tactical_prone"] = True
    item["tactical_note"] = TACTICAL_FLAW_BOUNDARY["proof_note"]
    try:
        item["strength"] = round(min(float(item.get("strength", 0.0)), float(strength_cap)), 2)
    except (TypeError, ValueError):
        item["strength"] = round(float(strength_cap), 2)
    return True


def _iter_reason_lists(result: dict[str, Any]) -> Iterable[tuple[str, list[Any]]]:
    ex = result.get("explanations")
    if isinstance(ex, dict) and isinstance(ex.get("for_real"), list):
        yield "explanations.for_real", ex["for_real"]

    for key in (
        "physiology", "articulation", "environment", "prosody",
        "multivoice", "speech_song", "accent_tone", "mechanical_feel",
    ):
        blk = result.get(key)
        if isinstance(blk, dict):
            bex = blk.get("explanations")
            if isinstance(bex, dict) and isinstance(bex.get("for_real"), list):
                yield f"{key}.explanations.for_real", bex["for_real"]

    av = result.get("av_sync")
    if isinstance(av, dict):
        subs = (
            ("av", av),
            ("expression_dynamics", av.get("expression_dynamics")),
            ("prosody_expression", av.get("prosody_expression")),
            ("affect_congruence", av.get("affect_congruence")),
            ("oral_state", av.get("oral_state")),
            ("preparation", av.get("preparation")),
            ("technique_state", av.get("technique_state")),
            ("consonant_posture", av.get("consonant_posture")),
            ("breath_capacity", av.get("breath_capacity")),
            ("mic_posture", av.get("mic_posture")),
            ("high_jump_posture", av.get("high_jump_posture")),
            ("stage_effort", av.get("stage_effort")),
        )
        for name, sub in subs:
            if isinstance(sub, dict):
                sex = sub.get("explanations")
                if isinstance(sex, dict) and isinstance(sex.get("for_real"), list):
                    yield f"av_sync.{name}.explanations.for_real", sex["for_real"]

    vis = result.get("visual")
    if isinstance(vis, dict):
        vex = vis.get("explanations")
        if isinstance(vex, dict) and isinstance(vex.get("against_ai"), list):
            yield "visual.explanations.against_ai", vex["against_ai"]

    pitch = result.get("pitch")
    if isinstance(pitch, dict):
        pex = pitch.get("explanation")
        if isinstance(pex, dict) and isinstance(pex.get("against"), list):
            yield "pitch.explanation.against", pex["against"]


def annotate_tactical_flaw_result(result: dict[str, Any]) -> dict[str, Any]:
    """遍历结果并就地标注战术易模仿观察，写入统一边界元数据。

    - 不删除证据，也不改任何模型分数/概率/阈值；
    - 命中的条目设置 ``tactical_prone=True`` 与 ``tactical_note``，并压低排序强度；
    - ``explanations.for_real`` 保留原列表（便于证据切片追溯），前端按标记分区展示。
    """
    marked: list[dict[str, Any]] = []
    seen: set[int] = set()
    for path, items in _iter_reason_lists(result):
        for item in items:
            if not isinstance(item, dict) or id(item) in seen:
                continue
            seen.add(id(item))
            if mark_tactical_prone(item):
                marked.append({
                    "path": path,
                    "title": str(item.get("title") or ""),
                    "detail": str(item.get("detail") or "")[:240],
                })

    # 顶层 for_real 重新排序：统计型真人侧线索在前，战术易模仿观察在后
    ex = result.get("explanations")
    if isinstance(ex, dict) and isinstance(ex.get("for_real"), list):
        ex["for_real"].sort(
            key=lambda x: (1 if isinstance(x, dict) and x.get("tactical_prone") else 0,
                           -float((x or {}).get("strength", 0.0) or 0.0))
        )

    content = result.get("content") if isinstance(result.get("content"), dict) else {}
    applies = str(content.get("content_type") or "speech") != "music"
    info = {
        **TACTICAL_FLAW_BOUNDARY,
        "applies": bool(applies),
        "prone_count": len(marked),
        "prone_items": marked[:12],
        "scoring_impact": "none",
    }
    result["tactical_flaw"] = info
    return info


def split_tactical_observations(items: Iterable[Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """拆分为（统计/结构性真人侧线索, 易被战术模仿的观察）。"""
    core: list[dict[str, Any]] = []
    prone: list[dict[str, Any]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        (prone if item.get("tactical_prone") else core).append(item)
    return core, prone
