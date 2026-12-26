"""唱—说声学差异（core.speech_song）单元测试。

用合成 16 s 音频覆盖：
- 同房间同麦（唱段与说段共享底噪/混响，响度接近）→ 不判疑点；
- 唱段被额外混响+更大响度+更低底噪替换 → 在多类断层下给出弱/强疑点；
- 过短/静音 → 不适用且不抛异常；
- 辅助函数（2-means、区间合并、分段映射）边界。
"""
from __future__ import annotations

import unittest

import numpy as np
from scipy.signal import fftconvolve

from core.speech_song import (
    _kmeans2,
    _merge_intervals,
    _piecewise,
    analyze_speech_song,
    speech_song_unavailable,
)


def _synthetic(mode: str, sr: int = 16000, dur: float = 16.0) -> np.ndarray:
    t = np.arange(int(sr * dur)) / sr
    rng = np.random.default_rng(5)
    y = np.zeros_like(t)

    def speech(a: float, b: float, f0: float) -> None:
        pos = a
        while pos < b - 0.15:
            on = min(0.18 + rng.uniform(0, 0.04), b - pos - 0.08)
            off = 0.15 + rng.uniform(0, 0.04)
            seg = (t >= pos) & (t < pos + on)
            ph = 2 * np.pi * np.cumsum(np.full(int(seg.sum()), f0) + 12 * np.sin(2 * np.pi * 0.5 * t[seg])) / sr
            y[seg] += 0.07 * sum(amp * np.sin(h * ph) for h, amp in [(1, 1.0), (2, 0.5), (3, 0.3), (4, 0.15)])
            pos += on + off

    speech(0.2, 5.2, 135.0)
    speech(11.8, 15.8, 145.0)
    sing = np.zeros_like(t)
    pos, i = 5.25, 0
    notes = [330, 392, 440, 494, 392, 330]
    while pos < 11.5:
        # 每个长音后留约 0.40 s 的气口，并叠加适中混响：既像真实换气，
        # 也让「段内底噪/尾音」在 torchcrepe 与 librosa.pyin 两种 F0 后端下都可测。
        seg = (t >= pos) & (t < pos + 0.80)
        ph = 2 * np.pi * np.cumsum(np.full(int(seg.sum()), notes[i % len(notes)])) / sr
        sing[seg] += sum(
            amp * np.sin(h * ph + h * 0.3 * np.sin(2 * np.pi * 5.0 * t[seg]))
            for h, amp in [(1, 1.0), (2, 0.45), (3, 0.25), (4, 0.12), (5, 0.06)]
        )
        pos += 1.20
        i += 1

    if mode == "mismatch":
        a, b = int(5 * sr), int(12 * sr)
        y[a:b] += 0.28 * sing[a:b]
        ir = rng.normal(0, 1, int(0.35 * sr)) * np.exp(-np.arange(int(0.35 * sr)) / (0.10 * sr))
        y[a:b] += 0.15 * fftconvolve(y[a:b], ir)[: b - a]
        y[:a] += rng.normal(0, 0.004, a)
        y[a:b] += rng.normal(0, 0.0005, b - a)
        y[b:] += rng.normal(0, 0.004, len(t) - b)
    else:
        a, b = int(5 * sr), int(12 * sr)
        y[a:b] += 0.07 * sing[a:b]
        y += rng.normal(0, 0.0015, len(t))
    return y.astype(np.float32)


class SpeechSongTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mismatch = analyze_speech_song(_synthetic("mismatch"), 16000)
        cls.matched = analyze_speech_song(_synthetic("matched"), 16000)

    def test_mismatch_flagged_with_regions_and_evidence(self):
        r = self.mismatch
        self.assertTrue(r["available"])
        self.assertTrue(r["applicable"])
        self.assertIn(r["verdict"], ("weak", "suspicious"))
        self.assertGreaterEqual(r["score"], 56)
        keys = {c["key"] for c in r["components"]}
        self.assertIn("room_mismatch", keys)
        self.assertIn("loudness_gap", keys)
        self.assertGreaterEqual(r["metrics"]["families_high"], 2)
        self.assertTrue(r["metrics"]["room_gate"])
        # 自动分段应能找到唱段与说段，且时间范围有序
        kinds = {g["kind"] for g in r["regions"]}
        self.assertEqual(kinds, {"singing_segment", "speech_segment"})
        for g in r["regions"]:
            self.assertLess(g["start"], g["end"])
        self.assertLess(r["main_singing"]["start"], r["main_speech"]["end"] + 10.0)
        # 证据条目带可追溯 time_ranges
        self.assertTrue(r["events"])
        for item in r["events"]:
            tr = item.get("time_ranges")
            self.assertIsInstance(tr, list)
            self.assertEqual(len(tr[0]), 2)
            self.assertLess(tr[0][0], tr[0][1])
        self.assertAlmostEqual(sum(c["weight"] for c in r["components"]), 1.0, places=2)
        self.assertTrue(r["metrics_cards"])

    def test_matched_same_room_not_flagged(self):
        r = self.matched
        self.assertTrue(r["available"])
        self.assertTrue(r["applicable"])
        self.assertIn(r["verdict"], ("normal", "natural"))
        self.assertLess(r["score"], 56)
        self.assertFalse(r["metrics"]["flag_ok"])
        self.assertEqual(r["explanations"]["for_ai"], [])

    def test_short_audio_not_applicable(self):
        r = analyze_speech_song(np.zeros(4000, dtype=np.float32), 16000)
        self.assertFalse(r["available"])
        self.assertEqual(r["verdict"], "not_applicable")
        self.assertEqual(r["score"], None)
        self.assertEqual(r["events"], [])
        self.assertTrue(r["explanations"]["caveats"])

    def test_helpers(self):
        x = np.array([0.0, 0.1, 0.2, 10.0, 10.1, 10.2])
        lab, means = _kmeans2(x.reshape(-1, 1), x)
        self.assertEqual(len(means), 2)
        self.assertEqual(len(set(lab.tolist())), 2)
        merged = _merge_intervals([(0.0, 1.0), (1.3, 2.0), (5.0, 6.0)])
        self.assertEqual(merged[0]["start"], 0.0)
        self.assertEqual(merged[0]["end"], 2.0)
        self.assertEqual(merged[1]["start"], 5.0)
        self.assertAlmostEqual(_piecewise(0.5, [(0.0, 0.0), (1.0, 100.0)]), 50.0)
        self.assertEqual(speech_song_unavailable("测试", 0.1)["verdict"], "not_applicable")


if __name__ == "__main__":
    unittest.main()