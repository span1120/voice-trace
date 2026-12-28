"""v1.33 真假切换分段：媒体拼接与双版本独立复检任务流程测试（不加载真实模型）。"""
from __future__ import annotations

import json
import math
import struct
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

from core.segment_review import build_segment_review


def _write_tone_wav(path: Path, seconds: float = 30.0, sr: int = 8000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = int(seconds * sr)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            v = int(6000 * math.sin(2 * math.pi * 220.0 * i / sr))
            frames += struct.pack("<h", v)
        wf.writeframes(bytes(frames))


def _timeline_30s() -> list[dict]:
    """0–12 s 高疑，12–30 s 低疑，4.04 s 窗、1 s 步长 → 形成真假切换候选段。"""
    tl = []
    starts = []
    t = 0.0
    while t + 4.04 <= 30.0 + 1e-6:
        starts.append(round(t, 2))
        t += 1.0
    for i, s in enumerate(starts):
        p = 86.0 if s < 12.0 else 12.0
        tl.append({"index": i, "start": s, "end": round(min(30.0, s + 4.04), 2),
                   "p_ai": p, "fused_logit": 0.0, "models": {}, "flag": "mixed"})
    return tl


def _parent_result() -> dict:
    r = {
        "job_id": "aaaaaa111111",
        "filename": "mixed_demo.wav",
        "audio": {"duration": 30.0, "info": {"is_video": False, "duration": 30.0}},
        "timeline": _timeline_30s(),
        "explainations": {},
    }
    r["segment_review"] = build_segment_review(r, job_id="aaaaaa111111")
    return r


def _fake_child_result(job_id: str, filename: str) -> dict:
    is_ai = "AI" in filename
    clip = {
        "start": 0.0, "end": 8.0, "duration": 8.0, "label": "00:00.0–00:08.0",
        "kind": "audio", "is_video": False, "video_url": None,
        "audio_url": f"/api/jobs/{job_id}/evidence-clip?kind=audio&start=0.0&end=8.0",
        "poster_url": None,
        "download_url": f"/api/jobs/{job_id}/evidence-clip?kind=audio&start=0.0&end=8.0",
        "group": "G1", "member_id": "E1", "group_size": 1,
    }
    member = {
        "id": "E1", "scope": "综合解释", "side": "for_ai" if is_ai else "for_real",
        "side_label": "支持疑似 AI" if is_ai else "支持真人侧线索",
        "title": "模型窗口一致", "detail": "测试证据", "time_ranges": [[0.0, 8.0]],
        "start": 0.0, "end": 8.0, "anchor": "evidence",
    }
    return {
        "job_id": job_id,
        "filename": filename,
        "created_at": "2026-12-28T12:00:00+08:00",
        "audio": {"duration": 24.0, "info": {"is_video": False, "duration": 24.0}},
        "score": {
            "p_ai": 82.0 if is_ai else 18.0,
            "confidence": {"score": 77.0, "label": "较强"},
        },
        "verdict": {
            "key": "ai_suspected" if is_ai else "real_likely",
            "label": "疑似 AI 合成" if is_ai else "倾向真实录音",
            "tone": "ai_soft" if is_ai else "real_soft",
            "headline": "测试子鉴定结论", "recommendation": "人工复核",
        },
        "explanations": {
            "summary": "这是一个用于测试的独立复检结论。",
            "for_ai": [{"title": "模型窗口一致", "detail": "测试证据", "clip": dict(clip)}] if is_ai else [],
            "for_real": ([] if is_ai else [{"title": "低疑窗口", "detail": "测试反证", "clip": dict(clip)}]),
        },
        "evidence_clips": {
            "version": 3, "is_video": False, "count": 1, "group_count": 1,
            "groups": [{
                "id": "G1", "start": 0.0, "end": 8.0, "duration": 8.0,
                "label": "00:00.0–00:08.0", "kind": "audio", "is_video": False,
                "video_url": None,
                "audio_url": clip["audio_url"], "poster_url": None,
                "download_url": clip["download_url"], "evidence_count": 1,
                "members": [member],
            }],
        },
        "timeline": [{"start": 0.0, "end": 4.04, "p_ai": 82.0 if is_ai else 18.0}],
        "engine": {"gpu": "unit-test", "version": "1.34.0"},
    }


class SegmentMediaTests(unittest.TestCase):
    def test_audio_concat_trims_and_joins_segments(self):
        import app as app_mod
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "source.wav"
            _write_tone_wav(src, 20.0)
            dst = Path(td) / "out" / "joined.wav"
            app_mod._build_segment_version_media(
                src, [{"start": 0.0, "end": 3.0}, {"start": 10.0, "end": 14.0}], dst, False,
            )
            self.assertTrue(dst.exists() and dst.stat().st_size > 10_000)
            with wave.open(str(dst), "rb") as wf:
                dur = wf.getnframes() / float(wf.getframerate())
                self.assertEqual(wf.getnchannels(), 2)
            self.assertAlmostEqual(dur, 7.0, delta=0.3)

    def test_build_media_rejects_empty_segments(self):
        import app as app_mod
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "source.wav"
            _write_tone_wav(src, 2.0)
            with self.assertRaises(RuntimeError):
                app_mod._build_segment_version_media(src, [], Path(td) / "x.wav", False)
            with self.assertRaises(RuntimeError):
                app_mod._build_segment_version_media(src, [{"start": 1.0, "end": 1.0}], Path(td) / "x.wav", False)


class SegmentWorkerTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        import app as app_mod
        self.app = app_mod
        self._old_jobs = app_mod.JOBS_DIR
        self._old_state = dict(app_mod.JOB_STATE)
        self._old_events = dict(app_mod.JOB_EVENTS)
        app_mod.JOBS_DIR = self.tmp / "jobs"
        app_mod.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        app_mod.JOB_STATE.clear()
        app_mod.JOB_EVENTS.clear()

    def tearDown(self):
        import app as app_mod
        # 等待后台线程结束，避免临时目录被正在运行的工作线程使用
        deadline = time.time() + 20
        while time.time() < deadline and app_mod._SEGMENT_ACTIVE:
            time.sleep(0.05)
        app_mod.JOBS_DIR = self._old_jobs
        app_mod.JOB_STATE.clear()
        app_mod.JOB_STATE.update(self._old_state)
        app_mod.JOB_EVENTS.clear()
        app_mod.JOB_EVENTS.update(self._old_events)
        self._td.cleanup()

    def _setup_parent(self) -> dict:
        app = self.app
        parent_id = "aaaaaa111111"
        pdir = app.JOBS_DIR / parent_id
        _write_tone_wav(pdir / "source.wav", 30.0)
        r = _parent_result()
        self.assertTrue(r["segment_review"]["mixed"], r["segment_review"].get("summary"))
        (pdir / "result.json").write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
        app.JOB_STATE[parent_id] = {
            "id": parent_id, "status": "done", "filename": "mixed_demo.wav",
            "workdir": str(pdir), "source": str(pdir / "source.wav"), "result": r,
        }
        app.JOB_EVENTS[parent_id] = []
        return r

    def test_two_versions_are_generated_independently_with_own_groups(self):
        app = self.app
        parent = self._setup_parent()
        parent_id = "aaaaaa111111"
        child_calls = []

        def fake_process_file(source, workdir, filename, mode, manager, emit=None, job_id=None, file_size=0):
            child_calls.append((str(source), filename, job_id))
            self.assertTrue(Path(source).exists())
            # 模拟真实 process_file 落盘 result.json
            out = _fake_child_result(job_id, filename)
            (Path(workdir) / "result.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            if emit:
                emit({"type": "progress", "stage": "fake", "pct": 50, "label": "测试推理中"})
                emit({"type": "progress", "stage": "done", "pct": 100, "label": "完成"})
            return out

        with mock.patch.object(app, "process_file", side_effect=fake_process_file), \
                mock.patch.object(app, "load_compute_settings", return_value={"mode": "local", "api_url": "", "api_key": ""}):
            app._start_segment_review(parent_id, auto=True)
            deadline = time.time() + 40
            while time.time() < deadline:
                latest = app._load_job_result_any(parent_id)
                sr = latest.get("segment_review") or {}
                if sr.get("status") in ("done", "partial", "error") and parent_id not in app._SEGMENT_ACTIVE:
                    break
                time.sleep(0.1)

        latest = app._load_job_result_any(parent_id)
        sr = latest["segment_review"]
        self.assertEqual(sr["status"], "done", sr)
        self.assertEqual(len(child_calls), 2)
        self.assertEqual({c[1].split(" - ")[-1] for c in child_calls}, {"AI 假唱候选版.wav", "真人真唱候选版.wav"})
        versions = {v["key"]: v for v in sr["versions"]}
        self.assertEqual(versions["live"]["status"], "done")
        self.assertEqual(versions["ai"]["status"], "done")
        for key in ("live", "ai"):
            v = versions[key]
            self.assertTrue(v["job_id"])
            self.assertNotEqual(v["job_id"], parent_id)
            view = v["view"]
            self.assertIn("evidence_clips", view)
            self.assertTrue(view["highlights"])
            self.assertIn(v["job_id"], view["highlights"][0]["clip"]["audio_url"])
            self.assertTrue((app.JOBS_DIR / v["job_id"] / "result.json").exists())
            child_res = app._load_job_result_any(v["job_id"])
            self.assertEqual(child_res["segment_version_of"]["parent_job_id"], parent_id)
            self.assertEqual(child_res["segment_version_of"]["version_key"], key)
        self.assertGreater(versions["ai"]["view"]["p_ai"], versions["live"]["view"]["p_ai"])
        # 父任务结果已持久化，重启后仍能读到两个版本
        disk = json.loads((app.JOBS_DIR / parent_id / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(disk["segment_review"]["status"], "done")
        self.assertEqual(len(disk["segment_review"]["versions"]), 2)
        # 父任务本身未被改写
        self.assertEqual(latest["timeline"], parent["timeline"])
        # 历史列表不暴露子任务
        listed = app.list_jobs()
        self.assertEqual([x["id"] for x in listed["jobs"]], [parent_id])

    def test_review_for_client_marks_stale_running_after_restart(self):
        app = self.app
        r = self._setup_parent()
        r["segment_review"]["status"] = "running"
        r["segment_review"]["versions"][0]["status"] = "running"
        r["segment_review"]["versions"][0]["job_id"] = "bbbbbb222222"
        (app.JOBS_DIR / "aaaaaa111111" / "result.json").write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
        app.JOB_STATE.clear()  # 模拟服务重启后内存里没有父任务/子任务
        loaded = app._load_job_result_any("aaaaaa111111")
        sr = app._segment_review_for_client("aaaaaa111111", loaded)
        self.assertEqual(sr["versions"][0]["status"], "error")
        self.assertIn("服务已重启", sr["versions"][0]["error"])
        self.assertEqual(sr["status"], "error")


if __name__ == "__main__":
    unittest.main()