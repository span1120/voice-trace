"""证据切片时间范围与元数据（core.evidence_clips）纯逻辑单元测试。"""
from __future__ import annotations

import unittest

from core.evidence_clips import attach_evidence_clips, fmt_clock, pick_clip_window


class ClipWindowTests(unittest.TestCase):
    def test_short_evidence_range_is_padded_to_at_least_min(self):
        s, e = pick_clip_window([[10.0, 12.0]], 30.0)
        self.assertGreaterEqual(e - s, 5.0 - 1e-6)
        self.assertLessEqual(e - s, 15.0 + 1e-6)
        self.assertLessEqual(s, 10.0 + 1e-6)
        self.assertGreaterEqual(e, 12.0 - 1e-6)
        self.assertEqual(round(s, 1), s)
        self.assertEqual(round(e, 1), e)

    def test_long_range_is_capped_to_max(self):
        s, e = pick_clip_window([[0.0, 30.0]], 40.0)
        self.assertLessEqual(e - s, 15.0 + 1e-6)
        self.assertGreaterEqual(s, 0.0)
        self.assertLessEqual(e, 40.0)

    def test_picks_longest_range_for_primary_clip(self):
        s, e = pick_clip_window([[1.0, 2.0], [20.0, 26.0]], 40.0)
        self.assertLessEqual(s, 20.0 + 1e-6)
        self.assertGreaterEqual(e, 26.0 - 1e-6)

    def test_invalid_or_missing_ranges_fall_back_to_default(self):
        s, e = pick_clip_window(None, 30.0)
        self.assertEqual((s, e), (0.0, 8.0))
        s2, e2 = pick_clip_window([[12.0, 12.0], [-5.0, -1.0]], 30.0)
        self.assertEqual((s2, e2), (0.0, 8.0))

    def test_short_duration_is_clamped(self):
        s, e = pick_clip_window([[1.0, 2.0]], 2.5)
        self.assertGreaterEqual(s, 0.0)
        self.assertLessEqual(e, 2.5 + 1e-6)
        self.assertGreater(e, s)

    def test_near_end_is_backfilled(self):
        s, e = pick_clip_window([[28.5, 29.5]], 30.0)
        self.assertLessEqual(e, 30.0 + 1e-6)
        self.assertGreaterEqual(s, 0.0)
        self.assertGreaterEqual(e - s, 1.0 - 1e-6)

    def test_fmt_clock(self):
        self.assertEqual(fmt_clock(0), "00:00.0")
        self.assertEqual(fmt_clock(12.34), "00:12.3")
        self.assertEqual(fmt_clock(75.0), "01:15.0")
        self.assertEqual(fmt_clock(3661.0), "1:01:01.0")


def _fake_result(is_video: bool, duration: float = 30.0):
    return {
        "audio": {"duration": duration, "info": {"is_video": is_video, "duration": duration}},
        "explanations": {
            "for_ai": [
                {"title": "带区间证据", "time_ranges": [[10.0, 12.0]]},
                {"title": "无区间证据"},
            ],
            "for_real": [{"title": "反证"}],
        },
        "av_sync": {
            "oral_state": {
                "explanations": {
                    "for_ai": [{"title": "口腔状态证据", "time_ranges": [[20.0, 21.5]]}],
                    "for_real": [],
                }
            }
        },
        "timeline": [{"start": 4.04, "end": 8.08, "p_ai": 20.0}, {"start": 16.16, "end": 20.2, "p_ai": 88.0}],
    }


