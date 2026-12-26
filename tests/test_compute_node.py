"""算力接入 v1.18：配置、结果改写、独立算力节点 HTTP API 的无 GPU 单元测试。"""
from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

from core import compute_config as cc
from core.compute_client import (
    ComputeClientError,
    RemoteComputeClient,
    rewrite_remote_result,
    rewrite_remote_same_result,
)
from core.compute_node import create_node_app, resolve_api_key


class ComputeConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "compute_settings.json"
        self.patch = mock.patch.object(cc, "SETTINGS_PATH", self.path)
        self.patch.start()
        self.env = mock.patch.dict(os.environ, {}, clear=False)
        self.env.start()
        for k in (cc.ENV_MODE, cc.ENV_URL, cc.ENV_KEY):
            os.environ.pop(k, None)

    def tearDown(self):
        self.env.stop()
        self.patch.stop()
        self.tmp.cleanup()

    def test_url_validation_and_normalization(self):
        self.assertEqual(cc.normalize_api_url(" http://192.168.1.10:8766/ "), "http://192.168.1.10:8766")
        self.assertEqual(cc.normalize_api_url("https://example.com/vt/"), "https://example.com/vt")
        for bad in ("ftp://a.com", "http://", "http://u:p@host:1", "http://host:8766?x=1", "http://host:8766#a", "http://host:99999", "http://a b"):
            with self.assertRaises(cc.ComputeSettingsError, msg=bad):
                cc.normalize_api_url(bad)

    def test_default_local_and_remote_requires_url_and_key(self):
        s = cc.public_settings()
        self.assertEqual(s["mode"], "local")
        self.assertFalse(s["has_key"])
        with self.assertRaises(cc.ComputeSettingsError):
            cc.update_settings({"mode": "remote", "api_url": "", "api_key": "k"})
        with self.assertRaises(cc.ComputeSettingsError):
            cc.update_settings({"mode": "remote", "api_url": "http://127.0.0.1:8766", "api_key": ""})
        pub = cc.update_settings({"mode": "remote", "api_url": "http://127.0.0.1:8766/", "api_key": "vtc_secret_1234"})
        self.assertEqual(pub["mode"], "remote")
        self.assertTrue(pub["has_key"])
        self.assertEqual(pub["api_url"], "http://127.0.0.1:8766")
        self.assertNotIn("vtc_secret_1234", json.dumps(pub))
        self.assertTrue(pub["key_hint"].endswith("1234"))
        # 留空保持 Key；清除 Key 后不能继续远程
        pub2 = cc.update_settings({"mode": "remote", "api_url": "http://127.0.0.1:8766", "api_key": ""})
        self.assertTrue(pub2["has_key"])
        self.assertEqual(cc.load_settings()["api_key"], "vtc_secret_1234")
        with self.assertRaises(cc.ComputeSettingsError):
            cc.update_settings({"mode": "remote", "clear_key": True})
        pub3 = cc.update_settings({"mode": "local", "clear_key": True})
        self.assertEqual(pub3["mode"], "local")
        self.assertFalse(pub3["has_key"])

    def test_env_override_locks_fields(self):
        os.environ[cc.ENV_MODE] = "remote"
        os.environ[cc.ENV_URL] = "http://10.0.0.2:8766"
        os.environ[cc.ENV_KEY] = "envkey"
        s = cc.load_settings()
        self.assertEqual(s["mode"], "remote")
        self.assertEqual(s["api_url"], "http://10.0.0.2:8766")
        self.assertEqual(s["api_key"], "envkey")
        pub = cc.public_settings()
        self.assertTrue(pub["protected"])
        with self.assertRaises(cc.ComputeSettingsError):
            cc.update_settings({"mode": "local"})
        with self.assertRaises(cc.ComputeSettingsError):
            cc.update_settings({"api_url": "http://other:1"})
        with self.assertRaises(cc.ComputeSettingsError):
            cc.update_settings({"api_key": "newkey"})
        # 同值是允许的（不改变被锁字段）
        cc.update_settings({"mode": "remote", "api_url": "http://10.0.0.2:8766", "api_key": ""})
        self.assertEqual(cc.load_settings()["api_key"], "envkey")


