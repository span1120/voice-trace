"""v1.17 多声源（双声重叠 / 无气口极速双音色交替）旁证模块单元测试。

使用可控合成信号验证：
- 单人单声不误报；
- 非整数泛音关系的双声重叠（三度/五度）可检出；
- 八度叠唱因与主基频整数泛音重合而按设计漏检（边界记录）；
- 0.19 s 极短无气口双音色交替可检出，带 120 ms 停顿或 0.9 s 慢速交替不误报。
"""
from __future__ import annotations

import math
import unittest

import numpy as np

from core.multivoice import analyze_multivoice

SR = 16000


def synth_voice(
    f0: float = 220.0,
    dur: float = 4.0,
    vib_rate: float = 5.0,
    vib_st: float = 0.25,
    seed: int = 0,
    formant: float = 900.0,
    bw: float = 500.0,
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(int(dur * SR)) / SR
    f = f0 * 2 ** ((vib_st * np.sin(2 * np.pi * vib_rate * t) + 0.05 * np.sin(2 * np.pi * 0.7 * t)) / 12)
    ph = 2 * np.pi * np.cumsum(f) / SR
    y = np.zeros_like(t)
    for h in range(1, 16):
        amp = (1.0 / h) * np.exp(-0.5 * ((h * f0 - formant) / bw) ** 2)
        y += amp * np.sin(h * ph + rng.uniform(0, 6.28))
    return (y / (np.max(np.abs(y)) + 1e-9) * 0.3).astype(np.float32)


def alternate(segs: list[tuple[np.ndarray, float]], xfade: float = 0.006, gap: float = 0.0) -> np.ndarray:
    out = []
    nf = int(xfade * SR)
    ng = int(gap * SR)
    rng = np.random.default_rng(0)
    for k, (sig, dur) in enumerate(segs):
        n = int(dur * SR)
        s = sig[:n].copy()
        if nf > 0:
            s[:nf] *= np.linspace(0, 1, nf)
            s[-nf:] *= np.linspace(1, 0, nf)
        out.append(s)
        if k < len(segs) - 1 and ng > 0:
            out.append(rng.normal(0, 0.001, ng).astype(np.float32))
    return np.concatenate(out).astype(np.float32)


class MultiVoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.A = synth_voice(220.0, 4.0, seed=1, formant=800.0, bw=350.0)
        cls.B = synth_voice(220.0, 4.0, seed=2, formant=1700.0, bw=450.0)
        cls.C = synth_voice(330.0, 4.0, seed=3, formant=800.0, bw=350.0)
        cls.D = synth_voice(300.0, 4.0, seed=4, formant=1100.0, bw=400.0)
        cls.F277 = synth_voice(277.0, 4.0, seed=2)

    def test_unavailable_on_silence(self):
        r = analyze_multivoice(np.zeros(SR * 3, dtype=np.float32), SR)
        self.assertFalse(r["available"])
        self.assertEqual(r["verdict"], "unavailable")
        self.assertIn("静音", r["summary"])

    def test_solo_single_voice_not_flagged(self):
        r = analyze_multivoice(self.A, SR, source="synth", face_visible_hint=True)
        self.assertTrue(r["available"])
        self.assertEqual(r["verdict"], "natural")
        self.assertLessEqual(r["score"], 42.0)
        self.assertEqual(r["events"], [])
        self.assertEqual(r["metrics"]["dual_pitch_episodes"], 0)
        self.assertEqual(r["metrics"]["rapid_switch_episodes"], 0)
        self.assertEqual(len(r["metrics_cards"]), 4)
        self.assertTrue(r["metrics"]["face_visible_hint"])
        self.assertIn("画面上下文", r["summary"])
        self.assertTrue(r["explanations"]["for_real"])
        self.assertEqual(r["explanations"]["for_ai"], [])
        self.assertEqual(len(r["components"]), 2)

    def test_dual_third_detected_as_simultaneous(self):
        y = self.A + self.F277 * 0.6
        r = analyze_multivoice(y, SR, content_type="music", source="synth")
        self.assertTrue(r["available"])
        self.assertEqual(r["verdict"], "suspicious")
        self.assertGreaterEqual(r["score"], 64.0)
        dual = [e for e in r["events"] if e["kind"] == "dual_pitch"]
        self.assertGreaterEqual(len(dual), 1)
        ev = dual[0]
        self.assertGreaterEqual(ev["harmonic_share"], 0.28)
        self.assertGreaterEqual(ev["interval_st"], 3.2)
        self.assertLessEqual(ev["interval_st"], 4.8)
        self.assertTrue(r["time_ranges"])
        self.assertTrue(any(x["key"] == "simultaneous_dual_pitch" for x in r["explanations"]["for_ai"]))
        comp = {c["key"]: c for c in r["components"]}
        self.assertGreaterEqual(comp["simultaneous_dual_pitch"]["score"], 64.0)
        self.assertEqual(r["metrics"]["rapid_switch_episodes"], 0)

    def test_dual_fifth_detected(self):
        y = self.A + self.C * 0.7
        r = analyze_multivoice(y, SR, source="synth")
        self.assertEqual(r["verdict"], "suspicious")
        dual = [e for e in r["events"] if e["kind"] == "dual_pitch"]
        self.assertGreaterEqual(len(dual), 1)
        self.assertGreaterEqual(dual[0]["harmonic_share"], 0.28)

    def test_octave_duet_is_documented_limitation(self):
        octave = synth_voice(440.0, 4.0, seed=5)
        y = self.A + octave * 0.7
        r = analyze_multivoice(y, SR, source="synth")
        # 八度叠唱的所有谐波都与主基频重合，按设计不判双声重叠（边界）
        self.assertEqual(r["metrics"]["dual_pitch_episodes"], 0)
        self.assertEqual(r["verdict"], "natural")
        self.assertTrue(any("八度" in c for c in r["explanations"]["caveats"]))

    def test_rapid_switch_without_breath_detected(self):
        y = alternate([(self.A if k % 2 == 0 else self.B, 0.19) for k in range(20)])
        r = analyze_multivoice(y, SR, source="synth")
        self.assertTrue(r["available"])
        sw = [e for e in r["events"] if e["kind"] == "rapid_switch"]
        self.assertGreaterEqual(len(sw), 1)
        ev = max(sw, key=lambda x: x["switches"])
        self.assertGreaterEqual(ev["switches"], 10)
        self.assertGreaterEqual(ev["peak_switches"], 3)
        self.assertLessEqual(ev["max_internal_gap_ms"], 50)
        self.assertLessEqual(ev["median_run_ms"], 600)
        self.assertGreaterEqual(ev["median_run_ms"], 120)
        self.assertGreaterEqual(ev["cluster_distance"], 1.25)
        self.assertNotEqual(r["verdict"], "suspicious")  # 仅极速切换单模态封顶 63、不判强
        self.assertEqual(r["verdict"], "weak")
        self.assertTrue(any(x["key"] == "rapid_timbre_switching_without_breath" for x in r["explanations"]["for_ai"]))
        self.assertEqual(r["metrics"]["dual_pitch_episodes"], 0)

    def test_switches_with_120ms_gaps_not_flagged(self):
        y = alternate([(self.A if k % 2 == 0 else self.B, 0.19) for k in range(20)], gap=0.12)
        r = analyze_multivoice(y, SR, source="synth")
        self.assertEqual(r["metrics"]["rapid_switch_episodes"], 0)
        self.assertEqual([e for e in r["events"] if e["kind"] == "rapid_switch"], [])
        self.assertEqual(r["verdict"], "natural")

    def test_slow_alternation_not_flagged(self):
        y = alternate([(self.A, 0.9), (self.B, 0.9)] * 2)
        r = analyze_multivoice(y, SR, source="synth")
        self.assertEqual(r["metrics"]["rapid_switch_episodes"], 0)
        self.assertEqual([e for e in r["events"] if e["kind"] == "rapid_switch"], [])
        self.assertEqual(r["verdict"], "natural")

    def test_resamples_to_16k(self):
        import librosa

        y44 = synth_voice(220.0, 3.0, seed=6)
        y22 = librosa.resample(y44, orig_sr=SR, target_sr=22050).astype(np.float32)
        r = analyze_multivoice(y22, 22050, source="synth")
        self.assertTrue(r["available"])
        self.assertGreaterEqual(r["metrics"]["voiced_seconds"], 2.5)


if __name__ == "__main__":
    unittest.main()