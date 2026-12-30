"""v1.40 极速轻量版（lite_app）纯逻辑单元测试。"""
from __future__ import annotations

import unittest
from unittest import mock

import numpy as np

import lite_app
from core.config import WIN_SAMPLES


class LiteHelpersTests(unittest.TestCase):
    def test_starts_short_audio_starts_at_zero(self):
        audio = np.zeros(WIN_SAMPLES // 2, dtype=np.float32)
        self.assertEqual(lite_app._lite_starts(audio), [0])

    def test_starts_capped_and_cover_whole_audio(self):
        audio = np.zeros(16 * 16000, dtype=np.float32)  # 16 s → 13 个滑窗
        starts = lite_app._lite_starts(audio)
        self.assertLessEqual(len(starts), lite_app.LITE_MAX_WINDOWS)
        self.assertEqual(starts[0], 0)
        self.assertEqual(starts[-1], len(audio) - WIN_SAMPLES)

    def test_starts_long_audio_sampled_evenly(self):
        audio = np.zeros(120 * 16000, dtype=np.float32)  # 120 s → 117 个滑窗，取 16 个
        starts = lite_app._lite_starts(audio)
        self.assertEqual(len(starts), lite_app.LITE_MAX_WINDOWS)
        self.assertEqual(starts, sorted(set(starts)))
        self.assertEqual(starts[0], 0)
        self.assertEqual(starts[-1], len(audio) - WIN_SAMPLES)

    def test_verdict_thresholds(self):
        self.assertEqual(lite_app._verdict_for(85)["key"], "high")
        self.assertEqual(lite_app._verdict_for(55)["key"], "elevated")
        self.assertEqual(lite_app._verdict_for(35)["key"], "mid")
        self.assertEqual(lite_app._verdict_for(10)["key"], "low")

    def test_fast_curve_on_tone_and_silence(self):
        sr = 16000
        t = np.arange(sr * 3, dtype=np.float32) / sr
        audio = 0.2 * np.sin(2 * np.pi * 440 * t)
        curve = lite_app._fast_curve(audio)
        self.assertGreater(len(curve), 3)
        self.assertTrue(all(c["active"] for c in curve))
        self.assertTrue(all(0.0 <= c["pct"] <= 100.0 for c in curve))
        silent = lite_app._fast_curve(np.zeros(sr * 2, dtype=np.float32))
        self.assertTrue(all(not c["active"] for c in silent))

    def test_analysis_result_fuses_and_marks_suspicious_windows(self):
        sr = 16000
        t = np.arange(sr * 10, dtype=np.float32) / sr
        audio = 0.2 * np.sin(2 * np.pi * 220 * t)
        n = len(lite_app._lite_starts(audio))
        fake = {
            "aasist4": [90.0] * n,
            "spectra": [80.0] * n,
            "fused": [88.0] * n,
            "model_levels": {"aasist4": 90.0, "spectra": 80.0},
            "errors": {},
        }
        with mock.patch.object(lite_app, "_score_window_models", return_value=fake):
            res = lite_app._analysis_result("abc", "demo.wav", audio, False, 1.2)
        self.assertEqual(res["ai_probability_pct"], 88.0)
        self.assertEqual(res["verdict"]["key"], "high")
        self.assertEqual(res["window_count"], len(res["windows"]))
        self.assertEqual(len(res["suspicious_windows"]), min(5, len(res["windows"])))
        self.assertIn("disclaimer", res)
        self.assertEqual(res["models"]["aasist4"]["p_ai_pct"], 90.0)
        page = lite_app._render_lite_report_html(res)
        self.assertIn("demo.wav", page)
        self.assertIn("88.0%", page)
        self.assertIn("AASIST4", page)

    def test_health_payload_matches_launcher_contract(self):
        payload = lite_app._health_payload()
        self.assertTrue(payload["ready"])
        self.assertEqual(payload["edition"], "lite")
        self.assertTrue(payload["gpu"])
        self.assertIn("models_ready", payload)

    def test_sanitize_filename(self):
        self.assertEqual(lite_app._sanitize_filename("../../a b?.mp3"), "a b_.mp3")
        self.assertEqual(lite_app._sanitize_filename(""), "audio")


if __name__ == "__main__":
    unittest.main()