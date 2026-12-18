"""屏幕翻译悬浮面板：贴合框选区域，显示 OCR 原文 / 译文，可覆盖原文。

用法::

    p = ScreenPanel()
    p.set_style(font_size=20, opacity=0.92, show_original=False)
    p.show_at_region(region, cover=False)
    p.set_lines([TranslatedLine("Hello", "你好", box=(0, 0, 100, 20))])
    p.set_cover(True)     # 覆盖原文模式（不透明，仅译文）
    p.close_panel()

坐标：``ScreenRegion`` 存物理像素，面板位置一律用 ``region.logical_rect()`` 换算为
Qt 逻辑坐标；``dpr=1.0`` 时二者相同。
"""
from __future__ import annotations

import weakref

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCursor, QFont, QGuiApplication, QMouseEvent, QScreen
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.models import ScreenRegion, TranslatedLine
from app.ui import theme

_GAP = 10          # 面板与选区之间的间距（逻辑像素）
_MIN_WIDTH = 340
_MAX_HEIGHT = 560


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


class _LineRow(QFrame):
    """一行双语：译文 +（可选）原文。"""

    def __init__(self, line: TranslatedLine, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._line = line
        self.setObjectName("PanelRow")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        self.dst_label = QLabel(self)
        self.dst_label.setTextFormat(Qt.TextFormat.PlainText)
        self.dst_label.setWordWrap(True)

        self.src_label = QLabel(self)
        self.src_label.setTextFormat(Qt.TextFormat.PlainText)
        self.src_label.setWordWrap(True)

        lay.addWidget(self.dst_label)
        lay.addWidget(self.src_label)
        self.apply_theme()
        self.set_text(line)

    def apply_theme(self) -> None:
        """按当前主题重套译文 / 原文颜色。"""
        self.dst_label.setStyleSheet(f"color: {theme.TEXT}; background: transparent;")
        self.src_label.setStyleSheet(
            f"color: {theme.MUTED}; background: transparent;"
        )
        self.update()

    def set_text(self, line: TranslatedLine) -> None:
        self._line = line
        self.dst_label.setText((line.dst or line.src or "").strip())
        src = (line.src or "").strip()
        self.src_label.setText(src)
        self.src_label.setVisible(bool(src) and src != (line.dst or "").strip())

    def set_style(self, font_size: int, show_original: bool) -> None:
        dst_font = QFont(theme.font_family())
        dst_font.setPixelSize(int(font_size))
        self.dst_label.setFont(dst_font)
        src_font = QFont(theme.font_family())
        src_font.setPixelSize(max(12, int(font_size * 0.62)))
        self.src_label.setFont(src_font)
        self.src_label.setVisible(show_original and bool(self.src_label.text().strip()))

    def content_height(self, inner_width: int) -> int:
        """按文本区宽度返回本行高度（QLabel 换行已计入）。"""
        dst = self.dst_label.heightForWidth(inner_width)
        if dst <= 0:
            dst = self.dst_label.fontMetrics().height()
        h = int(dst)
        if not self.src_label.isHidden() and self.src_label.text().strip():
            src = self.src_label.heightForWidth(inner_width)
            if src <= 0:
                src = self.src_label.fontMetrics().height()
            h += 4 + int(src)
        return h


class ScreenPanel(QWidget):
    """屏幕翻译结果悬浮面板（置顶、无边框）。"""

    closed = Signal()
    moved = Signal(QPoint)
    resized = Signal()
    reset = Signal()
    geometryChanged = Signal()
    fontSizeChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lines: list[TranslatedLine] = []
        self._rows: list[_LineRow] = []
        self._cover = False
        self._render_only = False
        self._stay_on_top = True
        self._style_font = 20
        self._style_opacity = 0.92
        self._style_show_original = False
        self._region: ScreenRegion | None = None
        self._manual_pos: QPoint | None = None
        self._manual_size: QSize | None = None
        self._drag_offset: QPoint | None = None
        self._drag_moved = False
        self._resizing = False
        self._resize_start = QPoint()
        self._resize_start_size = QSize()
        self._max_height = _MAX_HEIGHT
        self._fit_pending = False

        self.setWindowTitle("同传小译 · 屏幕翻译")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)

        self._build_ui()
        self.apply_theme()

        # 主题切换后立即重套配色并重绘（弱引用回调，避免监听器留住窗口）
        self._theme_cb = self._make_theme_callback()
        theme.on_changed(self._theme_cb)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._root = QFrame(self)
        self._root.setObjectName("PanelRoot")
        outer.addWidget(self._root)

        root_lay = QVBoxLayout(self._root)
        root_lay.setContentsMargins(14, 10, 14, 12)
        root_lay.setSpacing(8)

        # 顶部条：标题 + 原文切换 + 关闭
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self._title = QLabel("屏幕翻译", self._root)
        self._title.setObjectName("Muted")
        self._title.setToolTip("按住面板任意空白处拖动；双击恢复自动贴边；右键更多操作")
        header.addWidget(self._title)
        header.addStretch(1)

        self._btn_original = QPushButton("原文", self._root)
        self._btn_original.setObjectName("GhostBtn")
        self._btn_original.setCheckable(True)
        self._btn_original.setChecked(False)
        self._btn_original.setFixedHeight(22)
        self._btn_original.setToolTip("显示/隐藏识别到的原文")
        self._btn_original.toggled.connect(self._on_toggle_original)
        header.addWidget(self._btn_original)

        self._btn_close = QPushButton("✕", self._root)
        self._btn_close.setObjectName("WinBtn")
        self._btn_close.setToolTip("关闭面板")
        self._btn_close.setFixedSize(22, 22)
        self._btn_close.clicked.connect(self.close_panel)
        header.addWidget(self._btn_close)
        root_lay.addLayout(header)
        self._header_lay = header

        # 头部与正文之间的细分隔线：让“工具条”和“内容”有明确边界
        self._header_line = QFrame(self._root)
        self._header_line.setObjectName("PanelRule")
        self._header_line.setFixedHeight(1)
        root_lay.addWidget(self._header_line)

        self._scroll = QScrollArea(self._root)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; }")

        self._content = QWidget(self._scroll)
        self._content.setStyleSheet("background: transparent;")
        self._content_lay = QVBoxLayout(self._content)
        self._content_lay.setContentsMargins(0, 0, 0, 0)
        #: 段与段之间的间距，明显大于配对内（译文/原文）的 4px
        self._content_lay.setSpacing(16)
        self._content_lay.addStretch(1)
        self._scroll.setWidget(self._content)
        root_lay.addWidget(self._scroll, 1)
        from app.ui import drag

        self._drag = drag.install(self, self._scroll.viewport(), on_release=self._emit_moved)

        self._empty = QLabel("等待识别…", self._root)
        self._empty.setAlignment(Qt.AlignmentFlag.AlignLeft)
        root_lay.addWidget(self._empty)
        self._empty.setVisible(True)

        self._status = QLabel("", self._root)
        root_lay.addWidget(self._status)
        self._status.setVisible(False)

    def _apply_visual(self) -> None:
        """面板底与描边：普通模式用面板色 + 透明度，覆盖模式用不透明字幕底色。"""
        if self._cover:
            bg = theme.rgba(theme.SUB_BG, 0.985)
            border = theme.rgba(theme.PRIMARY, 0.55)
        else:
            a = _clamp(self._style_opacity, 0.2, 1.0)
            bg = theme.rgba(theme.PANEL_BG, a)
            border = theme.rgba(theme.SUB_BORDER, 0.35)
        self._root.setStyleSheet(
            f"""
            #PanelRoot {{
                background: {bg};
                border: 1px solid {border};
                border-radius: 12px;
            }}
            #PanelRule {{
                background: {theme.rgba(theme.TEXT, 0.10)};
                border: none;
            }}
            """
        )

    def apply_theme(self) -> None:
        """按当前主题重套面板底色、标题、空状态、状态文字、按钮与所有行。"""
        self._apply_visual()
        self._title.setStyleSheet(
            f"color: {theme.MUTED}; font-size: 9pt; font-weight: 600;"
            f" background: transparent;"
        )
        self._empty.setStyleSheet(
            f"color: {theme.MUTED}; font-size: 9pt; background: transparent;"
        )
        self._status.setStyleSheet(
            f"color: {theme.WARNING}; font-size: 8.5pt; background: transparent;"
        )
        self._btn_original.setStyleSheet(
            "QPushButton {"
            f" background: transparent; border: 1px solid {theme.BORDER_STRONG};"
            f" border-radius: 7px; color: {theme.MUTED};"
            " font-size: 8.5pt; padding: 2px 8px;"
            "}"
            "QPushButton:hover {"
            f" color: {theme.TEXT}; border-color: {theme.PRIMARY};"
            "}"
            "QPushButton:checked {"
            f" background: {theme.rgba(theme.PRIMARY, 0.16)};"
            f" border-color: {theme.PRIMARY}; color: {theme.TEXT};"
            "}"
            "QPushButton:disabled {"
            f" color: {theme.MUTED}; border-color: {theme.BORDER};"
            "}"
        )
        self._btn_close.setStyleSheet(
            "QPushButton {"
            f" background: transparent; border: none; color: {theme.MUTED};"
            " font-size: 9pt;"
            "}"
            "QPushButton:hover {"
            f" background: {theme.rgba(theme.ERROR, 0.16)}; color: {theme.ERROR};"
            "}"
        )
        for row in self._rows:
            row.set_style(self._style_font, self._style_show_original and not self._cover)
            row.apply_theme()
        self.update()

    def _make_theme_callback(self):
        """构造 theme.on_changed 回调：弱引用自身，窗口销毁后自动摘除监听。"""
        ref = weakref.ref(self)

        def _on_theme_changed(_name: str) -> None:
            win = ref()
            if win is None:
                theme.off_changed(_on_theme_changed)
                return
            try:
                win.apply_theme()
            except RuntimeError:  # 底层 C++ 对象已销毁：忽略
                pass

        return _on_theme_changed

    # ------------------------------------------------------------ 公共 API
    def set_lines(self, lines: list[TranslatedLine] | None) -> None:
        """整表刷新（每次 OCR 周期调用）。"""
        lines = list(lines or [])
        self._lines = lines
        for row in self._rows:
            self._content_lay.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        self._rows.clear()
        for line in lines:
            if not (line.dst or line.src):
                continue
            row = _LineRow(line, self._content)
            row.set_style(self._style_font, self._style_show_original)
            self._rows.append(row)
            # addStretch 始终在最后
            self._content_lay.insertWidget(self._content_lay.count() - 1, row)
        self._empty.setVisible(not self._rows)
        if self.isVisible():
            self._fit_and_place()
            self._schedule_fit()

    def set_cover(self, cover: bool) -> None:
        self._cover = bool(cover)
        # 「面板覆盖原文」是纯渲染层：整窗鼠标穿透，点击/滚轮落到原窗口。
        # 隐藏/取消覆盖仍可在主窗口「隐藏悬浮面板」或取消勾选完成。
        self.set_render_only(self._cover)
        self._btn_original.setEnabled(not self._cover)
        if self._cover:
            self._btn_original.setChecked(False)
        for row in self._rows:
            row.set_style(self._style_font, self._style_show_original and not self._cover)
        self._apply_visual()
        if self.isVisible():
            self._fit_and_place()
            self._schedule_fit()

    @property
    def cover(self) -> bool:
        return self._cover

    def set_render_only(self, on: bool = True) -> None:
        """覆盖模式下让面板只渲染不接收输入（Windows 上为 WS_EX_TRANSPARENT）。"""
        on = bool(on)
        if on == self._render_only:
            return
        self._render_only = on
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, on)
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        if was_visible:
            self.show()  # 修改窗口 flag 后需要重新 show
            self.raise_()

    @property
    def render_only(self) -> bool:
        return self._render_only

    def set_style(self, font_size: int | None = None, opacity: float | None = None,
                  show_original: bool | None = None) -> None:
        if font_size is not None:
            self._style_font = max(10, min(48, int(font_size)))
        if opacity is not None:
            self._style_opacity = _clamp(float(opacity), 0.2, 1.0)
        if show_original is not None:
            self._style_show_original = bool(show_original)
            self._btn_original.blockSignals(True)
            self._btn_original.setChecked(self._style_show_original)
            self._btn_original.blockSignals(False)
        for row in self._rows:
            row.set_style(self._style_font, self._style_show_original and not self._cover)
        self._apply_visual()
        if self.isVisible():
            self._fit_and_place()
            self._schedule_fit()

    def set_status(self, text: str) -> None:
        """面板内的一行提示（如“识别中/未检测到文本”），空串隐藏。"""
        text = (text or "").strip()
        self._status.setText(text)
        self._status.setVisible(bool(text))

    def show_at_region(self, region: ScreenRegion, cover: bool = False) -> None:
        """在选区旁显示面板；空间不足自动切换到左侧/下方。

        兼容 ARCH 里 ``show_at_region(region, dpr)`` 的写法：第二个参数若为浮点数
        则视为 dpr（选区已自带 dpr，因此仅忽略）。
        """
        if isinstance(cover, (int, float)) and not isinstance(cover, bool):
            cover = self._cover
        prev = self._region
        if prev is not None and (
            prev.left, prev.top, prev.width, prev.height
        ) != (region.left, region.top, region.width, region.height):
            # 选了新区域：回到自动贴边位置；用户手动拖过的位置只在同一区域保留
            self._manual_pos = None
        self._region = region
        if cover != self._cover:
            self.set_cover(bool(cover))
        if region is None:
            return
        self._fit_and_place()
        self._schedule_fit()
        self.show()
        self.raise_()
        if self._stay_on_top:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            self.show()

    def close_panel(self) -> None:
        self.hide()
        self.closed.emit()

    # -------------------------------------------------------------- 布局
    def _natural_height(self, panel_w: int, max_h: int | None = None) -> int:
        """按行内容真实高度估算面板高度（QLabel 换行时 sizeHint 不可靠）。"""
        inner_w = max(80, int(panel_w) - 28 - 2)
        lay = self._content_lay
        rows_h = self._rows_height(inner_w)
        # 表头行的高度由关闭按钮（QSS 固定 30px）决定，不是标题文字的高度：
        # 少算这 8px 会让滚动区比内容矮一截，最后一行被面板下边缘切掉
        header_h = (
            max(22, self._header_lay.sizeHint().height())
            if self._title.isVisible()
            else 0
        )
        h = 10 + header_h + 8 + 1 + 8 + rows_h + 12 + 2
        if not self._rows:
            h += 6 + max(16, self._empty.sizeHint().height())
        if self._status.isVisible():
            h += 6 + max(14, self._status.sizeHint().height())
        if max_h is not None and h > max_h:
            # 内容超高会出现纵向滚动条：按变窄后的宽度重算，行数才是真实的
            h -= rows_h
            h += self._rows_height(max(80, inner_w - 14))
        return int(h)

    def _rows_height(self, inner_w: int) -> int:
        """全部行在给定宽度下占的高度（以布局的 heightForWidth 为准）。"""
        lay = self._content_lay
        if lay.hasHeightForWidth():
            h = int(lay.heightForWidth(inner_w))
            if h > 0:
                return h
        gap = lay.spacing()
        rows_h = 0
        for row in self._rows:
            rows_h += row.content_height(inner_w) + gap
        if self._rows:
            rows_h = max(0, rows_h - gap)
        return rows_h

    def _schedule_fit(self) -> None:
        """延迟一帧重新贴合（新行创建后布局高度需要先结算）。"""
        if self._fit_pending:
            return
        self._fit_pending = True
        QTimer.singleShot(0, self._deferred_fit)

    def _deferred_fit(self) -> None:
        self._fit_pending = False
        if self.isVisible():
            self._fit_and_place()
            self.geometryChanged.emit()

    def _screen_at(self, point: QPoint) -> QScreen | None:
        scr = QGuiApplication.screenAt(point)
        if scr is None:
            scr = QGuiApplication.primaryScreen()
        return scr

    def _fit_and_place(self) -> None:
        region = self._region
        screen = None
        if region is not None:
            lx, ly, lw, lh = region.logical_rect()
            screen = self._screen_at(QPoint(int(lx + lw / 2), int(ly + lh / 2)))
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()

        if region is None:
            self._empty.setVisible(True)
            w = _MIN_WIDTH
            h = 200
            self.setFixedSize(w, h)
            self.move(avail.right() - w - 24, avail.top() + 80)
            return

        lx, ly, lw, lh = region.logical_rect()
        lx, ly, lw, lh = float(lx), float(ly), float(lw), float(lh)
        if lw < 8 or lh < 8:
            lx, ly, lw, lh = avail.width() * 0.15, avail.height() * 0.15, 600, 300

        if self._cover:
            # 精确覆盖选区（用户拖动过则保持手动位置）
            w = int(_clamp(lw, 120, avail.width()))
            h = int(_clamp(lh, 40, avail.height()))
            x = int(_clamp(lx, avail.left(), avail.right() - w))
            y = int(_clamp(ly, avail.top(), avail.bottom() - h))
            self.setFixedSize(w, h)
            if self._manual_pos is not None:
                x = int(_clamp(self._manual_pos.x(), avail.left() + 2,
                               max(avail.left() + 2, avail.right() - w - 2)))
                y = int(_clamp(self._manual_pos.y(), avail.top() + 2,
                               max(avail.top() + 2, avail.bottom() - h - 2)))
                self._manual_pos = QPoint(x, y)
            self.move(x, y)
            self._title.setVisible(False)
            self._btn_original.setVisible(False)
            self._btn_close.setVisible(False)  # 纯渲染层不接收鼠标，关闭用主窗口按钮
            self._header_line.setVisible(False)
            self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            return

        self._title.setVisible(True)
        self._btn_original.setVisible(True)
        self._btn_close.setVisible(True)
        self._header_line.setVisible(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        # 宽度：以选区宽度为基准，太窄则用最小宽度；用户拖过右下角则用其尺寸
        content_w = int(_clamp(max(lw, _MIN_WIDTH), _MIN_WIDTH, min(760, avail.width() - 40)))
        if self._manual_size is not None:
            content_w = int(_clamp(self._manual_size.width(), _MIN_WIDTH, min(900, avail.width() - 40)))
        self.setFixedWidth(content_w)
        max_h = int(min(self._max_height, avail.height() * 0.85))
        natural_h = self._natural_height(content_w, max_h)
        h = int(_clamp(natural_h, 70, max_h))
        if self._manual_size is not None:
            h = int(_clamp(self._manual_size.height(), 70, max_h))
        self.setFixedHeight(h)

        # 用户手动拖过：保持手动位置（屏幕分辨率变化时夹回可视范围）
        if self._manual_pos is not None:
            x = int(_clamp(self._manual_pos.x(), avail.left() + 2,
                           max(avail.left() + 2, avail.right() - content_w - 2)))
            y = int(_clamp(self._manual_pos.y(), avail.top() + 2,
                           max(avail.top() + 2, avail.bottom() - h - 2)))
            self.move(x, y)
            self._manual_pos = QPoint(x, y)
            return

        gap = _GAP
        right_x = lx + lw + gap
        left_x = lx - content_w - gap
        below_y = ly + lh + gap
        above_y = ly - h - gap

        if right_x + content_w <= avail.right() - 4:
            x, y = right_x, ly
        elif left_x >= avail.left() + 4:
            x, y = left_x, ly
        elif below_y + h <= avail.bottom() - 4:
            x, y = lx, below_y
        elif above_y >= avail.top() + 4:
            x, y = lx, above_y
        else:  # 实在放不下：贴屏幕右下
            x, y = avail.right() - content_w - 8, avail.bottom() - h - 8

        x = int(_clamp(x, avail.left() + 2, max(avail.left() + 2, avail.right() - content_w - 2)))
        y = int(_clamp(y, avail.top() + 2, max(avail.top() + 2, avail.bottom() - h - 2)))
        self.move(x, y)

    # ---------------------------------------------------------- 事件
    def _on_toggle_original(self, on: bool) -> None:
        self._style_show_original = bool(on)
        for row in self._rows:
            row.set_style(self._style_font, on and not self._cover)
        if self.isVisible():
            self._fit_and_place()

    # ---------------------------------------------------------- 拖动
    def set_manual_pos(self, pos: QPoint | None) -> None:
        """恢复/设置用户手动位置；传 None 恢复自动贴边。"""
        self._manual_pos = QPoint(pos) if pos is not None else None
        if self.isVisible():
            self._fit_and_place()

    def set_manual_size(self, size: QSize | None) -> None:
        """恢复/设置用户拖动缩放后的面板尺寸。"""
        self._manual_size = QSize(size) if size is not None else None
        if self.isVisible():
            self._fit_and_place()

    @property
    def manual_size(self) -> QSize | None:
        return self._manual_size

    @property
    def manual_pos(self) -> QPoint | None:
        return self._manual_pos

    def reset_position(self, reset_size: bool = False) -> None:
        self._manual_pos = None
        if reset_size:
            self._manual_size = None
        self._fit_and_place()

    def _at_button(self, pos: QPoint) -> bool:
        w = self.childAt(pos)
        while w is not None:
            if isinstance(w, QAbstractButton):
                return True
            w = w.parentWidget()
        return False

    def _at_resize_corner(self, pos: QPoint) -> bool:
        return (
            not self._cover
            and pos.x() >= self.width() - 18
            and pos.y() >= self.height() - 18
        )

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            p = event.position().toPoint()
            if self._at_resize_corner(p):
                self._resizing = True
                self._resize_start = event.globalPosition().toPoint()
                self._resize_start_size = self.size()
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
                event.accept()
                return
            if not self._at_button(p):
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                self._drag_moved = False
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._resizing:
            delta = event.globalPosition().toPoint() - self._resize_start
            w = int(_clamp(self._resize_start_size.width() + delta.x(), _MIN_WIDTH, 900))
            h = int(_clamp(self._resize_start_size.height() + delta.y(), 70, 700))
            self.setFixedSize(w, h)
            self._manual_size = QSize(w, h)
            self.geometryChanged.emit()
            event.accept()
            return
        if self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            self._drag_moved = True
            event.accept()
            return
        if self._at_resize_corner(event.position().toPoint()):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        else:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().mouseMoveEvent(event)

    def _emit_moved(self) -> None:
        """拖动结束后保存位置（滚动区域里的拖动走 DragArea）。"""
        self._manual_pos = self.pos()
        self.moved.emit(QPoint(self.pos()))

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._resizing and event.button() == Qt.MouseButton.LeftButton:
            self._resizing = False
            self._manual_size = self.size()
            self.unsetCursor()
            self.resized.emit()
            self.geometryChanged.emit()
            event.accept()
            return
        if self._drag_offset is not None and event.button() == Qt.MouseButton.LeftButton:
            self._manual_pos = self.pos()
            self._drag_offset = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            if self._drag_moved:
                self.moved.emit(QPoint(self.pos()))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.reset_position(reset_size=True)
            self.reset.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                new_size = int(_clamp(self._style_font + (2 if delta > 0 else -2), 10, 40))
                if new_size != self._style_font:
                    self.set_style(font_size=new_size)
                    self.fontSizeChanged.emit(new_size)
                event.accept()
                return
        super().wheelEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = QMenu(self)
        act_reset = menu.addAction("跟随选区（重置位置/大小）")
        act_close = menu.addAction("关闭面板")
        act = menu.exec(event.globalPos())
        if act is act_reset:
            self.reset_position(reset_size=True)
            self.reset.emit()
        elif act is act_close:
            self.close_panel()
        event.accept()

    def enterEvent(self, event) -> None:  # noqa: N802
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is None:
            self.unsetCursor()
        super().leaveEvent(event)

    def sizeHint(self) -> QSize:  # noqa: N802
        base = super().sizeHint()
        return QSize(max(base.width(), _MIN_WIDTH), base.height())

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._fit_and_place()


__all__ = ["ScreenPanel"]
