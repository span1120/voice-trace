"""神态—歌声情绪一致性模块（core/affect.py）纯逻辑单元测试。

不需要 GPU、模型权重或网络；CI 用 CPU numpy + scipy 运行。
"""
from __future__ import annotations

import unittest

import numpy as np

from core.affect import analyze_affect_congruence


def _make_inputs(dur=12.0, fps=15.0, midi=60.0, cent=1300.0, *,
                 smile=0.0, geo=0.0, frown=0.0, brow_down=0.0, mar=0.15,
                 smile_at=None, midi_at=None, cent_at=None, geo_at=None, mar_at=None):
    """构造对齐到 t_grid 的面部序列与 10 ms 帧级音频统计。"""
    n = int(round(dur * fps))
    t = np.arange(n, dtype=float) / fps
    u = t / max(dur, 1e-6)

    def _arr(base, fn):
        if fn is not None:
            return np.asarray(fn(u), dtype=float)
        return np.full(n, float(base), dtype=float)

    face = {
        "bs_smile": _arr(smile, smile_at),
        "bs_frown": np.full(n, float(frown)),
        "bs_brow_down": np.full(n, float(brow_down)),
        "bs_brow_inner": np.full(n, 0.2),
        "smile_geo": _arr(geo, geo_at),
        "mar": _arr(mar, mar_at),
    }
    n10 = int(round(dur * 100.0))
    u10 = np.arange(n10, dtype=float) / max(n10 - 1, 1)
    raw_midi = np.asarray(midi_at(u10), dtype=float) if midi_at is not None else np.full(n10, float(midi))
    raw_cent = np.asarray(cent_at(u10), dtype=float) if cent_at is not None else np.full(n10, float(cent))
    vocal = {
        "midi_g": np.interp(t, np.arange(n10) / 100.0, raw_midi) if len(raw_midi) > 1 else np.full(n, float(midi)),
        "cent_g": np.interp(t, np.arange(n10) / 100.0, raw_cent) if len(raw_cent) > 1 else np.full(n, float(cent)),
        "db_g": np.full(n, -15.0),
        "voiced_g": np.ones(n, dtype=bool),
        "raw_midi": raw_midi,
        "raw_cent": raw_cent,
        "raw_db": np.full(n10, -15.0),
        "raw_voiced": np.ones(n10, dtype=bool),
        "noise_floor_db": -60.0,
    }
    return t, fps, face, vocal


