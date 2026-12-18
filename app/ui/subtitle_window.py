"""同传字幕悬浮窗：置顶、无边框、半透明圆角、双语显示、空闲淡出。

默认点击穿透（不接收鼠标、不抢焦点），适合覆盖在任意播放器上；
调用 :meth:`SubtitleWindow.set_click_through` 关闭穿透后可用鼠标拖动窗口位置。

接口::

    w = SubtitleWindow()
    w.apply_style(32, 0.82, "bottom", True, 3, 12.0)
    w.set_partial("今天我们来聊聊")
    w.add_line("Welcome to the show.", "欢迎来到本期节目。")
    w.toggle(); w.clear(); w.set_click_through(True)
"""
from __future__ import annotations

import time
import weakref
from dataclasses import dataclass

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QGuiApplication,
    QPainter,
    QPalette,
    QTextLayout,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.ui import theme

# 译文 / 原文像素字号比例：font_size=32 → 原文 18px（契约要求原文 16-20px）
_SRC_RATIO = 0.56


class _CenterLabel(QLabel):
    """水平居中的换行标签：每一行按“墨迹”居中，而不是按字宽（advance）居中。

    中文行尾常有全角句号/逗号，墨迹只占左半格；QLabel 按 advance 居中时整行墨迹
    会偏左约半个字，和同一窗口里的英文行对不齐（中英行中心差 10px 左右）。
    """

    def paintEvent(self, event) -> None:  # noqa: N802
        text = self.text()
        if (
            not text
            or not self.wordWrap()
            or not (self.alignment() & Qt.AlignmentFlag.AlignHCenter)
        ):
            super().paintEvent(event)
            return
        cr = self.contentsRect()
        layout = QTextLayout(text, self.font())
        layout.beginLayout()
        lines = []
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(cr.width())
            lines.append(line)
        layout.endLayout()
        if not lines:
            super().paintEvent(event)
            return

        total_h = sum(line.height() for line in lines)
        if total_h > cr.height() + 0.5:
            # 折行结果和 QLabel 自己的排版对不上（理论上不会发生）：退回默认绘制
            super().paintEvent(event)
            return
        v = self.alignment() & Qt.AlignmentFlag.AlignVertical_Mask
        if v == Qt.AlignmentFlag.AlignTop:
            y = float(cr.top())
        elif v == Qt.AlignmentFlag.AlignBottom:
            y = cr.bottom() - total_h
        else:
            y = cr.top() + (cr.height() - total_h) / 2

        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.WindowText))
        fm = QFontMetricsF(self.font())
        for line in lines:
            seg = text[line.textStart() : line.textStart() + line.textLength()].rstrip()
            # 本行墨迹的左右缘（相对行首原点）：tightBoundingRect 内部走 QTextLayout，
            # 行内所有字形都算在内，行尾全角标点只占左半格的空白自然被排除
            ink = fm.tightBoundingRect(seg)
            left, right = float(ink.left()), float(ink.right())
            x = cr.left() + (cr.width() - (right - left)) / 2 - left
            line.setPosition(QPointF(x, y))
            y += line.height()
        layout.draw(painter, QPointF(0, 0))
        painter.end()


@dataclass
class SubtitleStyle:
    font_size: int = 32
    opacity: float = 0.82
    position: str = "bottom"      # bottom | center | top
    show_original: bool = True
    max_lines: int = 3
    idle_hide_s: float = 12.0
    width: int = 1100
    reduce_motion: bool = False   # 不做空闲淡出动画：到点直接隐藏


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


