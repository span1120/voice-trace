"""v1.34 检测更新与自动更新核心逻辑单元测试（不联网、不改真实安装目录）。"""
from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core import updater


def _make_source_zip(path: Path, version: str = "1.35.0", wrapper: str = "VoiceTrace-v1.35.0") -> str:
    files = {
        "app.py": "# app v" + version + "\n",
        "lite_app.py": "# lite app v" + version + "\n",
        "requirements-lite.txt": "fastapi\n",
        "voice_trace_compute.py": "# compute\n",
        "VERSION": version + "\n",
        "core/config.py": f'APP_VERSION = "{version}"\n',
        "core/new_module.py": "VALUE = 1\n",
        "core/__pycache__/ignored.pyc": "junk",
        "static/index.html": "<html>new</html>\n",
        "static/app.js": "console.log('new');\n",
        "static/styles.css": "body{}\n",
        "scripts/helper.py": "print('ok')\n",
        "docs/guide.md": "# guide\n",
        "README.md": "readme new\n",
        "data/keep.txt": "should not be written\n",
        "models/evil.bin": "should not be written\n",
        "portable.json": '{"version":"evil"}',
        "tests/test_x.py": "should not be copied\n",
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            name = f"{wrapper}/{rel}" if wrapper else rel
            zf.writestr(name, content)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class VersionTests(unittest.TestCase):
    def test_normalize_and_compare(self):
        self.assertEqual(updater.normalize_version("v1.34.0"), "1.34.0")
        self.assertEqual(updater.normalize_version("VoiceTrace-v1.35.0"), "1.35.0")
        self.assertEqual(updater.normalize_version("1.9"), "1.9.0")
        self.assertEqual(updater.normalize_version("unknown"), "")
        self.assertEqual(updater.compare_versions("1.35.0", "1.34.9"), 1)
        self.assertEqual(updater.compare_versions("1.34.0", "v1.34.0"), 0)
        self.assertEqual(updater.compare_versions("1.33.9", "1.34.0"), -1)
        self.assertEqual(updater.compare_versions("1.100.0", "1.99.0"), 1)


class ReleaseParsingTests(unittest.TestCase):
    def test_pick_source_asset_and_sha_parse(self):
        sha = "a" * 64
        assets = [
            {"name": "VoiceTrace-OneClick-Setup.zip", "browser_download_url": "https://x/oneclick.zip", "size": 1},
            {"name": "VoiceTrace-v1.35.0-open-source.zip", "browser_download_url": "https://x/src.zip", "size": 2},
            {"name": "VoiceTrace-v1.35.0-open-source.zip.sha256", "browser_download_url": "https://x/src.zip.sha256", "size": 3},
        ]
        picked = updater.pick_source_asset(assets, "1.35.0")
        self.assertEqual(picked["name"], "VoiceTrace-v1.35.0-open-source.zip")
        self.assertEqual(picked["url"], "https://x/src.zip")
        body = f"| 文件 | 大小 | SHA-256 |\n|---|---|---|\n| VoiceTrace-v1.35.0-open-source.zip | 3,500,000 | `{sha}` |\n"
        rel = updater.parse_release_payload("gitee", {
            "tag_name": "v1.35.0", "name": "声鉴 VoiceTrace v1.35.0", "body": body,
            "html_url": "https://gitee.com/span98/voice-trace/releases/tag/v1.35.0", "assets": assets,
        })
        self.assertEqual(rel["version"], "1.35.0")
        self.assertEqual(rel["html_url"], "https://gitee.com/span98/voice-trace/releases/tag/v1.35.0")
        self.assertEqual(updater.parse_sha256_for_asset(body, picked["name"]), sha)
        h, note = updater.expected_sha_for_source(rel, picked)
        self.assertEqual(h, "https://x/src.zip.sha256")  # 同源 .sha256 附件优先，由调用方下载文本
        self.assertEqual(note, "sha256-asset")
        # 去掉 .sha256 附件后应回退到发行版正文表格哈希
        assets2 = [a for a in assets if not a["name"].endswith(".sha256")]
        rel2 = updater.parse_release_payload("gitee", {"tag_name": "v1.35.0", "body": body, "assets": assets2})
        self.assertEqual(updater.expected_sha_for_source(rel2, picked), (sha, "release-body"))
        # GitHub digest 字段
        rel3 = updater.parse_release_payload("github", {
            "tag_name": "v1.35.0", "assets": [{"name": "VoiceTrace-v1.35.0-open-source.zip", "browser_download_url": "https://g/src.zip", "digest": "sha256:" + sha}],
        })
        self.assertEqual(updater.expected_sha_for_source(rel3, rel3["assets"][0]), (sha, "release-digest"))

    def test_normalize_assets_variants(self):
        out = updater.normalize_assets([
            {"name": "a.zip", "browser_download_url": "https://x/a.zip", "size": "12"},
            {"browser_download_url": "https://x/b.zip"},
            {"name": "bad"},
        ])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["size"], 12)
        self.assertEqual(out[1]["name"], "b.zip")

    def test_github_api_rate_limit_falls_back_to_release_page(self):
        class _Resp:
            status_code = 200
            url = "https://github.com/span1120/voice-trace/releases/tag/v1.45.0"

        with mock.patch.object(updater, "_http_get_json", side_effect=updater.UpdateError("HTTP 403")), \
             mock.patch.object(updater.requests, "get", return_value=_Resp()) as get:
            rel = updater._fetch_release("github")
            self.assertEqual(rel["source"], "github")
            self.assertEqual(rel["tag"], "v1.45.0")
            self.assertEqual(rel["version"], "1.45.0")
            self.assertEqual(rel["html_url"], _Resp.url)
            self.assertTrue(get.call_args.args[0].endswith("/releases/latest"))
            asset = updater.pick_source_asset(rel["assets"], "1.45.0")
            self.assertEqual(asset["name"], "VoiceTrace-v1.45.0-open-source.zip")
            self.assertTrue(asset["url"].endswith("/releases/download/v1.45.0/VoiceTrace-v1.45.0-open-source.zip"))
            sha, note = updater.expected_sha_for_source(rel, asset)
            self.assertTrue(sha.endswith("/releases/download/v1.45.0/VoiceTrace-v1.45.0-open-source.zip.sha256"))
            self.assertEqual(note, "sha256-asset")

        class _NoTag:
            status_code = 200
            url = "https://github.com/span1120/voice-trace/releases"
        with mock.patch.object(updater, "_http_get_json", side_effect=updater.UpdateError("HTTP 403")), \
             mock.patch.object(updater.requests, "get", return_value=_NoTag()):
            with self.assertRaises(updater.UpdateError):
                updater._fetch_release("github")


