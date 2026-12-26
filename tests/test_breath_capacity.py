"""气口—超长句/超长音生理一致性旁证单元测试。"""
from __future__ import annotations

import unittest

import numpy as np

from core.breath_capacity import (
    BREATH_CAPACITY_THRESHOLDS,
    BREATH_CAPACITY_VERSION,
    analyze_breath_capacity,
    breath_capacity_unavailable,
)


def _audio(segments, dur, *, second_segments=(), pitch_fn=None, breath_noise=(), noise_floor=-60.0):
    """构造 100 Hz 合成音频特征；segments 为活跃演唱段 [(a,b), ...]。"""
    hop = 0.01
    n = int(round(dur / hop))
    t = np.arange(n, dtype=float) * hop
    db = np.full(n, -55.0)
    voiced = np.zeros(n)
    midi = np.full(n, np.nan)
    flat = np.full(n, 0.01)
    cent = np.full(n, 600.0)

    def _fill(segs, is_voiced=True):
        for a, b in segs:
            m = (t >= a) & (t < b)
            if is_voiced:
                voiced[m] = 1.0
                db[m] = -15.0
                if pitch_fn is None:
                    midi[m] = 60.0 + 0.15 * np.sin(2.0 * np.pi * 5.5 * t[m])
                else:
                    midi[m] = pitch_fn(t[m])
            else:
                flat[m] = 0.12
                cent[m] = 3200.0
                db[m] = -38.0

    _fill(segments, True)
    _fill(second_segments, True)
    _fill(breath_noise, False)
    return {
        "t": t, "db": db, "voiced": voiced, "midi": midi,
        "flat": flat, "cent": cent, "noise_floor_db": noise_floor,
        "breath_events": [],
    }


def _video_rows(dur, breaths=(), gasps=()):
    """构造 15 fps 口型代理；breaths/gasps 为 (中心秒, 半宽秒, 张开幅度)。"""
    rows = []
    for k in range(int(round(dur * 15)) + 1):
        t = k / 15.0
        gap = 0.08
        jaw = 0.08
        for c, w, amp in list(breaths) + list(gasps):
            if abs(t - c) <= w:
                u = 1.0 - abs(t - c) / max(w, 1e-6)
                gap += amp * u
                jaw += 0.9 * amp * u
        rows.append({"t": t, "ok": True, "gap": round(gap, 4), "bs_jaw": round(jaw, 4)})
    return rows


