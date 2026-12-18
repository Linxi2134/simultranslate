"""窗口捕捉（app.engine.window_capture）与 ScreenPipeline 窗口模式测试。

覆盖：
* 无效句柄 / 非 Windows 安全默认值（全平台可跑，只依赖 numpy）
* 顶层窗口枚举 WindowInfo 字段、排除自身进程、最小化窗口
* 窗口客户区矩形 / 标题 / PrintWindow 抓图（Windows；真实 Qt 窗口部分需要 PySide6）
* ScreenPipeline 窗口模式（monkeypatch window_capture，跨平台）：
  - ``window_hwnd != 0`` 时不调用 grabber，按窗口客户区抓图，OCR box 相对客户区
  - 窗口矩形变化时才发 ``events.region``（首次也发）
  - ``window_rect`` → None 时发 status 并返回 []，不报 error
  - ``capture_window`` → None 时发 status 并返回 []
  - 窗口模式下 ``cfg.region`` 可以为 None（translate_once / 周期循环）
  - region 模式行为不变（仍走 grabber、仍按 exclude_rects 涂黑）
* ``ScreenController.regionChanged`` 信号转发、窗口模式 start 放行（有 PySide6 时）
* ``ocr_lang`` 透传给 model_cache.get_ocr，旧签名 TypeError 回退

运行（在 D:\\翻译 下）：
    $env:PYTHONIOENCODING="utf-8"; .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_window_capture -v
"""
from __future__ import annotations

import importlib.util
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine import screen_pipeline as sp  # noqa: E402
from app.engine import window_capture  # noqa: E402
from app.models import OcrLine, ScreenConfig, ScreenRegion  # noqa: E402

_IS_WIN = sys.platform == "win32"
try:
    _HAS_PYSIDE6 = importlib.util.find_spec("PySide6") is not None
except Exception:  # pragma: no cover - 环境异常
    _HAS_PYSIDE6 = False

WIN_REGION = ScreenRegion(300, 200, 320, 180, 1.0, "TEST")
WIN_REGION2 = ScreenRegion(350, 260, 320, 180, 1.0, "TEST")


# --------------------------------------------------------------------------------------
# 假对象
# --------------------------------------------------------------------------------------
class _Events:
    """ScreenPipeline 事件协议（含窗口模式新增的 region）。"""

    def __init__(self) -> None:
        self.items: list[list] = []
        self.statuses: list[str] = []
        self.errors: list[str] = []
        self.regions: list[ScreenRegion] = []

    def lines(self, items) -> None:
        self.items.append(list(items))

    def status(self, message: str) -> None:
        self.statuses.append(str(message))

    def error(self, message: str) -> None:
        self.errors.append(str(message))

    def region(self, region: ScreenRegion) -> None:
        self.regions.append(region)


class _LegacyEvents:
    """旧版事件对象：没有 region 方法，pipeline 必须能用 hasattr 容忍。"""

    def __init__(self) -> None:
        self.items: list[list] = []
        self.statuses: list[str] = []
        self.errors: list[str] = []

    def lines(self, items) -> None:
        self.items.append(list(items))

    def status(self, message: str) -> None:
        self.statuses.append(str(message))

    def error(self, message: str) -> None:
        self.errors.append(str(message))


class _FakeOcr:
    def __init__(self, lines=None) -> None:
        self.lines = list(lines or [])
        self.images: list[np.ndarray] = []

    def recognize(self, img):
        self.images.append(np.array(img, copy=True))
        return [OcrLine(text=ln.text, box=ln.box, score=ln.score) for ln in self.lines]


class _FakeTranslator:
    is_ready = True
    engine_name = "fake"

    def __init__(self, prefix: str = "译") -> None:
        self.prefix = prefix
        self.calls: list[tuple[list[str], str, str]] = []

    def translate_many(self, texts, src, tgt):
        self.calls.append((list(texts), src, tgt))
        return [f"{self.prefix}:{t}" for t in texts]


