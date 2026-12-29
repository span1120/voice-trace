"""v1.36 实时检测录音 WAV 下载接口测试（不加载真实模型）。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse


class LiveRecordingEndpointTests(unittest.TestCase):
    def setUp(self):
        import app as app_mod
        self.app = app_mod
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)
        self._old_jobs = app_mod.JOBS_DIR
        self._old_state = dict(app_mod.JOB_STATE)
        app_mod.JOBS_DIR = self.tmp
        app_mod.JOB_STATE.clear()

    def tearDown(self):
        import app as app_mod
        app_mod.JOBS_DIR = self._old_jobs
        app_mod.JOB_STATE.clear()
        app_mod.JOB_STATE.update(self._old_state)
        self._td.cleanup()

    def _write_source(self, job_id: str, nbytes: int = 2048) -> Path:
        p = self.tmp / job_id / "source.wav"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"RIFF" + b"\x00" * max(0, nbytes - 4))
        return p

    def test_returns_wav_for_live_job_and_download_header(self):
        job_id = "a1b2c3d4e5f6"
        self._write_source(job_id)
        self.app.JOB_STATE[job_id] = {"result": {"content": {"live": True}, "filename": "实时录音.wav"}}
        resp = self.app.job_recording_wav(job_id, download=1)
        self.assertIsInstance(resp, FileResponse)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.media_type, "audio/wav")
        self.assertIn("attachment", str(resp.headers.get("content-disposition", "")))
        self.assertEqual(Path(resp.path).name, "source.wav")

    def test_inline_without_download_flag(self):
        job_id = "a1b2c3d4e5f7"
        self._write_source(job_id)
        self.app.JOB_STATE[job_id] = {"result": {"content": {"live": True}}}
        resp = self.app.job_recording_wav(job_id, download=0)
        self.assertIsInstance(resp, FileResponse)
        self.assertNotIn("attachment", str(resp.headers.get("content-disposition", "")).lower())

    def test_rejects_non_live_job(self):
        job_id = "a1b2c3d4e5f8"
        self._write_source(job_id)
        self.app.JOB_STATE[job_id] = {"result": {"content": {"live": False}}}
        with self.assertRaises(HTTPException) as cm:
            self.app.job_recording_wav(job_id, download=0)
        self.assertEqual(cm.exception.status_code, 404)

    def test_missing_source_and_invalid_id(self):
        job_id = "a1b2c3d4e5f9"
        self.app.JOB_STATE[job_id] = {"result": {"content": {"live": True}}}
        with self.assertRaises(HTTPException) as cm:
            self.app.job_recording_wav(job_id, download=0)
        self.assertEqual(cm.exception.status_code, 404)
        with self.assertRaises(HTTPException) as cm2:
            self.app.job_recording_wav("../etc", download=0)
        self.assertEqual(cm2.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()