class _LineItem(QWidget):
    """一条双语字幕：上行原文（小字灰），下行译文（大字白）。"""

    def __init__(self, src: str, dst: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._font_size = 32
        self._show_original = True

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)

        self.src_label = _CenterLabel(self)
        self.src_label.setTextFormat(Qt.TextFormat.PlainText)
        self.src_label.setWordWrap(True)
        self.src_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.src_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)

        self.dst_label = _CenterLabel(self)
        self.dst_label.setTextFormat(Qt.TextFormat.PlainText)
        self.dst_label.setWordWrap(True)
        self.dst_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.dst_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)

        lay.addWidget(self.src_label)
        lay.addWidget(self.dst_label)

        self.apply_theme()
        self.set_text(src, dst)

    def apply_theme(self) -> None:
        """按当前主题重套标签颜色（原文灰、译文主文字色）。"""
        self.src_label.setStyleSheet(
            f"color: {theme.MUTED}; background: transparent;"
        )
        self.dst_label.setStyleSheet(f"color: {theme.TEXT}; background: transparent;")
        self.update()

    def set_text(self, src: str, dst: str) -> None:
        self.src_label.setText(src.strip())
        self.src_label.setVisible(self._show_original and bool(src.strip()))
        self.dst_label.setText(dst.strip())

    def set_style(self, font_size: int, show_original: bool) -> None:
        self._font_size = int(font_size)
        self._show_original = bool(show_original)
        src_size = max(16, min(20, int(round(font_size * _SRC_RATIO))))
        for label, px, bold in (
            (self.src_label, src_size, False),
            (self.dst_label, int(font_size), True),
        ):
            f = QFont(theme.font_family())
            f.setPixelSize(px)
            f.setBold(bold)
            label.setFont(f)
        self.src_label.setVisible(self._show_original and bool(self.src_label.text().strip()))

    def _has_src(self) -> bool:
        return not self.src_label.isHidden() and bool(self.src_label.text().strip())

    @staticmethod
    def _label_height(label: QLabel, width: int) -> int:
        """按给定宽度返回换行标签需要的高度，并记下这个宽度（供裁切自检用）。"""
        label.setProperty("fitWidth", int(width))
        h = int(label.heightForWidth(width))
        if h <= 0:
            h = label.fontMetrics().height()
        return h

    def fit(self, inner_width: int) -> int:
        """按给定文本区宽度把两个标签的高度定死（换行已计入），返回本条字幕高度。

        高度必须显式定死：换行标签的 sizeHint 不可靠，窗口高度估算偏小时布局会把
        标签压到单行高度，下半截文字直接被裁掉。
        """
        h = 0
        if self._has_src():
            self.src_label.setFixedHeight(
                self._label_height(self.src_label, inner_width)
            )
            h += 3 + self.src_label.height()
        self.dst_label.setFixedHeight(
            self._label_height(self.dst_label, inner_width)
        )
        h += self.dst_label.height()
        return h


