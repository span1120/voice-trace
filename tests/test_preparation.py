"""预备动作—协同发音（core.preparation）纯逻辑单元测试。

不需要 GPU、模型权重或网络；CI 用 CPU numpy 运行。
"""
from __future__ import annotations

import json
import unittest

import numpy as np

from core.preparation import PREPARATION_THRESHOLDS, analyze_preparation


def _grid(n: int = 360, fps: float = 15.0):
    return np.arange(n, dtype=float) / fps, fps


def _leap_audio(t: np.ndarray, onsets=(3.0, 7.0, 11.0, 15.0), rise_st: float = 4.0) -> np.ndarray:
    midi = np.full(len(t), 60.0)
    for on in onsets:
        up0, up1 = on, on + 0.12
        dn0, dn1 = on + 1.40, on + 1.55
        m_up = (t >= up0) & (t < up1)
        midi[m_up] = 60.0 + rise_st * (t[m_up] - up0) / (up1 - up0)
        midi[(t >= up1) & (t < dn0)] = 60.0 + rise_st
        m_dn = (t >= dn0) & (t < dn1)
        midi[m_dn] = 60.0 + rise_st * (1.0 - (t[m_dn] - dn0) / (dn1 - dn0))
    return midi


def _pitch_visual(t: np.ndarray, onsets=(3.0, 7.0, 11.0, 15.0), ante: bool = True, amp: float = 1.2) -> np.ndarray:
    """目标音前的口颌开口原始量；ante=True 表示在目标前开始起势，False 表示目标后才跟上。"""
    mouth = np.zeros(len(t), dtype=float)
    for on in onsets:
        if ante:
            r0, r1 = on - 0.26, on + 0.06
        else:
            r0, r1 = on + 0.04, on + 0.22
        hold_end, down_end = on + 1.30, on + 1.48
        up = (t >= r0) & (t < r1)
        mouth[up] = amp * (t[up] - r0) / (r1 - r0)
        mouth[(t >= r1) & (t < hold_end)] = amp
        dn = (t >= hold_end) & (t < down_end)
        mouth[dn] = amp * (1.0 - (t[dn] - hold_end) / (down_end - hold_end))
    return mouth


