# -*- coding: utf-8 -*-
"""实时检测增强：短窗人声分离、声乐活动门控与多窗稳定/迟滞。

设计目标（与极速版 / 完整版共用）：
- 实时复核不再直接给原始混音打分：有 GPU 时先用 Demucs 对 8 秒上下文做短窗人声分离，
  只取末尾 4.04 秒人声窗送 AASIST4 + Spectra；CPU 环境自动跳过，保持低延迟。
- 环境过静 / 纯噪声 / 无清晰人声的窗口不参与打分，悬浮窗保持上次结论，不把 0 分打到码表上。
- 活跃窗口按「越新越重」加权稳定输出（0.70/0.20/0.10），主码表更跟手；
  70% 报警线带迟滞（回落到 60% 以下或稳定分低于 60% 才解除）。
- 普通说话/未知上下文：最近 3 个有效窗里至少 2 窗原始分 ≥70、且当前窗 ≥70、稳定分 ≥70
  即确认报警（最快第 2 个高分窗，允许中间夹一个偏低窗，避免时高时低的 AI 片段永远凑不齐连续高分）。
- 正在进行的歌声段（批次第一窗之前 6 个有效窗出现过 singing）：模型常在真唱高潮句尾
  连续 2–3 窗误报高；锁住整段连续高分批次，要求连续 7 窗 ≥70 且稳定分 ≥70 才确认。
  批次内部的 singing 标签不计入冻结结果，避免 AI 段首窗被识别成 singing 时误锁。
- 连续 2 窗无人声清空旧分并解除报警。
"""
from __future__ import annotations

from collections import deque
from datetime import datetime
import json
import time
from typing import Any

import numpy as np

from .config import DATA_DIR, SR

LIVE_TRACE_DIR = DATA_DIR / "live_debug"
_LIVE_TRACE_PRUNE_INTERVAL = 3600.0
_last_trace_prune = 0.0

LIVE_SEPARATION_CONTEXT_SECONDS = 8.0
LIVE_SEPARATION_CONTEXT_SAMPLES = int(LIVE_SEPARATION_CONTEXT_SECONDS * SR)

LIVE_STABLE_WINDOW_COUNT = 3
# 稳定分按「越新越重」加权：最新窗 0.70、上一窗 0.20、再上一窗 0.10。
# 权重更偏最新窗，模型结果出来时码表跟得更快；同时保留 3 窗平滑抑制单窗抖动。
LIVE_STABLE_RECENCY_WEIGHTS = (0.70, 0.20, 0.10)
LIVE_ALARM_ON_PCT = 70.0
LIVE_ALARM_OFF_PCT = 60.0
LIVE_ALARM_MIN_WINDOWS = 2
LIVE_ALARM_RECENT_WINDOWS = 3
LIVE_INACTIVE_RESET_WINDOWS = 2  # 连续 2 窗无人声：解除报警并清空旧分，不再无限期保持
# 歌声上下文里的真唱段尾误报：连续高分批次第一窗之前 6 个有效窗里出现过 singing 即锁住，
# 必须连续 7 窗 ≥70 才确认。0.75 秒步长下同一段 4 秒重叠高分会被重复计入更多窗——
# 实测真唱高潮句尾在 0.75 秒步长最多连出 5 窗 ≥70（82.5/89.8/89.9/83.9/91.1），
# 7 窗可留出相位余量；AI 段起唱多数前 6 窗是说话，不走此分支，仍在第 2–3 个高分窗确认。
LIVE_SINGING_CONTEXT_WINDOWS = 6
LIVE_SINGING_CONFIRM_WINDOWS = 7

LIVE_VOCAL_RMS_FLOOR = 0.006  # 与 core/live_suspicion.py 的 LIVE_ACTIVE_RMS 对齐


def append_live_trace(session_id: str, record: dict[str, Any], *, keep_days: int = 7) -> None:
    """追加一条实时检测窗口轨迹（仅数值/声型/耗时，不含音频与文字），用于复盘漏报/误报。

    写入 ``data/live_debug/YYYYMMDD.jsonl``；任何失败都静默忽略，不影响实时检测。
    """
    global _last_trace_prune
    try:
        LIVE_TRACE_DIR.mkdir(parents=True, exist_ok=True)
        now = time.time()
        day = datetime.now().strftime("%Y%m%d")
        path = LIVE_TRACE_DIR / f"{day}.jsonl"
        line = {"ts": round(now, 3), "session": str(session_id or ""), **record}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n")
        if now - _last_trace_prune > _LIVE_TRACE_PRUNE_INTERVAL:
            _last_trace_prune = now
            cutoff = now - max(1, int(keep_days)) * 86400
            for old in LIVE_TRACE_DIR.glob("*.jsonl"):
                try:
                    if old.stat().st_mtime < cutoff:
                        old.unlink()
                except OSError:
                    pass
    except Exception:  # noqa: BLE001
        pass


