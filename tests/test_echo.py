"""Index-Echo S2TT/S2ST 客户端自测（本地假接口，不访问 B站）。"""
from __future__ import annotations

import base64
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.engine.echo import (  # noqa: E402
    EchoClient,
    EchoError,
    audio_to_wav,
    decode_wav,
)


class _Handler(BaseHTTPRequestHandler):
    posts: list[str] = []
    polls = 0

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        type(self).posts.append(self.path)
        if self.path.endswith("/s2tt"):
            payload = {"ok": True, "job_id": "job-t"}
        elif self.path.endswith("/s2st"):
            payload = {"ok": True, "job_id": "job-s"}
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        type(self).polls += 1
        if "job_id=job-t" in self.path:
            if type(self).polls % 2 == 1:
                payload = {"ok": True, "status": "working"}
            else:
                payload = {
                    "ok": True,
                    "status": "done",
                    "echo": {
                        "ok": True,
                        "text": "Hello everyone.",
                        "zh": "大家好。",
                        "segs": [{"st": 0, "et": 1, "zh": "大家好。", "tgt": "Hello everyone."}],
                        "dur": 1.0,
                        "served_model": "Index-Echo-S2TT-2B",
                    },
                }
        else:
            payload = {
                "ok": True,
                "status": "done",
                "echo": {
                    "ok": True,
                    "audio_b64": base64.b64encode(_WAV).decode(),
                    "sr": 16000,
                    "text": "Hello everyone.",
                    "zh": "大家好。",
                    "dur": 1.0,
                    "served_model": "Index-Echo-S2ST-2B",
                },
            }
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        pass


_WAV = audio_to_wav(np.zeros(1600, dtype=np.float32), 16000)


class EchoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        _Handler.posts.clear()
        _Handler.polls = 0
        self.client = EchoClient(base_url=self.base, poll_interval=0.01, poll_timeout=5)

    def test_01_wav_roundtrip(self) -> None:
        samples, sr = decode_wav(_WAV)
        self.assertEqual(sr, 16000)
        self.assertEqual(samples.size, 1600)

    def test_02_s2tt(self) -> None:
        result = self.client.translate(_WAV, "en", "zh")
        self.assertEqual(result.text, "Hello everyone.")
        self.assertEqual(result.src_text, "大家好。")
        self.assertEqual(result.model, "Index-Echo-S2TT-2B")
        self.assertTrue(_Handler.posts and _Handler.posts[0].endswith("/s2tt"))
        self.assertGreaterEqual(_Handler.polls, 2)  # working -> done

    def test_03_s2st(self) -> None:
        result = self.client.dub(_WAV, "en", "zh")
        self.assertEqual(result.text, "Hello everyone.")
        self.assertGreater(len(result.wav_bytes), 100)
        self.assertEqual(result.sample_rate, 16000)
        self.assertEqual(result.model, "Index-Echo-S2ST-2B")

    def test_04_unsupported_target(self) -> None:
        with self.assertRaises(EchoError):
            self.client.translate(_WAV, "fr", "zh")
        self.assertFalse(_Handler.posts)

    def test_05_untranslated_detection(self) -> None:
        # 服务端把 text 和 zh 返回成同一句时，应判定为未翻译
        self.client._run = lambda *a, **k: {"ok": True, "text": "Hello", "zh": "Hello"}  # type: ignore[assignment]
        with self.assertRaises(EchoError):
            self.client.translate(_WAV, "zh", "en")


if __name__ == "__main__":
    unittest.main(verbosity=2)
