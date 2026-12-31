"""v1.40 / v1.41 极速轻量版（lite_app）纯逻辑单元测试。"""
from __future__ import annotations

import io
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

import lite_app
from core.config import WIN_SAMPLES
from core.lite_kind import classify_singing_speech


class LiteHelpersTests(unittest.TestCase):
    def test_starts_short_audio_starts_at_zero(self):
        audio = np.zeros(WIN_SAMPLES // 2, dtype=np.float32)
        self.assertEqual(lite_app._lite_starts(audio), [0])

    def test_starts_capped_and_cover_whole_audio(self):
        audio = np.zeros(16 * 16000, dtype=np.float32)  # 16 s → 13 个滑窗
        starts = lite_app._lite_starts(audio)
        self.assertLessEqual(len(starts), lite_app.LITE_MAX_WINDOWS)
        self.assertEqual(starts[0], 0)
        self.assertEqual(starts[-1], len(audio) - WIN_SAMPLES)

    def test_starts_long_audio_sampled_evenly(self):
        audio = np.zeros(120 * 16000, dtype=np.float32)  # 120 s → 117 个滑窗，取 16 个
        starts = lite_app._lite_starts(audio)
        self.assertEqual(len(starts), lite_app.LITE_MAX_WINDOWS)
        self.assertEqual(starts, sorted(set(starts)))
        self.assertEqual(starts[0], 0)
        self.assertEqual(starts[-1], len(audio) - WIN_SAMPLES)

    def test_verdict_thresholds(self):
        self.assertEqual(lite_app._verdict_for(85)["key"], "high")
        self.assertEqual(lite_app._verdict_for(55)["key"], "elevated")
        self.assertEqual(lite_app._verdict_for(35)["key"], "mid")
        self.assertEqual(lite_app._verdict_for(10)["key"], "low")

    def test_fast_curve_on_tone_and_silence(self):
        sr = 16000
        t = np.arange(sr * 3, dtype=np.float32) / sr
        audio = 0.2 * np.sin(2 * np.pi * 440 * t)
        curve = lite_app._fast_curve(audio)
        self.assertGreater(len(curve), 3)
        self.assertTrue(all(c["active"] for c in curve))
        self.assertTrue(all(0.0 <= c["pct"] <= 100.0 for c in curve))
        silent = lite_app._fast_curve(np.zeros(sr * 2, dtype=np.float32))
        self.assertTrue(all(not c["active"] for c in silent))

    def test_analysis_result_fuses_and_marks_suspicious_windows(self):
        sr = 16000
        t = np.arange(sr * 10, dtype=np.float32) / sr
        audio = 0.2 * np.sin(2 * np.pi * 220 * t)
        n = len(lite_app._lite_starts(audio))
        fake = {
            "aasist4": [90.0] * n,
            "spectra": [80.0] * n,
            "fused": [88.0] * n,
            "model_levels": {"aasist4": 90.0, "spectra": 80.0},
            "errors": {},
        }
        with mock.patch.object(lite_app, "_score_window_models", return_value=fake):
            res = lite_app._analysis_result("abc", "demo.wav", audio, False, 1.2)
        self.assertEqual(res["ai_probability_pct"], 88.0)
        self.assertEqual(res["verdict"]["key"], "high")
        self.assertEqual(res["window_count"], len(res["windows"]))
        self.assertEqual(len(res["suspicious_windows"]), min(5, len(res["windows"])))
        self.assertIn("disclaimer", res)
        self.assertEqual(res["models"]["aasist4"]["p_ai_pct"], 90.0)
        page = lite_app._render_lite_report_html(res)
        self.assertIn("demo.wav", page)
        self.assertIn("88.0%", page)
        self.assertIn("AASIST4", page)

    def test_health_payload_matches_launcher_contract(self):
        payload = lite_app._health_payload()
        # 启动器同时识别 "ok":true（完整版）与 "status":"ok"（极速版）；极速版两个字段都给出，避免被误判为未就绪
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["status"], "ok")
        self.assertTrue(payload["ready"])
        self.assertEqual(payload["edition"], "lite")
        self.assertTrue(payload["gpu"])
        self.assertIn("models_ready", payload)

    def test_sanitize_filename(self):
        self.assertEqual(lite_app._sanitize_filename("../../a b?.mp3"), "a b_.mp3")
        self.assertEqual(lite_app._sanitize_filename(""), "audio")

    # ---- v1.41 实时录制 / 真假表单 / 唱歌说话识别 ----
    def test_live_record_group_uses_50pct_boundary(self):
        self.assertEqual(lite_app._live_record_group(0.0), "real")
        self.assertEqual(lite_app._live_record_group(49.99), "real")
        self.assertEqual(lite_app._live_record_group(50.0), "fake")
        self.assertEqual(lite_app._live_record_group(88.0), "fake")

    def test_write_wav_pcm16_roundtrip(self):
        sr = 16000
        x = np.array([0.0, 0.25, -0.5, 1.5, -2.0], dtype=np.float32)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "sub" / "w_0000.wav"
            lite_app._write_wav_pcm16(p, x, sr)
            with wave.open(str(p), "rb") as wf:
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getsampwidth(), 2)
                self.assertEqual(wf.getframerate(), sr)
                self.assertEqual(wf.getnframes(), len(x))
                pcm = np.frombuffer(wf.readframes(len(x)), dtype="<i2")
            self.assertEqual(int(pcm[0]), 0)
            self.assertEqual(int(pcm[1]), int(round(0.25 * 32767)))
            self.assertEqual(int(pcm[2]), int(round(-0.5 * 32767)))
            self.assertEqual(int(pcm[3]), 32767)   # 削波保护
            self.assertEqual(int(pcm[4]), -32767)

    def test_kind_classifier_silence_speech_singing(self):
        sr = 16000
        silent = classify_singing_speech(np.zeros(sr * 3, dtype=np.float32), sr)
        self.assertFalse(silent["active"])
        self.assertEqual(silent["kind"], "unknown")
        t = np.arange(sr * 4, dtype=np.float32) / sr
        # 约 3.2 Hz 的断续音节（谐波脉冲）→ 说话
        env = (np.sin(2 * np.pi * 3.2 * t) > 0).astype(np.float32)
        env = np.convolve(env, np.ones(400, dtype=np.float32) / 400.0, mode="same")
        speech = 0.3 * env * (
            np.sin(2 * np.pi * 150 * t) + 0.5 * np.sin(2 * np.pi * 300 * t) + 0.3 * np.sin(2 * np.pi * 450 * t)
        )
        rs = classify_singing_speech(speech.astype(np.float32), sr)
        self.assertTrue(rs["active"])
        self.assertEqual(rs["kind"], "speech")
        self.assertEqual(rs["label"], "说话")
        # 平滑长音 + 轻柔音量起伏 → 唱歌
        env2 = 0.75 + 0.25 * np.sin(2 * np.pi * 5 * t)
        singing = 0.3 * env2 * (np.sin(2 * np.pi * 330 * t) + 0.5 * np.sin(2 * np.pi * 660 * t))
        rg = classify_singing_speech(singing.astype(np.float32), sr)
        self.assertTrue(rg["active"])
        self.assertEqual(rg["kind"], "singing")
        self.assertEqual(rg["label"], "唱歌")

    def test_analysis_result_uses_logit_mean_aggregation(self):
        sr = 16000
        audio = 0.2 * np.sin(2 * np.pi * 220 * np.arange(sr * 10, dtype=np.float32) / sr)
        n = len(lite_app._lite_starts(audio))
        fused_vals = [90.0, 10.0, 10.0] + [10.0] * max(0, n - 3)
        fake = {
            "aasist4": [90.0] * n,
            "spectra": [80.0] * n,
            "fused": fused_vals[:n],
            "model_levels": {"aasist4": 90.0, "spectra": 80.0},
            "errors": {},
        }
        with mock.patch.object(lite_app, "_score_window_models", return_value=fake):
            res = lite_app._analysis_result("abc", "demo.wav", audio, False, 1.2)
        # 各窗融合概率先转对数几率求均值再过 sigmoid（与完整版一致），不是算术平均
        p = np.clip(np.asarray(fused_vals[:n]) / 100.0, 1e-4, 1.0 - 1e-4)
        expected = 100.0 / (1.0 + np.exp(-float(np.mean(np.log(p / (1.0 - p))))))
        self.assertAlmostEqual(res["ai_probability_pct"], round(expected, 2), places=6)
        self.assertLess(res["ai_probability_pct"], float(np.mean(fused_vals[:n])) - 3.0)


    def test_live_window_uses_separated_audio_and_reports_metadata(self):
        window = np.full(WIN_SAMPLES, 0.02, dtype=np.float32)
        ctx = np.concatenate([np.zeros(16000, dtype=np.float32), window])
        sep_audio = window * 0.5
        score = {"p_ai": 42.0, "models": {"aasist4": 40.0, "spectra": 48.0}}
        kind = {"active": True, "kind": "singing", "label": "唱歌", "short_label": "唱歌",
                "confidence": 90.0, "score": 80.0, "features": {}}
        prep = {"audio": sep_audio, "separated": True, "separation_ms": 12.0,
                "vocal_share": 0.8, "reason": ""}
        with mock.patch.object(lite_app, "prepare_live_window", return_value=prep) as p_fn, \
             mock.patch.object(lite_app, "_score_live_window", return_value=dict(score)) as s_fn, \
             mock.patch.object(lite_app, "classify_singing_speech", return_value=kind) as k_fn:
            res = lite_app._evaluate_live_window(window, window, ctx, "cuda", True)
        self.assertEqual(p_fn.call_args.kwargs, {"device": "cuda", "use_separation": True})
        self.assertTrue(np.allclose(s_fn.call_args.args[0], sep_audio))
        self.assertTrue(np.allclose(k_fn.call_args.args[0], sep_audio))
        self.assertEqual(res["p_ai"], 42.0)
        self.assertEqual(res["p_window"], 42.0)
        self.assertTrue(res["separated"])
        self.assertEqual(res["separation_ms"], 12.0)
        self.assertEqual(res["vocal_share"], 0.8)
        self.assertEqual(res["kind"]["kind"], "singing")


if __name__ == "__main__":
    unittest.main()