class SubtitleWindow(QWidget):
    """双语悬浮字幕窗。"""

    #: 用户可见状态变化（便于主窗口同步按钮）
    visibilityChanged = Signal(bool)
    moved = Signal(QPoint)
    fontSizeChanged = Signal(int)
    resized = Signal()
    positionReset = Signal()

    IDLE_FADE_MS = 480

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._style = SubtitleStyle()
        self._click_through = True
        self._lines: list[_LineItem] = []
        self._idle_hidden = False
        self._drag_offset: QPoint | None = None
        self._drag_moved = False
        self._custom_pos: QPoint | None = None
        self._resizing = False
        self._resize_start = QPoint()
        self._resize_start_width = 0
        self._relayout_pending = False
        #: 空闲淡出动画是否正在播放（用于区分“淡出结束”与“被新内容打断”）
        self._fading = False

        self.setWindowTitle("同传小译 · 字幕")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._build_ui()

        # 主题切换后立即重套内联颜色并重绘（弱引用回调，避免监听器留住窗口）
        self._theme_cb = self._make_theme_callback()
        theme.on_changed(self._theme_cb)

        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self._fade_out)

        self._anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._anim.setDuration(self.IDLE_FADE_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self._anim.finished.connect(self._on_fade_finished)

        self.setWindowOpacity(self._style.opacity)
        self.resize(self._style.width, 140)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._card = QFrame(self)
        self._card.setObjectName("SubCard")
        outer.addWidget(self._card)

        card_lay = QHBoxLayout(self._card)
        card_lay.setContentsMargins(0, 0, 0, 0)
        card_lay.setSpacing(0)

        self._accent = QFrame(self._card)
        # 贴边竖条已去掉：字幕居中显示后，左侧色条会和文字抢对齐参照
        self._accent.setFixedWidth(0)
        self._accent.setVisible(False)
        card_lay.addWidget(self._accent)

        inner = QWidget(self._card)
        card_lay.addWidget(inner, 1)
        self._inner_lay = QVBoxLayout(inner)
        self._inner_lay.setContentsMargins(24, 14, 24, 16)
        self._inner_lay.setSpacing(6)

        self._lines_box = QVBoxLayout()
        self._lines_box.setContentsMargins(0, 0, 0, 0)
        #: 条与条之间留足间距，和“原文/译文”配对内的 3px 拉开层次
        self._lines_box.setSpacing(18)
        self._inner_lay.addLayout(self._lines_box)
        #: 状态行（正在识别 / 等待语音）与上一条字幕之间的间距
        self._status_gap = 12

        self._partial_label = _CenterLabel(self)
        self._partial_label.setTextFormat(Qt.TextFormat.PlainText)
        self._partial_label.setWordWrap(True)
        self._partial_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        pfont = QFont(theme.font_family())
        pfont.setPixelSize(16)
        self._partial_label.setFont(pfont)
        self._partial_label.setVisible(False)

        # “正在识别”前的小圆点：让进行中的状态一眼可辨
        self._partial_dot = QLabel("●", self)
        self._partial_dot.setFixedWidth(14)
        self._partial_dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._partial_dot.setVisible(False)
        partial_row = QHBoxLayout()
        # 状态行与上一条字幕之间留出和“条与条”同级的间距
        partial_row.setContentsMargins(0, self._status_gap, 0, 0)
        partial_row.setSpacing(6)
        partial_row.addStretch(1)
        partial_row.addWidget(self._partial_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        partial_row.addWidget(self._partial_label, 0)
        partial_row.addStretch(1)
        self._inner_lay.addLayout(partial_row)

        self._hint_label = QLabel("等待语音…", self)
        self._hint_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        hfont = QFont(theme.font_family())
        hfont.setPixelSize(16)
        self._hint_label.setFont(hfont)
        self._inner_lay.addWidget(self._hint_label)

        self.apply_theme()

    # ---------------------------------------------------------------- 主题
    def _card_qss(self) -> str:
        """字幕卡样式：半透明底 + 主题描边（每次调用都读当前主题）。"""
        return (
            "#SubCard {\n"
            f"    background: {theme.rgba(theme.SUB_BG, 0.955)};\n"
            f"    border: 1px solid {theme.rgba(theme.SUB_BORDER, 0.45)};\n"
            "    border-radius: 8px;\n"
            "}\n"
        )

    def apply_theme(self) -> None:
        """按当前主题重套卡片、左侧 accent、字幕行与 partial/hint 颜色。"""
        self._card.setStyleSheet(self._card_qss())
        self._accent.setStyleSheet(
            f"background: {theme.PRIMARY}; border-top-left-radius: 8px;"
            f"border-bottom-left-radius: 8px;"
        )
        self._partial_label.setStyleSheet(
            f"color: {theme.MUTED}; background: transparent;"
        )
        self._apply_partial_dot_style()
        self._hint_label.setStyleSheet(
            f"color: {theme.MUTED}; background: transparent;"
        )
        for item in self._lines:
            item.apply_theme()
        self.update()

    def _apply_partial_dot_style(self) -> None:
        """圆点字号跟随“正在识别”的字号（“●”字形实际直径约为字号的 0.45 倍）。"""
        px = max(12, self._partial_label.font().pixelSize())
        self._partial_dot.setStyleSheet(
            f"color: {theme.SUCCESS}; background: transparent; font-size: {px}px;"
        )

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
    def apply_style(
        self,
        font_size: int | None = None,
        opacity: float | None = None,
        position: str | None = None,
        show_original: bool | None = None,
        max_lines: int | None = None,
        idle_hide_s: float | None = None,
        width: int | None = None,
        reduce_motion: bool | None = None,
    ) -> None:
        """应用字幕样式；参数为 None 时保持当前值。"""
        s = self._style
        if font_size is not None:
            s.font_size = int(_clamp(font_size, 12, 96))
        if opacity is not None:
            s.opacity = _clamp(float(opacity), 0.15, 1.0)
        if position is not None:
            if position == "custom":
                s.position = "custom"
            else:
                s.position = position if position in ("bottom", "center", "top") else "bottom"
                self._custom_pos = None
        if show_original is not None:
            s.show_original = bool(show_original)
        if max_lines is not None:
            s.max_lines = max(1, int(max_lines))
        if idle_hide_s is not None:
            s.idle_hide_s = max(0.0, float(idle_hide_s))
        if width is not None:
            s.width = max(360, int(width))
        if reduce_motion is not None:
            s.reduce_motion = bool(reduce_motion)

        for item in self._lines:
            item.set_style(s.font_size, s.show_original)
        pfont = self._partial_label.font()
        pfont.setPixelSize(max(15, min(22, int(round(s.font_size * _SRC_RATIO)))))
        pfont.setItalic(False)
        self._partial_label.setFont(pfont)
        self._apply_partial_dot_style()
        self._partial_dot.setFixedHeight(self._partial_label.fontMetrics().height())

        if not self._idle_hidden:
            self.setWindowOpacity(s.opacity)
        self._trim_lines()
        self.setFixedWidth(self._style.width)
        self._relayout()
        self._schedule_relayout()

    def set_font_size(self, px: int) -> None:
        self.apply_style(font_size=px)

    def set_custom_pos(self, pos: QPoint | None) -> None:
        """设置/恢复拖动后的自定义位置；None 表示回到按 position 定位。"""
        self._custom_pos = QPoint(pos) if pos is not None else None
        if self._custom_pos is not None:
            self._style.position = "custom"
        elif self._style.position == "custom":
            self._style.position = "bottom"
        self._relayout()

    @property
    def custom_pos(self) -> QPoint | None:
        return self._custom_pos

    @property
    def position(self) -> str:
        return self._style.position

    @property
    def style_width(self) -> int:
        return int(self._style.width)

    def set_partial(self, text: str) -> None:
        """显示灰色斜体的实时识别文本；空串隐藏。"""
        text = (text or "").strip()
        if text:
            self._partial_label.setText(f"正在识别  {text}")
            self._partial_label.setVisible(True)
            self._partial_dot.setVisible(True)
            self._hint_label.setVisible(False)
        else:
            self._partial_label.clear()
            self._partial_label.setVisible(False)
            self._partial_dot.setVisible(False)
            self._hint_label.setVisible(not self._lines)
        self._wake()

    def replace_last(self, count: int, src: str, dst: str) -> None:
        """整句精修：删掉最后 count 条片段字幕，换成整句译文。"""
        n = max(0, min(int(count), len(self._lines)))
        for _ in range(n):
            item = self._lines.pop()
            self._lines_box.removeWidget(item)
            item.setParent(None)
            item.deleteLater()
        self.add_line(src, dst)

    def add_line(self, src: str, dst: str) -> None:
        """追加一条双语字幕；超出 max_lines 时丢弃最旧的一条。"""
        src = (src or "").strip()
        dst = (dst or "").strip()
        if not src and not dst:
            return
        item = _LineItem(src, dst, self)
        item.set_style(self._style.font_size, self._style.show_original)
        self._lines.append(item)
        self._lines_box.addWidget(item)
        self._trim_lines()
        self._hint_label.setVisible(False)
        self._partial_label.setVisible(False)
        self._partial_dot.setVisible(False)
        self._wake()

    def lines(self) -> list[tuple[str, str]]:
        return [(i.src_label.text(), i.dst_label.text()) for i in self._lines]

    def clear(self) -> None:
        for item in self._lines:
            self._lines_box.removeWidget(item)
            item.setParent(None)
            item.deleteLater()
        self._lines.clear()
        self._partial_label.clear()
        self._partial_label.setVisible(False)
        self._partial_dot.setVisible(False)
        self._hint_label.setVisible(True)
        self._relayout()
        self._schedule_relayout()

    # ---------------------------------------------------------- 显示 / 穿透
    def toggle(self) -> None:
        if self.isVisible() and not self._idle_hidden:
            self.hide()
        else:
            self.show_()
        self.visibilityChanged.emit(self.isVisible())

    def show_(self) -> None:
        self._wake(force=True)

    def hide_(self) -> None:
        self._idle_timer.stop()
        self._anim.stop()
        self._fading = False
        self._idle_hidden = False
        self.setWindowOpacity(self._style.opacity)
        self.hide()
        self.visibilityChanged.emit(False)

    def set_click_through(self, on: bool = True) -> None:
        """点击穿透开关；关闭穿透后可拖动窗口（用于调整位置）。"""
        on = bool(on)
        if on == self._click_through:
            return
        self._click_through = on
        was_visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, on)
        self.setWindowFlag(Qt.WindowType.WindowDoesNotAcceptFocus, on)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, on)
        if was_visible:
            self.show()  # 修改窗口 flag 后需要重新 show
            self._relayout()
        self.visibilityChanged.emit(self.isVisible())

    @property
    def click_through(self) -> bool:
        return self._click_through

    # -------------------------------------------------------------- 位置计算
    def _screen(self):
        scr = QGuiApplication.screenAt(QCursor.pos())
        if scr is None:
            scr = QGuiApplication.primaryScreen()
        return scr

    def _relayout(self) -> None:
        """按内容高度重新定位（底部/居中/顶部）。"""
        scr = self._screen()
        if scr is None:
            return
        avail = scr.availableGeometry()
        width = min(self._style.width, max(420, int(avail.width() * 0.92)))
        self.setFixedWidth(width)
        # 显式计算内容高度：QLabel 换行时 sizeHint / layout.heightForWidth 都不可靠
        inner_w = max(64, width - 24 - 24 - 2)
        gap = self._inner_lay.spacing()
        h = 14 + 16  # 内边距
        if self._lines:
            # 先把每条字幕的标签高度定死，再累加：布局拿到固定高度后不会再压缩
            h += sum(item.fit(inner_w) for item in self._lines)
            h += self._lines_box.spacing() * (len(self._lines) - 1)
        partial = self._partial_label
        if self._lines:
            h += self._status_gap  # partial_row 的上边距
        if not partial.isHidden() and partial.text().strip():
            h += gap + self._fit_partial(inner_w)
        hint = self._hint_label
        if not hint.isHidden() and hint.text().strip():
            hint.setFixedHeight(_LineItem._label_height(hint, inner_w))
            h += gap + hint.height()
        h = max(h + 2 + 6, 64)  # 卡片描边 + 安全余量
        h = min(h, avail.height())  # 极端配置（字号 72 × 8 行）下不超出屏幕
        self._place(h, avail, width)

    def _fit_partial(self, inner_w: int) -> int:
        """给“正在识别”标签定宽度并返回该行需要的高度。

        标签宽度必须显式定死：换行标签的 sizeHint 会按一个偏窄的启发式宽度折行，
        放进水平布局后只拿到这个窄宽度，于是明明放得下却被折成三四行。
        """
        lb = self._partial_label
        avail = max(64, inner_w - self._partial_dot.width() - 6)
        need = lb.fontMetrics().horizontalAdvance(lb.text())
        if need <= avail:
            lb.setWordWrap(False)
            lb.setFixedWidth(need + 2)
            lb.setProperty("fitWidth", 0)
            lb.setFixedHeight(lb.fontMetrics().height())
        else:
            lb.setWordWrap(True)
            lb.setFixedWidth(avail)
            lb.setFixedHeight(_LineItem._label_height(lb, avail))
        h = lb.height()
        return max(h, self._partial_dot.sizeHint().height())

    def _clipped_height(self) -> int:
        """实际几何里被压矮的标签一共缺多少高度（换行高度估算偏小时的兜底）。

        只统计已经按目标宽度排好版的标签：布局还没结算时标签宽度是旧的，
        拿旧宽度去算“缺多少”会把窗口撑到几倍高。
        """
        total = 0
        labels = [self._partial_label, self._hint_label]
        for item in self._lines:
            labels += [item.src_label, item.dst_label]
        for lb in labels:
            if lb.isHidden() or not lb.text().strip() or not lb.wordWrap():
                continue
            if lb.width() != lb.property("fitWidth"):
                continue
            need = int(lb.heightForWidth(lb.width()))
            if need > 0:
                total += max(0, need - lb.height())
        return total

    def _place(self, h: int, avail, width: int) -> None:
        """把窗口放到目标高度并按 position 定位。"""
        self.setFixedHeight(h)
        y_off = int(avail.height() * 0.06)
        pos = self._style.position
        if self._custom_pos is not None:
            x = int(_clamp(self._custom_pos.x(), avail.left(), avail.right() - width))
            y = int(_clamp(self._custom_pos.y(), avail.top(), avail.bottom() - h))
            self.setGeometry(x, y, width, h)
            self._custom_pos = QPoint(x, y)
            return
        if pos == "top":
            y = avail.top() + y_off
        elif pos == "center":
            y = avail.center().y() - h // 2
        else:  # bottom
            y = avail.bottom() - h - y_off
        x = avail.left() + (avail.width() - width) // 2
        y = max(avail.top(), min(y, avail.bottom() - h))
        self.setGeometry(x, y, width, h)

    def _schedule_relayout(self) -> None:
        """内容变化后延迟一帧再校正高度（换行高度需要布局结算）。"""
        if self._relayout_pending:
            return
        self._relayout_pending = True
        QTimer.singleShot(0, self._deferred_relayout)

    def _deferred_relayout(self) -> None:
        self._relayout_pending = False
        self._relayout()
        if not self.isVisible():
            return
        # 估算可能偏小：强制结算一次布局，量真实几何，缺多少补多少（只补一次）
        self.layout().activate()
        deficit = self._clipped_height()
        scr = self._screen()
        if deficit > 0 and scr is not None:
            avail = scr.availableGeometry()
            self._place(min(self.height() + deficit + 2, avail.height()), avail, self.width())

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        self._relayout()
        self._restart_idle()

    # ---------------------------------------------------------- 空闲淡出
    def _restart_idle(self) -> None:
        if self._style.idle_hide_s <= 0:
            self._idle_timer.stop()
            return
        self._idle_timer.start(int(self._style.idle_hide_s * 1000))

    def _wake(self, force: bool = False) -> None:
        """有新内容：停止淡出、必要时重新显示、重置空闲计时。"""
        if self._style.idle_hide_s <= 0:
            self._idle_timer.stop()
        # 淡出动画可能正跑到一半：必须立刻停掉并恢复不透明度，否则旧动画会把
        # 刚到的新内容一起淡成 0（表现为“有字但整窗透明”）。
        self._anim.stop()
        self._fading = False
        self._idle_hidden = False
        self.setWindowOpacity(self._style.opacity)
        if not self.isVisible():
            self.show()
        self._relayout()
        self._schedule_relayout()
        self._restart_idle()
        self.visibilityChanged.emit(self.isVisible())

    def _fade_out(self) -> None:
        if not self.isVisible():
            return
        if self._style.reduce_motion:
            # 减少动效：不做淡出，直接隐藏（不播放动画，也不改变窗口不透明度曲线）
            self._anim.stop()
            self._fading = False
            self._idle_hidden = True
            self.hide()
            self.setWindowOpacity(self._style.opacity)
            self.visibilityChanged.emit(False)
            return
        self._anim.stop()
        self._anim.setStartValue(float(self.windowOpacity()))
        self._anim.setEndValue(0.0)
        self._fading = True
        self._anim.start()

    def _on_fade_finished(self) -> None:
        if self._fading and self._anim.endValue() == 0.0:
            self._fading = False
            self._idle_hidden = True
            self.hide()
            self.setWindowOpacity(self._style.opacity)
            self.visibilityChanged.emit(False)

    # -------------------------------------------------------------- 交互
    def _at_resize_corner(self, pos: QPoint) -> bool:
        return pos.x() >= self.width() - 18 and pos.y() >= self.height() - 18

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if not self._click_through and event.button() == Qt.MouseButton.LeftButton:
            p = event.position().toPoint()
            if self._at_resize_corner(p):
                self._resizing = True
                self._resize_start = event.globalPosition().toPoint()
                self._resize_start_width = self.width()
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
                self._wake(force=True)
                event.accept()
                return
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._drag_moved = False
            self._wake(force=True)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self._click_through and self._resizing:
            delta = event.globalPosition().toPoint() - self._resize_start
            scr = self._screen()
            max_w = int(scr.availableGeometry().width() * 0.95) if scr else 1800
            width = int(_clamp(self._resize_start_width + delta.x(), 360, max_w))
            self._style.width = width
            self.setFixedWidth(width)
            self._relayout()
            event.accept()
            return
        if (
            not self._click_through
            and self._drag_offset is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            self._drag_moved = True
            event.accept()
            return
        if not self._click_through:
            if self._at_resize_corner(event.position().toPoint()):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
            elif self._drag_offset is None:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._resizing and event.button() == Qt.MouseButton.LeftButton:
            self._resizing = False
            self.unsetCursor()
            self.resized.emit()
            event.accept()
            return
        if self._drag_offset is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
            self.unsetCursor()
            if self._drag_moved:
                self._custom_pos = self.pos()
                self._style.position = "custom"
                self.moved.emit(QPoint(self.pos()))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if not self._click_through and event.button() == Qt.MouseButton.LeftButton:
            self.set_custom_pos(None)
            self.positionReset.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if not self._click_through and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                new_size = int(_clamp(self._style.font_size + (2 if delta > 0 else -2), 16, 72))
                if new_size != self._style.font_size:
                    self.apply_style(font_size=new_size)
                    self.fontSizeChanged.emit(new_size)
                event.accept()
                return
        super().wheelEvent(event)

    def enterEvent(self, event) -> None:  # noqa: N802
        if not self._click_through:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is None:
            self.unsetCursor()
        super().leaveEvent(event)

    def sizeHint(self) -> QSize:  # noqa: N802
        base = super().sizeHint()
        return QSize(self._style.width, base.height())

    def _trim_lines(self) -> None:
        while len(self._lines) > self._style.max_lines:
            item = self._lines.pop(0)
            self._lines_box.removeWidget(item)
            item.setParent(None)
            item.deleteLater()

    def log_timestamp(self) -> str:
        return time.strftime("%H:%M:%S")


__all__ = ["SubtitleWindow", "SubtitleStyle"]
