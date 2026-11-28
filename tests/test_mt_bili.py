"""B站 Index-Translate 在线引擎自测（本地假接口，不访问外网）。

用法：.venv\\Scripts\\python.exe -X utf8 tests\\test_mt_bili.py
"""
from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.engine.mt_bili import BiliTranslator  # noqa: E402
from app.engine.mt_hybrid import HybridTranslator  # noqa: E402


class _Handler(BaseHTTPRequestHandler):
    calls = 0
    last_payload: dict = {}

    def do_POST(self) -> None:  # noqa: N802 (http.server 命名)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        payload = json.loads(raw.decode("utf-8"))
        type(self).calls += 1
        type(self).last_payload = payload
        user = ""
        for msg in payload.get("messages", []):
            if msg.get("role") == "user":
                user = msg.get("content", "")
        # 取最后一段作为“原文”，回显成大写，并带一个前缀验证解析
        text = user.rsplit("\n\n", 1)[-1]
        body = {
            "choices": [
                {"message": {"role": "assistant", "content": f"译文：{text.upper()}"}}
            ]
        }
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        pass


class BiliMtTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1/chat/completions"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        _Handler.calls = 0
        _Handler.last_payload = {}
        self.tr = BiliTranslator(url=self.url)

    def test_01_translate_and_prompt(self) -> None:
        dst = self.tr.translate("hello world", "en", "zh")
        self.assertEqual(dst, "HELLO WORLD")
        self.assertEqual(_Handler.calls, 1)
        payload = _Handler.last_payload
        self.assertEqual(payload["model"], "Index-Translate-2B")
        joined = json.dumps(payload, ensure_ascii=False)
        self.assertIn("English", joined)
        self.assertIn("Chinese", joined)

    def test_02_cache(self) -> None:
        self.tr.translate("hello", "en", "zh")
        self.tr.translate("hello", "en", "zh")
        self.assertEqual(_Handler.calls, 1)
        self.assertEqual(self.tr.stats["cache_hits"], 1)

    def test_03_batch_order(self) -> None:
        src = ["one", "two", "three"]
        out = self.tr.translate_many(src, "en", "zh")
        self.assertEqual(out, ["ONE", "TWO", "THREE"])
        self.assertEqual(_Handler.calls, 3)

    def test_04_same_language_passthrough(self) -> None:
        out = self.tr.translate_many(["你好", "世界"], "zh", "zh")
        self.assertEqual(out, ["你好", "世界"])
        self.assertEqual(_Handler.calls, 0)

    def test_05_hybrid_mode(self) -> None:
        h = HybridTranslator(mode="bili")
        self.assertEqual(h.engine_name, "unloaded")
        h.bili.url = self.url
        h.load()
        self.assertEqual(h.engine_name, "Index-Translate-2B (online)")
        self.assertTrue(h.models_present)
        self.assertEqual(h.translate("abc", "en", "zh"), "ABC")

    def test_06_model_tiers(self) -> None:
        expect = {
            "bili": "Index-Translate-2B",
            "bili-2b": "Index-Translate-2B",
            "bili-9b": "Index-Translate-9B",
            "bili-35b": "Index-Translate-35B-A3B",
        }
        for mode, model in expect.items():
            h = HybridTranslator(mode=mode)
            self.assertIsNotNone(h.bili)
            self.assertEqual(h.bili.model, model)
            h.load()
            self.assertEqual(h.engine_name, f"{model} (online)")


if __name__ == "__main__":
    unittest.main(verbosity=2)
