"""极速轻量版 · 上传歌曲按需复核（Demucs + SOFIA + 双视角）单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import lite_app
from core import lite_review
from core.config import SR, WIN_SAMPLES


def _baseline_result(n: int, aas: float = 85.0, spec: float = 1.0) -> dict:
    return {
        "aasist4": [aas] * n,
        "spectra": [spec] * n,
        "fused": [45.0] * n,
        "model_levels": {"aasist4": aas, "spectra": spec},
        "errors": {},
    }


class LiteReviewUnitTests(unittest.TestCase):
    def test_outputs_from_pcts_keeps_low_probability_small(self):
        out = lite_review.outputs_from_pcts([1.0], [0.78], None)
        self.assertAlmostEqual(out["aasist4"]["p_fake"], 0.01, places=3)
        self.assertLess(out["spectra"]["p_fake"], 0.02)
        self.assertAlmostEqual(out["spectra"]["window_p"][0], 0.0078, places=4)

    def test_fuse_outputs_weights_and_levels(self):
        out = lite_review.outputs_from_pcts([98.0, 96.0], [70.0, 60.0], [0.48, 0.40], sofia_logodds=True)
        fused = lite_review.fuse_outputs(out, {"aasist4": 0.52, "spectra": 0.33, "sofia": 0.15})
        self.assertIsNotNone(fused)
        self.assertEqual(fused["n_windows"], 2)
        self.assertEqual(set(fused["levels"]), {"aasist4", "spectra", "sofia"})
        self.assertAlmostEqual(sum(fused["weights"].values()), 1.0, places=2)
        self.assertGreater(fused["fused_pct"], 70.0)
        rows = lite_review.build_rows(out, [0, 16000], {"aasist4": 0.52, "spectra": 0.33, "sofia": 0.15}, sr=SR, win_samples=WIN_SAMPLES)
        self.assertEqual(len(rows), 2)
        self.assertIsNotNone(rows[0]["sofia_pct"])
        self.assertAlmostEqual(rows[0]["sofia_pct"], 48.0, places=1)

    def test_review_upload_single_view_consensus(self):
        sr = 16000
        audio = np.zeros(sr * 12, dtype=np.float32)
        starts = lite_app._lite_starts(audio)
        n = len(starts)
        baseline = _baseline_result(n, 85.0, 1.0)

        def fake_sep(src, workdir, progress, pct0, pct1, device="cpu", max_duration=None):
            return {"available": True, "vocals16k": np.zeros(sr * 12, dtype=np.float32), "accompaniment_ratio": 0.42}

        def fake_score(windows):
            m = len(windows)
            return {"aasist4": [98.0] * m, "spectra": [80.0] * m, "fused": [94.0] * m,
                    "model_levels": {"aasist4": 98.0, "spectra": 80.0}, "errors": {}}

        with tempfile.TemporaryDirectory() as td:
            res = lite_review.review_upload(
                manager=None, source_path="dummy.mp4", audio16k=audio, starts=starts,
                baseline_model_res=baseline, workdir=td, device="cpu", enable_sofia=False,
                score_models_fn=fake_score, separate_fn=fake_sep,
            )
        self.assertTrue(res["ran"])
        rv = res["review"]
        self.assertEqual(rv["mode"], "single-view-consensus")
        self.assertTrue(rv["single_view_consensus"])
        self.assertGreater(res["fused_pct"], 75.0)
        self.assertIn("mix", rv["views"])
        self.assertIn("vocals", rv["views"])
        self.assertAlmostEqual(rv["accompaniment"]["accompaniment_ratio_pct"], 42.0, places=1)

    def test_plan_triggers_on_disagreement_and_respects_music(self):
        audio = np.zeros(SR * 10, dtype=np.float32)
        model_res = _baseline_result(3, 85.0, 20.0)
        hk = {"active": True, "kind": "speech", "label": "说话", "confidence": 77.0, "score": 12.0}
        with mock.patch.object(lite_review, "classify_content", return_value={"content_type": "speech", "source": "audioset"}), \
             mock.patch.object(lite_app, "classify_singing_speech", return_value=hk):
            plan = lite_app._plan_vocal_review(audio, model_res)
        self.assertTrue(plan["triggered"])
        self.assertEqual(plan["reason"], "model_disagreement")
        self.assertTrue(any(r["key"] == "model_disagreement" for r in plan["reasons"]))

        # AST 明确判为纯音乐时，不因双模型分歧而走人声歌曲复核
        model_res2 = _baseline_result(3, 85.0, 1.0)
        with mock.patch.object(lite_review, "classify_content", return_value={"content_type": "music", "source": "audioset"}), \
             mock.patch.object(lite_app, "classify_singing_speech", return_value=hk):
            plan2 = lite_app._plan_vocal_review(audio, model_res2)
        self.assertFalse(plan2["triggered"])
        self.assertEqual(plan2["reason"], "not_needed")

        # 普通说话且双模型一致：不触发
        model_res3 = _baseline_result(3, 25.0, 28.0)
        with mock.patch.object(lite_review, "classify_content", return_value={"content_type": "speech", "source": "audioset"}), \
             mock.patch.object(lite_app, "classify_singing_speech", return_value=hk):
            plan3 = lite_app._plan_vocal_review(audio, model_res3)
        self.assertFalse(plan3["triggered"])

    def test_analysis_result_applies_review_and_report(self):
        sr = 16000
        t = np.arange(sr * 10, dtype=np.float32) / sr
        audio = 0.2 * np.sin(2 * np.pi * 220 * t)
        n = len(lite_app._lite_starts(audio))
        fake_base = _baseline_result(n, 85.0, 1.0)
        fake_base["fused"] = [45.0] * n
        outputs = lite_review.outputs_from_pcts([98.0] * n, [75.0] * n, [0.47] * n, sofia_logodds=True)
        views = {
            "mix": {"label": "原始混音", "fused_p_ai_pct": 33.4, "models": {
                "aasist4": {"p_fake_pct": 85.0}, "spectra": {"p_fake_pct": 0.8}, "sofia": {"p_fake_pct": 50.0}}},
            "vocals": {"label": "分离人声轨", "fused_p_ai_pct": 92.0, "models": {
                "aasist4": {"p_fake_pct": 98.4}, "spectra": {"p_fake_pct": 71.7}, "sofia": {"p_fake_pct": 47.9}}},
        }
        fake_review = {
            "ran": True, "attempted": True, "stage": "done", "error": "", "mode": "single-view-consensus",
            "mode_label": "人声双骨干一致 · 单视角判定", "chosen_view": "vocals", "chosen_label": "分离人声轨（单视角一致）",
            "gate_passed": False, "gate_threshold_pct": 55.0, "weights": {"aasist4": 0.52, "spectra": 0.33, "sofia": 0.15},
            "views": views, "note": "分离人声轨上双骨干一致", "sofia_used": True,
            "accompaniment": {"available": True, "label": "检测到伴奏能量", "accompaniment_ratio_pct": 64.4, "note": "伴奏约占 64.4%"},
        }
        plan = {"attempted": False, "ran": False, "triggered": True, "stage": "pending", "error": "",
                "reason": "content_song", "reason_label": "AST-AudioSet 内容识别判定为歌曲 / 演唱",
                "reasons": [{"key": "content_song", "label": "AST-AudioSet 内容识别判定为歌曲 / 演唱"}],
                "disagreement_pct": 84.0, "mix_levels": {"aasist4": 85.0, "spectra": 1.0}}
        rv_ret = {"ran": True, "review": fake_review, "outputs": outputs, "fused_pct": 91.5,
                  "levels": {"aasist4": 98.0, "spectra": 75.0, "sofia": 47.0},
                  "weights": {"aasist4": 0.52, "spectra": 0.33, "sofia": 0.15}}
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "song.mp4"
            src.write_bytes(b"x")
            with mock.patch.object(lite_app, "_score_window_models", return_value=fake_base), \
                 mock.patch.object(lite_app, "_plan_vocal_review", return_value=plan), \
                 mock.patch.object(lite_review, "review_assets", return_value={"demucs": {"available": True, "missing": []}, "sofia": True, "audioset": True}), \
                 mock.patch.object(lite_review, "review_upload", return_value=rv_ret) as m_rev:
                res = lite_app._analysis_result("jobrv", "song.mp4", audio, False, 2.5, source_path=src)
        self.assertEqual(m_rev.call_count, 1)
        self.assertEqual(res["ai_probability_pct"], 91.5)
        self.assertTrue(res["review"]["ran"])
        self.assertTrue(res["engine"]["review_used"])
        self.assertEqual(res["engine"]["review_mode"], "single-view-consensus")
        self.assertEqual(res["engine"]["fused_weights"], {"aasist4": 0.52, "spectra": 0.33, "sofia": 0.15})
        self.assertIn("sofia", res["models"])
        self.assertIsNotNone(res["windows"][0]["sofia_pct"])
        self.assertTrue(any("单视角一致，需人工复核" in f for f in res["flags"]))
        self.assertIn("追加 Demucs", res["disclaimer"])
        page = lite_app._render_lite_report_html(res)
        self.assertIn("歌曲复核", page)
        self.assertIn("分离人声轨", page)
        self.assertIn("SOFIA", page)
        self.assertIn("已启用", page)
        self.assertIn("91.5%", page)

    def test_analysis_result_falls_back_when_demucs_missing(self):
        sr = 16000
        t = np.arange(sr * 10, dtype=np.float32) / sr
        audio = 0.2 * np.sin(2 * np.pi * 220 * t)
        n = len(lite_app._lite_starts(audio))
        fake_base = _baseline_result(n, 85.0, 1.0)
        fake_base["fused"] = [45.0] * n
        plan = {"attempted": False, "ran": False, "triggered": True, "stage": "pending", "error": "",
                "reason": "model_disagreement", "reason_label": "双旗舰在原始混音上分歧较大",
                "reasons": [{"key": "model_disagreement", "label": "分歧较大"}]}
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "song.mp4"
            src.write_bytes(b"x")
            with mock.patch.object(lite_app, "_score_window_models", return_value=fake_base), \
                 mock.patch.object(lite_app, "_plan_vocal_review", return_value=plan), \
                 mock.patch.object(lite_review, "review_assets", return_value={"demucs": {"available": False, "missing": ["Python 模块 demucs"]}, "sofia": False, "audioset": False}), \
                 mock.patch.object(lite_review, "review_upload") as m_rev:
                res = lite_app._analysis_result("jobfb", "song.mp4", audio, False, 1.0, source_path=src)
        self.assertEqual(m_rev.call_count, 0)
        self.assertFalse(res["review"]["ran"])
        self.assertEqual(res["review"]["stage"], "unavailable")
        self.assertIn("Python 模块 demucs", res["review"]["error"])
        self.assertEqual(res["ai_probability_pct"], 45.0)
        self.assertTrue(any("缺少歌曲复核组件" in f for f in res["flags"]))
        page = lite_app._render_lite_report_html(res)
        self.assertIn("未完成", page)
        self.assertIn("原始混音", page)

    def test_analysis_result_without_source_keeps_baseline(self):
        sr = 16000
        audio = np.zeros(sr * 10, dtype=np.float32)
        n = len(lite_app._lite_starts(audio))
        fake_base = _baseline_result(n, 90.0, 80.0)
        fake_base["fused"] = [88.0] * n
        plan = {"attempted": False, "ran": False, "triggered": True, "stage": "pending", "error": "",
                "reason": "content_song", "reason_label": "AST-AudioSet 内容识别判定为歌曲 / 演唱",
                "reasons": [{"key": "content_song", "label": "歌曲"}]}
        with mock.patch.object(lite_app, "_score_window_models", return_value=fake_base), \
             mock.patch.object(lite_app, "_plan_vocal_review", return_value=plan), \
             mock.patch.object(lite_review, "review_upload") as m_rev:
            res = lite_app._analysis_result("jobnosrc", "demo.wav", audio, False, 1.0)
        self.assertEqual(m_rev.call_count, 0)
        self.assertFalse(res["review"]["ran"])
        self.assertEqual(res["review"]["stage"], "no_source")
        self.assertEqual(res["ai_probability_pct"], 88.0)


if __name__ == "__main__":
    unittest.main()
