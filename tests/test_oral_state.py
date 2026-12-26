"""口腔状态—发声开口一致性（core.oral_state）纯逻辑单元测试。

不需要 GPU、模型权重或网络；CI 用 CPU numpy + scipy 运行。
"""
from __future__ import annotations

import unittest

import numpy as np

from core.oral_state import ORAL_THRESHOLDS, analyze_oral_state


def _grid(n: int = 300, fps: float = 15.0):
    t = np.arange(n, dtype=float) / fps
    return t, fps, -60.0


def _acoustic_demand(n: int):
    """构造“前半段弱、后半段逐步洪亮/明亮/高”的声学序列。"""
    x = np.linspace(0.0, 1.0, n)
    db = -26.0 + 12.0 * x
    cent = 700.0 * (2.0 ** (1.7 * x))
    midi = 54.0 + 18.0 * x
    return db, cent, midi


class OralStateTests(unittest.TestCase):
    def test_loud_bright_voice_with_closed_mouth_triggers(self):
        """高需求帧里嘴几乎不张（内唇间距/下颌/面积都小）→ 明显失配并给出时间范围。"""
        n = 300
        t, fps, noise = _grid(n)
        db, cent, midi = _acoustic_demand(n)
        x = np.linspace(0.0, 1.0, n)
        # 后半段高需求时嘴反而收小；前半段低需求时嘴张得大
        gap = 0.12 - 0.11 * x
        iaper = 0.022 - 0.0205 * x
        jaw = 0.45 - 0.43 * x
        res = analyze_oral_state(t, fps, db, cent, midi, np.ones(n, dtype=bool), gap, iaper, jaw, noise)
        self.assertTrue(res["available"])
        self.assertTrue(res["applicable"])
        self.assertGreaterEqual(res["score"], ORAL_THRESHOLDS["strong_score"])
        self.assertEqual(res["verdict"], "suspicious")
        self.assertGreaterEqual(res["metrics"]["mismatch_pct"], ORAL_THRESHOLDS["strong_ratio"] * 100.0)
        self.assertTrue(res["explanations"]["for_ai"])
        self.assertTrue(res["explanations"]["for_ai"][0]["time_ranges"])
        self.assertTrue(res["events"])
        self.assertLess(res["metrics"]["demand_open_rho"], 0.0)
        self.assertLess(res["metrics"]["open_delta_z"], 0.0)
        self.assertTrue(res["explanations"]["caveats"])

    def test_loud_voice_with_open_mouth_is_natural(self):
        """洪亮/高亮时口腔随之张大 → 较匹配，进入 for_real 而不是 for_ai。"""
        n = 300
        t, fps, noise = _grid(n)
        db, cent, midi = _acoustic_demand(n)
        x = np.linspace(0.0, 1.0, n)
        gap = 0.02 + 0.12 * x
        iaper = 0.002 + 0.024 * x
        jaw = 0.04 + 0.46 * x
        res = analyze_oral_state(t, fps, db, cent, midi, np.ones(n, dtype=bool), gap, iaper, jaw, noise)
        self.assertTrue(res["available"])
        self.assertEqual(res["verdict"], "natural")
        self.assertLessEqual(res["score"], 44.0)
        self.assertFalse(res["explanations"]["for_ai"])
        self.assertTrue(res["explanations"]["for_real"])
        self.assertGreater(res["metrics"]["open_delta_z"], 0.5)
        self.assertGreater(res["metrics"]["demand_open_rho"], 0.3)

    def test_works_without_jaw_blendshape(self):
        """没有 jawOpen blendshape 时退化为内唇间距 + 内唇开口面积，仍能评估。"""
        n = 300
        t, fps, noise = _grid(n)
        db, cent, midi = _acoustic_demand(n)
        x = np.linspace(0.0, 1.0, n)
        gap = 0.12 - 0.11 * x
        iaper = 0.022 - 0.0205 * x
        res = analyze_oral_state(t, fps, db, cent, midi, np.ones(n, dtype=bool), gap, iaper, None, noise)
        self.assertTrue(res["available"])
        self.assertFalse(res["metrics"]["jaw_blendshape_available"])
        self.assertIsNone(res["metrics"]["high_demand_median_jaw_open"])
        self.assertGreaterEqual(res["score"], ORAL_THRESHOLDS["weak_score"])

    def test_quiet_or_unvoiced_audio_is_unavailable(self):
        """几乎无有效有声帧（低于噪底）时明确返回不可用，不硬给结论。"""
        n = 120
        t, fps, noise = _grid(n)
        db = np.full(n, -55.0)
        cent = np.full(n, 900.0)
        midi = np.full(n, 60.0)
        gap = np.full(n, 0.01)
        iaper = np.full(n, 0.001)
        jaw = np.full(n, 0.02)
        res = analyze_oral_state(t, fps, db, cent, midi, np.ones(n, dtype=bool), gap, iaper, jaw, noise)
        self.assertFalse(res["available"])
        self.assertFalse(res["applicable"])
        self.assertEqual(res["verdict"], "unavailable")
        self.assertIsNone(res["score"])

    def test_open_mouth_with_tissue_blocked_cavity_triggers(self):
        """v1.13：嘴唇已明显张开，但内唇区域几乎被亮色组织填满、没有暗腔 → 强疑点。"""
        n = 300
        t, fps, noise = _grid(n)
        db, cent, midi = _acoustic_demand(n)
        rng = np.random.default_rng(7)
        # 嘴一直偏大且与声学需求不同步（模拟挤嗓子/口型与音轨不同源）
        gap = np.clip(0.15 + 0.035 * rng.standard_normal(n), 0.09, 0.26)
        iaper = np.clip(0.026 + 0.004 * rng.standard_normal(n), 0.014, 0.04)
        jaw = np.clip(0.30 + 0.12 * rng.standard_normal(n), 0.05, 0.6)
        cav = np.full(n, 0.06)
        tis = np.full(n, 0.85)
        res = analyze_oral_state(
            t, fps, db, cent, midi, np.ones(n, dtype=bool), gap, iaper, jaw, noise,
            cavity_ratio=cav, tissue_ratio=tis,
        )
        self.assertTrue(res["available"])
        self.assertEqual(res["verdict"], "suspicious")
        self.assertEqual(res["label"], "张口但内口腔可见空腔不足")
        self.assertGreaterEqual(res["score"], ORAL_THRESHOLDS["strong_score"])
        m = res["metrics"]
        self.assertTrue(m["visible_cavity_available"])
        self.assertTrue(m["visible_cavity_component_used"])
        self.assertEqual(m["score_weight_mode"], "with_visible_cavity")
        self.assertGreater(m["visible_cavity_blocked_pct"], 80.0)
        self.assertGreaterEqual(m["visible_cavity_blocked_seconds"], 0.5)
        self.assertLess(m["visible_cavity_median_blocked"], 0.15)
        self.assertGreaterEqual(m["tissue_fill_median_blocked"], 0.55)
        self.assertGreaterEqual(m["cavity_block_score"], 86.0)
        self.assertAlmostEqual(sum(m["score_weights"].values()), 1.0, places=6)
        self.assertAlmostEqual(sum(c["weight"] for c in res["components"]), 1.0, places=6)
        keys = [x["key"] for x in res["explanations"]["for_ai"]]
        self.assertIn("oral_visible_cavity_blocked", keys)
        ev = [x for x in res["explanations"]["for_ai"] if x["key"] == "oral_visible_cavity_blocked"][0]
        self.assertTrue(ev["time_ranges"])
        self.assertTrue(res["cavity_events"])
        self.assertTrue(any(c["key"] == "oral_visible_cavity" for c in res["components"]))

    def test_open_mouth_with_dark_cavity_stays_natural(self):
        """张口随需求增大，且内唇内暗腔比例充足（0.50）→ 不启用空腔疑点分量，保持较匹配。"""
        n = 300
        t, fps, noise = _grid(n)
        db, cent, midi = _acoustic_demand(n)
        x = np.linspace(0.0, 1.0, n)
        gap = 0.02 + 0.19 * x
        iaper = 0.002 + 0.028 * x
        jaw = 0.04 + 0.46 * x
        cav = np.full(n, 0.50)
        tis = np.full(n, 0.20)
        res = analyze_oral_state(
            t, fps, db, cent, midi, np.ones(n, dtype=bool), gap, iaper, jaw, noise,
            cavity_ratio=cav, tissue_ratio=tis,
        )
        self.assertTrue(res["available"])
        self.assertEqual(res["verdict"], "natural")
        self.assertLessEqual(res["score"], 44.0)
        m = res["metrics"]
        self.assertTrue(m["visible_cavity_available"])
        self.assertFalse(m["visible_cavity_component_used"])
        self.assertEqual(m["visible_cavity_blocked_pct"], 0.0)
        self.assertFalse(res["explanations"]["for_ai"])
        self.assertTrue(res["explanations"]["for_real"])
        self.assertEqual([c["key"] for c in res["components"]], ["oral_high_demand_open", "oral_opening_coupling"])

    def test_short_blocked_cavity_under_min_seconds_does_not_trigger(self):
        """仅 0.2 s 的张口空腔不足（<0.5 s）不应触发空腔疑点，避免个别帧误报。"""
        n = 300
        t, fps, noise = _grid(n)
        db, cent, midi = _acoustic_demand(n)
        rng = np.random.default_rng(11)
        gap = np.clip(0.15 + 0.035 * rng.standard_normal(n), 0.09, 0.26)
        iaper = np.clip(0.026 + 0.004 * rng.standard_normal(n), 0.014, 0.04)
        jaw = np.clip(0.30 + 0.12 * rng.standard_normal(n), 0.05, 0.6)
        cav = np.full(n, 0.50)
        tis = np.full(n, 0.20)
        cav[n - 8:n - 5] = 0.05  # 末尾 3 个高需求帧，共 0.2 s
        tis[n - 8:n - 5] = 0.90
        res = analyze_oral_state(
            t, fps, db, cent, midi, np.ones(n, dtype=bool), gap, iaper, jaw, noise,
            cavity_ratio=cav, tissue_ratio=tis,
        )
        self.assertTrue(res["metrics"]["visible_cavity_available"])
        self.assertAlmostEqual(res["metrics"]["visible_cavity_blocked_seconds"], 0.2, places=2)
        self.assertFalse(res["metrics"]["visible_cavity_component_used"])
        keys = [x["key"] for x in res["explanations"]["for_ai"]]
        self.assertNotIn("oral_visible_cavity_blocked", keys)

    def test_no_face_mouth_landmarks_is_unavailable(self):
        """人脸不可见（gap/iaper 全为 NaN）时返回不可用。"""
        n = 150
        t, fps, noise = _grid(n)
        db, cent, midi = _acoustic_demand(n)
        nan = np.full(n, np.nan)
        res = analyze_oral_state(t, fps, db, cent, midi, np.ones(n, dtype=bool), nan, nan, nan, noise)
        self.assertFalse(res["available"])
        self.assertEqual(res["verdict"], "unavailable")


if __name__ == "__main__":
    unittest.main()