"""屏幕截图 / 坐标换算 / 框选 测试（真实桌面，非 offscreen）。

覆盖：
* ``screens()`` 的物理坐标 + dpr，``virtual_screen()`` 覆盖所有屏
* ``grab()`` 的尺寸/通道/线程安全，PNG 落盘到 docs/shots-cv/
* 真实 Qt 窗口 → 截图 → OCR 全链路（22px 标题 + 13px 小字）
* ``region_from_logical_rect`` 逻辑 → 物理换算
* RegionPicker 实例化 / 信号 / 拖拽 → selected / Esc、右键、微拖 → cancelled

运行（在 D:\\翻译 下）：
    $env:PYTHONIOENCODING="utf-8"; & "D:\\翻译\\.venv\\Scripts\\python.exe" -X utf8 tests\\test_screen.py
"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine import screen as scr  # noqa: E402
from app.engine.ocr import OcrEngine  # noqa: E402
from app.models import ScreenRegion  # noqa: E402

SHOTS_DIR = ROOT / "docs" / "shots-cv"
_QT_APP = None


def qt_app():
    """整个测试进程复用一个 QApplication。"""
    global _QT_APP
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        _QT_APP = app = QApplication([sys.argv[0] or "test_screen"])
    return app


def _save(arr: np.ndarray, name: str) -> Path:
    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    path = SHOTS_DIR / name
    Image.fromarray(arr).save(path)
    return path


class TestScreensAndGrab(unittest.TestCase):
    def test_screens_reported(self) -> None:
        screens = scr.screens()
        print(f"\n[screens] 共 {len(screens)} 个")
        for s in screens:
            print(f"    {s.screen_name}: {s.left},{s.top} {s.width}x{s.height} dpr={s.dpr}")
        self.assertTrue(screens, "screens() 返回空")
        for s in screens:
            self.assertGreater(s.width, 0)
            self.assertGreater(s.height, 0)
            self.assertGreater(s.dpr, 0)
            self.assertTrue(s.screen_name)

    def test_virtual_screen_covers_all(self) -> None:
        vt = scr.virtual_screen()
        print(f"\n[virtual] {vt.left},{vt.top} {vt.width}x{vt.height} dpr={vt.dpr}")
        for s in scr.screens():
            self.assertLessEqual(vt.left, s.left)
            self.assertLessEqual(vt.top, s.top)
            self.assertGreaterEqual(vt.left + vt.width, s.left + s.width)
            self.assertGreaterEqual(vt.top + vt.height, s.top + s.height)

    def test_grab_region_saved_as_png(self) -> None:
        vt = scr.virtual_screen()
        width = min(480, vt.width)
        height = min(160, vt.height)
        region = ScreenRegion(vt.left + 120, vt.top + 120, width, height)
        t0 = time.perf_counter()
        img = scr.grab(region)
        elapsed = (time.perf_counter() - t0) * 1000
        print(f"\n[grab] {region.as_tuple()} → {img.shape} {img.dtype} {elapsed:.1f}ms")
        self.assertEqual(img.shape, (height, width, 3))
        self.assertEqual(img.dtype, np.uint8)
        self.assertTrue(img.flags["C_CONTIGUOUS"])

        path = _save(img, "screen_grab_region.png")
        with Image.open(path) as check:
            self.assertEqual(check.size, (width, height))
            self.assertEqual(check.mode, "RGB")

    def test_grab_rejects_bad_region(self) -> None:
        with self.assertRaises(ValueError):
            scr.grab(ScreenRegion(0, 0, 0, 10))
        with self.assertRaises(TypeError):
            scr.grab((0, 0, 10, 10))  # type: ignore[arg-type]

    def test_grab_from_worker_thread(self) -> None:
        """mss 实例必须每线程独立，否则第二个线程会崩。"""
        box: dict = {}

        def work() -> None:
            try:
                img = scr.grab(ScreenRegion(0, 0, 64, 32))
                box["shape"] = img.shape
                box["screens"] = len(scr.screens())
            except Exception as exc:  # pragma: no cover
                box["error"] = exc
            finally:
                scr.close_thread_grabber()

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        worker.join(20)
        self.assertNotIn("error", box, f"子线程截图失败: {box.get('error')}")
        self.assertEqual(box["shape"], (32, 64, 3))
        self.assertGreaterEqual(box["screens"], 1)

    def test_logical_to_physical_roundtrip(self) -> None:
        qt_app()
        primary = scr.screens()[0]
        region = scr.region_from_logical_rect(100, 100, 300, 120)
        print(f"\n[map] logical(100,100,300,120) → {region}")
        self.assertIsNotNone(region)
        if abs(primary.dpr - 1.0) < 1e-6:
            # dpr=1 时逻辑坐标 == 物理坐标
            self.assertEqual(region.as_tuple(), (100, 100, 300, 120))
            self.assertAlmostEqual(region.dpr, 1.0)
            self.assertEqual(region.screen_name, primary.screen_name)
        else:
            self.assertAlmostEqual(region.width, round(300 * primary.dpr), delta=3)

    def test_logical_to_physical_rejects_empty(self) -> None:
        qt_app()
        self.assertIsNone(scr.region_from_logical_rect(10, 10, 0, 10))


class _FakeGeo:
    """QRect 的最小替身（不依赖 Qt 实例）。"""

    def __init__(self, x: int, y: int, w: int, h: int) -> None:
        self._x, self._y, self._w, self._h = x, y, w, h

    def x(self) -> int:
        return self._x

    def y(self) -> int:
        return self._y

    def width(self) -> int:
        return self._w

    def height(self) -> int:
        return self._h


class _FakeScreen:
    """QScreen 的最小替身：只有 _match_monitor / region_from_logical_rect 用到的接口。"""

    def __init__(self, x: int, y: int, w: int, h: int, dpr: float = 1.0, name: str = "") -> None:
        self._geo = _FakeGeo(x, y, w, h)
        self._dpr = dpr
        self._name = name

    def geometry(self) -> _FakeGeo:
        return self._geo

    def devicePixelRatio(self) -> float:
        return self._dpr

    def name(self) -> str:
        return self._name


def _monitor(left: int, top: int, w: int, h: int, dpr: float = 1.0, name: str = "") -> dict:
    return {
        "left": left, "top": top, "width": w, "height": h,
        "dpr": dpr, "name": name, "is_primary": left == 0 and top == 0,
    }


class TestMatchMonitor(unittest.TestCase):
    """_match_monitor 的多屏配对（纯逻辑，monkeypatch 掉真实枚举，不需要显示器）。"""

    def _patch(self, qt_screens: list, monitors: list):
        import unittest.mock as mock

        return (
            mock.patch.object(scr, "_qt_screens", lambda: list(qt_screens)),
            mock.patch.object(scr, "_win_monitors", lambda: list(monitors)),
        )

    def test_identical_monitors_pair_by_layout_order(self) -> None:
        """两块同尺寸的屏：副屏的 QScreen 必须配到副屏（按布局顺序，而不是按尺寸）。"""
        primary = _FakeScreen(0, 0, 1920, 1080, name="primary")
        secondary = _FakeScreen(1920, 0, 1920, 1080, name="secondary")
        mons = [_monitor(0, 0, 1920, 1080, name="MON1"), _monitor(1920, 0, 1920, 1080, name="MON2")]
        p1, p2 = self._patch([primary, secondary], mons)
        with p1, p2:
            self.assertIs(scr._match_monitor(secondary, mons), mons[1])
            self.assertIs(scr._match_monitor(primary, mons), mons[0])
            region = scr.region_from_logical_rect(2200, 100, 400, 300, qscreen=secondary)
        print(f"\n[match] 副屏 logical(2200,100,400,300) → {region}")
        self.assertIsNotNone(region)
        self.assertEqual(region.as_tuple(), (2200, 100, 400, 300))
        self.assertEqual(region.screen_name, "MON2")

    def test_layout_order_survives_unsorted_enumeration(self) -> None:
        """Qt / Win32 的枚举顺序与布局顺序不同也要配对正确。"""
        qt = [_FakeScreen(0, 0, 1920, 1080), _FakeScreen(-1920, 0, 1920, 1080)]
        mons = [_monitor(0, 0, 1920, 1080, name="right"), _monitor(-1920, 0, 1920, 1080, name="left")]
        p1, p2 = self._patch(qt, mons)
        with p1, p2:
            self.assertEqual(scr._match_monitor(qt[0], mons)["name"], "right")
            self.assertEqual(scr._match_monitor(qt[1], mons)["name"], "left")

    def test_size_mismatch_falls_back_to_size_match(self) -> None:
        """按顺序配对的候选尺寸对不上时，退回原来的"只看尺寸"匹配。"""
        qt = [_FakeScreen(0, 0, 1920, 1080), _FakeScreen(1920, 0, 1920, 1080)]
        mons = [_monitor(0, 0, 1920, 1080, name="small"), _monitor(1920, 0, 2560, 1440, name="big")]
        p1, p2 = self._patch(qt, mons)
        with p1, p2:
            self.assertEqual(scr._match_monitor(qt[0], mons)["name"], "small")
            # 第二块 QScreen 与按顺序配到的 2560x1440 尺寸对不上 → 退回按尺寸匹配
            self.assertEqual(scr._match_monitor(qt[1], mons)["name"], "small")

    def test_single_monitor_unchanged(self) -> None:
        qt = [_FakeScreen(0, 0, 1536, 864, dpr=1.25)]
        mons = [_monitor(0, 0, 1920, 1080, dpr=1.25, name="only")]
        p1, p2 = self._patch(qt, mons)
        with p1, p2:
            self.assertEqual(scr._match_monitor(qt[0], mons)["name"], "only")
            self.assertIsNone(scr._match_monitor(qt[0], []))


class TestRealWindowOcrChain(unittest.TestCase):
    """真实窗口 → mss 截图 → OCR：验证整条视觉链路。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.engine = OcrEngine(min_score=0.5)
        cls.engine.warmup()

    def test_window_capture_and_ocr(self) -> None:
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

        app = qt_app()

        class CaptureWindow(QWidget):
            def __init__(self) -> None:
                super().__init__()
                self.setWindowTitle("同传小译 视觉链路采集测试")
                self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
                self.setStyleSheet("background-color:#0f1116;")
                layout = QVBoxLayout(self)
                layout.setContentsMargins(24, 20, 24, 20)
                layout.setSpacing(12)
                font_style = 'font-family:"Microsoft YaHei UI","Segoe UI";'
                self.title = QLabel("同传小译 ScreenOCR 777", self)
                self.title.setStyleSheet(f"color:#f2f5fa; font-size:22px; font-weight:600; {font_style}")
                self.small = QLabel("小字号 13px 字幕行 small text line", self)
                self.small.setStyleSheet(f"color:#c8ceda; font-size:13px; {font_style}")
                layout.addWidget(self.title)
                layout.addWidget(self.small)
                self.resize(600, 150)
                self.move(200, 200)

        win = CaptureWindow()
        win.show()
        win.raise_()
        win.activateWindow()
        try:
            deadline = time.time() + 3.0
            while time.time() < deadline:
                app.processEvents()
                time.sleep(0.05)
            time.sleep(0.3)

            # 覆盖两行文字的逻辑区域 → 物理矩形
            top_left = win.title.mapToGlobal(QPoint(0, 0))
            bottom_right = win.small.mapToGlobal(QPoint(win.small.width(), win.small.height()))
            logical_w = bottom_right.x() - top_left.x()
            logical_h = bottom_right.y() - top_left.y()
            region = scr.region_from_logical_rect(top_left.x(), top_left.y(), logical_w, logical_h)
            self.assertIsNotNone(region)
            print(f"\n[window] 逻辑 {top_left.x()},{top_left.y()} {logical_w}x{logical_h} → 物理 {region}")

            img = scr.grab(region)
            _save(img, "screen_window_capture.png")
            self.assertEqual(img.shape, (region.height, region.width, 3))

            t0 = time.perf_counter()
            lines = self.engine.recognize(img)
            ocr_ms = (time.perf_counter() - t0) * 1000
            text = " ".join(line.text for line in lines)
            print(f"[window] OCR {ocr_ms:.0f}ms, {len(lines)} 行")
            for line in lines:
                print(f"    box={line.box} score={line.score:.3f} text={line.text!r}")

            if img.max() == 0 or img.std() < 1:
                self.fail(f"截图区域全黑/全白，窗口可能被遮挡: {region}")
            self.assertIn("同传小译", text, f"未识别到窗口标题；实际={text!r}")
            self.assertIn("Screen", text, f"未识别到英文；实际={text!r}")
            self.assertIn("小字号", text, f"未识别到 13px 小字；实际={text!r}")
        finally:
            win.close()
            win.deleteLater()
            app.processEvents()


