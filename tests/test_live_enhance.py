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
        self.assertEqual((st.alarm_on_pct, st.alarm_off_pct), (70.0, 60.0))
        r1 = st.update(90.0)
        self.assertEqual(r1["p_ai"], 90.0)
        self.assertFalse(r1["alarm"])
        r2 = st.update(88.0)
        # 两窗时按近因权重 0.70/0.20 归一化：88×0.778 + 90×0.222 ≈ 88.44
        self.assertAlmostEqual(r2["p_ai"], 88.44, places=1)
        self.assertTrue(r2["alarm"])
        r3 = st.update(30.0)
        # 最新低分权重最大：30×0.70 + 88×0.20 + 90×0.10 = 47.6；最新原始窗 <60 立即解除报警
        self.assertAlmostEqual(r3["p_ai"], 47.6, places=1)
        self.assertEqual(r3["p_window"], 30.0)
        self.assertFalse(r3["alarm"])
        r4 = st.update(31.0)
        self.assertAlmostEqual(r4["p_ai"], 36.5, places=1)

    def test_stabilizer_single_spike_does_not_alarm(self):
        st = LiveScoreStabilizer(window_count=3)
        st.update(20.0)
        st.update(20.0)
        r = st.update(98.0)
        self.assertAlmostEqual(r["p_ai"], 74.6, places=1)  # 最新高分把稳定分拉过 70
        self.assertFalse(r["alarm"])                      # 但只有一个原始窗 ≥70，不报警
        r2 = st.update(8.0)
        self.assertLess(r2["p_ai"], 60.0)
        self.assertFalse(r2["alarm"])

    def test_stabilizer_alarm_hysteresis_between_60_and_70(self):
        st = LiveScoreStabilizer(window_count=3)
        st.update(75.0); st.update(78.0)
        self.assertTrue(st.alarm)
        r = st.update(65.0)
        self.assertAlmostEqual(r["p_ai"], 68.6, places=1)
        self.assertTrue(r["alarm"])
        r = st.update(62.0)
        self.assertAlmostEqual(r["p_ai"], 64.2, places=1)
        self.assertTrue(r["alarm"])  # 60–70 之间延续警示
        r = st.update(55.0)
        self.assertLess(r["p_ai"], 60.0)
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
        self.assertAlmostEqual(r2["p_ai"], 83.56, places=1)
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
        # 重新有人声后从零开始：需要 2 个 ≥70 窗才再报警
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

    def test_burst_guard_rejects_late_singing_burst(self):
        # 真唱段尾 70→93→60：前 3 个有效窗里已有 singing，连续 3 窗高但远不足 5 窗，不能抬过 70。
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(30.0, kind_name="singing")
        st.update(35.0, kind_name="speech")
        baseline = st.update(40.0, kind_name="singing")["p_ai"]
        for v in (70.09, 92.96):
            r = st.update(v, kind_name="speech")
            self.assertEqual(r["p_ai"], baseline)
            self.assertTrue(r["pending"])
            self.assertFalse(r["alarm"])
        r = st.update(60.18, kind_name="speech")
        self.assertLessEqual(r["p_ai"], baseline + 0.01)
        self.assertFalse(r["pending"])
        self.assertFalse(r["alarm"])

    def test_burst_guard_strong_ai_segment_confirms_and_peak_holds(self):
        st = LiveScoreStabilizer(burst_guard=True)
        r = st.update(11.8)
        self.assertLess(r["p_ai"], 20.0)
        # 第一个高分窗（70.5）不算确认：主码表保持进入候选前的低读数
        r = st.update(70.5)
        self.assertAlmostEqual(r["p_ai"], 11.8, places=1)
        self.assertTrue(r["pending"])
        self.assertFalse(r["alarm"])
        # 第二个高分窗（90.17）：最近 3 窗 2 窗 ≥70 且稳定分 ≥70，确认进入高分 Episode
        r = st.update(90.17)
        self.assertGreater(r["p_ai"], 70.0)
        self.assertTrue(r["alarm"])
        self.assertFalse(r["pending"])
        r = st.update(96.42)
        high_peak = r["p_ai"]
        r = st.update(97.97)
        high_peak = max(high_peak, r["p_ai"])
        # AI 段尾混入下一段后原始分掉到 67.6（仍 ≥60 保持线）：确认期内峰值保持，读数不能提前回落
        r = st.update(67.62)
        self.assertGreaterEqual(r["p_ai"], high_peak - 0.01)
        self.assertTrue(r["alarm"])
        # 真正低分窗（<60）才解除并回落
        r = st.update(1.06)
        self.assertLess(r["p_ai"], 60.0)
        self.assertFalse(r["alarm"])

    def test_burst_guard_moderate_two_of_three_high_windows_with_dip(self):
        # AI 片段分数时高时低：75→66→77，最近 3 窗里有 2 窗 ≥70 且最新窗 ≥70，第 3 窗确认；
        # 中间夹一个 66 的低分窗不会清零确认机会（旧版必须连续 4 窗 ≥60 才报）。
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(20.0)
        r = st.update(75.0)
        self.assertEqual(r["p_ai"], 20.0)
        self.assertTrue(r["pending"])
        self.assertFalse(r["alarm"])
        r = st.update(66.0)
        self.assertFalse(r["pending"])
        self.assertLessEqual(r["p_ai"], 20.0)
        self.assertFalse(r["alarm"])
        r = st.update(77.0)
        self.assertGreaterEqual(r["p_ai"], 70.0)
        self.assertTrue(r["alarm"])
        self.assertFalse(r["pending"])

    def test_burst_guard_just_above_threshold_needs_third_windows(self):
        # 72→75→76：第 2 窗虽然已有 2 窗 ≥70，但近因稳定分 68.9 <70，不能虚报越过报警线；
        # 第 3 窗稳定分 75.4 ≥70 才确认。
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(20.0)
        for v in (72.0, 75.0):
            r = st.update(v)
            self.assertTrue(r["pending"])
            self.assertLess(r["p_ai"], 70.0)
            self.assertFalse(r["alarm"])
        r = st.update(76.0)
        self.assertGreaterEqual(r["p_ai"], 70.0)
        self.assertTrue(r["alarm"])

    def test_burst_guard_single_strong_window_does_not_confirm(self):
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(20.0); st.update(20.0)
        r = st.update(95.0)
        self.assertLess(r["p_ai"], 70.0)
        self.assertTrue(r["pending"])
        self.assertFalse(r["alarm"])
        r = st.update(90.0)
        self.assertGreater(r["p_ai"], 70.0)
        self.assertTrue(r["alarm"])

    def test_burst_guard_ongoing_singing_rejects_six_persistent_windows(self):
        # 真唱段尾在歌声上下文里连续 6 窗高分仍待确认（0.75 秒步长下真实真唱尾实测最高 5 窗，留 1 窗余量）。
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(30.0, kind_name="singing")
        st.update(35.0, kind_name="speech")
        baseline = st.update(40.0, kind_name="singing")["p_ai"]
        for v in (70.0, 93.0, 80.0, 80.0, 81.0, 82.0):
            r = st.update(v, kind_name="speech")
            self.assertEqual(r["p_ai"], baseline)
            self.assertTrue(r["pending"])
            self.assertFalse(r["alarm"])
        r = st.update(20.0, kind_name="speech")
        self.assertLessEqual(r["p_ai"], baseline + 0.01)
        self.assertFalse(r["alarm"])

    def test_burst_guard_ongoing_singing_confirms_after_seven_persistent_windows(self):
        # 持续 AI 歌唱即使处在歌声上下文，连续 7 窗 ≥70 且稳定分 ≥70 就应确认报警（旧版 10 窗太久导致漏报）。
        st = LiveScoreStabilizer(burst_guard=True)
        st.update(30.0, kind_name="singing")
        st.update(35.0, kind_name="speech")
        baseline = st.update(40.0, kind_name="singing")["p_ai"]
        for v in (70.0, 93.0, 80.0, 80.0, 81.0, 82.0):
            r = st.update(v, kind_name="speech")
            self.assertEqual(r["p_ai"], baseline)
            self.assertTrue(r["pending"])
            self.assertFalse(r["alarm"])
        r = st.update(75.0, kind_name="speech")
        self.assertGreaterEqual(r["p_ai"], 70.0)
        self.assertTrue(r["alarm"])
        self.assertFalse(r["pending"])

    def test_burst_guard_real_true_singing_tail_five_strong_windows_blocked(self):
        # 回归用户 76 s 样本完整版 v1.53 真实重放（0.75 秒步长）：长真唱段尾连续 5 个强高分窗
        # 82.51→89.75→89.87→83.90→91.09（此前多窗 singing），旧 5 窗门限会在第 5 窗误报；现须全部 pending。
        st = LiveScoreStabilizer(burst_guard=True)
        for v, k in ((34.0, "speech"), (5.4, "singing"), (26.8, "singing"), (31.9, "speech"), (38.3, "singing")):
            st.update(v, kind_name=k)
        baseline = round(float(st.last_score), 2)
        for v in (82.51, 89.75, 89.87, 83.90, 91.09):
            r = st.update(v, kind_name="speech")
            self.assertFalse(r["alarm"])
            self.assertTrue(r["pending"])
            self.assertEqual(r["p_ai"], baseline)
        r = st.update(55.76, kind_name="speech")
        self.assertFalse(r["alarm"])
        self.assertLessEqual(r["p_ai"], baseline + 0.01)

    def test_burst_guard_ai_after_speech_still_confirms_on_second_high_window(self):
        # 正常从聊天/说话切到 AI 歌唱：此前没有持续歌声，仍在第二高分窗立即确认。
        # 回归：极速版真实链路里 AI 段第一高分窗曾被声型分类器标成 singing（72.39），
        # 不能因为批次内部出现 singing 就把正常 AI 段锁死。
        st = LiveScoreStabilizer(burst_guard=True)
        for v in (0.6, 0.4, 0.5, 22.0, 27.0):
            st.update(v, kind_name="speech")
        r = st.update(72.39, kind_name="singing")
        self.assertTrue(r["pending"])
        self.assertLess(r["p_ai"], 70.0)
        r = st.update(88.66, kind_name="speech")
        self.assertGreater(r["p_ai"], 70.0)
        self.assertTrue(r["alarm"])
        self.assertFalse(r["pending"])
        r = st.update(95.96, kind_name="singing")
        self.assertGreater(r["p_ai"], 70.0)
        self.assertTrue(r["alarm"])

    def test_burst_guard_ai_at_fresh_start_bypasses_singing_lock(self):
        # 刚开始采集就处于 AI 歌唱（前 2 个有效窗）：即使分类器标成 singing，也按普通上下文第二高分窗确认。
        st = LiveScoreStabilizer(burst_guard=True)
        r = st.update(86.0, kind_name="singing")
        self.assertTrue(r["pending"])
        self.assertFalse(r["alarm"])
        r = st.update(91.0, kind_name="singing")
        self.assertGreaterEqual(r["p_ai"], 70.0)
        self.assertTrue(r["alarm"])

    def test_separate_vocals_live_cpu_rejected(self):
        with self.assertRaises(RuntimeError):
            singing.separate_vocals_live(np.zeros(64600, dtype=np.float32), 64600, device="cpu")


if __name__ == "__main__":
    unittest.main()
