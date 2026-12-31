"""按应用监听声音（core.app_audio）纯逻辑单元测试。"""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

from core import app_audio


class SupportedTests(unittest.TestCase):
    def test_supported_returns_tuple(self):
        ok, reason = app_audio.supported()
        self.assertIsInstance(ok, bool)
        self.assertIsInstance(reason, str)
        if not ok:
            self.assertTrue(reason)

    @unittest.skipUnless(os.name == "nt", "Windows 专用")
    def test_old_windows_build_is_rejected(self):
        with mock.patch.object(app_audio, "_windows_build", return_value=19041):
            ok, reason = app_audio.supported()
        self.assertFalse(ok)
        self.assertIn("19041", reason)

    def test_new_windows_build_is_accepted(self):
        with mock.patch.object(app_audio, "_is_windows", return_value=True), mock.patch.object(
            app_audio, "_windows_build", return_value=app_audio._MIN_BUILD
        ):
            ok, reason = app_audio.supported()
        self.assertTrue(ok)
        self.assertEqual(reason, "")


class ParseOptionTests(unittest.TestCase):
    def test_parse_valid_option(self):
        pid, label = app_audio.parse_app_option("app:1234|QQ%E9%9F%B3%E4%B9%90")
        self.assertEqual(pid, 1234)
        self.assertEqual(label, "QQ音乐")

    def test_parse_label_with_pipe(self):
        pid, label = app_audio.parse_app_option("app:88|A|B")
        self.assertEqual(pid, 88)
        self.assertEqual(label, "A|B")

    def test_parse_invalid_values(self):
        for raw in ("", "default", "mic:abc", "app:", "app:abc|x", "app:-5|x", None):
            pid, label = app_audio.parse_app_option(raw)  # type: ignore[arg-type]
            self.assertEqual(pid, 0)


class ListAppsTests(unittest.TestCase):
    def test_unsupported_returns_empty(self):
        with mock.patch.object(app_audio, "supported", return_value=(False, "仅支持 Windows 11")):
            data = app_audio.list_audio_apps()
        self.assertEqual(data, {"supported": False, "reason": "仅支持 Windows 11", "apps": []})

    def test_merges_sessions_and_windows(self):
        self_pid = os.getpid()
        sessions = [
            (101, 1),      # QQ 正在发声，有窗口标题
            (102, 0),      # 音乐 空闲会话
            (101, 0),      # 同 PID 重复会话，应取最活跃状态 1
            (self_pid, 1),  # 自身进程应排除
            (103, 1),      # audiodg 应排除
            (0, 1),        # 非法 PID 应排除
        ]
        windows = {
            101: "QQ - 群聊",
            102: "",
            201: "记事本 - 歌词.txt",
            202: "设置",           # SystemSettings 应排除
            203: "设置",           # ApplicationFrameHost 应排除
            self_pid: "本程序",
        }
        names = {
            101: "QQ.exe",
            102: "Music.exe",
            103: "audiodg.exe",
            201: "Notepad.exe",
            202: "SystemSettings.exe",
            203: "ApplicationFrameHost.exe",
            self_pid: "python.exe",
        }
        with mock.patch.object(app_audio, "supported", return_value=(True, "")), mock.patch.object(
            app_audio, "_open_default_render_sessions", return_value=sessions
        ), mock.patch.object(app_audio, "_visible_windows", return_value=windows), mock.patch.object(
            app_audio, "_process_name", side_effect=lambda pid: names.get(pid, "")
        ), mock.patch.object(app_audio, "_windows_build", return_value=26200):
            data = app_audio.list_audio_apps()

        self.assertTrue(data["supported"])
        apps = data["apps"]
        self.assertEqual([a["pid"] for a in apps], [101, 102, 201])
        self.assertEqual(apps[0]["state"], "active")
        self.assertTrue(apps[0]["active"])
        self.assertEqual(apps[0]["label"], "QQ - 群聊")
        self.assertEqual(apps[0]["name"], "QQ")
        self.assertEqual(apps[1]["state"], "inactive")
        self.assertEqual(apps[1]["label"], "Music")
        self.assertFalse(apps[1]["has_session"] is False)
        self.assertEqual(apps[2]["state"], "window")
        self.assertEqual(apps[2]["label"], "记事本 - 歌词.txt")
        self.assertFalse(apps[2]["has_session"])
        for a in apps:
            self.assertTrue({"pid", "name", "exe", "title", "label", "state", "active", "has_session"} <= set(a))


class StreamLookupTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows 专用")
    def test_pid_exists_self(self):
        self.assertTrue(app_audio._pid_exists(os.getpid()))

    def test_pid_exists_bogus(self):
        self.assertFalse(app_audio._pid_exists(0))
        self.assertFalse(app_audio._pid_exists(-1))


if __name__ == "__main__":
    unittest.main()
