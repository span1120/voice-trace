"""同曲拼合试听 / 人声伴奏分轨 / 反相差异指标单元测试（v1.22）。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import numpy as np

from core import same_song_mix as sm


def _tone(freq: float, sr: int, seconds: float, amp: float = 0.2) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / sr
    return (amp * np.sin(2 * np.pi * freq * t) * np.minimum(1.0, t / 0.02)).astype(np.float32)


class TestVocalDifferenceStats(unittest.TestCase):
    def test_identical_vocals_are_near_identical(self):
        sr = 44100
        a = _tone(330.0, sr, 1.2) * (1.0 + 0.2 * np.sin(2 * np.pi * 3.0 * np.arange(int(sr * 1.2)) / sr))
        stats = sm.vocal_difference_stats(a, a.copy(), sr, max_seconds=1.0)
        self.assertTrue(stats["available"])
        self.assertGreaterEqual(stats["max_corr"], 0.99)
        self.assertEqual(stats["level"], "near_identical")
        self.assertLess(stats["residual_db"], -25.0)

    def test_small_delay_is_realigned(self):
        sr = 44100
        rng = np.random.default_rng(11)
        base = _tone(300.0, sr, 1.2) + rng.normal(0, 0.08, int(sr * 1.2)).astype(np.float32)
        delay = int(0.03 * sr)
        b = np.concatenate([np.zeros(delay, dtype=np.float32), base])[: len(base)]
        stats = sm.vocal_difference_stats(base, b, sr, max_seconds=1.0)
        self.assertTrue(stats["available"])
        self.assertTrue(abs(abs(stats["best_lag_ms"]) - 30.0) <= 2.0, stats)
        self.assertGreater(stats["max_corr"], 0.98)
        self.assertLess(stats["residual_db"], -15.0)

    def test_different_vocals_are_not_identical(self):
        sr = 44100
        rng = np.random.default_rng(7)
        a = _tone(320.0, sr, 1.2)
        b = _tone(520.0, sr, 1.2) + rng.normal(0, 0.05, int(sr * 1.2)).astype(np.float32)
        stats = sm.vocal_difference_stats(a, b, sr, max_seconds=1.0)
        self.assertTrue(stats["available"])
        self.assertLess(stats["max_corr"], 0.6)
        self.assertEqual(stats["level"], "different")


class TestBuildSameSongMix(unittest.TestCase):
    def _write_pair(self, root: Path, *, sep_a: str = "demucs_vocals", sep_b: str = "demucs_vocals") -> dict:
        import soundfile as sf
        sr = sm.SAME_MIX_SR
        n = int(1.2 * sr)
        t = np.arange(n) / sr
        env = np.minimum(1.0, t / 0.05)
        va = (0.25 * np.sin(2 * np.pi * 440 * t) * env).astype(np.float32)
        vb = (0.25 * np.sin(2 * np.pi * 440 * t) * env).astype(np.float32)
        ca = (0.12 * np.sin(2 * np.pi * 110 * t) * env).astype(np.float32)
        cb = (0.12 * np.sin(2 * np.pi * 110 * t) * env).astype(np.float32)
        for which, v, c in (("a", va, ca), ("b", vb, cb)):
            d = root / which
            d.mkdir(parents=True, exist_ok=True)
            sf.write(str(d / "trim.wav"), np.clip(v + c, -0.98, 0.98), sr, subtype="PCM_16")
            sf.write(str(d / "vocals_44k_mono.wav"), np.clip(v, -0.98, 0.98), sr, subtype="PCM_16")
        return {
            "id": "abcdef123456",
            "stems": {
                "a": {"used": sep_a, "error": None},
                "b": {"used": sep_b, "error": None},
            },
            "metrics": {"offset_a": 0.0, "offset_b": 0.0},
            "windows": [],
        }

    def test_builds_all_tracks_and_metadata(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            result = self._write_pair(root)
            meta = sm.build_same_song_mix(same_dir=root, result=result, max_seconds=1.0)
            self.assertTrue(meta["available"])
            self.assertEqual(meta["id"], "abcdef123456")
            self.assertTrue(meta["separated"]["a"] and meta["separated"]["b"])
            for key in sm.SAME_MIX_TRACK_ORDER:
                tr = meta["tracks"][key]
                self.assertTrue(tr["available"], msg=f"{key}: {tr}")
                self.assertEqual(tr["url"], f"/api/same-song/abcdef123456/compare/{key}")
                p = root / "compare" / f"{key}.mp3"
                self.assertTrue(p.exists() and p.stat().st_size > 1000, msg=str(p))
            ident = meta["vocal_identity"]
            self.assertTrue(ident["available"])
            self.assertGreater(ident["max_corr"], 0.98)
            self.assertIn(ident["level"], ("near_identical", "very_similar"))

    def test_fallback_skips_vocal_tracks_but_keeps_mix_both(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            result = self._write_pair(root, sep_a="mix_fallback", sep_b="demucs_vocals")
            meta = sm.build_same_song_mix(same_dir=root, result=result, max_seconds=1.0)
            self.assertTrue(meta["available"])
            self.assertTrue(meta["tracks"]["mix_both"]["available"])
            self.assertFalse(meta["separated"]["a"])
            self.assertTrue(meta["separated"]["b"])
            for key in ("vocals_both", "accomp_both", "vocal_diff", "a_vocals", "a_accomp"):
                self.assertFalse(meta["tracks"][key]["available"], msg=key)
            # 单段分离成功时仍可单独试听该段分轨，但不做跨段拼合与反相差异
            self.assertTrue(meta["tracks"]["b_vocals"]["available"])
            self.assertTrue(meta["tracks"]["b_accomp"]["available"])
            self.assertFalse(meta["vocal_identity"]["available"])


if __name__ == "__main__":
    unittest.main()