def _recency_weights(n: int) -> list[float]:
    """返回从最新到最旧的归一化权重，长度 n。"""
    n = max(1, int(n))
    base = list(LIVE_STABLE_RECENCY_WEIGHTS)
    if n <= len(base):
        w = base[:n]
    else:
        w = base + [0.05] * (n - len(base))
    total = sum(w) or 1.0
    return [x / total for x in w]


def assess_vocal_activity(window: np.ndarray, kind: dict[str, Any] | None, rms: float | None = None) -> tuple[bool, str]:
    """判断当前窗口是否值得进入旗舰模型打分。

    返回 ``(active, reason)``。说话 / 唱歌都算有效人声；环境过静、无有效声音或明显是
    非浊音噪声（分类器 25 分回退分支）不算有效人声。
    """
    x = np.asarray(window, dtype=np.float32).ravel()
    if rms is None:
        rms = float(np.sqrt(np.mean(x.astype(np.float64) ** 2) + 1e-12))
    if float(rms) < LIVE_VOCAL_RMS_FLOOR:
        return False, "环境过静"
    if not kind or not kind.get("active"):
        return False, str((kind or {}).get("label") or "未检测到有效人声")
    kind_name = str(kind.get("kind") or "unknown")
    if kind_name not in ("singing", "speech"):
        return False, "未检测到有效人声"
    conf = float(kind.get("confidence") or 0.0)
    feats = kind.get("features") or {}
    voiced_s = feats.get("voiced_seconds")
    # classify_singing_speech 在“几乎全是气声/噪声/摩擦音”时会返回 active=True、kind=speech、
    # confidence=25.0 的回退结果；这种窗口没有可靠人声，打分只会制造假低谷。
    if kind_name == "speech" and conf <= 25.0 and (voiced_s is None or float(voiced_s) < 0.15):
        return False, "未检测到清晰人声"
    return True, ""


def prepare_live_window(
    window: np.ndarray,
    context: np.ndarray | None = None,
    *,
    device: str | None = None,
    use_separation: bool = True,
) -> dict[str, Any]:
    """准备送入旗舰模型的音频：GPU 可用时返回分离后的目标窗人声，否则原样返回混音。"""
    target = np.asarray(window, dtype=np.float32).ravel().copy()
    base = {
        "audio": target,
        "separated": False,
        "separation_ms": 0.0,
        "context_s": round(len(target) / SR, 2),
        "vocal_share": None,
        "vocal_rms": None,
        "device": device or "",
        "reason": "未启用实时人声分离",
    }
    if not use_separation:
        return base
    ctx = np.asarray(context if context is not None else target, dtype=np.float32).ravel()
    if ctx.size < target.size:
        ctx = target
    # 上下文必须与目标窗同尾；若调用方给的 context 末尾与 target 不一致，以 target 为准拼接
    elif target.size and not np.allclose(ctx[-target.size:], target, atol=1e-6):
        ctx = target
    try:
        from .singing import separate_vocals_live

        sep = separate_vocals_live(ctx, len(target), device=device)
        base.update({
            "audio": np.asarray(sep["audio"], dtype=np.float32),
            "separated": True,
            "separation_ms": float(sep.get("separation_ms") or 0.0),
            "context_s": sep.get("context_s", base["context_s"]),
            "vocal_share": sep.get("vocal_share"),
            "vocal_rms": sep.get("vocal_rms"),
            "device": sep.get("device") or device or "",
            "reason": "",
        })
        return base
    except Exception as exc:  # noqa: BLE001
        base["reason"] = f"{type(exc).__name__}: {exc}"
        return base