class AffectCongruenceTests(unittest.TestCase):
    def test_static_smile_vs_low_dark_voice_flags_ai(self):
        """持续笑意 + 低音区偏暗歌声（用户举例）→ 明显失配、进入 AI 旁证。"""
        t, fps, face, vocal = _make_inputs(dur=12.0, midi=52.0, cent=800.0, smile=0.55, geo=0.065)
        res = analyze_affect_congruence(t, fps, face, vocal)
        self.assertTrue(res["available"])
        self.assertEqual(res["metrics"]["static_direction"], "smile_vs_low_dark_strong")
        self.assertGreaterEqual(res["score"], 62.0)
        self.assertEqual(res["verdict"], "suspicious")
        keys = [x["key"] for x in res["explanations"]["for_ai"]]
        self.assertIn("affect_static_mismatch", keys)
        self.assertEqual(res["explanations"]["for_real"], [])

    def test_brief_smile_and_moderate_voice_not_false_positive(self):
        """接近真人 db66：笑意帧 21%（低于 22% 阈值）+ V=-0.13 → 中性、不触发。"""
        dur = 10.0

        def smile_fn(u):
            return np.where(u < 0.21, 0.50, 0.01)

        def geo_fn(u):
            return np.where(u < 0.21, 0.060, 0.005)

        t, fps, face, vocal = _make_inputs(dur=dur, midi=61.9, cent=847.0,
                                           smile_at=smile_fn, geo_at=geo_fn)
        res = analyze_affect_congruence(t, fps, face, vocal)
        self.assertTrue(res["available"])
        self.assertEqual(res["metrics"]["static_direction"], "neutral")
        self.assertLess(res["score"], 56.0)
        self.assertEqual(res["explanations"]["for_ai"], [])

    def test_dynamic_reverse_smile_and_brightening_voice(self):
        """笑意逐渐收、歌声逐渐变亮升高（控制张口度后）→ 显著负相关、进入 AI 旁证。"""
        t, fps, face, vocal = _make_inputs(
            dur=12.0,
            smile_at=lambda u: 0.50 - 0.24 * u,
            geo_at=lambda u: np.full_like(u, 0.055),
            midi_at=lambda u: 55.0 + 12.0 * u,
            cent_at=lambda u: 900.0 + 900.0 * u,
        )
        res = analyze_affect_congruence(t, fps, face, vocal)
        m = res["metrics"]
        self.assertTrue(res["available"])
        self.assertIsNotNone(m["dynamic_rho"])
        self.assertLessEqual(m["dynamic_rho"], -0.90)
        self.assertEqual(m["dynamic_score"], 72.0)
        self.assertIn("affect_dynamic_coupling",
                      [x["key"] for x in res["explanations"]["for_ai"]])

    def test_mouth_opening_confound_is_removed(self):
        """笑意信号若只是张口度 mar 的线性函数（高音张嘴拉平嘴角），不应被误判为动态反向。"""
        t, fps, face, vocal = _make_inputs(
            dur=12.0,
            mar_at=lambda u: 0.10 + 0.30 * u,
            smile_at=lambda u: 0.50 - 0.45 * u,   # 与 mar 完全同步下降
            geo_at=lambda u: 0.060 - 0.030 * u,   # 也与 mar 同步
            midi_at=lambda u: 55.0 + 12.0 * u,
            cent_at=lambda u: 900.0 + 900.0 * u,
        )
        res = analyze_affect_congruence(t, fps, face, vocal)
        m = res["metrics"]
        self.assertTrue(res["available"])
        self.assertIsNone(m["dynamic_rho"])
        self.assertEqual(m["dynamic_score"], 50.0)
        self.assertEqual(res["explanations"]["for_ai"], [])

    def test_smile_with_bright_voice_not_flagged(self):
        """持续笑意 + 高音区明亮歌声 → 不判失配。"""
        t, fps, face, vocal = _make_inputs(dur=12.0, midi=65.0, cent=1800.0, smile=0.50, geo=0.060)
        res = analyze_affect_congruence(t, fps, face, vocal)
        self.assertEqual(res["metrics"]["static_direction"], "smile_with_bright_voice")
        self.assertLess(res["score"], 56.0)
        self.assertEqual(res["explanations"]["for_ai"], [])

    def test_geometry_only_fallback_when_blendshapes_missing(self):
        """旧版/无 blendshape 时回退几何嘴角高度，仍可给出保守静态判断。"""
        t, fps, face, vocal = _make_inputs(dur=12.0, midi=52.0, cent=800.0, smile=0.0, geo=0.070)
        face["bs_smile"] = np.full_like(t, np.nan)
        face["bs_frown"] = np.full_like(t, np.nan)
        face["bs_brow_down"] = np.full_like(t, np.nan)
        res = analyze_affect_congruence(t, fps, face, vocal)
        self.assertEqual(res["metrics"]["face_source"], "geometry_only")
        self.assertEqual(res["metrics"]["static_direction"], "smile_vs_low_dark_strong")
        self.assertGreaterEqual(res["score"], 62.0)

    def test_unavailable_when_no_voiced_audio(self):
        t, fps, face, vocal = _make_inputs(dur=12.0)
        vocal["voiced_g"] = np.zeros_like(t, dtype=bool)
        res = analyze_affect_congruence(t, fps, face, vocal)
        self.assertFalse(res["available"])
        self.assertFalse(res["applicable"])


if __name__ == "__main__":
    unittest.main()