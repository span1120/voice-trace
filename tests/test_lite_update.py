"""v1.45 极速版在线更新 / 自动更新 API 单元测试（不联网、不改真实安装目录）。"""
from __future__ import annotations

import unittest
from unittest import mock

from fastapi.testclient import TestClient

import lite_app
from core import updater


class LiteUpdateApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(lite_app.app, base_url="http://127.0.0.1:8766")

    def test_status_and_check_routes_delegate_to_updater(self):
        st = {
            "current_version": "1.45.0",
            "latest_version": "1.45.0",
            "available": False,
            "install": {"mode": "installed", "label": "本机安装版", "can_apply": True},
        }
        with mock.patch.object(lite_app.vt_updater, "status", return_value=st) as m:
            r = self.client.get("/api/update/status")
            self.assertEqual(r.status_code, 200)
            self.assertFalse(r.json()["available"])
            m.assert_called_once_with(lite_app.ROOT, lite_app.APP_VERSION)
        chk = dict(st, ok=True, checked_at=1)
        with mock.patch.object(lite_app.vt_updater, "check_for_update", return_value=chk) as m:
            r = self.client.post("/api/update/check")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["latest_version"], "1.45.0")
            m.assert_called_once_with(lite_app.ROOT, lite_app.APP_VERSION, force=True)

    def test_apply_one_click_passes_port_and_version(self):
        res = {"ok": True, "installed_version": "1.45.0", "restarting": True}
        with mock.patch.object(lite_app, "_system_idle_for_update", return_value=True), \
             mock.patch.object(lite_app.vt_updater, "apply_update", return_value=res) as m:
            r = self.client.post("/api/update/apply", json={"version": "1.45.0"})
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.json()["restarting"])
            args = m.call_args.args
            self.assertEqual(args[0], lite_app.ROOT)
            self.assertEqual(args[1], lite_app.APP_VERSION)
            self.assertEqual(args[2], 8766)
            self.assertEqual(args[3], "1.45.0")
            self.assertEqual(args[4], "manual")
            self.assertTrue(args[5])

    def test_apply_blocks_while_busy(self):
        with mock.patch.object(lite_app, "_system_idle_for_update", return_value=False), \
             mock.patch.object(lite_app.vt_updater, "apply_update") as m:
            r = self.client.post("/api/update/apply", json={"version": "1.45.0"})
            self.assertEqual(r.status_code, 409)
            self.assertIn("实时检测", r.json()["detail"])
            m.assert_not_called()

    def test_apply_maps_update_error_to_400(self):
        with mock.patch.object(lite_app, "_system_idle_for_update", return_value=True), \
             mock.patch.object(lite_app.vt_updater, "apply_update", side_effect=updater.UpdateError("SHA-256 校验失败")):
            r = self.client.post("/api/update/apply", json={"version": "1.45.0"})
            self.assertEqual(r.status_code, 400)
            self.assertIn("SHA-256", r.json()["detail"])

    def test_settings_delegate(self):
        with mock.patch.object(lite_app.vt_updater, "save_settings", return_value={"auto_update": False}) as save, \
             mock.patch.object(lite_app.vt_updater, "detect_install_mode", return_value={"mode": "installed"}) as det:
            r = self.client.post("/api/update/settings", json={"auto_update": False})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["settings"], {"auto_update": False})
            save.assert_called_once_with(lite_app.ROOT, {"auto_update": False})
            det.assert_called_once_with(lite_app.ROOT)


class LiteUpdateIdleTests(unittest.TestCase):
    def test_idle_tracks_upload_jobs_and_live_detection(self):
        with mock.patch.dict(lite_app._jobs, {"j1": {"status": "running"}}, clear=True):
            self.assertFalse(lite_app._system_idle_for_update())
        with mock.patch.dict(lite_app._jobs, {"j2": {"status": "done"}}, clear=True), \
             mock.patch.object(lite_app, "_LIVE_WS_COUNT", 0):
            self.assertTrue(lite_app._system_idle_for_update())
        with mock.patch.object(lite_app, "_LIVE_WS_COUNT", 2):
            self.assertFalse(lite_app._system_idle_for_update())


if __name__ == "__main__":
    unittest.main()