class TestRegionPicker(unittest.TestCase):
    def setUp(self) -> None:
        self.app = qt_app()
        from app.ui.region_picker import RegionPicker

        self.picker = RegionPicker()

    def tearDown(self) -> None:
        if self.picker.is_active:
            self.picker.cancel()
        self.app.processEvents()

    def test_instantiate_and_connect(self) -> None:
        seen = {"selected": [], "cancelled": 0}

        def on_selected(region) -> None:
            seen["selected"].append(region)

        def on_cancelled() -> None:
            seen["cancelled"] += 1

        self.picker.selected.connect(on_selected)
        self.picker.cancelled.connect(on_cancelled)
        self.assertFalse(self.picker.is_active)
        self.assertEqual(self.picker.overlays, ())

        self.picker.start()
        self.assertTrue(self.picker.is_active)
        self.assertTrue(self.picker.overlays, "覆盖层没创建")
        overlays = self.picker.overlays
        print(f"\n[picker] 覆盖层 {len(overlays)} 个")
        for overlay in overlays:
            self.assertTrue(overlay.isWindow())
            self.assertTrue(overlay.isVisible())
            print(f"    {overlay.geometry()} dpr_scale={overlay.scale}")
        self.assertEqual(seen["selected"], [])

    def test_overlay_paints_mask_and_clears_selection(self) -> None:
        """覆盖层自身渲染：全屏半透明遮罩 + 选区镂空（防止遮罩只画局部的回归）。"""
        from PySide6.QtCore import QPoint

        self.picker.start()
        overlay = self.picker.overlays[0]
        self.app.processEvents()

        rendered = overlay.grab().toImage()
        mask_alpha = rendered.pixelColor(5, 5).alpha()
        self.assertGreater(mask_alpha, 40, "覆盖层没有画出半透明遮罩")

        self.picker._on_press(QPoint(100, 100))
        self.picker._on_move(QPoint(400, 300))
        self.app.processEvents()
        rendered = overlay.grab().toImage()
        self.assertEqual(rendered.pixelColor(200, 200).alpha(), 0, "选区没有镂空")
        self.assertGreater(rendered.pixelColor(1000, 800).alpha(), 40, "选区外没有遮罩")
        border = rendered.pixelColor(100, 200)
        self.assertGreater(border.alpha(), 0, "选区边框没画")
        self.assertGreater(border.blue(), border.red(), f"边框不是强调色: {border.getRgb()}")

    def test_drag_emits_physical_region(self) -> None:
        from PySide6.QtCore import QPoint

        got: list = []
        cancelled: list = []
        self.picker.selected.connect(got.append)
        self.picker.cancelled.connect(lambda: cancelled.append(True))
        self.picker.start()

        start, end = QPoint(120, 140), QPoint(320, 260)
        self.picker._on_press(start)
        self.assertTrue(self.picker.dragging)
        self.assertEqual(self.picker.selection.width(), 0)
        self.picker._on_move(end)
        self.assertEqual((self.picker.selection.width(), self.picker.selection.height()), (200, 120))
        self.picker._on_release(end)

        self.assertFalse(cancelled)
        self.assertEqual(len(got), 1)
        region = got[0]
        print(f"\n[picker] 拖拽 {start.x()},{start.y()} → {end.x()},{end.y()} = {region}")
        self.assertIsInstance(region, ScreenRegion)
        self.assertGreaterEqual(region.width, 8)
        self.assertGreaterEqual(region.height, 8)
        self.assertFalse(self.picker.is_active)
        self.assertEqual(self.picker.overlays, ())
        primary = scr.screens()[0]
        self.assertEqual(region.screen_name, primary.screen_name)
        if abs(primary.dpr - 1.0) < 1e-6:
            self.assertEqual(region.as_tuple(), (120, 140, 200, 120))

    def test_small_drag_cancels(self) -> None:
        from PySide6.QtCore import QPoint

        got: list = []
        cancelled: list = []
        self.picker.selected.connect(got.append)
        self.picker.cancelled.connect(lambda: cancelled.append(True))
        self.picker.start()
        self.picker._on_press(QPoint(300, 300))
        self.picker._on_move(QPoint(303, 302))
        self.picker._on_release(QPoint(303, 302))
        self.assertEqual(got, [])
        self.assertEqual(cancelled, [True], "微拖（<8px）应视为取消")

    def test_escape_key_cancels(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        cancelled: list = []
        self.picker.cancelled.connect(lambda: cancelled.append(True))
        self.picker.start()
        overlay = self.picker.overlays[0]
        overlay.setFocus()
        QTest.keyClick(overlay, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertEqual(cancelled, [True])
        self.assertFalse(self.picker.is_active)

    def test_right_click_cancels(self) -> None:
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        cancelled: list = []
        self.picker.cancelled.connect(lambda: cancelled.append(True))
        self.picker.start()
        overlay = self.picker.overlays[0]
        QTest.mouseClick(overlay, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, QPoint(400, 400))
        self.app.processEvents()
        self.assertEqual(cancelled, [True])
        self.assertFalse(self.picker.is_active)

    def test_mouse_drag_via_qtest(self) -> None:
        """真实鼠标事件路径（覆盖层 → picker → 信号）。"""
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        got: list = []
        self.picker.selected.connect(got.append)
        self.picker.start()
        overlay = self.picker.overlays[0]
        start, end = QPoint(200, 180), QPoint(400, 300)
        QTest.mousePress(overlay, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, start)
        QTest.mouseMove(overlay, end, 20)
        QTest.mouseRelease(overlay, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, end)
        self.app.processEvents()
        self.assertEqual(len(got), 1, "QTest 鼠标拖拽未产生 selected 信号")
        region = got[0]
        print(f"\n[picker-qtest] {start.x()},{start.y()} → {end.x()},{end.y()} = {region}")
        self.assertGreaterEqual(region.width, 8)
        self.assertGreaterEqual(region.height, 8)

    def test_pick_helper_exists(self) -> None:
        from app.ui.region_picker import pick

        self.assertTrue(callable(pick))


def main() -> int:
    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"截图输出目录: {SHOTS_DIR}")
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite(
        [
            loader.loadTestsFromTestCase(TestScreensAndGrab),
            loader.loadTestsFromTestCase(TestMatchMonitor),
            loader.loadTestsFromTestCase(TestRealWindowOcrChain),
            loader.loadTestsFromTestCase(TestRegionPicker),
        ]
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
