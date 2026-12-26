"""齿音/唇音/舌音口型—辅音声学失配（core.consonant_posture）纯逻辑单元测试。

不需要 GPU、模型权重或网络；用合成口型/音频时间线验证：
- 可见辅音类口型动作附近有对应辅音声学标记 → 不报失配（natural）；
- 口型在演咬字、音频却是平滑持续元音 → 报失配，并达到 suspicious 门槛；
- 展唇但内唇区域是暗腔/不露齿 → 不应当作齿音体态；
- 圆唇（pucker 高）造成的收窄 → 不应当作舌音可见代理；
- 前后静音/非演唱、过短输入 → 不适用/不可用，且不崩溃；
- 输出结构、权重归一与 JSON 可序列化。
"""
from __future__ import annotations

import json
import unittest

import numpy as np

from core.consonant_posture import (
    CONSONANT_POSTURE_THRESHOLDS,
    analyze_consonant_posture,
    consonant_posture_unavailable,
)


def _make_case(natural: bool = False, *, mode: str = "normal"):
    """合成 20 s、15 fps 口型序列与 100 Hz 音频特征。"""
    fps = 15.0
    dur = 20.0
    t = np.arange(0.0, dur, 1.0 / fps)
    n = len(t)
    rt = np.arange(0.0, dur, 0.01)
    nr = len(rt)
    rng = np.random.default_rng(1234 if natural else 4321)

    base = 0.012 * np.sin(2 * np.pi * 0.35 * t)
    gap = 0.095 + base
    lipw = 0.42 + 0.3 * base
    jaw = 0.22 + 0.02 * np.sin(2 * np.pi * 0.25 * t)
    pucker = np.full(n, 0.05)
    tissue = np.full(n, 0.62)
    cavity = np.full(n, 0.18)

    # 3 次唇音（闭唇）、3 次齿音（展唇窄口+露齿）、2 次舌音代理（中性唇短暂收窄）
    events = [
        ("labial", 2.0), ("labial", 5.0), ("labial", 8.0),
        ("dental", 11.0), ("dental", 14.0), ("dental", 17.0),
        ("lingual", 3.5), ("lingual", 12.5),
    ]
    # 注意：dental 与 lingual 的相邻时间需要与唇音错开，避免桥接合并
    idx_of = {}
    for cat, tt in events:
        i = int(round(tt * fps))
        idx_of[(cat, tt)] = i
        if cat == "labial":
            gap[i] = 0.018
        elif cat == "dental":
            gap[i] = 0.042
            lipw[i] = 0.56
            tissue[i] = 0.78
            cavity[i] = 0.05
        else:
            gap[i] = 0.042
        if mode == "dark_cavity" and cat == "dental":
            tissue[i] = 0.12
            cavity[i] = 0.82
        if mode == "puckered" and cat == "lingual":
            pucker[i] = 0.85

    # 100 Hz 音频：平滑持续元音基线
    rdb = -20.0 + rng.normal(0.0, 0.25, nr)
    rv = np.ones(nr, dtype=bool)
    rflat = 0.020 + rng.normal(0.0, 0.0015, nr)
    rcent = 1250.0 + rng.normal(0.0, 12.0, nr)
    ronset = 0.10 + rng.normal(0.0, 0.01, nr)
    rhf = 0.030 + rng.normal(0.0, 0.0015, nr)

    if mode == "silent_context":
        rdb[:] = -70.0
        rv[:] = False

    if natural and mode == "normal":
        for cat, tt in events:
            t0 = tt
            t1 = tt + 1.0 / fps
            ev = (rt >= t0 - 0.03) & (rt <= t1 + 0.06)
            if cat == "dental":
                # 齿音/塞擦音：3–8 kHz 高频擦音能量跳升 + 非浊音噪声
                m = (rt >= t0 - 0.01) & (rt <= t1 + 0.02)
                rhf[m] = 0.58 + rng.normal(0, 0.01, int(m.sum()))
                rflat[m] = 0.16
                rcent[m] = 3600.0
                rv[m] = False
            else:
                # 唇音/舌音：短暂能量凹陷 + 爆破起音
                m = (rt >= t0) & (rt <= t1)
                if m.any():
                    rdb[m] -= 9.0
                    ronset[m] = 2.4
                    rcent[m] = 1500.0

    return dict(
        t_grid=t, fps=fps, gap=gap, lipw=lipw, jawopen=jaw, bs_pucker=pucker,
        tissue_ratio=tissue, cavity_ratio=cavity,
        raw_t=rt, raw_db=rdb, raw_voiced=rv, raw_flat=rflat, raw_cent=rcent,
        raw_onset=ronset, raw_hf_ratio=rhf, noise_floor_db=-52.0, audio_source="vocals",
    )


