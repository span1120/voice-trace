"""舞台动作—气息稳定性与高音表情旁证测试（v1.27）。"""
from __future__ import annotations

import unittest

import numpy as np

from core.stage_effort import (
    STAGE_EFFORT_THRESHOLDS,
    analyze_stage_effort,
    stage_effort_unavailable,
)


def _base_case(mode: str = "natural", seconds: float = 18.0) -> dict:
    fps = 15.0
    afps = 100.0
    n_f = int(fps * seconds)
    n_a = int(afps * seconds)
    t_g = np.arange(n_f) / fps
    t_a = np.arange(n_a) / afps
    highs = [(3.0, 4.5), (7.0, 8.3), (11.5, 13.0), (15.0, 16.2)]
    high_a = np.zeros(n_a, dtype=bool)
    high_g = np.zeros(n_f, dtype=bool)
    for a, b in highs:
        high_a |= (t_a >= a) & (t_a <= b)
        high_g |= (t_g >= a) & (t_g <= b)

    rng = np.random.default_rng(7 if mode == "suspicious" else 11)
    # ---------- 音频 ----------
    midi = np.full(n_a, 60.0)
    if mode == "suspicious":
        midi += 0.012 * np.sin(2 * np.pi * 0.3 * t_a) + rng.normal(0, 0.004, n_a)
        midi[high_a] = 69.0 + 0.010 * np.sin(2 * np.pi * 0.4 * t_a[high_a]) + rng.normal(0, 0.004, int(high_a.sum()))
        db = 18.0 + 0.05 * np.sin(2 * np.pi * 0.5 * t_a) + rng.normal(0, 0.025, n_a)
    else:
        # 真人：有自然颤音与乐句起伏；高音段音色更用力
        midi += 0.22 * np.sin(2 * np.pi * 5.4 * t_a) + 0.08 * np.sin(2 * np.pi * 0.6 * t_a)
        midi[high_a] = 69.0 + 0.30 * np.sin(2 * np.pi * 5.7 * t_a[high_a]) + 0.10 * np.sin(2 * np.pi * 1.0 * t_a[high_a])
        db = 18.0 + 1.10 * np.sin(2 * np.pi * 0.55 * t_a) + 0.35 * np.sin(2 * np.pi * 5.4 * t_a)
        db[high_a] += 2.0 + 0.5 * np.sin(2 * np.pi * 0.9 * t_a[high_a])
    A = {
        "t": t_a, "midi": midi, "voiced": np.ones(n_a, dtype=bool), "db": db,
        "noise_floor_db": -48.0,
    }

    # ---------- 画面 ----------
    rows = []
    if mode == "suspicious":
        for i, t in enumerate(t_g):
            hi = bool(high_g[i])
            # 常规段就大幅摆动，高难段动作更大、更急
            amp_x = 0.130 if hi else 0.065
            amp_roll = 0.175 if hi else 0.070
            amp_zoom = 0.130 if hi else 0.045
            cx = 0.5 + amp_x * np.sin(2 * np.pi * 0.85 * t)
            cy = 0.42 + 0.60 * amp_x * np.sin(2 * np.pi * 0.85 * t + 0.75)
            roll = amp_roll * np.sin(2 * np.pi * 0.72 * t + 0.3)
            fw = 160.0 * np.exp(amp_zoom * np.sin(2 * np.pi * 0.95 * t + 0.5))
            # 平脸：眼裂/挤眼/面颊几乎不动；第 2、4 个高音段只皱眉（browDown 抬高）
            eye = 0.050 + 0.004 * np.sin(2 * np.pi * 0.4 * t)
            squint = 0.12 + 0.022 * np.sin(2 * np.pi * 0.35 * t)
            cheek = 0.12 + 0.022 * np.sin(2 * np.pi * 0.32 * t)
            brow = 0.12 + 0.022 * np.sin(2 * np.pi * 0.36 * t)
            if (3.0 <= t <= 4.5) or (11.5 <= t <= 13.0):
                brow += 0.24   # 只皱眉
            inner = 0.12 + 0.020 * np.sin(2 * np.pi * 0.3 * t)
            # 第 3 个高音段连下颌都几乎不动（平脸）；第 1/4 段只有嘴张而眉眼不参与
            jaw_bump = 0.0 if (7.0 <= t <= 8.3) else (0.15 if hi else 0.0)
            jaw = 0.25 + jaw_bump + 0.020 * np.sin(2 * np.pi * 0.4 * t)
            rows.append({
                "t": round(float(t), 3), "ok": 1, "cx": cx, "cy": cy, "roll": roll,
                "face_w_px": fw, "gap": 0.05, "iaper": 0.02, "jaw": jaw,
                "eye": eye, "bs_ok": 1.0, "bs_jaw": jaw, "bs_eye_squint": squint,
                "bs_cheek": cheek, "bs_brow_down": brow, "bs_brow_inner": inner,
            })
    elif mode == "natural":
        for i, t in enumerate(t_g):
            hi = bool(high_g[i])
            # 常规段自然小幅晃动，高难段明显收住动作给气息让路
            amp_x = 0.010 if hi else 0.040
            roll = (0.008 if hi else 0.035) * np.sin(2 * np.pi * 0.5 * t + 0.2)
            fw = 160.0 * (1.0 + (0.004 if hi else 0.016) * np.sin(2 * np.pi * 0.6 * t))
            cx = 0.5 + amp_x * np.sin(2 * np.pi * 0.6 * t)
            cy = 0.42 + 0.45 * amp_x * np.sin(2 * np.pi * 0.6 * t + 0.6)
            eye = 0.050 + 0.004 * np.sin(2 * np.pi * 0.4 * t)
            squint = 0.12 + 0.025 * np.sin(2 * np.pi * 0.4 * t)
            cheek = 0.12 + 0.025 * np.sin(2 * np.pi * 0.35 * t)
            brow = 0.12 + 0.025 * np.sin(2 * np.pi * 0.33 * t)
            inner = 0.12 + 0.020 * np.sin(2 * np.pi * 0.3 * t)
            jaw = 0.25 + 0.020 * np.sin(2 * np.pi * 0.4 * t)
            if hi:
                # 高音段：紧闭双眼 + 挤眼 + 面颊上提 + 皱眉 + 下颌打开
                k = min(1.0, max(0.0, (t - min([a for a, _ in highs if a - 0.05 <= t <= _ + 0.05] + [t - 0.5])) / 0.20))
                eye -= 0.014 * k
                squint += 0.18 * k
                cheek += 0.16 * k
                brow += 0.10 * k
                inner += 0.05 * k
                jaw += 0.16 * k
            rows.append({
                "t": round(float(t), 3), "ok": 1, "cx": cx, "cy": cy, "roll": roll,
                "face_w_px": fw, "gap": 0.05, "iaper": 0.02, "jaw": jaw,
                "eye": eye, "bs_ok": 1.0, "bs_jaw": jaw, "bs_eye_squint": squint,
                "bs_cheek": cheek, "bs_brow_down": brow, "bs_brow_inner": inner,
            })
    elif mode == "no_face":
        rows = [{"t": round(float(t), 3), "ok": 0} for t in t_g]
    elif mode == "monotone":
        midi = np.full(n_a, 60.0) + 0.25 * np.sin(2 * np.pi * 5.5 * t_a)
        A["midi"] = midi
        for i, t in enumerate(t_g):
            rows.append({
                "t": round(float(t), 3), "ok": 1,
                "cx": 0.5 + 0.09 * np.sin(2 * np.pi * 0.8 * t),
                "cy": 0.42 + 0.05 * np.sin(2 * np.pi * 0.8 * t + 0.7),
                "roll": 0.13 * np.sin(2 * np.pi * 0.7 * t),
                "face_w_px": 160.0 * np.exp(0.10 * np.sin(2 * np.pi * 0.9 * t)),
                "gap": 0.05, "iaper": 0.02, "jaw": 0.3,
                "eye": 0.05, "bs_ok": 1.0, "bs_jaw": 0.3, "bs_eye_squint": 0.12,
                "bs_cheek": 0.12, "bs_brow_down": 0.12, "bs_brow_inner": 0.12,
            })
    elif mode == "no_blendshape":
        A = {
            "t": t_a, "midi": midi, "voiced": np.ones(n_a, dtype=bool), "db": db,
            "noise_floor_db": -48.0,
        }
        for i, t in enumerate(t_g):
            rows.append({
                "t": round(float(t), 3), "ok": 1,
                "cx": 0.5 + 0.085 * np.sin(2 * np.pi * 0.8 * t),
                "cy": 0.42 + 0.05 * np.sin(2 * np.pi * 0.8 * t + 0.7),
                "roll": 0.11 * np.sin(2 * np.pi * 0.7 * t),
                "face_w_px": 160.0 * np.exp(0.07 * np.sin(2 * np.pi * 0.9 * t)),
                "gap": 0.05, "iaper": 0.02, "jaw": 0.3, "eye": 0.05,
                "bs_ok": 0.0, "bs_jaw": np.nan, "bs_eye_squint": np.nan,
                "bs_cheek": np.nan, "bs_brow_down": np.nan, "bs_brow_inner": np.nan,
            })
    return {
        "rows": rows, "t_grid": t_g, "fps": fps,
        "gap": np.full(n_f, 0.05), "iaper": np.full(n_f, 0.02), "jawopen": np.full(n_f, 0.3),
        "A": A, "audio_source": "vocals", "duration_s": seconds,
    }