class LiveScoreStabilizer:
    """活跃窗口近因加权稳定分 + 70% 报警迟滞 + 无人声短暂保持/连续两窗清空。"""

    def __init__(
        self,
        window_count: int = LIVE_STABLE_WINDOW_COUNT,
        alarm_on_pct: float = LIVE_ALARM_ON_PCT,
        alarm_off_pct: float = LIVE_ALARM_OFF_PCT,
        min_alarm_windows: int = LIVE_ALARM_MIN_WINDOWS,
        inactive_reset_windows: int = LIVE_INACTIVE_RESET_WINDOWS,
        burst_guard: bool = False,
        singing_confirm_windows: int = LIVE_SINGING_CONFIRM_WINDOWS,
    ) -> None:
        self.window_count = max(1, int(window_count))
        self.alarm_on_pct = float(alarm_on_pct)
        self.alarm_off_pct = float(alarm_off_pct)
        self.min_alarm_windows = max(1, int(min_alarm_windows))
        self.inactive_reset_windows = max(1, int(inactive_reset_windows))
        # burst_guard 默认关闭以兼容旧调用；极速版 / 完整版实时 /ws/mic 显式开启。
        self.burst_guard = bool(burst_guard)
        self.singing_confirm_windows = max(1, int(singing_confirm_windows))
        self._scores: deque[float] = deque(maxlen=self.window_count)
        self._alarm = False
        self._last_score: float | None = None
        self._active_updates = 0
        self._inactive_streak = 0
        self._high_confirmed = False
        self._high_streak = 0
        # 距离上一个 singing 窗已经过了几个有效窗；None 表示本次会话还没出现过 singing。
        self._updates_since_singing: int | None = None
        # 歌声段里已经开始的「连续高分批次」是否按歌声上下文严格确认（批次第一窗冻结）。
        self._late_singing_burst = False

    @property
    def last_score(self) -> float | None:
        return self._last_score

    @property
    def alarm(self) -> bool:
        return self._alarm

    def reset(self) -> None:
        self._scores.clear()
        self._alarm = False
        self._last_score = None
        self._active_updates = 0
        self._inactive_streak = 0
        self._high_confirmed = False
        self._high_streak = 0
        self._updates_since_singing = None
        self._late_singing_burst = False

    def _stable_value(self) -> float:
        vals = list(self._scores)  # 旧 → 新
        weights = _recency_weights(len(vals))  # 新 → 旧
        return float(sum(v * w for v, w in zip(reversed(vals), weights)))

    def _recent_high_count(self, window_n: int | None = None) -> int:
        n = max(1, int(window_n if window_n is not None else self.min_alarm_windows))
        recent = list(self._scores)[-n:]
        return sum(1 for v in recent if v >= self.alarm_on_pct)

    def update(self, p_window: float | None, active: bool = True, kind_name: str | None = None) -> dict[str, Any]:
        """加入一个 4 秒窗口结果并返回给前端的稳定结果。

        kind_name: 当前窗的声型（speech / singing / ...），用于识别「持续真唱段里
        高潮句尾的短促误报」；不传时按非歌声处理，保持旧调用兼容。
        """
        kind_token = str(kind_name or "").strip().lower()
        if not active or p_window is None:
            self._inactive_streak += 1
            if self._last_score is None:
                return {
                    "active": False,
                    "hold": False,
                    "p_ai": 0.0,
                    "p_window": None,
                    "alarm": False,
                    "score_windows": 0,
                    "inactive_streak": self._inactive_streak,
                }
            if self._inactive_streak >= self.inactive_reset_windows:
                # 连续无人声（换段/歌曲结束/静音）：清空旧分并解除报警，避免高分一直挂在表盘上
                self._scores.clear()
                self._alarm = False
                self._last_score = None
                self._active_updates = 0
                self._high_confirmed = False
                self._high_streak = 0
                self._updates_since_singing = None
                self._late_singing_burst = False
                return {
                    "active": False,
                    "hold": False,
                    "p_ai": 0.0,
                    "p_window": None,
                    "alarm": False,
                    "score_windows": 0,
                    "inactive_streak": self._inactive_streak,
                }
            return {
                "active": False,
                "hold": True,
                "p_ai": round(float(self._last_score), 2),
                "p_window": None,
                "alarm": bool(self._alarm),
                "score_windows": len(self._scores),
                "inactive_streak": self._inactive_streak,
            }

        self._inactive_streak = 0
        # 先看此前是否处在歌声上下文里，再记录当前窗。
        recent_singing = (
            self._updates_since_singing is not None
            and self._updates_since_singing <= LIVE_SINGING_CONTEXT_WINDOWS
        )
        p = float(min(max(float(p_window), 0.0), 100.0))
        prev_score = self._last_score
        self._scores.append(p)
        self._active_updates += 1
        fresh_start = self._active_updates <= 2
        if kind_token == "singing":
            self._updates_since_singing = 0
        elif self._updates_since_singing is not None:
            self._updates_since_singing += 1
        stable = self._stable_value()

        if self.burst_guard:
            if p >= self.alarm_on_pct:
                if self._high_streak == 0:
                    # 只在连续高分批次的第一窗冻结「歌声上下文」：此前是否有过持续歌声段。
                    # 不能把批次内部（例如 AI 段第一窗被识别成 singing）算进来，否则会把
                    # 正常 AI 段起始误锁成真唱段尾。
                    self._late_singing_burst = bool(recent_singing and not fresh_start)
                self._high_streak += 1
            else:
                self._high_streak = 0
                self._late_singing_burst = False
            pending = False
            if not self._high_confirmed:
                if p < self.alarm_on_pct:
                    self._alarm = False
                    display = stable
                    # 刚结束未确认的高分候选（pending）时，旧高分仍在滑动窗里，
                    # 低分窗的稳定值可能短暂被顶过报警线；不能让它反跳，继续保持旧读数或更低。
                    if prev_score is not None and float(prev_score) < self.alarm_on_pct:
                        display = min(stable, float(prev_score))
                else:
                    sung_context = self._late_singing_burst
                    if sung_context:
                        # 真唱段尾保护：必须是连续 5 窗 ≥70，中间夹低谷就重新计数。
                        candidate_ok = self._high_streak >= self.singing_confirm_windows
                    else:
                        # 普通说话 / 未知 / AI 段起唱：最近 3 窗至少 2 窗 ≥70 即可，
                        # 不强求连续（避免 75→65→76 这类交替高分的 AI 片段永远凑不齐）。
                        candidate_ok = (
                            self._recent_high_count(LIVE_ALARM_RECENT_WINDOWS) >= self.min_alarm_windows
                        )
                    if candidate_ok and stable >= self.alarm_on_pct:
                        self._high_confirmed = True
                        self._alarm = True
                        display = stable
                    else:
                        # 未确认的高分批次：不把读数写进主码表，继续保持进入候选前的旧读数。
                        pending = True
                        self._alarm = False
                        display = float(prev_score) if prev_score is not None else 0.0
            else:
                # 已确认的高分 Episode：沿用 70/60 迟滞；最新窗 <60 或稳定分 <60 才退出并重新要求确认。
                # 期间码表峰值保持（只上不下），避免 AI 段尾刚混入下一段时读数提前回落。
                if p < self.alarm_off_pct or stable < self.alarm_off_pct:
                    self._alarm = False
                    self._high_confirmed = False
                else:
                    self._alarm = True
                if self._high_confirmed and prev_score is not None:
                    display = max(stable, float(prev_score))
                else:
                    display = stable
            self._last_score = float(display)
            return {
                "active": True,
                "hold": False,
                "p_ai": round(float(display), 2),
                "p_window": round(p, 2),
                "alarm": bool(self._alarm),
                "pending": bool(pending),
                "score_windows": len(self._scores),
                "inactive_streak": 0,
            }

        # 非 burst 模式（单测与离线复算兼容）：开报警要求稳定分 ≥70 且最近 2 窗都 ≥70；
        # 解除只需最新原始窗 <60 或加权稳定分 <60。
        if (
            stable >= self.alarm_on_pct
            and len(self._scores) >= self.min_alarm_windows
            and self._recent_high_count(self.min_alarm_windows) >= self.min_alarm_windows
        ):
            self._alarm = True
        elif p < self.alarm_off_pct or stable < self.alarm_off_pct:
            self._alarm = False
        self._last_score = stable
        return {
            "active": True,
            "hold": False,
            "p_ai": round(float(stable), 2),
            "p_window": round(p, 2),
            "alarm": bool(self._alarm),
            "pending": False,
            "score_windows": len(self._scores),
            "inactive_streak": 0,
        }


__all__ = [
    "LIVE_SEPARATION_CONTEXT_SECONDS",
    "LIVE_SEPARATION_CONTEXT_SAMPLES",
    "LIVE_STABLE_WINDOW_COUNT",
    "LIVE_STABLE_RECENCY_WEIGHTS",
    "LIVE_ALARM_ON_PCT",
    "LIVE_ALARM_OFF_PCT",
    "LIVE_ALARM_MIN_WINDOWS",
    "LIVE_ALARM_RECENT_WINDOWS",
    "LIVE_SINGING_CONTEXT_WINDOWS",
    "LIVE_SINGING_CONFIRM_WINDOWS",
    "LIVE_VOCAL_RMS_FLOOR",
    "append_live_trace",
    "assess_vocal_activity",
    "prepare_live_window",
    "LiveScoreStabilizer",
]
