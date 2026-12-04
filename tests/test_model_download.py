"""模型下载器测试：本地 HTTP 服务 + 断点续传 + 解压。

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


def _make_archive() -> bytes:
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
    return buf.getvalue()


class _Server:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.dir = tempfile.TemporaryDirectory()
        path = Path(self.dir.name) / "asr.tar.bz2"
        path.write_bytes(payload)
        handler = lambda *a, **k: http.server.SimpleHTTPRequestHandler(  # noqa: E731
            *a, directory=self.dir.name, **k
        )
        self.httpd = socketserver.TCPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_Server":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.dir.cleanup()


class ModelDownloadTest(unittest.TestCase):
    def setUp(self) -> None:
        self._url = md.ASR_URL
        self._size = md.ASR_SIZE
        self.tmp = tempfile.TemporaryDirectory()
        self.models = Path(self.tmp.name)

    def tearDown(self) -> None:
        md.ASR_URL = self._url
        md.ASR_SIZE = self._size
        self.tmp.cleanup()

    def test_download_and_extract(self) -> None:
        payload = _make_archive()
        with _Server(payload) as server:
            md.ASR_URL = f"http://127.0.0.1:{server.port}/asr.tar.bz2"
            md.ASR_SIZE = len(payload)
            events: list[tuple[int, int, str]] = []
            md.download_model(
                "asr",
                self.models,
                on_progress=lambda k, d, t, n: events.append((d, t, n)),
            )

        self.assertTrue(md.model_ready("asr", self.models))
        target = self.models / md.ASR_ARCHIVE
        self.assertTrue((target / "tokens.txt").exists())
        self.assertFalse((self.models / f"{md.ASR_ARCHIVE}.tar.bz2").exists(), "压缩包应已删除")
        self.assertTrue(events, "应有进度回调")
        self.assertEqual(events[-1][0], len(payload))
        self.assertGreater(md.installed_bytes("asr", self.models), 0)
        self.assertGreater(md.installed_bytes("asr", self.models), 0)

    def test_resume_from_part(self) -> None:
        payload = _make_archive()
        part = self.models / f"{md.ASR_ARCHIVE}.tar.bz2.part"
        self.models.mkdir(parents=True, exist_ok=True)
        half = len(payload) // 2
        part.write_bytes(payload[:half])
        with _Server(payload) as server:
            md.ASR_URL = f"http://127.0.0.1:{server.port}/asr.tar.bz2"
            md.ASR_SIZE = len(payload)
            md.download_model("asr", self.models)
        self.assertTrue(md.model_ready("asr", self.models), "续传后应完整")

    def test_cancel(self) -> None:
        payload = _make_archive()
        with _Server(payload) as server:
            md.ASR_URL = f"http://127.0.0.1:{server.port}/asr.tar.bz2"
            md.ASR_SIZE = len(payload)
            with self.assertRaises(md._Cancelled):  # noqa: SLF001
                md.download_model("asr", self.models, cancelled=lambda: True)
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