class _FakeGrabber:
    """替代 mss 的 grabber：记录调用次数并返回固定帧。"""

    def __init__(self, frame: np.ndarray | None = None) -> None:
        self.calls = 0
        self.regions: list[ScreenRegion] = []
        self.frame = frame

    def __call__(self, region: ScreenRegion) -> np.ndarray:
        self.calls += 1
        self.regions.append(region)
        if self.frame is not None:
            return self.frame.copy()
        return np.full((region.height, region.width, 3), 40, dtype=np.uint8)


def _frame(width: int = 320, height: int = 180) -> np.ndarray:
    img = np.zeros((height, width, 3), dtype=np.uint8)
    img[:, :] = (20, 30, 40)
    img[10:40, 10:150] = (240, 240, 240)  # 一块亮色“文字”
    return img


def _make_pipeline(events=None, cfg=None, grabber=None, ocr_lines=None):
    cfg = cfg or ScreenConfig(
        region=None,
        window_hwnd=123,
        window_title="测试窗口",
        src_lang="en",
        tgt_lang="zh",
    )
    events = events if events is not None else _Events()
    default_lines = [OcrLine(text="Hello window", box=(10, 12, 110, 32), score=0.9)]
    ocr = _FakeOcr(ocr_lines if ocr_lines is not None else default_lines)
    translator = _FakeTranslator()
    grabber = grabber if grabber is not None else _FakeGrabber()
    pipe = sp.ScreenPipeline(cfg, events, translator=translator, ocr=ocr, grabber=grabber)
    return pipe, events, ocr, translator, grabber


# --------------------------------------------------------------------------------------
# 跨平台：无效句柄 / 安全默认值
# --------------------------------------------------------------------------------------
class TestInvalidHandles(unittest.TestCase):
    def test_invalid_hwnd_returns_safe_defaults(self) -> None:
        for hwnd in (0, -1, 0x7FFF0001):
            with self.subTest(hwnd=hwnd):
                self.assertFalse(window_capture.is_window(hwnd))
                self.assertIsNone(window_capture.window_rect(hwnd))
                self.assertIsNone(window_capture.window_rect(hwnd, include_frame=True))
                self.assertIsNone(window_capture.window_title(hwnd))
                self.assertIsNone(window_capture.capture_window(hwnd))
                self.assertIsNone(window_capture.capture_window(hwnd, include_frame=True))

    def test_list_windows_returns_list(self) -> None:
        wins = window_capture.list_windows()
        self.assertIsInstance(wins, list)
        for w in wins:
            self.assertIsInstance(w, window_capture.WindowInfo)
        if not _IS_WIN:
            # 非 Windows：安全返回空列表（不 import 任何 Win32 东西）
            self.assertEqual(wins, [])
            self.assertEqual(window_capture.list_windows(include_minimized=True), [])
            self.assertEqual(window_capture.list_windows(exclude_pids={1}), [])

    def test_window_info_is_frozen_dataclass(self) -> None:
        info = window_capture.WindowInfo(hwnd=1, title="t", rect=(0, 0, 10, 10))
        self.assertEqual(info.pid, 0)
        self.assertEqual(info.process, "")
        self.assertFalse(info.minimized)
        with self.assertRaises(Exception):
            info.hwnd = 2  # type: ignore[misc]

    def test_installed_ocr_languages_returns_list(self) -> None:
        langs = window_capture.installed_ocr_languages()
        self.assertIsInstance(langs, list)
        for tag in langs:
            self.assertIsInstance(tag, str)
            self.assertTrue(tag)


