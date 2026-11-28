"""本地模型准备状态：状态登记 / 在线覆盖 / 汇总（不加载模型）。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.engine import model_cache  # noqa: E402


class ModelStatusTest(unittest.TestCase):
    def setUp(self) -> None:
        model_cache.shutdown()

    def tearDown(self) -> None:
        model_cache.shutdown()

    def test_refresh_has_all_keys(self) -> None:
        states = model_cache.refresh_states()
        for key in ("asr", "mt", "mt_fast", "ocr", "tts"):
            self.assertIn(key, states)
            self.assertIn(states[key]["state"], ("missing", "available", "ready", "loading", "online", "error"))

    def test_online_toggle(self) -> None:
        model_cache.set_online("mt", True, "B站在线")
        self.assertEqual(model_cache.states()["mt"]["state"], "online")
        ok, total, bad = model_cache.status_summary()
        self.assertEqual(total, 5)
        self.assertGreaterEqual(ok, 1)
        self.assertFalse(bad)
        model_cache.set_online("mt", False)
        model_cache.refresh_states()
        self.assertIn(model_cache.states()["mt"]["state"], ("missing", "available"))

    def test_missing_marks_bad(self) -> None:
        states = model_cache.refresh_states()
        if states["asr"]["state"] == "missing":
            _, _, bad = model_cache.status_summary()
            self.assertTrue(bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)
