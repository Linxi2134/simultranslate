"""「覆盖原文」纯渲染 / 鼠标穿透测试（v1.11.0）。

用户要求：覆盖原文的屏幕翻译只负责渲染，鼠标点击、滚轮、拖动仍应落到原来的窗口。

覆盖三层：
1. ``OverlayWindow`` 始终带 ``WindowTransparentForInput`` / ``WindowDoesNotAcceptFocus``，
   不设文字块 mask、不抢焦点、不再接右键/Esc；Windows 上扩展样式有
   ``WS_EX_TRANSPARENT | WS_EX_NOACTIVATE``。
2. 真鼠标输入（Windows 交互式桌面）：覆盖层/覆盖面板压在目标窗口上方时，用
   ``SetCursorPos`` + ``mouse_event`` 真实点击，事件应到达下层窗口。
3. 主窗口：覆盖层显示/隐藏时「隐藏覆盖层」按钮联动；「面板覆盖原文」也是纯渲染，
   取消覆盖后恢复交互与关闭按钮。

只在有 PySide6 的环境运行；纯 numpy 的 CI job 会 skip。
"""
from __future__ import annotations

import ctypes
import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication, QWidget
except Exception as exc:  # noqa: BLE001 - 无 Qt 的 CI 直接跳过
    _QT_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"
    QApplication = None  # type: ignore[assignment]
else:
    _QT_IMPORT_ERROR = ""

_HAS_QT = QApplication is not None

#: 保持 QApplication 存活
_QT_APP = None


def _ensure_app():
    global _QT_APP
    app = QApplication.instance()
    if app is None:
        if (
            sys.platform != "win32"
            and not os.environ.get("QT_QPA_PLATFORM")
            and not os.environ.get("DISPLAY")
            and not os.environ.get("WAYLAND_DISPLAY")
        ):
            os.environ["QT_QPA_PLATFORM"] = "offscreen"
        app = QApplication([sys.argv[0] or "test_click_through"])
        _QT_APP = app
    return app


def _windows_interactive() -> bool:
    """真 Windows 桌面平台（offscreen/minimal 没有真实 HWND 与输入）。"""
    if sys.platform != "win32":
        return False
    try:
        return QGuiApplication.platformName() == "windows"
    except Exception:  # noqa: BLE001
        return False


def _spin(ms: int = 80) -> None:
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _exstyle(widget) -> int:
    """读取 GWL_EXSTYLE（仅真实 Windows 窗口有效）。"""
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    getter = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
    getter.restype = ctypes.c_longlong
    getter.argtypes = [wintypes.HWND, ctypes.c_int]
    return int(getter(int(widget.winId()), -20))


class _Under(QWidget):
    """被覆盖层遮住的“原窗口”，记录真实鼠标点击。"""

    def __init__(self) -> None:
        super().__init__()
        self.clicks: list[tuple[str, float, float]] = []
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setStyleSheet("background:#ddeeff; color:#223344;")
        self.resize(520, 360)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self.clicks.append(
            (event.button().name, round(event.position().x()), round(event.position().y()))
        )
        super().mousePressEvent(event)


