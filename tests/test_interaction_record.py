import unittest

from core.interaction_record import (
    INTERACTION_SCHEMA,
    InteractionRecordError,
    interaction_summary_text,
    normalize_interaction_record,
    render_interaction_markdown,
)


def _payload(items=None, **kw):
    base = {
        "schema": INTERACTION_SCHEMA,
        "note": " 02:14 改词后字幕变、声音没变  ",
        "items": items if items is not None else [
            {"id": "t01", "tid": "T01", "name": "保存原文件", "layer_id": "l0", "layer_num": "0", "layer_tag": "先保存", "state": "done"},
            {"id": "t02", "tid": "T02", "name": "轻改词", "layer_id": "l1", "layer_num": "1", "layer_tag": "轻互动", "state": "abnormal"},
            {"id": "t03", "tid": "T03", "name": "换语气", "layer_id": "l1", "layer_num": "1", "layer_tag": "轻互动", "state": "normal"},
            {"id": "t04", "tid": "T04", "name": "遮挡测试", "layer_id": "l2", "layer_num": "2", "layer_tag": "出声链", "state": "unknown"},
            {"id": "t05", "tid": "T05", "name": "未做测试", "layer_id": "l2", "layer_num": "2", "layer_tag": "出声链", "state": ""},
        ],
    }
    base.update(kw)
    return base


class TestInteractionRecord(unittest.TestCase):
    def test_normalize_computes_summary_from_items(self):
        rec = normalize_interaction_record(_payload(), now="2026-12-28T10:00:00+08:00")
        self.assertEqual(rec["schema"], INTERACTION_SCHEMA)
        s = rec["summary"]
        self.assertEqual(s["total"], 5)
        self.assertEqual(s["tested"], 4)
        self.assertEqual(s["abnormal"], 1)
        self.assertEqual(s["unknown"], 1)
        self.assertEqual(s["completed_layers"], 2)  # l0: 1/1, l1: 2/2
        self.assertEqual(s["layer_count"], 3)
        self.assertEqual(s["abnormal_layers"], 1)   # l1
        self.assertEqual(s["abnormal_items"][0]["tid"], "T02")
        self.assertEqual(rec["states"], {"t01": "done", "t02": "abnormal", "t03": "normal", "t04": "unknown"})
        self.assertEqual(rec["note"], "02:14 改词后字幕变、声音没变")
        self.assertEqual(rec["created_at"], "2026-12-28T10:00:00+08:00")

    def test_ignores_client_forged_summary(self):
        forged = _payload(summary={"total": 999, "tested": 999, "abnormal": 0, "tone": "low", "verdict": "假的"})
        rec = normalize_interaction_record(forged)
        self.assertEqual(rec["summary"]["total"], 5)
        self.assertEqual(rec["summary"]["abnormal"], 1)
        self.assertEqual(rec["summary"]["tone"], "mid")
        self.assertNotIn("999", interaction_summary_text(rec))

    def test_l0_abnormal_not_counted_as_abnormal_layer(self):
        items = [
            {"id": "t01", "name": "保存原文件", "layer_id": "l0", "layer_num": "0", "layer_tag": "先保存", "state": "abnormal"},
        ]
        rec = normalize_interaction_record(_payload(items=items))
        self.assertEqual(rec["summary"]["abnormal"], 1)
        self.assertEqual(rec["summary"]["abnormal_layers"], 0)
        self.assertEqual(rec["summary"]["tone"], "low")

    def test_multi_layer_abnormal_tone_and_verdict(self):
        items = [
            {"id": "t02", "name": "改词", "layer_id": "l1", "layer_num": "1", "layer_tag": "轻互动", "state": "abnormal"},
            {"id": "t07", "name": "遮挡", "layer_id": "l2", "layer_num": "2", "layer_tag": "出声链", "state": "abnormal"},
            {"id": "t13", "name": "高音", "layer_id": "l3", "layer_num": "3", "layer_tag": "用力", "state": "abnormal"},
        ]
        rec = normalize_interaction_record(_payload(items=items))
        self.assertEqual(rec["summary"]["abnormal_layers"], 3)
        self.assertEqual(rec["summary"]["tone"], "high")
        self.assertTrue(rec["summary"]["cross_layer"])
        self.assertTrue(rec["summary"]["strong_cross_layer"])
        self.assertIn("3 个不同层级", rec["summary"]["verdict"])
        self.assertIn("不要仅凭", rec["summary"]["verdict"])

    def test_unknown_and_invalid_state_become_unknown(self):
        items = [
            {"id": "t01", "name": "A", "layer_id": "l1", "state": "weird-value"},
            {"id": "t02", "name": "B", "layer_id": "l1", "state": "   "},
        ]
        rec = normalize_interaction_record(_payload(items=items))
        self.assertEqual(rec["items"][0]["state"], "unknown")
        self.assertEqual(rec["items"][1]["state"], "")
        self.assertEqual(rec["summary"]["unknown"], 1)
        self.assertEqual(rec["summary"]["tested"], 1)

    def test_rejects_bad_schema_items_and_duplicates(self):
        with self.assertRaises(InteractionRecordError):
            normalize_interaction_record({"schema": "other.schema", "items": [{"id": "t01"}]})
        with self.assertRaises(InteractionRecordError):
            normalize_interaction_record({"schema": INTERACTION_SCHEMA})
        with self.assertRaises(InteractionRecordError):
            normalize_interaction_record({"schema": INTERACTION_SCHEMA, "items": []})
        with self.assertRaises(InteractionRecordError):
            normalize_interaction_record(_payload(items=[{"id": "t01"}, {"id": "t01"}]))
        with self.assertRaises(InteractionRecordError):
            normalize_interaction_record(_payload(items=[{"id": f"t{i}"} for i in range(101)]))

    def test_note_truncated_and_idempotent(self):
        rec1 = normalize_interaction_record(_payload(note="x" * 7000), now="2026-01-01T00:00:00+08:00")
        self.assertEqual(len(rec1["note"]), 6000)
        rec2 = normalize_interaction_record(rec1)
        self.assertEqual(rec2["summary"], rec1["summary"])
        self.assertEqual(rec2["note"], rec1["note"])
        self.assertEqual(rec2["created_at"], "2026-01-01T00:00:00+08:00")
        self.assertEqual(rec2["states"], rec1["states"])

    def test_markdown_contains_layers_items_note_and_disclaimer(self):
        rec = normalize_interaction_record(_payload(), now="2026-12-28T10:00:00+08:00")
        md = render_interaction_markdown(rec)
        self.assertIn("互动辨假记录", md)
        self.assertIn("第 1 层", md)
        self.assertIn("T02 轻改词：发现异常", md)
        self.assertIn("T05 未做测试：未测", md)
        self.assertIn("02:14 改词后字幕变", md)
        self.assertIn("不是判决", md)
        self.assertEqual(interaction_summary_text(rec), "已测 4/5 项 · 异常 1 项 · 待复核 1 项 · 完成 2/3 层")

    def test_markdown_handles_empty_dict(self):
        md = render_interaction_markdown({})
        self.assertIn("不是判决", md)
        self.assertEqual(interaction_summary_text({}), "已测 0/0 项 · 异常 0 项 · 待复核 0 项 · 完成 0/0 层")


if __name__ == "__main__":
    unittest.main()