"""真假切换分段审阅（core.segment_review）纯逻辑单元测试。"""
from __future__ import annotations

import unittest

from core.segment_review import (
    MIN_SEG_S,
    build_segment_review,
)


def _result(ps: list[float] | None = None, duration: float = 60.0, is_video: bool = False,
            window_p=None, job_id: str = "abcdef123456"):
    """构造与 merge_windows 同形的时间轴：默认每 1 s 一个 4.04 s 窗。

    window_p 可传函数 f(t)->p，用于精确控制每个窗口的概率；否则按每 4 秒块的 ps 序列生成。
    """
    starts = []
    t = 0.0
    while t + 4.04 <= duration + 1e-6:
        starts.append(round(t, 2))
        t += 1.0
    tl = []
    for i, s in enumerate(starts):
        if window_p is not None:
            p = float(window_p(s))
        elif ps:
            # ps 按窗口起点所在秒取值（末值向后沿用），更接近真实逐秒控制
            p = float(ps[min(len(ps) - 1, int(s))])
        else:
            p = 10.0
        tl.append({
            "index": i, "start": s, "end": round(min(duration, s + 4.04), 2),
            "p_ai": p, "fused_logit": 0.0, "models": {}, "flag": "mixed",
        })
    return {
        "job_id": job_id,
        "audio": {"duration": duration, "info": {"is_video": is_video, "duration": duration}},
        "timeline": tl,
    }