class InstallModeTests(unittest.TestCase):
    def test_modes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertEqual(updater.detect_install_mode(root, public_mode=True)["mode"], "public")
            self.assertEqual(updater.detect_install_mode(root)["mode"], "unknown")
            _write(root / "app.py", "x")
            m = updater.detect_install_mode(root)
            self.assertEqual(m["mode"], "source")
            self.assertTrue(m["can_apply"])
            (root / ".git").mkdir()
            m = updater.detect_install_mode(root)
            self.assertEqual(m["mode"], "source_git")
            self.assertFalse(m["can_apply"])
            (root / "portable.json").write_text('{"version":"1.34.0"}', encoding="utf-8")
            _write(root / "声鉴VoiceTrace.exe", "exe")
            _write(root / "runtime" / "python" / "python.exe", "py")
            m = updater.detect_install_mode(root)
            self.assertEqual(m["mode"], "portable")
            self.assertTrue(m["can_apply"])
            self.assertTrue(m["auto_update_default"])
            self.assertEqual(m["restart"], "launcher")

    def test_detect_profile_and_restart_app_module(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root / "lite_app.py", "x")
            self.assertEqual(updater.detect_profile(root), "lite")
            _write(root / "app.py", "x")
            self.assertEqual(updater.detect_profile(root), "full")
            _write(root / "data" / "install_info.txt", "profile=lite\nport=8766\n")
            self.assertEqual(updater.detect_profile(root), "lite")
            script = updater._build_restart_script()
            self.assertIn("[string]$AppModule = 'app:app'", script)
            self.assertIn("'(lite_)?app:app'", script)
            self.assertIn("@('-m','uvicorn',$AppModule", script)
            self.assertIn("$env:VOICETRACE_PORT = \"$Port\"", script)


