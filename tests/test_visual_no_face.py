"""未检测到可见人脸的视频跳过画面检测（unittest）。"""
from __future__ import annotations

import unittest
from unittest import mock

from PIL import Image

from core import vision


class _FakeManager:
    def __init__(self) -> None:
        self.warmup_called = False

    def status(self):
        return {"available": False, "loaded": [], "errors": {}}

    def warmup(self):
        self.warmup_called = True


class VisualNoFaceTests(unittest.TestCase):
    def test_analyze_video_visual_skips_when_no_face(self):
        frames = [Image.new("RGB", (64, 64), (20, 30, 40)) for _ in range(3)]
        times = [0.0, 1.0, 2.0]
        mgr = _FakeManager()
        with mock.patch.object(vision, "extract_sampled_frames", lambda *a, **k: (frames, times, 1.0)), \
             mock.patch.object(vision, "_probe_face_presence",
                               lambda *_a, **_k: {"available": True, "face_found": False,
                                                  "frames_with_face": 0, "probed": 3,
                                                  "method": "mediapipe"}):
            out = vision.analyze_video_visual(
                "dummy.mp4", "work", "job1",
                {"is_video": True, "has_video": True, "duration": 3.0}, manager=mgr)
        self.assertFalse(out["available"])
        self.assertEqual(out["verdict"], "no_face")
        self.assertEqual(out["skip_reason"], "no_face")
        self.assertIsNone(out["p_ai"])
        self.assertEqual(out["face_probe"]["frames_with_face"], 0)
        self.assertFalse(mgr.warmup_called)  # 无人脸时不应加载视觉模型

    def test_analyze_video_visual_face_found_still_runs_scoring(self):
        frames = [Image.new("RGB", (64, 64), (20, 30, 40)) for _ in range(2)]
        times = [0.0, 1.0]
        with mock.patch.object(vision, "extract_sampled_frames", lambda *a, **k: (frames, times, 1.0)), \
             mock.patch.object(vision, "_probe_face_presence",
                               lambda *_a, **_k: {"available": True, "face_found": True,
                                                  "frames_with_face": 2, "probed": 2,
                                                  "method": "mediapipe"}):
            mgr = _LoadedManager()
            out = vision.analyze_video_visual(
                "dummy.mp4", "work", "job2",
                {"is_video": True, "has_video": True, "duration": 2.0}, manager=mgr)
        self.assertTrue(out["available"])
        self.assertNotEqual(out["verdict"], "no_face")
        self.assertIsNotNone(out["p_ai"])
        self.assertGreater(out["p_ai"], 50)


class _LoadedManager(_FakeManager):
    def status(self):
        return {"available": True, "loaded": ["smaug"], "errors": {}}

    def score_frames(self, frames, use_faces=True):
        n = len(frames)
        return {
            "smaug": {"available": True, "p": [0.9] * n},
            "community_forensics": {"available": True, "p": [0.8] * n},
            "faces": {"available": True, "boxes": [[25, 25, 15, 15]] * n,
                      "box_norm": [[0.4, 0.4, 0.2, 0.2]] * n, "face_ai": [0.7] * n, "count": n},
        }


if __name__ == "__main__":
    unittest.main()