def _oral_from_mouth(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    return 0.055 + 0.06 * x, 0.012 + 0.012 * x, 0.10 + 0.40 * x


def _vowel_f1(t: np.ndarray, centers, period: float = 3.0, closed_hz: float = 350.0, open_hz: float = 750.0):
    """交替闭/开元音：t=0 闭口，每个 centers 附近是向目标（开/闭交替）的过渡中心。"""
    f1 = np.full(len(t), closed_hz, dtype=float)
    state_open = False
    prev_c = 0.0
    for c in centers:
        ramp0, ramp1 = c - 0.08, c + 0.08
        target = open_hz if not state_open else closed_hz
        f1[(t >= ramp0) & (t < ramp1)] = (closed_hz if not state_open else open_hz) + (target - (closed_hz if not state_open else open_hz)) * (t[(t >= ramp0) & (t < ramp1)] - ramp0) / (ramp1 - ramp0)
        f1[t >= ramp1] = target
        state_open = not state_open
        prev_c = c
    _ = prev_c
    return f1


def _vowel_visual(t: np.ndarray, centers, ante: bool = True, low: float = 0.0, high: float = 1.2) -> np.ndarray:
    """与 F1 同步的开口度，但可提前（ante=True）或滞后（ante=False）于声学过渡中心。"""
    x = np.full(len(t), low, dtype=float)
    cur = low
    for c in centers:
        nxt = high if cur == low else low
        if ante:
            r0, r1 = c - 0.25, c + 0.03
        else:
            r0, r1 = c + 0.10, c + 0.26
        up = (t >= r0) & (t < r1)
        x[up] = cur + (nxt - cur) * (t[up] - r0) / (r1 - r0)
        x[t >= r1] = nxt
        cur = nxt
    return x


def _base_visual(n: int):
    return np.full(n, -20.0), np.ones(n, dtype=bool), -60.0


class PreparationTests(unittest.TestCase):
    def test_pitch_leap_with_anticipatory_opening_is_natural(self):
        t, fps = _grid(360)
        midi = _leap_audio(t)
        db, voiced, noise = _base_visual(len(t))
        gap, ia, jaw = _oral_from_mouth(_pitch_visual(t, ante=True))
        res = analyze_preparation(t, fps, midi, db, voiced, gap, ia, jaw, noise, f1_g=np.full(len(t), 500.0), f2_g=np.full(len(t), 1500.0), lipw=np.ones(len(t)))
        self.assertTrue(res["available"])
        self.assertTrue(res["applicable"])
        m = res["metrics"]
        self.assertGreaterEqual(m["pitch_events_assessable"], 4)
        self.assertEqual(m["pitch_events_passed"], m["pitch_events_assessable"])
        self.assertLessEqual(m["pitch_score"], 35.0)
        self.assertEqual(res["verdict"], "natural")
        self.assertTrue(res["explanations"]["for_real"])
        self.assertFalse(res["explanations"]["for_ai"])

    def test_missing_pitch_preparation_triggers_suspicious(self):
        t, fps = _grid(360)
        midi = _leap_audio(t)
        db, voiced, noise = _base_visual(len(t))
        gap, ia, jaw = _oral_from_mouth(_pitch_visual(t, ante=False))
        res = analyze_preparation(t, fps, midi, db, voiced, gap, ia, jaw, noise, f1_g=np.full(len(t), 500.0), f2_g=np.full(len(t), 1500.0), lipw=np.ones(len(t)))
        self.assertTrue(res["available"])
        m = res["metrics"]
        self.assertGreaterEqual(m["pitch_events_assessable"], 4)
        self.assertEqual(m["pitch_events_passed"], 0)
        self.assertGreaterEqual(m["pitch_score"], PREPARATION_THRESHOLDS["strong_score"])
        self.assertEqual(res["verdict"], "suspicious")
        ev = [x for x in res["explanations"]["for_ai"] if x["key"] == "pitch_lead_prep_insufficient"]
        self.assertTrue(ev)
        self.assertTrue(ev[0]["time_ranges"])
        self.assertTrue(res["time_ranges"])
        self.assertTrue(res["events"])

    def test_vowel_transition_with_anticipatory_lip_change_is_natural(self):
        t, fps = _grid(360)
        centers = [2.5, 5.5, 8.5, 11.5, 14.5, 17.5]
        f1 = _vowel_f1(t, centers)
        db, voiced, noise = _base_visual(len(t))
        midi = np.full(len(t), 60.0)
        visual = _vowel_visual(t, centers, ante=True)
        gap, ia, jaw = _oral_from_mouth(visual)
        res = analyze_preparation(
            t, fps, midi, db, voiced, gap, ia, jaw, noise,
            f1_g=f1, f2_g=np.full(len(t), 1500.0), lipw=np.ones(len(t)),
        )
        self.assertTrue(res["available"])
        m = res["metrics"]
        self.assertGreaterEqual(m["vowel_events_assessable"], 3)
        self.assertGreaterEqual(m["vowel_prep_rate"], 0.6)
        self.assertLessEqual(m["vowel_score"], 45.0)

    def test_missing_vowel_preparation_triggers(self):
        t, fps = _grid(360)
        centers = [2.5, 5.5, 8.5, 11.5, 14.5, 17.5]
        f1 = _vowel_f1(t, centers)
        db, voiced, noise = _base_visual(len(t))
        midi = np.full(len(t), 60.0)
        visual = _vowel_visual(t, centers, ante=False)
        gap, ia, jaw = _oral_from_mouth(visual)
        res = analyze_preparation(
            t, fps, midi, db, voiced, gap, ia, jaw, noise,
            f1_g=f1, f2_g=np.full(len(t), 1500.0), lipw=np.ones(len(t)),
        )
        self.assertTrue(res["available"])
        m = res["metrics"]
        self.assertGreaterEqual(m["vowel_events_assessable"], 3)
        self.assertLessEqual(m["vowel_prep_rate"], 0.2)
        self.assertGreaterEqual(m["vowel_score"], PREPARATION_THRESHOLDS["weak_score"])
        self.assertTrue(any("vowel_lead_prep" in x["key"] for x in res["explanations"]["for_ai"]))

    def test_works_without_jaw_blendshape(self):
        t, fps = _grid(360)
        midi = _leap_audio(t)
        db, voiced, noise = _base_visual(len(t))
        gap, ia, _jaw = _oral_from_mouth(_pitch_visual(t, ante=False))
        res = analyze_preparation(t, fps, midi, db, voiced, gap, ia, None, noise, f1_g=np.full(len(t), 500.0), f2_g=np.full(len(t), 1500.0), lipw=np.ones(len(t)))
        self.assertTrue(res["available"])
        self.assertFalse(res["metrics"]["jaw_blendshape_available"])
        self.assertGreaterEqual(res["score"], PREPARATION_THRESHOLDS["weak_score"])

    def test_f2_lip_rounding_anticipation_uses_lip_width(self):
        """F1 恒定时，F2 的圆唇/展唇转换应由唇宽 lipw 提前预动来评估。"""
        t, fps = _grid(360)
        centers = [2.5, 5.5, 8.5, 11.5, 14.5, 17.5]
        n = len(t)
        f2 = _vowel_f1(t, centers, closed_hz=900.0, open_hz=2200.0)
        db, voiced, noise = _base_visual(n)
        midi = np.full(n, 60.0)
        visual = _vowel_visual(t, centers, ante=True)
        lipw = 0.30 + 0.15 * visual
        gap = np.full(n, 0.06)
        ia = np.full(n, 0.012)
        jaw = np.full(n, 0.20)
        res = analyze_preparation(t, fps, midi, db, voiced, gap, ia, jaw, noise,
                                  f1_g=np.full(n, 500.0), f2_g=f2, lipw=lipw)
        self.assertTrue(res["available"])
        m = res["metrics"]
        self.assertTrue(m["lip_width_available"])
        self.assertGreaterEqual(m["vowel_events_assessable"], 3)
        self.assertGreaterEqual(m["vowel_prep_rate"], 0.6)
        self.assertTrue(any(e["kind"] == "vowel_round" for e in res["events"]))

    def test_flat_pitch_and_formants_is_unavailable(self):
        t, fps = _grid(300)
        n = len(t)
        db, voiced, noise = _base_visual(n)
        gap, ia, jaw = _oral_from_mouth(np.zeros(n))
        res = analyze_preparation(t, fps, np.full(n, 60.0), db, voiced, gap, ia, jaw, noise,
                                  f1_g=np.full(n, 500.0), f2_g=np.full(n, 1500.0), lipw=np.ones(n))
        self.assertFalse(res["available"])
        self.assertFalse(res["applicable"])
        self.assertEqual(res["verdict"], "unavailable")
        self.assertIsNone(res["score"])

    def test_no_face_landmarks_is_unavailable(self):
        t, fps = _grid(240)
        n = len(t)
        db, voiced, noise = _base_visual(n)
        nan = np.full(n, np.nan)
        res = analyze_preparation(t, fps, _leap_audio(t), db, voiced, nan, nan, nan, noise)
        self.assertFalse(res["available"])
        self.assertEqual(res["verdict"], "unavailable")

    def test_result_structure_weights_and_json_serializable(self):
        t, fps = _grid(360)
        midi = _leap_audio(t)
        db, voiced, noise = _base_visual(len(t))
        gap, ia, jaw = _oral_from_mouth(_pitch_visual(t, ante=False))
        res = analyze_preparation(t, fps, midi, db, voiced, gap, ia, jaw, noise, f1_g=np.full(len(t), 500.0), f2_g=np.full(len(t), 1500.0), lipw=np.ones(len(t)))
        self.assertTrue(res["components"])
        self.assertAlmostEqual(sum(c["weight"] for c in res["components"]), 1.0, places=4)
        self.assertAlmostEqual(sum(res["metrics"]["score_weights"].values()), 1.0, places=4)
        self.assertTrue(res["metrics_cards"])
        self.assertTrue(res["events"])
        e = res["events"][0]
        for k in ("kind", "onset", "passed", "prep_ratio", "lead_ms", "time_range"):
            self.assertIn(k, e)
        self.assertTrue(res["explanations"]["caveats"])
        json.dumps(res, ensure_ascii=False)


if __name__ == "__main__":
    unittest.main()