class RewriteTests(unittest.TestCase):
    def test_rewrite_file_result_urls_and_job_id(self):
        src = {
            "job_id": "abcdef123456",
            "audio_url": "/api/jobs/abcdef123456/audio",
            "av_sync": {"plot_url": "/api/jobs/abcdef123456/av_sync.png"},
            "evidence_clips": {"groups": [{"video_url": "/api/jobs/abcdef123456/evidence-clip?kind=video&start=1&end=5"}]},
            "nested": ["x", 1, None, True],
        }
        out = rewrite_remote_result(src, "abcdef123456", "local0000001")
        self.assertEqual(out["job_id"], "local0000001")
        self.assertEqual(out["audio_url"], "/api/jobs/local0000001/audio")
        self.assertEqual(out["av_sync"]["plot_url"], "/api/jobs/local0000001/av_sync.png")
        self.assertIn("/api/jobs/local0000001/evidence-clip", out["evidence_clips"]["groups"][0]["video_url"])
        self.assertEqual(src["job_id"], "abcdef123456")  # 原对象不变
        self.assertEqual(out["nested"], ["x", 1, None, True])

    def test_rewrite_same_song_id(self):
        src = {"id": "aaa111bbb222", "files": {"a": {"src": "/api/same-song/aaa111bbb222/media/a"}}}
        out = rewrite_remote_same_result(src, "aaa111bbb222", "ccc333ddd444")
        self.assertEqual(out["id"], "ccc333ddd444")
        self.assertEqual(out["files"]["a"]["src"], "/api/same-song/ccc333ddd444/media/a")


# --------------------------------------------------------------------------- #
# 真实 HTTP 测试：注入假 runner / 假 manager，不加载 GPU 模型
# --------------------------------------------------------------------------- #
class _FakeManager:
    device = "cuda"
    gpu_name = "Fake RTX 4090"

    def status(self):
        return {
            "device": "cuda", "gpu": self.gpu_name,
            "loaded": ["aasist4", "spectra"],
            "files_ready": {"aasist4": True, "spectra": True, "audioset": True, "wavlm_sv": True},
            "errors": {}, "load_seconds": {},
        }

    def vram_info(self):
        return {"allocated_mb": 1024.0, "total_mb": 24564.0}


_GATE = threading.Event()


def _fake_file_runner(source, workdir, filename, mode, emit, job_id, file_size):
    data = Path(source).read_bytes()
    emit({"type": "progress", "stage": "prepare", "pct": 10, "label": "假引擎开始"})
    if b"BLOCK" in data:
        _GATE.wait(timeout=8)
    if b"FAIL" in data:
        raise RuntimeError("fake boom")
    (Path(workdir) / "spectrogram.png").write_bytes(b"\x89PNG\r\n\x1a\nfake-image-bytes")
    emit({"type": "progress", "stage": "done", "pct": 99, "label": "假引擎收尾"})
    return {
        "job_id": job_id,
        "verdict": {"key": "real_high", "label": "假结果：高度倾向真实", "tone": "real"},
        "filename": filename,
        "spectrogram_ok": True,
        "evidence_clips": {"version": 2, "groups": [{
            "id": "G1",
            "video_url": f"/api/jobs/{job_id}/evidence-clip?kind=video&start=1.0&end=5.0",
        }]},
        "meta": {"mode": mode, "size": file_size},
    }