class ConsonantPostureTests(unittest.TestCase):
    def test_natural_consonant_postures_have_acoustic_markers(self):
        r = analyze_consonant_posture(**_make_case(True))
        self.assertTrue(r["available"])
        self.assertTrue(r["applicable"])
        self.assertEqual(r["metrics"]["assessable_total"], 8)
        self.assertEqual(r["metrics"]["mismatch_total"], 0)
        self.assertEqual(r["metrics"]["labial_assessable"], 3)
        self.assertEqual(r["metrics"]["dental_assessable"], 3)
        self.assertEqual(r["metrics"]["lingual_assessable"], 2)
        self.assertIn(r["verdict"], ("natural", "normal"))
        self.assertLess(r["score"], 56)
        self.assertAlmostEqual(sum(c["weight"] for c in r["components"]), 1.0, places=2)
        self.assertTrue(r["explanations"]["for_real"])
        self.assertFalse(r["explanations"]["for_ai"])
        self.assertTrue(r["explanations"]["caveats"])

    def test_smooth_vowel_with_visible_consonant_postures_flagged(self):
        r = analyze_consonant_posture(**_make_case(False))
        self.assertTrue(r["available"])
        self.assertTrue(r["applicable"])
        self.assertEqual(r["metrics"]["mismatch_total"], 8)
        self.assertEqual(r["metrics"]["labial_mismatched"], 3)
        self.assertEqual(r["metrics"]["dental_mismatched"], 3)
        self.assertEqual(r["metrics"]["lingual_mismatched"], 2)
        self.assertEqual(r["verdict"], "suspicious")
        self.assertGreaterEqual(r["score"], 64.0)
        self.assertTrue(all(e["mismatch"] for e in r["events"][:8]))
        self.assertTrue(all(e["time_range"][1] > e["time_range"][0] for e in r["events"]))
        self.assertGreaterEqual(len(r["explanations"]["for_ai"]), 3)
        for item in r["explanations"]["for_ai"]:
            self.assertTrue(item.get("time_ranges"))
        # 前 8 条都是失配事件（失配优先排序）
        self.assertTrue(all(e["mismatch"] for e in r["events"][:8]))
        # 结构完整 & JSON 可序列化（不允许 NaN/Inf）
        for k in ("available", "applicable", "verdict", "label", "tone", "headline", "summary",
                  "score", "components", "events", "metrics", "metrics_cards", "explanations"):
            self.assertIn(k, r)
        json.dumps(r, allow_nan=False, ensure_ascii=False)

    def test_dark_cavity_spread_not_counted_as_dental(self):
        r = analyze_consonant_posture(**_make_case(False, mode="dark_cavity"))
        # 3 个齿音体态因内唇区域为暗腔/未露齿被剔除，只剩 5 个可评估事件
        self.assertTrue(r["available"])
        self.assertTrue(r["applicable"])
        self.assertEqual(r["metrics"]["dental_assessable"], 0)
        self.assertEqual(r["metrics"]["assessable_total"], 5)
        self.assertIsNone(r["metrics"]["dental_score"])
        self.assertEqual(r["metrics"]["mismatch_total"], 5)

    def test_puckered_narrow_not_counted_as_lingual(self):
        r = analyze_consonant_posture(**_make_case(False, mode="puckered"))
        self.assertTrue(r["available"])
        self.assertTrue(r["applicable"])
        self.assertEqual(r["metrics"]["lingual_assessable"], 0)
        self.assertEqual(r["metrics"]["assessable_total"], 6)
        self.assertIsNone(r["metrics"]["lingual_score"])

    def test_silent_context_not_assessable(self):
        r = analyze_consonant_posture(**_make_case(False, mode="silent_context"))
        self.assertTrue(r["available"])
        self.assertFalse(r["applicable"])
        self.assertIsNone(r["score"])
        self.assertEqual(r["metrics"]["assessable_total"], 0)
        self.assertFalse(r["explanations"]["for_ai"])

    def test_short_input_and_unavailable_helper(self):
        t = np.arange(0, 0.5, 1 / 15.0)
        n = len(t)
        r = analyze_consonant_posture(
            t, 15.0, np.full(n, 0.08), np.full(n, 0.4), np.full(n, 0.2), None,
            np.full(n, np.nan), np.full(n, np.nan),
            np.arange(0, 0.5, 0.01), np.full(50, -20.0), np.ones(50, dtype=bool),
            np.full(50, 0.02), np.full(50, 1200.0), np.full(50, 0.1), np.full(50, 0.03),
        )
        self.assertFalse(r["available"])
        self.assertFalse(r["applicable"])
        self.assertIsNone(r["score"])
        # 无口型/全 NaN 输入不应抛异常
        r2 = analyze_consonant_posture(
            np.arange(0, 3.0, 1 / 15.0), 15.0,
            np.full(45, np.nan), np.full(45, np.nan), np.full(45, np.nan), None,
            np.full(45, np.nan), np.full(45, np.nan),
            np.arange(0, 3.0, 0.01), np.full(300, -20.0), np.ones(300, dtype=bool),
            np.full(300, 0.02), np.full(300, 1200.0), np.full(300, 0.1), np.full(300, 0.03),
        )
        self.assertFalse(r2["available"])
        u = consonant_posture_unavailable("测试")
        self.assertEqual(u["verdict"], "not_applicable")
        json.dumps(u, allow_nan=False, ensure_ascii=False)

    def test_relative_narrowing_against_local_baseline_is_detected(self):
        """口型没有闭到绝对窄阈值，但相对本人局部张口基线明显收窄，也应记入可评估事件。"""
        fps = 15.0
        t = np.arange(0.0, 20.0, 1.0 / fps)
        n = len(t)
        rt = np.arange(0.0, 20.0, 0.01)
        nr = len(rt)
        rng = np.random.default_rng(2468)
        gap = np.full(n, 0.155)  # 比默认 narrow_thr（0.082）大得多，只能靠相对收窄路径命中
        lipw = np.full(n, 0.42)
        for tt in (2.0, 5.0, 8.0, 11.0):
            i = int(round(tt * fps))
            gap[i:i + 2] = 0.085  # 0.55×局部基线、下降 0.070；两帧约 0.13 s
        rdb = -20.0 + rng.normal(0.0, 0.25, nr)
        r = analyze_consonant_posture(
            t, fps, gap, lipw, np.full(n, 0.22), np.full(n, 0.05),
            np.full(n, 0.62), np.full(n, 0.18),
            rt, rdb, np.ones(nr, dtype=bool),
            np.full(nr, 0.020 + 0.0), np.full(nr, 1250.0), np.full(nr, 0.10), np.full(nr, 0.030),
            noise_floor_db=-52.0, audio_source="vocals",
        )
        self.assertTrue(r["available"])
        self.assertTrue(r["applicable"])
        self.assertEqual(r["metrics"]["lingual_assessable"], 4)
        self.assertEqual(r["metrics"]["mismatch_total"], 4)
        # 4 次失配、约 0.53 s：达到弱疑点门槛但不足 5 次，不得直接判强疑点
        self.assertEqual(r["verdict"], "weak")
        self.assertLessEqual(r["score"], CONSONANT_POSTURE_THRESHOLDS["gate_cap_weak"])
        self.assertTrue(all(e["category"] == "lingual" for e in r["events"]))

    def test_thresholds_are_documented_and_weights_sum_to_one(self):
        T = CONSONANT_POSTURE_THRESHOLDS
        self.assertAlmostEqual(T["labial_weight"] + T["dental_weight"] + T["lingual_weight"], 1.0, places=6)
        self.assertLess(T["weak_score"], T["strong_score"])
        self.assertEqual(T["min_total_assessable"], 4)


if __name__ == "__main__":
    unittest.main()