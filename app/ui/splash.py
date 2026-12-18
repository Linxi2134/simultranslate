"""启动加载动画 SplashScreen：主题感知的圆角卡片 + QPainter 自绘动画。

在 QApplication 创建并套用主题之后、主窗口构造之前显示；全程不阻塞启动流程::

    from app.config import APP_NAME_CN, VERSION
    from app.ui import theme
    from app.ui.splash import SplashScreen

    theme.apply(app, settings.theme)
    splash = SplashScreen(app_name=APP_NAME_CN, version=VERSION)
    splash.set_status("正在加载模型…")
    splash.start()                 # 显示并启动重绘定时器，立即返回

    win = MainWindow(...)          # 启动期间可随时 set_status / set_progress
    win.show()
    splash.finish_with(win)        # 主窗口首帧显示后淡出（约 0.2s），非阻塞

约定：

- 颜色只在 ``paintEvent`` 里现取 :func:`app.ui.theme.theme`，运行中切换主题也会跟随；
  ``theme.THEMES`` 里的全部调色板（浅色/深色 Fluent、传统色、高对比度）都直接可用。
- 非阻塞：``start()/set_status()/set_progress()/finish_with()`` 都立即返回；
  ``finish()`` 立即收尾。淡出结束、被外部关闭或调用 ``finish()`` 时发出一次
  ``finished`` 信号；重复收尾安全，收尾后再次 ``start()`` 可复用。
- 自包含：不依赖 QMovie / GIF / QSS。``logo`` 为空时自绘圆角「译」字标；传入
  ``QPixmap`` / ``QIcon``（如 assets/app.ico）则显示真实应用图标。
- offscreen / 无屏幕也能绘制；``QSplashScreen`` 本身是独立顶层窗口，``parent``
  仅为签名兼容保留（调用方持有引用直至 ``finished``）。
"""
from __future__ import annotations

import math
import time
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QSplashScreen, QWidget

from app.ui import theme

__all__ = ["SplashScreen"]

# --------------------------------------------------------------------------
# 版式常量（逻辑像素；Qt 6 下随屏幕 DPR 自动放大）
# --------------------------------------------------------------------------
WINDOW_WIDTH = 440
WINDOW_HEIGHT = 248
SHADOW_MARGIN = 16.0
CARD_RADIUS = 20.0

CONTENT_LEFT = 50.0
CONTENT_RIGHT = WINDOW_WIDTH - CONTENT_LEFT  # 390

LOGO_TOP = 50.0
LOGO_SIZE = 82.0
LOGO_RADIUS = 18.0

TEXT_LEFT = 150.0
TITLE_TOP = 51.0
TITLE_HEIGHT = 36.0
TITLE_CENTER = TITLE_TOP + TITLE_HEIGHT / 2.0  # 69
EN_TOP = 92.0
EN_HEIGHT = 18.0
TAG_TOP = 113.0
TAG_HEIGHT = 18.0

STATUS_TOP = 159.0
STATUS_HEIGHT = 20.0
BAR_TOP = 193.0
BAR_HEIGHT = 4.0

CHIP_HEIGHT = 21.0
CHIP_PAD_X = 8.5

TAGLINE = "本地实时翻译 · 语音与屏幕"
ENGLISH_NAME = "SimulTranslate"

#: 声波装饰（右上角 5 根圆角竖条）
WAVE_BASE = (7.0, 13.0, 21.0, 13.5, 7.0)
WAVE_BAR_WIDTH = 3.0
WAVE_STEP = 5.6
WAVE_WIDTH = WAVE_STEP * (len(WAVE_BASE) - 1) + WAVE_BAR_WIDTH  # 25.4

#: 帧间隔（约 30fps：滑动条 + 呼吸点 + 声波都按真实时间计算，不依赖帧率）
FRAME_INTERVAL_MS = 33
#: 不确定进度滑动条的往返周期（秒）
SWEEP_PERIOD_S = 1.7
#: 淡出时长（毫秒）；OutCubic 缓动，前快后缓
FADE_DURATION_MS = 180
#: 启动画面至少完整展示的时长（秒）：滑动条一个往返周期是 1.7s，
#: 应用启动再快也让动画完整播完一轮再淡出（main.py 在显示主窗口前等够这个时长）。
SPLASH_MIN_SHOW_S = 1.7
#: 默认状态文字
DEFAULT_STATUS = "正在启动…"
DEFAULT_APP_NAME = "同传小译"


# --------------------------------------------------------------------------
# 颜色小工具
# --------------------------------------------------------------------------
def _rgba(color: QColor | str, alpha: float) -> QColor:
    """复制颜色并设置 0..1 透明度（不修改传入对象）。"""
    c = QColor(color)
    c.setAlphaF(max(0.0, min(1.0, float(alpha))))
    return c


