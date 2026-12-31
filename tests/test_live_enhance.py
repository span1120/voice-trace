# -*- coding: utf-8 -*-
"""实时检测增强：多窗稳定 / 报警迟滞 / 无人声保持 / 短窗人声分离降级。"""
import unittest
from unittest import mock

import numpy as np

from core import singing
from core.live_enhance import (
    LiveScoreStabilizer,
    assess_vocal_activity,
    prepare_live_window,
)


class LiveEnhanceTests(unittest.TestCase):
    def test_stabilizer_recency_weighted_and_alarm_needs_two_high_windows(self):
        st = LiveScoreStabilizer(window_count=3)
        r1 = st.update(90.0)
        self.assertEqual(r1["p_ai"], 90.0)
        self.assertFalse(r1["alarm"])
        r2 = st.update(88.0)
        # 两窗时按近因权重 0.55/0.30 归一化：88×0.647 + 90×0.353 ≈ 88.71
        self.assertAlmostEqual(r2["p_ai"], 88.71, places=1)
        self.assertTrue(r2["alarm"])
        r3 = st.update(30.0)
        # 最新低分权重最大：30×0.55 + 88×0.30 + 90×0.15 = 56.4；最新原始窗 <50 立即解除报警
        self.assertAlmostEqual(r3["p_ai"], 56.4, places=1)
        self.assertEqual(r3["p_window"], 30.0)
        self.assertFalse(r3["alarm"])
        r4 = st.update(31.0)
        self.assertAlmostEqual(r4["p_ai"], 39.25, places=1)

    def test_stabilizer_single_spike_does_not_alarm(self):
        st = LiveScoreStabilizer(window_count=3)
        st.update(20.0)
        st.update(20.0)
        r = st.update(98.0)
        self.assertAlmostEqual(r["p_ai"], 62.9, places=1)  # 最新高分把稳定分拉过 60
        self.assertFalse(r["alarm"])                      # 但只有一个原始窗 ≥60，不报警
        r2 = st.update(8.0)
        self.assertLess(r2["p_ai"], 50.0)
        self.assertFalse(r2["alarm"])

    def test_stabilizer_alarm_hysteresis_between_50_and_60(self):
        st = LiveScoreStabilizer(window_count=3)
        st.update(70.0); st.update(72.0); st.update(68.0)
        self.assertTrue(st.alarm)
        r = st.update(55.0)
        self.assertAlmostEqual(r["p_ai"], 61.45, places=1)
        self.assertTrue(r["alarm"])
        r = st.update(55.0)
        self.assertAlmostEqual(r["p_ai"], 56.95, places=1)
        self.assertTrue(r["alarm"])  # 50–60 之间延续警示
        r = st.update(45.0)
        self.assertLess(r["p_ai"], 50.0)
        self.assertFalse(r["alarm"])

    def test_stabilizer_hold_on_inactive_without_previous_score(self):
        st = LiveScoreStabilizer(window_count=3)
        r0 = st.update(None, active=False)
        self.assertFalse(r0["hold"])
        self.assertEqual(r0["p_ai"], 0.0)
        st.update(82.0)
        r = st.update(None, active=False)
        self.assertTrue(r["hold"])
        self.assertEqual(r["p_ai"], 82.0)
        self.assertFalse(r["active"])
        r2 = st.update(84.0)
        self.assertAlmostEqual(r2["p_ai"], 83.29, places=1)
        self.assertTrue(r2["alarm"])
        # 连续 2 窗无人声：清空旧高分解除报警，不再无限期保持
        h1 = st.update(None, active=False)
        self.assertTrue(h1["hold"])
        self.assertTrue(h1["alarm"])
        h2 = st.update(None, active=False)
        self.assertFalse(h2["hold"])
        self.assertFalse(h2["alarm"])
        self.assertEqual(h2["p_ai"], 0.0)
        self.assertEqual(h2["score_windows"], 0)
        # 重新有人声后从零开始：需要 2 个 ≥60 窗才再报警
        n1 = st.update(85.0)
        self.assertFalse(n1["alarm"])
        n2 = st.update(86.0)
        self.assertTrue(n2["alarm"])

    def test_stabilizer_reset(self):
        st = LiveScoreStabilizer()
        st.update(80.0)
        st.update(80.0)
        self.assertTrue(st.alarm)
        st.reset()
        self.assertFalse(st.alarm)
        self.assertIsNone(st.last_score)
        r = st.update(None, active=False)
        self.assertFalse(r["hold"])

    def test_assess_vocal_activity_silence_and_fallback_noise(self):
        silent = np.zeros(16000, dtype=np.float32)
        ok, reason = assess_vocal_activity(silent, {"active": True, "kind": "speech", "confidence": 80})
        self.assertFalse(ok)
        self.assertIn("过静", reason)
        ok, _ = assess_vocal_activity(silent, {"active": False, "kind": "unknown", "confidence": 0})
        self.assertFalse(ok)
        loud = np.full(16000, 0.05, dtype=np.float32)
        ok, _ = assess_vocal_activity(loud, {"active": True, "kind": "singing", "confidence": 10, "features": {"voiced_seconds": 1.0}})
        self.assertTrue(ok)
        ok, reason = assess_vocal_activity(loud, {"active": True, "kind": "speech", "confidence": 25.0, "features": {"voiced_seconds": 0.0}})
        self.assertFalse(ok)
        self.assertIn("清晰人声", reason)

    def test_prepare_live_window_fallback_and_success(self):
        target = np.linspace(-0.1, 0.1, 64600, dtype=np.float32)
        ctx = np.concatenate([np.zeros(30000, dtype=np.float32), target])

        p0 = prepare_live_window(target, ctx, use_separation=False)
        self.assertFalse(p0["separated"])
        self.assertEqual(p0["audio"].shape, target.shape)

        def fake_sep(c, n, device=None):
            self.assertEqual(n, target.size)
            return {"audio": np.ones(n, dtype=np.float32) * 0.25, "device": "cuda", "context_s": 5.9,
                    "separation_ms": 12.3, "vocal_share": 0.7, "vocal_rms": 0.03}

        with mock.patch.object(singing, "separate_vocals_live", side_effect=fake_sep):
            p1 = prepare_live_window(target, ctx, device="cuda", use_separation=True)
            self.assertTrue(p1["separated"])
            self.assertEqual(p1["device"], "cuda")
            self.assertEqual(p1["separation_ms"], 12.3)
            self.assertEqual(p1["vocal_share"], 0.7)
            self.assertTrue(np.allclose(p1["audio"], 0.25))
            # 上下文末尾与目标窗不一致时，只用目标窗
            wrong_ctx = np.zeros(target.size, dtype=np.float32)
            p2 = prepare_live_window(target, wrong_ctx, device="cuda", use_separation=True)
            self.assertTrue(p2["separated"])

        with mock.patch.object(singing, "separate_vocals_live", side_effect=RuntimeError("gpu oom")):
            p3 = prepare_live_window(target, ctx, device="cuda", use_separation=True)
            self.assertFalse(p3["separated"])
            self.assertIn("gpu oom", p3["reason"])
            self.assertTrue(np.allclose(p3["audio"], target))

    def test_live_separation_ready_cpu_disabled(self):
        with mock.patch.object(singing, "demucs_status", return_value={"available": True, "module": True, "weights": True, "missing": []}):
            r = singing.live_separation_ready("cpu")
            self.assertFalse(r["available"])
            self.assertEqual(r["device"], "cpu")
            with mock.patch.object(singing.torch.cuda, "is_available", return_value=False):
                r2 = singing.live_separation_ready("cuda")
                self.assertFalse(r2["available"])
            with mock.patch.object(singing.torch.cuda, "is_available", return_value=True):
                r3 = singing.live_separation_ready("cuda")
                self.assertTrue(r3["available"])
                self.assertEqual(r3["device"], "cuda")

    def test_burst_guard_rejects_three_window_moderate_burst(self):
        # 真唱段尾 58.5–64.5s 连续 3 窗 82.7 / 80.7 / 72.2（都未到 88 强证据），不能把主码表抬过 60。
        st = LiveScoreStabilizer(burst_guard=True)
        for v in (9.3, 12.1, 7.0, 31.5):
            st.update(v)
        for v in (82.69, 80.72, 72.24):
            r = st.update(v)
            self.assertLess(r["p_ai"], 60.0)
            self.assertTrue(r["pending"])
            self.assertFalse(r["alarm"])
        r = st.update(20.26)
        self.assertLess(r["p_ai"], 60.0)
        self.assertFalse(r["alarm"])

    def test_burst_guard_strong_ai_segment_confirms_and_peak_holds(self):
        st = LiveScoreStabilizer(burst_guard=True)
        r = st.update(11.8)
        self.assertLess(r["p_ai"], 20.0)
        # 第一个中高分窗（70.5）不算确认：主码表保持进入候选前的低读数
        r = st.update(70.5)
        self.assertAlmostEqual(r["p_ai"], 11.8, places=1)
        self.assertTrue(r["pending"])
        self.assertFalse(r["alarm"])
        # 强证据窗（≥88）且最近连续两窗 ≥60：确认进入高分 Episode
        r = st.update(90.17)
        self.assertGreater(r["p_ai"], 60.0)
        self.assertTrue(r["alarm"])
        self.assertFalse(r["pending"])
        r = st.update(96.42)
        high_peak = r["p_ai"]
        r = st.update(97.97)
        high_peak = max(high_peak, r["p_ai"])
        # AI 段尾混入下一段后原始分掉到 67.6：确认期内峰值保持，读数不能提前回落
        r = st.update(67.62)
        self.assertGreaterEqual(r["p_ai"], high_peak - 0.01)
        self.assertTrue(r["alarm"])
        # 真正低分窗（<50）才解除并回落
        r = st.update(1.06)
        self.assertLess(r["p_ai"], 50.0)
        self.assertFalse(r["alarm"])

    def test_burst_guard_moderate_needs_four_consecutive_high_windows(self):
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(20.0)
        for v in (70.0, 72.0, 68.0):
            r = st.update(v)
            self.assertLess(r["p_ai"], 60.0)
            self.assertFalse(r["alarm"])
        r = st.update(65.0)
        self.assertGreaterEqual(r["p_ai"], 60.0)
        self.assertTrue(r["alarm"])

    def test_burst_guard_single_strong_window_does_not_confirm(self):
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(20.0); st.update(20.0)
        r = st.update(95.0)
        self.assertLess(r["p_ai"], 60.0)
        self.assertTrue(r["pending"])
        self.assertFalse(r["alarm"])
        r = st.update(90.0)
        self.assertGreater(r["p_ai"], 60.0)
        self.assertTrue(r["alarm"])

    def test_burst_guard_strong_windows_inside_ongoing_singing_do_not_confirm(self):
        # 真唱段尾高潮句的典型形态：前 3 窗里已有 singing，随后 70→93→60 三窗高但段尾即回落。
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(30.0, kind_name="singing")
        st.update(35.0, kind_name="speech")
        baseline = st.update(40.0, kind_name="singing")["p_ai"]
        for v in (70.09, 92.96, 60.18):
            r = st.update(v, kind_name="speech")
            self.assertLess(r["p_ai"], 60.0)
            self.assertTrue(r["pending"])
            self.assertFalse(r["alarm"])
        r = st.update(10.78, kind_name="speech")
        # 低分窗到来时，旧高分滑出前稳定值不能被顶高反跳
        self.assertLessEqual(r["p_ai"], baseline + 0.01)
        self.assertFalse(r["alarm"])

    def test_burst_guard_ongoing_singing_does_not_confirm_by_four_to_seven_window_delay(self):
        # v1.51 用连续 4 窗确认，真唱段尾高分拖 3–4 秒仍会跳高；v1.52 起歌声上下文里
        # 连续 4–7 窗高分都保持待确认，不把误报延时播放出来。
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(30.0, kind_name="singing")
        st.update(35.0, kind_name="speech")
        baseline = st.update(40.0, kind_name="singing")["p_ai"]
        for v in (70.0, 93.0, 80.0, 80.0, 75.0, 90.0, 70.0):
            r = st.update(v, kind_name="speech")
            self.assertLess(r["p_ai"], 60.0)
            self.assertEqual(r["p_ai"], baseline)
            self.assertTrue(r["pending"])
            self.assertFalse(r["alarm"])
        r = st.update(20.0, kind_name="speech")
        self.assertLessEqual(r["p_ai"], baseline + 0.01)
        self.assertFalse(r["alarm"])

    def test_burst_guard_ongoing_singing_only_confirms_after_ten_persistent_windows(self):
        # 歌声段被锁住后，只有连续 10 窗（约 15 秒）都 ≥60 的长程高证据才确认。
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(30.0, kind_name="singing")
        st.update(35.0, kind_name="speech")
        baseline = st.update(40.0, kind_name="singing")["p_ai"]
        for v in (70.0, 93.0, 80.0, 80.0, 75.0, 90.0, 70.0, 85.0, 88.0):
            r = st.update(v, kind_name="speech")
            self.assertLess(r["p_ai"], 60.0)
            self.assertEqual(r["p_ai"], baseline)
            self.assertTrue(r["pending"])
            self.assertFalse(r["alarm"])
        r = st.update(90.0, kind_name="speech")
        self.assertGreaterEqual(r["p_ai"], 60.0)
        self.assertTrue(r["alarm"])
        self.assertFalse(r["pending"])

    def test_burst_guard_ai_after_speech_still_confirms_on_second_high_window(self):
        # 正常从聊天/说话切到 AI 歌唱：此前没有持续歌声，仍在第二高分窗立即确认。
        # 回归：极速版真实链路里 AI 段第一高分窗曾被声型分类器标成 singing（72.39），
        # 不能因为批次内部出现 singing 就把正常 AI 段锁死。
        st = LiveScoreStabilizer(burst_guard=True)
        for v in (0.6, 0.4, 0.5, 22.0, 27.0):
            st.update(v, kind_name="speech")
        r = st.update(72.39, kind_name="singing")
        self.assertTrue(r["pending"])
        self.assertLess(r["p_ai"], 60.0)
        r = st.update(88.66, kind_name="speech")
        self.assertGreater(r["p_ai"], 60.0)
        self.assertTrue(r["alarm"])
        self.assertFalse(r["pending"])
        r = st.update(95.96, kind_name="singing")
        self.assertGreater(r["p_ai"], 60.0)
        self.assertTrue(r["alarm"])

    def test_separate_vocals_live_cpu_rejected(self):
        with self.assertRaises(RuntimeError):
            singing.separate_vocals_live(np.zeros(64600, dtype=np.float32), 64600, device="cpu")


if __name__ == "__main__":
    unittest.main()
