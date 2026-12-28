"""麦克风类型—持握姿态—近讲声学一致性旁证纯逻辑测试（v1.26）。"""
from __future__ import annotations

import unittest

import numpy as np

from core.mic_posture import (
    MIC_POSTURE_THRESHOLDS,
    MIC_POSTURE_VERSION,
    analyze_mic_posture,
    mic_posture_unavailable,
)


def _case(mode: str = "mismatch") -> dict:
    fps = 15.0
    seconds = 12.0
    n_f = int(fps * seconds)
    t_g = np.arange(n_f) / fps
    afps = 100.0
    n_a = int(afps * seconds)
    t_a = np.arange(n_a) / afps
    rng = np.random.default_rng(42)
    # 持续演唱，响度稳定
    db = 18.0 + 1.2 * np.sin(2 * np.pi * 0.2 * t_a) + rng.normal(0, 0.4, n_a)
    voiced = np.ones(n_a, dtype=bool)
    if mode == "natural":
        low = np.full(n_a, 0.78)
        hf = np.full(n_a, 0.045)
    else:
        low = np.full(n_a, 0.12)
        hf = np.full(n_a, 0.20)
    A = {
        "t": t_a, "db": db, "voiced": voiced, "low_ratio": low, "hf_ratio": hf,
        "noise_floor_db": -48.0,
    }
    # 画面：持续演唱段里模拟手持麦/手挡下脸（约 1/3 时间遮挡脸部/口周）
    rows = []
    for i, t in enumerate(t_g):
        seg = (t % 3.0)
        blocked = 1.0 <= seg <= 1.9
        rows.append({"t": round(float(t), 3), "ok": 0 if blocked else 1})
    gap = np.full(n_f, 0.07 + 0.02 * np.sin(2 * np.pi * 0.5 * t_g))
    iaper = np.full(n_f, 0.02)
    jaw = np.full(n_f, 0.35)
    if mode == "short":
        gap = gap[:10]
        iaper = iaper[:10]
        jaw = jaw[:10]
        t_g = t_g[:10]
    return {
        "rows": rows, "t_grid": t_g, "fps": fps, "gap": gap, "iaper": iaper, "jawopen": jaw,
        "A": A, "audio_source": "vocals", "duration_s": seconds,
    }


class TestMicPosture(unittest.TestCase):
    def test_hold_occlusion_with_weak_near_field_is_flagged(self):
        r = analyze_mic_posture(**_case("mismatch"))
        self.assertTrue(r["available"] and r["applicable"], r)
        self.assertIn(r["verdict"], ("suspicious", "weak"), r)
        self.assertGreaterEqual(r["score"], MIC_POSTURE_THRESHOLDS["weak_score"])
        self.assertTrue(r["events"])
        self.assertTrue(r["explanations"]["for_ai"])
        self.assertTrue(r["metrics"]["manual_cues"])
        self.assertTrue(any(e.get("time_range") for e in r["events"]))

    def test_hold_occlusion_with_strong_near_field_is_consistent(self):
        r = analyze_mic_posture(**_case("natural"))
        self.assertTrue(r["available"] and r["applicable"], r)
        self.assertEqual(r["verdict"], "natural", r)
        self.assertLess(r["score"], 45.0)
        self.assertTrue(r["explanations"]["for_real"])
        self.assertFalse(r["explanations"]["for_ai"])

    def test_no_occlusion_proxy_is_not_applicable(self):
        case = _case("mismatch")
        case["rows"] = [{"t": r["t"], "ok": 1} for r in case["rows"]]
        case["gap"] = np.full(len(case["gap"]), 0.07)
        r = analyze_mic_posture(**case)
        self.assertFalse(r["available"])
        self.assertEqual(r["verdict"], "not_applicable")

    def test_low_face_coverage_not_applicable(self):
        case = _case("mismatch")
        for i, rw in enumerate(case["rows"]):
            rw["ok"] = 1 if i % 5 == 0 else 0   # 人脸覆盖仅 20%
        r = analyze_mic_posture(**case)
        self.assertFalse(r["available"])
        self.assertEqual(r["verdict"], "not_applicable")
        self.assertLess(r["metrics"]["face_coverage"], 0.35)

    def test_unavailable_short_and_schema(self):
        u = mic_posture_unavailable("测试不可用")
        self.assertFalse(u["available"])
        self.assertEqual(u["verdict"], "not_applicable")
        r = analyze_mic_posture(**_case("short"))
        self.assertFalse(r["available"])
        self.assertEqual(MIC_POSTURE_VERSION, 1)
        self.assertGreater(sum(c["weight"] for c in analyze_mic_posture(**_case("mismatch"))["components"]), 0.99)


if __name__ == "__main__":
    unittest.main()