import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
import benchmark  # noqa: E402


def _sample(label, p_ai, status="ok", error=None):
    return {"id": "S1", "rel_path": "a.wav", "path": "/tmp/a.wav", "label": label, "mode": "auto",
            "status": status, "error": error, "p_ai": p_ai, "verdict_key": "x", "verdict_label": "x",
            "content_type": "speech", "duration_s": 10.0, "modules": {}, "elapsed_s": 0.1}


class TestBenchmarkMetrics(unittest.TestCase):
    def test_thresholds_auc_brier(self):
        samples = [_sample("ai", 80.0), _sample("ai", 60.0), _sample("real", 20.0), _sample("real", 30.0)]
        m = benchmark.compute_metrics(samples)
        t50, t65 = m["thresholds"]
        self.assertEqual((t50["threshold"], t65["threshold"]), (50.0, 65.0))
        self.assertAlmostEqual(t50["accuracy"], 1.0)
        self.assertAlmostEqual(t50["ai_recall"], 1.0)
        self.assertAlmostEqual(t50["real_specificity"], 1.0)
        self.assertEqual((t50["tp"], t50["fn"], t50["fp"], t50["tn"]), (2, 0, 0, 2))
        self.assertAlmostEqual(t65["accuracy"], 0.75)
        self.assertAlmostEqual(t65["ai_recall"], 0.5)
        self.assertAlmostEqual(t65["real_specificity"], 1.0)
        self.assertAlmostEqual(m["auc"], 1.0)
        expected_brier = ((0.8 - 1) ** 2 + (0.6 - 1) ** 2 + 0.2 ** 2 + 0.3 ** 2) / 4
        self.assertAlmostEqual(m["brier"], expected_brier)
        self.assertTrue(m["small_sample_warning"])

    def test_ties_errors_and_unscorable_excluded(self):
        samples = [
            _sample("ai", 50.0), _sample("real", 50.0),   # tie -> AUC 0.5
            _sample("ai", None),                           # no voice / unscorable
            _sample("real", None, status="error", error="boom"),
        ]
        m = benchmark.compute_metrics(samples)
        self.assertEqual(m["counts"]["total"], 4)
        self.assertEqual(m["counts"]["errors"], 1)
        self.assertEqual(m["counts"]["unscorable"], 1)
        self.assertEqual(m["counts"]["ai_scored"], 1)
        self.assertEqual(m["counts"]["real_scored"], 1)
        self.assertAlmostEqual(m["auc"], 0.5)
        t50 = m["thresholds"][0]
        self.assertEqual(t50["scored"], 2)
        self.assertEqual((t50["tp"], t50["fp"], t50["tn"], t50["fn"]), (1, 1, 0, 0))
        self.assertAlmostEqual(t50["accuracy"], 0.5)
        self.assertAlmostEqual(t50["balanced_accuracy"], 0.5)
        # accuracy=(1+0)/2=.5; recall=1/1=1; specificity=0/1=0 -> balanced=.5

    def test_empty_scores_are_none_not_zero(self):
        m = benchmark.compute_metrics([_sample("ai", None)])
        self.assertIsNone(m["auc"])
        self.assertIsNone(m["brier"])
        self.assertIsNone(m["thresholds"][0]["accuracy"])
        self.assertIsNone(m["thresholds"][0]["ai_recall"])
        self.assertIsNone(m["mean_p_ai_pct"])


