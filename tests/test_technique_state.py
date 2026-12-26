"""歌唱技巧—口颌/面部状态（core.technique_state）纯逻辑单元测试。

不需要 GPU、模型权重或网络；用合成时间线验证：
- 强颤音 + 口唇/下颌同频微抖、高音 + 口颌/面部吃力 → 不应判为失配；
- 声学强颤音 + 画面静止、高音 + 面部无反应 → 应给出弱/强疑点；
- 不可用 / 证据不足路径安全返回。
"""
from __future__ import annotations

import unittest

import numpy as np

from core.technique_state import analyze_technique_state, technique_unavailable


def _case(natural: bool):
    fps = 15.0
    t = np.arange(0, 22.0, 1.0 / fps)
    n = len(t)
    raw_t = np.arange(0, 22.0, 0.01)
    raw_midi = np.full(len(raw_t), 60.0)
    raw_voiced = np.zeros(len(raw_t), dtype=bool)
    # 三段 5.5 Hz 强颤音（深度约 ±0.70 半音）
    for a, b in ((2.0, 4.0), (7.0, 9.0), (12.0, 14.0)):
        m = (raw_t >= a) & (raw_t <= b)
        raw_midi[m] = 64.0 + 0.70 * np.sin(2 * np.pi * 5.0 * raw_t[m])
        raw_voiced[m] = True
    # 三段高音用力段（MIDI 78）
    high_ranges = ((15.0, 16.5), (17.0, 18.2), (18.8, 19.8))
    for a, b in high_ranges:
        m = (raw_t >= a) & (raw_t <= b)
        raw_midi[m] = 78.0
        raw_voiced[m] = True

    base = 0.02 * np.sin(2 * np.pi * 0.4 * t)
    tremor = np.zeros(n, dtype=float)
    if natural:
        for a, b in ((2.0, 4.0), (7.0, 9.0), (12.0, 14.0)):
            m = (t >= a) & (t <= b)
            tremor[m] = 0.11 * np.sin(2 * np.pi * 5.0 * t[m])
    if natural:
        lipw = 0.32 + base + tremor
        gap = 0.05 + base * 0.2 + tremor * 0.8
        jawopen = 0.12 + base + tremor
        brow = 0.10 + 0.015 * np.sin(2 * np.pi * 0.3 * t)
        squint = 0.08 + 0.01 * np.sin(2 * np.pi * 0.5 * t)
        cheek = 0.10 + 0.01 * np.sin(2 * np.pi * 0.45 * t)
        for a, b in high_ranges:
            m = (t >= a) & (t <= b)
            lipw[m] += 0.55
            gap[m] += 0.12
            jawopen[m] += 0.55
            brow[m] += 0.55
            squint[m] += 0.50
            cheek[m] += 0.50
    else:
        lipw = 0.32 + base
        gap = 0.05 + 0.2 * base
        jawopen = 0.12 + base
        brow = 0.10 + 0.015 * np.sin(2 * np.pi * 0.3 * t)
        squint = 0.08 + 0.01 * np.sin(2 * np.pi * 0.5 * t)
        cheek = 0.10 + 0.01 * np.sin(2 * np.pi * 0.45 * t)

    # 音频在视觉网格上的特征（100 Hz → 15 fps 网格）
    midi_g = np.interp(t, raw_t, raw_midi)
    db_g = np.full(n, -18.0)
    cent_g = np.full(n, 1500.0)
    voiced_g = np.interp(t, raw_t, raw_voiced.astype(float)) > 0.5
    for a, b in high_ranges:
        m = (t >= a) & (t <= b)
        db_g[m] = -6.0
        cent_g[m] = 3600.0
    iaper = np.clip(gap * 2.0, 0.01, 0.4)
    bs_jaw = jawopen
    return dict(
        t_grid=t, fps=fps, raw_t=raw_t, raw_midi=raw_midi, raw_voiced=raw_voiced,
        lipw=lipw, gap=gap, jawopen=jawopen, bs_jaw=bs_jaw, iaper=iaper,
        bs_brow_down=brow, bs_frown=brow * 0.8, bs_eye_squint=squint, bs_cheek=cheek,
        midi_g=midi_g, db_g=db_g, cent_g=cent_g, voiced_g=voiced_g,
        noise_floor_db=-48.0,
    )


class TechniqueStateTests(unittest.TestCase):
    def test_natural_vibrato_and_high_effort_not_flagged(self):
        r = analyze_technique_state(**_case(True))
        self.assertTrue(r["available"])
        self.assertTrue(r["applicable"])
        self.assertIn(r["verdict"], ("natural", "normal"))
        self.assertLess(r["score"], 56)
        self.assertGreaterEqual(len(r["vibrato_events"]), 3)
        self.assertGreaterEqual(sum(1 for e in r["vibrato_events"][:3] if e["passed"]), 2)
        self.assertGreaterEqual(sum(1 for e in r["high_note_events"] if e["passed"]), 2)
        self.assertAlmostEqual(sum(c["weight"] for c in r["components"]), 1.0, places=2)
        self.assertIn("for_ai", r["explanations"])
        self.assertIn("for_real", r["explanations"])
        self.assertTrue(r["explanations"]["caveats"])

    def test_mismatch_static_face_flagged(self):
        r = analyze_technique_state(**_case(False))
        self.assertTrue(r["available"])
        self.assertTrue(r["applicable"])
        self.assertIn(r["verdict"], ("weak", "suspicious"))
        self.assertGreater(r["score"], 56)
        self.assertGreaterEqual(len(r["vibrato_events"]), 3)
        self.assertEqual(sum(1 for e in r["vibrato_events"][:3] if e["passed"]), 0)
        self.assertEqual(sum(1 for e in r["high_note_events"] if e["passed"]), 0)
        self.assertTrue(r["explanations"]["for_ai"])
        for item in r["explanations"]["for_ai"]:
            tr = item.get("time_ranges") or []
            self.assertEqual(len(tr[0]), 2)
            self.assertLess(tr[0][0], tr[0][1])
        self.assertTrue(r["metrics_cards"])

    def test_unavailable_short_input(self):
        r = analyze_technique_state(
            np.arange(5) / 15.0, 15.0, np.arange(5) / 100.0, np.full(5, 60.0),
            np.ones(5, dtype=bool), np.zeros(5), np.zeros(5), np.zeros(5), np.zeros(5),
            np.zeros(5), np.zeros(5), np.zeros(5), np.zeros(5), np.zeros(5),
            np.full(5, 60.0), np.full(5, -20.0), np.full(5, 1000.0), np.ones(5, dtype=bool), -50.0,
        )
        self.assertFalse(r["available"])
        self.assertEqual(r["verdict"], "not_applicable")
        self.assertEqual(r["explanations"]["for_ai"], [])

    def test_technique_unavailable_helper(self):
        r = technique_unavailable("测试不可用")
        self.assertFalse(r["available"])
        self.assertIn("测试不可用", r["summary"])
        self.assertTrue(r["explanations"]["caveats"])


if __name__ == "__main__":
    unittest.main()