class TestStageEffort(unittest.TestCase):
    def test_suspicious_big_motion_ultra_stable_flat_face(self):
        c = _base_case("suspicious")
        r = analyze_stage_effort(c["rows"], c["t_grid"], c["fps"], c["gap"], c["iaper"], c["jawopen"], c["A"],
                                 audio_source=c["audio_source"], duration_s=c["duration_s"])
        self.assertTrue(r["available"] and r["applicable"], r)
        self.assertIn(r["verdict"], ("suspicious", "weak"), r)
        self.assertGreaterEqual(r["score"], STAGE_EFFORT_THRESHOLDS["strong_score"], r)
        self.assertGreaterEqual(r["metrics"]["suspicious_window_count"], 3, r["metrics"])
        self.assertGreaterEqual(r["metrics"]["suspicious_seconds"], 3.0, r["metrics"])
        self.assertTrue(any(e["type"] == "motion_breath_mismatch" for e in r["events"]))
        self.assertTrue(any(e["type"] == "high_demand_motion_nonretraction" for e in r["events"]))
        types = {e.get("type") for e in r["events"]}
        self.assertIn("high_note_brow_only", types)
        self.assertIn("high_note_effort_missing", types)
        self.assertTrue(all(e.get("time_range") for e in r["events"]))
        self.assertTrue(r["explanations"]["for_ai"])
        self.assertTrue(r["explanations"]["caveats"])
        self.assertGreaterEqual(r["metrics"]["high_effort_brow_only_events"], 2, r["metrics"])
        self.assertGreaterEqual(r["metrics"]["high_effort_flat_events"], 1, r["metrics"])
        # 三分量都可用并带权重
        keys = [x["key"] for x in r["components"]]
        self.assertEqual(keys, ["motion_breath_stability", "high_demand_non_retraction", "high_note_facial_effort"])
        self.assertAlmostEqual(sum(x["weight"] for x in r["components"]), 1.0, places=2)

    def test_natural_retraction_and_eye_closure(self):
        c = _base_case("natural")
        r = analyze_stage_effort(c["rows"], c["t_grid"], c["fps"], c["gap"], c["iaper"], c["jawopen"], c["A"],
                                 audio_source=c["audio_source"], duration_s=c["duration_s"])
        self.assertTrue(r["available"] and r["applicable"], r)
        self.assertIn(r["verdict"], ("natural", "normal"), r)
        self.assertLess(r["score"], 50.0, r)
        self.assertEqual(r["metrics"]["suspicious_window_count"], 0, r["metrics"])
        self.assertTrue(r["explanations"]["for_real"])
        comp2 = [x for x in r["components"] if x["key"] == "high_demand_non_retraction"][0]
        comp3 = [x for x in r["components"] if x["key"] == "high_note_facial_effort"][0]
        self.assertLess(comp2["score"], 50.0)
        self.assertLess(comp3["score"], 50.0)
        self.assertGreaterEqual(r["metrics"]["high_effort_present_events"], 3, r["metrics"])
        self.assertFalse(r["events"] and any(e["type"] == "motion_breath_mismatch" for e in r["events"]))

    def test_no_face_not_applicable(self):
        c = _base_case("no_face")
        r = analyze_stage_effort(c["rows"], c["t_grid"], c["fps"], c["gap"], c["iaper"], c["jawopen"], c["A"])
        self.assertFalse(r["available"])
        self.assertEqual(r["verdict"], "not_applicable")
        u = stage_effort_unavailable("测试")
        self.assertFalse(u["available"])

    def test_monotone_no_high_zone_only_motion_component(self):
        c = _base_case("monotone")
        r = analyze_stage_effort(c["rows"], c["t_grid"], c["fps"], c["gap"], c["iaper"], c["jawopen"], c["A"])
        self.assertTrue(r["available"] and r["applicable"], r)
        self.assertFalse(r["metrics"]["high_zone"]["available"])
        self.assertEqual([x["key"] for x in r["components"]], ["motion_breath_stability"])
        # 单调旋律没有高音段可用于高难/表情分量，只剩动作—气息分量；自然起伏的响度不应被判可疑
        self.assertLess(r["score"], 56.0)
        self.assertIn(r["verdict"], ("natural", "normal"))
        self.assertTrue(r["summary"])

    def test_no_blendshape_still_available_without_effort_component(self):
        c = _base_case("no_blendshape")
        r = analyze_stage_effort(c["rows"], c["t_grid"], c["fps"], c["gap"], c["iaper"], c["jawopen"], c["A"])
        self.assertTrue(r["available"] and r["applicable"], r)
        self.assertNotIn("high_note_facial_effort", [x["key"] for x in r["components"]])
        self.assertTrue(r["metrics_cards"])


if __name__ == "__main__":
    unittest.main()