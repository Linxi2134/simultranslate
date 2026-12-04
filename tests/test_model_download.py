"""模型下载器测试：本地 HTTP 服务（支持 Range）+ 断点续传 + 多线 + 解压。

不联网、不需要 Qt，可直接在 CI 跑。
"""
from __future__ import annotations

import http.server
import io
import socketserver
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

from app.engine import model_download as md


def _make_archive(size_hint: int = 0) -> bytes:
    """构造一个只含 tokens.txt / 占位 onnx 的 tar.bz2。"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tf:
        for name, data in (
            (f"{md.ASR_ARCHIVE}/tokens.txt", b"<unk> 0\n"),
            (f"{md.ASR_ARCHIVE}/model.int8.onnx", b"fake-onnx" * 512),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    payload = buf.getvalue()
    if size_hint > len(payload):
        payload += b"\0" * (size_hint - len(payload))
    return payload


class _Handler(http.server.BaseHTTPRequestHandler):
    payload: bytes = b""

    def log_message(self, *args) -> None:  # noqa: D401 - 静默
        return

    def do_GET(self) -> None:  # noqa: N802
        data = self.payload
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes="):
            spec = rng.split("=", 1)[1]
            start_s, _, end_s = spec.partition("-")
            try:
                start = int(start_s)
                end = int(end_s) if end_s else len(data) - 1
            except ValueError:
                start, end = 0, len(data) - 1
            end = min(end, len(data) - 1)
            body = data[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self.wfile.write(data)


class _Server:
    def __init__(self, payload: bytes) -> None:
        handler = type("_H", (_Handler,), {"payload": payload})
        self.httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_Server":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class ModelDownloadTest(unittest.TestCase):
    def setUp(self) -> None:
        self._url = md.ASR_URL
        self._size = md.ASR_SIZE
        self._min = md.MULTI_MIN_SIZE
        self.tmp = tempfile.TemporaryDirectory()
        self.models = Path(self.tmp.name)

    def tearDown(self) -> None:
        md.ASR_URL = self._url
        md.ASR_SIZE = self._size
        md.MULTI_MIN_SIZE = self._min
        self.tmp.cleanup()

    def _serve(self, payload: bytes) -> _Server:
        md.ASR_URL = "http://127.0.0.1:0/asr.tar.bz2"
        server = _Server(payload)
        md.ASR_URL = f"http://127.0.0.1:{server.port}/asr.tar.bz2"
        md.ASR_SIZE = len(payload)
        return server

    def test_download_and_extract(self) -> None:
        payload = _make_archive()
        with self._serve(payload):
            events: list[tuple[int, int, str]] = []
            md.download_model(
                "asr",
                self.models,
                on_progress=lambda k, d, t, n: events.append((d, t, n)),
                workers=1,
            )
        self.assertTrue(md.model_ready("asr", self.models))
        self.assertTrue((self.models / md.ASR_ARCHIVE / "tokens.txt").exists())
        self.assertFalse((self.models / f"{md.ASR_ARCHIVE}.tar.bz2").exists(), "压缩包应已删除")
        self.assertTrue(events)
        self.assertEqual(events[-1][0], len(payload))
        self.assertGreater(md.installed_bytes("asr", self.models), 0)

    def test_resume_from_part(self) -> None:
        payload = _make_archive()
        self.models.mkdir(parents=True, exist_ok=True)
        part = self.models / f"{md.ASR_ARCHIVE}.tar.bz2.part"
        part.write_bytes(payload[: len(payload) // 2])
        with self._serve(payload):
            md.download_model("asr", self.models, workers=1)
        self.assertTrue(md.model_ready("asr", self.models), "续传后应完整")

    def test_multipart_download(self) -> None:
        md.MULTI_MIN_SIZE = 1024  # 让测试用小文件也能走多线
        payload = _make_archive(size_hint=9 * 1024 * 1024)
        with self._serve(payload):
            notes: list[str] = []
            md.download_model(
                "asr",
                self.models,
                on_progress=lambda k, d, t, n: notes.append(n),
                workers=4,
            )
        self.assertTrue(md.model_ready("asr", self.models))
        self.assertTrue(any("并发" in n for n in notes), f"应有多线进度：{notes[:5]}")
        self.assertFalse(list(self.models.glob("*.parts")), "分块目录应清理")
        self.assertFalse(list(self.models.glob("*.merging")), "合并临时文件应清理")

    def test_cancel(self) -> None:
        payload = _make_archive()
        with self._serve(payload):
            with self.assertRaises(md._Cancelled):  # noqa: SLF001
                md.download_model("asr", self.models, cancelled=lambda: True, workers=1)
        self.assertFalse(md.model_ready("asr", self.models))

    def test_clean_partials(self) -> None:
        p = self.models / "x" / "a.part"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"0" * 1024)
        freed = md.clean_partials(self.models)
        self.assertEqual(freed, 1024)
        self.assertFalse(p.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
