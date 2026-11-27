"""OCR 引擎测试：中英混排 / 深色底 + 浅色底 / 12-16px 小字 / 行聚类 / 耗时。

运行（在 D:\\翻译 下）：
    $env:PYTHONIOENCODING="utf-8"; & "D:\\翻译\\.venv\\Scripts\\python.exe" -X utf8 tests\\test_ocr.py
"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine.ocr import OcrEngine, _Entry, merge_boxes_into_lines  # noqa: E402

SHOTS_DIR = ROOT / "docs" / "shots-cv"
FONT_PATH = r"C:\Windows\Fonts\msyh.ttc"

W, H = 800, 200


def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATH, size)


def render_dark() -> tuple[Image.Image, list[str]]:
    """深色底 + 浅色字（字幕/暗色主题的典型场景）。"""
    img = Image.new("RGB", (W, H), (18, 20, 24))
    draw = ImageDraw.Draw(img)
    draw.text((18, 12), "实时同声传译 Screen Translation", font=_font(28), fill=(242, 244, 248))
    draw.text((18, 72), "框选区域后自动截图并 OCR 翻译", font=_font(16), fill=(206, 212, 222))
    draw.text((18, 108), "小字号 small 12px 文本 Robust", font=_font(12), fill=(196, 202, 212))
    draw.text((18, 140), "深色背景测试 dark background", font=_font(16), fill=(255, 198, 120))
    expected = ["实时同声传译", "Screen", "Translation", "框选区域", "深色背景"]
    return img, expected


def render_light() -> tuple[Image.Image, list[str]]:
    """浅色底 + 深色字（网页/文档的典型场景）。"""
    img = Image.new("RGB", (W, H), (250, 250, 252))
    draw = ImageDraw.Draw(img)
    draw.text((18, 12), "屏幕翻译 Screen OCR 引擎", font=_font(26), fill=(24, 26, 30))
    draw.text((18, 66), "浅色背景下的中文与小字识别", font=_font(14), fill=(40, 44, 52))
    draw.text((18, 100), "Pixel ratio 1.25 / dpr test 12px", font=_font(12), fill=(60, 64, 72))
    draw.text((18, 132), "同传小译 SimulTranslate", font=_font(18), fill=(12, 64, 148))
    expected = ["屏幕翻译", "Screen", "OCR", "浅色背景", "同传小译"]
    return img, expected


def _as_rgb_array(img: Image.Image) -> np.ndarray:
    return np.array(img.convert("RGB"), dtype=np.uint8)


def _all_text(lines) -> str:
    return " ".join(line.text for line in lines)


def _save_annotated(img: Image.Image, lines, path: Path) -> None:
    canvas = img.convert("RGB").copy()
    draw = ImageDraw.Draw(canvas)
    for line in lines:
        x1, y1, x2, y2 = line.box
        draw.rectangle([x1, y1, max(x1, x2 - 1), max(y1, y2 - 1)], outline=(255, 64, 64), width=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path)


class TestOcrEngine(unittest.TestCase):
    engine: OcrEngine

    @classmethod
    def setUpClass(cls) -> None:
        cls.engine = OcrEngine(min_score=0.5)
        t0 = time.perf_counter()
        cls.engine.warmup()
        print(f"\n[setup] RapidOCR 加载 + 预热 {(time.perf_counter() - t0) * 1000:.0f}ms")

    # -- 核心识别 ---------------------------------------------------------------
    def test_dark_background(self) -> None:
        img, expected = render_dark()
        lines = self.engine.recognize(_as_rgb_array(img))
        text = _all_text(lines)
        print(f"\n[dark] {len(lines)} 行, OCR {self.engine.last_ms:.0f}ms, elapse={self.engine.last_elapse}")
        for line in lines:
            print(f"    box={line.box} score={line.score:.3f} text={line.text!r}")
        _save_annotated(img, lines, SHOTS_DIR / "ocr_dark.png")
        self.assertTrue(lines, "深色底没有识别出任何文本")
        for token in expected:
            self.assertIn(token, text, f"深色底缺少 {token!r}；实际={text!r}")

    def test_light_background(self) -> None:
        img, expected = render_light()
        lines = self.engine.recognize(_as_rgb_array(img))
        text = _all_text(lines)
        print(f"\n[light] {len(lines)} 行, OCR {self.engine.last_ms:.0f}ms")
        for line in lines:
            print(f"    box={line.box} score={line.score:.3f} text={line.text!r}")
        _save_annotated(img, lines, SHOTS_DIR / "ocr_light.png")
        self.assertTrue(lines, "浅色底没有识别出任何文本")
        for token in expected:
            self.assertIn(token, text, f"浅色底缺少 {token!r}；实际={text!r}")

    def test_small_font_12px(self) -> None:
        img = Image.new("RGB", (640, 90), (32, 34, 40))
        draw = ImageDraw.Draw(img)
        draw.text((12, 10), "小字号 12px 混排 small text", font=_font(12), fill=(228, 230, 236))
        draw.text((12, 40), "第二行 second line 12px", font=_font(12), fill=(190, 196, 206))
        lines = self.engine.recognize(_as_rgb_array(img))
        text = _all_text(lines)
        print(f"\n[12px] {text!r}")
        _save_annotated(img, lines, SHOTS_DIR / "ocr_small12px.png")
        self.assertIn("小字号", text)
        self.assertIn("12px", text)
        self.assertGreaterEqual(len(lines), 2, f"12px 两行应聚成 2 行；实际 {_all_text(lines)!r}")

    def test_boxes_are_in_image_bounds(self) -> None:
        img, _ = render_dark()
        img = img.resize((401, 101))
        for line in self.engine.recognize(_as_rgb_array(img)):
            x1, y1, x2, y2 = line.box
            self.assertGreaterEqual(x1, 0)
            self.assertGreaterEqual(y1, 0)
            self.assertLessEqual(x2, 401)
            self.assertLessEqual(y2, 101)
            self.assertLess(x1, x2)
            self.assertLess(y1, y2)

    def test_rows_sorted_top_down(self) -> None:
        img, _ = render_dark()
        lines = self.engine.recognize(_as_rgb_array(img))
        tops = [line.box[1] for line in lines]
        self.assertEqual(tops, sorted(tops), f"行未按从上到下排序: {tops}")

    # -- 空输入 / 退化输入 ------------------------------------------------------
    def test_blank_image_returns_empty(self) -> None:
        blank = np.full((120, 320, 3), 240, dtype=np.uint8)
        self.assertEqual(self.engine.recognize(blank), [])

    def test_tiny_image_returns_empty(self) -> None:
        self.assertEqual(self.engine.recognize(np.zeros((2, 2, 3), dtype=np.uint8)), [])

    def test_rejects_non_array(self) -> None:
        with self.assertRaises(TypeError):
            self.engine.recognize("not an image")  # type: ignore[arg-type]

    # -- 行聚类 / 拼接规则（不依赖模型，确定性） --------------------------------
    def test_merge_same_row_english_with_space(self) -> None:
        entries = [
            _Entry("Screen", (0, 10, 80, 32), 0.9),
            _Entry("Translation", (84, 11, 190, 33), 0.8),
            _Entry("第二行", (0, 60, 60, 82), 0.7),
        ]
        lines = merge_boxes_into_lines(entries)
        self.assertEqual([ln.text for ln in lines], ["Screen Translation", "第二行"])
        self.assertEqual(lines[0].box, (0, 10, 190, 33))
        self.assertAlmostEqual(lines[0].score, 0.9)

    def test_merge_same_row_chinese_no_space(self) -> None:
        entries = [
            _Entry("实时", (0, 10, 40, 32), 0.9),
            _Entry("同声传译", (41, 11, 130, 33), 0.9),
        ]
        lines = merge_boxes_into_lines(entries)
        self.assertEqual(lines[0].text, "实时同声传译")

    def test_adjacent_rows_not_merged(self) -> None:
        entries = [
            _Entry("upper", (0, 10, 60, 30), 0.9),
            _Entry("lower", (0, 34, 60, 54), 0.9),  # 竖直重叠 0
        ]
        lines = merge_boxes_into_lines(entries)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0].text, "upper")

    def test_rows_sorted_when_input_unordered(self) -> None:
        entries = [
            _Entry("B", (0, 60, 40, 80), 0.9),
            _Entry("A", (0, 10, 40, 30), 0.9),
        ]
        self.assertEqual([ln.text for ln in merge_boxes_into_lines(entries)], ["A", "B"])

    def test_dedupe_overlapping_boxes(self) -> None:
        engine = OcrEngine(min_score=0.5)  # 不加载模型
        raw = [
            [[[10, 10], [90, 10], [90, 30], [10, 30]], "重复文本", 0.99],
            [[[11, 11], [91, 11], [91, 31], [11, 31]], "重复文本", 0.60],
            [[[10, 60], [90, 60], [90, 80], [10, 80]], "第二行", 0.95],
        ]
        entries = engine._to_entries(raw, 200, 100, 1.0)
        self.assertEqual([e.text for e in entries], ["重复文本", "第二行"])

    def test_low_score_filtered(self) -> None:
        engine = OcrEngine(min_score=0.8)
        raw = [
            [[[10, 10], [90, 10], [90, 30], [10, 30]], "高置信", 0.95],
            [[[10, 60], [90, 60], [90, 80], [10, 80]], "低置信", 0.55],
        ]
        entries = engine._to_entries(raw, 200, 100, 1.0)
        self.assertEqual([e.text for e in entries], ["高置信"])

    # -- 耗时 -------------------------------------------------------------------
    def test_zz_timing_report(self) -> None:
        """预热后 5 次平均（放在最后跑，避免影响其它用例）。"""
        img, _ = render_dark()
        arr = _as_rgb_array(img)
        for _ in range(2):
            self.engine.recognize(arr)
        times = []
        for _ in range(5):
            t0 = time.perf_counter()
            self.engine.recognize(arr)
            times.append((time.perf_counter() - t0) * 1000.0)
        avg = sum(times) / len(times)
        print(
            f"\n[timing] 800x200 深色中英混排: avg={avg:.1f}ms "
            f"min={min(times):.1f}ms max={max(times):.1f}ms "
            f"(det+rec 内部 {self.engine.last_elapse})"
        )
        self.assertLess(avg, 1500, f"单次 OCR 过早超过 1.5s: {avg:.0f}ms")


def main() -> int:
    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"截图输出目录: {SHOTS_DIR}")
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestOcrEngine)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
