"""fast_download v1.32 的本地回归测试（不访问外网）。"""
from __future__ import annotations

import http.server
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fast_download as fd  # noqa: E402


class _RangeHandler(http.server.BaseHTTPRequestHandler):
    payload = b""
    fail = False

    def do_GET(self):  # noqa: N802
        if self.fail:
            self.send_response(503)
            self.end_headers()
            return
        data = self.payload
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d+)-(\d*)", rng)
            if not m:
                self.send_response(400)
                self.end_headers()
                return
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else len(data) - 1
            end = min(end, len(data) - 1)
            if start > end or start >= len(data):
                self.send_response(416)
                self.end_headers()
                return
            body = data[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # noqa: D401
        pass


def _start_server(payload: bytes, fail: bool = False):
    handler = type("Handler", (_RangeHandler,), {"payload": payload, "fail": fail})
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    return srv, handler, url


class FastDownloadTests(unittest.TestCase):
    def test_parse_content_range(self):
        self.assertEqual(fd.parse_content_range("bytes 0-0/12345"), (0, 0, 12345))
        self.assertEqual(fd.parse_content_range("bytes 10-19/*"), (10, 19, None))
        self.assertIsNone(fd.parse_content_range("bytes bad"))
        self.assertIsNone(fd.parse_content_range(None))

    def test_chunk_ranges_cover_exactly(self):
        chunks = fd._chunk_ranges(10, chunk=4)
        self.assertEqual(chunks, [(0, 0, 3), (1, 4, 7), (2, 8, 9)])
        self.assertEqual(sum(e - s + 1 for _, s, e in chunks), 10)
        self.assertEqual(fd._chunk_ranges(0), [])

    def test_fetch_falls_back_to_working_mirror_and_resumes_skip(self):
        payload = bytes(range(256)) * 40  # 10240 bytes
        bad_srv, _, bad_url = _start_server(b"", fail=True)
        good_srv, good_handler, good_url = _start_server(payload)
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                with mock.patch.object(fd, "ROOT", root), \
                     mock.patch.object(fd, "MANIFEST_PATH", root / "models" / ".download_manifest.json"), \
                     mock.patch.object(fd, "MIRRORS", [bad_url, good_url]), \
                     mock.patch.object(fd, "SMALL_LIMIT", 64), \
                     mock.patch.object(fd, "CHUNK", 1024), \
                     mock.patch.object(fd, "WORKERS", 4), \
                     mock.patch.object(fd, "MAX_RETRIES", 6):
                    fd.fetch("demo/repo", "models/demo", "big.bin")
                    dest = root / "models" / "demo" / "big.bin"
                    self.assertEqual(dest.read_bytes(), payload)
                    manifest = fd._load_manifest()
                    self.assertEqual(manifest["models/demo/big.bin"]["size"], len(payload))
                    # 第二次运行：即使所有镜像都失效，也可根据本地清单直接校验跳过
                    good_handler.fail = True
                    fd.fetch("demo/repo", "models/demo", "big.bin")
                    self.assertEqual(dest.read_bytes(), payload)
        finally:
            bad_srv.shutdown()
            good_srv.shutdown()
            bad_srv.server_close()
            good_srv.server_close()

    def test_fetch_replaces_wrong_size_existing_file(self):
        payload = b"abcdefghij" * 100
        srv, _, url = _start_server(payload)
        try:
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                dest = root / "models" / "x" / "f.bin"
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(b"truncated")
                with mock.patch.object(fd, "ROOT", root), \
                     mock.patch.object(fd, "MANIFEST_PATH", root / "models" / ".download_manifest.json"), \
                     mock.patch.object(fd, "MIRRORS", [url]), \
                     mock.patch.object(fd, "SMALL_LIMIT", 64), \
                     mock.patch.object(fd, "CHUNK", 128), \
                     mock.patch.object(fd, "WORKERS", 4), \
                     mock.patch.object(fd, "MAX_RETRIES", 4):
                    fd.fetch("r", "models/x", "f.bin")
                    self.assertEqual(dest.read_bytes(), payload)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_fetch_url_falls_back_and_resumes(self):
        payload = b"Z" * 5000
        srv, handler, url = _start_server(payload)
        try:
            with tempfile.TemporaryDirectory() as td:
                dest = Path(td) / "asset.bin"
                part = dest.with_name(dest.name + ".part")
                part.write_bytes(payload[:1234])
                handler.fail = False
                got = fd.fetch_url(["http://127.0.0.1:1/nope", url], dest, expected_size=len(payload), max_rounds=1)
                self.assertEqual(got, len(payload))
                self.assertEqual(dest.read_bytes(), payload)
                self.assertFalse(part.exists())
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()