# --------------------------------------------------------------------------------------
# 跨平台：ScreenPipeline 窗口模式（monkeypatch window_capture）
# --------------------------------------------------------------------------------------
class TestPipelineWindowMode(unittest.TestCase):
    def test_window_mode_captures_window_without_grabber(self) -> None:
        pipe, events, ocr, translator, grabber = _make_pipeline()
        frame = _frame()
        with mock.patch.object(window_capture, "window_rect", return_value=WIN_REGION) as m_rect, \
                mock.patch.object(
                    window_capture, "capture_window", side_effect=lambda hwnd: frame.copy()
                ) as m_cap:
            out = pipe.translate_once()  # 窗口模式：region=None 也能翻

        self.assertEqual(grabber.calls, 0, "窗口模式不能调用区域 grabber")
        m_rect.assert_called_with(123)
        m_cap.assert_called_with(123)
        self.assertEqual(events.errors, [])
        self.assertEqual(events.regions, [WIN_REGION], "首次窗口捕捉应发 region 事件")
        self.assertEqual(len(out), 1)
        line = out[0]
        self.assertEqual(line.src, "Hello window")
        self.assertEqual(line.dst, "译:Hello window")
        # OCR box 是窗口客户区内的像素坐标，应原样保留（左上角 = 0,0）
        self.assertEqual(tuple(line.box), (10, 12, 110, 32))
        self.assertEqual(ocr.images[0].shape, (180, 320, 3))
        self.assertTrue(np.array_equal(ocr.images[0], frame))
        self.assertEqual(pipe.last_image.shape, (180, 320, 3))
        self.assertEqual(events.items[-1], out)

    def test_region_event_only_when_rect_changes(self) -> None:
        pipe, events, _ocr, _tr, _grabber = _make_pipeline()
        with mock.patch.object(window_capture, "capture_window", side_effect=lambda hwnd: _frame()):
            with mock.patch.object(window_capture, "window_rect", return_value=WIN_REGION):
                pipe._pass(None)
                pipe._pass(None)
            self.assertEqual(events.regions, [WIN_REGION], "矩形没变不应重复发 region")
            with mock.patch.object(window_capture, "window_rect", return_value=WIN_REGION2):
                pipe._pass(None)
        self.assertEqual(events.regions, [WIN_REGION, WIN_REGION2], "窗口移动后应发新 region")

    def test_window_gone_emits_status_without_error(self) -> None:
        pipe, events, ocr, _tr, grabber = _make_pipeline()
        with mock.patch.object(window_capture, "window_rect", return_value=None) as m_rect, \
                mock.patch.object(window_capture, "capture_window") as m_cap:
            out = pipe.translate_once()

        self.assertEqual(out, [])
        m_rect.assert_called_with(123)
        m_cap.assert_not_called()
        self.assertEqual(grabber.calls, 0)
        self.assertEqual(events.errors, [], "窗口最小化/关闭不应报 error")
        self.assertTrue(
            any("目标窗口已最小化或已关闭" in s for s in events.statuses),
            f"缺少窗口失效 status：{events.statuses}",
        )
        self.assertEqual(events.regions, [], "窗口无效时没有可通知的矩形")
        self.assertEqual(ocr.images, [])
        self.assertEqual(events.items, [[]], "单次翻译必须给 UI 一个空结果")

    def test_capture_none_emits_status_without_error(self) -> None:
        pipe, events, ocr, _tr, grabber = _make_pipeline()
        with mock.patch.object(window_capture, "window_rect", return_value=WIN_REGION), \
                mock.patch.object(window_capture, "capture_window", return_value=None) as m_cap:
            out = pipe._pass(None)

        self.assertEqual(out, [])
        m_cap.assert_called_with(123)
        self.assertEqual(grabber.calls, 0)
        self.assertEqual(events.errors, [])
        self.assertTrue(
            any("无法捕捉该窗口" in s and "框选区域" in s for s in events.statuses),
            f"缺少抓图失败 status：{events.statuses}",
        )
        self.assertEqual(events.regions, [WIN_REGION], "矩形有效仍应通知 UI")
        self.assertEqual(ocr.images, [])

    def test_legacy_events_without_region_are_tolerated(self) -> None:
        events = _LegacyEvents()
        pipe, _events, _ocr, _tr, _grabber = _make_pipeline(events=events)
        with mock.patch.object(window_capture, "window_rect", return_value=WIN_REGION), \
                mock.patch.object(window_capture, "capture_window", side_effect=lambda hwnd: _frame()):
            out = pipe._pass(None)
        self.assertEqual(len(out), 1, "没有 events.region 的旧事件对象也应正常翻译")
        self.assertEqual(events.errors, [])

    def test_window_mode_ignores_exclude_rects_for_printwindow_frame(self) -> None:
        """PrintWindow 图里没有浮窗，不能把浮窗覆盖处涂黑（否则原文被涂没）。"""
        pipe, events, ocr, _tr, _grabber = _make_pipeline()
        pipe.exclude_rects = [(WIN_REGION.left + 10, WIN_REGION.top + 10, 40, 30)]
        with mock.patch.object(window_capture, "window_rect", return_value=WIN_REGION), \
                mock.patch.object(window_capture, "capture_window", side_effect=lambda hwnd: _frame()):
            pipe._pass(None)
        img = ocr.images[0]
        self.assertGreater(int(img[10:40, 10:50].max()), 0, "PrintWindow 结果不应按 exclude_rects 涂黑")

    def test_window_mode_masks_exclude_rects_for_screen_fallback(self) -> None:
        """屏幕 BitBlt 回退会拍到浮窗，这时仍要按 exclude_rects 涂黑。"""
        pipe, events, ocr, _tr, _grabber = _make_pipeline()
        pipe.exclude_rects = [(WIN_REGION.left + 10, WIN_REGION.top + 10, 40, 30)]
        with mock.patch.object(window_capture, "window_rect", return_value=WIN_REGION), \
                mock.patch.object(window_capture, "capture_window", side_effect=lambda hwnd: _frame()), \
                mock.patch.object(window_capture, "_last_capture_source", return_value="screen"):
            pipe._pass(None)
        img = ocr.images[0]
        self.assertEqual(int(img[10:40, 10:50].max()), 0, "屏幕回退的图应涂黑浮窗区域")
        self.assertGreater(int(img[0, 0, 0]), 0)

    def test_periodic_loop_runs_in_window_mode_without_region(self) -> None:
        pipe, events, _ocr, _tr, grabber = _make_pipeline()
        with mock.patch.object(window_capture, "window_rect", return_value=WIN_REGION), \
                mock.patch.object(window_capture, "capture_window", side_effect=lambda hwnd: _frame()):
            pipe.start()
            try:
                deadline = time.time() + 3.0
                while time.time() < deadline and not events.items:
                    time.sleep(0.02)
            finally:
                pipe.stop()
        self.assertTrue(events.items, "窗口模式周期循环没有产出译文（region=None）")
        self.assertEqual(events.errors, [])
        self.assertEqual(events.regions, [WIN_REGION])
        self.assertEqual(grabber.calls, 0)

    def test_region_mode_unchanged(self) -> None:
        region = ScreenRegion(10, 20, 200, 100)
        grabber = _FakeGrabber(frame=np.full((100, 200, 3), 50, dtype=np.uint8))
        cfg = ScreenConfig(region=region, window_hwnd=0, src_lang="en", tgt_lang="zh")
        pipe, events, ocr, _tr, grabber = _make_pipeline(cfg=cfg, grabber=grabber)
        pipe.exclude_rects = [(region.left + 10, region.top + 20, 30, 30)]
        with mock.patch.object(window_capture, "window_rect") as m_rect, \
                mock.patch.object(window_capture, "capture_window") as m_cap:
            out = pipe._pass(region)
        self.assertEqual(grabber.calls, 1, "window_hwnd=0 时仍走原有 grabber")
        m_rect.assert_not_called()
        m_cap.assert_not_called()
        self.assertEqual(events.regions, [])
        self.assertEqual(len(out), 1)
        img = ocr.images[0]
        self.assertEqual(img.shape, (100, 200, 3))
        self.assertEqual(int(img[20:50, 10:40].max()), 0, "region 模式仍按 exclude_rects 涂黑")
        self.assertGreater(int(img[0, 0, 0]), 0)

    def test_region_mode_requires_region(self) -> None:
        cfg = ScreenConfig(region=None, window_hwnd=0)
        pipe, events, _ocr, _tr, _grabber = _make_pipeline(cfg=cfg)
        out = pipe.translate_once()
        self.assertEqual(out, [])
        self.assertTrue(any("未选择屏幕区域" in s for s in events.errors))


