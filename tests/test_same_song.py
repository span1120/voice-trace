"""同曲鉴定核心算法单元测试（纯 numpy/scipy，不依赖 GPU / librosa）。"""
from __future__ import annotations

import math
import unittest

import numpy as np

from core import same_song as ss

SR = 16000
# 一段原创的 10 音测试旋律（频率 Hz）
MELODY_A = [261.63, 329.63, 392.00, 440.00, 523.25, 440.00, 392.00, 329.63, 293.66, 392.00]
# 另一段明显不同的旋律（用于「不是同一首歌」）
MELODY_B = [349.23, 349.23, 466.16, 523.25, 587.33, 466.16, 392.00, 392.00, 349.23, 311.13]


def synth_take(
    melody,
    *,
    note_sec: float = 0.75,
    gap_sec: float = 0.06,
    sr: int = SR,
    key_shift_semitones: float = 0.0,
    f0_jitter_cents: float = 0.0,
    timing_jitter_ms: float = 0.0,
    duration_jitter: float = 0.0,
    vibrato_rate: float = 5.4,
    vibrato_depth_cents: float = 18.0,
    amp_db_jitter: float = 0.0,
    brightness: float = 1.0,
    noise: float = 0.002,
    seed: int = 1,
):
    """合成类人声的谐波旋律：每个音有起音、颤音、轻微滑音和整数谐波。"""
    rng = np.random.default_rng(seed)
    chunks: list[np.ndarray] = []
    shift = 2.0 ** (key_shift_semitones / 12.0)
    for i, f0 in enumerate(melody):
        dur = note_sec * (1.0 + (rng.uniform(-duration_jitter, duration_jitter) if duration_jitter else 0.0))
        start_jit = (rng.uniform(-timing_jitter_ms, timing_jitter_ms) / 1000.0) if timing_jitter_ms else 0.0
        if start_jit > 0:
            chunks.append(np.zeros(int(round(start_jit * sr)), dtype=np.float32))
        n = int(dur * sr)
        t = np.arange(n, dtype=np.float64) / sr
        cents = f0_jitter_cents * rng.normal() if f0_jitter_cents else 0.0
        # 滑音：起音稍低、尾部稍降；真唱常见
        scoop = -18.0 * np.exp(-t / 0.045)
        release = -6.0 * np.clip((t - (dur - 0.08)) / 0.08, 0.0, 1.0)
        vib_env = np.clip(t / 0.12, 0.0, 1.0)
        vibr = vibrato_depth_cents * vib_env * np.sin(2 * np.pi * (vibrato_rate * (1.0 + rng.normal(0, 0.03))) * t + rng.uniform(0, 2 * np.pi))
        freq = f0 * shift * 2.0 ** ((cents + scoop + release + vibr) / 1200.0)
        phase = 2.0 * np.pi * np.cumsum(freq) / sr
        # 类元音谐波：1/h 衰减 + 两个共振峰（约 700 Hz 与 1200 Hz 的固定声道包络）
        sig = np.zeros(n, dtype=np.float64)
        for h in range(1, 18):
            fh = freq * h
            if fh[-1] > sr * 0.45:
                break
            formant = 0.35 + 1.5 * np.exp(-((fh - 700.0) / 220.0) ** 2) + 1.0 * np.exp(-((fh - 1250.0) / 280.0) ** 2)
            amp = (1.0 / h) * formant * (brightness ** math.log2(h + 1.0))
            sig += amp * np.sin(h * phase + rng.uniform(0, 2 * np.pi))
        # 音节包络：起音 25 ms、释放 60 ms
        env = np.clip(t / 0.025, 0.0, 1.0) * np.clip((dur - t) / 0.06, 0.0, 1.0)
        sig *= env
        sig /= max(1e-6, np.sqrt(np.mean(sig * sig)))
        gain_db = rng.uniform(-amp_db_jitter, amp_db_jitter) if amp_db_jitter else 0.0
        sig *= 10.0 ** (gain_db / 20.0) * 0.25
        chunks.append(sig.astype(np.float32))
        if gap_sec > 0:
            chunks.append(np.zeros(int(gap_sec * sr), dtype=np.float32))
    out = np.concatenate(chunks)
    if noise:
        out = out + rng.normal(0, noise, len(out)).astype(np.float32)
    # 首尾各留 0.3 s 静音，测试静音裁剪
    pad = np.zeros(int(0.3 * sr), dtype=np.float32)
    return np.concatenate([pad, out, pad]).astype(np.float32)