class TestBenchmarkInputs(unittest.TestCase):
    def test_load_manifest_resolves_paths_and_rejects_bad(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "a.wav").write_bytes(b"x")
            mp = d / "labels.json"
            mp.write_text(json.dumps({"name": "demo", "samples": [
                {"path": "a.wav", "label": "AI", "group": "直播", "notes": "n"},
                {"path": "b.wav", "label": "real"},
            ]}, ensure_ascii=False), encoding="utf-8")
            m = benchmark.load_manifest(mp)
            self.assertEqual(m["name"], "demo")
            self.assertEqual(len(m["samples"]), 2)
            self.assertEqual(m["samples"][0]["label"], "ai")
            self.assertEqual(m["samples"][0]["path"], str((d / "a.wav").resolve()))
            self.assertEqual(m["samples"][0]["group"], "直播")
            mp.write_text(json.dumps({"samples": [{"path": "a.wav", "label": "maybe"}]}), encoding="utf-8")
            with self.assertRaises(benchmark.BenchmarkError):
                benchmark.load_manifest(mp)
            mp.write_text(json.dumps({"samples": [{"path": "a.wav", "label": "ai"}, {"path": "a.wav", "label": "real"}]}), encoding="utf-8")
            with self.assertRaises(benchmark.BenchmarkError):
                benchmark.load_manifest(mp)
            mp.write_text("not-json", encoding="utf-8")
            with self.assertRaises(benchmark.BenchmarkError):
                benchmark.load_manifest(mp)
            with self.assertRaises(benchmark.BenchmarkError):
                benchmark.load_manifest(d / "missing.json")

    def test_load_csv(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "sub").mkdir()
            (d / "sub" / "x.wav").write_bytes(b"1")
            lp = d / "labels.csv"
            with lp.open("w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["path", "label", "group"])
                w.writerow(["sub/x.wav", "real", "室内"])
            m = benchmark.load_csv(d, lp)
            self.assertEqual(m["samples"][0]["path"], str((d / "sub" / "x.wav").resolve()))
            self.assertEqual(m["samples"][0]["label"], "real")
            self.assertEqual(m["samples"][0]["group"], "室内")
            bad = d / "bad.csv"
            bad.write_text("name,label\na,ai\n", encoding="utf-8")
            with self.assertRaises(benchmark.BenchmarkError):
                benchmark.load_csv(d, bad)


class TestBenchmarkRun(unittest.TestCase):
    def test_run_samples_with_fake_analyzer(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            src1 = d / "one.wav"; src1.write_bytes(b"1")
            src2 = d / "two.wav"; src2.write_bytes(b"2")
            src3 = d / "three.wav"; src3.write_bytes(b"3")
            manifest = {"name": "fake-test", "samples": [
                {"id": "S001", "path": str(src1), "rel_path": "one.wav", "label": "ai", "mode": "auto"},
                {"id": "S002", "path": str(src2), "rel_path": "two.wav", "label": "real", "mode": "song"},
                {"id": "S003", "path": str(src3), "rel_path": "three.wav", "label": "ai", "mode": "auto"},
                {"id": "S004", "path": str(d / "missing.wav"), "rel_path": "missing.wav", "label": "real", "mode": "auto"},
            ]}
            calls = []

            def fake_analyzer(source, workdir, filename, mode):
                calls.append((source.name, workdir.exists(), filename, mode))
                if source.name == "one.wav":
                    return {"score": {"p_ai": 91.0}, "verdict": {"key": "likely_ai", "label": "偏向 AI 假唱"},
                            "content": {"content_type": "speech"}, "audio": {"duration": 5.0},
                            "mechanical_feel": {"available": True, "applicable": True, "verdict": "natural", "score": 44.0}}
                if source.name == "two.wav":
                    return {"score": {"p_ai": 12.0}, "verdict": {"key": "natural", "label": "未检出明显 AI 痕迹"},
                            "content": {"content_type": "song"}, "audio": {"duration": 8.0}}
                raise RuntimeError("synthetic crash")

            jobs_dir = d / "jobs"
            report = benchmark.run_samples(manifest, jobs_dir, fake_analyzer, keep_workdirs=False)
            self.assertEqual(len(calls), 3)
            self.assertTrue(all(c[1] for c in calls))
            self.assertFalse(list(jobs_dir.iterdir()), "workdirs should be removed by default")
            self.assertEqual(report["schema"], benchmark.BENCH_SCHEMA)
            self.assertEqual(report["metrics"]["counts"], {
                "total": 4, "errors": 2, "unscorable": 0,
                "ai_total": 2, "real_total": 2, "ai_scored": 1, "real_scored": 1,
            })
            self.assertEqual(report["samples"][0]["p_ai"], 91.0)
            self.assertEqual(report["samples"][0]["modules"]["mechanical_feel"]["verdict"], "natural")
            self.assertEqual(report["samples"][2]["status"], "error")
            self.assertIn("synthetic crash", report["samples"][2]["error"])
            self.assertEqual(report["samples"][3]["error"][:5], "文件不存在")
            self.assertEqual(report["metrics"]["thresholds"][0]["tp"], 1)
            self.assertEqual(report["metrics"]["thresholds"][0]["tn"], 1)
            md = benchmark.report_markdown(report)
            self.assertIn("可复现评测报告", md)
            self.assertIn("样本少于 20 条", md)
            self.assertIn("S003", md)
            self.assertIn("synthetic crash", md)
            self.assertIn("不替代", md)

    def test_keep_workdirs(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            s = d / "a.wav"; s.write_bytes(b"1")
            manifest = {"name": "keep", "samples": [{"id": "S001", "path": str(s), "rel_path": "a.wav", "label": "ai", "mode": "auto"}]}
            jobs_dir = d / "jobs"
            def fake(source, workdir, filename, mode):
                (workdir / "result.json").write_text("{}", encoding="utf-8")
                return {"score": {"p_ai": 80.0}}
            benchmark.run_samples(manifest, jobs_dir, fake, keep_workdirs=True)
            self.assertEqual(len(list(jobs_dir.iterdir())), 1)


if __name__ == "__main__":
    unittest.main()