# --------------------------------------------------------------------------------------
# ocr_lang 透传（跨平台，mock model_cache）
# --------------------------------------------------------------------------------------
class _ReadyTranslator:
    is_ready = True
    engine_name = "fake"

    def load(self) -> None:
        pass


class TestOcrLangPassing(unittest.TestCase):
    def test_ocr_lang_passed_as_windows_lang(self) -> None:
        from app.engine import model_cache

        seen: dict = {}

        def fake_get_ocr(min_score=0.5, num_threads=4, windows_lang="auto"):
            seen.update(min_score=min_score, num_threads=num_threads, windows_lang=windows_lang)
            return _FakeOcr()

        pipe = sp.ScreenPipeline(ScreenConfig(ocr_lang="ja-JP"), _Events())
        with mock.patch.object(model_cache, "get_translator", return_value=_ReadyTranslator()), \
                mock.patch.object(model_cache, "get_ocr", side_effect=fake_get_ocr):
            pipe._setup()
        self.assertEqual(seen, {"min_score": 0.5, "num_threads": 4, "windows_lang": "ja-JP"})
        self.assertIsNotNone(pipe._ocr)

    def test_old_get_ocr_signature_falls_back(self) -> None:
        from app.engine import model_cache

        calls: list[tuple] = []

        def old_get_ocr(min_score=0.5, num_threads=4):  # 旧签名：没有 windows_lang
            calls.append((min_score, num_threads))
            return _FakeOcr()

        pipe = sp.ScreenPipeline(ScreenConfig(ocr_lang="ko-KR"), _Events())
        with mock.patch.object(model_cache, "get_translator", return_value=_ReadyTranslator()), \
                mock.patch.object(model_cache, "get_ocr", side_effect=old_get_ocr):
            pipe._setup()
        self.assertEqual(calls, [(0.5, 4)], "旧 get_ocr 应退回两参数调用")
        self.assertIsNotNone(pipe._ocr)

    def test_default_ocr_lang_is_auto(self) -> None:
        from app.engine import model_cache

        seen: dict = {}

        def fake_get_ocr(min_score=0.5, num_threads=4, windows_lang="auto"):
            seen["windows_lang"] = windows_lang
            return _FakeOcr()

        pipe = sp.ScreenPipeline(ScreenConfig(), _Events())
        with mock.patch.object(model_cache, "get_translator", return_value=_ReadyTranslator()), \
                mock.patch.object(model_cache, "get_ocr", side_effect=fake_get_ocr):
            pipe._setup()
        self.assertEqual(seen.get("windows_lang"), "auto")