class TestBreathCapacity(unittest.TestCase):
    def test_version_and_thresholds_exposed(self):
        self.assertEqual(BREATH_CAPACITY_VERSION, 1)
        self.assertEqual(BREATH_CAPACITY_THRESHOLDS["phrase_suspect_s"], 12.0)
        self.assertEqual(BREATH_CAPACITY_THRESHOLDS["note_suspect_s"], 10.0)
        self.assertLess(BREATH_CAPACITY_THRESHOLDS["weak_score"], BREATH_CAPACITY_THRESHOLDS["strong_score"])

    def test_normal_short_phrases_not_applicable(self):
        A = _audio([(0.5, 5.5), (6.0, 11.0)], 12.0)
        V = _video_rows(12.0, breaths=[(5.78, 0.18, 0.20)])
        r = analyze_breath_capacity(A, V, duration_s=12.0)
        self.assertTrue(r["available"])
        self.assertFalse(r["applicable"])
        self.assertEqual(r["verdict"], "not_applicable")
        self.assertIsNone(r["score"])
        self.assertLess(r["metrics"]["longest_run_s"], 8.0)

    def test_25s_continuous_note_short_breath_is_strong(self):
        A = _audio([(0.0, 0.7), (0.9, 25.9)], 27.0)
        V = _video_rows(27.0, breaths=[(0.80, 0.10, 0.25)])
        r = analyze_breath_capacity(A, V, duration_s=27.0)
        self.assertTrue(r["applicable"])
        self.assertEqual(r["verdict"], "strong")
        self.assertGreaterEqual(r["score"], 64.0)
        self.assertGreaterEqual(r["metrics"]["longest_run_s"], 24.9)
        self.assertGreaterEqual(r["metrics"]["longest_note_s"], 24.9)
        self.assertEqual(r["metrics"]["support_suspicious_count"], 1)
        self.assertGreater(r["metrics"]["support_ratio_max"], 100.0)
        self.assertTrue(any(e["type"] == "long_phrase" for e in r["events"]))
        self.assertTrue(any(e["type"] == "long_note" for e in r["events"]))
        self.assertTrue(r["explanations"]["for_ai"])
        for item in r["explanations"]["for_ai"]:
            self.assertTrue(item.get("time_ranges"))

    def test_14s_phrase_after_short_pause_is_weak(self):
        A = _audio([(0.0, 0.7), (0.9, 14.9)], 16.0)
        V = _video_rows(16.0)
        r = analyze_breath_capacity(A, V, duration_s=16.0)
        self.assertTrue(r["applicable"])
        self.assertEqual(r["verdict"], "weak")
        self.assertGreaterEqual(r["score"], 56.0)
        self.assertLessEqual(r["score"], 63.5)
        self.assertEqual(r["metrics"]["short_pause_count"], 1)
        self.assertEqual(r["metrics"]["support_suspicious_count"], 1)
        sup = r["events"][0]["support"]
        self.assertEqual(sup["status"], "short_pause")
        self.assertAlmostEqual(sup["support_ratio_audio"], 70.0, delta=0.5)
        self.assertGreaterEqual(sup["support_raw"], 56.0)

    def test_audio_only_25s_no_video_strong_and_lower_confidence(self):
        A = _audio([(0.0, 25.0)], 26.0)
        A["db"][:5] = -55.0
        A["voiced"][:5] = 0.0
        r = analyze_breath_capacity(A, None, duration_s=26.0)
        self.assertTrue(r["applicable"])
        self.assertEqual(r["verdict"], "strong")
        self.assertFalse(r["metrics"]["video_available"])
        self.assertLess(r["metrics"]["confidence"], 0.85)
        self.assertTrue(any(c["key"] == "long_run" for c in r["components"]))

    def test_vibrato_note_kept_but_changing_pitch_not_long_note(self):
        t0 = np.arange(0.0, 14.0, 0.01)
        vib = 60.0 + 0.45 * np.sin(2.0 * np.pi * 5.2 * t0)
        A1 = _audio([(0.8, 13.0)], 14.0, pitch_fn=lambda t: np.interp(t, t0, vib))
        r1 = analyze_breath_capacity(A1, None, duration_s=14.0)
        self.assertGreaterEqual(r1["metrics"]["longest_note_s"], 11.5)

        # 每 1.2 s 换一个音高（级进/K 歌式旋律），不应被识别成 8 s 以上持续单音
        def melody(t):
            return 60.0 + 1.5 * np.floor((t - 0.8) / 1.2)

        A2 = _audio([(0.8, 13.0)], 14.0, pitch_fn=melody)
        r2 = analyze_breath_capacity(A2, None, duration_s=14.0)
        self.assertGreaterEqual(r2["metrics"]["longest_run_s"], 11.5)
        self.assertLess(r2["metrics"]["longest_note_s"], 4.0)

    def test_visual_gasps_inside_continuous_note(self):
        A = _audio([(0.0, 0.2), (0.8, 12.8)], 14.0)
        V = _video_rows(
            14.0,
            breaths=[(0.50, 0.35, 0.26)],
            gasps=[(3.6, 0.18, 0.22), (7.6, 0.18, 0.22)],
        )
        r = analyze_breath_capacity(A, V, duration_s=14.0)
        self.assertTrue(r["applicable"])
        self.assertEqual(r["metrics"]["visual_gasp_count"], 2)
        gasps = [e for e in r["events"] if e["type"] == "visual_gasp_audio_continuous"]
        self.assertEqual(len(gasps), 2)
        for g in gasps:
            self.assertEqual(len(g["time_range"]), 2)
            self.assertIn("连续长音", g["detail"])
        self.assertTrue(any(i["key"] == "visual_breath_mismatch" for i in r["explanations"]["for_ai"]))
        self.assertNotEqual(r["verdict"], "normal")

    def test_audio_breath_noise_with_closed_mouth_flags_mismatch(self):
        A = _audio([(0.0, 0.7), (0.9, 14.9)], 16.0, breath_noise=[(0.70, 0.90)])
        V = _video_rows(16.0)  # 口型始终闭合
        r = analyze_breath_capacity(A, V, duration_s=16.0)
        mm = [e for e in r["events"] if e["type"] == "audio_breath_no_visual"]
        self.assertEqual(len(mm), 1)
        self.assertEqual(mm[0]["flags"], ["audio_breath_no_visual"])
        self.assertGreaterEqual(r["metrics"]["visual_mismatch_count"], 1)
        self.assertTrue(any(i["key"] == "visual_breath_mismatch" for i in r["explanations"]["for_ai"]))

    def test_start_at_clip_edge_has_no_pre_context_and_not_blamed_for_no_breath(self):
        A = _audio([(0.0, 22.0)], 23.0)
        V = _video_rows(23.0)
        r = analyze_breath_capacity(A, V, duration_s=23.0)
        self.assertTrue(r["applicable"])
        self.assertEqual(r["metrics"]["no_breath_count"], 0)
        self.assertEqual(r["metrics"]["support_suspicious_count"], 0)
        ev = next(e for e in r["events"] if e["type"] == "long_phrase")
        self.assertFalse(ev["support"]["has_pre_context"])
        self.assertEqual(ev["support"]["status"], "unknown_start")
        self.assertEqual(ev["support"]["support_raw"], None)
        self.assertEqual(r["verdict"], "strong")

    def test_adequate_deep_breath_does_not_mark_support_suspicious(self):
        A = _audio([(0.0, 0.2), (0.8, 16.8)], 18.0)
        V = _video_rows(18.0, breaths=[(0.50, 0.35, 0.26)])
        r = analyze_breath_capacity(A, V, duration_s=18.0)
        self.assertTrue(r["applicable"])
        self.assertEqual(r["metrics"]["support_suspicious_count"], 0)
        self.assertEqual(r["metrics"]["visible_breath_count"], 1)
        ev = next(e for e in r["events"] if e["type"] == "long_phrase")
        self.assertEqual(ev["support"]["status"], "supported_visible_breath")
        self.assertEqual(r["verdict"], "neutral")

    def test_unavailable_and_no_physiology_claim(self):
        r = breath_capacity_unavailable("test")
        self.assertFalse(r["available"])
        self.assertFalse(r["applicable"])
        self.assertIn("只作旁证", "".join(r["explanations"]["caveats"]))
        self.assertEqual(analyze_breath_capacity({})["available"], False)
        # 没有 10 s 连续段时不进入评分，避免把普通短句误判
        A = _audio([(0.0, 2.0)], 3.0)
        r2 = analyze_breath_capacity(A, None, duration_s=3.0)
        self.assertFalse(r2["applicable"])
        self.assertIsNone(r2["score"])


if __name__ == "__main__":
    unittest.main()