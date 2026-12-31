# -*- coding: utf-8 -*-
"""v1.49.0 计算模式（混合 / CPU / 显卡）共享逻辑与接口单测。"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import lite_app
from core import compute_device, device_prefs


class FakeManager:
    def __init__(self, *, gpu=True, fail_on_gpu=False):
        self.cuda_available = gpu
        self.mps_available = False
        self.gpu_name = "NVIDIA GeForce RTX 5070 Ti" if gpu else "CPU"
        self.gpu_vram_mb = 16384 if gpu else 0
        self.device = "cuda" if gpu else "cpu"
        self.errors = {}
        self.fail_on_gpu = fail_on_gpu
        self.loaded = []
        self.set_calls = []

    def set_device(self, target):
        self.set_calls.append(target)
        self.device = target

    def available(self, name):
        self.loaded.append(name)
        if self.device != "cpu" and self.fail_on_gpu:
            self.errors[name] = "CUDA out of memory"
            return False
        return True


class DevicePrefsTests(unittest.TestCase):
    def test_canonical(self):
        for raw in ("", "auto", "hybrid", "自动", "混合", "混合模式", "  hybrid "):
            self.assertEqual(device_prefs.canonical_device_pref(raw), "hybrid")
        self.assertEqual(device_prefs.canonical_device_pref("CPU"), "cpu")
        for raw in ("gpu", "显卡", "CUDA", "mps"):
            self.assertEqual(device_prefs.canonical_device_pref(raw), "gpu")
        with self.assertRaises(ValueError):
            device_prefs.canonical_device_pref("tpu")

    def test_save_then_read_prefers_new_file(self):
        with tempfile.TemporaryDirectory() as td:
            new_p = Path(td) / "device_settings.json"
            legacy_p = Path(td) / "lite_settings.json"
            with mock.patch.object(device_prefs, "SETTINGS_PATH", new_p), \
                 mock.patch.object(device_prefs, "LEGACY_SETTINGS_PATH", legacy_p):
                self.assertEqual(device_prefs.read_device_pref(), "hybrid")
                legacy_p.write_text('{"device": "cpu"}', encoding="utf-8")
                self.assertEqual(device_prefs.read_device_pref(), "cpu")
                device_prefs.save_device_pref("gpu")
                self.assertEqual(device_prefs.read_device_pref(), "gpu")
                self.assertIn('"gpu"', new_p.read_text(encoding="utf-8"))
                device_prefs.save_device_pref("混合")
                self.assertEqual(device_prefs.read_device_pref(), "hybrid")


class ComputeDeviceTests(unittest.TestCase):
    def test_compute_labels(self):
        gpu = FakeManager()
        self.assertEqual(compute_device.short_gpu_name(gpu), "RTX 5070 Ti")
        self.assertEqual(compute_device.compute_label(gpu, "hybrid"), "混合 · RTX 5070 Ti + CPU")
        self.assertEqual(compute_device.compute_label(gpu, "gpu"), "显卡 · RTX 5070 Ti")
        self.assertEqual(compute_device.compute_label(gpu, "cpu"), "CPU")
        cpu = FakeManager(gpu=False)
        self.assertEqual(compute_device.compute_label(cpu, "hybrid"), "混合 · 仅 CPU")
        self.assertEqual(compute_device.compute_label(cpu, "gpu"), "显卡（不可用）")

    def test_payload_and_options(self):
        gpu = FakeManager()
        p = compute_device.device_payload(gpu, "hybrid", version="1.49.0")
        self.assertEqual(p["version"], "1.49.0")
        self.assertEqual(p["device_pref"], "hybrid")
        self.assertEqual(p["device"], "cuda")
        self.assertEqual(p["gpu_hardware"], "NVIDIA GeForce RTX 5070 Ti")
        self.assertTrue(p["gpu_available"])
        opts = {o["key"]: o for o in p["device_options"]}
        self.assertEqual(list(opts), ["hybrid", "cpu", "gpu"])
        self.assertTrue(opts["gpu"]["available"])
        cpu = FakeManager(gpu=False)
        opts2 = {o["key"]: o for o in compute_device.device_options(cpu)}
        self.assertFalse(opts2["gpu"]["available"])
        self.assertIn("当前无显卡", opts2["hybrid"]["label"])

    def test_remote_payload(self):
        p = compute_device.device_payload(FakeManager(), "hybrid", remote=True, remote_label="远程算力")
        self.assertTrue(p["remote"])
        self.assertEqual(p["device_pref"], "remote")
        self.assertEqual(p["compute_label"], "远程算力")
        self.assertEqual(p["device_options"], [])

    def test_switch_hybrid_success_saves_pref(self):
        gpu = FakeManager()
        with mock.patch.object(compute_device.device_utils, "resolve_device", return_value="cuda"), \
             mock.patch.object(device_prefs, "save_device_pref") as save:
            res = compute_device.switch_device(gpu, "hybrid", version="1.49.0")
        self.assertTrue(res["ok"])
        self.assertEqual(res["device_pref"], "hybrid")
        self.assertEqual(res["device"], "cuda")
        self.assertEqual(gpu.loaded, ["aasist4", "spectra"])
        save.assert_called_once_with("hybrid")

    def test_switch_gpu_without_hardware_raises(self):
        cpu = FakeManager(gpu=False)
        with self.assertRaises(ValueError) as cm:
            compute_device.switch_device(cpu, "gpu")
        self.assertIn("没有可用的显卡", str(cm.exception))

    def test_switch_cpu_resets(self):
        gpu = FakeManager()
        before = mock.Mock()
        after = mock.Mock()
        with mock.patch.object(device_prefs, "save_device_pref") as save:
            res = compute_device.switch_device(gpu, "cpu", before_reload=before, after_switch=after)
        self.assertTrue(res["ok"])
        self.assertEqual(gpu.device, "cpu")
        self.assertEqual(res["compute_label"], "CPU")
        before.assert_called_once()
        after.assert_called_once()
        save.assert_called_once_with("cpu")

    def test_switch_gpu_load_failure_falls_back_to_cpu(self):
        gpu = FakeManager(gpu=True, fail_on_gpu=True)
        after = mock.Mock()
        with mock.patch.object(compute_device.device_utils, "resolve_device", return_value="cuda"), \
             mock.patch.object(device_prefs, "save_device_pref") as save:
            res = compute_device.switch_device(gpu, "gpu", after_switch=after, version="1.49.0")
        self.assertFalse(res["ok"])
        self.assertIn("自动回退 CPU", res["warning"])
        self.assertEqual(res["device_pref"], "cpu")
        self.assertEqual(res["device"], "cpu")
        self.assertEqual(res["compute_label"], "CPU")
        self.assertEqual(gpu.device, "cpu")
        self.assertEqual(gpu.set_calls, ["cuda", "cpu"])
        save.assert_called_once_with("cpu")
        after.assert_called_once()


class ComputeApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(lite_app.app, base_url="http://127.0.0.1:8766")
        self.fake = FakeManager()
        self._orig_manager = lite_app.manager
        self._orig_pref = lite_app._device_pref
        lite_app.manager = self.fake
        lite_app._device_pref = "hybrid"

    def tearDown(self):
        lite_app.manager = self._orig_manager
        lite_app._device_pref = self._orig_pref

    def test_get_compute_payload(self):
        with mock.patch.object(lite_app, "APP_VERSION", "1.49.0"):
            r = self.client.get("/api/compute")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["version"], "1.49.0")
        self.assertEqual(d["device_pref"], "hybrid")
        self.assertEqual(d["compute_label"], "混合 · RTX 5070 Ti + CPU")
        self.assertTrue(d["gpu_available"])
        self.assertEqual([o["key"] for o in d["device_options"]], ["hybrid", "cpu", "gpu"])

    def test_post_compute_invalid(self):
        r = self.client.post("/api/compute", json={"device": "tpu"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("未知的计算设备选项", r.json()["detail"])

    def test_post_compute_accepts_mode_alias_and_calls_switch(self):
        fake_res = {"ok": True, "warning": "", "device_pref": "cpu", "compute_label": "CPU"}
        with mock.patch.object(lite_app, "_switch_device_pref", return_value=fake_res) as sw:
            r = self.client.post("/api/compute", json={"mode": "自动"})
        self.assertEqual(r.status_code, 200)
        sw.assert_called_once_with("hybrid")
        self.assertEqual(r.json()["device_pref"], "cpu")

    def test_post_compute_maps_value_error_to_400(self):
        with mock.patch.object(lite_app, "_switch_device_pref", side_effect=ValueError("没有可用的显卡")):
            r = self.client.post("/api/compute", json={"device": "gpu"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("没有可用的显卡", r.json()["detail"])


if __name__ == "__main__":
    unittest.main()