# --------------------------------------------------------------------------------------
# Windows：真实窗口枚举 / 矩形 / 抓图
# --------------------------------------------------------------------------------------
@unittest.skipUnless(_IS_WIN, "仅 Windows 支持窗口枚举与 PrintWindow")
class TestWindowsEnumeration(unittest.TestCase):
    def test_list_windows_fields(self) -> None:
        wins = window_capture.list_windows(exclude_pids={os.getpid()})
        print(f"\n[list_windows] {len(wins)} 个可见窗口")
        for w in wins:
            with self.subTest(hwnd=w.hwnd):
                self.assertIsInstance(w, window_capture.WindowInfo)
                self.assertIsInstance(w.hwnd, int)
                self.assertGreater(w.hwnd, 0)
                self.assertIsInstance(w.title, str)
                self.assertTrue(w.title.strip(), "窗口标题不能为空")
                self.assertEqual(len(w.rect), 4)
                for v in w.rect:
                    self.assertIsInstance(v, int)
                self.assertGreater(w.rect[2], 0)
                self.assertGreater(w.rect[3], 0)
                self.assertIsInstance(w.pid, int)
                self.assertIsInstance(w.process, str)
                self.assertIsInstance(w.minimized, bool)
                self.assertFalse(w.minimized, "默认不应列出最小化窗口")
                self.assertNotEqual(w.pid, os.getpid(), "exclude_pids 应排除自身进程")
                self.assertTrue(window_capture.is_window(w.hwnd))

    def test_window_rect_and_title_for_found_windows(self) -> None:
        wins = window_capture.list_windows(exclude_pids={os.getpid()})
        checked = 0
        for w in wins:
            if not window_capture.is_window(w.hwnd):
                continue  # 枚举后窗口已关闭
            region = window_capture.window_rect(w.hwnd)
            if region is None:
                if not window_capture.is_window(w.hwnd):
                    continue  # 期间被关闭
                self.fail(f"可见窗口 window_rect 返回 None: {w.title!r}")
            self.assertIsInstance(region, ScreenRegion)
            self.assertGreater(region.width, 0)
            self.assertGreater(region.height, 0)
            self.assertEqual(
                (region.left, region.top, region.width, region.height), w.rect,
                f"window_rect 与 WindowInfo.rect 不一致: {w.title!r}",
            )
            self.assertGreater(region.dpr, 0)
            title = window_capture.window_title(w.hwnd)
            self.assertTrue(title, f"有效窗口的 window_title 为空: hwnd={w.hwnd}")
            checked += 1
        print(f"\n[window_rect] 校验 {checked}/{len(wins)} 个窗口")

    def test_minimized_windows(self) -> None:
        wins = window_capture.list_windows(include_minimized=True, exclude_pids={os.getpid()})
        mins = [w for w in wins if w.minimized]
        print(f"\n[include_minimized] 共 {len(wins)} 个，其中最小化 {len(mins)} 个")
        for w in mins:
            self.assertEqual(w.rect, (0, 0, 0, 0))
            self.assertTrue(window_capture.window_title(w.hwnd))
            if window_capture.window_rect(w.hwnd) is not None:
                continue  # 期间被还原了
            self.assertIsNone(window_capture.capture_window(w.hwnd))
        for w in wins:
            if not w.minimized:
                self.assertGreater(w.rect[2], 0)
                self.assertGreater(w.rect[3], 0)

    def test_capture_window_returns_rgb_or_none(self) -> None:
        wins = window_capture.list_windows(exclude_pids={os.getpid()})[:4]
        captured = 0
        for w in wins:
            if not window_capture.is_window(w.hwnd):
                continue
            region = window_capture.window_rect(w.hwnd)
            img = window_capture.capture_window(w.hwnd)
            region_after = window_capture.window_rect(w.hwnd)
            if img is None:
                print(f"    [capture] None（可接受）: {w.title[:30]!r}")
                continue
            self.assertIsInstance(img, np.ndarray)
            self.assertEqual(img.dtype, np.uint8)
            self.assertEqual(img.ndim, 3)
            self.assertEqual(img.shape[2], 3)
            self.assertGreaterEqual(img.shape[0], 8)
            self.assertGreaterEqual(img.shape[1], 8)
            if region is not None and region_after == region:
                self.assertEqual((img.shape[1], img.shape[0]), (region.width, region.height))
            self.assertGreater(int(img.max()), 8, "capture_window 不应返回近乎全黑的图")
            captured += 1
        print(f"\n[capture] {captured}/{len(wins)} 个窗口拿到非黑 RGB 图")


