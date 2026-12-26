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