def human_variant(melody, seed=7, **kw):
    return synth_take(
        melody, seed=seed, f0_jitter_cents=14.0, timing_jitter_ms=45.0, duration_jitter=0.06,
        vibrato_rate=5.1, vibrato_depth_cents=24.0, amp_db_jitter=2.2, brightness=1.18,
        noise=0.008, **kw,
    )


class SameSongBasics(unittest.TestCase):
    def test_duplicate_file_short_circuits(self):
        a = synth_take(MELODY_A, seed=1)
        r = ss.compare_takes(a, a.copy(), SR, file_sha256_a="abc", file_sha256_b="abc")
        self.assertEqual(r["verdict"]["key"], "duplicate_file")
        self.assertEqual(r["verdict"]["tone"], "warn")
        self.assertEqual(r["reproduction_score"], 100.0)
        self.assertIn("context", r)
        self.assertTrue(r["same_song"]["matched"])

    def test_identical_audio_is_near_duplicate(self):
        a = synth_take(MELODY_A, seed=1)
        r = ss.compare_takes(a, a.copy(), SR)
        self.assertIn(r["verdict"]["key"], ("near_duplicate", "suspicious_reproduction"))
        self.assertGreaterEqual(r["reproduction_score"], 95.0)
        self.assertGreaterEqual(r["metrics"]["waveform"]["max_corr"], 0.99)
        self.assertTrue(r["same_song"]["matched"])
        self.assertEqual(len(r["components"]), 5)
        self.assertEqual(len(r["windows"]) > 0, True)
        for w in r["windows"]:
            self.assertIn("a_start", w)
            self.assertIn("b_end", w)
            self.assertLess(w["a_start"], w["a_end"])
            self.assertLessEqual(w["b_start"], w["b_end"])

    def test_template_repeat_suspicious(self):
        # AI 同模板两次导出：同一人声母带经过不同相位/轻度滤波与增益，听感几乎一样
        # 但波形级相关已低于 97.5%，应落入「同模板复现」而不是「同录音复制」。
        from scipy.signal import lfilter

        a = synth_take(MELODY_A, seed=1)
        g = 0.85
        b = lfilter([-g, 1.0], [1.0, -g], a).astype(np.float32)
        r = ss.compare_takes(a, b, SR)
        self.assertEqual(r["verdict"]["key"], "suspicious_reproduction", msg=str(r["verdict"]))
        self.assertLess(r["metrics"]["waveform"]["max_corr"], ss.NEAR_DUPLICATE_WAVE_CORR)
        self.assertGreaterEqual(r["reproduction_score"], 85.0)
        comp = {c["key"]: c["score"] for c in r["components"]}
        for k in ("pitch", "timing", "timbre", "dynamics"):
            self.assertIsNotNone(comp[k])
            self.assertGreaterEqual(comp[k], 80.0, msg=f"{k}={comp[k]}")

    def test_human_like_variants_are_not_suspicious(self):
        a = synth_take(MELODY_A, seed=1)
        b = human_variant(MELODY_A)
        r = ss.compare_takes(a, b, SR)
        self.assertNotEqual(r["verdict"]["key"], "suspicious_reproduction", msg=str(r["verdict"]))
        self.assertLess(r["reproduction_score"], 85.0)
        self.assertTrue(r["same_song"]["matched"], msg=str(r["same_song"]))
        comp = {c["key"]: c["score"] for c in r["components"]}
        self.assertIsNotNone(comp["pitch"])
        self.assertIsNotNone(comp["timing"])

    def test_different_song_is_flagged(self):
        a = synth_take(MELODY_A, seed=1)
        b = synth_take(MELODY_B, seed=2)
        r = ss.compare_takes(a, b, SR)
        self.assertIn(r["verdict"]["key"], ("different_song", "insufficient_overlap"))
        self.assertFalse(r["same_song"]["matched"])
        self.assertLess(r["same_song"]["content_similarity"], ss.SAME_SONG_CHROMA_MIN * 100.0)

    def test_key_transposition_still_matches_same_song(self):
        a = synth_take(MELODY_A, seed=1)
        b = synth_take(MELODY_A, seed=2, key_shift_semitones=3.0)
        r = ss.compare_takes(a, b, SR)
        self.assertTrue(r["same_song"]["matched"], msg=str(r["same_song"]))
        # 实际移了 3 个半音：key_shift 应接近 -3 或 +9（音级循环）
        ks = r["same_song"]["key_shift_semitones"]
        self.assertIn(round(ks), (-3, 9), msg=f"key_shift={ks}")

    def test_too_short_raises(self):
        a = synth_take(MELODY_A[:2], note_sec=0.5)
        with self.assertRaises(ss.SameSongError):
            ss.compare_takes(a, a.copy(), SR)

    def test_waveform_correlation_detects_shifted_copy(self):
        a = synth_take(MELODY_A[:4], seed=1)
        b = np.concatenate([np.zeros(160, dtype=np.float32), a * 0.5]).astype(np.float32)
        w = ss.waveform_correlation(a, b, SR)
        self.assertTrue(w["available"])
        self.assertGreater(w["max_corr"], 0.99)
        self.assertAlmostEqual(abs(w["lag_seconds"]), 0.01, delta=0.002)

    def test_conditions_shape_interpretation(self):
        a = synth_take(MELODY_A, seed=1)
        b = human_variant(MELODY_A)
        changed = {
            "same_device": False, "same_environment": False, "same_processing": False,
            "body_state_changed": True, "emotion_changed": True, "long_gap": True,
        }
        r = ss.compare_takes(a, b, SR, conditions=changed)
        self.assertTrue(r["context"]["any_changed"])
        self.assertEqual(r["context"]["changed_count"], 6)
        self.assertIn(r["verdict"]["key"], ("natural_variation_context", "cross_context_high_similarity", "similar_but_not_extreme"), msg=str(r["verdict"]))
        self.assertTrue(len(r["context"]["observed_difference_clues"]) >= 1)
        self.assertIn("变化", r["verdict"]["detail"])
        # context 说明里必须写出用户填的变化
        self.assertIn("录音设备", r["context"]["note"])

    def test_conditions_same_everything(self):
        a = synth_take(MELODY_A, seed=1)
        b = synth_take(MELODY_A, seed=1)
        same = {
            "same_device": True, "same_environment": True, "same_processing": True,
            "body_state_changed": False, "emotion_changed": False, "long_gap": False,
        }
        r = ss.compare_takes(a, b, SR, conditions=same)
        self.assertTrue(r["context"]["provided"])
        self.assertFalse(r["context"]["any_changed"])
        self.assertEqual(r["context"]["same_count"], 6)

    def test_unknown_conditions_are_not_treated_as_same(self):
        c = ss._assess_conditions({"same_device": None, "emotion_changed": True})
        # 只要填了任意一项就算「提供过条件」（哪怕只填了变化轴）
        self.assertTrue(c["provided"])
        self.assertEqual(c["changed_count"], 1)
        self.assertEqual(c["same_count"], 0)
        self.assertEqual(c["unknown_labels"].__len__(), 5)
        # 完全不填才视为未提供，未知项不能被当作相同
        c2 = ss._assess_conditions({})
        self.assertFalse(c2["provided"])
        self.assertEqual(c2["unknown_labels"].__len__(), 6)

    def test_result_is_json_serializable(self):
        import json

        a = synth_take(MELODY_A[:6], seed=1)
        b = synth_take(MELODY_A[:6], seed=5, timing_jitter_ms=30, f0_jitter_cents=10)
        r = ss.compare_takes(a, b, SR)
        s = json.dumps(r, ensure_ascii=False)
        self.assertGreater(len(s), 500)
        self.assertIn("limitations", r)
        self.assertEqual(r["version"], ss.SAME_SONG_VERSION)
        self.assertEqual(r["same_song"]["threshold"], ss.SAME_SONG_CHROMA_MIN * 100.0)


if __name__ == "__main__":
    unittest.main()