"""SplashScreen 启动加载动画：状态接口、动画生命周期、主题绘制与健壮性。

运行（在 D:\\翻译 下）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_splash -v
    .venv\\Scripts\\python.exe -X utf8 tests\\test_splash.py

缺少 PySide6 或无法创建 QApplication（无显示环境且 offscreen 也失败）时整组跳过。
"""
from __future__ import annotations

import math
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_IMPORT_ERROR: Exception | None = None
try:
    from PySide6.QtCore import QCoreApplication, QEvent, QEventLoop, QTimer, Qt
    from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
    from PySide6.QtWidgets import QApplication, QWidget
except Exception as exc:  # noqa: BLE001 - 缺 PySide6 时整组跳过，不算失败
    _IMPORT_ERROR = exc

#: 截图输出目录（%TEMP%\\splash_preview）
SHOT_DIR = Path(tempfile.gettempdir()) / "splash_preview"

WIDTH = 440
HEIGHT = 248


def _spin(ms: int) -> None:
    """转事件循环 ms 毫秒，让 QTimer / QVariantAnimation 正常推进。"""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _wait_until(predicate, timeout_s: float = 1.6) -> bool:
    """转动事件循环直到条件成立或超时；返回最终是否成立。"""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        _spin(10)
    return bool(predicate())


