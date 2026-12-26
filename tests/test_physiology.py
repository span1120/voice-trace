"""大动态跨度—音色统一判定（core.physiology）纯逻辑单元测试。

不需要 GPU、模型权重或网络；CI 用 CPU numpy + scipy 运行。
"""
from __future__ import annotations

import unittest

from core.physiology import DYNAMIC_TIMBRE_THRESHOLDS, assess_dynamic_timbre


class DynamicTimbreTests(unittest.TestCase):
    def test_large_dynamic_span_with_uniform_timbre_triggers(self):
        """音高/响度/明亮度大动态 + d≤0.86 → 命中「大动态跨度下音色仍高度统一」。"""
        res = assess_dynamic_timbre(pitch_span=13.5, loudness_span_db=18.0, brightness_span_oct=1.8, d_timbre=0.80)
        self.assertTrue(res["large"])
        self.assertEqual(res["large_axis_count"], 3)
        self.assertTrue(res["dynamic_uniform"])
        self.assertTrue(res["triggered"])

    def test_two_large_axes_with_uniform_timbre_triggers(self):
        """音域不算宽，但响度与明亮度两轴变化明显、音色仍高度统一，也应触发。"""
        res = assess_dynamic_timbre(pitch_span=8.5, loudness_span_db=20.0, brightness_span_oct=2.0, d_timbre=0.79)
        self.assertTrue(res["large"])
        self.assertEqual(set(res["large_axes"]), {"响度", "明亮度"})
        self.assertTrue(res["dynamic_uniform"])

    def test_large_dynamic_but_timbre_changes_not_triggered(self):
        """大动态下音色有自然变化（d=0.95）不触发，避免把正常换声误判。"""
        res = assess_dynamic_timbre(pitch_span=13.5, loudness_span_db=18.0, brightness_span_oct=1.8, d_timbre=0.95)
        self.assertTrue(res["large"])
        self.assertFalse(res["dynamic_uniform"])
        self.assertFalse(res["triggered"])

    def test_small_dynamic_span_never_triggers(self):
        """没有大动态跨度时，即使音色很统一也不触发本组合线索。"""
        res = assess_dynamic_timbre(pitch_span=7.0, loudness_span_db=9.0, brightness_span_oct=0.6, d_timbre=0.72)
        self.assertFalse(res["large"])
        self.assertFalse(res["dynamic_uniform"])
        self.assertFalse(res["triggered"])

    def test_extreme_pitch_range_triggers_at_looser_threshold(self):
        """音域 ≥24 半音（极端/超宽）且 d≤0.95，仍按原规则触发。"""
        res = assess_dynamic_timbre(pitch_span=26.0, loudness_span_db=6.0, brightness_span_oct=0.4, d_timbre=0.94)
        self.assertTrue(res["extreme_pitch"])
        self.assertFalse(res["dynamic_uniform"])
        self.assertTrue(res["extreme_uniform"])
        self.assertTrue(res["triggered"])

    def test_extreme_pitch_with_clear_timbre_change_not_triggered(self):
        res = assess_dynamic_timbre(pitch_span=26.0, loudness_span_db=6.0, brightness_span_oct=0.4, d_timbre=1.10)
        self.assertTrue(res["extreme_pitch"])
        self.assertFalse(res["triggered"])

    def test_missing_inputs_are_safe(self):
        res = assess_dynamic_timbre(None, None, None, None)
        self.assertFalse(res["large"])
        self.assertFalse(res["triggered"])
        self.assertEqual(res["large_axes"], [])
        self.assertEqual(DYNAMIC_TIMBRE_THRESHOLDS["uniform_d"], 0.86)


if __name__ == "__main__":
    unittest.main()