class SegmentReviewCoreTests(unittest.TestCase):
    def test_long_ai_then_live_is_detected_as_one_switch(self):
        r = _result(window_p=lambda s: 86.0 if s < 20.0 else 12.0, duration=60.0)
        sr = build_segment_review(r, job_id="abcdef123456")
        self.assertTrue(sr["available"])
        self.assertTrue(sr["mixed"], sr.get("summary"))
        self.assertEqual(sr["switch_count"], 1)
        self.assertEqual([v["key"] for v in sr["versions"]], ["live", "ai"])
        self.assertGreaterEqual(sr["versions"][0]["total_s"], 8.0)
        self.assertGreaterEqual(sr["versions"][1]["total_s"], 8.0)
        self.assertEqual([s["kind"] for s in sr["segments"]], ["ai", "live"])
        # 真唱版低均值、假唱版高均值
        self.assertLess(sr["versions"][0]["estimate_p_ai_pct"], 40)
        self.assertGreater(sr["versions"][1]["estimate_p_ai_pct"], 60)
        self.assertEqual(sr["status"], "idle")
        self.assertTrue(sr["not_scoring"])

    def test_alternating_three_switches_keeps_all_segments(self):
        # 每 16 秒切换一次：live-ai-live-ai-live-ai → 5 次切换
        pattern = [12.0, 86.0, 12.0, 86.0, 12.0, 86.0]
        r = _result(duration=96.0, window_p=lambda s: pattern[min(5, int(s // 16.0))])
        sr = build_segment_review(r)
        self.assertTrue(sr["mixed"], sr.get("summary"))
        self.assertEqual(sr["switch_count"], 5)
        self.assertEqual(len(sr["versions"][0]["segments"]), 3)
        self.assertEqual(len(sr["versions"][1]["segments"]), 3)
        # 切换事件按时间顺序且方向交替
        dirs = [(e["from"], e["to"]) for e in sr["switch_events"]]
        self.assertEqual(dirs, [("live", "ai"), ("ai", "live"), ("live", "ai"), ("ai", "live"), ("live", "ai")])
        times = [e["time"] for e in sr["switch_events"]]
        self.assertEqual(times, sorted(times))
        for s in sr["segments"]:
            self.assertGreaterEqual(s["duration"], MIN_SEG_S - 1e-6)

    def test_uniform_live_is_not_split(self):
        sr = build_segment_review(_result(ps=[10.0], duration=45.0))
        self.assertTrue(sr["available"])
        self.assertFalse(sr["mixed"])
        self.assertEqual(sr["versions"], [])
        self.assertEqual(sr["switch_count"], 0)
        self.assertFalse(any(s["kind"] == "ai" for s in sr["segments"]))

    def test_uniform_ai_is_not_split(self):
        sr = build_segment_review(_result(ps=[88.0], duration=45.0))
        self.assertFalse(sr["mixed"])
        self.assertEqual(sr["versions"], [])
        self.assertEqual(len(sr["runs"]), 1)
        self.assertEqual(sr["runs"][0]["kind"], "ai")

    def test_too_short_spike_is_not_treated_as_fake_segment(self):
        # 仅有 3 秒高疑，低于最小分段时长 6 秒
        r = _result(duration=50.0, window_p=lambda s: 88.0 if 20.0 <= s <= 23.0 else 10.0)
        sr = build_segment_review(r)
        self.assertFalse(sr["mixed"])
        self.assertFalse(any(s["kind"] == "ai" for s in sr["segments"]))
        self.assertEqual(sr["versions"], [])

    def test_mid_range_fluctuation_does_not_split(self):
        r = _result(duration=50.0, window_p=lambda s: 48.0 if s < 20 else 52.0)
        sr = build_segment_review(r)
        self.assertFalse(sr["mixed"])
        self.assertEqual(sr["versions"], [])

    def test_low_contrast_segments_not_mixed(self):
        # 55 与 45 之间跳变，差值只有 10 个百分点
        r = _result(duration=50.0, window_p=lambda s: 55.0 if s < 22 else 45.0)
        sr = build_segment_review(r)
        self.assertFalse(sr["mixed"])
        self.assertEqual(sr["versions"], [])

    def test_too_short_total_material_returns_unavailable(self):
        r = _result(ps=[12.0, 86.0], duration=9.0)
        sr = build_segment_review(r)
        self.assertFalse(sr["available"])
        self.assertFalse(sr["mixed"])
        self.assertEqual(sr["versions"], [])

    def _mixed_short(self, is_video: bool = False):
        return _result(duration=60.0, is_video=is_video,
                       window_p=lambda s: 86.0 if (s < 20.0 or s >= 40.0) else 12.0)

    def test_preview_clip_is_inside_segment_and_bounded(self):
        r = self._mixed_short(is_video=True)
        sr = build_segment_review(r, job_id="abcdef123456", is_video=True)
        self.assertTrue(sr["mixed"])
        seg_by_id = {s["id"]: s for s in sr["segments"]}
        self.assertTrue(sr["segments"])
        for seg in sr["segments"]:
            c = seg.get("preview_clip")
            self.assertIsNotNone(c, seg)
            self.assertGreaterEqual(c["start"], seg["start"] - 0.11)
            self.assertLessEqual(c["end"], seg["end"] + 0.11)
            self.assertLessEqual(c["end"] - c["start"], 10.0 + 1e-6)
            self.assertIn("/api/jobs/abcdef123456/evidence-clip?kind=video", c["video_url"])
            self.assertIn("/api/jobs/abcdef123456/evidence-clip?kind=audio", c["audio_url"])
            self.assertIn("poster", c["poster_url"])
        # 每个候选段都有独立的 id 与预览
        for v in sr["versions"]:
            for s in v["segments"]:
                self.assertIn(s["segment_id"], seg_by_id)

    def test_audio_only_has_no_video_url(self):
        r = self._mixed_short(is_video=False)
        sr = build_segment_review(r, job_id="abcdef123456")
        for seg in sr["segments"]:
            c = seg.get("preview_clip")
            self.assertIsNone(c["video_url"])
            self.assertIsNone(c["poster_url"])
            self.assertIn("kind=audio", c["audio_url"])

    def test_boundary_events_carry_uncertainty(self):
        r = self._mixed_short()
        sr = build_segment_review(r)
        self.assertTrue(sr["switch_events"])
        for e in sr["switch_events"]:
            self.assertIn(e["from"], ("ai", "live"))
            self.assertIn(e["to"], ("ai", "live"))
            self.assertNotEqual(e["from"], e["to"])
            self.assertGreaterEqual(e["time"], 0.0)
            self.assertEqual(e["uncertainty_s"], 2.0)
            self.assertIn("→", e["label"])

    def test_caveats_keep_clear_boundary(self):
        sr = build_segment_review(self._mixed_short())
        joined = "\n".join(sr["caveats"])
        self.assertIn("不等于已经证实真人真唱", joined)
        self.assertIn("清唱", joined)
        self.assertIn("不修改整片 P(AI)", joined)
        self.assertIn("不能完全等同连续现场原声", joined)


if __name__ == "__main__":
    unittest.main()