class SettingsTests(unittest.TestCase):
    def test_settings_toggle_only_for_installed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root / "app.py", "x")
            _write(root / "声鉴VoiceTrace.exe", "exe")
            _write(root / ".venv" / "Scripts" / "python.exe", "py")
            st = updater.load_settings(root)
            self.assertEqual(st["auto_update"], True)
            self.assertTrue(st["can_toggle_auto"])
            st2 = updater.save_settings(root, {"auto_update": False})
            self.assertEqual(st2["auto_update"], False)
            self.assertFalse(updater.auto_update_enabled(root))
            st3 = updater.save_settings(root, {"auto_update": True})
            self.assertTrue(st3["auto_update"])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root / "app.py", "x")
            (root / ".git").mkdir()
            st = updater.load_settings(root)
            self.assertFalse(st["auto_update"])
            self.assertFalse(st["can_toggle_auto"])
            st2 = updater.save_settings(root, {"auto_update": True})
            self.assertFalse(st2["auto_update"])


class ZipApplyTests(unittest.TestCase):
    def test_safe_extract_and_validate(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            z = td / "src.zip"
            _make_source_zip(z, "1.35.0")
            dest = td / "staging"
            sr = updater.safe_extract_source_zip(z, dest, "1.35.0")
            self.assertTrue((sr / "app.py").is_file())
            self.assertEqual(updater.validate_source_dir(sr, "1.35.0"), "1.35.0")
            with self.assertRaises(updater.UpdateError):
                updater.validate_source_dir(sr, "1.36.0")
            # 无顶层目录的扁平 zip 也支持
            z2 = td / "flat.zip"
            _make_source_zip(z2, "1.35.0", wrapper="")
            sr2 = updater.safe_extract_source_zip(z2, td / "staging2", "1.35.0")
            self.assertTrue((sr2 / "core" / "config.py").is_file())

    def test_reject_traversal_and_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            z = td / "evil.zip"
            with zipfile.ZipFile(z, "w") as zf:
                zf.writestr("../evil.txt", "bad")
                zf.writestr("app.py", "x")
            with self.assertRaises(updater.UpdateError):
                updater.safe_extract_source_zip(z, td / "stag", "1.35.0")
            self.assertFalse((td / "evil.txt").exists())
            z2 = td / "absolute.zip"
            with zipfile.ZipFile(z2, "w") as zf:
                zf.writestr("/etc/evil.txt", "bad")
            with self.assertRaises(updater.UpdateError):
                updater.safe_extract_source_zip(z2, td / "stag2", "1.35.0")
            z3 = td / "symlink.zip"
            with zipfile.ZipFile(z3, "w") as zf:
                zi = zipfile.ZipInfo("VoiceTrace/a.py")
                zi.external_attr = (0o120777 << 16)
                zf.writestr(zi, "/etc/passwd")
                zf.writestr("VoiceTrace/app.py", "x")
            with self.assertRaises(updater.UpdateError):
                updater.safe_extract_source_zip(z3, td / "stag3", "1.35.0")

    def test_apply_whitelist_and_backup(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            root = td / "install"
            _write(root / "app.py", "OLD APP")
            _write(root / "core" / "config.py", 'APP_VERSION = "1.34.0"\n')
            _write(root / "core" / "old_only.py", "keep me\n")
            _write(root / "static" / "index.html", "old html")
            _write(root / "static" / "app.js", "old js")
            _write(root / "static" / "styles.css", "old css")
            _write(root / "data" / "keep.txt", "user data")
            _write(root / "models" / "keep.bin", "weights")
            _write(root / "portable.json", '{"version":"1.34.0"}')
            z = td / "src.zip"
            _make_source_zip(z, "1.35.0")
            sr = updater.safe_extract_source_zip(z, td / "staging", "1.35.0")
            rels = updater.collect_update_files(sr)
            self.assertIn("app.py", rels)
            self.assertIn("lite_app.py", rels)
            self.assertIn("requirements-lite.txt", rels)
            self.assertIn("core/new_module.py", rels)
            self.assertIn("docs/guide.md", rels)
            self.assertNotIn("data/keep.txt", rels)
            self.assertNotIn("models/evil.bin", rels)
            self.assertNotIn("portable.json", rels)
            self.assertNotIn("tests/test_x.py", rels)
            self.assertFalse(any("__pycache__" in r or r.endswith(".pyc") for r in rels))
            backup = td / "backup"
            info = updater.apply_staged_source(sr, root, backup, "1.35.0")
            self.assertGreater(info["files"], 5)
            self.assertIn("1.35.0", (root / "app.py").read_text(encoding="utf-8"))
            self.assertIn("lite app v1.35.0", (root / "lite_app.py").read_text(encoding="utf-8"))
            self.assertIn('APP_VERSION = "1.35.0"', (root / "core" / "config.py").read_text(encoding="utf-8"))
            self.assertTrue((root / "docs" / "guide.md").is_file())
            # 旧文件不删除；受保护目录与元数据不被覆盖
            self.assertTrue((root / "core" / "old_only.py").is_file())
            self.assertEqual((root / "data" / "keep.txt").read_text(encoding="utf-8"), "user data")
            self.assertEqual((root / "models" / "keep.bin").read_text(encoding="utf-8"), "weights")
            self.assertIn('"1.34.0"', (root / "portable.json").read_text(encoding="utf-8"))
            # 备份包含被覆盖前的旧文件
            self.assertEqual((backup / "app.py").read_text(encoding="utf-8"), "OLD APP")
            self.assertEqual((backup / "static" / "app.js").read_text(encoding="utf-8"), "old js")

    def test_apply_rollback_on_failure(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            root = td / "install"
            _write(root / "app.py", "OLD APP")
            _write(root / "core" / "config.py", 'APP_VERSION = "1.34.0"\n')
            _write(root / "static" / "index.html", "old html")
            _write(root / "static" / "app.js", "old js")
            _write(root / "static" / "styles.css", "old css")
            z = td / "src.zip"
            _make_source_zip(z, "1.35.0")
            sr = updater.safe_extract_source_zip(z, td / "staging", "1.35.0")
            backup = td / "backup"
            calls = {"n": 0}
            real_replace = updater.os.replace

            def flaky_replace(src, dst):
                calls["n"] += 1
                if calls["n"] == 3:
                    raise OSError("simulated disk error")
                return real_replace(src, dst)

            with mock.patch("core.updater.os.replace", side_effect=flaky_replace):
                with self.assertRaises(updater.UpdateError):
                    updater.apply_staged_source(sr, root, backup, "1.35.0")
            # 前两个已覆盖文件必须回滚到旧内容
            self.assertEqual((root / "app.py").read_text(encoding="utf-8"), "OLD APP")
            self.assertIn('APP_VERSION = "1.34.0"', (root / "core" / "config.py").read_text(encoding="utf-8"))


    def test_apply_update_success_and_hash_mismatch(self):
        import shutil as _shutil
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            root = td / "install"
            _write(root / "app.py", "OLD APP")
            _write(root / "core" / "config.py", 'APP_VERSION = "1.34.0"\n')
            _write(root / "static" / "index.html", "old")
            _write(root / "static" / "app.js", "old")
            _write(root / "static" / "styles.css", "old")
            (root / "portable.json").write_text('{"version":"1.34.0"}', encoding="utf-8")
            _write(root / "声鉴VoiceTrace.exe", "exe")
            _write(root / "runtime" / "python" / "python.exe", "py")
            z = td / "VoiceTrace-v1.35.0-open-source.zip"
            sha = _make_source_zip(z, "1.35.0")
            release = {
                "source": "gitee", "tag": "v1.35.0", "version": "1.35.0",
                "title": "声鉴 VoiceTrace v1.35.0",
                "body": f"| VoiceTrace-v1.35.0-open-source.zip | 100 | `{sha}` |",
                "html_url": "https://gitee.com/span98/voice-trace/releases/tag/v1.35.0",
                "published_at": "2026-12-29T00:00:00+08:00",
                "assets": [{"source": "x", "name": "VoiceTrace-v1.35.0-open-source.zip", "url": "https://x/src.zip", "size": z.stat().st_size, "digest": ""}],
                "prerelease": False,
            }
            bad_rel = dict(release)
            bad_rel["body"] = "| VoiceTrace-v1.35.0-open-source.zip | 100 | `" + ("0" * 64) + "` |"

            def fetch_bad(source, timeout=6.0):
                if source == "gitee":
                    return dict(bad_rel)
                raise updater.UpdateError("github unavailable")

            def fetch_good(source, timeout=6.0):
                if source == "gitee":
                    return dict(release)
                raise updater.UpdateError("github unavailable")

            def fake_download(url, dest, timeout=30.0, progress=None):
                Path(dest).parent.mkdir(parents=True, exist_ok=True)
                _shutil.copy2(z, dest)
                if progress:
                    progress(Path(dest).stat().st_size, Path(dest).stat().st_size)
                return Path(dest)

            updater.reset_memory_cache()
            with mock.patch("core.updater._fetch_release", side_effect=fetch_bad), \
                 mock.patch("core.updater._download_file", side_effect=fake_download), \
                 mock.patch("core.updater.schedule_restart_helper", return_value={"spawned": True, "helper_pid": 123, "message": "restart"}):
                # 哈希不匹配时拒绝覆盖
                with self.assertRaises(updater.UpdateError):
                    updater.apply_update(root, "1.34.0", 8765, "1.35.0", "manual", True)
                self.assertEqual((root / "app.py").read_text(encoding="utf-8"), "OLD APP")
                # 正确哈希并通过版本校验
                updater.reset_memory_cache()
                with mock.patch("core.updater._fetch_release", side_effect=fetch_good):
                    res = updater.apply_update(root, "1.34.0", 8765, "1.35.0", "manual", True)
                self.assertTrue(res["ok"])
                self.assertEqual(res["installed_version"], "1.35.0")
                self.assertTrue(res["hash_verified"])
                self.assertTrue(res["restarting"])
                self.assertIn("1.35.0", (root / "app.py").read_text(encoding="utf-8"))
                state = updater._read_json(root / "data" / "update_state.json", {})
                self.assertEqual(state["last_applied"], "1.35.0")
                self.assertEqual(state["previous_version"], "1.34.0")
                self.assertEqual(state["hash_verified"], True)
                st = updater.status(root, "1.34.0")
                self.assertTrue(st["settings"]["auto_update"])


class RestartHelperTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows restart helper test")
    def test_restart_helper_spawn_flags(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root / "app.py", "x")
            fake_proc = mock.Mock(pid=4321)
            with mock.patch("core.updater.subprocess.Popen", return_value=fake_proc) as popen:
                out = updater.schedule_restart_helper(root, port=8899, mode={"mode": "source", "can_apply": True}, old_pid=99)
            self.assertTrue(out["spawned"])
            self.assertTrue((root / "data" / "_restart_after_update.ps1").is_file())
            args, kwargs = popen.call_args
            cmd = args[0]
            self.assertIn("-File", cmd)
            self.assertIn("8899", cmd)
            self.assertIn("-Mode", cmd)
            self.assertNotIn("-ExePath", cmd)  # 空启动器路径不应传入
            self.assertEqual(cmd[cmd.index("-AppModule") + 1], "app:app")
            flags = kwargs.get("creationflags", 0)
            self.assertTrue(flags & updater.subprocess.CREATE_NO_WINDOW)
            if hasattr(updater.subprocess, "DETACHED_PROCESS"):
                self.assertFalse(flags & updater.subprocess.DETACHED_PROCESS)

    @unittest.skipUnless(os.name == "nt", "Windows restart helper test")
    def test_restart_helper_passes_lite_module(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root / "lite_app.py", "x")
            _write(root / "app.py", "x")
            _write(root / "data" / "install_info.txt", "profile=lite\n")
            fake_proc = mock.Mock(pid=4322)
            with mock.patch("core.updater.subprocess.Popen", return_value=fake_proc) as popen:
                out = updater.schedule_restart_helper(root, port=8766, mode={"mode": "source", "can_apply": True}, old_pid=99)
            self.assertTrue(out["spawned"])
            cmd = popen.call_args.args[0]
            self.assertEqual(cmd[cmd.index("-AppModule") + 1], "lite_app:app")


if __name__ == "__main__":
    unittest.main()