def _mix(a: QColor | str, b: QColor | str, ratio: float) -> QColor:
    """按比例混合两色；``ratio`` = 0 取 a，= 1 取 b。"""
    ca, cb = QColor(a), QColor(b)
    r = max(0.0, min(1.0, float(ratio)))
    return QColor(
        round(ca.red() + (cb.red() - ca.red()) * r),
        round(ca.green() + (cb.green() - ca.green()) * r),
        round(ca.blue() + (cb.blue() - ca.blue()) * r),
        round(ca.alpha() + (cb.alpha() - ca.alpha()) * r),
    )


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _format_version(version: str) -> str:
    """版本徽标文案：非空时统一带小写 ``v`` 前缀（``1.8.0`` → ``v1.8.0``）。"""
    text = str(version or "").strip()
    if not text:
        return ""
    if text[0] in ("v", "V"):
        return "v" + text[1:].strip()
    return "v" + text


# --------------------------------------------------------------------------
# 启动加载动画
# --------------------------------------------------------------------------
class SplashScreen(QSplashScreen):
    """启动加载动画窗口（无边框、置顶、圆角、半透明阴影、主题自适应）。

    尺寸 440×248：中心是一张留了 16px 阴影边的圆角卡片，内含自绘「译」字标
    （或传入的真实应用图标）、标题 / 英文名 / 版本徽标、状态提示与一条细的
    不确定进度条。进度条为 ``None`` 时由滑动光条 + 右侧三点呼吸表示"处理中"；
    给定 ``0..1`` 数值时切换为确定进度并显示百分比。
    """

    #: 隐藏 / 收尾完成时发出一次（再次 start 后可再次发出）
    finished = Signal()

    WIDTH = WINDOW_WIDTH
    HEIGHT = WINDOW_HEIGHT
    FRAME_MS = FRAME_INTERVAL_MS
    FADE_MS = FADE_DURATION_MS

    def __init__(
        self,
        app_name: str = DEFAULT_APP_NAME,
        version: str = "",
        *,
        logo: QPixmap | QIcon | None = None,
        parent: QWidget | None = None,
    ) -> None:
        # 透明 ARGB 底图：QSplashScreen 只有拿到带 alpha 的 pixmap 才会开启
        # WA_TranslucentBackground，圆角外的区域才能真正透出桌面。
        base = QPixmap(WINDOW_WIDTH, WINDOW_HEIGHT)
        base.fill(Qt.GlobalColor.transparent)
        flags = (
            Qt.WindowType.SplashScreen
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        super().__init__(base, flags)

        # QSplashScreen 始终是独立顶层窗口（构造函数没有 parent 形参），
        # 这里的 parent 只为调用签名兼容保留；由调用方持有引用即可。
        del parent

        self.setObjectName("SplashScreen")
        self._app_name: str = str(app_name) if app_name is not None else DEFAULT_APP_NAME
        self._version_text: str = _format_version(version)
        self.setWindowTitle(self._app_name or ENGLISH_NAME)
        self.setAccessibleName(self._app_name or ENGLISH_NAME)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFixedSize(WINDOW_WIDTH, WINDOW_HEIGHT)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        # ---- 状态 ----
        self._status: str = DEFAULT_STATUS
        self._progress: float | None = None  # None = 不确定进度
        self._display_progress: float = 0.0  # 确定进度的平滑显示值
        self._elapsed: float = 0.0  # 动画相位时钟（秒）
        self._last_tick: float = time.monotonic()

        # ---- 生命周期 ----
        self._running: bool = False
        self._closing: bool = False  # 正在淡出
        self._finished: bool = False  # 收尾（隐藏 + 发 finished）后为 True；再次 start() 复位
        self._fade: float = 1.0
        self._fade_anim: QVariantAnimation | None = None

        # ---- 资源 ----
        self._logo_pm: QPixmap | None = self._resolve_logo(logo)
        self._build_fonts()

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(FRAME_INTERVAL_MS)
        self._timer.timeout.connect(self._on_tick)

    # ------------------------------------------------------------------ 只读属性
    @property
    def app_name(self) -> str:
        """标题行的应用名（构造后不变）。"""
        return self._app_name

    @property
    def version_text(self) -> str:
        """版本徽标上的文案（如 ``v1.8.0``；未传版本时为空串）。"""
        return self._version_text

    @property
    def status_text(self) -> str:
        """当前状态提示文字。"""
        return self._status

    @property
    def progress_value(self) -> float | None:
        """当前进度目标：``0..1`` 或 ``None``（不确定进度）。"""
        return self._progress

    @property
    def is_animating(self) -> bool:
        """重绘定时器是否在跑（仅 ``start()`` 后且未收尾时为 True）。"""
        return self._timer.isActive()

    @property
    def is_finished(self) -> bool:
        """是否已完成收尾（隐藏且 ``finished`` 已发出）。"""
        return self._finished

    # ------------------------------------------------------------------ 对外接口
    def set_status(self, text: str) -> None:
        """更新状态提示小字（如「正在加载模型…」「正在准备界面…」）；随时可调。"""
        self._status = " ".join(str(text).split()) if text is not None else ""
        try:
            self.setAccessibleDescription(self._status)
        except Exception:  # noqa: BLE001 - 无障碍描述失败不影响显示
            pass
        if not self._closing:
            self.update()

    def set_progress(self, value: float | None) -> None:
        """设置进度：``0..1`` 为确定进度（越界自动截断），``None`` 为不确定进度。

        非数值 / NaN / 无穷大按 ``None`` 处理。确定进度变化时进度条会平滑追上；
        从不确定切回确定（或未启动时）直接对齐到目标值，不做回放。
        """
        target = self._coerce_progress(value)
        was_indeterminate = self._progress is None
        self._progress = target
        if target is None:
            self._display_progress = 0.0
        elif was_indeterminate or not self._running:
            self._display_progress = target
        else:
            self._display_progress = _clamp01(self._display_progress)
        if not self._closing:
            self.update()

    def start(self) -> None:
        """显示启动画面并启动动画定时器（非阻塞）。已在显示则重复调用无效果。"""
        if self._running and self.isVisible() and not self._closing:
            return
        self._stop_fade()
        self._finished = False
        self._closing = False
        self._running = True
        self._fade = 1.0
        self._elapsed = 0.0
        self._last_tick = time.monotonic()
        self._display_progress = self._progress if self._progress is not None else 0.0
        self._center_on_screen()
        self.show()
        try:
            self.raise_()
        except Exception:  # noqa: BLE001 - 置顶失败不影响显示
            pass
        self._timer.start()
        self.update()

    def finish_with(self, window: QWidget | None = None) -> None:
        """主窗口显示后调用：淡出并收尾，立即返回（约 0.2s 后隐藏并发出 ``finished``）。

        ``window`` 只表示"主窗口已经显示"（可为 ``None``）；这里不读写它，因此
        主窗口已关闭甚至底层对象已销毁也不会影响收尾。若画面当前不可见则直接
        走 :meth:`finish`；淡出途中或已经收尾时重复调用无副作用。
        """
        if self._finished or self._closing:
            return
        if not self.isVisible():
            self.finish()
            return
        self._closing = True
        self._timer.stop()
        self._running = False
        try:
            anim = QVariantAnimation(self)
            anim.setStartValue(1.0)
            anim.setEndValue(0.0)
            anim.setDuration(FADE_DURATION_MS)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(self._on_fade_value)
            anim.finished.connect(self._on_fade_finished)
            self._fade_anim = anim
            anim.start()
            try:
                self.raise_()
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001 - 动画引擎不可用时立即收尾，绝不悬挂
            self.finish()

    def finish(self) -> None:
        """立即收尾：停表、停淡出、隐藏并发出 ``finished``（可重复调用）。"""
        if self._finished and self._fade_anim is None:
            return
        self._finalize()

    # ------------------------------------------------------------------ 生命周期内部
    def _finalize(self) -> None:
        """统一收尾：停表 / 停淡出 / 隐藏 / 发 ``finished``；重复进入只会发一次信号。"""
        should_emit = not self._finished
        # 先置位再 hide()：hideEvent 里看到 _finished 就不会递归收尾
        self._finished = True
        self._stop_fade()
        self._timer.stop()
        self._running = False
        self._closing = False
        self._fade = 1.0
        try:
            self.hide()
        except RuntimeError:
            pass
        if should_emit:
            try:
                self.finished.emit()
            except RuntimeError:  # pragma: no cover - 底层对象已销毁时忽略
                pass

    def _stop_fade(self) -> None:
        anim = self._fade_anim
        self._fade_anim = None
        if anim is None:
            return
        try:
            anim.stop()
        except RuntimeError:
            pass
        try:
            anim.valueChanged.disconnect(self._on_fade_value)
            anim.finished.disconnect(self._on_fade_finished)
        except (RuntimeError, TypeError):
            pass
        try:
            anim.deleteLater()
        except RuntimeError:
            pass

    def _on_fade_value(self, value: object) -> None:
        try:
            self._fade = _clamp01(float(value))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            self._fade = 0.0
        if not self._finished:
            self.update()

    def _on_fade_finished(self) -> None:
        self._complete_finish()

    def _complete_finish(self) -> None:
        """淡出结束：清理动画、隐藏窗口、发信号。"""
        self._finalize()

    def _on_tick(self) -> None:
        now = time.monotonic()
        dt = min(0.25, max(0.0, now - self._last_tick))
        self._last_tick = now
        self._elapsed += dt
        if self._progress is not None:
            # 指数平滑：时间常数约 85ms，进度条不会"跳变"
            k = 1.0 - math.exp(-dt / 0.085) if dt > 0.0 else 0.0
            self._display_progress += (self._progress - self._display_progress) * k
            if abs(self._progress - self._display_progress) < 0.002:
                self._display_progress = self._progress
        self.update()

    # ------------------------------------------------------------------ Qt 事件
    def event(self, event: QEvent) -> bool:  # noqa: N802 - Qt 命名
        """绕过 QSplashScreen 自带的「显示时忙等」逻辑。

        Qt 的 ``QSplashScreen::event()`` 在收到 ``QEvent::Show`` 时会调用
        ``waitForWidgetMapped(self)`` 空转最长约 1 秒（还带 processEvents 重入），
        对"启动动画"来说等于白等一秒。这里把 Show 事件直接交给 ``QWidget.event``
        处理：窗口照常显示/置顶/居中，``start()`` 立即返回，不再白等那一秒
        （首次绘制时的字体初始化开销另计，之后每次启动 ``start()`` 约十几毫秒）。
        """
        if event.type() == QEvent.Type.Show:
            return QWidget.event(self, event)
        return super().event(event)

    def showEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._center_on_screen()

    def closeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt 命名
        # 被外部关闭（Alt+F4 / 父窗口销毁 / 会话结束）时也要停表并发 finished，避免调用方悬挂
        should_emit = not self._finished
        self._finished = True
        self._stop_fade()
        self._timer.stop()
        self._running = False
        self._closing = False
        self._fade = 1.0
        if should_emit:
            try:
                self.finished.emit()
            except RuntimeError:  # pragma: no cover
                pass
        super().closeEvent(event)

    def hideEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt 命名
        # 外部直接 hide()（未走 finish）：同样停表并发 finished，避免定时器空转、调用方等不到信号
        super().hideEvent(event)
        if not self._finished:
            self.finish()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # 基类 QSplashScreen 会在这里 hide()；加载中误点不应让画面消失而定时器还空转
        event.ignore()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.ignore()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.ignore()

    # ------------------------------------------------------------------ 初始化辅助
    def _resolve_logo(self, logo: object) -> QPixmap | None:
        """把 ``logo`` 参数解析成一张非空位图；无法解析时返回 None（回退自绘字标）。"""
        if logo is None:
            return None
        try:
            if isinstance(logo, QIcon):
                if logo.isNull():
                    return None
                # 高分屏：按主屏 DPR 取图，而非固定 1x，保证 150%/200% 缩放下图标依然清晰
                try:
                    dpr = float(self.devicePixelRatioF())
                except Exception:  # noqa: BLE001
                    dpr = 1.0
                try:
                    screen = QGuiApplication.primaryScreen()
                    if screen is not None:
                        dpr = max(dpr, float(screen.devicePixelRatio()))
                except Exception:  # noqa: BLE001
                    pass
                dpr = max(1.0, dpr)
                pm = logo.pixmap(QSize(int(LOGO_SIZE), int(LOGO_SIZE)), dpr)
                return self._plain_pixmap(pm)
            if isinstance(logo, QPixmap):
                return self._plain_pixmap(logo)
            if isinstance(logo, (str, Path)):
                path = Path(logo)
                if path.is_file():
                    return self._plain_pixmap(QPixmap(str(path)))
        except Exception:  # noqa: BLE001 - 图标读取失败回退自绘字标
            return None
        return None

    @staticmethod
    def _plain_pixmap(pm: QPixmap | None) -> QPixmap | None:
        """把带 devicePixelRatio 的位图归一成 1x 像素图。

        之后 ``_paint_logo_pixmap`` 统一按物理像素数等比缩放进 82 逻辑像素的方框，
        不依赖 QPainter 对高 DPR 源矩形（source rect）的解释，高分屏/普通屏都清晰。
        """
        if pm is None or pm.isNull():
            return None
        try:
            if abs(float(pm.devicePixelRatio()) - 1.0) > 1e-6:
                pm = QPixmap(pm)
                pm.setDevicePixelRatio(1.0)
        except Exception:  # noqa: BLE001 - DPR 读取失败时按原图使用
            return None if pm.isNull() else pm
        return None if pm.isNull() else pm

    def _coerce_progress(self, value: object) -> float | None:
        if value is None:
            return None
        try:
            v = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        if not math.isfinite(v):
            return None
        return _clamp01(v)

    def _build_fonts(self) -> None:
        """按主题字体族构建并缓存各层级 QFont（paint 时不再查字体库）。"""
        try:
            display = theme.display_font_family() or "Segoe UI"
            body = theme.font_family() or "Segoe UI"
        except Exception:  # noqa: BLE001 - 字体库不可用时退回静态回退名
            display, body = "Segoe UI", "Segoe UI"
        cjk = ["Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC"]
        self._f_title = self._make_font(27, QFont.Weight.Bold, [display, *cjk])
        self._f_en = self._make_font(12, QFont.Weight.Medium, [body, *cjk], tracking=1.7)
        self._f_tag = self._make_font(12, QFont.Weight.Normal, [body, *cjk])
        self._f_status = self._make_font(13, QFont.Weight.Medium, [body, *cjk])
        self._f_chip = self._make_font(11, QFont.Weight.DemiBold, [body, *cjk], tracking=0.3)
        self._f_percent = self._make_font(12, QFont.Weight.DemiBold, [body, *cjk], tracking=0.4)
        self._f_glyph = self._make_font(46, QFont.Weight.Bold, [*cjk, display])

    @staticmethod
    def _make_font(
        pixel: int, weight: QFont.Weight, families: list[str], tracking: float = 0.0
    ) -> QFont:
        font = QFont()
        font.setFamilies([f for f in families if f])
        font.setPixelSize(pixel)
        font.setWeight(weight)
        font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
        if tracking:
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, tracking)
        return font

    def _center_on_screen(self) -> None:
        """居中到主屏（没有屏幕信息时保持当前位置，不抛异常）。"""
        try:
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                return
            geo = screen.geometry()
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + (geo.height() - self.height()) // 2
            self.move(x, y)
        except Exception:  # noqa: BLE001 - 无屏幕 / offscreen 下居中失败不影响显示
            pass

    # ------------------------------------------------------------------ 绘制入口
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            # 主题在绘制时现取：theme.apply 在 splash 构造前后调用都能立即生效
            t = theme.theme()
            opacity = _clamp01(self._fade)
            if opacity <= 0.0:
                return
            painter.setOpacity(opacity)
            card = QRectF(
                SHADOW_MARGIN,
                SHADOW_MARGIN,
                WINDOW_WIDTH - 2.0 * SHADOW_MARGIN,
                WINDOW_HEIGHT - 2.0 * SHADOW_MARGIN,
            )
            self._paint_shadow(painter, t, card)
            self._paint_card(painter, t, card)
            self._paint_logo(painter, t, QRectF(CONTENT_LEFT, LOGO_TOP, LOGO_SIZE, LOGO_SIZE))
            self._paint_header(painter, t)
            self._paint_status(painter, t)
            self._paint_progress(painter, t)
        finally:
            painter.end()

    # ------------------------------------------------------------------ 绘制：阴影 / 卡片
    def _paint_shadow(self, painter: QPainter, t: theme.Theme, card: QRectF) -> None:
        """在透明边距里叠多层低透明度圆角矩形，近似柔和投影（不依赖平台模糊）。"""
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        layers = 13
        strength = 0.066 if not t.dark else 0.13
        max_spread = 11.0
        offset_y = 4.0
        for k in range(layers, 0, -1):
            frac = 1.0 - k / (layers + 0.6)
            spread = max_spread * k / layers
            alpha = strength * (frac**1.8)
            painter.setBrush(QColor(0, 0, 0, int(round(255.0 * alpha))))
            rect = card.adjusted(-spread, -spread + offset_y, spread, spread + offset_y)
            radius = CARD_RADIUS + spread * 0.72
            painter.drawRoundedRect(rect, radius, radius)
        painter.restore()

    def _paint_card(self, painter: QPainter, t: theme.Theme, card: QRectF) -> None:
        primary = QColor(t.primary)
        panel, bg = QColor(t.panel), QColor(t.bg)
        path = QPainterPath()
        path.addRoundedRect(card, CARD_RADIUS, CARD_RADIUS)

        # 卡面：面板色 → 向窗口底色轻微过渡，顶部略亮
        gradient = QLinearGradient(card.topLeft(), card.bottomLeft())
        if t.dark:
            gradient.setColorAt(0.0, _mix(panel, "#FFFFFF", 0.055))
            gradient.setColorAt(1.0, _mix(panel, bg, 0.42))
        else:
            gradient.setColorAt(0.0, _mix(panel, "#FFFFFF", 0.0))
            gradient.setColorAt(1.0, _mix(panel, bg, 0.70))
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.fillPath(path, gradient)

        # 圆角内的氛围光：右上主光 + 左下淡淡的呼应，让纯色卡面不死板
        painter.setClipPath(path)
        warm = 0.20 if not t.dark else 0.17
        glow_tr = QRadialGradient(QPointF(card.right() - 16.0, card.top() + 2.0), 238.0)
        glow_tr.setColorAt(0.0, _rgba(primary, warm))
        glow_tr.setColorAt(0.42, _rgba(primary, warm * 0.40))
        glow_tr.setColorAt(1.0, _rgba(primary, 0.0))
        painter.fillRect(card, glow_tr)

        cool = 0.095 if not t.dark else 0.075
        glow_bl = QRadialGradient(QPointF(card.left() + 4.0, card.bottom() + 2.0), 210.0)
        glow_bl.setColorAt(0.0, _rgba(primary, cool))
        glow_bl.setColorAt(0.55, _rgba(primary, cool * 0.35))
        glow_bl.setColorAt(1.0, _rgba(primary, 0.0))
        painter.fillRect(card, glow_bl)

        # 深色主题：顶部一条极细的玻璃高光
        if t.dark:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(255, 255, 255, 26), 1.0))
            y = card.top() + 0.75
            painter.drawLine(QPointF(card.left() + CARD_RADIUS, y), QPointF(card.right() - CARD_RADIUS, y))
        painter.restore()

        # 1px 描边：比面板略深，暗色主题再抬一点亮度保证边缘可见
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if t.dark:
            border = _mix(t.border_strong, "#FFFFFF", 0.10)
        else:
            border = _mix(t.border, t.border_strong, 0.65)
        border.setAlphaF(0.95)
        painter.setPen(QPen(border, 1.0))
        inner = card.adjusted(0.5, 0.5, -0.5, -0.5)
        painter.drawRoundedRect(inner, CARD_RADIUS - 0.5, CARD_RADIUS - 0.5)
        painter.restore()

    # ------------------------------------------------------------------ 绘制：标志
    def _paint_logo(self, painter: QPainter, t: theme.Theme, rect: QRectF) -> None:
        primary = QColor(t.primary)
        # 标志下方的柔和主色投影（亮色是蓝色软影，暗色是青色微光）
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        layers = 9
        strength = 0.060 if not t.dark else 0.072
        for k in range(layers, 0, -1):
            frac = 1.0 - k / (layers + 0.8)
            spread = k * 1.15
            alpha = strength * (frac**1.7)
            painter.setBrush(_rgba(primary, alpha))
            # 下方比上方铺得更开，视觉上光源在上
            grow_rect = rect.adjusted(-spread, -spread * 0.45 + 3.0, spread, spread + 5.0)
            radius = LOGO_RADIUS + spread * 0.65
            painter.drawRoundedRect(grow_rect, radius, radius)
        painter.restore()

        if self._logo_pm is not None and not self._logo_pm.isNull():
            self._paint_logo_pixmap(painter, rect)
            return

        # ---- 自绘圆角方标：主题主色渐变 + 高光 + 「译」----
        tile = QPainterPath()
        tile.addRoundedRect(rect, LOGO_RADIUS, LOGO_RADIUS)
        painter.save()
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        gradient.setColorAt(0.0, QColor(t.primary_hover))
        gradient.setColorAt(0.52, primary)
        gradient.setColorAt(1.0, QColor(t.primary_pressed))
        painter.fillPath(tile, gradient)
        painter.setClipPath(tile)

        # 左上角柔和高光
        sheen = QRadialGradient(QPointF(rect.left() + 18.0, rect.top() + 0.0), rect.width() * 0.98)
        sheen.setColorAt(0.0, QColor(255, 255, 255, 82 if not t.dark else 104))
        sheen.setColorAt(0.50, QColor(255, 255, 255, 20))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(rect, sheen)

        # 底部内阴影，给色块一点厚度
        shade = QLinearGradient(QPointF(0.0, rect.bottom() - 18.0), QPointF(0.0, rect.bottom()))
        shade.setColorAt(0.0, QColor(0, 0, 0, 0))
        shade.setColorAt(1.0, QColor(0, 0, 0, 30 if not t.dark else 20))
        painter.fillRect(QRectF(rect.left(), rect.bottom() - 18.0, rect.width(), 18.0), shade)
        painter.restore()

        # 内侧 1px 亮边
        painter.save()
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(255, 255, 255, 52 if not t.dark else 84), 1.0))
        inner = rect.adjusted(0.5, 0.5, -0.5, -0.5)
        painter.drawRoundedRect(inner, LOGO_RADIUS - 0.5, LOGO_RADIUS - 0.5)
        painter.restore()

        # 「译」字：大号粗体；按字形墨迹包围盒居中（不是按行框，避免视觉上偏上/偏左）
        painter.save()
        painter.setFont(self._f_glyph)
        painter.setPen(QColor(t.on_primary))
        ink = QFontMetricsF(self._f_glyph).tightBoundingRect("译")
        origin = QPointF(
            rect.center().x() - ink.center().x(),
            rect.center().y() - ink.center().y(),
        )
        painter.drawText(origin, "译")
        painter.restore()

    def _paint_logo_pixmap(self, painter: QPainter, rect: QRectF) -> None:
        """把传入的应用图标等比居中绘制到 ``rect``，并裁成圆角。"""
        pm = self._logo_pm
        if pm is None or pm.isNull() or pm.width() <= 0 or pm.height() <= 0:
            return
        scale = min(rect.width() / pm.width(), rect.height() / pm.height())
        w, h = pm.width() * scale, pm.height() * scale
        target = QRectF(rect.center().x() - w / 2.0, rect.center().y() - h / 2.0, w, h)
        radius = LOGO_RADIUS * min(w, h) / LOGO_SIZE
        clip = QPainterPath()
        clip.addRoundedRect(target, radius, radius)
        painter.save()
        painter.setClipPath(clip)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(target, pm, QRectF(0.0, 0.0, float(pm.width()), float(pm.height())))
        painter.restore()

    # ------------------------------------------------------------------ 绘制：标题区
    def _paint_header(self, painter: QPainter, t: theme.Theme) -> None:
        primary = QColor(t.primary)
        right = CONTENT_RIGHT
        gap = 10.0
        title_fm = QFontMetricsF(self._f_title)
        chip_fm = QFontMetricsF(self._f_chip)

        # ---- 标题 / 版本徽标排版：标题优先完整显示；空间不足先压缩徽标，再省略标题 ----
        # 右上角声波是纯装饰：标题+徽标让不出位置时最先省略它，不挤占正文。
        avail = max(0.0, right - TEXT_LEFT)
        full_title_w = title_fm.horizontalAdvance(self._app_name) if self._app_name else 0.0
        chip_raw = self._version_text
        chip_full_w = (
            chip_fm.horizontalAdvance(chip_raw) + CHIP_PAD_X * 2.0 if chip_raw else 0.0
        )
        # 长标题时给徽标保留的最小宽度（约能放下 "v1.0" 加内边距），其余让给标题
        min_chip_w = min(chip_full_w, 46.0) if chip_raw else 0.0
        title_max_w = max(0.0, avail - (min_chip_w + gap if chip_raw else 0.0))
        if full_title_w <= title_max_w:
            title = self._app_name
            title_w = full_title_w
        else:
            title = title_fm.elidedText(self._app_name, Qt.TextElideMode.ElideRight, title_max_w)
            title_w = min(title_fm.horizontalAdvance(title), title_max_w) if title else 0.0

        chip_label = ""
        chip_w = 0.0
        if chip_raw:
            chip_avail = max(0.0, avail - title_w - gap)
            chip_label = chip_fm.elidedText(
                chip_raw, Qt.TextElideMode.ElideRight, max(0.0, chip_avail - CHIP_PAD_X * 2.0)
            )
            if chip_label:
                chip_w = min(chip_fm.horizontalAdvance(chip_label) + CHIP_PAD_X * 2.0, chip_avail)

        # ---- 标题：同传小译 ----
        painter.save()
        if title:
            painter.setFont(self._f_title)
            painter.setPen(QColor(t.text))
            painter.drawText(
                QRectF(TEXT_LEFT, TITLE_TOP, max(1.0, title_w + 2.0), TITLE_HEIGHT),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                title,
            )

        # ---- 版本徽标：主色淡底 + 主色描边的胶囊 ----
        chip_right = TEXT_LEFT + title_w
        if chip_label and chip_w > 0.0:
            chip_x = TEXT_LEFT + title_w + gap
            chip_rect = QRectF(chip_x, TITLE_CENTER - CHIP_HEIGHT / 2.0, chip_w, CHIP_HEIGHT)
            chip_right = chip_rect.right()
            pill = QPainterPath()
            inset = chip_rect.adjusted(0.5, 0.5, -0.5, -0.5)
            pill.addRoundedRect(inset, inset.height() / 2.0, inset.height() / 2.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_rgba(primary, 0.105 if not t.dark else 0.16))
            painter.drawPath(pill)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(_rgba(primary, 0.34 if not t.dark else 0.48), 1.0))
            painter.drawPath(pill)
            painter.setFont(self._f_chip)
            painter.setPen(primary)
            painter.drawText(chip_rect, Qt.AlignmentFlag.AlignCenter, chip_label)
        painter.restore()

        # ---- 右上角声波装饰：只在不挤占标题/徽标时绘制 ----
        if chip_right + 12.0 <= right - WAVE_WIDTH + 0.01:
            self._paint_wave(painter, t, right, TITLE_CENTER)

        # ---- 英文名 + 一句说明 ----
        painter.save()
        text_w = max(1.0, right - TEXT_LEFT)
        painter.setFont(self._f_en)
        painter.setPen(_rgba(t.muted, 0.96))
        painter.drawText(
            QRectF(TEXT_LEFT + 1.0, EN_TOP, text_w, EN_HEIGHT),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            ENGLISH_NAME,
        )
        painter.setFont(self._f_tag)
        painter.setPen(_rgba(t.faint, 0.94))
        painter.drawText(
            QRectF(TEXT_LEFT + 1.0, TAG_TOP, text_w, TAG_HEIGHT),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            TAGLINE,
        )
        painter.restore()

    def _paint_wave(self, painter: QPainter, t: theme.Theme, right: float, center_y: float) -> None:
        """右上角的 5 根圆角声波条：随动画相位轻微起伏，呼应以语音/声音为核心的功能。"""
        primary = QColor(t.primary)
        alphas = (0.46, 0.68, 0.90, 0.68, 0.46)
        phase = self._elapsed * (2.0 * math.pi / 1.45)
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        for i, base_h in enumerate(WAVE_BASE):
            wave = 0.5 + 0.5 * math.sin(phase - i * 0.85)
            height = base_h * (0.62 + 0.38 * wave)
            cx = right - WAVE_BAR_WIDTH / 2.0 - (len(WAVE_BASE) - 1 - i) * WAVE_STEP
            rect = QRectF(cx - WAVE_BAR_WIDTH / 2.0, center_y - height / 2.0, WAVE_BAR_WIDTH, height)
            painter.setBrush(_rgba(primary, alphas[i] * (0.88 if not t.dark else 0.94)))
            painter.drawRoundedRect(rect, WAVE_BAR_WIDTH / 2.0, WAVE_BAR_WIDTH / 2.0)
        painter.restore()

    # ------------------------------------------------------------------ 绘制：状态行 / 进度条
    def _paint_status(self, painter: QPainter, t: theme.Theme) -> None:
        row = QRectF(CONTENT_LEFT, STATUS_TOP, CONTENT_RIGHT - CONTENT_LEFT, STATUS_HEIGHT)
        primary = QColor(t.primary)
        painter.save()
        if self._progress is not None:
            # 确定进度：右侧显示百分比（与下方进度条同一目标值）
            pct = f"{int(round(_clamp01(self._display_progress) * 100.0))}%"
            painter.setFont(self._f_percent)
            painter.setPen(primary)
            painter.drawText(
                row, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, pct
            )
            text_w = row.width() - 52.0
        else:
            # 不确定进度：右侧三颗依次明暗呼吸的主色圆点
            self._paint_dots(painter, primary, row)
            text_w = row.width() - 32.0

        painter.setFont(self._f_status)
        painter.setPen(QColor(t.muted))
        fm = QFontMetricsF(self._f_status)
        text = fm.elidedText(self._status, Qt.TextElideMode.ElideRight, max(0.0, text_w))
        painter.drawText(
            QRectF(row.left(), row.top(), max(0.0, text_w), row.height()),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
        painter.restore()

    def _paint_dots(self, painter: QPainter, primary: QColor, row: QRectF) -> None:
        cy = row.center().y() + 0.5
        radius = 2.1
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        for i in range(3):
            cx = CONTENT_RIGHT - radius - (2 - i) * 7.0
            phase = (self._elapsed * 1.35 - i * 0.17) % 1.0
            wave = 0.5 - 0.5 * math.cos(2.0 * math.pi * phase)
            alpha = 0.22 + 0.72 * (wave**1.4)
            painter.setBrush(_rgba(primary, alpha))
            painter.drawEllipse(QPointF(cx, cy), radius, radius)
        painter.restore()

    def _paint_progress(self, painter: QPainter, t: theme.Theme) -> None:
        track = QRectF(CONTENT_LEFT, BAR_TOP, CONTENT_RIGHT - CONTENT_LEFT, BAR_HEIGHT)
        radius = BAR_HEIGHT / 2.0
        primary = QColor(t.primary)
        head = _mix(primary, "#FFFFFF", 0.26 if not t.dark else 0.42)
        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        # 轨道
        track_color = _rgba(t.text, 0.09) if not t.dark else QColor(255, 255, 255, 30)
        painter.setBrush(track_color)
        painter.drawRoundedRect(track, radius, radius)

        if self._progress is None:
            self._paint_sweep(painter, track, radius, primary, head)
        else:
            self._paint_determinate(painter, track, radius, primary, head)
        painter.restore()

    def _paint_determinate(
        self, painter: QPainter, track: QRectF, radius: float, primary: QColor, head: QColor
    ) -> None:
        value = _clamp01(self._display_progress)
        if value <= 0.0:
            return
        width = max(BAR_HEIGHT, track.width() * value)
        fill = QRectF(track.left(), track.top(), min(width, track.width()), BAR_HEIGHT)
        gradient = QLinearGradient(fill.topLeft(), fill.topRight())
        gradient.setColorAt(0.0, primary)
        gradient.setColorAt(0.62, primary)
        gradient.setColorAt(1.0, head)
        # 轻微主色光晕
        halo = fill.adjusted(-2.0, -2.5, 2.0, 2.5)
        painter.setBrush(_rgba(primary, 0.14))
        painter.drawRoundedRect(halo, radius + 2.5, radius + 2.5)
        painter.setBrush(gradient)
        painter.drawRoundedRect(fill, radius, radius)

    def _paint_sweep(
        self, painter: QPainter, track: QRectF, radius: float, primary: QColor, head: QColor
    ) -> None:
        """不确定进度：一段带拖尾渐变的圆角光条在轨道内往返滑动、同时伸缩。

        用余弦相位：两端自动减速，中段最快；位置/宽度只由 ``_elapsed`` 决定，
        因此定时器抖动或掉帧时动画仍然连贯。
        """
        phase = (self._elapsed % SWEEP_PERIOD_S) / SWEEP_PERIOD_S
        u = 0.5 - 0.5 * math.cos(2.0 * math.pi * phase)
        width = track.width() * (0.17 + 0.15 * math.sin(math.pi * u))
        left = track.left() + u * (track.width() - width)
        seg = QRectF(left, track.top(), width, BAR_HEIGHT)

        # 两圈渐隐光晕 + 主体
        for grow, strength in ((3.0, 0.24), (1.7, 0.42)):
            glow = seg.adjusted(-grow, -grow, grow, grow)
            painter.setBrush(self._sweep_gradient(glow, primary, head, strength))
            painter.drawRoundedRect(glow, radius + grow, radius + grow)
        painter.setBrush(self._sweep_gradient(seg, primary, head, 1.0))
        painter.drawRoundedRect(seg, radius, radius)

    @staticmethod
    def _sweep_gradient(rect: QRectF, primary: QColor, head: QColor, strength: float) -> QLinearGradient:
        """左淡右实的拖尾渐变：尾部透明，前端保持主色并向亮色过渡。"""
        gradient = QLinearGradient(rect.topLeft(), rect.topRight())
        gradient.setColorAt(0.0, _rgba(primary, 0.0))
        gradient.setColorAt(0.20, _rgba(primary, 0.20 * strength))
        gradient.setColorAt(0.52, _rgba(primary, 0.86 * strength))
        gradient.setColorAt(0.84, _rgba(primary, 1.0 * strength))
        gradient.setColorAt(1.0, _rgba(head, 1.0 * strength))
        return gradient


# 主题切换时无需额外注册回调：paintEvent 每帧都从 theme.theme() 取色。