# --------------------------------------------------------------------------------------
# Windows + PySide6：真实 Qt 窗口
# --------------------------------------------------------------------------------------
@unittest.skipUnless(_IS_WIN and _HAS_PYSIDE6, "需要 Windows + PySide6")
class TestRealQtWindow(unittest.TestCase):
    """真实 Qt 窗口：可被枚举、取到客户区矩形、PrintWindow 能抓到非黑 RGB 图。"""

    TITLE = "同传小译 窗口捕捉自测"

    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

        cls.app = QApplication.instance() or QApplication([sys.argv[0] or "test_window_capture"])

        class _ProbeWindow(QWidget):
            def __init__(self) -> None:
                super().__init__()
                self.setWindowTitle(cls.TITLE)
                self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
                self.setStyleSheet("background-color:#101318;")
                layout = QVBoxLayout(self)
                label = QLabel("Window Capture Probe 12345", self)
                label.setStyleSheet("color:#f2f5fa; font-size:22px;")
                layout.addWidget(label)
                self.resize(420, 160)
                self.move(140, 140)

        cls.win = _ProbeWindow()
        cls.win.show()
        cls.win.raise_()
        cls.win.activateWindow()
        end = time.time() + 0.8
        while time.time() < end:
            cls.app.processEvents()
            time.sleep(0.02)
        cls.hwnd = int(cls.win.winId())

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.win.close()
            cls.win.deleteLater()
            cls.app.processEvents()
        except Exception:  # noqa: BLE001
            pass

    def test_qt_window_is_listed(self) -> None:
        wins = window_capture.list_windows()
        mine = [w for w in wins if w.hwnd == self.hwnd]
        self.assertEqual(len(mine), 1, f"list_windows 没找到自建窗口 {self.TITLE!r}")
        w = mine[0]
        self.assertEqual(w.title, self.TITLE)
        self.assertEqual(w.pid, os.getpid())
        self.assertFalse(w.minimized)
        self.assertGreaterEqual(w.rect[2], 100)
        self.assertGreaterEqual(w.rect[3], 50)
        self.assertTrue(window_capture.is_window(self.hwnd))
        self.assertEqual(window_capture.window_title(self.hwnd), self.TITLE)
        self.assertIn("python", w.process.lower(), f"本进程名解析异常: {w.process!r}")
        # exclude_pids 排除自身进程
        excluded = window_capture.list_windows(exclude_pids={os.getpid()})
        self.assertNotIn(self.hwnd, [x.hwnd for x in excluded])
        self.assertNotIn(os.getpid(), [x.pid for x in excluded])

    def test_qt_window_client_rect_matches_qt_geometry(self) -> None:
        from PySide6.QtCore import QPoint

        region = window_capture.window_rect(self.hwnd)
        self.assertIsNotNone(region)
        self.assertIsInstance(region, ScreenRegion)
        dpr = float(self.win.devicePixelRatioF() or 1.0)
        self.assertLessEqual(abs(region.dpr - dpr), 0.05, f"dpr 不符: {region.dpr} vs {dpr}")
        self.assertLessEqual(abs(region.width - round(self.win.width() * dpr)), 2)
        self.assertLessEqual(abs(region.height - round(self.win.height() * dpr)), 2)
        if abs(dpr - 1.0) < 1e-6:
            pt = self.win.mapToGlobal(QPoint(0, 0))
            self.assertLessEqual(abs(region.left - pt.x()), 2)
            self.assertLessEqual(abs(region.top - pt.y()), 2)
        # include_frame=True：DWM 扩展边框，比客户区大（含标题栏/边框）
        frame = window_capture.window_rect(self.hwnd, include_frame=True)
        self.assertIsNotNone(frame)
        self.assertGreaterEqual(frame.width, region.width)
        self.assertGreater(frame.height, region.height)
        self.assertLess(frame.top, region.top)

    def test_qt_window_capture_returns_rgb(self) -> None:
        region = window_capture.window_rect(self.hwnd)
        self.assertIsNotNone(region)
        img = window_capture.capture_window(self.hwnd)
        print(
            f"\n[qt-capture] hwnd={self.hwnd:#x} region={region.as_tuple()} "
            f"img={None if img is None else img.shape}"
        )
        if img is None:
            self.skipTest("PrintWindow 与屏幕回退都没拿到像素（可能无桌面会话）")
        self.assertIsInstance(img, np.ndarray)
        self.assertEqual(img.dtype, np.uint8)
        self.assertEqual(img.ndim, 3)
        self.assertEqual(img.shape[2], 3)
        self.assertEqual((img.shape[1], img.shape[0]), (region.width, region.height))
        self.assertGreaterEqual(img.shape[0], 8)
        self.assertGreaterEqual(img.shape[1], 8)
        self.assertGreater(int(img.max()), 8, "抓到的窗口图近乎全黑")
        self.assertGreater(int((img > 100).sum()), 100, "没抓到窗口里的亮色文字")
        # include_frame=True 的图与 window_rect(include_frame=True) 尺寸一致
        frame_region = window_capture.window_rect(self.hwnd, include_frame=True)
        frame_img = window_capture.capture_window(self.hwnd, include_frame=True)
        if frame_img is not None and frame_region is not None:
            self.assertEqual(
                (frame_img.shape[1], frame_img.shape[0]),
                (frame_region.width, frame_region.height),
            )

    def test_closed_window_is_no_longer_valid(self) -> None:
        from PySide6.QtWidgets import QWidget

        tmp = QWidget()
        tmp.setWindowTitle("同传小译 临时窗口")
        tmp.resize(200, 100)
        tmp.show()
        self.app.processEvents()
        hwnd = int(tmp.winId())
        self.assertTrue(window_capture.is_window(hwnd))
        tmp.destroy()  # 立刻销毁原生窗口
        tmp.deleteLater()
        self.app.processEvents()
        self.assertFalse(window_capture.is_window(hwnd))
        self.assertIsNone(window_capture.window_title(hwnd))
        self.assertIsNone(window_capture.window_rect(hwnd))
        self.assertIsNone(window_capture.capture_window(hwnd))

    def test_pipeline_window_mode_with_real_window(self) -> None:
        cfg = ScreenConfig(region=None, window_hwnd=self.hwnd, window_title=self.TITLE)
        events = _Events()
        ocr = _FakeOcr([])
        pipe = sp.ScreenPipeline(cfg, events, translator=_FakeTranslator(), ocr=ocr)
        out = pipe._pass(None)
        self.assertEqual(out, [])  # 假 OCR 不返回文字
        self.assertEqual(events.errors, [])
        self.assertEqual(len(events.regions), 1)
        if not ocr.images:
            self.skipTest(f"capture_window 返回 None：{events.statuses}")
        region = events.regions[0]
        self.assertEqual((ocr.images[0].shape[1], ocr.images[0].shape[0]), (region.width, region.height))
        self.assertGreater(int(ocr.images[0].max()), 8)