@unittest.skipIf(_IMPORT_ERROR is not None, f"PySide6 不可用：{_IMPORT_ERROR}")
class SplashScreenTest(unittest.TestCase):
    app: object
    _theme: object = None
    _orig_theme: str | None = None

    # ------------------------------------------------------------------ 环境
    @classmethod
    def setUpClass(cls) -> None:
        app = QApplication.instance()
        if app is None:
            try:
                app = QApplication(["test_splash"])
            except Exception as first_exc:  # noqa: BLE001 - 无显示环境退回 offscreen 再试
                os.environ["QT_QPA_PLATFORM"] = "offscreen"
                try:
                    app = QApplication(["test_splash"])
                except Exception as second_exc:  # noqa: BLE001
                    raise unittest.SkipTest(
                        f"无法创建 QApplication：{first_exc} / {second_exc}"
                    ) from second_exc
        if not isinstance(app, QApplication):
            raise unittest.SkipTest("已有 QCoreApplication 但不是 QApplication，跳过界面测试")
        cls.app = app
        # 这两个导入放在 QApplication 之后：splash.py 本身有 bug 时要让测试报错而不是被跳过
        from app.ui import theme
        from app.ui.splash import SplashScreen

        cls._theme = theme
        cls._splash_cls = SplashScreen
        cls._orig_theme = theme.theme_choice()
        theme.apply(app, "light")

    @classmethod
    def tearDownClass(cls) -> None:
        theme = cls._theme
        if theme is not None:
            try:
                theme.apply(cls.app, cls._orig_theme or "system")
            except Exception:  # noqa: BLE001 - 还原主题失败不影响测试结论
                pass

    def setUp(self) -> None:
        self._theme.apply(self.app, "light")

    def _make(self, **kwargs):
        """构造 SplashScreen 并登记自动收尾。"""
        splash = self._splash_cls(**kwargs)
        self.addCleanup(self._dispose_splash, splash)
        return splash

    @staticmethod
    def _dispose_splash(splash) -> None:
        try:
            splash.finish()
        except RuntimeError:
            pass
        try:
            splash.deleteLater()
        except RuntimeError:
            pass

    def _make_widget(self) -> QWidget:
        """假主窗口：不参与布局，只用来验证 finish_with 对普通 QWidget 的兼容。"""
        widget = QWidget()
        self.addCleanup(widget.deleteLater)
        return widget

    @staticmethod
    def _events(splash) -> list[int]:
        got: list[int] = []
        splash.finished.connect(lambda: got.append(1))
        return got

    # ------------------------------------------------------------------ 构造与属性
    def test_constructor_properties_and_window_flags(self) -> None:
        s = self._make(version="1.8.0")
        self.assertEqual(s.app_name, "同传小译")
        self.assertEqual(s.version_text, "v1.8.0")
        self.assertTrue(s.status_text)  # 默认就有提示，不是空白
        self.assertIsNone(s.progress_value)  # 默认不确定进度
        self.assertFalse(s.is_animating)
        self.assertFalse(s.is_finished)
        self.assertFalse(s.isVisible())
        self.assertEqual((s.width(), s.height()), (WIDTH, HEIGHT))

        flags = s.windowFlags()
        self.assertTrue(flags & Qt.WindowType.FramelessWindowHint, "应无边框")
        self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint, "应置顶")
        self.assertEqual(s.windowType(), Qt.WindowType.SplashScreen)
        self.assertTrue(s.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground), "应透明底")
        # 构造后未 start：不占定时器、不显示
        self.assertFalse(s._timer.isActive())
        self.assertIsInstance(s, self._splash_cls)

    def test_version_normalization_and_optional_chip(self) -> None:
        cases = {
            "1.8.0": "v1.8.0",
            "v1.8.0": "v1.8.0",
            "V2.0": "v2.0",
            " 3.1 ": "v3.1",
            "": "",
            "   ": "",
            None: "",
        }
        for raw, expected in cases.items():
            with self.subTest(version=raw):
                s = self._make(version=raw)
                self.assertEqual(s.version_text, expected)
                # 有/无版本徽标都能画出来（grab 会走完整 paintEvent）
                self.assertFalse(s.grab().isNull())
                s.finish()

    def test_grab_without_start_is_safe(self) -> None:
        """未 start 直接 grab（隐藏控件渲染）也不应抛异常。"""
        s = self._make(version="1.8.0")
        pm = s.grab()
        self.assertFalse(pm.isNull())
        self.assertEqual((pm.width(), pm.height()), (WIDTH, HEIGHT))
        self.assertTrue(pm.hasAlphaChannel())
        self.assertFalse(s.isVisible())
        self.assertFalse(s.is_animating)

    # ------------------------------------------------------------------ 状态接口
    def test_set_status_and_set_progress(self) -> None:
        s = self._make(version="1.8.0")
        s.set_status("正在加载模型…")
        self.assertEqual(s.status_text, "正在加载模型…")
        s.set_status("正在准备界面…")
        self.assertEqual(s.status_text, "正在准备界面…")
        # 换行/多空白折成单行，避免状态行被撑乱
        s.set_status("  正在加载模型…\n  请稍候  ")
        self.assertEqual(s.status_text, "正在加载模型… 请稍候")
        s.set_status("")
        self.assertEqual(s.status_text, "")
        s.set_status(None)  # 容错：None 视作空串
        self.assertEqual(s.status_text, "")

        s.set_progress(0.42)
        self.assertEqual(s.progress_value, 0.42)
        s.set_progress(2.5)
        self.assertEqual(s.progress_value, 1.0)  # 上越界截断
        s.set_progress(-0.7)
        self.assertEqual(s.progress_value, 0.0)  # 下越界截断
        s.set_progress(1)
        self.assertEqual(s.progress_value, 1.0)
        for bad in (None, float("nan"), float("inf"), "不是数字"):
            with self.subTest(bad=bad):
                s.set_progress(bad)
                self.assertIsNone(s.progress_value)
        s.set_progress(0.25)
        s.set_progress(None)  # 切回不确定进度
        self.assertIsNone(s.progress_value)
        # 纯状态更新不应把未启动的窗口显示出来或启动定时器
        self.assertFalse(s.isVisible())
        self.assertFalse(s.is_animating)

    # ------------------------------------------------------------------ 动画生命周期
    def test_start_animates_and_finish_is_idempotent(self) -> None:
        s = self._make(version="1.8.0")
        events = self._events(s)
        s.set_status("正在加载模型…")
        s.start()
        self.assertTrue(s.isVisible(), "start() 后应可见")
        self.assertTrue(s.is_animating, "start() 后计时器应在跑")
        self.assertTrue(s._timer.isActive())
        self.assertGreater(s._timer.interval(), 0)
        self.assertLessEqual(s._timer.interval(), 80, "帧间隔应在 ~60ms 以内")
        self.assertFalse(s.is_finished)
        self.assertEqual(events, [])

        self.assertTrue(_wait_until(lambda: s._elapsed > 0.05, 0.8), "定时器应推进动画相位")
        pm = s.grab()
        self.assertFalse(pm.isNull())
        self.assertEqual((pm.width(), pm.height()), (WIDTH, HEIGHT))

        s.finish()
        self.assertFalse(s.isVisible(), "finish() 后应立即隐藏")
        self.assertFalse(s.is_animating, "finish() 后计时应停止")
        self.assertFalse(s._timer.isActive())
        self.assertTrue(s.is_finished)
        self.assertEqual(events, [1], "finished 应发出一次")
        # 重复收尾安全：不抛异常、不重复发信号
        s.finish()
        s.finish_with(None)
        _spin(20)
        self.assertEqual(events, [1])
        self.assertFalse(s.isVisible())

    def test_start_idempotent_and_restart_after_finish(self) -> None:
        s = self._make(version="1.8.0")
        events = self._events(s)
        s.start()
        self.assertTrue(_wait_until(lambda: s._elapsed > 0.0, 0.8))
        elapsed_before = s._elapsed
        self.assertGreater(elapsed_before, 0.0)
        s.start()  # 已在显示：重复调用不应重置时钟或重建定时器
        self.assertGreaterEqual(s._elapsed, elapsed_before)
        self.assertTrue(s.isVisible())
        s.finish()
        self.assertEqual(events, [1])

        # 收尾后再次 start：当作新一轮加载，可以复用同一实例
        s.start()
        self.assertTrue(s.isVisible())
        self.assertTrue(s.is_animating)
        self.assertFalse(s.is_finished)
        self.assertTrue(_wait_until(lambda: s._elapsed > 0.0, 0.8))
        s.finish()
        self.assertEqual(events, [1, 1])
        self.assertFalse(s.isVisible())

    def test_close_event_stops_timer_and_finishes(self) -> None:
        """被外部关闭（如 Alt+F4）也必须停表并发 finished，不能让调用方等不到收尾。"""
        s = self._make(version="1.8.0")
        events = self._events(s)
        s.start()
        _spin(40)
        s.close()
        self.assertTrue(_wait_until(lambda: not s.isVisible(), 0.6))
        self.assertFalse(s._timer.isActive())
        self.assertFalse(s.is_animating)
        self.assertTrue(s.is_finished)
        self.assertEqual(events, [1])
        # 关闭后再走正常收尾路径：不重复发信号、不抛异常
        s.finish()
        s.finish_with(None)
        _spin(20)
        self.assertEqual(events, [1])

    # ------------------------------------------------------------------ 淡出收尾
    def test_finish_with_fades_out_nonblocking(self) -> None:
        s = self._make(version="1.8.0")
        fake = self._make_widget()
        events = self._events(s)
        s.start()
        _spin(50)
        self.assertTrue(s.isVisible())

        t0 = time.monotonic()
        s.finish_with(fake)
        call_s = time.monotonic() - t0
        self.assertLess(call_s, 0.15, "finish_with 必须非阻塞（淡出在事件循环里异步完成）")
        self.assertTrue(s.isVisible(), "刚调用时还在淡出，不应立刻消失")
        self.assertEqual(events, [], "淡出结束前不应发 finished")
        self.assertFalse(s._timer.isActive(), "淡出期间重绘定时器应已停止")

        self.assertTrue(_wait_until(lambda: not s.isVisible(), 1.4), "淡出应在超时前完成")
        self.assertTrue(s.is_finished)
        self.assertEqual(events, [1])
        self.assertFalse(s._timer.isActive())
        self.assertAlmostEqual(s._fade, 1.0, places=3)  # 收尾后复位，便于复用

        # 收尾之后重复调用/立即 finish 都安全
        s.finish_with(fake)
        s.finish()
        _spin(20)
        self.assertEqual(events, [1])
        self.assertFalse(s.isVisible())

    def test_finish_with_none_and_dead_window_are_robust(self) -> None:
        # 1) 不传窗口（None）：照常淡出收尾
        s = self._make(version="1.8.0")
        events = self._events(s)
        s.start()
        _spin(40)
        s.finish_with(None)
        self.assertTrue(_wait_until(lambda: not s.isVisible(), 1.4))
        self.assertEqual(events, [1])
        self.assertTrue(s.is_finished)

        # 2) 主窗口已关闭且底层对象已销毁：finish_with 仍应正常收尾
        s2 = self._make(version="1.8.0")
        events2 = self._events(s2)
        fake = QWidget()
        fake.show()
        self.app.processEvents()
        fake.close()
        fake.deleteLater()
        # 立即派发 DeferredDelete：Python 包装对象此后指向已销毁的 C++ 对象
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        s2.start()
        _spin(40)
        s2.finish_with(fake)  # 不应访问 window，不应抛 RuntimeError
        self.assertTrue(_wait_until(lambda: not s2.isVisible(), 1.4))
        self.assertTrue(s2.is_finished)
        self.assertEqual(events2, [1])

        # 3) 从未 start 的实例直接 finish_with：立即收尾并发一次 finished
        s3 = self._make(version="1.8.0")
        events3 = self._events(s3)
        s3.finish_with(self._make_widget())
        self.assertTrue(s3.is_finished)
        self.assertFalse(s3.isVisible())
        self.assertEqual(events3, [1])
        s3.finish()
        self.assertEqual(events3, [1])

    def test_finish_during_fade_finishes_immediately_once(self) -> None:
        s = self._make(version="1.8.0")
        fake = self._make_widget()
        events = self._events(s)
        s.start()
        s.finish_with(fake)
        self.assertTrue(s.isVisible(), "此时应在淡出途中")
        s.finish()  # 淡出途中要求立即收尾
        self.assertFalse(s.isVisible())
        self.assertTrue(s.is_finished)
        self.assertEqual(events, [1])
        _spin(230)  # 等原淡出时长过去，确认不会发第二次 finished
        self.assertEqual(events, [1])
        self.assertFalse(s.isVisible())

    # ------------------------------------------------------------------ 绘制：主题
    def test_paint_follows_theme_switch_at_runtime(self) -> None:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        s = self._make(version="1.8.0")
        s.set_status("正在加载模型…")
        s.start()
        _spin(50)

        # 先浅色（构造时）、再切深色：不重建 splash，仅主题切换后重绘即应跟随
        self._theme.apply(self.app, "light")
        _spin(40)
        pm_light = s.grab()
        self.assertFalse(pm_light.isNull())
        self.assertEqual((pm_light.width(), pm_light.height()), (WIDTH, HEIGHT))
        self.assertTrue(pm_light.hasAlphaChannel(), "透明底图应带 alpha 通道")
        self.assertTrue(pm_light.save(str(SHOT_DIR / "unittest_light.png")))
        img_light = pm_light.toImage()

        self._theme.apply(self.app, "dark")
        self._theme_name = self._theme.theme_name()
        self.assertEqual(self._theme_name, "dark")
        _spin(40)
        pm_dark = s.grab()
        self.assertFalse(pm_dark.isNull())
        self.assertTrue(pm_dark.hasAlphaChannel())
        self.assertTrue(pm_dark.save(str(SHOT_DIR / "unittest_dark.png")))
        img_dark = pm_dark.toImage()

        # 圆角外透明：左上角像素 alpha 为 0；卡面内部完全不透明
        for img in (img_light, img_dark):
            self.assertEqual(img.pixelColor(0, 0).alpha(), 0, "圆角外应透明")
            self.assertEqual(img.pixelColor(2, 2).alpha(), 0, "圆角外应透明")
            self.assertEqual(img.pixelColor(220, 124).alpha(), 255, "卡面应不透明")
            self.assertGreater(img.pixelColor(20, 20).alpha(), 0, "边缘应有柔和阴影")

        # 卡面底色随主题变化：取右下角纯底色区域（避开文字/进度条/光晕最强处）
        probe = (400, 224)
        surface_light = img_light.pixelColor(*probe)
        surface_dark = img_dark.pixelColor(*probe)
        self.assertGreater(surface_light.lightness(), 170, f"浅色卡面应明亮：{surface_light.name()}")
        self.assertLess(surface_dark.lightness(), 120, f"深色卡面应偏暗：{surface_dark.name()}")
        # 主色也不同：浅色蓝 #0067C0 / 深色青 #60CDFF
        self.assertNotEqual(self._theme.THEMES["light"].primary, self._theme.THEMES["dark"].primary)

        s.finish()
        self.assertTrue((SHOT_DIR / "unittest_light.png").stat().st_size > 1000)
        self.assertTrue((SHOT_DIR / "unittest_dark.png").stat().st_size > 1000)

    def test_determinate_progress_paints_fill(self) -> None:
        s = self._make(version="1.8.0")
        s.set_status("正在加载翻译模型…")
        s.set_progress(0.62)
        s.start()
        _spin(80)
        pm = s.grab()
        self.assertFalse(pm.isNull())
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        pm.save(str(SHOT_DIR / "unittest_progress.png"))
        img = pm.toImage()

        # 进度条轨道：x 50..390，y 193..197；62% 填充到 x≈261
        y = 195
        filled = img.pixelColor(150, y)
        unfilled = img.pixelColor(345, y)
        self.assertTrue(filled.blue() > filled.red() + 40, f"已填充段应为主色蓝：{filled.name()}")
        self.assertLess(abs(unfilled.blue() - unfilled.red()), 20, f"未填充段应为中性轨道：{unfilled.name()}")
        self.assertGreater(unfilled.lightness(), filled.lightness())

        # 把目标改到 100%：显示值是平滑逼近的，同一轮事件里不应瞬间跳满
        s.set_progress(1.0)
        jumped = s.grab().toImage().pixelColor(382, y)
        self.assertFalse(jumped.blue() > jumped.red() + 40, "进度变化应平滑过渡，不应瞬间跳变")
        self.assertEqual(s.progress_value, 1.0)
        s.finish()

        # 目标本来就是 100% 时，最右端也应被填满
        s_full = self._make(version="1.8.0")
        s_full.set_progress(1.0)
        s_full.start()
        _spin(50)
        img2 = s_full.grab().toImage()
        tail = img2.pixelColor(382, y)
        self.assertTrue(tail.blue() > tail.red() + 40, f"满进度时右端应被填充：{tail.name()}")
        s_full.finish()

    # ------------------------------------------------------------------ 绘制：标志 / 文案容错
    def test_logo_variants_paint(self) -> None:
        icon_path = ROOT / "assets" / "app.ico"
        png_path = ROOT / "assets" / "app.png"
        cases: list[tuple[str, object]] = [
            ("none", None),
            ("null_pixmap_fallback", QPixmap()),
            ("null_icon_fallback", QIcon()),
            ("path_str", str(png_path) if png_path.exists() else None),
            ("icon", QIcon(str(icon_path)) if icon_path.exists() else QIcon()),
            ("png_pixmap", QPixmap(str(png_path)) if png_path.exists() else QPixmap()),
        ]
        for name, logo in cases:
            with self.subTest(logo=name):
                s = self._make(version="1.8.0", logo=logo)
                s.set_status("正在加载模型…")
                # 传 null 资源 / 只有默认字标 / 真实图标，都应画出一张非空画面
                self.assertFalse(s.grab().isNull())
                s.finish()

    def test_high_dpi_logo_pixmap_is_scaled_as_a_whole(self) -> None:
        """带 devicePixelRatio 的高清 logo：整张图等比缩进方框，而不是只画左上角一块。"""
        pm = QPixmap(164, 164)  # 物理 164px、DPR 2 → 逻辑 82px
        pm.fill(QColor("#FF0000"))
        p = QPainter(pm)
        try:
            p.fillRect(82, 0, 82, 164, QColor("#0000FF"))  # 右半蓝、左半红
        finally:
            p.end()
        pm.setDevicePixelRatio(2.0)
        s = self._make(version="1.8.0", logo=pm)
        self.assertIsNotNone(s._logo_pm)
        self.assertEqual((s._logo_pm.width(), s._logo_pm.height()), (164, 164))
        img = s.grab().toImage()
        left = img.pixelColor(68, 72)
        right = img.pixelColor(114, 112)
        self.assertGreater(left.red(), 220, f"方框左侧应显示图的左半（红）：{left.name()}")
        self.assertLess(left.blue(), 40)
        self.assertGreater(right.blue(), 220, f"方框右侧应显示图的右半（蓝）：{right.name()}")
        self.assertLess(right.red(), 40)
        s.finish()

    def test_long_texts_are_elided_without_errors(self) -> None:
        s = self._make(
            app_name="同传小译超长应用名称演示" * 3,
            version="1.2.3-rc.1+build.20261218",
            logo=QIcon(str(ROOT / "assets" / "app.ico")),
        )
        s.set_status("正在加载一个名字非常非常长的模型文件，请稍候，不要关闭窗口…" * 2)
        s.set_progress(0.5)
        s.start()
        _spin(60)
        self.assertFalse(s.grab().isNull())
        s.set_progress(None)
        s.set_status("正在准备界面…")
        _spin(50)
        pm = s.grab()
        self.assertFalse(pm.isNull())
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        pm.save(str(SHOT_DIR / "unittest_long_text.png"))
        s.finish()
        self.assertFalse(s.isVisible())

    def test_progress_none_animates_sweep_between_grabs(self) -> None:
        """不确定进度：定时器推进时，不同时刻的画面确实在变化（动画在动，不是静态图）。"""
        s = self._make(version="1.8.0")
        s.set_status("正在准备界面…")
        s.start()
        self.assertIsNone(s.progress_value)
        self.assertTrue(_wait_until(lambda: s._elapsed >= 0.03, 0.8))
        a = s.grab().toImage()
        self.assertTrue(_wait_until(lambda: s._elapsed >= 0.24, 0.9))
        b = s.grab().toImage()
        self.assertFalse(a.isNull())
        self.assertFalse(b.isNull())
        # 两张图的进度条区域（y=190..199）必然有像素差异
        changed = 0
        for y in range(190, 200):
            for x in range(50, 392):
                if a.pixelColor(x, y) != b.pixelColor(x, y):
                    changed += 1
        self.assertGreater(changed, 30, f"不定进度条应有动画位移（仅 {changed} 个像素变化）")
        # 相位时钟单调推进且有限
        self.assertTrue(math.isfinite(s._elapsed))
        self.assertGreater(s._elapsed, 0.2)
        s.finish()

    def test_paint_follows_every_registered_palette(self) -> None:
        """theme.THEMES 里的每套调色板（含后续新增的传统色/高对比度）都应能直接绘制。"""
        s = self._make(version="1.8.0")
        s.set_status("正在加载模型…")
        themes = self._theme.THEMES
        self.assertGreaterEqual(len(themes), 2)
        for name in themes:
            with self.subTest(theme=name):
                self._theme.apply(self.app, name)
                self.assertEqual(self._theme.theme_name(), name)
                pm = s.grab()
                self.assertFalse(pm.isNull(), f"{name} 调色板绘制失败")
                self.assertEqual((pm.width(), pm.height()), (WIDTH, HEIGHT))
                self.assertTrue(pm.hasAlphaChannel())
                img = pm.toImage()
                self.assertEqual(img.pixelColor(0, 0).alpha(), 0, f"{name}: 圆角外应透明")
                self.assertEqual(img.pixelColor(220, 124).alpha(), 255, f"{name}: 卡面应不透明")
        s.finish()


if __name__ == "__main__":
    unittest.main(verbosity=2)
