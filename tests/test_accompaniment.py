"""清唱 / 无伴奏提示（仅文案与能量代理，不参与评分）的单元测试。"""
import unittest

import numpy as np

from core.singing import estimate_accompaniment_ratio, summarize_accompaniment


class AccompanimentBoundaryTests(unittest.TestCase):
    def test_ratio_zero_when_vocals_equal_mix(self):
        rng = np.random.default_rng(0)
        mix = rng.normal(0, 0.2, 8000).astype(np.float32)
        self.assertAlmostEqual(estimate_accompaniment_ratio(mix, mix), 0.0, places=6)

    def test_ratio_estimates_accompaniment_energy(self):
        rng = np.random.default_rng(1)
        vocals = rng.normal(0, 0.1, 8000).astype(np.float32)
        accomp = rng.normal(0, 0.3, 8000).astype(np.float32)
        mix = vocals + accomp
        # 1 - var(vocals) / var(mix) = var(accomp) / (var(vocals)+var(accomp)) = 0.9
        self.assertAlmostEqual(estimate_accompaniment_ratio(mix, vocals), 0.9, places=2)

    def test_ratio_returns_none_for_silence_or_empty(self):
        self.assertIsNone(estimate_accompaniment_ratio(np.zeros(100), np.zeros(100)))
        self.assertIsNone(estimate_accompaniment_ratio(np.zeros(2), np.zeros(2)))

    def test_summary_vocal_only_is_not_proof_of_real(self):
        s = summarize_accompaniment(0.03)
        self.assertTrue(s["available"])
        self.assertTrue(s["likely_vocal_only"])
        self.assertEqual(s["level"], "vocal_only_suspected")
        self.assertEqual(s["accompaniment_ratio_pct"], 3.0)
        for word in ("不等于真唱", "AI", "干声", "去除伴奏"):
            self.assertIn(word, s["note"])

    def test_summary_light_and_present(self):
        light = summarize_accompaniment(0.15)
        self.assertTrue(light["likely_vocal_only"])
        self.assertEqual(light["level"], "light_accompaniment")
        present = summarize_accompaniment(0.65)
        self.assertFalse(present["likely_vocal_only"])
        self.assertEqual(present["level"], "accompaniment_present")
        self.assertIn("清唱本身不作为真人证据", present["note"])

    def test_summary_unknown_is_safe(self):
        s = summarize_accompaniment(None)
        self.assertFalse(s["available"])
        self.assertFalse(s["likely_vocal_only"])
        self.assertIn("清唱", s["note"])
        self.assertIn("不等于", s["note"])


if __name__ == "__main__":
    unittest.main()