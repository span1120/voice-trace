"""v1.14 美颜/磨皮滤镜干扰评估与「人脸区域复核」门控（纯 numpy，CI 不依赖 OpenCV/PIL/Torch）。"""
import unittest

from core.beauty import (
    BEAUTY_MIN_VALID_FRAMES,
    assess_beauty_features,
    beauty_frame_score,
    beauty_label,
    resolve_face_clue,
)


def _feat(grad_ratio, flat_frac, **extra):
    base = {
        "grad_ratio": grad_ratio,
        "flat_frac": flat_frac,
        "skin_grad_med": 4.2,
        "face_edge_p95": 38.0,
        "skin_lum_mean": 142.0,
        "skin_px_ratio": 0.31,
        "face_width_px": 180.0,
    }
    base.update(extra)
    return base


class BeautyFilterTests(unittest.TestCase):
    def test_frame_score_bounds(self):
        # 极平滑：grad_ratio 0.10, flat_frac 0.25 → smooth=1, flat=1 → 100
        self.assertAlmostEqual(beauty_frame_score(0.10, 0.25), 100.0, places=3)
        # 极粗糙：grad_ratio 0.22, flat_frac 0.08 → 0
        self.assertAlmostEqual(beauty_frame_score(0.22, 0.08), 0.0, places=3)
        # 不因超出阈值范围而超出 0–100
        self.assertGreaterEqual(beauty_frame_score(0.99, 0.99), 0.0)
        self.assertLessEqual(beauty_frame_score(0.0, 0.0), 100.0)
        # 单调性
        self.assertGreater(beauty_frame_score(0.12, 0.20), beauty_frame_score(0.18, 0.20))
        self.assertGreater(beauty_frame_score(0.18, 0.24), beauty_frame_score(0.18, 0.10))

    def test_label_thresholds(self):
        self.assertEqual(beauty_label(60.0, True), "美颜/磨皮滤镜疑似")
        self.assertEqual(beauty_label(59.9, True), "可能有轻度美颜/平滑")
        self.assertEqual(beauty_label(35.0, True), "可能有轻度美颜/平滑")
        self.assertEqual(beauty_label(34.9, True), "未见明显美颜/磨皮特征")
        self.assertIn("不可用", beauty_label(None, False))

    def test_insufficient_valid_frames_unavailable(self):
        feats = [_feat(0.10, 0.25)] * (BEAUTY_MIN_VALID_FRAMES - 1) + [None, {}]
        out = assess_beauty_features(feats)
        self.assertFalse(out["available"])
        self.assertIsNone(out["score"])
        self.assertFalse(out["suspected"])
        self.assertEqual(out["valid_frames"], BEAUTY_MIN_VALID_FRAMES - 1)
        self.assertEqual(out["total_frames"], len(feats))
        self.assertIn("不足", out["reason"])
        self.assertEqual(out["per_frame_score"].count(None), 2)

    def test_suspected_median_aggregation(self):
        feats = [_feat(0.10, 0.24), _feat(0.11, 0.22), _feat(0.12, 0.20), _feat(0.22, 0.08)]
        out = assess_beauty_features(feats)
        self.assertTrue(out["available"])
        self.assertTrue(out["suspected"])
        self.assertEqual(out["level"], "suspected")
        self.assertGreaterEqual(out["score"], 60.0)
        self.assertEqual(out["valid_frames"], 4)
        self.assertEqual(out["total_frames"], 4)
        self.assertGreater(out["metrics"]["grad_ratio"], 0.10)
        self.assertLess(out["metrics"]["grad_ratio"], 0.13)
        self.assertEqual(len(out["per_frame_score"]), 4)

    def test_not_obvious_and_possible(self):
        low = assess_beauty_features([_feat(0.30, 0.02)] * 4)
        self.assertTrue(low["available"])
        self.assertFalse(low["suspected"])
        self.assertEqual(low["level"], "not_obvious")
        self.assertLess(low["score"], 35.0)
        mid = assess_beauty_features([_feat(0.17, 0.16)] * 4)
        self.assertTrue(mid["available"])
        self.assertFalse(mid["suspected"])
        self.assertEqual(mid["level"], "possible")
        self.assertGreaterEqual(mid["score"], 35.0)
        self.assertLess(mid["score"], 60.0)

    def test_resolve_face_clue_gating(self):
        # 全画面真实 + 人脸复核高 + 美颜疑似 → 保留真实判决，不标 face_ai_clue，标记受干扰
        r = resolve_face_clue(2.5, 95.0, True)
        self.assertEqual(r["verdict"], "real")
        self.assertFalse(r["face_ai_clue"])
        self.assertTrue(r["face_review_confounded"])
        self.assertTrue(r["face_high"])
        # 全画面真实 + 人脸复核高 + 未见明显美颜 → 保留人脸局部线索
        r2 = resolve_face_clue(2.5, 95.0, False)
        self.assertEqual(r2["verdict"], "face_ai_clue")
        self.assertTrue(r2["face_ai_clue"])
        self.assertFalse(r2["face_review_confounded"])
        self.assertIn("复核偏高", r2["label"])
        # 全画面混杂 + 人脸高 → 人脸线索标签
        r3 = resolve_face_clue(40.0, 80.0, False)
        self.assertEqual(r3["verdict"], "face_ai_clue")
        self.assertTrue(r3["face_ai_clue"])
        # 全画面已判 AI：美颜疑似时只标记 confounded，不改写全画面判决
        r4 = resolve_face_clue(90.0, 96.0, True)
        self.assertEqual(r4["verdict"], "likely_ai")
        self.assertFalse(r4["face_ai_clue"])
        self.assertTrue(r4["face_review_confounded"])
        # 全画面 AI 且无人脸高分 → 不混淆
        r5 = resolve_face_clue(70.0, 20.0, True)
        self.assertEqual(r5["verdict"], "possible_ai")
        self.assertFalse(r5["face_review_confounded"])
        # 无人脸分出（None）
        r6 = resolve_face_clue(10.0, None, True)
        self.assertEqual(r6["verdict"], "real")
        self.assertFalse(r6["face_high"])
        self.assertFalse(r6["face_review_confounded"])


if __name__ == "__main__":
    unittest.main()