"""悬浮窗最近 3 分钟录音存档 API 的单元测试。"""
from __future__ import annotations

import io
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from core import float_clips


def _wav_bytes(seconds: float = 1.0, sr: int = 16000, channels: int = 1, width: int = 2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(width)
        wf.setframerate(sr)
        wf.writeframes(b"\x00\x00" * int(sr * seconds) * channels)
    return buf.getvalue()


class FloatClipsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(float_clips, "CLIPS_DIR", Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_save_list_resolve_and_dedupe(self) -> None:
        data = _wav_bytes(1.0)
        first = float_clips.save_clip("浮窗录音_1200.wav", data)
        second = float_clips.save_clip("浮窗录音_1200.wav", data)
        self.assertEqual(first["name"], "浮窗录音_1200.wav")
        self.assertEqual(second["name"], "浮窗录音_1200_2.wav")
        self.assertAlmostEqual(first["duration_s"], 1.0, places=3)
        self.assertEqual(first["sample_rate"], 16000)
        self.assertEqual(first["channels"], 1)
        self.assertGreater(first["size"], 44)
        listed = float_clips.list_clips()
        self.assertEqual({c["name"] for c in listed}, {first["name"], second["name"]})
        resolved = float_clips.resolve_clip(first["name"])
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.name, first["name"])

    def test_accepts_near_three_minutes_and_rejects_over(self) -> None:
        ok = float_clips.save_clip("roll_179s.wav", _wav_bytes(179.0))
        self.assertAlmostEqual(ok["duration_s"], 179.0, places=2)
        with self.assertRaises(ValueError) as ctx:
            float_clips.save_clip("roll_183s.wav", _wav_bytes(183.0))
        self.assertIn("180", str(ctx.exception))

    def test_rejects_bad_payload_format_and_size(self) -> None:
        with self.assertRaises(ValueError):
            float_clips.save_clip("empty.wav", b"")
        with self.assertRaises(ValueError):
            float_clips.save_clip("not_wav.wav", b"not a wav file")
        with self.assertRaises(ValueError):
            float_clips.save_clip("stereo.wav", _wav_bytes(1.0, channels=2))
        with self.assertRaises(ValueError):
            float_clips.save_clip("wide.wav", _wav_bytes(1.0, width=4))
        with self.assertRaises(ValueError):
            float_clips.save_clip("huge.wav", b"RIFF" + b"\x00" * (float_clips.MAX_CLIP_BYTES + 1))

    def test_sanitizes_names_and_rejects_traversal(self) -> None:
        meta = float_clips.save_clip("../../evil name?.wav", _wav_bytes(0.5))
        self.assertNotIn("/", meta["name"])
        self.assertNotIn("..", meta["name"])
        self.assertEqual(Path(meta["name"]).parent, Path("."))
        for bad in ("../secret.wav", "sub/a.wav", "a\\b.wav", "..", "missing.wav"):
            self.assertIsNone(float_clips.resolve_clip(bad))
        self.assertIsNone(float_clips.resolve_clip("x.txt"))

    def test_list_is_sorted_newest_first(self) -> None:
        a = float_clips.save_clip("a.wav", _wav_bytes(0.5))
        b = float_clips.save_clip("b.wav", _wav_bytes(0.5))
        pa = Path(self.tmp.name) / a["name"]
        pb = Path(self.tmp.name) / b["name"]
        import os
        os.utime(pa, (1000, 1000))
        os.utime(pb, (2000, 2000))
        names = [c["name"] for c in float_clips.list_clips()]
        self.assertEqual(names, [b["name"], a["name"]])


if __name__ == "__main__":
    unittest.main()
