import unittest

from core.scoring import build_explanations
from core.tactical_flaw import (
    TACTICAL_FLAW_BOUNDARY,
    annotate_tactical_flaw_result,
    is_tactical_flaw_prone,
    split_tactical_observations,
)


class TacticalFlawBoundaryTests(unittest.TestCase):
    def test_boundary_wording(self):
        note = TACTICAL_FLAW_BOUNDARY["note"]
        self.assertIn("故意漏出破音", note)
        self.assertIn("不能作为真人或真唱的证据", note)
        self.assertIn("不计分", TACTICAL_FLAW_BOUNDARY["rule"])

    def test_detects_local_imperfection_cues(self):
        self.assertTrue(is_tactical_flaw_prone("高音处轻微破音", "声带短暂失控后恢复"))
        self.assertTrue(is_tactical_flaw_prone("尾音自然抖动", "情绪处出现轻微不稳"))
        self.assertTrue(is_tactical_flaw_prone("一次小瑕疵", "走音半音后笑场"))
        self.assertTrue(is_tactical_flaw_prone("故意走音", "像提前写好的小失误"))

    def test_ignores_statistical_and_negated_items(self):
        self.assertFalse(is_tactical_flaw_prone("AASIST4 倾向真实（AI 概率 21.3%）", "统计模型低于判决线"))
        self.assertFalse(is_tactical_flaw_prone("破音不能作为真人证据", "AI 也可故意演出来"))
        self.assertFalse(is_tactical_flaw_prone("双视角意见冲突", "原始混音保守折中"))
        self.assertFalse(is_tactical_flaw_prone("", ""))

    def test_annotate_only_marks_for_real_and_lowers_strength(self):
        res = {
            "content": {"content_type": "song"},
            "explanations": {
                "for_ai": [{"title": "破音处拼接感", "detail": "仍应作为 AI 疑点", "strength": 0.8}],
                "for_real": [
                    {"title": "高音处轻微破音", "detail": "像真人失误", "strength": 0.9},
                    {"title": "AASIST4 倾向真实", "detail": "AI 概率 18%", "strength": 0.6},
                ],
            },
            "prosody": {"explanations": {"for_real": [
                {"title": "尾音自然抖动", "detail": "轻微不稳", "strength": 0.55},
            ]}},
        }
        info = annotate_tactical_flaw_result(res)
        self.assertTrue(info["applies"])
        self.assertEqual(info["prone_count"], 2)
        self.assertEqual(info["scoring_impact"], "none")
        ai, core, prone = res["explanations"]["for_ai"][0], res["explanations"]["for_real"][0], res["explanations"]["for_real"][1]
        self.assertNotIn("tactical_prone", ai)
        self.assertFalse(core.get("tactical_prone"))
        self.assertTrue(prone["tactical_prone"])
        self.assertIn("不能作为真唱", prone["tactical_note"])
        self.assertLessEqual(prone["strength"], 0.08)
        self.assertTrue(res["prosody"]["explanations"]["for_real"][0]["tactical_prone"])
        # 排序：统计型真唱侧线索在前，战术易模仿观察在后
        self.assertFalse(res["explanations"]["for_real"][0].get("tactical_prone"))

    def test_music_result_not_applicable(self):
        info = annotate_tactical_flaw_result({"content": {"content_type": "music"}, "explanations": {}})
        self.assertFalse(info["applies"])

    def test_summary_does_not_call_tactical_item_real_evidence(self):
        result = {"timeline": [], "music_gen": {}, "score": {"p_ai_raw": 0.55}, "verdict": {"key": "inconclusive"}}
        model_results = [{
            "key": "aasist4", "name": "AASIST4", "available": True,
            "p_fake_pct": 36.0, "n_windows": 4, "windows_above_half": 1,
            "seconds": 0.2, "score_mean": -1.0, "threshold": -0.8,
            "p_fake": 0.36, "card": {"role_label": "语音伪造主模型"},
        }]
        fusion = {
            "p_ai": 0.55, "weights": {"aasist4": 1.0},
            "low_p": 45.0, "peak_p": 65.0, "peak_time": 2.0, "low_time": 0.0,
            "window_std": 5.0, "partial": False, "partial_segments": [],
            "spread": 0.1,
        }
        result["prosody"] = {"applicable": True, "available": True, "explanations": {"for_real": [
            {"title": "尾音自然抖动，像真唱", "detail": "情绪处轻微不稳", "strength": 0.9},
        ]}}
        ex = build_explanations(
            result, model_results, [], fusion,
            {"issues": []}, {"content_type": "song", "used_vocals": False},
            {"score": 60, "label": "中"}, dual_view=None,
        )
        self.assertIn("另有 1 条局部破音/小瑕疵/自然表象观察", ex["summary"])
        self.assertNotIn("尾音自然抖动，像真唱", ex["summary"])
        self.assertTrue(any("战术性破绽不是真唱证据" in x for x in ex["limitations"]))
        tactical = [x for x in ex["for_real"] if x.get("tactical_prone")]
        core, prone = split_tactical_observations(ex["for_real"])
        self.assertEqual(len(tactical), len(prone))
        self.assertEqual(len(prone), 1)
        self.assertTrue(any("AASIST4" in x["title"] for x in core))


if __name__ == "__main__":
    unittest.main()