class AttachClipsTests(unittest.TestCase):
    def test_video_result_gets_video_audio_poster_urls(self):
        r = _fake_result(is_video=True)
        attach_evidence_clips(r, "abcdef123456")
        top = r["explanations"]["for_ai"]
        self.assertEqual(len(top), 2)
        for item in top + r["explanations"]["for_real"] + r["av_sync"]["oral_state"]["explanations"]["for_ai"]:
            c = item["clip"]
            self.assertTrue(c["is_video"])
            self.assertEqual(c["kind"], "video")
            self.assertIn("/api/jobs/abcdef123456/evidence-clip?kind=video", c["video_url"])
            self.assertIn("kind=audio", c["audio_url"])
            self.assertIn("kind=poster", c["poster_url"])
            self.assertEqual(c["download_url"], c["video_url"])
            self.assertGreaterEqual(c["end"], c["start"])
            self.assertLessEqual(c["duration"], 15.0 + 1e-6)
        # 明确区间：切片必须覆盖原证据区间
        c0 = top[0]["clip"]
        self.assertLessEqual(c0["start"], 10.0 + 1e-6)
        self.assertGreaterEqual(c0["end"], 12.0 - 1e-6)
        # 无区间证据回退时间轴峰值窗口（16.16–20.2 s）
        c1 = top[1]["clip"]
        self.assertLessEqual(c1["start"], 16.16 + 1e-6)
        self.assertGreaterEqual(c1["end"], 20.2 - 1e-6)
        # 口腔状态证据按自身区间（20.0–21.5 s）
        co = r["av_sync"]["oral_state"]["explanations"]["for_ai"][0]["clip"]
        self.assertLessEqual(co["start"], 20.0 + 1e-6)
        self.assertGreaterEqual(co["end"], 21.5 - 1e-6)
        self.assertEqual(r["evidence_clips"]["count"], 4)
        self.assertTrue(r["evidence_clips"]["is_video"])
        # v1.19 同切片集合：无区间证据与反证共用时间轴峰值回退窗口 → 归入同一集合；其余各自独立
        ec = r["evidence_clips"]
        self.assertEqual(ec["version"], 3)
        self.assertEqual(ec["group_count"], 3)
        self.assertEqual(ec["shared_group_count"], 1)
        self.assertEqual(ec["merged_duplicates"], 1)
        self.assertEqual(ec["unique_count"], 3)
        self.assertEqual(top[0]["clip"]["group_size"], 1)
        self.assertEqual(top[1]["clip"]["group_size"], 2)
        self.assertEqual(r["explanations"]["for_real"][0]["clip"]["group"], top[1]["clip"]["group"])
        self.assertEqual(r["av_sync"]["oral_state"]["explanations"]["for_ai"][0]["clip"]["group_size"], 1)
        for g in ec["groups"]:
            self.assertEqual(g["evidence_count"], len(g["members"]))
            self.assertIn("group", top[0]["clip"])
            self.assertTrue(g["audio_url"])
        # v1.19 悬浮窗旁注：成员带完整 detail、精确 time_ranges、唯一 id；clip 带 member_id
        shared = [g for g in ec["groups"] if g["shared"]][0]
        self.assertEqual(shared["members"][0]["id"], "E2")
        self.assertEqual(r["explanations"]["for_ai"][1]["clip"]["member_id"], "E2")
        self.assertEqual(shared["members"][0]["time_ranges"], [])
        self.assertEqual(shared["members"][1]["time_ranges"], [])
        self.assertIn("detail", shared["members"][0])
        g1 = [g for g in ec["groups"] if not g["shared"] and g["start"] <= 10.0 <= g["end"]][0]
        self.assertEqual(g1["members"][0]["time_ranges"], [[10.0, 12.0]])
        self.assertTrue(g1["members"][0]["has_time_ranges"])
        self.assertIn("note", ec)
        self.assertIn("悬浮窗", ec["note"])

    def test_identical_or_near_windows_are_grouped_and_traceable(self):
        """起止各相差 ≤0.35 s 的证据切片归入同一同切片集合（仅复用切片与聚合悬浮窗旁注）；每条证据仍可独立播放与追溯。"""
        r = {
            "audio": {"duration": 40.0, "info": {"is_video": True, "duration": 40.0}},
            "explanations": {
                "for_ai": [
                    {"title": "证据 A", "time_ranges": [[10.0, 12.0]]},
                    {"title": "证据 B", "time_ranges": [[10.1, 12.1]]},
                    {"title": "证据 C（另一段）", "time_ranges": [[25.0, 28.0]]},
                ],
                "for_real": [],
            },
            "av_sync": {
                "oral_state": {
                    "explanations": {
                        "for_ai": [{"title": "证据 D", "time_ranges": [[10.0, 12.0]]}],
                        "for_real": [],
                    }
                }
            },
        }
        attach_evidence_clips(r, "abcdef123456")
        ec = r["evidence_clips"]
        self.assertEqual(ec["count"], 4)
        self.assertEqual(ec["group_count"], 2)
        self.assertEqual(ec["shared_group_count"], 1)
        self.assertEqual(ec["merged_duplicates"], 2)
        shared = [g for g in ec["groups"] if g["shared"]]
        self.assertEqual(len(shared), 1)
        g = shared[0]
        self.assertEqual(g["id"], "G1")
        self.assertEqual(g["evidence_count"], 3)
        self.assertEqual(g["duplicate_count"], 2)
        self.assertTrue(g["video_url"])
        self.assertEqual(g["download_url"], g["video_url"])
        self.assertEqual(len(g["members"]), 3)
        self.assertIn("口腔状态", g["scopes"])
        self.assertIn("综合解释", g["scopes"])
        # 三条同一窗口的证据都指向 G1，另有独立证据指向 G2
        a, b, c = r["explanations"]["for_ai"]
        d = r["av_sync"]["oral_state"]["explanations"]["for_ai"][0]
        self.assertEqual((a["clip"]["group"], b["clip"]["group"], d["clip"]["group"]), ("G1", "G1", "G1"))
        self.assertEqual(a["clip"]["group_size"], 3)
        self.assertEqual(d["clip"]["group_size"], 3)
        self.assertEqual(c["clip"]["group"], "G2")
        self.assertEqual(c["clip"]["group_size"], 1)
        # 组级窗口只出现一次（用于界面去重播放），且覆盖原证据时间范围
        self.assertLessEqual(g["start"], 10.0 + 1e-6)
        self.assertGreaterEqual(g["end"], 12.1 - 1e-6)

    def test_member_annotations_keep_detail_and_precise_time_ranges(self):
        """v1.19 悬浮窗旁注：同切片成员必须保留完整 detail、清洗后的精确 time_ranges 与唯一 id。"""
        r = {
            "audio": {"duration": 40.0, "info": {"is_video": True, "duration": 40.0}},
            "explanations": {
                "for_ai": [{
                    "title": "口腔张开度失配",
                    "detail": "张口幅度看似充足，但内口腔被拱起的舌体遮挡，无法支撑当前明亮音色与气声量。",
                    "time_ranges": [[10.0, 10.6], {"start": 12.0, "end": 12.4}, [12.0, 12.4], [30.0, 30.0]],
                }],
                "for_real": [{"title": "气口自然", "detail": "存在自然换气", "time_ranges": [[10.1, 10.7]]}],
            },
        }
        attach_evidence_clips(r, "abcdef123456")
        g = [x for x in r["evidence_clips"]["groups"] if x["evidence_count"] == 2][0]
        self.assertEqual([m["id"] for m in g["members"]], ["E1", "E2"])
        m0, m1 = g["members"]
        self.assertEqual(m0["scope"], "综合解释")
        self.assertEqual(m0["side"], "for_ai")
        self.assertEqual(m0["side_label"], "支持疑似 AI")
        self.assertIn("拱起的舌体", m0["detail"])
        self.assertEqual(m0["time_ranges"], [[10.0, 10.6], [12.0, 12.4]])
        self.assertTrue(m0["has_time_ranges"])
        self.assertEqual(m0["anchor"], "evidence")
        self.assertEqual(m1["detail"], "存在自然换气")
        self.assertEqual(m1["time_ranges"], [[10.1, 10.7]])
        self.assertEqual(r["explanations"]["for_ai"][0]["clip"]["member_id"], "E1")
        self.assertEqual(r["explanations"]["for_real"][0]["clip"]["member_id"], "E2")

    def test_audio_only_result_has_no_video_urls(self):
        r = _fake_result(is_video=False)
        attach_evidence_clips(r, "abcdef123456")
        c = r["explanations"]["for_ai"][0]["clip"]
        self.assertFalse(c["is_video"])
        self.assertEqual(c["kind"], "audio")
        self.assertIsNone(c["video_url"])
        self.assertIsNone(c["poster_url"])
        self.assertIn("kind=audio", c["audio_url"])
        self.assertEqual(c["download_url"], c["audio_url"])
        self.assertFalse(r["evidence_clips"]["is_video"])


if __name__ == "__main__":
    unittest.main()