@unittest.skipUnless(_HAS_QT, f"需要 PySide6：{_QT_IMPORT_ERROR}")
class OverlayClickThroughTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()
        from app.ui import theme

        theme.apply(cls.app, "dark")

    def setUp(self) -> None:
        from app.models import ScreenRegion, TranslatedLine

        self.region = ScreenRegion(left=300, top=300, width=520, height=360, dpr=1.0)
        self.lines = [
            TranslatedLine(src="hello", dst="你好，世界！这是覆盖层译文", box=(40, 40, 380, 70)),
            TranslatedLine(src="second", dst="第二段译文", box=(40, 140, 300, 60)),
        ]
        self.overlay = None
        self.under = None

    def tearDown(self) -> None:
        try:
            if self.overlay is not None:
                self.overlay.hide()
                self.overlay.close()
            if self.under is not None:
                self.under.close()
            self.app.processEvents()
            from PySide6.QtCore import QEvent

            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()
        except Exception:  # noqa: BLE001
            pass

    def _make_overlay(self):
        from app.ui.overlay_window import OverlayWindow

        ov = OverlayWindow()
        self.overlay = ov
        seen: list[bool] = []
        ov.visibilityChanged.connect(seen.append)
        ov.set_content(self.region, self.lines, None)
        self.app.processEvents()
        return ov, seen

    def test_overlay_is_always_render_only(self) -> None:
        ov, _seen = self._make_overlay()
        self.assertTrue(ov._click_through)
        self.assertTrue(ov.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertEqual(ov.focusPolicy(), Qt.FocusPolicy.NoFocus)
        flags = ov.windowFlags()
        self.assertTrue(flags & Qt.WindowType.WindowTransparentForInput)
        self.assertTrue(flags & Qt.WindowType.WindowDoesNotAcceptFocus)
        self.assertTrue(ov.mask().isEmpty(), "不应再按文字块设 mask")
        self.assertTrue(ov.isVisible())
        # 旧调用点仍会传 False；覆盖层不能被改回可交互
        ov.set_click_through(False)
        self.assertTrue(ov._click_through)
        self.assertTrue(ov.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertEqual(ov.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self._update_mask_noop(ov)

    def _update_mask_noop(self, ov) -> None:
        ov._update_mask()
        self.assertTrue(ov.mask().isEmpty())

    def test_overlay_visibility_signal(self) -> None:
        ov, seen = self._make_overlay()
        self.assertEqual(seen[-1:], [True])
        ov.clear()
        self.app.processEvents()
        self.assertEqual(seen[-1:], [False])
        ov.set_content(self.region, self.lines, None)
        self.app.processEvents()
        self.assertEqual(seen[-1:], [True])
        self.assertFalse(ov.isVisible() is False)

    def test_right_click_and_escape_no_longer_capture(self) -> None:
        from PySide6.QtTest import QTest

        ov, _seen = self._make_overlay()
        QTest.mouseClick(ov, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier)
        QTest.keyClick(ov, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertTrue(ov.isVisible(), "覆盖层不接收输入，右键/Esc 不应再控制它")
        self.assertTrue(ov.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))

    @unittest.skipUnless(sys.platform == "win32", "仅 Windows 真实窗口")
    def test_windows_exstyle_is_transparent_and_noactivate(self) -> None:
        if not _windows_interactive():
            self.skipTest("offscreen 平台没有真实 HWND")
        ov, _seen = self._make_overlay()
        style = _exstyle(ov)
        self.assertTrue(style & 0x20, f"缺少 WS_EX_TRANSPARENT: {style:#x}")
        self.assertTrue(style & 0x08000000, f"缺少 WS_EX_NOACTIVATE: {style:#x}")
        self.assertTrue(style & 0x00080000, "透明窗口应为 layered")
        self.assertTrue(ov.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))

    @unittest.skipUnless(sys.platform == "win32", "仅 Windows 真实输入")
    def test_real_click_passes_through_overlay_to_original_window(self) -> None:
        if not _windows_interactive():
            self.skipTest("offscreen 平台没有真实输入")
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        old_pos = (point.x, point.y)
        try:
            under = _Under()
            self.under = under
            under.move(300, 300)
            under.show()
            under.raise_()
            self.app.processEvents()
            _spin(200)
            ov, _seen = self._make_overlay()
            ov.raise_()  # 覆盖层在目标窗口上方（透明）
            self.app.processEvents()
            _spin(200)
            # 命中测试应直接落在下层窗口（WS_EX_TRANSPARENT 被跳过）
            from ctypes import wintypes as wt

            hit = int(user32.WindowFromPoint(wt.POINT(380, 360)))
            self.assertEqual(hit, int(under.winId()), "WindowFromPoint 应命中下层窗口而不是覆盖层")
            user32.SetCursorPos(380, 360)
            self.app.processEvents()
            _spin(120)
            user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
            _spin(40)
            user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
            self.app.processEvents()
            _spin(180)
            self.assertTrue(under.clicks, "覆盖层上方的真实点击没有到达原窗口")
            self.assertEqual(user32.GetForegroundWindow(), int(under.winId()))
            self.assertNotEqual(user32.GetForegroundWindow(), int(ov.winId()))
            # 再显示一次覆盖层不应抢走原窗口的焦点
            ov.hide()
            self.app.processEvents()
            ov.set_content(self.region, self.lines, None)
            self.app.processEvents()
            _spin(120)
            self.assertEqual(user32.GetForegroundWindow(), int(under.winId()))
        finally:
            user32.SetCursorPos(int(old_pos[0]), int(old_pos[1]))
            self.app.processEvents()


@unittest.skipUnless(_HAS_QT, f"需要 PySide6：{_QT_IMPORT_ERROR}")
class CoverPanelClickThroughTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()
        from app.ui import theme

        theme.apply(cls.app, "dark")

    def tearDown(self) -> None:
        for attr in ("panel", "under"):
            w = getattr(self, attr, None)
            if w is not None:
                try:
                    w.close()
                except Exception:  # noqa: BLE001
                    pass
        self.app.processEvents()
        try:
            from PySide6.QtCore import QEvent

            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()
        except Exception:  # noqa: BLE001
            pass

    def _make_panel(self, cover: bool = True):
        from app.ui.screen_panel import ScreenPanel
        from app.models import ScreenRegion, TranslatedLine

        p = ScreenPanel()
        self.panel = p
        p.set_lines([TranslatedLine("a", "你好，世界！这是覆盖面板译文", (40, 40, 380, 70))])
        p.show_at_region(ScreenRegion(300, 300, 520, 360, 1.0), cover=cover)
        self.app.processEvents()
        return p

    def test_cover_mode_is_render_only_and_restores(self) -> None:
        p = self._make_panel(cover=True)
        self.assertTrue(p.cover)
        self.assertTrue(p.render_only)
        self.assertFalse(p._btn_close.isVisible(), "覆盖模式为纯渲染，关闭应走主窗口按钮")
        self.assertTrue(p.isVisible())
        self.assertTrue(p.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        p.set_cover(False)
        self.app.processEvents()
        self.assertFalse(p.cover)
        self.assertFalse(p.render_only)
        self.assertFalse(p.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        self.assertTrue(p.isVisible())
        self.assertTrue(p._btn_close.isVisible())
        # 再切回覆盖仍为纯渲染
        p.set_cover(True)
        self.app.processEvents()
        self.assertTrue(p.render_only)
        self.assertTrue(p.windowFlags() & Qt.WindowType.WindowTransparentForInput)

    @unittest.skipUnless(sys.platform == "win32", "仅 Windows 真实窗口")
    def test_panel_cover_exstyle_transparent(self) -> None:
        if not _windows_interactive():
            self.skipTest("offscreen 平台没有真实 HWND")
        p = self._make_panel(cover=True)
        style = _exstyle(p)
        self.assertTrue(style & 0x20, f"缺少 WS_EX_TRANSPARENT: {style:#x}")
        self.assertTrue(style & 0x08000000, f"缺少 WS_EX_NOACTIVATE: {style:#x}")
        p.set_cover(False)
        self.app.processEvents()
        self.assertFalse(_exstyle(p) & 0x20, "退出覆盖后应恢复可交互")

    @unittest.skipUnless(sys.platform == "win32", "仅 Windows 真实输入")
    def test_real_click_passes_through_cover_panel_to_original_window(self) -> None:
        if not _windows_interactive():
            self.skipTest("offscreen 平台没有真实输入")
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        old_pos = (point.x, point.y)
        try:
            under = _Under()
            self.under = under
            under.move(300, 300)
            under.show()
            under.raise_()
            self.app.processEvents()
            _spin(200)
            p = self._make_panel(cover=True)
            p.resize(520, 360)
            p.move(300, 300)
            p.raise_()
            self.app.processEvents()
            _spin(200)
            hit = int(user32.WindowFromPoint(wintypes.POINT(400, 400)))
            self.assertEqual(hit, int(under.winId()), "覆盖面板不应出现在命中测试中")
            user32.SetCursorPos(400, 400)
            self.app.processEvents()
            _spin(120)
            user32.mouse_event(0x0002, 0, 0, 0, 0)
            _spin(40)
            user32.mouse_event(0x0004, 0, 0, 0, 0)
            self.app.processEvents()
            _spin(180)
            self.assertTrue(under.clicks, "面板覆盖原文时的真实点击没有到达原窗口")
            self.assertEqual(user32.GetForegroundWindow(), int(under.winId()))
            self.assertNotEqual(user32.GetForegroundWindow(), int(p.winId()))
        finally:
            user32.SetCursorPos(int(old_pos[0]), int(old_pos[1]))
            self.app.processEvents()


@unittest.skipUnless(_HAS_QT, f"需要 PySide6：{_QT_IMPORT_ERROR}")
class MainWindowOverlayButtonTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()
        from app.ui import theme

        theme.apply(cls.app, "light")

    def setUp(self) -> None:
        from app.config import AppSettings
        from app.ui.main_window import MainWindow

        s = AppSettings()
        s.language = "zh"
        s.first_run_done = True
        s.auto_update = False
        s.subtitle.idle_hide_s = 0.0
        self.win = MainWindow(None, None, s)
        self.win._save_on_close = False

    def tearDown(self) -> None:
        try:
            self.win._clock.stop()
            self.win._update_timer.stop()
            self.win._save_on_close = False
            self.win.close()
            self.win.deleteLater()
            from PySide6.QtCore import QEvent

            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()
        except Exception:  # noqa: BLE001
            pass

    def test_hide_overlay_button_follows_visibility(self) -> None:
        from app.models import ScreenRegion, TranslatedLine

        win = self.win
        self.assertTrue(hasattr(win, "btn_overlay_hide"))
        self.assertFalse(win.btn_overlay_hide.isEnabled())
        self.assertTrue(win.btn_overlay_hide.isHidden(), "没有覆盖层时隐藏按钮（不显示孤立禁用态）")
        self.assertIn("鼠标穿透", win.btn_overlay.toolTip())
        win.overlay.set_content(
            ScreenRegion(300, 300, 520, 360, 1.0),
            [TranslatedLine("a", "译文", (40, 40, 380, 70))],
            None,
        )
        self.app.processEvents()
        self.assertTrue(win.overlay.isVisible())
        self.assertTrue(win.btn_overlay_hide.isEnabled())
        self.assertFalse(win.btn_overlay_hide.isHidden())
        win.hide_overlay()
        self.app.processEvents()
        self.assertFalse(win.overlay.isVisible())
        self.assertFalse(win.btn_overlay_hide.isEnabled())
        self.assertTrue(win.btn_overlay_hide.isHidden())
        self.assertEqual(win.screen_status.text(), "覆盖层已隐藏")
        # 覆盖层仍是纯渲染，主窗口提供的隐藏出口正常工作
        self.assertTrue(win.overlay._click_through)

    def test_cover_checkbox_makes_panel_render_only(self) -> None:
        from app.models import ScreenRegion, TranslatedLine

        win = self.win
        region = ScreenRegion(300, 300, 520, 360, 1.0)
        win.panel.set_lines([TranslatedLine("a", "译文", (40, 40, 380, 70))])
        win.panel.show_at_region(region, cover=False)
        self.app.processEvents()
        self.assertFalse(win.panel.render_only)
        win.cb_screen_cover.setChecked(True)
        self.app.processEvents()
        self.assertTrue(win.panel.cover)
        self.assertTrue(win.panel.render_only)
        self.assertTrue(win.panel.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        # 主窗口「隐藏悬浮面板」仍能关闭纯渲染的覆盖面板
        win.toggle_panel()
        self.app.processEvents()
        self.assertFalse(win.panel.isVisible())
        win.cb_screen_cover.setChecked(False)
        self.app.processEvents()
        self.assertFalse(win.panel.render_only)
        self.assertFalse(win.panel.windowFlags() & Qt.WindowType.WindowTransparentForInput)


if __name__ == "__main__":
    unittest.main(verbosity=2)