# --------------------------------------------------------------------------------------
# PySide6：ScreenController 信号与窗口模式 start 放行
# --------------------------------------------------------------------------------------
@unittest.skipUnless(_HAS_PYSIDE6, "需要 PySide6")
class TestScreenControllerWindowMode(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from PySide6.QtCore import QCoreApplication

        cls._app = QCoreApplication.instance() or QCoreApplication([])

    def test_events_region_forwards_to_regionChanged(self) -> None:
        from app.controllers.screen_controller import ScreenController, _Events

        ctrl = ScreenController()
        got: list = []
        ctrl.regionChanged.connect(got.append)
        region = ScreenRegion(10, 20, 300, 200, 1.0, "TEST")
        _Events(ctrl).region(region)
        self.assertEqual(got, [region])

    def test_start_rejects_when_no_region_and_no_window(self) -> None:
        from app.controllers.screen_controller import ScreenController

        ctrl = ScreenController()
        errors: list[str] = []
        ctrl.error.connect(errors.append)
        ctrl.start(ScreenConfig(region=None, window_hwnd=0))
        self.assertEqual(len(errors), 1)
        self.assertIn("请先框选屏幕区域", errors[0])

    def test_start_allows_window_mode_without_region(self) -> None:
        from app.controllers.screen_controller import ScreenController
        import app.engine.screen_pipeline as sp_mod

        created: list = []
        errors: list[str] = []

        class _Pipe:
            def __init__(self, cfg, events, grabber=None) -> None:
                created.append(cfg)
                self.cfg = cfg
                self.events = events
                self.exclude_rects: list = []
                self.running = False
                self.loop_alive = False

            def start(self) -> None:
                self.running = True
                self.loop_alive = True

            def stop(self) -> None:
                self.running = False
                self.loop_alive = False

        ctrl = ScreenController()
        ctrl.error.connect(errors.append)
        with mock.patch.object(sp_mod, "ScreenPipeline", _Pipe):
            ctrl.start(ScreenConfig(region=None, window_hwnd=123, window_title="测试窗口"))
            deadline = time.time() + 2.0
            while time.time() < deadline and not created:
                time.sleep(0.01)
            ctrl.stop()
        self.assertEqual(errors, [], "窗口模式（region=None）start 不应报错")
        self.assertTrue(created, "window_hwnd != 0 时 start 应放行并创建管线")
        self.assertEqual(created[0].window_hwnd, 123)


if __name__ == "__main__":
    unittest.main(verbosity=2)
