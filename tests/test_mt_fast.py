"""快速翻译引擎（Opus-MT int8）与混合路由自测。

用法：.venv\\Scripts\\python.exe -X utf8 tests\\test_mt_fast.py
"""
from __future__ import annotations

import statistics
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.engine.mt_fast import FastTranslator  # noqa: E402
from app.engine.mt_hybrid import HybridTranslator  # noqa: E402

EN = [
    "Welcome to today's meeting.",
    "We will discuss real-time translation on a laptop.",
    "Please introduce the background of the project first.",
    "The subtitles should be faithful and easy to read.",
    "We will send the minutes and recording after the meeting.",
]
ZH = [
    "大家好，欢迎参加今天的会议。",
    "我们接下来讨论人工智能在实时翻译中的应用。",
    "请你先介绍一下项目的背景和目标。",
    "字幕需要尽量贴近原意，同时保持可读性。",
    "会议结束后会把纪要和录音一起发给大家。",
]


class FastMtTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fast = FastTranslator(threads=6, beam_size=2)
        if not cls.fast.models_present:
            raise unittest.SkipTest("未找到 Opus-MT 模型，先运行 tools/fetch_models.py --fast")
        t0 = time.perf_counter()
        cls.fast.load()
        cls.load_s = time.perf_counter() - t0

    def test_01_models_and_load(self) -> None:
        self.assertTrue(self.fast.is_ready)
        self.assertLess(self.load_s, 5.0)
        print(f"\n  加载 {self.load_s:.2f}s；支持 en->zh / zh->en")

    def test_02_directions(self) -> None:
        for text in EN:
            dst = self.fast.translate(text, "en", "zh")
            print(f"  EN {text}\n    -> {dst}")
            self.assertTrue(dst.strip())
            self.assertGreater(
                sum(1 for ch in dst if "\u3400" <= ch <= "\u9fff"),
                len(dst) * 0.4,
                f"中文译文比例过低: {dst}",
            )
        for text in ZH:
            dst = self.fast.translate(text, "zh", "en")
            print(f"  ZH {text}\n    -> {dst}")
            self.assertTrue(dst.strip())
            self.assertGreater(
                sum(1 for ch in dst if ch.isascii() and ch.isalpha()),
                len(dst) * 0.4,
                f"英文译文比例过低: {dst}",
            )
            self.assertNotIn("欢迎来到今天的会议。欢迎", dst, "出现重复解码")

    def test_03_latency(self) -> None:
        fresh_en = [
            "Could you share the screen with everyone?",
            "The meeting has been moved to Friday afternoon.",
            "Our goal is to keep the delay under one second.",
            "Please mute your microphone when you are not speaking.",
            "The slides will be uploaded to the shared folder.",
        ]
        fresh_zh = [
            "请把屏幕共享打开，我们看一下日志。",
            "这个方案的成本比云端方案低很多。",
            "大家有问题可以在最后十分钟提问。",
            "如果网络不稳定，我们可以先离线处理。",
            "会议纪要我会在下班前发到群里。",
        ]
        self.fast.clear_cache()
        lat = []
        for text in fresh_en:
            t0 = time.perf_counter()
            self.fast.translate(text, "en", "zh")
            lat.append((time.perf_counter() - t0) * 1000)
        lat2 = []
        for text in fresh_zh:
            t0 = time.perf_counter()
            self.fast.translate(text, "zh", "en")
            lat2.append((time.perf_counter() - t0) * 1000)
        p50a, p50b = statistics.median(lat), statistics.median(lat2)
        print(f"\n  en->zh p50={p50a:.0f}ms  zh->en p50={p50b:.0f}ms")
        self.assertLess(p50a, 300, "en->zh 过慢")
        self.assertLess(p50b, 350, "zh->en 过慢")

    def test_04_unsupported_pair(self) -> None:
        with self.assertRaises(ValueError):
            self.fast.translate("こんにちは", "ja", "zh")

    def test_05_empty_and_cache(self) -> None:
        self.assertEqual(self.fast.translate("   ", "en", "zh"), "")
        t0 = time.perf_counter()
        self.fast.translate(EN[0], "en", "zh")
        self.assertLess((time.perf_counter() - t0) * 1000, 60, "缓存未命中（应 <60ms）")

    def test_06_hybrid_routing(self) -> None:
        h = HybridTranslator(mode="fast", threads=6)
        h.load()
        self.assertIn("Opus", h.engine_name)
        self.assertEqual(h.translate("你好。", "zh", "en").strip()[-1] in ".!", True)
        # 非中英方向自动回退 NLLB
        out = h.translate("会議は午後3時から始まります。", "ja", "zh")
        self.assertIn("会议", out)
        print(f"\n  hybrid: {h.describe()}；ja->zh={out}")

    def test_07_hybrid_quality_mode(self) -> None:
        h = HybridTranslator(mode="quality", threads=6)
        h.load()
        self.assertIn("NLLB", h.engine_name)
        out = h.translate("欢迎参加今天的会议。", "zh", "en")
        self.assertTrue(out.strip())


if __name__ == "__main__":
    unittest.main(verbosity=2)