def _fake_same_runner(st, emit):
    emit({"type": "progress", "stage": "compare", "pct": 60, "label": "假同曲比较"})
    return {
        "id": st["id"],
        "verdict": {"key": "different", "label": "假同曲结果", "tone": "real"},
        "reproduction_score": 17.5,
        "files": {"a": {"filename": st["filename_a"]}, "b": {"filename": st["filename_b"]}},
        "evidence": f"/api/same-song/{st['id']}/media/a",
    }


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class ComputeNodeApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import uvicorn
        cls.tmp = tempfile.TemporaryDirectory()
        cls.key = "vtc_unit_test_key"
        cls.node_name = "UnitTest-Node"
        cls.app = create_node_app(
            api_key=cls.key,
            data_dir=cls.tmp.name,
            node_name=cls.node_name,
            manager=_FakeManager(),
            file_runner=_fake_file_runner,
            same_song_runner=_fake_same_runner,
            enable_warmup=False,
            max_queue=2,
            retention_hours=0.05,
        )
        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}"
        config = uvicorn.Config(cls.app, host="127.0.0.1", port=cls.port, log_level="warning", access_log=False)
        cls.server = uvicorn.Server(config)
        cls.thread = threading.Thread(target=cls.server.run, daemon=True, name="vt-node-test")
        cls.thread.start()
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                r = requests.get(cls.base + "/healthz", timeout=0.5)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)
        else:
            raise RuntimeError("测试节点未能启动")

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=8)
        cls.tmp.cleanup()

    def setUp(self):
        _GATE.clear()

    def _headers(self, key=None):
        return {"Authorization": f"Bearer {key or self.key}"}

    def _submit(self, content=b"hello audio", filename="sample.wav", mode="auto", headers=None):
        return requests.post(
            self.base + "/api/v1/compute/jobs",
            headers=headers or self._headers(),
            data={"mode": mode},
            files={"file": (filename, content, "application/octet-stream")},
            timeout=10,
        )

    def _wait(self, path, headers=None, timeout=8.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            r = requests.get(self.base + path, headers=headers or self._headers(), timeout=5)
            self.assertEqual(r.status_code, 200, r.text)
            last = r.json()
            if last.get("status") in ("done", "error"):
                return last
            time.sleep(0.05)
        self.fail(f"timeout waiting {path}: {last}")

    def test_health_and_auth(self):
        r = requests.get(self.base + "/healthz", timeout=5)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json().get("service"), "voicetrace-compute-node")
        r = requests.get(self.base + "/api/v1/compute/health", timeout=5)
        self.assertEqual(r.status_code, 401)
        r = requests.get(self.base + "/api/v1/compute/health", headers=self._headers("wrong"), timeout=5)
        self.assertEqual(r.status_code, 401)
        r = requests.get(self.base + "/api/v1/compute/jobs/abcdef123456", timeout=5)
        self.assertEqual(r.status_code, 401)
        r = requests.get(self.base + "/api/v1/compute/health", headers=self._headers(), timeout=5)
        self.assertEqual(r.status_code, 200)
        h = r.json()
        self.assertEqual(h["node_name"], self.node_name)
        self.assertEqual(h["gpu"], "Fake RTX 4090")
        self.assertTrue(h["ready"])
        self.assertTrue(h["capabilities"]["file_analysis"])
        self.assertTrue(h["capabilities"]["same_song"])
        self.assertFalse(h["capabilities"]["realtime_mic"])
        self.assertIn("aasist4", h["models"]["loaded"])
        self.assertNotIn("path", json.dumps(h["vision"], ensure_ascii=False))
        self.assertEqual(h["queue"]["max_queue"], 2)

    def test_job_lifecycle_artifacts_and_cleanup(self):
        r = self._submit(b"hello audio", filename="我的 录音.wav", mode="song")
        self.assertEqual(r.status_code, 200, r.text)
        sub = r.json()
        job_id = sub["job_id"]
        self.assertEqual(sub["status"], "queued")
        self.assertEqual(sub["node_name"], self.node_name)
        st = self._wait(f"/api/v1/compute/jobs/{job_id}")
        self.assertEqual(st["status"], "done")
        self.assertEqual(st["node_name"], self.node_name)
        self.assertEqual(st["artifact_names"], ["spectrogram.png"])
        self.assertTrue(any(ev.get("type") == "progress" and ev.get("pct") == 10 for ev in st["events"]))
        r = requests.get(self.base + f"/api/v1/compute/jobs/{job_id}/result", headers=self._headers(), timeout=5)
        self.assertEqual(r.status_code, 200)
        res = r.json()
        self.assertEqual(res["job_id"], job_id)
        self.assertEqual(res["meta"]["mode"], "song")
        self.assertIn(f"/api/jobs/{job_id}/evidence-clip", res["evidence_clips"]["groups"][0]["video_url"])
        r = requests.get(self.base + f"/api/v1/compute/jobs/{job_id}/artifacts/spectrogram.png", headers=self._headers(), timeout=5)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.content, b"\x89PNG\r\n\x1a\nfake-image-bytes")
        r = requests.get(self.base + f"/api/v1/compute/jobs/{job_id}/artifacts/result.json", headers=self._headers(), timeout=5)
        self.assertEqual(r.status_code, 404)
        r = requests.delete(self.base + f"/api/v1/compute/jobs/{job_id}", headers=self._headers(), timeout=5)
        self.assertEqual(r.status_code, 200)
        r = requests.get(self.base + f"/api/v1/compute/jobs/{job_id}", headers=self._headers(), timeout=5)
        self.assertEqual(r.status_code, 404)
        r = requests.get(self.base + f"/api/v1/compute/jobs/{job_id}/artifacts/spectrogram.png", headers=self._headers(), timeout=5)
        self.assertEqual(r.status_code, 404)

    def test_empty_upload_and_failed_job(self):
        r = self._submit(b"", filename="empty.wav")
        self.assertEqual(r.status_code, 400)
        r = self._submit(b"FAIL please")
        self.assertEqual(r.status_code, 200)
        job_id = r.json()["job_id"]
        st = self._wait(f"/api/v1/compute/jobs/{job_id}")
        self.assertEqual(st["status"], "error")
        self.assertIn("fake boom", st["error"])
        r = requests.get(self.base + f"/api/v1/compute/jobs/{job_id}/result", headers=self._headers(), timeout=5)
        self.assertEqual(r.status_code, 409)

    def test_queue_limit_and_busy_delete(self):
        r = self._submit(b"BLOCK one")
        self.assertEqual(r.status_code, 200)
        job_id = r.json()["job_id"]
        # 第二个任务允许排队（max_queue=2）；此时 1 running + 1 queued 已满，第三个应 503
        r2 = self._submit(b"second")
        self.assertEqual(r2.status_code, 200, r2.text)
        r3 = self._submit(b"third")
        self.assertEqual(r3.status_code, 503)
        # 运行中不允许删除
        time.sleep(0.15)
        rd = requests.delete(self.base + f"/api/v1/compute/jobs/{job_id}", headers=self._headers(), timeout=5)
        self.assertEqual(rd.status_code, 409)
        _GATE.set()
        st1 = self._wait(f"/api/v1/compute/jobs/{job_id}")
        self.assertEqual(st1["status"], "done")
        self.assertEqual(self._wait(f"/api/v1/compute/jobs/{r2.json()['job_id']}")["status"], "done")
        self.assertEqual(requests.delete(self.base + f"/api/v1/compute/jobs/{job_id}", headers=self._headers(), timeout=5).status_code, 200)

    def test_same_song_api(self):
        r = requests.post(
            self.base + "/api/v1/compute/same-song",
            headers=self._headers(),
            data={"conditions": json.dumps({"same_device": True, "emotion_changed": False})},
            files={
                "file_a": ("a.wav", b"audio A", "application/octet-stream"),
                "file_b": ("b.wav", b"audio B", "application/octet-stream"),
            },
            timeout=10,
        )
        self.assertEqual(r.status_code, 200, r.text)
        same_id = r.json()["same_id"]
        st = self._wait(f"/api/v1/compute/same-song/{same_id}")
        self.assertEqual(st["status"], "done")
        self.assertEqual(st["kind"], "same_song")
        r = requests.get(self.base + f"/api/v1/compute/same-song/{same_id}/result", headers=self._headers(), timeout=5)
        self.assertEqual(r.status_code, 200)
        res = r.json()
        self.assertEqual(res["id"], same_id)
        self.assertEqual(res["reproduction_score"], 17.5)
        self.assertIn(f"/api/same-song/{same_id}/media/a", res["evidence"])
        # 错用普通任务接口访问同曲鉴定 → 404
        self.assertEqual(requests.get(self.base + f"/api/v1/compute/same-song/{same_id}/artifacts/x", headers=self._headers(), timeout=5).status_code, 404)
        rd = requests.delete(self.base + f"/api/v1/compute/same-song/{same_id}", headers=self._headers(), timeout=5)
        self.assertEqual(rd.status_code, 200)
        # 非法 conditions
        r = requests.post(
            self.base + "/api/v1/compute/same-song",
            headers=self._headers(),
            data={"conditions": "{not json"},
            files={"file_a": ("a.wav", b"A", "application/octet-stream"), "file_b": ("b.wav", b"B", "application/octet-stream")},
            timeout=10,
        )
        self.assertEqual(r.status_code, 400)

    def test_remote_client_against_node(self):
        # 直接走主软件使用的客户端实现：上传 → 轮询 → 取结果 → 下载产物 → 改写 → 删除
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "client.wav"
            src.write_bytes(b"client audio payload")
            client = RemoteComputeClient(self.base, self.key)
            h = client.health()
            self.assertEqual(h["node_name"], self.node_name)
            sub = client.submit_job(src, "client.wav", "auto")
            st, result = client.wait_job(sub["job_id"], poll_interval=0.05)
            self.assertEqual(st["status"], "done")
            artifact = client.download_artifact(sub["job_id"], "spectrogram.png", Path(td) / "spectrogram.png")
            self.assertTrue(artifact.exists())
            out = rewrite_remote_result(result, sub["job_id"], "localtest001")
            self.assertEqual(out["job_id"], "localtest001")
            self.assertIn("/api/jobs/localtest001/evidence-clip", out["evidence_clips"]["groups"][0]["video_url"])
            client.delete_job(sub["job_id"])
            with self.assertRaises(Exception):
                client.get_job(sub["job_id"])
        # 错误 Key 给中文可读错误
        with self.assertRaises(ComputeClientError) as cm:
            RemoteComputeClient(self.base, "bad-key").health()
        self.assertIn("401", str(cm.exception))


if __name__ == "__main__":
    unittest.main()