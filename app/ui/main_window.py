"""主窗口：同传 / 屏幕翻译 / 设置 三页控制面板（Fluent 风格）。

契约::

    MainWindow(live_controller, screen_controller, settings: AppSettings, parent=None)

- 信号 ``start_live / stop_live / select_region / start_screen / stop_screen``
- 若外部（main.py）连接了上述信号，则内部不再直接调用控制器；否则内部直接调用
  控制器（两种接线方式都支持，``auto_drive`` 可显式关闭内部直驱）。
- ``bind_controllers()`` 连接控制器信号；``set_model_status(dict)``、``log(msg)``、
  ``apply_settings()`` 供外部调用。
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QGuiApplication,
    QIcon,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSpinBox,
    QStyle,
    QStyleOptionSpinBox,
    QStackedWidget,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from app.config import (
    APP_NAME_CN,
    UI_PRESET_LABELS,
    UI_PRESETS,
    VERSION,
    model_status,
)
from app import config as app_config
from app.models import LiveConfig, ScreenConfig, ScreenRegion, TranslatedLine
from app.ui import theme
from app.ui.overlay_window import OverlayWindow
from app.ui.reader_window import ReaderWindow
from app.ui.screen_panel import ScreenPanel
from app.ui.subtitle_window import SubtitleWindow
from app.update import is_frozen

log = logging.getLogger("app.ui.main_window")

#: app/engine/lang.py 不可用时的内置语言表（与 MT 契约短码一致）
FALLBACK_LANGS: list[tuple[str, str]] = [
    ("auto", "自动检测"),
    ("zh", "中文（简体）"),
    ("en", "English"),
    ("ja", "日本語"),
    ("ko", "한국어"),
    ("fr", "Français"),
    ("de", "Deutsch"),
    ("es", "Español"),
    ("ru", "Русский"),
]

SOURCE_LABELS = [
    ("loopback", "系统声音"),
    ("mic", "麦克风"),
    ("window", "窗口声音"),
    ("file", "音频文件"),
]
POSITION_LABELS = [("bottom", "底部"), ("center", "居中"), ("top", "顶部"), ("custom", "自定义（拖动）")]
MODEL_LABELS = [("asr", "ASR"), ("mt_fast", "快译"), ("mt", "MT"), ("ocr", "OCR"), ("tts", "TTS")]

#: 卡片内按钮的统一高度（QSS 里的默认高度是 30px）
BTN_H = 32

#: 无边框窗口的可拖边缩放带宽（逻辑像素）
RESIZE_MARGIN = 6

_WM_NCHITTEST = 0x0084
_WM_ENTERSIZEMOVE = 0x0231
_WM_EXITSIZEMOVE = 0x0232
_HTLEFT, _HTRIGHT, _HTTOP, _HTTOPLEFT = 10, 11, 12, 13
_HTTOPRIGHT, _HTBOTTOM, _HTBOTTOMLEFT, _HTBOTTOMRIGHT = 14, 15, 16, 17


# --------------------------------------------------------------------------
# 小部件
# --------------------------------------------------------------------------
class _TitleBar(QFrame):
    """自绘标题栏：拖动移动窗口、双击最大化。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("TitleBar")
        self.setFixedHeight(48)
        self._drag_pos: QPoint | None = None
        self._moved = False

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            win = self.window()
            handle = win.windowHandle()
            if handle is not None and hasattr(handle, "startSystemMove"):
                try:
                    if handle.startSystemMove():
                        event.accept()
                        return
                except Exception:  # noqa: BLE001
                    pass
            self._drag_pos = event.globalPosition().toPoint() - win.frameGeometry().topLeft()
            self._moved = False
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.window().move(event.globalPosition().toPoint() - self._drag_pos)
            self._moved = True
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            win = self.window()
            win.showNormal() if win.isMaximized() else win.showMaximized()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class _ComboBox(QComboBox):
    """带自绘下箭头的下拉框（QSS 的 border 箭头在部分 Qt 版本渲染成方块）。

    布局最小宽度不再跟着最长条目走：窄窗口下允许收缩（完整文字见下拉列表），
    否则一条长设备名就会把整页撑得比窗口还宽、右侧内容被裁掉。
    """

    MIN_WIDTH = 120

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        hint = super().minimumSizeHint()
        hint.setWidth(min(hint.width(), self.MIN_WIDTH))
        return hint

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(theme.MUTED), 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        cx = self.width() - 15
        cy = self.height() / 2
        painter.drawLine(int(cx - 4), int(cy - 2), int(cx), int(cy + 2))
        painter.drawLine(int(cx), int(cy + 2), int(cx + 4), int(cy - 2))
        painter.end()


class _SpinMixin:
    """数字框：在 paintEvent 里自绘上/下 chevron。

    QSS 的 ``::up-arrow`` 图片在 Windows 原生样式下不渲染，框角只剩半截默认三角，
    看着像控件画坏了；和 :class:`_ComboBox` 一样改成自己画。
    """

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        opt = QStyleOptionSpinBox()
        self.initStyleOption(opt)
        style = self.style()
        color = QColor(theme.MUTED)
        if not self.isEnabled():
            color.setAlphaF(0.45)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(color, 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        for sub, up in (
            (QStyle.SubControl.SC_SpinBoxUp, True),
            (QStyle.SubControl.SC_SpinBoxDown, False),
        ):
            r = style.subControlRect(QStyle.ComplexControl.CC_SpinBox, opt, sub, self)
            if r.width() <= 0 or r.height() <= 0:
                continue
            # 和下拉框的箭头同一条竖线（距右边框约 11px），不贴着边框
            cx = r.center().x() - 5 + 0.5
            cy = r.center().y() + 0.5
            d = -2.5 if up else 2.5
            painter.drawPolyline(
                [QPointF(cx - 4.5, cy - d), QPointF(cx, cy + d), QPointF(cx + 4.5, cy - d)]
            )
        painter.end()


class _SpinBox(_SpinMixin, QSpinBox):
    pass


class _DoubleSpinBox(_SpinMixin, QDoubleSpinBox):
    pass


class _WinBtn(QPushButton):
    """标题栏按钮：自绘 最小化/最大化/还原/关闭/主题 线条。

    用字体字形（– □ ✕ ◐）时笔画粗细和大小都不一致，缩放后还会发虚。
    """

    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = kind
        self._hover = False

    def set_kind(self, kind: str) -> None:
        self._kind = kind
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        if self._kind == "close" and self._hover:
            color = QColor("#FFFFFF")  # 悬停时底色变红，线条转白
        elif self._kind == "theme" and not self._hover:
            color = QColor(theme.MUTED)
        else:
            color = QColor(theme.TEXT)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(color, 1.2)
        painter.setPen(pen)
        cx = self.width() / 2
        cy = self.height() / 2
        kind = self._kind
        if kind == "min":
            painter.drawLine(QPointF(cx - 5, cy + 0.5), QPointF(cx + 5, cy + 0.5))
        elif kind == "max":
            painter.drawRect(QRectF(cx - 4.5, cy - 4.5, 9, 9))
        elif kind == "restore":
            painter.drawRect(QRectF(cx - 4.5, cy - 2.5, 7, 7))
            painter.drawLine(QPointF(cx - 2.5, cy - 2.5), QPointF(cx - 2.5, cy - 4.5))
            painter.drawLine(QPointF(cx - 2.5, cy - 4.5), QPointF(cx + 4.5, cy - 4.5))
            painter.drawLine(QPointF(cx + 4.5, cy - 4.5), QPointF(cx + 4.5, cy + 2.5))
            painter.drawLine(QPointF(cx + 4.5, cy + 2.5), QPointF(cx + 2.5, cy + 2.5))
        elif kind == "theme":
            circle = QRectF(cx - 4.5, cy - 4.5, 9, 9)
            painter.drawEllipse(circle)
            # 半填充只填内圈：整半圆实心时比旁边 1px 线条的按钮重得多
            inner = QRectF(cx - 2.8, cy - 2.8, 5.6, 5.6)
            painter.setBrush(pen.color())
            painter.drawPie(inner, 90 * 16, -180 * 16)
        else:  # close
            painter.drawLine(QPointF(cx - 4.5, cy - 4.5), QPointF(cx + 4.5, cy + 4.5))
            painter.drawLine(QPointF(cx - 4.5, cy + 4.5), QPointF(cx + 4.5, cy - 4.5))
        painter.end()


class _Table(QTableWidget):
    """带空表占位提示的表格：行数变化时自动显 / 隐中间的灰字提示。"""

    #: sizeHint 最多按几行内容计算（再多就由表格内部滚动）
    HINT_ROWS = 8

    def __init__(
        self, rows: int, cols: int, placeholder: str = "", parent: QWidget | None = None
    ) -> None:
        super().__init__(rows, cols, parent)
        self._placeholder_text = placeholder
        self._placeholder = QLabel(placeholder, self)
        self._placeholder.setObjectName("Hint")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._placeholder.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self._placeholder.hide()
        self.model().rowsInserted.connect(self._sync_placeholder)
        self.model().rowsRemoved.connect(self._sync_placeholder)
        # 行高跟着内容变（ResizeToContents）时，所在的卡片也要跟着收口 / 长高
        self.verticalHeader().sectionResized.connect(lambda *_: self.updateGeometry())

    def _sync_placeholder(self, *args) -> None:
        show = bool(self._placeholder_text) and self.rowCount() == 0
        self._placeholder.setVisible(show)
        if show:
            self._place_placeholder()
        # 行数变了：所在的卡片要跟着收口 / 长高
        self.updateGeometry()
        QTimer.singleShot(0, self.updateGeometry)

    def sizeHint(self) -> QSize:  # noqa: N802
        """按内容给高度：表头 + 最多 ``HINT_ROWS`` 行。卡片不会比内容高出一大截，
        也不会把最后一行切掉一半。"""
        hint = super().sizeHint()
        header = self.horizontalHeader()
        hh = header.height() if header.isVisible() else 0
        n = min(self.rowCount(), self.HINT_ROWS)
        content = hh + sum(self.rowHeight(i) for i in range(n)) + 2
        hint.setHeight(max(self.minimumHeight(), content))
        return hint

    def _place_placeholder(self) -> None:
        # viewport 的几何已经扣掉了表头，再加一次表头高度会让提示整体下移
        self._placeholder.setGeometry(self.viewport().geometry())
        self._placeholder.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_placeholder()
        self._sync_placeholder()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._place_placeholder()
        self._sync_placeholder()


class _StatusLabel(QLabel):
    """状态行文字：单行；放不下时右侧省略，完整内容进 tooltip。

    换行的状态文字要么把圆点留在上一行、要么被行高压掉最后一行，所以不换行。
    """

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        # 横向可压缩：长状态不会把整张卡片撑宽
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, text: str) -> None:  # noqa: N802
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, event) -> None:  # noqa: N802
        text = self.text()
        fm = self.fontMetrics()
        if not text or fm.horizontalAdvance(text) <= self.width():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        # 走 QSS 的 #Muted 颜色（调色板里没有它，直接取会画成纯黑）
        painter.setPen(QColor(theme.MUTED))
        painter.drawText(
            self.rect(),
            self.alignment(),
            fm.elidedText(text, Qt.TextElideMode.ElideRight, self.width()),
        )
        painter.end()


class _LevelMeter(QWidget):
    """输入电平条：细长圆角轨道，填充长度跟随 0~1 的电平值。

    绿 → 琥珀两段色：到 -6 dB 以下仍是绿，接近满刻度变琥珀提醒可能削波。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value = 0.0
        self.setFixedHeight(8)
        self.setMinimumWidth(80)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName("音频输入电平")

    def value(self) -> float:
        return self._value

    def set_value(self, value: float) -> None:  # noqa: N802
        try:
            v = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            v = 0.0
        if abs(v - self._value) < 0.005:
            return
        self._value = v
        self.setToolTip(f"输入电平 {v * 100:.0f}%")
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        r = QRectF(0, 0, self.width(), self.height())
        radius = r.height() / 2
        track = QColor(theme.TEXT)
        track.setAlphaF(0.10)
        painter.setBrush(track)
        painter.drawRoundedRect(r, radius, radius)
        w = r.width() * self._value
        if w >= 1.0:
            color = QColor(theme.WARNING if self._value >= 0.88 else theme.SUCCESS)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(0, 0, max(w, r.height()), r.height()), radius, radius)
        painter.end()


def _make_card(
    title: str,
    subtitle: str = "",
    hint: str = "",
    header_tools: QWidget | None = None,
) -> tuple[QFrame, QVBoxLayout]:
    """返回 (卡片, 内容布局)；``hint`` / ``header_tools`` 显示在标题行右侧。"""
    card = QFrame()
    card.setObjectName("Card")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(20, 16, 20, 18)
    lay.setSpacing(12)
    head = QHBoxLayout()
    head.setContentsMargins(0, 0, 0, 0)
    head.setSpacing(8)
    col = QVBoxLayout()
    col.setContentsMargins(0, 0, 0, 0)
    col.setSpacing(2)
    t = QLabel(title, card)
    t.setObjectName("CardTitle")
    col.addWidget(t)
    if subtitle:
        s = QLabel(subtitle, card)
        s.setObjectName("CardHint")
        s.setWordWrap(True)
        col.addWidget(s)
    head.addLayout(col, 1)
    if header_tools is not None:
        head.addWidget(header_tools, 0, Qt.AlignmentFlag.AlignVCenter)
    if hint:
        h = QLabel(hint, card)
        h.setObjectName("CardHint")
        h.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        head.addWidget(h, 0)
    lay.addLayout(head)
    return card, lay


def _stat_card(parent: QWidget, label: str) -> tuple[QFrame, QLabel]:
    """指标格：大数字 + 灰色说明（#StatCard / #StatValue / #StatLabel）。"""
    box = QFrame(parent)
    box.setObjectName("StatCard")
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 2, 0, 6)
    lay.setSpacing(1)
    value = QLabel("—", box)
    value.setObjectName("StatValue")
    cap = QLabel(label, box)
    cap.setObjectName("StatLabel")
    lay.addWidget(value)
    lay.addWidget(cap)
    return box, value


def _status_row(parent: QWidget, text: str = "就绪") -> tuple[QHBoxLayout, QLabel, QLabel]:
    """彩色圆点 + 状态文本；返回 (布局, 圆点, 文本)。"""
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(6)
    dot = QLabel("●", parent)
    dot.setObjectName("Dot")
    dot.setFixedWidth(12)
    dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lb = _StatusLabel(text, parent)
    lb.setObjectName("Muted")
    # 圆点和文字放进一个内层布局并整体垂直居中：圆点对齐第一行文字，
    # 行里有更高的控件（如右侧的按钮）时两者也不会上下错开
    inner = QHBoxLayout()
    inner.setContentsMargins(0, 0, 0, 0)
    inner.setSpacing(6)
    inner.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
    inner.addWidget(lb, 1)
    row.addLayout(inner, 1)
    row.setAlignment(inner, Qt.AlignmentFlag.AlignVCenter)
    return row, dot, lb


def _form_label(text: str, parent: QWidget, width: int = 88) -> QLabel:
    lb = QLabel(text, parent)
    lb.setObjectName("Muted")
    if width:
        lb.setFixedWidth(width)
    lb.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return lb


def _divider(parent: QWidget) -> QFrame:
    line = QFrame(parent)
    line.setObjectName("Divider")
    line.setFixedHeight(1)
    return line


def _path_label(text: str, parent: QWidget) -> QLabel:
    """长路径标签：允许随卡片收缩并换行（路径没有空格，默认会把整页撑宽）。"""
    lb = QLabel(text, parent)
    lb.setObjectName("PathLabel")
    lb.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    lb.setWordWrap(True)
    lb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return lb


def _make_nav_icon(kind: str, color: str) -> QIcon:
    """QPainter 画 18x18 线性图标（mic / display / sliders），2px 圆角笔。"""
    pm = QPixmap(36, 36)
    pm.setDevicePixelRatio(2.0)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(QColor(color), 2.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if kind == "mic":
        p.drawRoundedRect(QRectF(6.6, 2.0, 4.8, 8.2), 2.4, 2.4)
        p.drawArc(QRectF(3.6, 5.4, 10.8, 8.4), 180 * 16, -180 * 16)
        p.drawLine(QPointF(9.0, 13.8), QPointF(9.0, 15.7))
        p.drawLine(QPointF(6.2, 15.8), QPointF(11.8, 15.8))
    elif kind == "display":
        p.drawRoundedRect(QRectF(1.8, 2.6, 14.4, 10.2), 2.0, 2.0)
        p.drawLine(QPointF(9.0, 12.8), QPointF(9.0, 15.4))
        p.drawLine(QPointF(5.7, 15.7), QPointF(12.3, 15.7))
    elif kind == "box":
        p.drawRoundedRect(QRectF(2.2, 3.0, 13.6, 12.0), 2.2, 2.2)
        p.drawLine(QPointF(9.0, 6.0), QPointF(9.0, 11.6))
        p.drawLine(QPointF(6.6, 9.4), QPointF(9.0, 11.8))
        p.drawLine(QPointF(11.4, 9.4), QPointF(9.0, 11.8))
    else:  # sliders：三条轨道 + 三个旋钮
        for y, knob in ((4.6, 12.2), (9.0, 6.4), (13.4, 10.6)):
            p.drawLine(QPointF(2.4, y), QPointF(15.6, y))
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(knob, y), 1.9, 1.9)
            p.setBrush(Qt.BrushStyle.NoBrush)
    p.end()
    return QIcon(pm)


# --------------------------------------------------------------------------
# 主窗口
# --------------------------------------------------------------------------
class _HistoryDialog(QDialog):
    """历史记录浏览：左侧会话列表，右侧预览，可导出 / 删除。"""

    def __init__(self, parent: QWidget | None, store) -> None:
        super().__init__(parent)
        self._store = store
        self._sessions: list = []
        self.setWindowTitle("历史记录")
        self.resize(900, 580)
        lay = QVBoxLayout(self)
        body = QHBoxLayout()
        body.setSpacing(12)
        self.list = QListWidget(self)
        self.list.setFixedWidth(320)
        self.list.currentRowChanged.connect(self._on_row_changed)
        body.addWidget(self.list)
        self.preview = QPlainTextEdit(self)
        self.preview.setReadOnly(True)
        self.preview.setPlaceholderText("选择一条历史会话查看内容")
        body.addWidget(self.preview, 1)
        lay.addLayout(body, 1)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.count_label = QLabel("", self)
        self.count_label.setObjectName("Hint")
        row.addWidget(self.count_label, 1)
        self.btn_export = QPushButton("导出选中…", self)
        self.btn_export.setObjectName("GhostBtn")
        self.btn_export.clicked.connect(self._export_selected)
        row.addWidget(self.btn_export)
        self.btn_delete = QPushButton("删除选中", self)
        self.btn_delete.setObjectName("GhostBtn")
        self.btn_delete.clicked.connect(self._delete_selected)
        row.addWidget(self.btn_delete)
        btn_dir = QPushButton("打开历史目录", self)
        btn_dir.setObjectName("GhostBtn")
        btn_dir.clicked.connect(self._open_directory)
        row.addWidget(btn_dir)
        btn_close = QPushButton("关闭", self)
        btn_close.setObjectName("PrimaryBtn")
        btn_close.clicked.connect(self.accept)
        row.addWidget(btn_close)
        lay.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        try:
            self._sessions = list(self._store.list())
        except Exception as exc:  # noqa: BLE001
            log.debug("读取历史记录失败: %s", exc)
            self._sessions = []
        self.list.blockSignals(True)
        self.list.clear()
        for s in self._sessions:
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(getattr(s, "started_at", 0) or 0)))
            tag = "同传" if str(getattr(s, "mode", "")) == "live" else "屏幕翻译"
            item = QListWidgetItem(f"{stamp} · {tag} · {getattr(s, 'summary', '')}")
            item.setData(Qt.ItemDataRole.UserRole, getattr(s, "id", ""))
            self.list.addItem(item)
        self.list.blockSignals(False)
        if self._sessions:
            self.count_label.setText(f"共 {len(self._sessions)} 条历史")
            self.list.setCurrentRow(0)
        else:
            self.count_label.setText("还没有历史记录（开始同传或屏幕翻译后自动保存）")
            self.preview.setPlainText("")
        enabled = bool(self._sessions)
        self.btn_export.setEnabled(enabled)
        self.btn_delete.setEnabled(enabled)

    def _current(self):
        row = self.list.currentRow()
        if 0 <= row < len(self._sessions):
            return self._sessions[row]
        return None

    def _on_row_changed(self, _row: int) -> None:
        s = self._current()
        if s is None:
            self.preview.setPlainText("")
            return
        try:
            from app.exporters import to_txt

            text = to_txt(getattr(s, "entries", []) or [], bilingual=True)
        except Exception as exc:  # noqa: BLE001
            text = f"（无法读取：{exc}）"
        if not text:
            text = "（这次会话没有记录）"
        if len(text) > 120_000:
            text = text[:120_000] + "\n…（内容较长，已截断预览；导出不截断）"
        self.preview.setPlainText(text)

    def _export_selected(self) -> None:
        s = self._current()
        if s is None:
            return
        base = Path.home() / "Documents"
        if not base.is_dir():
            base = Path.home()
        default = str(base / f"{getattr(s, 'id', 'history')}.srt")
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出会话",
            default,
            "SRT 字幕 (*.srt);;纯文本 (*.txt);;Markdown (*.md);;JSON (*.json)",
        )
        if not path:
            return
        try:
            from app.exporters import export_transcript

            out = export_transcript(path, getattr(s, "entries", []) or [])
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        QToolTip.showText(QCursor.pos(), f"已导出到 {out}")

    def _delete_selected(self) -> None:
        s = self._current()
        if s is None:
            return
        answer = QMessageBox.question(
            self, "删除历史", f"删除这条会话记录？\n{getattr(s, 'id', '')}"
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self._store.delete(str(getattr(s, "id", "")))
        except Exception as exc:  # noqa: BLE001
            log.debug("删除历史失败: %s", exc)
        self._reload()

    def _open_directory(self) -> None:
        try:
            self._store.directory.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._store.directory)))
        except Exception as exc:  # noqa: BLE001
            log.debug("打开历史目录失败: %s", exc)


class MainWindow(QMainWindow):
    start_live = Signal()
    stop_live = Signal()
    select_region = Signal()
    start_screen = Signal()
    stop_screen = Signal()

    LOG_MAX_LINES = 800
    LIVE_ROWS_MAX = 200

    def __init__(
        self,
        live_controller=None,
        screen_controller=None,
        settings=None,
        parent: QWidget | None = None,
    ) -> None:
        # 宽容参数顺序：MainWindow(live, screen, parent) / MainWindow(settings)
        if settings is not None and isinstance(settings, QWidget) and parent is None:
            parent, settings = settings, None
        if settings is None and isinstance(live_controller, QWidget) and parent is None:
            parent, live_controller = live_controller, None
        if settings is None and live_controller is not None and not hasattr(
            live_controller, "runningChanged"
        ):
            from app.config import AppSettings

            if isinstance(live_controller, AppSettings):
                settings = live_controller
                live_controller = None
        if settings is None:
            from app.config import AppSettings

            settings = AppSettings()

        super().__init__(parent)
        self.settings = settings
        # 启动时的「是否首次运行」快照：向导完成后 first_run_done 会置 True，
        # 但更新日志的 first_run 判断必须用启动时的值，否则新装用户也会看到「已更新到 …」。
        self._first_run_at_start = not bool(getattr(settings, "first_run_done", False))
        self.live = live_controller
        self.screen = screen_controller
        self.auto_drive = True
        self.hotkeys = None

        self._live_running = False
        self._screen_running = False
        self._live_started_at = 0.0
        self._latencies: list[float] = []
        self._translated_count = 0
        self._region: ScreenRegion | None = None
        self._last_screen_lines: list[TranslatedLine] = []
        #: 本次会话的记录（导出 / 历史用）；_sessions[mode] 持有同名的 Session
        self._live_entries: list = []
        self._screen_entries: list = []
        self._sessions: dict[str, object] = {"live": None, "screen": None}
        self._session_store = None
        self._screen_sig = None
        self._panel_user_closed = False
        self._audio_file = ""
        self._tray = None
        self._model_state: dict[str, bool] = {}
        #: 原生窗口是否正由系统处理边框拖动（此时不再做命中探测，避免递归）
        self._native_resizing = False
        self._resize_hooked = False
        self._wndproc_ref = None
        self._wndproc_old = 0
        #: 主题控件是否已建好（apply_settings 可能早于 _build_ui 之外的初始化）
        self._theme_ready = False

        self.setWindowTitle(f"{APP_NAME_CN} · 本地实时同传")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(1020, 700)
        self.resize(1180, 900)

        self.subtitle = SubtitleWindow()
        self.panel = ScreenPanel()
        self.reader = ReaderWindow()
        self.reader.refreshRequested.connect(self._reader_refresh)
        self.reader.overlayRequested.connect(self._on_reader_overlay)
        self.overlay = OverlayWindow()
        self.overlay.refreshRequested.connect(self._on_overlay_translate)
        self.overlay.visibilityChanged.connect(self._on_overlay_visibility_changed)
        self._reader_pending = False
        self._overlay_pending = False
        self._continuous_overlay = False
        self._last_screen_image = None
        self.panel.closed.connect(self._on_panel_closed)
        self.panel.moved.connect(self._on_panel_moved)
        self.panel.resized.connect(self._on_panel_resized)
        self.panel.reset.connect(self._on_panel_reset)
        self.panel.geometryChanged.connect(self._sync_exclude_rects)
        pos = getattr(self.settings.screen, "panel_pos", None)
        if isinstance(pos, (list, tuple)) and len(pos) == 2:
            try:
                self.panel.set_manual_pos(QPoint(int(pos[0]), int(pos[1])))
            except Exception:  # noqa: BLE001
                pass

        # 未显式应用主题时兜底应用一次（幂等）
        app = QApplication.instance()
        if app is not None and not getattr(app, "_simul_theme_font", None):
            theme.apply(app, getattr(self.settings, "theme", None) or theme.DEFAULT_THEME)

        self._build_ui()
        self._init_resize_hook()
        self._init_updater()
        self._populate_language_combos()
        self._init_tray()
        self.cb_ui_preset.currentIndexChanged.connect(self._on_ui_preset_changed)
        self.cb_s2st.currentIndexChanged.connect(self._on_s2st_changed)
        self.cb_live_mt.currentIndexChanged.connect(self._refresh_model_chips)
        self.cb_screen_mt.currentIndexChanged.connect(self._refresh_model_chips)
        # 运行中允许改的选项：改完立刻同步给管线（下一段/下一轮生效），不用重启
        for combo in (self.cb_src_lang, self.cb_tgt_lang):
            combo.currentIndexChanged.connect(self._push_live_config)
        self.cb_refine.toggled.connect(self._push_live_config)
        self.cb_live_punct.toggled.connect(self._push_live_config)
        self.cb_live_silence.toggled.connect(self._push_live_config)
        self.cb_reduce_motion.toggled.connect(self._on_reduce_motion_toggled)
        self.sb_interval.valueChanged.connect(self._push_screen_config)
        self.cb_screen_tgt.currentIndexChanged.connect(self._push_screen_config)
        self.cb_sub_click.toggled.connect(self._on_sub_click_toggled)
        self.subtitle.moved.connect(self._on_subtitle_moved)
        self.subtitle.resized.connect(self._on_subtitle_resized)
        self.subtitle.positionReset.connect(self._on_subtitle_reset)
        self.subtitle.fontSizeChanged.connect(self._on_subtitle_font_size)
        self.panel.fontSizeChanged.connect(self._on_panel_font_size)
        self.apply_settings()
        self.bind_controllers()
        self.set_model_status(model_status())
        self._last_model_poll = 0.0
        self._refresh_model_states(force=True)
        self._center_on_screen()

        self._clock = QTimer(self)
        self._clock.setInterval(500)
        self._clock.timeout.connect(self._tick)
        self._clock.start()

        self.log(f"{APP_NAME_CN} {VERSION} 界面就绪")
        self._theme_ready = True
        # 语言要在语言/设备下拉与模型状态 chip 都填好之后再套一次（_build_ui 末尾那次覆盖不全）
        self._apply_language_now()

    # ==================================================================
    # 构建 UI
    # ==================================================================
    def _init_resize_hook(self) -> None:
        """无边框窗口：给原生窗口挂 WNDPROC，让四边/四角可以直接拖动缩放。

        之前的实现只在状态栏放了一个 QSizeGrip，窗口右/下边缘完全拖不动。
        只在 Windows + 窗口已创建出 HWND 时生效；失败时静默退回 QSizeGrip。
        """
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            if not hwnd:
                return
            user32 = ctypes.windll.user32

            user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.CallWindowProcW.argtypes = [
                ctypes.c_ssize_t,
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            user32.CallWindowProcW.restype = ctypes.c_ssize_t

            GWL_WNDPROC = -4
            old = user32.GetWindowLongPtrW(hwnd, GWL_WNDPROC)
            if not old:
                return

            @ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t,
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            )
            def _wndproc(hwnd_, msg, wparam, lparam):
                try:
                    if msg == _WM_ENTERSIZEMOVE:
                        self._native_resizing = True
                    elif msg == _WM_EXITSIZEMOVE:
                        self._native_resizing = False
                    elif msg == _WM_NCHITTEST and not self._native_resizing:
                        gx = ctypes.c_short(lparam & 0xFFFF).value
                        gy = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                        pos = self.mapFromGlobal(QPoint(gx, gy))
                        hit = self._hit_edge(pos)
                        if hit:
                            return hit
                except Exception:  # noqa: BLE001 - 缩放探测失败不影响正常消息
                    pass
                return user32.CallWindowProcW(old, hwnd_, msg, wparam, lparam)

            new = user32.SetWindowLongPtrW(hwnd, GWL_WNDPROC, ctypes.cast(_wndproc, ctypes.c_void_p).value)
            if not new:
                return
            # 保持引用，否则回调会被 GC 回收后崩溃
            self._wndproc_ref = _wndproc
            self._wndproc_old = new
            self._resize_hooked = True
        except Exception:  # noqa: BLE001 - 非 Windows / 无权限时保持原行为
            self._resize_hooked = False

    def _hit_edge(self, pos: QPoint) -> int:
        """窗口坐标落在可缩放边缘/角落上时返回 Win32 HT* 常量，否则 0。"""
        if self.isMaximized() or self.isFullScreen():
            return 0
        m = RESIZE_MARGIN
        left, top = pos.x() <= m, pos.y() <= m
        right, bottom = pos.x() >= self.width() - m, pos.y() >= self.height() - m
        if left and top:
            return _HTTOPLEFT
        if right and top:
            return _HTTOPRIGHT
        if left and bottom:
            return _HTBOTTOMLEFT
        if right and bottom:
            return _HTBOTTOMRIGHT
        if left:
            return _HTLEFT
        if right:
            return _HTRIGHT
        if bottom:
            return _HTBOTTOM
        if top:
            return _HTTOP
        return 0

    def _restore_resize_hook(self) -> None:
        """退出前把原生窗口过程换回去，避免窗口销毁后回调进已失效的 Python 对象。"""
        if sys.platform != "win32" or not getattr(self, "_resize_hooked", False):
            return
        try:
            hwnd = int(self.winId())
            if hwnd and self._wndproc_old:
                ctypes.windll.user32.SetWindowLongPtrW(hwnd, -4, self._wndproc_old)
        except Exception:  # noqa: BLE001 - 还原失败不影响退出
            pass
        self._resize_hooked = False
        self._wndproc_ref = None

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        base = QVBoxLayout(central)
        base.setContentsMargins(0, 0, 0, 0)
        base.setSpacing(0)

        self.root = QFrame(central)
        self.root.setObjectName("Root")
        base.addWidget(self.root)
        root_lay = QVBoxLayout(self.root)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)

        # ---- 标题栏 ----
        root_lay.addWidget(self._build_titlebar())

        # ---- 主体：左侧导航 + 内容 ----
        body = QWidget(self.root)
        body_lay = QHBoxLayout(body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(0)
        root_lay.addWidget(body, 1)

        body_lay.addWidget(self._build_nav(body))

        content = QWidget(body)
        content.setObjectName("ContentArea")
        content_lay = QVBoxLayout(content)
        content_lay.setContentsMargins(0, 0, 0, 0)
        content_lay.setSpacing(0)
        body_lay.addWidget(content, 1)

        self.stack = QStackedWidget(content)
        self.stack.addWidget(self._scroll_page(self._build_live_page()))
        self.stack.addWidget(self._scroll_page(self._build_screen_page()))
        self.stack.addWidget(self._scroll_page(self._build_models_page()))
        self.stack.addWidget(self._scroll_page(self._build_settings_page()))
        self.update_banner = self._build_update_banner(content)
        self.warn_banner = self._build_warn_banner(content)
        content_lay.addWidget(self.update_banner)
        content_lay.addWidget(self.warn_banner)
        content_lay.addWidget(self.stack, 1)

        self.log_view = QPlainTextEdit(content)
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(self.LOG_MAX_LINES)
        # 6 行日志 + 内边距：再矮就只剩两三行，日志卡在窗口里毫无信息量
        self.log_view.setFixedHeight(132)

        # 日志放进卡片里：标题 + 关闭按钮，左右与页面卡片共用 28px 栅格
        log_card = QFrame(content)
        log_card.setObjectName("Card")
        log_lay = QVBoxLayout(log_card)
        log_lay.setContentsMargins(16, 10, 16, 12)
        log_lay.setSpacing(6)
        log_head = QHBoxLayout()
        log_head.setContentsMargins(0, 0, 0, 0)
        log_head.setSpacing(8)
        log_title = QLabel("运行日志", log_card)
        log_title.setObjectName("CardTitle")
        log_head.addWidget(log_title)
        log_head.addStretch(1)
        btn_log_close = QPushButton("关闭", log_card)
        btn_log_close.setObjectName("GhostBtn")
        btn_log_close.setFixedHeight(24)
        btn_log_close.setStyleSheet("font-size: 12px; padding: 1px 10px;")
        btn_log_close.clicked.connect(lambda: self._btn_log.setChecked(False))
        log_head.addWidget(btn_log_close)
        log_lay.addLayout(log_head)
        log_lay.addWidget(self.log_view)

        log_wrap = QWidget(content)
        lw = QVBoxLayout(log_wrap)
        # 上边距 12：滚动区里的卡片被视口底边裁到一半时，和日志卡之间仍有一道清楚的缝
        lw.setContentsMargins(28, 12, 28, 8)
        lw.setSpacing(0)
        lw.addWidget(log_card)
        log_wrap.setVisible(False)
        self._log_wrap = log_wrap
        content_lay.addWidget(log_wrap)

        # ---- 底部状态栏 ----
        root_lay.addWidget(self._build_statusbar())

        self._nav_buttons[0].setChecked(True)
        self.stack.setCurrentIndex(0)
        self._refresh_nav_icons()
        self._apply_language_now()

    def _apply_language_now(self, root: QWidget | None = None) -> int:
        """把静态界面文字翻成当前语言（目前只有 zh / en；默认 zh 为无操作）。"""
        try:
            from app.i18n import apply_language, normalize_language

            lang = normalize_language(getattr(self.settings, "language", "system"))
            if lang == "zh":
                return 0
            target = root if root is not None else self
            count = apply_language(target, lang)
            if root is None:
                self.log(f"界面语言：English（已翻译 {count} 处静态文本）")
            return count
        except Exception as exc:  # noqa: BLE001 - 翻译失败保持中文原样
            log.debug("应用界面语言失败: %s", exc)
            return 0

    def _tr_dynamic(self, text: str) -> str:
        """翻译运行期动态设置的界面文案（仅英文界面生效；中文 / 未收录文案原样返回）。

        ``tr_dynamic`` 永远不抛异常；这里再兜一层，翻译失败绝不能影响状态刷新。
        """
        try:
            from app.i18n import tr_dynamic

            return tr_dynamic(text, getattr(self.settings, "language", "system"))
        except Exception:  # noqa: BLE001 - 翻译失败保持原文
            return text

    # ------------------------------------------------------------ 标题栏
    def _build_titlebar(self) -> _TitleBar:
        self.titlebar = _TitleBar(self.root)
        tb = QHBoxLayout(self.titlebar)
        tb.setContentsMargins(14, 0, 6, 0)
        tb.setSpacing(8)
        vcenter = Qt.AlignmentFlag.AlignVCenter

        # Logo
        self._logo = QLabel("译", self.titlebar)
        self._logo.setObjectName("LogoMark")
        self._logo.setFixedSize(26, 26)
        self._logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        try:
            base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
            logo_pm = QPixmap(str(base / "assets" / "app.png"))
            if not logo_pm.isNull():
                self._logo.setPixmap(
                    logo_pm.scaled(
                        26, 26,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                self._logo.setText("")
                self._logo.setStyleSheet("background: transparent; border-radius: 6px;")
        except Exception:  # noqa: BLE001 - 没有图标资产时退回文字 Logo
            self._logo.setText("译")
        tb.addWidget(self._logo, 0, vcenter)
        tb.addSpacing(2)

        self._app_title = QLabel(APP_NAME_CN, self.titlebar)
        self._app_title.setObjectName("AppTitle")
        tb.addWidget(self._app_title, 0, vcenter)

        # 版本号
        self._version_chip = QLabel(f"v{VERSION}", self.titlebar)
        self._version_chip.setObjectName("VersionChip")
        self._version_chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tb.addWidget(self._version_chip, 0, vcenter)
        tb.addSpacing(6)

        # 运行状态：圆点 + 文本（无底色，避免标题栏堆徽标）
        self._status_dot = QLabel("●", self.titlebar)
        self._status_dot.setObjectName("Dot")
        self._status_dot.setFixedWidth(10)
        self._status_dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._status_dot.setStyleSheet(f"color: {theme.MUTED}; font-size: 9px;")
        tb.addWidget(self._status_dot, 0, vcenter)

        self._title_state = QLabel("空闲", self.titlebar)
        self._title_state.setObjectName("TitleState")
        self._title_state.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tb.addWidget(self._title_state, 0, vcenter)
        tb.addStretch(1)

        # 主题：图标按钮 + 菜单
        self._theme_menu = QMenu(self.titlebar)
        self._theme_actions: dict[str, object] = {}
        for key, label in theme.THEME_CHOICES:
            act = self._theme_menu.addAction(label)
            act.setCheckable(True)
            act.triggered.connect(lambda _=False, k=key: self._set_theme(k))
            self._theme_actions[key] = act

        self._btn_theme = _WinBtn("theme", self.titlebar)
        self._btn_theme.setObjectName("IconBtn")
        self._btn_theme.setToolTip("外观：跟随系统 / 浅色 / 深色 / 国风配色 / 高对比度")
        self._btn_theme.setAccessibleName("切换外观主题")
        self._btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_theme.clicked.connect(self._show_theme_menu)
        tb.addWidget(self._btn_theme, 0, vcenter)

        # 窗口按钮
        self._btn_min = _WinBtn("min", self.titlebar)
        self._btn_min.setObjectName("WinBtn")
        self._btn_min.setToolTip("最小化")
        self._btn_min.setAccessibleName("最小化")
        self._btn_min.clicked.connect(self.showMinimized)
        tb.addWidget(self._btn_min, 0, vcenter)

        self._btn_max = _WinBtn("max", self.titlebar)
        self._btn_max.setObjectName("WinBtn")
        self._btn_max.setToolTip("最大化")
        self._btn_max.setAccessibleName("最大化或还原")
        self._btn_max.clicked.connect(self._toggle_max)
        tb.addWidget(self._btn_max, 0, vcenter)

        self._btn_close = _WinBtn("close", self.titlebar)
        self._btn_close.setObjectName("WinCloseBtn")
        self._btn_close.setToolTip("关闭")
        self._btn_close.setAccessibleName("关闭窗口")
        self._btn_close.clicked.connect(self.close)
        tb.addWidget(self._btn_close, 0, vcenter)
        return self.titlebar

    def _toggle_max(self) -> None:
        if self.isMaximized():
            self.showNormal()
            self._btn_max.set_kind("max")
        else:
            self.showMaximized()
            self._btn_max.set_kind("restore")

    def _show_theme_menu(self) -> None:
        btn = self._btn_theme
        self._theme_menu.exec(btn.mapToGlobal(QPoint(0, btn.height() + 4)))

    # ------------------------------------------------------------ 左侧导航
    def _build_nav(self, parent: QWidget) -> QFrame:
        nav = QFrame(parent)
        nav.setObjectName("NavBar")
        nav.setFixedWidth(196)
        nav_lay = QVBoxLayout(nav)
        nav_lay.setContentsMargins(8, 10, 8, 10)
        nav_lay.setSpacing(2)

        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav_buttons: list[QPushButton] = []
        for idx, (text, tip) in enumerate(
            [
                ("同声传译", "实时识别并翻译系统声音/麦克风"),
                ("屏幕翻译", "框选屏幕区域，OCR + 翻译悬浮显示"),
                ("模型", "本地模型状态与下载进度"),
                ("设置", "字幕样式、全局热键、模型目录"),
            ]
        ):
            btn = QPushButton(text, nav)
            btn.setObjectName("NavBtn")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(tip)
            btn.setMinimumHeight(34)
            btn.setIconSize(QSize(16, 16))
            btn.clicked.connect(lambda _=False, i=idx: self._switch_page(i))
            btn.toggled.connect(lambda _=False: self._refresh_nav_icons())
            self._nav_group.addButton(btn, idx)
            self._nav_buttons.append(btn)
            nav_lay.addWidget(btn)
        nav_lay.addStretch(1)

        foot = QFrame(nav)
        foot.setObjectName("NavFoot")
        foot_lay = QVBoxLayout(foot)
        foot_lay.setContentsMargins(10, 6, 10, 4)
        foot_lay.setSpacing(6)
        self._nav_hint = QLabel("Ctrl+Alt+S 框选\nCtrl+Alt+L 同传", foot)
        self._nav_hint.setObjectName("NavHint")
        self._nav_hint.setWordWrap(True)
        foot_lay.addWidget(self._nav_hint)
        nav_lay.addWidget(foot)
        return nav

    # ------------------------------------------------------------ 状态栏
    def _build_statusbar(self) -> QFrame:
        status = QFrame(self.root)
        status.setObjectName("StatusBar")
        status.setFixedHeight(32)
        sb = QHBoxLayout(status)
        sb.setContentsMargins(16, 0, 6, 0)
        sb.setSpacing(10)
        vcenter = Qt.AlignmentFlag.AlignVCenter

        self._model_summary = QLabel("模型 ?", status)
        self._model_summary.setObjectName("Chip")
        self._model_summary.setToolTip("本地模型准备状态")
        sb.addWidget(self._model_summary, 0, vcenter)

        self._latency_label = QLabel("延迟  —", status)
        self._latency_label.setObjectName("StatusText")
        sb.addWidget(self._latency_label, 0, vcenter)
        sb.addStretch(1)

        # 单项模型徽标：仅用于 tooltip / 汇总，不在状态栏占位
        self._badges: dict[str, QLabel] = {}
        for key, name in MODEL_LABELS:
            lb = QLabel(f"{name} ?", status)
            lb.setObjectName("Chip")
            lb.setToolTip(f"{name} 模型状态")
            lb.setVisible(False)
            self._badges[key] = lb

        self._btn_log = QPushButton("日志", status)
        self._btn_log.setObjectName("GhostBtn")
        self._btn_log.setCheckable(True)
        self._btn_log.setToolTip("显示/隐藏运行日志")
        self._btn_log.setFixedHeight(24)
        self._btn_log.setStyleSheet("font-size: 12px; padding: 1px 10px;")
        self._btn_log.toggled.connect(self._toggle_log)
        sb.addWidget(self._btn_log, 0, vcenter)

        grip = QSizeGrip(status)
        grip.setFixedSize(14, 14)
        sb.addWidget(grip, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom)
        return status

    def _scroll_page(self, page: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(page)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 滚动条出现/消失会改变页面内容宽度：日志卡需要跟着重算右边距才能继续对齐
        area.verticalScrollBar().rangeChanged.connect(self._sync_log_margins)
        # 页面空白处/卡片/标签也能拖动窗口（滚动区域会吞掉按下事件）
        from app.ui import drag

        self._drag_areas = getattr(self, "_drag_areas", [])
        self._drag_areas.append(drag.install(self, area.viewport()))
        return area

    def _page_shell(
        self, title: str, desc: str, eyebrow: str = ""
    ) -> tuple[QWidget, QVBoxLayout]:
        """页面骨架：标题 + 说明 + 内容。``eyebrow`` 保留参数但不再渲染。"""
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(28, 20, 28, 20)
        lay.setSpacing(16)
        head = QVBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(4)
        t = QLabel(title, page)
        t.setObjectName("PageTitle")
        d = QLabel(desc, page)
        d.setObjectName("PageDesc")
        d.setWordWrap(True)
        head.addWidget(t)
        head.addWidget(d)
        lay.addLayout(head)
        return page, lay

    # ---------------------------------------------------------- 同传页
    def _build_live_page(self) -> QWidget:
        page, lay = self._page_shell(
            "同声传译",
            "Windows 实时字幕 / 本地流式 ASR → 翻译 → 双语字幕；识别与翻译默认全在本机。",
            "LIVE CAPTION",
        )

        top = QHBoxLayout()
        top.setSpacing(16)

        # ---- 音源与语言 ----
        src_card, src_lay = _make_card(
            "音源与语言", "选择采集来源、语言对与翻译引擎；点开始即生效。"
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(5)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)

        grid.addWidget(_form_label("音源", src_card), 0, 0)
        self.cb_source = _ComboBox(src_card)
        for code, label in SOURCE_LABELS:
            self.cb_source.addItem(label, code)
        self.cb_source.currentIndexChanged.connect(self._on_source_changed)
        # 音源与“选择文件…”共用一行：文件模式下按钮出现时不会被下拉框压住
        source_row = QHBoxLayout()
        source_row.setContentsMargins(0, 0, 0, 0)
        source_row.setSpacing(8)
        source_row.addWidget(self.cb_source, 1)
        self.btn_file = QPushButton("选择文件…", src_card)
        self.btn_file.setObjectName("GhostBtn")
        self.btn_file.setMinimumHeight(BTN_H)
        self.btn_file.clicked.connect(self._choose_audio_file)
        self.btn_file.setVisible(False)
        source_row.addWidget(self.btn_file, 0)
        grid.addLayout(source_row, 0, 1, 1, 3)

        self.lbl_device = _form_label("设备", src_card)
        grid.addWidget(self.lbl_device, 1, 0)
        # 「设备」行与「音频窗口」行共用同一个格子，按音源显示其中一行
        self._device_box = QWidget(src_card)
        device_box_lay = QVBoxLayout(self._device_box)
        device_box_lay.setContentsMargins(0, 0, 0, 0)
        device_box_lay.setSpacing(0)
        self._device_row = QWidget(self._device_box)
        dev_row = QHBoxLayout(self._device_row)
        dev_row.setContentsMargins(0, 0, 0, 0)
        dev_row.setSpacing(8)
        self.cb_device = _ComboBox(self._device_row)
        self.cb_device.setMinimumWidth(150)
        self.cb_device.setToolTip("采集设备；完整名称见下拉列表")
        # 下拉框的可视宽度不跟着最长的设备名走（否则整张卡片被撑宽），放不下就省略
        self.cb_device.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cb_device.setMinimumContentsLength(10)
        self.btn_refresh_dev = QPushButton("刷新", self._device_row)
        self.btn_refresh_dev.setObjectName("GhostBtn")
        self.btn_refresh_dev.setFixedWidth(64)
        self.btn_refresh_dev.clicked.connect(lambda: self._fill_devices(force=True))
        # 下拉框占满整行（设备名很长），刷新按钮贴在最右：右缘与下面几行对齐
        dev_row.addWidget(self.cb_device, 1)
        dev_row.addWidget(self.btn_refresh_dev, 0)
        device_box_lay.addWidget(self._device_row)
        # ---- 窗口声音：抓取指定窗口所在进程的声音（WASAPI 进程回环）----
        self._audio_window_row = QWidget(self._device_box)
        aw_row = QHBoxLayout(self._audio_window_row)
        aw_row.setContentsMargins(0, 0, 0, 0)
        aw_row.setSpacing(8)
        self.cb_audio_window = _ComboBox(self._audio_window_row)
        self.cb_audio_window.setToolTip(
            "选择要抓取声音的窗口：只捕获该窗口所在进程播放的声音（浏览器/播放器/会议软件）；"
            "若系统不支持进程回环，自动回退到该窗口所在的播放设备"
        )
        self.cb_audio_window.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cb_audio_window.setMinimumContentsLength(8)
        self.cb_audio_window.currentIndexChanged.connect(self._on_audio_window_selected)
        self.btn_audio_window_refresh = QPushButton("刷新", self._audio_window_row)
        self.btn_audio_window_refresh.setObjectName("GhostBtn")
        self.btn_audio_window_refresh.setFixedWidth(64)
        self.btn_audio_window_refresh.setToolTip("重新列出有标题的窗口")
        self.btn_audio_window_refresh.clicked.connect(lambda: self._refresh_audio_windows())
        aw_row.addWidget(self.cb_audio_window, 1)
        aw_row.addWidget(self.btn_audio_window_refresh, 0)
        device_box_lay.addWidget(self._audio_window_row)
        self._audio_window_row.setVisible(False)
        self._audio_win_pids: dict[int, tuple[int, str]] = {}
        grid.addWidget(self._device_box, 1, 1, 1, 3)

        # 源/目标语言各占一行：挤在同一行时第二个标签会落在控件列中间，
        # 两个下拉宽度也不一样（198 / 116），整张卡片的右缘对不齐
        grid.addWidget(_form_label("源语言", src_card), 2, 0)
        self.cb_src_lang = _ComboBox(src_card)
        grid.addWidget(self.cb_src_lang, 2, 1, 1, 3)
        grid.addWidget(_form_label("目标语言", src_card), 3, 0)
        self.cb_tgt_lang = _ComboBox(src_card)
        grid.addWidget(self.cb_tgt_lang, 3, 1, 1, 3)

        grid.addWidget(_form_label("语音识别", src_card), 4, 0)
        self.cb_asr = _ComboBox(src_card)
        self.cb_asr.addItem("自动（优先 Windows 实时字幕）", "auto")
        self.cb_asr.addItem("Windows 实时字幕（推荐，Win11）", "live_captions")
        self.cb_asr.addItem("本地流式 ASR（sherpa-onnx）", "local")
        self.cb_asr.setToolTip(
            "Windows 实时字幕是 Win11 自带的语音识别：准确率高、带标点和大小写，"
            "需先在 Windows 里启用「实时字幕」并把语言设为与上方「源语言」一致。"
            "它按实时字幕自己的设置收听（默认系统声音，可在实时字幕设置里勾选麦克风），"
            "本页「音源 / 设备」、输入电平与语音朗读不生效。选「本地流式 ASR」则仍用 sherpa-onnx 与所选音源。"
        )
        self.cb_asr.currentIndexChanged.connect(self._on_asr_engine_changed)
        grid.addWidget(self.cb_asr, 4, 1, 1, 3)
        self.lbl_asr_note = QLabel("", src_card)
        self.lbl_asr_note.setObjectName("Hint")
        self.lbl_asr_note.setWordWrap(True)
        self.lbl_asr_note.setVisible(False)
        grid.addWidget(self.lbl_asr_note, 5, 0, 1, 4)

        grid.addWidget(_form_label("翻译引擎", src_card), 6, 0)
        self.cb_live_mt = _ComboBox(src_card)
        self.cb_live_mt.addItem("高质量：NLLB-600M（本地推荐，约 0.3s/句）", "quality")
        self.cb_live_mt.addItem(
            "在线·快：B站 Index-Translate-2B（约 0.2~0.4s）", "bili-2b"
        )
        self.cb_live_mt.addItem(
            "在线·均衡：B站 Index-Translate-9B（约 0.4~0.7s）", "bili-9b"
        )
        self.cb_live_mt.addItem(
            "在线·预览：B站 Index-Translate-35B-A3B（较慢，质量最高）", "bili-35b"
        )
        self.cb_live_mt.addItem("快速：Opus-MT（本地，省 CPU，片段译文较粗）", "fast")
        grid.addWidget(self.cb_live_mt, 6, 1, 1, 3)

        self.cb_tts = QCheckBox("语音朗读译文（TTS）", src_card)
        self.cb_tts.setToolTip("译文转成语音播放（MeloTTS，本地）")
        self.cb_refine = QCheckBox("句末整句精修", src_card)
        self.cb_refine.setChecked(True)
        self.cb_refine.setToolTip("句末用整句重新翻译，更准，约 +0.3~1s 延迟")
        check_row = QHBoxLayout()
        check_row.setContentsMargins(0, 2, 0, 2)
        check_row.setSpacing(18)
        check_row.addWidget(self.cb_tts)
        check_row.addWidget(self.cb_refine)
        check_row.addStretch(1)
        grid.addLayout(check_row, 7, 0, 1, 4)

        grid.addWidget(_form_label("语音译文字", src_card), 8, 0)
        self.cb_speech = _ComboBox(src_card)
        self.cb_speech.addItem("本地流式：ASR + 本地翻译（默认，全离线）", "local")
        self.cb_speech.addItem("B站 S2TT-2B：语音直译字幕（在线，快）", "s2tt-2b")
        self.cb_speech.addItem("B站 S2TT-9B：语音直译字幕（在线，均衡）", "s2tt-9b")
        self.cb_speech.setToolTip(
            "句末把整句音频发给 B站 Index-Echo，最终字幕用 S2TT 译文替换；"
            "片段仍由本地 ASR/MT 实时显示。公开接口目前主要支持中文语音→英/日/西/韩等，"
            "英文→中文会自动回退本地整句精修。"
        )
        grid.addWidget(self.cb_speech, 8, 1, 1, 3)

        grid.addWidget(_form_label("语音译语音", src_card), 9, 0)
        self.cb_s2st = _ComboBox(src_card)
        self.cb_s2st.addItem("关闭（字幕模式）", "")
        self.cb_s2st.addItem("B站 S2ST-2B：语音译语音（在线，实验）", "2b")
        self.cb_s2st.addItem("B站 S2ST-9B：语音译语音（在线，较慢）", "9b")
        self.cb_s2st.setToolTip(
            "句末上传整句音频，播放保留音色的目标语语音；公开接口目前主要支持中文语音"
            "→英/日/西/韩，其他方向会跳过。播放期间会暂停采集以避免回环。"
        )
        grid.addWidget(self.cb_s2st, 9, 1, 1, 3)
        src_lay.addLayout(grid)
        src_lay.addStretch(1)
        top.addWidget(src_card, 3)

        # ---- 控制 ----
        ctl_card, ctl_lay = _make_card("控制", "一键开始/停止；指标随字幕实时刷新。")
        status_row, self._live_dot, self.live_status = _status_row(ctl_card, "就绪")
        ctl_lay.addLayout(status_row)

        # ---- 输入电平：静音暂停 / 设备没声音时最直观的排查线索 ----
        lvl_row = QHBoxLayout()
        lvl_row.setContentsMargins(0, 0, 0, 0)
        lvl_row.setSpacing(8)
        lvl_cap = QLabel("输入电平", ctl_card)
        lvl_cap.setObjectName("Hint")
        self._level_meter = _LevelMeter(ctl_card)
        lvl_row.addWidget(lvl_cap)
        lvl_row.addWidget(self._level_meter, 1)
        ctl_lay.addLayout(lvl_row)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_start_live = QPushButton("开始同传", ctl_card)
        self.btn_start_live.setObjectName("PrimaryBtn")
        self.btn_start_live.setMinimumHeight(BTN_H)
        self.btn_start_live.clicked.connect(self._on_start_live)
        self.btn_stop_live = QPushButton("停止", ctl_card)
        self.btn_stop_live.setObjectName("DangerBtn")
        self.btn_stop_live.setMinimumHeight(BTN_H)
        self.btn_stop_live.setEnabled(False)
        self.btn_stop_live.clicked.connect(self._on_stop_live)
        row.addWidget(self.btn_start_live, 1)
        row.addWidget(self.btn_stop_live, 1)
        ctl_lay.addLayout(row)

        metrics = QGridLayout()
        metrics.setHorizontalSpacing(8)
        metrics.setVerticalSpacing(8)
        box, self.lbl_runtime = _stat_card(ctl_card, "运行时长")
        metrics.addWidget(box, 0, 0)
        box, self.lbl_count = _stat_card(ctl_card, "已翻译句数")
        metrics.addWidget(box, 0, 1)
        box, self.lbl_latency = _stat_card(ctl_card, "平均延迟")
        metrics.addWidget(box, 1, 0)
        box, self.lbl_rtf = _stat_card(ctl_card, "RTF")
        metrics.addWidget(box, 1, 1)
        ctl_lay.addLayout(metrics)
        ctl_lay.addStretch(1)

        self.btn_subtitle = QPushButton("显示字幕窗", ctl_card)
        self.btn_subtitle.setObjectName("GhostBtn")
        self.btn_subtitle.setMinimumHeight(BTN_H)
        self.btn_subtitle.clicked.connect(self.toggle_subtitle)

        self.btn_sub_move = QPushButton("移动字幕", ctl_card)
        self.btn_sub_move.setObjectName("GhostBtn")
        self.btn_sub_move.setCheckable(True)
        self.btn_sub_move.setMinimumHeight(BTN_H)
        self.btn_sub_move.setToolTip("开启后字幕窗可拖动/滚轮缩放；完成后取消勾选恢复点击穿透")
        self.btn_sub_move.toggled.connect(self._on_sub_move_toggled)

        sub_row = QHBoxLayout()
        sub_row.setSpacing(8)
        sub_row.addWidget(self.btn_subtitle, 1)
        sub_row.addWidget(self.btn_sub_move, 1)
        ctl_lay.addLayout(sub_row)
        top.addWidget(ctl_card, 2)
        lay.addLayout(top)

        # ---- 最近字幕 ----
        live_tools = self._make_list_tools("live")
        sub_card, sub_lay = _make_card(
            "最近字幕", "", "原文灰 · 译文亮 · 新内容置顶", live_tools
        )
        self.live_table = self._make_table(
            ["时间", "原文", "译文", "延迟"], sub_card, "等待字幕：点击“开始同传”后这里实时出现双语字幕"
        )
        self._set_col_stretch(
            self.live_table,
            {1: QHeaderView.ResizeMode.Stretch, 2: QHeaderView.ResizeMode.Stretch,
             0: QHeaderView.ResizeMode.ResizeToContents, 3: QHeaderView.ResizeMode.ResizeToContents},
        )
        # 延迟列的表头与数值都右对齐：左对齐时“延迟”右缘和数值右缘差出一截
        hdr = self.live_table.horizontalHeaderItem(3)
        if hdr is not None:
            hdr.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        # 至少露出 4 行：窗口矮或日志卡打开时表格会被压到只剩表头加一行
        # （表头 32 + 单行 34；用实测值而不是 defaultSectionSize，后者此时还没生效）
        self.live_table.setMinimumHeight(32 + 4 * 34 + 2)
        sub_lay.addWidget(self.live_table)
        # 卡片按内容收口：多出来的高度留在卡片外面，不在卡片内部留一大片空白
        lay.addWidget(sub_card)
        lay.addStretch(1)
        return page

    # ------------------------------------------------------ 屏幕翻译页
    def _build_screen_page(self) -> QWidget:
        page, lay = self._page_shell(
            "屏幕翻译",
            "框选屏幕上的字幕/文字区域，周期截图 OCR 后用悬浮面板显示译文，可覆盖原文。",
            "SCREEN TRANSLATE",
        )

        top = QHBoxLayout()
        top.setSpacing(16)

        # ---- 区域与识别 ----
        region_card, region_lay = _make_card(
            "区域与识别", "先框选区域，再按间隔截图识别。"
        )
        self.btn_region = QPushButton("框选区域", region_card)
        self.btn_region.setObjectName("GhostBtn")
        self.btn_region.setMinimumHeight(BTN_H)
        self.btn_region.clicked.connect(self._on_select_region)
        region_lay.addWidget(self.btn_region)

        self.region_info = QLabel("尚未选择区域", region_card)
        self.region_info.setObjectName("Muted")
        self.region_info.setWordWrap(True)
        region_lay.addWidget(self.region_info)

        # ---- 区域预设：常用区域一键切换 ----
        preset_row = QHBoxLayout()
        preset_row.setContentsMargins(0, 0, 0, 0)
        preset_row.setSpacing(8)
        self.cb_region_preset = _ComboBox(region_card)
        self.cb_region_preset.setToolTip("选择已保存的区域预设；保存后下次启动也能用")
        self.cb_region_preset.currentIndexChanged.connect(self._on_region_preset_selected)
        self.btn_preset_save = QPushButton("保存当前", region_card)
        self.btn_preset_save.setObjectName("GhostBtn")
        self.btn_preset_save.setMinimumHeight(BTN_H)
        self.btn_preset_save.setToolTip("把当前选区存为一个可复用的区域预设")
        self.btn_preset_save.clicked.connect(self._save_region_preset)
        self.btn_preset_del = QPushButton("删除", region_card)
        self.btn_preset_del.setObjectName("GhostBtn")
        self.btn_preset_del.setMinimumHeight(BTN_H)
        self.btn_preset_del.setToolTip("删除当前选中的区域预设")
        self.btn_preset_del.clicked.connect(self._delete_region_preset)
        preset_row.addWidget(self.cb_region_preset, 1)
        preset_row.addWidget(self.btn_preset_save)
        preset_row.addWidget(self.btn_preset_del)
        region_lay.addLayout(preset_row)

        # ---- 捕捉窗口：跟随指定窗口（PrintWindow 取图，窗口移动也能跟上）----
        win_row = QHBoxLayout()
        win_row.setContentsMargins(0, 0, 0, 0)
        win_row.setSpacing(8)
        win_row.addWidget(_form_label("捕捉窗口", region_card))
        self.cb_window = _ComboBox(region_card)
        self.cb_window.setToolTip(
            "选择要翻译的窗口：持续捕捉该窗口的客户区并跟随其移动/缩放；"
            "选第一项则回到框选区域模式"
        )
        self.cb_window.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.cb_window.setMinimumContentsLength(10)
        self.cb_window.currentIndexChanged.connect(self._on_window_selected)
        self.btn_window_refresh = QPushButton("刷新", region_card)
        self.btn_window_refresh.setObjectName("GhostBtn")
        self.btn_window_refresh.setFixedWidth(64)
        self.btn_window_refresh.setMinimumHeight(BTN_H)
        self.btn_window_refresh.setToolTip("重新列出当前打开的窗口")
        self.btn_window_refresh.clicked.connect(lambda: self._refresh_windows())
        win_row.addWidget(self.cb_window, 1)
        win_row.addWidget(self.btn_window_refresh, 0)
        region_lay.addLayout(win_row)

        self.btn_reader = QPushButton("整页翻译（阅读模式）", region_card)
        self.btn_reader.setObjectName("GhostBtn")
        self.btn_reader.setMinimumHeight(BTN_H)
        self.btn_reader.setToolTip("抓取当前选区，按段落翻译成可滚动文章（不占用悬浮面板）")
        self.btn_reader.clicked.connect(self._on_reader_translate)

        self.btn_overlay = QPushButton("覆盖原文（沉浸式）", region_card)
        self.btn_overlay.setObjectName("GhostBtn")
        self.btn_overlay.setMinimumHeight(BTN_H)
        self.btn_overlay.setToolTip(
            "把译文直接画在每个原文段落上，只遮住文字块；覆盖层是纯渲染层，鼠标穿透，"
            "点击/滚动仍作用于原窗口。再点一次可重新识别并覆盖。"
        )
        self.btn_overlay.clicked.connect(self._on_overlay_translate)

        reader_row = QHBoxLayout()
        reader_row.setSpacing(8)
        self.btn_reader.setFixedWidth(176)
        self.btn_overlay.setFixedWidth(176)
        reader_row.addWidget(self.btn_reader)
        reader_row.addWidget(self.btn_overlay)
        reader_row.addStretch(1)
        region_lay.addLayout(reader_row)
        region_lay.addWidget(_divider(region_card))

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        grid.addWidget(_form_label("目标语言", region_card), 0, 0)
        self.cb_screen_tgt = _ComboBox(region_card)
        grid.addWidget(self.cb_screen_tgt, 0, 1)
        grid.addWidget(_form_label("翻译引擎", region_card), 1, 0)
        self.cb_screen_mt = _ComboBox(region_card)
        self.cb_screen_mt.addItem("高质量：NLLB-600M（本地推荐）", "quality")
        self.cb_screen_mt.addItem("在线·快：B站 Index-Translate-2B", "bili-2b")
        self.cb_screen_mt.addItem("在线·均衡：B站 Index-Translate-9B", "bili-9b")
        self.cb_screen_mt.addItem("在线·预览：B站 Index-Translate-35B-A3B", "bili-35b")
        self.cb_screen_mt.addItem("快速：Opus-MT（更省 CPU）", "fast")
        grid.addWidget(self.cb_screen_mt, 1, 1)
        grid.addWidget(_form_label("刷新间隔", region_card), 2, 0)
        self.sb_interval = _DoubleSpinBox(region_card)
        self.sb_interval.setRange(0.3, 10.0)
        self.sb_interval.setSingleStep(0.1)
        self.sb_interval.setDecimals(1)
        self.sb_interval.setSuffix(" 秒")
        grid.addWidget(self.sb_interval, 2, 1)
        grid.addWidget(_form_label("OCR 语言", region_card), 3, 0)
        self.cb_ocr_lang = _ComboBox(region_card)
        self.cb_ocr_lang.setToolTip(
            "自动：英文文本优先用 Windows 自带 OCR（保留空格、更快），中文/混排用 RapidOCR。"
            "仅 RapidOCR：始终用中英混合模型。其余为已安装的 Windows OCR 语言；下次开始生效。"
        )
        grid.addWidget(self.cb_ocr_lang, 3, 1)
        region_lay.addLayout(grid)
        region_lay.addStretch(1)
        top.addWidget(region_card, 2)

        # ---- 显示与控制 ----
        param_card, param_lay = _make_card(
            "显示与控制", "面板可覆盖原文；也可选择同时显示识别原文。"
        )
        status_row, self._screen_dot, self.screen_status = _status_row(param_card, "就绪")
        self.btn_panel = QPushButton("显示悬浮面板", param_card)
        self.btn_panel.setObjectName("GhostBtn")
        self.btn_panel.setMinimumHeight(26)
        self.btn_panel.setToolTip("显示 / 隐藏屏幕翻译的悬浮结果面板")
        self.btn_panel.clicked.connect(self.toggle_panel)
        # 面板开关放在状态行右侧：单独占一行时下面会空出一大块
        status_row.addStretch(1)
        status_row.addWidget(self.btn_panel, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_overlay_hide = QPushButton("隐藏覆盖层", param_card)
        self.btn_overlay_hide.setObjectName("GhostBtn")
        self.btn_overlay_hide.setMinimumHeight(26)
        self.btn_overlay_hide.setToolTip(
            "隐藏纯渲染覆盖层（覆盖层鼠标穿透，不能用右键/Esc 关闭）；"
            "隐藏后可再点「覆盖原文（沉浸式）」重新生成"
        )
        # 只在覆盖层可见时出现/可用：没有覆盖层时不占位，也不显示一个看起来能点的禁用按钮
        self.btn_overlay_hide.setEnabled(False)
        self.btn_overlay_hide.setVisible(False)
        self.btn_overlay_hide.clicked.connect(self.hide_overlay)
        status_row.addWidget(self.btn_overlay_hide, 0, Qt.AlignmentFlag.AlignVCenter)
        param_lay.addLayout(status_row)

        self.cb_screen_cover = QCheckBox("面板覆盖原文（整块不透明）", param_card)
        self.cb_screen_cover.setToolTip(
            "面板覆盖整个选区显示译文；覆盖时为纯渲染层（鼠标穿透，点击/滚动仍作用于原窗口）。"
            "用主窗口「隐藏悬浮面板」或取消勾选退出覆盖"
        )
        param_lay.addWidget(self.cb_screen_cover)
        self.cb_screen_orig = QCheckBox("面板显示识别原文", param_card)
        param_lay.addWidget(self.cb_screen_orig)
        self.cb_continuous = QCheckBox("持续覆盖（随屏幕刷新）", param_card)
        self.cb_continuous.setToolTip(
            "用覆盖层代替悬浮面板，按刷新间隔自动更新；覆盖层纯显示、鼠标穿透（点击/滚动仍作用于原窗口）"
        )
        param_lay.addWidget(self.cb_continuous)
        self.cb_screen_cover.toggled.connect(self._on_cover_toggled)
        self.cb_screen_orig.toggled.connect(self._on_show_original_toggled)
        self.cb_continuous.toggled.connect(self._on_continuous_toggled)
        # 和左边的卡片一样从顶部排下来：中间不留“死区”，按钮紧跟复选框

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_start_screen = QPushButton("开始", param_card)
        self.btn_start_screen.setObjectName("PrimaryBtn")
        self.btn_start_screen.setMinimumHeight(BTN_H)
        self.btn_start_screen.clicked.connect(self._on_start_screen)
        self.btn_stop_screen = QPushButton("停止", param_card)
        self.btn_stop_screen.setObjectName("DangerBtn")
        self.btn_stop_screen.setMinimumHeight(BTN_H)
        self.btn_stop_screen.setEnabled(False)
        self.btn_stop_screen.clicked.connect(self._on_stop_screen)

        actions.addWidget(self.btn_start_screen, 1)
        actions.addWidget(self.btn_stop_screen, 1)
        param_lay.addLayout(actions)
        # 左卡更高时右卡不能把多余高度摊到状态行与复选框之间（会出现两段大空白）
        param_lay.addStretch(1)
        top.addWidget(param_card, 3)
        lay.addLayout(top)

        # ---- 最近 OCR 结果 ----
        screen_tools = self._make_list_tools("screen")
        result_card, result_lay = _make_card(
            "最近 OCR 结果", "", "按行显示识别原文与译文", screen_tools
        )
        self.screen_table = self._make_table(
            ["原文", "译文"], result_card, "等待识别：框选区域并开始后这里显示 OCR 原文与译文"
        )
        self._set_col_stretch(
            self.screen_table,
            {0: QHeaderView.ResizeMode.Stretch, 1: QHeaderView.ResizeMode.Stretch},
        )
        result_lay.addWidget(self.screen_table, 1)
        lay.addWidget(result_card)
        lay.addStretch(1)
        self._fill_ocr_languages()
        return page

    # ---------------------------------------------------------- 模型页
    def _build_models_page(self) -> QWidget:
        from app.engine import model_download as md

        page, lay = self._page_shell(
            "模型",
            "本地模型的准备状态与下载进度；全部就绪后同传与屏幕翻译都能离线运行。",
        )

        # ---- 存储位置 ----
        store_card, store_lay = _make_card(
            "存储位置", "模型必须放在纯 ASCII 路径下，下载后自动解压到此处。"
        )
        self.model_dir_label = _path_label(str(app_config.MODELS_DIR), store_card)
        store_lay.addWidget(self.model_dir_label)

        tools_row = QHBoxLayout()
        tools_row.setSpacing(8)
        btn_open = QPushButton("打开目录", store_card)
        btn_open.setObjectName("GhostBtn")
        btn_open.clicked.connect(self._open_models_dir)
        tools_row.addWidget(btn_open)

        self.btn_models_dir = QPushButton("更改目录…", store_card)
        self.btn_models_dir.setObjectName("GhostBtn")
        self.btn_models_dir.setToolTip("把模型放到其它磁盘（必须是纯 ASCII 路径）")
        self.btn_models_dir.clicked.connect(self._change_models_dir)
        tools_row.addWidget(self.btn_models_dir)

        self.btn_models_recheck = QPushButton("重新检测", store_card)
        self.btn_models_recheck.setObjectName("GhostBtn")
        self.btn_models_recheck.clicked.connect(self._recheck_models)
        tools_row.addWidget(self.btn_models_recheck)

        self.btn_models_clean = QPushButton("清理未完成", store_card)
        self.btn_models_clean.setObjectName("GhostBtn")
        self.btn_models_clean.setToolTip("删除 .part 临时文件与损坏的压缩包")
        self.btn_models_clean.clicked.connect(self._clean_model_parts)
        tools_row.addWidget(self.btn_models_clean)
        tools_row.addStretch(1)

        self.btn_models_all = QPushButton("下载全部缺失", store_card)
        self.btn_models_all.setObjectName("PrimaryBtn")
        self.btn_models_all.setMinimumHeight(BTN_H)
        self.btn_models_all.clicked.connect(self._download_all_models)
        tools_row.addWidget(self.btn_models_all)

        # 全部就绪时用它顶替上面的主按钮：禁用的主按钮看着像按下去没弹起来
        self.lbl_models_all = QLabel("全部已就绪", store_card)
        self.lbl_models_all.setObjectName("ChipOk")
        self.lbl_models_all.setFixedHeight(22)
        self.lbl_models_all.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_models_all.setVisible(False)
        tools_row.addWidget(self.lbl_models_all, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_models_cancel = QPushButton("取消", store_card)
        self.btn_models_cancel.setObjectName("GhostBtn")
        self.btn_models_cancel.setMinimumHeight(BTN_H)
        self.btn_models_cancel.setVisible(False)
        self.btn_models_cancel.clicked.connect(self._cancel_model_download)
        tools_row.addWidget(self.btn_models_cancel)
        store_lay.addLayout(tools_row)

        speed_row = QHBoxLayout()
        speed_row.setSpacing(8)
        speed_label = QLabel("多线下载", store_card)
        speed_label.setObjectName("Muted")
        speed_row.addWidget(speed_label)
        self.cb_dl_threads = _ComboBox(store_card)
        for n in (1, 2, 4, 6, 8, 12):
            self.cb_dl_threads.addItem(f"{n} 线程", n)
        self.cb_dl_threads.setFixedWidth(110)
        self.cb_dl_threads.setToolTip(
            "同一个文件用几个连接并发下载；1 = 单线。受服务器是否支持 Range 与带宽限制"
        )
        idx = self.cb_dl_threads.findData(int(getattr(self.settings, "download_threads", 6)))
        self.cb_dl_threads.setCurrentIndex(max(0, idx))
        self.cb_dl_threads.currentIndexChanged.connect(self._on_download_threads_changed)
        speed_row.addWidget(self.cb_dl_threads)
        tip_speed = QLabel("连接越多越快，但会占用更多带宽", store_card)
        tip_speed.setObjectName("Hint")
        speed_row.addWidget(tip_speed)
        speed_row.addStretch(1)
        store_lay.addLayout(speed_row)

        self.model_page_hint = QLabel("", store_card)
        self.model_page_hint.setObjectName("Hint")
        self.model_page_hint.setWordWrap(True)
        self.model_page_hint.setVisible(False)  # 空提示不占高度
        store_lay.addWidget(self.model_page_hint)
        lay.addWidget(store_card)

        # ---- 模型列表 ----
        list_card, list_lay = _make_card("模型列表", "", "状态实时刷新")
        self._model_rows: dict[str, dict] = {}
        for spec in md.MODEL_SPECS:
            list_lay.addWidget(self._make_model_row(spec, list_card))
        lay.addWidget(list_card)

        tip = QLabel(
            "下载源：GitHub Releases / HuggingFace（失败自动切 hf-mirror）；"
            "支持断点续传与多线下载，可随时关闭窗口。",
            list_card,
        )
        tip.setObjectName("Hint")
        tip.setWordWrap(True)
        list_lay.addWidget(tip)
        lay.addStretch(1)

        # 下载器（延迟到第一次用）
        self._model_downloader = None
        self._model_total = 0
        self._model_done = 0
        return page

    def _make_model_row(self, spec, parent: QWidget) -> QFrame:
        from app.engine import model_download as md

        row = QFrame(parent)
        row.setObjectName("ModelRow")
        box = QHBoxLayout(row)
        box.setContentsMargins(0, 6, 0, 6)
        box.setSpacing(12)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        title = QLabel(spec.title, row)
        title.setStyleSheet("font-size: 13px; font-weight: 600;")
        detail = QLabel(spec.detail, row)
        detail.setObjectName("Hint")
        detail.setWordWrap(True)
        col.addWidget(title)
        col.addWidget(detail)
        box.addLayout(col, 1)

        size = QLabel(md.human_size(spec.size) if spec.size else "—", row)
        size.setObjectName("Hint")
        size.setFixedWidth(72)
        size.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        box.addWidget(size)

        bar = QProgressBar(row)
        bar.setObjectName("ModelBar")
        bar.setRange(0, 1000)
        bar.setValue(0)
        bar.setTextVisible(False)
        bar.setFixedSize(140, 8)
        bar.setVisible(False)
        box.addWidget(bar)

        btn = QPushButton("下载", row)
        btn.setObjectName("GhostBtn")
        btn.setFixedSize(72, BTN_H)
        btn.clicked.connect(lambda _=False, k=spec.key: self._download_models([k]))
        box.addWidget(btn)

        # 状态 pill 固定在最右：下载按钮/进度条出现或消失时它不会左右跳
        status = QLabel("检测中", row)
        status.setObjectName("Chip")
        status.setFixedWidth(92)
        status.setFixedHeight(22)
        status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(status)

        self._model_rows[spec.key] = {
            "status": status,
            "bar": bar,
            "btn": btn,
            "spec": spec,
            "note": "",
        }
        return row

    def _refresh_model_page(self) -> None:
        """按文件系统 + 运行时状态刷新模型页。"""
        from app.engine import model_cache
        from app.engine import model_download as md

        states = model_cache.states()
        downloading = bool(getattr(self, "_model_downloader", None) and self._model_downloader.running)
        for key, row in getattr(self, "_model_rows", {}).items():
            spec = row["spec"]
            status = row["status"]
            btn = row["btn"]
            ready = md.model_ready(key, app_config.MODELS_DIR)
            runtime = str((states.get(key) or {}).get("state") or "")
            if downloading and self._model_downloader.is_running(key):
                text, obj = "下载中", "Chip"
                btn.setEnabled(False)
                btn.setVisible(False)
            elif spec.bundled:
                text, obj = "随程序提供", "Chip"
                btn.setEnabled(False)
                btn.setVisible(False)
            elif ready:
                if runtime == "ready":
                    text, obj = "已加载", "ChipOk"
                elif runtime == "loading":
                    text, obj = "加载中", "Chip"
                elif runtime == "online":
                    text, obj = "在线", "ChipOk"
                else:
                    text, obj = "已下载", "ChipOk"
                btn.setEnabled(False)
                # 每行只留一个状态 pill：再放一个禁用按钮写着“已就绪”会被当成可点的
                btn.setVisible(False)
            else:
                text, obj = "未下载", "ChipWarn"
                btn.setEnabled(not downloading)
                btn.setVisible(True)
                btn.setText(self._tr_dynamic("下载"))
            status.setText(self._tr_dynamic(text))
            status.setObjectName(obj)
            status.style().unpolish(status)
            status.style().polish(status)
            row["note"] = ""

        missing = [
            s.key for s in md.MODEL_SPECS
            if not s.bundled and not md.model_ready(s.key, app_config.MODELS_DIR)
        ]
        if hasattr(self, "btn_models_all"):
            all_ready = not missing
            self.btn_models_all.setVisible(not all_ready)
            self.btn_models_all.setEnabled(bool(missing) and not downloading)
            self.btn_models_all.setText(self._tr_dynamic(f"下载全部缺失（{len(missing)}）"))
            self.lbl_models_all.setVisible(all_ready)

    def _set_model_hint(self, text: str) -> None:
        """模型页的提示行：空文本时整行隐藏，不在卡片底部留一块空白。"""
        self.model_page_hint.setText(self._tr_dynamic(text))
        self.model_page_hint.setVisible(bool(text))

    def _download_all_models(self) -> None:
        from app.engine import model_download as md

        missing = [
            s.key for s in md.MODEL_SPECS
            if not s.bundled and not md.model_ready(s.key, app_config.MODELS_DIR)
        ]
        if missing:
            self._download_models(missing)

    def _download_models(self, keys: list[str]) -> None:
        from app.ui.model_downloader import ModelDownloader

        if self._model_downloader is None:
            self._model_downloader = ModelDownloader(app_config.MODELS_DIR, self)
            self._model_downloader.started.connect(self._on_model_started)
            self._model_downloader.progress.connect(self._on_model_progress)
            self._model_downloader.finished.connect(self._on_model_finished)
            self._model_downloader.allFinished.connect(self._on_model_all_finished)
        if self._model_downloader.running:
            return
        keys = [k for k in keys if k in self._model_rows]
        if not keys:
            return
        if not self._model_downloader.start(keys, int(getattr(self.settings, "download_threads", 6))):
            return
        self.btn_models_cancel.setVisible(True)
        self.btn_models_all.setEnabled(False)
        if hasattr(self, "cb_dl_threads"):
            self.cb_dl_threads.setEnabled(False)
        self._set_model_hint("正在下载，可继续使用其它功能…")
        for row in self._model_rows.values():
            row["btn"].setEnabled(False)
        self.log(f"开始下载模型：{', '.join(keys)}")
        self._refresh_model_page()

    def _on_download_threads_changed(self, _index: int = 0) -> None:
        combo = getattr(self, "cb_dl_threads", None)
        if combo is None:
            return
        self.settings.download_threads = int(combo.currentData() or 6)
        try:
            self.settings.save()
        except Exception:  # noqa: BLE001
            pass
        self.log(f"多线下载：{self.settings.download_threads} 线程")

    def _cancel_model_download(self) -> None:
        if self._model_downloader is not None:
            self._model_downloader.cancel()
            self._set_model_hint("正在取消…")

    def _on_model_started(self, key: str) -> None:
        row = self._model_rows.get(key)
        if row is None:
            return
        row["bar"].setVisible(True)
        row["bar"].setValue(0)
        row["status"].setText(self._tr_dynamic("连接中"))
        row["status"].setObjectName("Chip")
        row["status"].style().unpolish(row["status"])
        row["status"].style().polish(row["status"])

    def _on_model_progress(self, key: str, done: int, total: int, note: str) -> None:
        from app.engine import model_download as md

        row = self._model_rows.get(key)
        if row is None:
            return
        pct = int(done * 100 / total) if total else 0
        row["bar"].setVisible(True)
        row["bar"].setValue(max(0, min(1000, pct * 10)))
        row["status"].setText(f"{pct}%")
        total_text = md.human_size(total) if total else "?"
        self._set_model_hint(
            f"下载中：{row['spec'].title} {pct}% · "
            f"{md.human_size(done)} / {total_text} {note}".strip()
        )

    def _on_model_finished(self, key: str, ok: bool, message: str) -> None:
        row = self._model_rows.get(key)
        if row is not None:
            row["bar"].setVisible(False)
            row["bar"].setValue(0)
        if ok:
            self.log(f"模型已就绪：{key}")
        else:
            self.log(f"模型下载失败：{key} · {message}")
            if message != "已取消":
                QMessageBox.warning(self, "模型下载失败", f"{key}：{message}")
        self._refresh_model_page()

    def _on_model_all_finished(self) -> None:
        if hasattr(self, "btn_models_cancel"):
            self.btn_models_cancel.setVisible(False)
        if hasattr(self, "cb_dl_threads"):
            self.cb_dl_threads.setEnabled(True)
        self._set_model_hint("下载结束，已重新检测模型状态。")
        self._refresh_model_states(force=True)
        self._refresh_model_page()

    def _clean_model_parts(self) -> None:
        from app.engine import model_download as md

        freed = md.clean_partials(app_config.MODELS_DIR)
        if freed:
            self._set_model_hint(f"已清理 {md.human_size(freed)} 临时文件")
        else:
            self._set_model_hint("没有需要清理的临时文件")
        self._refresh_model_page()

    # ---------------------------------------------------------- 设置页
    def _build_settings_page(self) -> QWidget:
        page, lay = self._page_shell(
            "设置",
            "字幕外观、全局热键与模型目录；保存后立即生效。",
            "PREFERENCES",
        )

        # ---- 外观 ----
        appear_card, appear_lay = _make_card(
            "外观", "主题即点即换；界面预设同时调整字幕与面板的字号、透明度。"
        )
        a_grid = QGridLayout()
        a_grid.setHorizontalSpacing(12)
        a_grid.setVerticalSpacing(6)
        a_grid.setColumnStretch(1, 1)
        a_grid.setColumnStretch(3, 1)
        a_grid.addWidget(_form_label("界面主题", appear_card), 0, 0)
        self.cb_theme = _ComboBox(appear_card)
        for key, label in theme.THEME_LABELS:
            self.cb_theme.addItem(label, key)
        self.cb_theme.currentIndexChanged.connect(self._on_theme_combo)
        a_grid.addWidget(self.cb_theme, 0, 1)
        a_grid.addWidget(_form_label("界面预设", appear_card), 0, 2)
        self.cb_ui_preset = _ComboBox(appear_card)
        for code, label in UI_PRESET_LABELS:
            self.cb_ui_preset.addItem(label, code)
        a_grid.addWidget(self.cb_ui_preset, 0, 3)
        self.cb_reduce_motion = QCheckBox("减少界面动画（字幕窗直接显隐，不做淡出）", appear_card)
        self.cb_reduce_motion.setToolTip("对动画敏感或远程桌面场景可开启；不影响功能")
        a_grid.addWidget(self.cb_reduce_motion, 1, 0, 1, 4)
        a_grid.addWidget(_form_label("界面语言", appear_card), 2, 0)
        self.cb_language = _ComboBox(appear_card)
        try:
            from app.i18n import LANGUAGES

            for code, label in LANGUAGES:
                self.cb_language.addItem(label, code)
        except Exception:  # noqa: BLE001
            self.cb_language.addItem("中文", "zh")
            self.cb_language.addItem("English", "en")
        self.cb_language.setToolTip(
            "切换后重启程序生效。English 覆盖主窗口 / 首次使用向导的静态界面；"
            "动态状态、日志与部分弹窗提示仍为中文（实验性）"
        )
        a_grid.addWidget(self.cb_language, 2, 1, 1, 3)
        appear_lay.addLayout(a_grid)
        lay.addWidget(appear_card)

        # ---- 字幕与屏幕 ----
        sub_card, sub_lay = _make_card(
            "字幕与屏幕", "字幕窗字号/位置/行数；改动可先预览再保存。"
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(6)
        for col in (1, 3):
            grid.setColumnStretch(col, 1)

        grid.addWidget(_form_label("字号", sub_card), 0, 0)
        self.sb_sub_font = _SpinBox(sub_card)
        self.sb_sub_font.setRange(16, 72)
        self.sb_sub_font.setSuffix(" px")
        grid.addWidget(self.sb_sub_font, 0, 1)

        grid.addWidget(_form_label("不透明度", sub_card), 0, 2)
        self.sb_sub_opacity = _DoubleSpinBox(sub_card)
        self.sb_sub_opacity.setRange(0.2, 1.0)
        self.sb_sub_opacity.setSingleStep(0.05)
        self.sb_sub_opacity.setDecimals(2)
        grid.addWidget(self.sb_sub_opacity, 0, 3)

        # 每行两组「标签 + 字段」：8 列排布在最小窗口宽度下会把右侧字段挤出可视区
        grid.addWidget(_form_label("位置", sub_card), 1, 0)
        self.cb_sub_pos = _ComboBox(sub_card)
        for code, label in POSITION_LABELS:
            self.cb_sub_pos.addItem(label, code)
        grid.addWidget(self.cb_sub_pos, 1, 1)

        grid.addWidget(_form_label("最大行数", sub_card), 1, 2)
        self.sb_sub_lines = _SpinBox(sub_card)
        self.sb_sub_lines.setRange(1, 8)
        grid.addWidget(self.sb_sub_lines, 1, 3)

        grid.addWidget(_form_label("空闲自动隐藏", sub_card), 2, 0)
        self.sb_sub_idle = _DoubleSpinBox(sub_card)
        self.sb_sub_idle.setRange(0.0, 120.0)
        self.sb_sub_idle.setSingleStep(1.0)
        self.sb_sub_idle.setDecimals(0)
        self.sb_sub_idle.setSuffix(" 秒")
        self.sb_sub_idle.setToolTip("空闲多少秒后隐藏字幕窗；0 表示不隐藏")
        grid.addWidget(self.sb_sub_idle, 2, 1)

        self.btn_sub_preview = QPushButton("预览字幕样式", sub_card)
        self.btn_sub_preview.setObjectName("GhostBtn")
        self.btn_sub_preview.setMinimumHeight(BTN_H)
        self.btn_sub_preview.clicked.connect(self._preview_subtitle)
        # 放在字段列（不是标签列）：放标签列时按钮会横跨两列之间的空隙
        grid.addWidget(self.btn_sub_preview, 2, 3, Qt.AlignmentFlag.AlignLeft)

        # 复选框从字段列起，与上面的输入控件共用栅格
        self.cb_sub_orig = QCheckBox("字幕显示原文", sub_card)
        grid.addWidget(self.cb_sub_orig, 3, 1, 1, 3)
        self.cb_sub_click = QCheckBox("字幕窗点击穿透（关闭后可拖动定位）", sub_card)
        grid.addWidget(self.cb_sub_click, 4, 1, 1, 3)
        sub_lay.addLayout(grid)
        lay.addWidget(sub_card)

        # ---- 识别、术语与记录 ----
        misc_card, misc_lay = _make_card(
            "识别、术语与记录", "静音暂停、整句标点、术语表与历史记录；保存后生效。"
        )
        m_grid = QGridLayout()
        m_grid.setHorizontalSpacing(12)
        m_grid.setVerticalSpacing(6)
        m_grid.setColumnStretch(1, 1)
        self.cb_live_punct = QCheckBox("整句字幕自动补标点（流式识别本身不输出标点）", misc_card)
        self.cb_live_punct.setToolTip("只对最终整句生效，片段字幕保持原样；已有标点不会重复加")
        m_grid.addWidget(self.cb_live_punct, 0, 0, 1, 4)
        self.cb_live_silence = QCheckBox("长时间静音自动暂停识别（有声音时自动恢复）", misc_card)
        self.cb_live_silence.setToolTip("静音约 6 秒后暂停识别以省 CPU；恢复时重建断句，不会把两句话粘在一起")
        m_grid.addWidget(self.cb_live_silence, 1, 0, 1, 4)

        m_grid.addWidget(_form_label("术语表文件", misc_card), 2, 0)
        self.le_glossary_path = QLineEdit(misc_card)
        self.le_glossary_path.setPlaceholderText("选择 TSV / CSV / JSON 术语表（原文<TAB>译文）…")
        m_grid.addWidget(self.le_glossary_path, 2, 1, 1, 2)
        self.btn_glossary_browse = QPushButton("浏览…", misc_card)
        self.btn_glossary_browse.setObjectName("GhostBtn")
        self.btn_glossary_browse.clicked.connect(self._browse_glossary)
        m_grid.addWidget(self.btn_glossary_browse, 2, 3)
        gl_row = QHBoxLayout()
        gl_row.setContentsMargins(0, 0, 0, 0)
        gl_row.setSpacing(10)
        self.cb_glossary_enabled = QCheckBox("启用术语表（翻译完成后按术语表替换）", misc_card)
        self.cb_glossary_enabled.setToolTip(
            "术语表是一列「原文<TAB>译文」或 CSV/JSON；译文输出后按最长优先替换，"
            "如 AI→人工智能、SimulTranslate→同传小译"
        )
        gl_row.addWidget(self.cb_glossary_enabled)
        gl_row.addStretch(1)
        self.glossary_status = QLabel("未配置", misc_card)
        self.glossary_status.setObjectName("Hint")
        gl_row.addWidget(self.glossary_status)
        m_grid.addLayout(gl_row, 3, 0, 1, 4)
        hist_row = QHBoxLayout()
        hist_row.setContentsMargins(0, 0, 0, 0)
        hist_row.setSpacing(10)
        self.cb_history_enabled = QCheckBox("会话结束后自动保存到历史记录", misc_card)
        hist_row.addWidget(self.cb_history_enabled)
        hist_row.addSpacing(12)
        hist_hint = QLabel("最多保留", misc_card)
        hist_hint.setObjectName("Muted")
        hist_row.addWidget(hist_hint)
        self.sb_history_keep = _SpinBox(misc_card)
        self.sb_history_keep.setRange(0, 200)
        self.sb_history_keep.setSuffix(" 份")
        self.sb_history_keep.setToolTip("0 = 不自动清理（历史会一直累积）")
        hist_row.addWidget(self.sb_history_keep)
        hist_row.addStretch(1)
        m_grid.addLayout(hist_row, 4, 0, 1, 4)
        misc_lay.addLayout(m_grid)
        lay.addWidget(misc_card)

        # ---- 热键 ----
        hk_card, hk_lay = _make_card(
            "热键", "格式如 Ctrl+Alt+S；支持 A-Z / 0-9 / F1-F12，需重新注册或重启生效。"
        )
        hk_grid = QGridLayout()
        hk_grid.setHorizontalSpacing(12)
        hk_grid.setVerticalSpacing(5)
        hk_grid.setColumnStretch(1, 1)
        self.hk_fields: dict[str, QLineEdit] = {}
        from app.ui.hotkeys import ACTION_LABELS, DEFAULT_MAPPING

        self._hk_defaults = dict(DEFAULT_MAPPING)
        self._hk_labels = dict(ACTION_LABELS)
        r = 0
        for action, spec in self._hk_defaults.items():
            hk_grid.addWidget(
                # 标签列与本页其它卡片同宽（88px），输入框的起点才在同一条竖线上
                _form_label(self._hk_labels.get(action, action), hk_card, 88), r, 0
            )
            le = QLineEdit(hk_card)
            le.setText(spec)
            le.setPlaceholderText("Ctrl+Alt+S")
            le.setFixedWidth(180)
            self.hk_fields[action] = le
            hk_grid.addWidget(le, r, 1, Qt.AlignmentFlag.AlignLeft)
            # 右列补一句说明，避免键位框右侧整片留白
            note = QLabel("点击输入框后直接按下组合键" if r == 0 else "", hk_card)
            note.setObjectName("Hint")
            hk_grid.addWidget(note, r, 2, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            r += 1
        hk_lay.addLayout(hk_grid)
        hk_buttons = QHBoxLayout()
        self.hk_status = QLabel("", hk_card)
        self.hk_status.setObjectName("Hint")
        self.hk_status.setWordWrap(True)
        hk_buttons.addWidget(self.hk_status, 1)
        btn_default = QPushButton("恢复默认", hk_card)
        btn_default.setObjectName("GhostBtn")
        btn_default.clicked.connect(self._reset_hotkeys)
        hk_buttons.addWidget(btn_default)
        self.btn_rebind = QPushButton("重新注册热键", hk_card)
        self.btn_rebind.setObjectName("GhostBtn")
        self.btn_rebind.clicked.connect(self._reload_hotkeys)
        hk_buttons.addWidget(self.btn_rebind)
        hk_lay.addLayout(hk_buttons)
        lay.addWidget(hk_card)

        # ---- 模型与存储 ----
        model_card, model_lay = _make_card(
            "模型与存储", "模型必须放在纯 ASCII 路径下。"
        )
        self.model_path_label = _path_label(str(app_config.MODELS_DIR), model_card)
        model_lay.addWidget(self.model_path_label)

        self._model_labels: dict[str, QLabel] = {}
        model_row = QHBoxLayout()
        model_row.setSpacing(8)
        for key, name in MODEL_LABELS:
            lb = QLabel(f"{name} ?", model_card)
            lb.setObjectName("Chip")
            self._model_labels[key] = lb
            model_row.addWidget(lb, 0, Qt.AlignmentFlag.AlignVCenter)
        model_row.addStretch(1)
        model_lay.addLayout(model_row)

        model_btn_row = QHBoxLayout()
        self.btn_model_refresh = QPushButton("重新检测", model_card)
        self.btn_model_refresh.setObjectName("GhostBtn")
        self.btn_model_refresh.clicked.connect(self._recheck_models)
        model_btn_row.addWidget(self.btn_model_refresh)
        self.btn_model_preload = QPushButton("后台预热", model_card)
        self.btn_model_preload.setObjectName("GhostBtn")
        self.btn_model_preload.clicked.connect(self._preload_models)
        model_btn_row.addWidget(self.btn_model_preload)
        model_btn_row.addStretch(1)
        model_lay.addLayout(model_btn_row)

        try:
            from app.engine import gpu

            gpu_text = gpu.summary()
        except Exception:  # noqa: BLE001
            gpu_text = ""
        self.gpu_label = QLabel(gpu_text or "GPU：未检测", model_card)
        self.gpu_label.setObjectName("Hint")
        self.gpu_label.setWordWrap(True)
        model_lay.addWidget(self.gpu_label)

        btn_row = QHBoxLayout()
        self.btn_open_models = QPushButton("打开模型目录", model_card)
        self.btn_open_models.setObjectName("GhostBtn")
        self.btn_open_models.clicked.connect(self._open_models_dir)
        btn_row.addWidget(self.btn_open_models)
        self.cb_close_tray = QCheckBox("关闭窗口时最小化到托盘", model_card)
        self.cb_close_tray.setVisible(False)
        self.cb_close_tray.setToolTip("仅在系统托盘可用时显示")
        btn_row.addWidget(self.cb_close_tray)
        btn_row.addStretch(1)
        model_lay.addLayout(btn_row)
        lay.addWidget(model_card)

        # ---- 关于与更新 ----
        upd_card, upd_lay = _make_card(
            "关于与更新", "从 GitHub Releases 检查新版本；自动替换仅支持 EXE 版。"
        )
        upd_row = QHBoxLayout()
        self.lbl_current_version = QLabel(self._tr_dynamic(f"当前版本 v{VERSION}"), upd_card)
        self.lbl_current_version.setObjectName("Muted")
        upd_row.addWidget(self.lbl_current_version)
        upd_row.addStretch(1)
        self.btn_check_update = QPushButton("检查更新", upd_card)
        self.btn_check_update.setObjectName("GhostBtn")
        self.btn_check_update.clicked.connect(self._check_update)
        upd_row.addWidget(self.btn_check_update)
        self.btn_release_page = QPushButton("打开发布页", upd_card)
        self.btn_release_page.setObjectName("LinkBtn")
        self.btn_release_page.clicked.connect(
            lambda: QDesktopServices.openUrl(
                QUrl("https://github.com/Linxi2134/simultranslate/releases")
            )
        )
        upd_row.addWidget(self.btn_release_page)
        upd_lay.addLayout(upd_row)

        chan_row = QHBoxLayout()
        chan_row.setSpacing(8)
        chan_lbl = QLabel("更新通道", upd_card)
        chan_lbl.setObjectName("Muted")
        chan_row.addWidget(chan_lbl)
        self.cb_update_channel = _ComboBox(upd_card)
        self.cb_update_channel.addItem("稳定版（推荐）", "stable")
        self.cb_update_channel.addItem("测试版（含预发布）", "beta")
        self.cb_update_channel.setToolTip(
            "稳定版只提示正式版本；测试版会同时收到 GitHub 上的预发布版本，可能不稳定"
        )
        self.cb_update_channel.setFixedWidth(190)
        chan_row.addWidget(self.cb_update_channel)
        chan_row.addStretch(1)
        btn_changelog = QPushButton("查看更新日志", upd_card)
        btn_changelog.setObjectName("LinkBtn")
        btn_changelog.setToolTip("查看随程序附带的 CHANGELOG.md")
        btn_changelog.clicked.connect(self._show_changelog)
        chan_row.addWidget(btn_changelog)
        upd_lay.addLayout(chan_row)

        upd_sub = QHBoxLayout()
        self.cb_auto_update = QCheckBox("启动时自动检查更新", upd_card)
        self.cb_auto_update.setToolTip("仅检查版本，不会自动下载；发现新版本后询问")
        upd_sub.addWidget(self.cb_auto_update)
        self.cb_auto_install = QCheckBox("发现新版本后自动下载并安装", upd_card)
        self.cb_auto_install.setToolTip(
            "勾选后不再弹窗确认：下载完成后退出、替换文件并自动重启（仅 EXE）"
        )
        self.cb_auto_install.toggled.connect(self._on_auto_install_toggled)
        upd_sub.addWidget(self.cb_auto_install)
        self.update_status = QLabel("", upd_card)
        self.update_status.setObjectName("Hint")
        self.update_status.setWordWrap(True)
        upd_sub.addWidget(self.update_status, 1)
        upd_lay.addLayout(upd_sub)
        extra_row = QHBoxLayout()
        self.btn_license = QPushButton("许可与第三方声明", upd_card)
        self.btn_license.setObjectName("GhostBtn")
        self.btn_license.clicked.connect(self._show_licenses)
        extra_row.addWidget(self.btn_license)
        self.btn_diagnostics = QPushButton("导出诊断信息", upd_card)
        self.btn_diagnostics.setObjectName("GhostBtn")
        self.btn_diagnostics.setToolTip("日志尾部、模型状态、显卡与版本信息；不含录音和字幕内容")
        self.btn_diagnostics.clicked.connect(self._export_diagnostics)
        extra_row.addWidget(self.btn_diagnostics)
        self.btn_wizard = QPushButton("首次使用向导", upd_card)
        self.btn_wizard.setObjectName("GhostBtn")
        self.btn_wizard.setToolTip("重新查看音源选择、模型检查与热键速览的 3 步引导")
        self.btn_wizard.clicked.connect(self._reopen_first_run)
        extra_row.addWidget(self.btn_wizard)
        extra_row.addStretch(1)
        upd_lay.addLayout(extra_row)
        lay.addWidget(upd_card)

        # 保存行做成整条底栏（顶边线 + 底色、通栏），不再悬在最后一张卡片下面
        foot_bar = QFrame(page)
        foot_bar.setObjectName("SettingsFoot")
        foot = QHBoxLayout(foot_bar)
        foot.setContentsMargins(16, 10, 16, 12)
        foot.setSpacing(12)
        self.settings_hint = QLabel("", foot_bar)
        self.settings_hint.setObjectName("Hint")
        foot.addWidget(self.settings_hint, 1)
        self.btn_save = QPushButton("保存配置", foot_bar)
        self.btn_save.setObjectName("PrimaryBtn")
        self.btn_save.setMinimumHeight(BTN_H)
        self.btn_save.clicked.connect(self._save_settings)
        foot.addWidget(self.btn_save)
        lay.addStretch(1)
        lay.addWidget(foot_bar)
        lay.setContentsMargins(28, 20, 28, 0)
        return page

    # ------------------------------------------------------------ 表格
    def _make_table(
        self, headers: list[str], parent: QWidget, placeholder: str = ""
    ) -> QTableWidget:
        table = _Table(0, len(headers), placeholder, parent)
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(32)
        # 行高跟着内容走：固定 32px 的行会把换行后的长句裁掉下半截
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.setShowGrid(False)
        table.setWordWrap(True)
        table.setTextElideMode(Qt.TextElideMode.ElideNone)
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.horizontalHeader().setHighlightSections(False)
        table.horizontalHeader().setFixedHeight(32)
        # 表头与单元格共用左对齐：默认表头居中、单元格左对齐，标题会悬在句子中间
        table.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        table.setMinimumHeight(96)
        return table

    @staticmethod
    def _set_col_stretch(table: QTableWidget, modes: dict[int, QHeaderView.ResizeMode]) -> None:
        header = table.horizontalHeader()
        for col in range(table.columnCount()):
            header.setSectionResizeMode(
                col, modes.get(col, QHeaderView.ResizeMode.ResizeToContents)
            )

    # ==================================================================
    # 记录 / 导出 / 历史
    # ==================================================================
    def _entries_for(self, mode: str) -> list:
        return self._live_entries if mode == "live" else self._screen_entries

    def _make_list_tools(self, mode: str) -> QWidget:
        """字幕表 / OCR 表标题行右侧的小按钮组：导出、复制、历史。"""
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        tiny = "font-size: 12px; padding: 1px 10px;"
        btn_export = QPushButton("导出 ▾", box)
        btn_export.setObjectName("GhostBtn")
        btn_export.setFixedHeight(26)
        btn_export.setStyleSheet(tiny)
        btn_export.setToolTip("把当前记录导出为 SRT / TXT / Markdown / JSON")
        btn_export.clicked.connect(lambda _=False, b=btn_export, m=mode: self._show_export_menu(b, m))
        lay.addWidget(btn_export)
        btn_copy = QPushButton("复制", box)
        btn_copy.setObjectName("GhostBtn")
        btn_copy.setFixedHeight(26)
        btn_copy.setStyleSheet(tiny)
        btn_copy.setToolTip("复制全部原文+译文到剪贴板")
        btn_copy.clicked.connect(lambda _=False, m=mode: self._copy_entries(m))
        lay.addWidget(btn_copy)
        btn_hist = QPushButton("历史…", box)
        btn_hist.setObjectName("GhostBtn")
        btn_hist.setFixedHeight(26)
        btn_hist.setStyleSheet(tiny)
        btn_hist.setToolTip("查看以前保存的同传 / 屏幕翻译记录")
        btn_hist.clicked.connect(self._show_history)
        lay.addWidget(btn_hist)
        return box

    def _show_export_menu(self, button: QPushButton, mode: str) -> None:
        menu = QMenu(self)
        menu.addAction("导出 SRT 字幕…", lambda: self._export_entries(mode, "srt"))
        menu.addAction("导出纯文本…", lambda: self._export_entries(mode, "txt"))
        menu.addAction("导出 Markdown…", lambda: self._export_entries(mode, "md"))
        menu.addAction("导出 JSON…", lambda: self._export_entries(mode, "json"))
        menu.addSeparator()
        menu.addAction("复制全部", lambda: self._copy_entries(mode))
        menu.exec(button.mapToGlobal(QPoint(0, button.height() + 2)))

    def _export_entries(self, mode: str, fmt: str) -> None:
        entries = list(self._entries_for(mode))
        if not entries:
            QMessageBox.information(self, "导出记录", "还没有可导出的内容。")
            return
        stem = "同传记录" if mode == "live" else "屏幕翻译记录"
        filters = {
            "srt": "SRT 字幕 (*.srt)",
            "txt": "纯文本 (*.txt)",
            "md": "Markdown (*.md)",
            "json": "JSON (*.json)",
        }
        base = Path.home() / "Documents"
        if not base.is_dir():
            base = Path.home()
        default = str(base / f"{stem}_{time.strftime('%Y%m%d-%H%M%S')}.{fmt}")
        path, _ = QFileDialog.getSaveFileName(self, "导出记录", default, filters.get(fmt, filters["txt"]))
        if not path:
            return
        try:
            from app.exporters import export_transcript

            out = export_transcript(path, entries, fmt, kind=mode)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        self.log(f"已导出 {len(entries)} 条记录：{out}")
        QToolTip.showText(QCursor.pos(), f"已导出 {len(entries)} 条记录")

    def _copy_entries(self, mode: str) -> None:
        entries = list(self._entries_for(mode))
        if not entries:
            QToolTip.showText(QCursor.pos(), "还没有可复制的记录")
            return
        try:
            from app.exporters import to_txt

            text = to_txt(entries, bilingual=True, kind=mode)
            QApplication.clipboard().setText(text)
        except Exception as exc:  # noqa: BLE001
            QToolTip.showText(QCursor.pos(), f"复制失败：{exc}")
            return
        self.log(f"已复制 {len(entries)} 条记录到剪贴板")
        QToolTip.showText(QCursor.pos(), f"已复制 {len(entries)} 条记录")

    def _session_history_store(self):
        if self._session_store is None:
            from app.session_store import SessionStore

            self._session_store = SessionStore()
        return self._session_store

    def _show_history(self) -> None:
        try:
            store = self._session_history_store()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "历史记录", f"无法读取历史目录：{exc}")
            return
        dlg = _HistoryDialog(self, store)
        dlg.exec()

    def _begin_session(self, mode: str) -> None:
        """开始一次录制：新的 Session 复用当前的 entries 列表。"""
        try:
            store = self._session_history_store()
            sess = store.new_session(mode)
        except Exception as exc:  # noqa: BLE001 - 历史不可用不影响正常翻译
            self.log(f"创建会话记录失败：{exc}")
            return
        entries = self._entries_for(mode)
        entries.clear()
        sess.entries = entries
        self._sessions[mode] = sess
        if mode == "screen":
            self._screen_sig = None
        self.log(f"开始记录会话 {sess.id}")

    def _finish_session(self, mode: str) -> None:
        sess = self._sessions.get(mode)
        if sess is None:
            return
        self._sessions[mode] = None
        try:
            sess.ended_at = time.time()
        except Exception:  # noqa: BLE001
            pass
        if not (getattr(sess, "entries", None) or []):
            return
        if not bool(getattr(self.settings, "history_enabled", True)):
            return
        try:
            store = self._session_history_store()
            path = store.save(sess)
            keep = int(getattr(self.settings, "history_keep", 20) or 0)
            if keep > 0:
                store.prune(keep)
            self.log(f"会话已保存：{path.name}（{getattr(sess, 'summary', '')}）")
        except Exception as exc:  # noqa: BLE001
            self.log(f"保存会话记录失败：{exc}")

    # ==================================================================
    # 控制器绑定
    # ==================================================================
    def bind_controllers(self) -> None:
        """连接控制器信号；控制器缺失时只记日志，不崩溃。"""
        live = self.live
        if live is not None:
            for name, slot in (
                ("partial", self._on_live_partial),
                ("committed", self._on_live_committed),
                ("translated", self._on_live_translated),
                ("refined", self._on_live_refined),
                ("status", self._on_live_status),
                ("error", self._on_live_error),
                ("runningChanged", self._on_live_running),
                ("level", self._on_live_level),
            ):
                sig = getattr(live, name, None)
                if sig is None:
                    continue
                try:
                    sig.connect(slot)
                except Exception as exc:  # noqa: BLE001 - 签名不一致时只提示
                    self.log(f"连接 live.{name} 失败：{exc}")
        else:
            self.live_status.setText("控制器未就绪（独立预览模式）")

        scr = self.screen
        if scr is not None:
            for name, slot in (
                ("lines", self._on_screen_lines),
                ("status", self._on_screen_status),
                ("error", self._on_screen_error),
                ("runningChanged", self._on_screen_running),
                ("grabRequested", self._on_grab_requested),
                ("regionChanged", self._on_screen_region),
            ):
                sig = getattr(scr, name, None)
                if sig is None:
                    continue
                try:
                    sig.connect(slot)
                except Exception as exc:  # noqa: BLE001
                    self.log(f"连接 screen.{name} 失败：{exc}")
            if hasattr(scr, "ui_grab"):
                scr.ui_grab = True
        else:
            self.screen_status.setText("控制器未就绪（独立预览模式）")

    def bind_hotkeys(self, hotkeys) -> None:
        """可选：把 Hotkeys 接到窗口动作上。"""
        self.hotkeys = hotkeys
        mapping = {
            "toggle_live": self.toggle_live,
            "select_region": self._on_select_region,
            "screen_once": self.screen_once,
            "toggle_subtitle": self.toggle_subtitle,
            "toggle_panel": self.toggle_panel,
            "quit": self.close,
        }
        for name, slot in mapping.items():
            sig = getattr(hotkeys, name, None)
            if sig is None:
                continue
            try:
                sig.connect(slot)
            except Exception as exc:  # noqa: BLE001
                self.log(f"连接热键 {name} 失败：{exc}")
        sig_log = getattr(hotkeys, "log", None)
        if sig_log is not None:
            try:
                sig_log.connect(self.log)
            except Exception:  # noqa: BLE001
                pass
        try:
            hotkeys.reload(self.hotkey_mapping())
        except Exception as exc:  # noqa: BLE001
            self.log(f"热键注册失败：{exc}")
        self._update_hotkey_status()

    # ==================================================================
    # 公共 API
    # ==================================================================
    # ==================================================================
    # 更新
    # ==================================================================
    def _build_update_banner(self, parent: QWidget) -> QFrame:
        """内容区顶部的更新提示条：即使错过弹窗也能看到。"""
        bar = QFrame(parent)
        bar.setObjectName("UpdateBanner")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(28, 8, 20, 8)
        lay.setSpacing(10)
        self._update_banner_text = QLabel("", bar)
        self._update_banner_text.setObjectName("UpdateBannerText")
        self._update_banner_text.setWordWrap(True)
        lay.addWidget(self._update_banner_text, 1)

        btn_now = QPushButton("立即更新", bar)
        btn_now.setObjectName("PrimaryBtn")
        btn_now.setFixedHeight(BTN_H)
        btn_now.clicked.connect(self._update_banner_action)
        lay.addWidget(btn_now)

        btn_later = QPushButton("稍后", bar)
        btn_later.setObjectName("GhostBtn")
        btn_later.setFixedHeight(BTN_H)
        btn_later.setToolTip("先收起提示，下次检查到新版本还会再提醒")
        btn_later.clicked.connect(bar.hide)
        lay.addWidget(btn_later)

        btn_skip = QPushButton("忽略此版本", bar)
        # 永久忽略是低频操作：用文字按钮与“稍后”在视觉上区分开
        btn_skip.setObjectName("LinkBtn")
        btn_skip.setFixedHeight(BTN_H)
        btn_skip.setToolTip("不再提示这个版本（之后的新版本仍会提醒）")
        btn_skip.clicked.connect(self._ignore_update)
        lay.addWidget(btn_skip)

        bar.setVisible(False)
        return bar

    def _build_warn_banner(self, parent: QWidget) -> QFrame:
        """内容区顶部的提醒条（目前用于热键冲突）。"""
        bar = QFrame(parent)
        bar.setObjectName("WarnBanner")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(28, 8, 20, 8)
        lay.setSpacing(10)
        self._warn_banner_text = QLabel("", bar)
        self._warn_banner_text.setObjectName("WarnBannerText")
        self._warn_banner_text.setWordWrap(True)
        lay.addWidget(self._warn_banner_text, 1)
        btn_set = QPushButton("去设置改键", bar)
        btn_set.setObjectName("GhostBtn")
        btn_set.setFixedHeight(BTN_H)
        btn_set.clicked.connect(self._goto_hotkey_settings)
        lay.addWidget(btn_set)
        btn_ok = QPushButton("知道了", bar)
        btn_ok.setObjectName("LinkBtn")
        btn_ok.setFixedHeight(BTN_H)
        btn_ok.setToolTip("本次不再提醒；下次启动若仍有冲突会再次提示")
        btn_ok.clicked.connect(self._dismiss_hotkey_banner)
        lay.addWidget(btn_ok)
        bar.setVisible(False)
        return bar

    def _failed_hotkey_actions(self) -> list[tuple[str, str]]:
        """返回 [(action, 中文名)]：当前没注册上的全局热键。"""
        hk = self.hotkeys
        if hk is None:
            return []
        try:
            desc = hk.describe()
        except Exception:  # noqa: BLE001 - 控制器/热键实现不一致时不影响界面
            return []
        out: list[tuple[str, str]] = []
        for item in desc:
            try:
                action, label, _spec, ok = item[0], item[1], item[2], item[3]
            except (TypeError, IndexError):
                continue
            if not ok:
                out.append((str(action), str(label)))
        return out

    def _update_hotkey_banner(self) -> None:
        bar = getattr(self, "warn_banner", None)
        if bar is None:
            return
        failed = self._failed_hotkey_actions()
        dismissed = bool(getattr(self.settings, "hotkey_banner_dismissed", False))
        if failed and not dismissed:
            names = "、".join(label for _action, label in failed)
            self._warn_banner_text.setText(
                self._tr_dynamic(
                    f"有 {len(failed)} 个全局热键没有注册成功（可能被其它程序占用）：{names}。"
                    "可到「设置 → 热键」换一组组合键后重新注册。"
                )
            )
            bar.setVisible(True)
        else:
            bar.setVisible(False)

    def _dismiss_hotkey_banner(self) -> None:
        self.settings.hotkey_banner_dismissed = True
        try:
            self.settings.save()
        except Exception as exc:  # noqa: BLE001
            self.log(f"保存热键提醒设置失败：{exc}")
        self._update_hotkey_banner()

    def _goto_hotkey_settings(self) -> None:
        self._switch_page(3)
        action = ""
        failed = self._failed_hotkey_actions()
        if failed:
            action = failed[0][0]
        field = getattr(self, "hk_fields", {}).get(action)
        try:
            area = self.stack.widget(3)
            target = field if field is not None else getattr(self, "hk_status", None)
            if area is not None and target is not None and hasattr(area, "ensureWidgetVisible"):
                area.ensureWidgetVisible(target, 24, 24)
            if field is not None:
                field.setFocus()
        except Exception:  # noqa: BLE001
            pass

    def on_hotkeys_ready(self, hotkeys=None) -> None:
        """主程序用真实窗口句柄注册完全局热键后调用：刷新状态与顶部提醒。"""
        if hotkeys is not None:
            self.hotkeys = hotkeys
            sig_log = getattr(hotkeys, "log", None)
            if sig_log is not None:
                try:
                    sig_log.connect(self.log)
                except Exception:  # noqa: BLE001
                    pass
        self._update_hotkey_status()

    def _update_banner_action(self) -> None:
        info = getattr(self, "_pending_update", None)
        if info is None:
            return
        self.update_banner.setVisible(False)
        self._start_update_install(info)

    def _ignore_update(self) -> None:
        info = getattr(self, "_pending_update", None)
        self.update_banner.setVisible(False)
        if info is not None:
            self.settings.skipped_version = str(info.version)
            try:
                self.settings.save()
            except Exception:  # noqa: BLE001
                pass
            self.log(f"已忽略版本 v{info.version}")
            if hasattr(self, "update_status"):
                self.update_status.setText(
                    self._tr_dynamic(f"已忽略 v{info.version}，下次可在设置页手动检查")
                )

    def _init_updater(self) -> None:
        from app.ui.update_manager import UpdateManager

        self._update_progress: QProgressDialog | None = None
        self._update_auto = False
        self._pending_update = None
        self.updater = UpdateManager(self)
        self.updater.status.connect(self._on_update_status)
        self.updater.updateAvailable.connect(self._on_update_available)
        self.updater.upToDate.connect(self._on_up_to_date)
        self.updater.failed.connect(self._on_update_failed)
        self.updater.progress.connect(self._on_update_progress)
        self.updater.installing.connect(self._on_update_ready)
        QTimer.singleShot(2600, self._auto_check_update)

        # 运行期间每 4 小时再查一次，长时间挂着也能收到提示
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(4 * 3600 * 1000)
        self._update_timer.timeout.connect(self._auto_check_update)
        self._update_timer.start()

    def _on_auto_install_toggled(self, checked: bool) -> None:
        """开启自动安装时顺带开启启动检查，否则它永远不会触发。"""
        if checked and not self.cb_auto_update.isChecked():
            self.cb_auto_update.setChecked(True)

    def _auto_check_update(self) -> None:
        if not is_frozen() or not getattr(self.settings, "auto_update", True):
            return
        updater = getattr(self, "updater", None)
        if updater is not None and hasattr(self, "update_status"):
            updater.check(manual=False, channel=str(getattr(self.settings, "update_channel", "stable") or "stable"))

    def _check_update(self) -> None:
        updater = getattr(self, "updater", None)
        if updater is None:
            return
        if updater.busy:
            return
        self.btn_check_update.setEnabled(False)
        self.update_status.setText(self._tr_dynamic("正在检查更新…"))
        updater.check(manual=True, channel=str(getattr(self.settings, "update_channel", "stable") or "stable"))
        QTimer.singleShot(1500, lambda: self.btn_check_update.setEnabled(True))

    def _on_update_status(self, message: str) -> None:
        if hasattr(self, "update_status"):
            self.update_status.setText(self._tr_dynamic(message))
        self.btn_check_update.setEnabled(True)
        self.log(f"更新：{message}")

    def _on_up_to_date(self) -> None:
        self.btn_check_update.setEnabled(True)
        if getattr(getattr(self, "updater", None), "manual", False):
            QMessageBox.information(
                self,
                self._tr_dynamic("检查更新"),
                self._tr_dynamic(f"当前已是最新版本 v{VERSION}。"),
            )

    def _on_update_failed(self, message: str) -> None:
        self.btn_check_update.setEnabled(True)
        self._close_update_progress()
        self.log(f"更新：{message}")
        if getattr(getattr(self, "updater", None), "manual", False):
            QMessageBox.warning(self, self._tr_dynamic("更新"), self._tr_dynamic(message))

    def _show_update_banner(self, info) -> None:
        """顶部提示条：不阻塞，错过弹窗也能看到。"""
        if not hasattr(self, "update_banner"):
            return
        self._pending_update = info
        self._update_banner_text.setText(
            self._tr_dynamic(f"发现新版本 v{info.version}（当前 v{VERSION}）")
        )
        self.update_banner.setVisible(True)

    def _on_update_available(self, info) -> None:
        self.btn_check_update.setEnabled(True)
        manual = bool(getattr(getattr(self, "updater", None), "manual", False))
        if not manual and str(getattr(self.settings, "skipped_version", "")) == str(info.version):
            self.log(f"发现 v{info.version}，但已在本地忽略")
            return
        self._show_update_banner(info)
        if not is_frozen():
            QMessageBox.information(
                self,
                self._tr_dynamic("发现新版本"),
                self._tr_dynamic(
                    f"发现新版本 v{info.version}（当前 v{VERSION}）。\n\n"
                    "源码运行模式不支持自动替换，请到发布页下载新版 EXE。"
                ),
            )
            QDesktopServices.openUrl(
                QUrl("https://github.com/Linxi2134/simultranslate/releases")
            )
            return
        if self.cb_auto_install.isChecked():
            self.update_status.setText(
                self._tr_dynamic(f"发现新版本 v{info.version}，正在自动下载安装…")
            )
            self._start_update_install(info, auto=True)
            return
        box = QMessageBox(self)
        box.setWindowTitle(self._tr_dynamic("发现新版本"))
        box.setText(self._tr_dynamic(f"发现新版本 v{info.version}（当前 v{VERSION}）"))
        notes = (info.notes or "").strip()
        if notes:
            box.setInformativeText(notes[:1600] + ("…" if len(notes) > 1600 else ""))
        box.setDetailedText(notes)
        yes = box.addButton(self._tr_dynamic("下载并安装"), QMessageBox.ButtonRole.AcceptRole)
        later = box.addButton(self._tr_dynamic("稍后"), QMessageBox.ButtonRole.RejectRole)
        skip = box.addButton(self._tr_dynamic("忽略此版本"), QMessageBox.ButtonRole.DestructiveRole)
        # 全屏/多窗口下也能看到
        box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        box.show()
        box.raise_()
        box.activateWindow()
        box.exec()
        if box.clickedButton() is yes:
            self.update_banner.setVisible(False)
            self._start_update_install(info)
        elif box.clickedButton() is skip:
            self._ignore_update()
        elif box.clickedButton() is later:
            pass

    def _start_update_install(self, info, auto: bool = False) -> None:
        if getattr(getattr(self, "updater", None), "busy", False):
            return
        self._update_auto = bool(auto)
        dlg = QProgressDialog(self._tr_dynamic("正在下载更新…"), "", 0, 100, self)
        dlg.setWindowTitle(self._tr_dynamic("自动更新"))
        dlg.setCancelButton(None)
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        dlg.setValue(0)
        self._update_progress = dlg
        self.btn_check_update.setEnabled(False)
        try:
            # 记下这次更新的版本与说明：重启后显示「更新内容」。
            from app.whats_new import record_pending_release

            record_pending_release(
                str(getattr(info, "version", "") or ""),
                str(getattr(info, "notes", "") or ""),
                published_at=str(getattr(info, "published_at", "") or ""),
            )
        except Exception:  # noqa: BLE001 - 记录失败不影响更新
            pass
        self.updater.install(info)

    def _on_update_progress(self, value: int) -> None:
        dlg = self._update_progress
        if dlg is not None:
            dlg.setValue(max(0, min(100, int(value))))
            dlg.setLabelText(self._tr_dynamic(f"正在下载更新… {int(value)}%"))

    def _on_update_ready(self, batch: str) -> None:
        self._close_update_progress()
        self.log(f"更新包已下载，替换脚本：{batch}")
        try:
            self._save_settings()
        except Exception:  # noqa: BLE001
            pass
        if not getattr(self, "_update_auto", False):
            QMessageBox.information(
                self,
                self._tr_dynamic("更新已就绪"),
                self._tr_dynamic(
                    "新版本已下载。程序现在退出，随后会自动替换文件并重新启动。\n"
                    "（模型与配置保存在 %LOCALAPPDATA% / %APPDATA%，不会丢失）"
                ),
            )
        QApplication.instance().quit()

    def _close_update_progress(self) -> None:
        dlg = self._update_progress
        self._update_progress = None
        if dlg is not None:
            dlg.close()
            dlg.deleteLater()

    def log(self, msg: str) -> None:
        text = f"[{time.strftime('%H:%M:%S')}] {msg}"
        log.info(msg)
        try:
            self.log_view.appendPlainText(text)
            bar = self.log_view.verticalScrollBar()
            bar.setValue(bar.maximum())
        except Exception:  # noqa: BLE001 - 窗口销毁后忽略
            pass

    def set_model_status(self, status: dict[str, bool] | None) -> None:
        """兼容旧接口：bool 字典 -> 已下载/缺失；随后由 model_cache 的实时状态覆盖。"""
        states = {}
        for key, ok in dict(status or {}).items():
            states[key] = {
                "state": "available" if ok else "missing",
                "detail": "已下载，未加载" if ok else "未找到模型文件",
            }
        self._render_model_states(states)

    def _refresh_model_chips(self, *_args) -> None:
        """切换翻译引擎后刷新模型状态（在线引擎不需要本地 NLLB）。"""
        from app.engine import model_cache

        combo = getattr(self, "cb_live_mt", None)
        online = combo is not None and str(combo.currentData() or "").startswith("bili")
        model_cache.set_online("mt", bool(online), "B站 Index-Translate")
        self._refresh_model_states(force=True)

    def _refresh_model_states(self, force: bool = False) -> None:
        from app.engine import model_cache

        if force:
            states = model_cache.refresh_states()
        else:
            states = model_cache.states()
            if not states:
                states = model_cache.refresh_states()
        combo = getattr(self, "cb_live_mt", None)
        if combo is not None and str(combo.currentData() or "").startswith("bili"):
            states = dict(states)
            states["mt"] = {"state": "online", "detail": "B站 Index-Translate"}
        if not force and states == getattr(self, "_model_states", {}):
            return
        self._model_states = states
        self._render_model_states(states)

    def _render_model_states(self, states: dict[str, dict]) -> None:
        self._model_states = dict(states or {})
        details: list[str] = []
        for key, name in MODEL_LABELS:
            st = self._model_states.get(key) or {}
            state = str(st.get("state") or "missing")
            detail = str(st.get("detail") or "")
            if state == "ready":
                text, obj = f"{name} ✓", "ChipOk"
            elif state == "online":
                text, obj = f"{name} 在线", "ChipOk"
            elif state == "loading":
                text, obj = f"{name} …", "Chip"
            elif state == "available":
                text, obj = f"{name} 已下载", "ChipOk"  # 与模型页的“已下载”同色
            elif state == "error":
                text, obj = f"{name} !", "ChipWarn"
            else:
                text, obj = f"{name} ✕", "ChipWarn"
            for label in (self._badges.get(key), self._model_labels.get(key)):
                if label is None:
                    continue
                label.setText(self._tr_dynamic(text))
                label.setObjectName(obj)
                label.setToolTip(self._tr_dynamic(f"{name}：{detail or text}"))
                label.style().unpolish(label)
                label.style().polish(label)
            details.append(f"{name}：{detail or state}")

        if hasattr(self, "_model_summary"):
            self._update_model_summary(details)
        if getattr(self, "_model_rows", None):
            try:
                self._refresh_model_page()
            except Exception:  # noqa: BLE001
                pass

    def _update_model_summary(self, details: list[str]) -> None:
        keys = ("asr", "mt", "mt_fast", "ocr", "tts")
        required = ("asr", "mt", "ocr")
        states = self._model_states
        ok = sum(
            1
            for key in keys
            if states.get(key, {}).get("state") in ("ready", "available", "online")
        )
        loading = any(states.get(key, {}).get("state") == "loading" for key in keys)
        missing_required = [
            key
            for key in required
            if states.get(key, {}).get("state") in ("missing", "error")
        ]
        missing_optional = [
            key
            for key in ("mt_fast", "tts")
            if states.get(key, {}).get("state") in ("missing", "error")
        ]
        if loading:
            text, obj = f"模型准备中 {ok}/5", "Chip"
        elif missing_required:
            text, obj = f"模型 {ok}/5 · 缺 {len(missing_required)}", "ChipWarn"
        elif missing_optional:
            text, obj = f"模型 {ok}/5（可选缺）", "Chip"
        else:
            text, obj = f"模型 {ok}/5", "ChipOk"
        self._model_summary.setText(self._tr_dynamic(text))
        self._model_summary.setObjectName(obj)
        self._model_summary.setToolTip(
            self._tr_dynamic("；".join(details) if details else "本地模型准备状态")
        )
        self._model_summary.style().unpolish(self._model_summary)
        self._model_summary.style().polish(self._model_summary)

    def _recheck_models(self) -> None:
        self._refresh_model_states(force=True)
        if hasattr(self, "settings_hint"):
            self.settings_hint.setText("模型状态已重新检测")

    def _preload_models(self) -> None:
        from app.engine import model_cache

        mode = self.cb_live_mt.currentData() or "quality"
        model_cache.preload(str(mode))
        self._refresh_model_states(force=True)
        if hasattr(self, "settings_hint"):
            self.settings_hint.setText("已开始后台预热模型…")

    def apply_settings(self) -> None:
        """把 settings 同步到所有控件与字幕/面板样式。"""
        s = self.settings
        self._applying_settings = True

        # 同传
        self._select_data(self.cb_source, s.live.source)
        if s.live.src_lang:
            self._select_data(self.cb_src_lang, s.live.src_lang)
        if s.live.tgt_lang:
            self._select_data(self.cb_tgt_lang, s.live.tgt_lang)
        self.cb_tts.setChecked(bool(s.live.tts))
        self.cb_refine.setChecked(bool(getattr(s.live, "refine", True)))
        self._select_data(self.cb_speech, getattr(s.live, "speech_engine", "local"))
        self._select_data(self.cb_asr, getattr(s.live, "asr_engine", "auto") or "auto")
        self._select_data(self.cb_s2st, getattr(s.live, "s2st_model", ""))
        if hasattr(self, "cb_live_punct"):
            self.cb_live_punct.setChecked(bool(getattr(s.live, "punctuation", True)))
            self.cb_live_silence.setChecked(bool(getattr(s.live, "pause_on_silence", True)))
        self._on_s2st_changed()
        self._fill_devices(select_id=s.live.device_id or "")
        if s.live.file_path:
            self._audio_file = s.live.file_path
            self.btn_file.setText(Path(s.live.file_path).name)
            self.btn_file.setToolTip(s.live.file_path)
        self._on_source_changed()
        if hasattr(self, "cb_audio_window"):
            self._refresh_audio_windows(
                select_hwnd=int(getattr(s.live, "audio_window_hwnd", 0) or 0)
            )

        # 屏幕
        self.sb_interval.setValue(float(s.screen.interval_s))
        self._select_data(self.cb_screen_tgt, s.screen.tgt_lang)
        self.cb_screen_cover.setChecked(bool(s.screen.cover))
        self.cb_screen_orig.setChecked(bool(s.screen.show_original))
        if hasattr(self, "cb_ocr_lang"):
            self._fill_ocr_languages()
            self._select_data(self.cb_ocr_lang, getattr(s.screen, "ocr_lang", "auto") or "auto")
        if hasattr(self, "cb_window"):
            self._refresh_windows(
                select_hwnd=int(getattr(s.screen, "window_hwnd", 0) or 0)
            )

        # 术语表 / 历史记录 / 减少动效
        if hasattr(self, "le_glossary_path"):
            self.le_glossary_path.setText(str(getattr(s, "glossary_path", "") or ""))
            self.cb_glossary_enabled.setChecked(bool(getattr(s, "glossary_enabled", True)))
            self.cb_history_enabled.setChecked(bool(getattr(s, "history_enabled", True)))
            self.cb_reduce_motion.setChecked(bool(getattr(s, "reduce_motion", False)))
            self.sb_history_keep.setValue(int(getattr(s, "history_keep", 20) or 0))
            self._apply_glossary_settings()

        # 翻译引擎（旧配置的 "bili" 迁移到 2B）
        live_mode = {"bili": "bili-2b"}.get(
            getattr(s, "live_mt_mode", "quality"), getattr(s, "live_mt_mode", "quality")
        )
        screen_mode = {"bili": "bili-2b"}.get(
            getattr(s, "screen_mt_mode", "quality"), getattr(s, "screen_mt_mode", "quality")
        )
        self._select_data(self.cb_live_mt, live_mode)
        self._select_data(self.cb_screen_mt, screen_mode)

        # 界面预设
        self.cb_ui_preset.blockSignals(True)
        self._select_data(self.cb_ui_preset, getattr(s, "ui_preset", "standard"))
        self.cb_ui_preset.blockSignals(False)

        # 自动更新
        if hasattr(self, "cb_auto_update"):
            self.cb_auto_update.blockSignals(True)
            self.cb_auto_update.setChecked(bool(getattr(s, "auto_update", True)))
            self.cb_auto_update.blockSignals(False)
        if hasattr(self, "cb_auto_install"):
            self.cb_auto_install.blockSignals(True)
            self.cb_auto_install.setChecked(bool(getattr(s, "auto_install_update", False)))
            self.cb_auto_install.blockSignals(False)
            self.cb_auto_install.setEnabled(is_frozen())
        if hasattr(self, "cb_update_channel"):
            self.cb_update_channel.blockSignals(True)
            self._select_data(
                self.cb_update_channel, getattr(s, "update_channel", "stable") or "stable"
            )
            self.cb_update_channel.blockSignals(False)
        if hasattr(self, "cb_language"):
            self.cb_language.blockSignals(True)
            self._select_data(self.cb_language, getattr(s, "language", "system") or "system")
            self.cb_language.blockSignals(False)

        # 字幕
        sub = s.subtitle
        self.sb_sub_font.setValue(int(sub.font_size))
        self.sb_sub_opacity.setValue(float(sub.opacity))
        self._select_data(self.cb_sub_pos, sub.position)
        self.sb_sub_lines.setValue(int(sub.max_lines))
        self.sb_sub_idle.setValue(float(sub.idle_hide_s))
        self.cb_sub_orig.setChecked(bool(sub.show_original))
        self.cb_sub_click.setChecked(bool(getattr(sub, "click_through", True)))
        self.btn_sub_move.setChecked(not bool(getattr(sub, "click_through", True)))
        self.subtitle.apply_style(
            font_size=sub.font_size,
            opacity=sub.opacity,
            position=sub.position,
            show_original=sub.show_original,
            max_lines=sub.max_lines,
            idle_hide_s=sub.idle_hide_s,
            width=getattr(sub, "width", 1100),
            reduce_motion=bool(getattr(s, "reduce_motion", False)),
        )
        pos = getattr(sub, "pos", None)
        if isinstance(pos, (list, tuple)) and len(pos) == 2:
            try:
                self.subtitle.set_custom_pos(QPoint(int(pos[0]), int(pos[1])))
                self._select_data(self.cb_sub_pos, "custom")
            except Exception:  # noqa: BLE001
                pass
        self.panel.set_style(
            font_size=s.screen.font_size,
            opacity=s.screen.opacity,
            show_original=s.screen.show_original,
        )
        size = getattr(s.screen, "panel_size", None)
        if isinstance(size, (list, tuple)) and len(size) == 2:
            try:
                self.panel.set_manual_size(QSize(int(size[0]), int(size[1])))
            except Exception:  # noqa: BLE001
                pass
        self._applying_settings = False

        # 主题：同步下拉 + 应用（cb_theme / 主题点可能尚未建好，全部容错）
        key = getattr(s, "theme", theme.DEFAULT_THEME)
        combo = getattr(self, "cb_theme", None)
        if combo is not None:
            combo.blockSignals(True)
            self._select_data(combo, key)
            combo.blockSignals(False)
        self._set_theme(key)

        # 热键
        hk = s.hotkeys
        for action, field in getattr(self, "hk_fields", {}).items():
            field.setText(str(getattr(hk, action, self._hk_defaults.get(action, ""))))

        # 区域
        if getattr(s, "last_region", None):
            try:
                self.set_region(ScreenRegion.from_dict(s.last_region), auto_start=False)
            except Exception:  # noqa: BLE001
                pass
        self._refresh_region_presets()

        self._update_metrics()
        self._update_nav_hint()
        self._update_hotkey_status()
        self._apply_asr_engine_ui()
        self._apply_language_now()

    #: 兼容主程序可能使用的名字
    def reload_settings(self) -> None:
        self.apply_settings()

    # ------------------------------------------------------------ 区域预设
    def _refresh_region_presets(self, select_name: str = "") -> None:
        combo = getattr(self, "cb_region_preset", None)
        if combo is None:
            return
        try:
            presets = [
                p for p in (self.settings.region_presets or [])
                if isinstance(p, dict) and isinstance(p.get("region"), dict)
            ]
        except Exception:  # noqa: BLE001
            presets = []
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("选择区域预设…" if presets else "暂无区域预设", "")
        for item in presets:
            name = str(item.get("name") or "未命名")
            combo.addItem(name, name)
        if select_name:
            self._select_data(combo, select_name)
        combo.blockSignals(False)
        if hasattr(self, "btn_preset_del"):
            self.btn_preset_del.setEnabled(bool(combo.currentData()))

    def _on_region_preset_selected(self, _index: int = 0) -> None:
        combo = getattr(self, "cb_region_preset", None)
        if combo is None or self._applying_settings:
            return
        name = combo.currentData() or ""
        if hasattr(self, "btn_preset_del"):
            self.btn_preset_del.setEnabled(bool(name))
        if not name:
            return
        item = next(
            (
                p for p in (self.settings.region_presets or [])
                if isinstance(p, dict) and str(p.get("name") or "") == name
            ),
            None,
        )
        if item is None:
            return
        try:
            region = ScreenRegion.from_dict(item["region"])
        except Exception as exc:  # noqa: BLE001
            self.log(f"区域预设损坏：{exc}")
            return
        if not region.is_valid:
            self.log(f"区域预设 {name} 的尺寸无效")
            return
        self._clear_window_mode()
        self.set_region(region, auto_start=True)
        self.log(f"已应用区域预设：{name}")

    def _save_region_preset(self) -> None:
        region = self._region
        if region is None or not region.is_valid:
            QMessageBox.information(self, "保存区域预设", "请先框选一块区域，再保存为预设。")
            return
        count = len(self.settings.region_presets or []) + 1
        default_name = f"预设 {count}"
        name, ok = QInputDialog.getText(
            self, "保存区域预设", "预设名称：", text=default_name
        )
        name = (name or "").strip()
        if not ok or not name:
            return
        presets = [
            p for p in (self.settings.region_presets or [])
            if isinstance(p, dict) and str(p.get("name") or "") != name
        ]
        presets.append({"name": name, "region": region.to_dict()})
        self.settings.region_presets = presets
        self._refresh_region_presets(select_name=name)
        try:
            self.settings.save()
        except Exception as exc:  # noqa: BLE001
            self.log(f"保存区域预设失败：{exc}")
        self.log(f"已保存区域预设：{name}")

    def _delete_region_preset(self) -> None:
        combo = getattr(self, "cb_region_preset", None)
        name = (combo.currentData() if combo is not None else "") or ""
        if not name:
            return
        self.settings.region_presets = [
            p for p in (self.settings.region_presets or [])
            if not (isinstance(p, dict) and str(p.get("name") or "") == name)
        ]
        self._refresh_region_presets()
        try:
            self.settings.save()
        except Exception as exc:  # noqa: BLE001
            self.log(f"删除区域预设失败：{exc}")
        self.log(f"已删除区域预设：{name}")

    def set_region(
        self, region: ScreenRegion | None, auto_start: bool = True, quiet: bool = False
    ) -> None:
        """外部框选完成后调用；默认框选后立即开始屏幕翻译（lead 体验要求）。"""
        self._region = region
        try:
            self.overlay.hide()
        except Exception:  # noqa: BLE001
            pass
        if region is None:
            self.region_info.setText(self._tr_dynamic("尚未选择区域"))
            return
        x, y, w, h = region.logical_rect()
        hwnd = self._capture_window_hwnd()
        title = str(getattr(self.settings.screen, "window_title", "") or "")
        prefix = f"跟随窗口：{title} · " if hwnd else ""
        self.region_info.setText(
            self._tr_dynamic(
                prefix
                + f"位置 {int(x)}, {int(y)} · 尺寸 {int(w)}×{int(h)} · DPR {region.dpr:g}"
                + (f" · {region.screen_name}" if region.screen_name else "")
            )
        )
        self._panel_user_closed = False
        if not quiet:
            self.log(f"已选择区域 {int(x)},{int(y)} {int(w)}×{int(h)}")
        if self.screen is not None and hasattr(self.screen, "update_region"):
            try:
                self.screen.update_region(region)
            except Exception as exc:  # noqa: BLE001
                self.log(f"同步区域失败：{exc}")
        if auto_start and not self._screen_running and self.screen is not None:
            try:
                self._direct_start_screen()
            except Exception as exc:  # noqa: BLE001
                self.log(f"框选后自动开始屏幕翻译失败：{exc}")
        elif self._screen_running:
            self.panel.show_at_region(region, cover=self.cb_screen_cover.isChecked())
            self._sync_exclude_rects()

    def _on_screen_region(self, region) -> None:
        """窗口模式：目标窗口移动 / 缩放后，把新的客户区通知给界面。"""
        try:
            if isinstance(region, ScreenRegion) and region.is_valid:
                self.set_region(region, auto_start=False, quiet=True)
                if self._continuous_overlay:
                    self._sync_exclude_rects()
        except Exception as exc:  # noqa: BLE001
            log.debug("同步窗口区域失败: %s", exc)

    # ------------------------------------------------------ 窗口捕捉
    def _capture_window_hwnd(self) -> int:
        try:
            return int(self.cb_window.currentData() or 0) if hasattr(self, "cb_window") else 0
        except (TypeError, ValueError):
            return 0

    def _capture_window_title(self) -> str:
        if not self._capture_window_hwnd():
            return ""
        return str(getattr(self.settings.screen, "window_title", "") or "")

    def _refresh_windows(self, select_hwnd: int | None = None) -> None:
        """重新枚举可捕捉的窗口；保留当前选择，选中的窗口消失了就退回框选模式。"""
        combo = getattr(self, "cb_window", None)
        if combo is None:
            return
        wins: list = []
        try:
            from app.engine.window_capture import list_windows

            wins = list(list_windows(exclude_pids={os.getpid()}))
        except Exception as exc:  # noqa: BLE001 - 枚举失败时只保留框选模式
            log.debug("枚举窗口失败: %s", exc)
            wins = []
        if select_hwnd is None:
            select_hwnd = self._capture_window_hwnd()
        remembered = int(getattr(self.settings.screen, "window_hwnd", 0) or 0)
        combo.blockSignals(True)
        combo.clear()
        # 文案要短到在 1020px 最小窗宽下也能完整显示；完整说明放在 tooltip 里
        combo.addItem("框选区域（默认）", 0)
        for w in wins:
            try:
                title = str(getattr(w, "title", "") or "").strip()
                hwnd = int(getattr(w, "hwnd", 0) or 0)
                proc = str(getattr(w, "process", "") or "").strip()
            except Exception:  # noqa: BLE001
                continue
            if not title or not hwnd:
                continue
            label = f"{title}（{proc}）" if proc else title
            combo.addItem(label[:80], hwnd)
        idx = combo.findData(int(select_hwnd or 0)) if select_hwnd else -1
        if select_hwnd and idx < 0:
            combo.setCurrentIndex(0)
            self.settings.screen.window_hwnd = 0
            self.settings.screen.window_title = ""
            if remembered:
                self.log("之前捕捉的窗口已关闭，已切换回框选区域模式")
            combo.blockSignals(False)
            if remembered and self._screen_running:
                self._push_screen_config()
            return
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        if combo.currentData():
            self.settings.screen.window_hwnd = int(combo.currentData())
            self.settings.screen.window_title = str(combo.currentText())
        combo.blockSignals(False)
        self._sync_window_combo_tooltip()

    def _sync_window_combo_tooltip(self) -> None:
        combo = getattr(self, "cb_window", None)
        if combo is None:
            return
        base = "选择要翻译的窗口，持续捕捉并跟随其移动/缩放；第一项为按框选区域（默认）"
        if combo.currentData():
            combo.setToolTip(f"{combo.currentText()}\n{base}")
        else:
            combo.setToolTip(base)

    def _on_window_selected(self, _index: int = 0) -> None:
        if self._applying_settings or not hasattr(self, "cb_window"):
            return
        combo = self.cb_window
        try:
            hwnd = int(combo.currentData() or 0)
        except (TypeError, ValueError):
            hwnd = 0
        if hwnd:
            ok = True
            region = None
            try:
                from app.engine.window_capture import is_window, window_rect, window_title

                ok = bool(is_window(hwnd))
                region = window_rect(hwnd) if ok else None
                title = window_title(hwnd) or str(combo.currentText())
            except Exception:  # noqa: BLE001
                title = str(combo.currentText())
            if not ok:
                combo.blockSignals(True)
                combo.setCurrentIndex(0)
                combo.blockSignals(False)
                self.settings.screen.window_hwnd = 0
                self.settings.screen.window_title = ""
                self.log("所选窗口已关闭，已切换回框选区域模式")
                self._push_screen_config()
                return
            self.settings.screen.window_hwnd = hwnd
            self.settings.screen.window_title = str(title)
            if isinstance(region, ScreenRegion) and region.is_valid:
                self.set_region(region, auto_start=False, quiet=True)
            self._push_screen_config()
            self.log(f"改为捕捉窗口：{self.settings.screen.window_title}")
            self._sync_window_combo_tooltip()
        else:
            had = int(getattr(self.settings.screen, "window_hwnd", 0) or 0) != 0
            self.settings.screen.window_hwnd = 0
            self.settings.screen.window_title = ""
            if had:
                self._push_screen_config()
                if self._region is not None:
                    self.set_region(self._region, auto_start=False, quiet=True)
                self.log("已切回框选区域模式")
            self._sync_window_combo_tooltip()

    def _clear_window_mode(self) -> None:
        """选了框选区域 / 应用区域预设：退出窗口捕捉模式。"""
        combo = getattr(self, "cb_window", None)
        had = int(getattr(self.settings.screen, "window_hwnd", 0) or 0) != 0 or bool(
            combo.currentData() if combo is not None else 0
        )
        self.settings.screen.window_hwnd = 0
        self.settings.screen.window_title = ""
        if combo is not None:
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        if had:
            self._push_screen_config()

    def _fill_ocr_languages(self) -> None:
        combo = getattr(self, "cb_ocr_lang", None)
        if combo is None:
            return
        tags: list[str] = []
        try:
            from app.engine.window_capture import installed_ocr_languages

            tags = [str(t) for t in (installed_ocr_languages() or []) if t]
        except Exception:  # noqa: BLE001
            tags = []
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("自动（英文优先用 Windows OCR）", "auto")
        combo.addItem("仅 RapidOCR（中英混合）", "off")
        for tag in tags:
            combo.addItem(f"Windows OCR：{tag}", tag)
        combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def current_live_config(self) -> LiveConfig:
        aw_hwnd, aw_pid, aw_title = self._audio_window_info()
        return LiveConfig(
            source=self.cb_source.currentData() or "loopback",
            device_id=self.cb_device.currentData() or "",
            file_path=getattr(self, "_audio_file", "") or "",
            src_lang=self.cb_src_lang.currentData() or "auto",
            tgt_lang=self.cb_tgt_lang.currentData() or "zh",
            tts=self.cb_tts.isChecked(),
            refine=self.cb_refine.isChecked(),
            mt_mode=self.cb_live_mt.currentData() or self.settings.live_mt_mode,
            speech_engine=self.cb_speech.currentData() or "local",
            asr_engine=self.cb_asr.currentData() or "auto",
            s2st_model=self.cb_s2st.currentData() or "",
            pause_on_silence=bool(getattr(self, "cb_live_silence", None) is None or self.cb_live_silence.isChecked()),
            punctuation=bool(getattr(self, "cb_live_punct", None) is None or self.cb_live_punct.isChecked()),
            audio_window_hwnd=aw_hwnd,
            audio_window_pid=aw_pid,
            audio_window_title=aw_title,
        )

    def current_screen_config(self) -> ScreenConfig:
        return ScreenConfig(
            region=self._region,
            interval_s=float(self.sb_interval.value()),
            src_lang=self.settings.screen.src_lang,
            tgt_lang=self.cb_screen_tgt.currentData() or "zh",
            cover=self.cb_screen_cover.isChecked(),
            mt_mode=self.cb_screen_mt.currentData() or self.settings.screen_mt_mode,
            window_hwnd=self._capture_window_hwnd(),
            window_title=self._capture_window_title(),
            ocr_lang=self.cb_ocr_lang.currentData() or "auto" if hasattr(self, "cb_ocr_lang") else "auto",
        )

    def hotkey_mapping(self) -> dict[str, str]:
        return {
            action: (field.text().strip() or self._hk_defaults.get(action, ""))
            for action, field in getattr(self, "hk_fields", {}).items()
        }

    def _push_live_config(self, *_args) -> None:
        """运行中把语言/精修选项同步给控制器（控制器不支持时静默忽略）。"""
        if self._applying_settings or not self._live_running or self.live is None:
            return
        fn = getattr(self.live, "update_config", None)
        if not callable(fn):
            return
        try:
            fn(self.current_live_config())
        except Exception as exc:  # noqa: BLE001 - 同步失败不影响当前运行
            self.log(f"同步同传配置失败：{exc}")

    def _push_screen_config(self, *_args) -> None:
        """运行中把间隔/目标语言同步给控制器（控制器不支持时静默忽略）。"""
        if self._applying_settings or not self._screen_running or self.screen is None:
            return
        fn = getattr(self.screen, "update_config", None)
        if not callable(fn):
            return
        try:
            fn(self.current_screen_config())
        except Exception as exc:  # noqa: BLE001
            self.log(f"同步屏幕翻译配置失败：{exc}")

    # ==================================================================
    # 动作：同传
    # ==================================================================
    def _dispatch(self, signal: Signal, name: str, direct) -> None:
        """先发信号；若外部无人连接，则内部直驱（保证 UI 可独立工作）。"""
        wired = 0
        try:
            wired = self.receivers(f"2{name}()")
        except Exception:  # noqa: BLE001
            wired = 0
        signal.emit()
        if wired > 0 or not self.auto_drive:
            return
        if direct is None:
            return
        try:
            direct()
        except Exception as exc:  # noqa: BLE001 - UI 不因控制器异常崩溃
            self.log(f"{name} 执行失败：{exc}")

    def _on_start_live(self) -> None:
        self._dispatch(self.start_live, "start_live", self._direct_start_live)

    def _on_stop_live(self) -> None:
        self._dispatch(self.stop_live, "stop_live", self._direct_stop_live)

    def toggle_live(self) -> None:
        if self._live_running:
            self._on_stop_live()
        else:
            self._on_start_live()

    def _direct_start_live(self) -> None:
        if self.live is None:
            self.live_status.setText(self._tr_dynamic("控制器未就绪：无法开始（预览模式）"))
            self.log("同传控制器缺失，已跳过开始")
            self._set_live_ui(False)
            return
        if bool(getattr(self.live, "is_running", False)):
            return
        cfg = self.current_live_config()
        # Windows 实时字幕模式由系统实时字幕接管音频：不校验本页音源/窗口/文件
        uses_wlc = self._asr_wlc_planned()
        if not uses_wlc and cfg.source == "file" and not cfg.file_path:
            self.live_status.setText(self._tr_dynamic("请先选择音频文件"))
            self.log("未选择音频文件")
            return
        if not uses_wlc and cfg.source == "window" and not (cfg.audio_window_hwnd and cfg.audio_window_pid):
            self.live_status.setText(self._tr_dynamic("请先选择要抓取声音的窗口"))
            self.log("未选择窗口声音来源")
            return
        self.live.start(cfg)
        self._set_live_ui(True)

    def _direct_stop_live(self) -> None:
        if self.live is None:
            self._set_live_ui(False)
            return
        try:
            self.live.stop()
        finally:
            self._set_live_ui(False)

    def _set_live_ui(self, running: bool) -> None:
        self._live_running = bool(running)
        self.btn_start_live.setEnabled(not running)
        self.btn_stop_live.setEnabled(running)
        # 运行中主按钮只作为状态展示（禁用态文字），不占“主操作”的位置
        self.btn_start_live.setText(self._tr_dynamic("运行中…" if running else "开始同传"))
        self._set_dot_color(self._live_dot, theme.SUCCESS if running else theme.MUTED)
        # 音源/设备/引擎在运行中改不了；语言与精修可以即时生效
        self.cb_live_mt.setEnabled(not running)
        self.cb_asr.setEnabled(not running)
        self.cb_tts.setEnabled(
            not running and not self.cb_s2st.currentData() and not self._asr_wlc_planned()
        )
        self.cb_refine.setEnabled(True)
        self.cb_source.setEnabled(not running)
        self.cb_device.setEnabled(
            not running and self.cb_source.currentData() not in ("file", "window")
        )
        if hasattr(self, "cb_audio_window"):
            self.cb_audio_window.setEnabled(not running)
            self.btn_audio_window_refresh.setEnabled(not running)
        self.btn_file.setEnabled(not running)
        self.btn_refresh_dev.setEnabled(not running)
        self.cb_speech.setEnabled(not running and not self._asr_wlc_planned())
        self.cb_s2st.setEnabled(not running and not self._asr_wlc_planned())
        if running:
            self._live_started_at = time.monotonic()
            self.live_status.setText(self._tr_dynamic("运行中"))
        else:
            self._live_started_at = 0.0
            # 英文界面下“控制器未就绪 / Error:”同样不能被“已停止”覆盖
            if not self.live_status.text().startswith(("控制器", "错误", "Controller", "Error")):
                self.live_status.setText(self._tr_dynamic("已停止"))
            if hasattr(self, "_level_meter"):
                self._level_meter.set_value(0.0)
        self._update_title_state()

    def _on_live_partial(self, seg_id: int, text: str) -> None:
        self.subtitle.set_partial(text)
        if text:
            self.live_status.setText(self._tr_dynamic(f"识别中：{text[:28]}"))

    def _on_live_committed(self, seg_id: int, text: str) -> None:
        if text:
            self.log(f"提交 #{seg_id}：{text}")

    def _on_live_translated(self, seg_id: int, src: str, dst: str, latency: float) -> None:
        self._translated_count += 1
        try:
            from app.session_store import TranscriptEntry

            self._live_entries.append(
                TranscriptEntry(
                    ts=time.time(), src=str(src), dst=str(dst),
                    latency=float(latency or 0.0), kind="live",
                )
            )
        except Exception:  # noqa: BLE001 - 记录失败不影响字幕
            pass
        try:
            self._latencies.append(float(latency))
        except (TypeError, ValueError):
            self._latencies.append(0.0)
        if len(self._latencies) > 200:
            del self._latencies[: len(self._latencies) - 200]
        self.subtitle.add_line(src, dst)
        self.subtitle.set_partial("")

        table = self.live_table
        table.insertRow(0)
        stamp = time.strftime("%H:%M:%S")
        values = [
            (stamp, theme.MUTED),
            (src, theme.MUTED),
            (dst, theme.TEXT),
            (f"{float(latency) * 1000:.0f} ms" if latency else "—", theme.MUTED),
        ]
        for col, (text, color) in enumerate(values):
            item = QTableWidgetItem(str(text))
            item.setForeground(QBrush(QColor(color)))
            if col == 3:
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if col == 2:
                f = item.font()
                f.setWeight(QFont.Weight.DemiBold)
                item.setFont(f)
            table.setItem(0, col, item)
        while table.rowCount() > self.LIVE_ROWS_MAX:
            table.removeRow(table.rowCount() - 1)
        self._update_metrics()

    def _on_live_refined(self, utt_id: int, seg_ids: list, src: str, dst: str, latency: float) -> None:
        """整句结束后的精修译文：替换该句的片段译文。"""
        table = self.live_table
        n = min(len(seg_ids or []), table.rowCount())
        for _ in range(n):
            table.removeRow(0)
        table.insertRow(0)
        stamp = time.strftime("%H:%M:%S")
        values = [
            (stamp, theme.MUTED),
            (src, theme.MUTED),
            (dst, theme.TEXT),
            (f"{float(latency) * 1000:.0f} ms" if latency else "—", theme.MUTED),
        ]
        for col, (text, color) in enumerate(values):
            item = QTableWidgetItem(str(text))
            item.setForeground(QBrush(QColor(color)))
            if col == 3:
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if col == 2:
                f = item.font()
                f.setWeight(QFont.Weight.DemiBold)
                item.setFont(f)
            table.setItem(0, col, item)
        while table.rowCount() > self.LIVE_ROWS_MAX:
            table.removeRow(table.rowCount() - 1)
        self.subtitle.replace_last(len(seg_ids or []), src, dst)
        self.subtitle.set_partial("")
        try:
            from app.session_store import TranscriptEntry

            n_remove = min(len(seg_ids or []), len(self._live_entries))
            if n_remove:
                del self._live_entries[-n_remove:]
            self._live_entries.append(
                TranscriptEntry(
                    ts=time.time(), src=str(src), dst=str(dst),
                    latency=float(latency or 0.0), kind="live",
                )
            )
        except Exception:  # noqa: BLE001
            pass
        self.log(f"整句精修 #{utt_id}：{dst[:40]}")

    def _on_live_status(self, msg: str) -> None:
        self.live_status.setText(self._tr_dynamic(str(msg)))
        self.log(f"同传：{msg}")

    def _on_live_error(self, msg: str) -> None:
        self.live_status.setText(self._tr_dynamic(f"错误：{msg}"))
        self.log(f"同传错误：{msg}")
        self._set_badge_style("BadgeOff")

    def _on_live_running(self, running: bool) -> None:
        if running:
            self._begin_session("live")
        else:
            self._finish_session("live")
        self._set_live_ui(bool(running))
        if running:
            # 开始即显示字幕窗，避免等第一句译文才出现
            try:
                self.subtitle.show_()
                self.btn_subtitle.setText(self._tr_dynamic("隐藏字幕窗"))
            except Exception as exc:  # noqa: BLE001
                self.log(f"显示字幕窗失败：{exc}")
        self._update_title_state()
        self.log("同传开始" if running else "同传结束")

    def _on_live_level(self, value: float) -> None:
        """输入电平（0~1）。没有音频输入时保持 0，让用户一眼看出设备没声音。"""
        try:
            if not self._live_running:
                self._level_meter.set_value(0.0)
                return
            self._level_meter.set_value(float(value))
        except (TypeError, ValueError):
            self._level_meter.set_value(0.0)

    # ==================================================================
    # 动作：屏幕翻译
    # ==================================================================
    def _on_reader_translate(self) -> None:
        """整页阅读：停掉周期翻译，抓一次当前选区并按段落显示。"""
        if self._region is None or not self._region.is_valid:
            self.log("请先框选屏幕区域，再使用整页翻译")
            QMessageBox.information(self, "整页翻译", "请先框选一块文章区域。")
            return
        if self.screen is None:
            QMessageBox.information(self, "整页翻译", "控制器未就绪，无法抓取屏幕。")
            return
        if self._screen_running:
            self.screen.stop()
            self._set_screen_ui(False)
        self._exit_continuous()
        try:
            self.panel.hide()
        except Exception:  # noqa: BLE001
            pass
        self._reader_pending = True
        self.reader.set_status(self._tr_dynamic("正在识别并翻译…"))
        self.reader.show_near(self._region)
        self._sync_exclude_rects()
        try:
            self.screen.translate_once(self._region)
        except Exception as exc:  # noqa: BLE001
            self._reader_pending = False
            self.reader.set_status(self._tr_dynamic(f"抓取失败：{exc}"))

    def _reader_refresh(self) -> None:
        self._on_reader_translate()

    def _on_reader_overlay(self) -> None:
        if not getattr(self.reader, "_lines", None) or self._region is None:
            return
        image = self._last_screen_image
        if image is None and self.screen is not None:
            image = getattr(self.screen, "last_image", None)
        self.overlay.set_content(self._region, list(self.reader._lines), image)

    def _on_overlay_visibility_changed(self, visible: bool) -> None:
        """覆盖层纯渲染、不接收输入；用主窗口按钮给它一个隐藏出口。"""
        btn = getattr(self, "btn_overlay_hide", None)
        if btn is not None:
            btn.setEnabled(bool(visible))
            btn.setVisible(bool(visible))

    def hide_overlay(self) -> None:
        """隐藏覆盖层（持续覆盖模式下同时停止屏幕翻译）。"""
        try:
            if self._continuous_overlay:
                self._direct_stop_screen()
                self.log("已隐藏覆盖层（持续覆盖已停止）")
                return
            self._overlay_pending = False
            self.overlay.clear()
            self.screen_status.setText(self._tr_dynamic("覆盖层已隐藏"))
            self.log("已隐藏覆盖层")
        except Exception as exc:  # noqa: BLE001
            self.log(f"隐藏覆盖层失败：{exc}")

    def _on_overlay_translate(self) -> None:
        """沉浸式覆盖：抓取一次，把译文画到原文段落位置。"""
        if self._region is None or not self._region.is_valid:
            self.log("请先框选屏幕区域，再使用覆盖原文")
            QMessageBox.information(self, "覆盖原文", "请先框选一块文章区域。")
            return
        if self.screen is None:
            QMessageBox.information(self, "覆盖原文", "控制器未就绪，无法抓取屏幕。")
            return
        if self._screen_running:
            self.screen.stop()
            self._set_screen_ui(False)
        self._exit_continuous()
        try:
            self.panel.hide()
            self.overlay.hide()
        except Exception:  # noqa: BLE001
            pass
        self._overlay_pending = True
        self.screen_status.setText(self._tr_dynamic("正在生成覆盖层…"))
        try:
            self.screen.translate_once(self._region)
        except Exception as exc:  # noqa: BLE001
            self._overlay_pending = False
            self.screen_status.setText(self._tr_dynamic(f"覆盖层失败：{exc}"))

    def _on_select_region(self) -> None:
        self._dispatch(self.select_region, "select_region", self._pick_region)

    def _on_picked_region(self, region) -> None:
        """框选完成：退出窗口捕捉模式，改用框选区域。"""
        self._clear_window_mode()
        self.set_region(region)

    def _pick_region(self) -> None:
        """内部兜底：延迟导入 app.ui.region_picker（由 cv agent 提供）。"""
        try:
            from app.ui.region_picker import RegionPicker
        except Exception as exc:  # noqa: BLE001 - 模块可能尚未交付
            self.log(f"区域框选暂不可用：{exc}")
            self.screen_status.setText(self._tr_dynamic("区域框选模块未就绪"))
            return
        try:
            picker = RegionPicker()
            picker.selected.connect(self._on_picked_region)
            picker.cancelled.connect(lambda: self.log("已取消区域框选"))
            picker.start()
            self._picker = picker
        except Exception as exc:  # noqa: BLE001
            self.log(f"启动区域框选失败：{exc}")

    def _on_start_screen(self) -> None:
        self._dispatch(self.start_screen, "start_screen", self._direct_start_screen)

    def _on_stop_screen(self) -> None:
        self._dispatch(self.stop_screen, "stop_screen", self._direct_stop_screen)

    def _direct_start_screen(self) -> None:
        if self._region is None and not self._capture_window_hwnd():
            self.screen_status.setText(self._tr_dynamic("请先框选屏幕区域"))
            self.log("屏幕翻译：尚未选择区域")
            return
        if self.screen is None:
            self.screen_status.setText(self._tr_dynamic("控制器未就绪（预览模式）"))
            self._set_screen_ui(False)
            return
        if bool(getattr(self.screen, "is_running", False)):
            return
        try:
            self.overlay.hide()
        except Exception:  # noqa: BLE001
            pass
        self._panel_user_closed = False
        self._continuous_overlay = bool(self.cb_continuous.isChecked())
        if self._continuous_overlay:
            self.panel.hide()
            self.overlay.set_click_through(True)
        else:
            self.overlay.clear()
            self.overlay.set_click_through(False)
            if self._region is not None:
                self.panel.show_at_region(self._region, cover=self.cb_screen_cover.isChecked())
        self._sync_exclude_rects()
        self.screen.start(self.current_screen_config())
        self._set_screen_ui(True)

    def _direct_stop_screen(self) -> None:
        if self.screen is not None:
            try:
                self.screen.stop()
            except Exception as exc:  # noqa: BLE001
                self.log(f"停止屏幕翻译失败：{exc}")
        self._exit_continuous()
        self._set_screen_ui(False)

    def _set_screen_ui(self, running: bool) -> None:
        self._screen_running = bool(running)
        self.btn_start_screen.setEnabled(not running)
        self.btn_stop_screen.setEnabled(running)
        self.btn_start_screen.setText(self._tr_dynamic("运行中…" if running else "开始"))
        # 框选与间隔运行中可直接调整（下一轮生效），覆盖/持续覆盖需要重启
        self.cb_screen_mt.setEnabled(not running)
        self.cb_screen_tgt.setEnabled(True)
        self.cb_screen_cover.setEnabled(not running)
        if not running:
            # 英文界面下状态文字是 “Ready”，与中文“就绪”等价，不能被“已停止”覆盖
            ready = self.screen_status.text() in ("就绪", "Ready")
            self.screen_status.setText(self._tr_dynamic("就绪" if ready else "已停止"))
        self._update_title_state()

    def _on_screen_lines(self, lines) -> None:
        try:
            self._last_screen_image = getattr(self.screen, "last_image", None)
        except Exception:  # noqa: BLE001
            self._last_screen_image = None
        valid: list[TranslatedLine] = []
        for line in list(lines or []):
            if isinstance(line, TranslatedLine):
                valid.append(line)
            elif isinstance(line, dict) and ("dst" in line or "src" in line):
                try:
                    valid.append(TranslatedLine(**line))
                except Exception:  # noqa: BLE001
                    continue
        self._last_screen_lines = valid[:120]
        try:
            from app.session_store import TranscriptEntry

            sig = tuple((line.src, line.dst) for line in self._last_screen_lines)
            prev = self._screen_sig or ()
            if valid and sig != prev:
                now = time.time()
                for line in self._last_screen_lines:
                    key = (line.src, line.dst)
                    if key in prev:
                        continue
                    self._screen_entries.append(
                        TranscriptEntry(
                            ts=now, src=str(line.src or ""), dst=str(line.dst or ""),
                            latency=0.0, kind="screen",
                        )
                    )
            self._screen_sig = sig
        except Exception:  # noqa: BLE001
            pass
        self.screen_table.setRowCount(0)
        for line in self._last_screen_lines:
            row = self.screen_table.rowCount()
            self.screen_table.insertRow(row)
            for col, (text, color) in enumerate(
                [(line.src, theme.MUTED), (line.dst, theme.TEXT)]
            ):
                item = QTableWidgetItem(str(text or ""))
                item.setForeground(QBrush(QColor(color)))
                self.screen_table.setItem(row, col, item)
        self.panel.set_lines(self._last_screen_lines)
        if self._continuous_overlay:
            if valid and self._region is not None:
                self.overlay.set_content(
                    self._region, valid, self._last_screen_image
                )
                self.overlay.set_click_through(True)
            else:
                self.overlay.clear()
        if (
            self._screen_running
            and not self._continuous_overlay
            and self._region is not None
            and not self.panel.isVisible()
            and not self._panel_user_closed
        ):
            self.panel.show_at_region(self._region, cover=self.cb_screen_cover.isChecked())
        self.panel.set_status("" if valid else self._tr_dynamic("未检测到文本"))
        if self._reader_pending:
            self._reader_pending = False
            self.reader.set_paragraphs(
                valid,
                self._tr_dynamic(f"已翻译 {len(valid)} 段 · 点击「重新识别」可刷新") if valid else "",
            )
        if self._overlay_pending:
            self._overlay_pending = False
            if valid and self._region is not None:
                self.overlay.set_content(
                    self._region, valid, self._last_screen_image
                )
                self.screen_status.setText(self._tr_dynamic(f"覆盖层已显示（{len(valid)} 段）"))
            else:
                self.screen_status.setText(self._tr_dynamic("未检测到可覆盖的文字"))
        self._sync_exclude_rects()

    def _screen_exclude_rects(self) -> list[tuple[int, int, int, int]]:
        """面板/字幕窗若压在选区上，截图时先把它们涂黑，避免 OCR 翻译自己。"""
        region = self._region
        if region is None:
            return []
        rl, rt, _rw, _rh = region.logical_rect()
        dpr = region.dpr or 1.0
        out: list[tuple[int, int, int, int]] = []
        for w in (self.panel, self.subtitle, getattr(self, "reader", None)):
            if w is None or not w.isVisible():
                continue
            if w is self.panel and self.panel.cover:
                # 覆盖模式：抓图时面板会被临时隐藏，不能按几何涂黑（否则连原文一起遮掉）
                continue
            g = w.frameGeometry()
            x1 = region.left + int(round((g.x() - rl) * dpr))
            y1 = region.top + int(round((g.y() - rt) * dpr))
            x2 = region.left + int(round((g.x() + g.width() - rl) * dpr))
            y2 = region.top + int(round((g.y() + g.height() - rt) * dpr))
            ix1, iy1 = max(x1, region.left), max(y1, region.top)
            ix2 = min(x2, region.left + region.width)
            iy2 = min(y2, region.top + region.height)
            if ix2 > ix1 and iy2 > iy1:
                out.append((ix1, iy1, ix2 - ix1, iy2 - iy1))
        return out

    def _sync_exclude_rects(self) -> None:
        screen = getattr(self, "screen", None)
        if screen is not None and hasattr(screen, "set_exclude_rects"):
            try:
                screen.set_exclude_rects(self._screen_exclude_rects())
            except Exception:  # noqa: BLE001
                pass

    def _on_panel_moved(self, pos: QPoint) -> None:
        try:
            self.settings.screen.panel_pos = [int(pos.x()), int(pos.y())]
        except Exception:  # noqa: BLE001
            pass
        self._sync_exclude_rects()

    def _on_panel_resized(self) -> None:
        try:
            self.settings.screen.panel_size = [self.panel.width(), self.panel.height()]
        except Exception:  # noqa: BLE001
            pass
        self._sync_exclude_rects()

    def _on_panel_reset(self) -> None:
        self.settings.screen.panel_pos = None
        self.settings.screen.panel_size = None
        self._sync_exclude_rects()

    def _on_subtitle_reset(self) -> None:
        self.settings.subtitle.pos = None
        self.settings.subtitle.position = "bottom"
        self._select_data(self.cb_sub_pos, "bottom")
        self._sync_exclude_rects()

    def _on_subtitle_moved(self, pos: QPoint) -> None:
        self.settings.subtitle.pos = [int(pos.x()), int(pos.y())]
        self.settings.subtitle.position = "custom"
        self._select_data(self.cb_sub_pos, "custom")
        self._sync_exclude_rects()

    def _on_subtitle_resized(self) -> None:
        self.settings.subtitle.width = self.subtitle.style_width
        self._sync_exclude_rects()

    def _on_grab_requested(self, card) -> None:
        """UI 线程抓图：覆盖层/覆盖面板先临时隐藏，让 OCR 看到下面的原文。"""
        hidden = False
        overlay_hidden = False
        try:
            if self.panel.cover and self.panel.isVisible():
                self.panel.hide()
                hidden = True
                # 等一帧让 DWM 真正把面板从合成层移除，否则截图仍会拍到旧画面
                QApplication.processEvents()
                time.sleep(0.05)
            if (
                self._continuous_overlay
                and self.overlay.isVisible()
                and not self.overlay.capture_excluded
            ):
                self.overlay.hide()
                overlay_hidden = True
                QApplication.processEvents()
                time.sleep(0.03)
            from app.engine.screen import grab

            card.img = grab(card.region)
        except Exception as exc:  # noqa: BLE001
            card.error = exc
        finally:
            if overlay_hidden and self._continuous_overlay:
                self.overlay.show()
            if hidden and self._region is not None:
                self.panel.show_at_region(self._region, cover=True)
            card.event.set()

    def _on_screen_status(self, msg: str) -> None:
        self.screen_status.setText(self._tr_dynamic(str(msg)))
        self.log(f"屏幕翻译：{msg}")

    def _on_screen_error(self, msg: str) -> None:
        self.screen_status.setText(self._tr_dynamic(f"错误：{msg}"))
        self.log(f"屏幕翻译错误：{msg}")
        self._set_badge_style("BadgeOff")
        if self._reader_pending:
            self._reader_pending = False
            self.reader.set_status(self._tr_dynamic(f"翻译失败：{msg}"))
        if self._overlay_pending:
            self._overlay_pending = False
            self.screen_status.setText(self._tr_dynamic(f"覆盖层失败：{msg}"))

    def _on_screen_running(self, running: bool) -> None:
        if running:
            self._begin_session("screen")
        else:
            self._finish_session("screen")
        self._set_screen_ui(bool(running))
        if running:
            self._title_state.setText(self._tr_dynamic("屏幕翻译中"))
        else:
            self._exit_continuous()
        self.log("屏幕翻译开始" if running else "屏幕翻译结束")

    def screen_once(self) -> None:
        """热键：对当前区域立即翻译一次。"""
        if self._region is None and not self._capture_window_hwnd():
            self.log("一键翻译：请先框选区域")
            return
        self._panel_user_closed = False
        if not self._continuous_overlay and self._region is not None:
            self.panel.show_at_region(self._region, cover=self.cb_screen_cover.isChecked())
            self._sync_exclude_rects()
        if self.screen is not None and hasattr(self.screen, "translate_once"):
            try:
                self.screen.translate_once(self._region)
                self.log("屏幕翻译：单次识别已触发")
                return
            except Exception as exc:  # noqa: BLE001
                self.log(f"单次识别失败：{exc}")
        self.log("屏幕翻译：控制器未就绪，无法单次识别")

    def toggle_panel(self) -> None:
        if self.panel.isVisible():
            self.panel.close_panel()
            self._panel_user_closed = True
            self.btn_panel.setText(self._tr_dynamic("显示悬浮面板"))
            return
        if self._region is None and not self._capture_window_hwnd():
            self.log("悬浮面板：尚未选择区域")
            return
        if self._region is None:
            self.log("悬浮面板：正在等待窗口位置，请稍候再试")
            return
        self._panel_user_closed = False
        self.panel.set_lines(self._last_screen_lines)
        self.panel.show_at_region(self._region, cover=self.cb_screen_cover.isChecked())
        self._sync_exclude_rects()
        self.btn_panel.setText(self._tr_dynamic("隐藏悬浮面板"))

    def _on_panel_closed(self) -> None:
        self._panel_user_closed = True
        self._sync_exclude_rects()
        self.btn_panel.setText(self._tr_dynamic("显示悬浮面板"))

    def _on_cover_toggled(self, cover: bool) -> None:
        self.panel.set_cover(bool(cover))
        if self.panel.isVisible() and self._region is not None:
            self.panel.show_at_region(self._region, cover=bool(cover))
            self._sync_exclude_rects()

    def _on_show_original_toggled(self, on: bool) -> None:
        self.panel.set_style(show_original=bool(on))

    def _on_continuous_toggled(self, on: bool) -> None:
        self._continuous_overlay = bool(on)
        if on:
            self.panel.hide()
            self.overlay.set_click_through(True)
            if (
                self._screen_running
                and self._last_screen_lines
                and self._region is not None
            ):
                self.overlay.set_content(
                    self._region, list(self._last_screen_lines), self._last_screen_image
                )
            self.screen_status.setText(
                self._tr_dynamic(
                    "持续覆盖已开启" if self._screen_running else "持续覆盖：点“开始”后生效"
                )
            )
        else:
            self.overlay.clear()
            self.overlay.set_click_through(False)
            if self._screen_running and self._region is not None:
                self.panel.show_at_region(
                    self._region, cover=self.cb_screen_cover.isChecked()
                )
                self._sync_exclude_rects()

    def _exit_continuous(self) -> None:
        self._continuous_overlay = False
        self.overlay.clear()
        self.overlay.set_click_through(False)
        cb = getattr(self, "cb_continuous", None)
        if cb is not None and cb.isChecked():
            cb.blockSignals(True)
            cb.setChecked(False)
            cb.blockSignals(False)

    def _asr_wlc_planned(self) -> bool:
        """按当前下拉与系统能力判断这一轮是否会走 Windows 实时字幕。"""
        combo = getattr(self, "cb_asr", None)
        if combo is None:
            return False
        choice = combo.currentData() or "auto"
        if choice == "local":
            return False
        src = self.cb_source.currentData() if hasattr(self, "cb_source") else ""
        if choice == "auto" and src == "file":
            return False
        try:
            from app.engine.live_captions import live_captions_available

            return bool(live_captions_available())
        except Exception:  # noqa: BLE001
            return False

    def _update_asr_note(self) -> None:
        """语音识别下拉下方的提示：实时字幕需在 Windows 里先设好语言；文件/不支持时说明回退。"""
        lbl = getattr(self, "lbl_asr_note", None)
        if lbl is None:
            return
        combo = getattr(self, "cb_asr", None)
        choice = (combo.currentData() if combo is not None else "auto") or "auto"
        src = self.cb_source.currentData() if hasattr(self, "cb_source") else ""
        if choice == "local":
            lbl.setVisible(False)
            lbl.setText("")
            return
        try:
            from app.engine.live_captions import live_captions_available

            avail = bool(live_captions_available())
        except Exception:  # noqa: BLE001
            avail = False
        if src == "file":
            if choice == "live_captions":
                text = "Windows 实时字幕不能识别音频文件；请改选「本地流式 ASR」。"
            else:
                text = "音频文件使用本地流式 ASR（Windows 实时字幕只收听系统声音 / 麦克风）。"
        elif not avail:
            if choice == "live_captions":
                text = "Windows 实时字幕不可用（需要 Windows 11 22H2 及以上）；请改选「本地流式 ASR」。"
            else:
                text = "Windows 实时字幕不可用（需要 Windows 11 22H2 及以上）；自动模式将使用本地流式 ASR。"
        else:
            text = (
                "先在实时字幕设置里选与「源语言」一致的语言（Win+Ctrl+L）；音频由实时字幕决定（默认系统声音），"
                "本页音源 / 设备、电平与朗读不生效。"
            )
        lbl.setText(self._tr_dynamic(text))
        lbl.setToolTip(self.cb_asr.toolTip() if hasattr(self, "cb_asr") else "")
        lbl.setVisible(True)

    def _apply_asr_engine_ui(self) -> None:
        """ASR 引擎切换后联动提示与相关控件的可用状态（实时字幕下 TTS/S2TT/S2ST 不生效）。"""
        self._update_asr_note()
        wlc = self._asr_wlc_planned()
        running = bool(getattr(self, "_live_running", False))
        if hasattr(self, "cb_tts"):
            self.cb_tts.setEnabled(not running and not self.cb_s2st.currentData() and not wlc)
        if hasattr(self, "cb_speech"):
            self.cb_speech.setEnabled(not running and not wlc)
        if hasattr(self, "cb_s2st"):
            self.cb_s2st.setEnabled(not running and not wlc)

    def _on_asr_engine_changed(self, *_args) -> None:
        if getattr(self, "_applying_settings", False):
            return
        self._apply_asr_engine_ui()

    def _on_s2st_changed(self, *_args) -> None:
        """选了 S2ST 就停用本地 TTS，避免两路语音同时播放。"""
        s2st = bool(self.cb_s2st.currentData())
        self.cb_tts.setEnabled(not s2st and not self._asr_wlc_planned())
        if s2st:
            self.cb_tts.setChecked(False)
        self.cb_tts.setToolTip(
            self._tr_dynamic("已选择 B站 S2ST，语音由 S2ST 生成；本地 TTS 已停用") if s2st else ""
        )

    def _on_ui_preset_changed(self) -> None:
        key = self.cb_ui_preset.currentData()
        preset = UI_PRESETS.get(key or "")
        if not preset:
            return
        s = self.settings
        s.ui_preset = key
        s.subtitle.font_size = int(preset["sub_font"])
        s.subtitle.opacity = float(preset["sub_opacity"])
        s.subtitle.width = int(preset["sub_width"])
        s.subtitle.max_lines = int(preset["sub_lines"])
        s.subtitle.show_original = bool(preset["sub_show_original"])
        s.screen.font_size = int(preset["screen_font"])
        s.screen.opacity = float(preset["screen_opacity"])
        s.screen.show_original = bool(preset["screen_show_original"])
        self.apply_settings()
        self.log(f"界面预设：{self.cb_ui_preset.currentText()}")

    def toggle_subtitle(self) -> None:
        self.subtitle.toggle()
        self._sync_exclude_rects()
        self.btn_subtitle.setText(
            self._tr_dynamic("隐藏字幕窗" if self.subtitle.isVisible() else "显示字幕窗")
        )

    def _on_sub_click_toggled(self, checked: bool) -> None:
        self.settings.subtitle.click_through = bool(checked)
        self.subtitle.set_click_through(bool(checked))
        self.btn_sub_move.blockSignals(True)
        self.btn_sub_move.setChecked(not bool(checked))
        self.btn_sub_move.blockSignals(False)

    def _on_sub_move_toggled(self, on: bool) -> None:
        self.cb_sub_click.setChecked(not bool(on))
        if on and not getattr(self, "_applying_settings", False):
            self.subtitle.show_()
            self.btn_subtitle.setText("隐藏字幕窗")
            self.log("字幕可拖动：按住拖动，Ctrl+滚轮缩放，拖右下角调宽度，双击复位")

    def _on_subtitle_font_size(self, size: int) -> None:
        self.settings.subtitle.font_size = int(size)
        self.sb_sub_font.blockSignals(True)
        self.sb_sub_font.setValue(int(size))
        self.sb_sub_font.blockSignals(False)

    def _on_panel_font_size(self, size: int) -> None:
        self.settings.screen.font_size = int(size)

    # ==================================================================
    # 设置动作
    # ==================================================================
    def _preview_subtitle(self) -> None:
        self._push_subtitle_style()
        self.subtitle.clear()
        self.subtitle.add_line(
            "Welcome to the demo.", "欢迎使用同传小译字幕窗预览。"
        )
        self.subtitle.set_partial("这是一条实时识别中的示例文本")
        self.subtitle.show_()
        self.btn_subtitle.setText("隐藏字幕窗")
        self.log("字幕样式已应用到预览窗口")

    def _push_subtitle_style(self) -> None:
        self.subtitle.apply_style(
            font_size=self.sb_sub_font.value(),
            opacity=self.sb_sub_opacity.value(),
            position=self.cb_sub_pos.currentData() or "bottom",
            show_original=self.cb_sub_orig.isChecked(),
            max_lines=self.sb_sub_lines.value(),
            idle_hide_s=self.sb_sub_idle.value(),
            reduce_motion=bool(self.cb_reduce_motion.isChecked()),
        )
        self.subtitle.set_click_through(self.cb_sub_click.isChecked())

    def _on_reduce_motion_toggled(self, _checked: bool = False) -> None:
        try:
            self.subtitle.apply_style(
                reduce_motion=bool(self.cb_reduce_motion.isChecked())
            )
        except Exception:  # noqa: BLE001 - 旧版字幕窗不支持该参数时忽略
            pass

    # ------------------------------------------------------ 术语表 / 许可 / 诊断
    def _browse_glossary(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择术语表文件",
            self.le_glossary_path.text().strip() or "",
            "术语表 (*.tsv *.csv *.txt *.json);;所有文件 (*.*)",
        )
        if not path:
            return
        self.le_glossary_path.setText(path)
        self.cb_glossary_enabled.setChecked(True)
        self._apply_glossary_settings()

    def _apply_glossary_settings(self) -> bool:
        """把界面上的术语表设置立即应用到翻译器；返回是否成功。"""
        path = (self.le_glossary_path.text().strip() if hasattr(self, "le_glossary_path") else "")
        enabled = (
            self.cb_glossary_enabled.isChecked() if hasattr(self, "cb_glossary_enabled") else True
        )
        ok, msg = True, ""
        try:
            from app.engine import glossary as glossary_mod

            ok, msg = glossary_mod.configure(enabled, path or None)
        except Exception as exc:  # noqa: BLE001 - 模块缺失/文件损坏都只提示，不影响翻译
            ok, msg = False, f"术语表不可用：{exc}"
        label = getattr(self, "glossary_status", None)
        if label is not None:
            label.setText(self._tr_dynamic(msg or ""))
            label.setObjectName("ChipOk" if (ok and enabled and path) else "Hint")
            try:
                label.style().unpolish(label)
                label.style().polish(label)
            except Exception:  # noqa: BLE001
                pass
        return bool(ok)

    def _show_licenses(self) -> None:
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        parts: list[str] = []
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            try:
                parts.append((base / name).read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                parts.append(f"（未找到 {name}；仓库里有完整文本）")
        dlg = QDialog(self)
        dlg.setWindowTitle("许可与第三方声明")
        dlg.resize(760, 580)
        lay = QVBoxLayout(dlg)
        view = QPlainTextEdit(dlg)
        view.setReadOnly(True)
        view.setPlainText("\n\n".join(parts))
        lay.addWidget(view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        btn = QPushButton("关闭", dlg)
        btn.setObjectName("PrimaryBtn")
        btn.clicked.connect(dlg.accept)
        row.addWidget(btn)
        lay.addLayout(row)
        dlg.exec()

    def _show_changelog(self) -> None:
        """显示随程序附带的完整更新日志（CHANGELOG.md）。"""
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
        text = ""
        for cand in (base / "CHANGELOG.md", Path(__file__).resolve().parents[2] / "CHANGELOG.md"):
            try:
                if cand.is_file():
                    text = cand.read_text(encoding="utf-8")
                    break
            except Exception:  # noqa: BLE001
                continue
        dlg = QDialog(self)
        dlg.setWindowTitle("更新日志")
        dlg.resize(780, 600)
        lay = QVBoxLayout(dlg)
        view = QTextBrowser(dlg)
        view.setOpenExternalLinks(True)
        view.setMarkdown(text or "未找到 CHANGELOG.md；请到发布页查看更新说明。")
        lay.addWidget(view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        btn = QPushButton("关闭", dlg)
        btn.setObjectName("PrimaryBtn")
        btn.clicked.connect(dlg.accept)
        row.addWidget(btn)
        lay.addLayout(row)
        dlg.exec()

    # ------------------------------------------------------ 更新后显示更新内容
    def _show_update_notes(self, payload: dict) -> None:
        version = str(payload.get("version", "") or "")
        notes = str(payload.get("notes", "") or "").strip()
        dlg = QDialog(self)
        dlg.setWindowTitle(f"更新内容 · v{version}")
        dlg.resize(720, 560)
        dlg.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        lay = QVBoxLayout(dlg)
        title = QLabel(f"已更新到 v{version}，本次更新内容如下：", dlg)
        title.setObjectName("CardTitle")
        title.setWordWrap(True)
        lay.addWidget(title)
        view = QTextBrowser(dlg)
        view.setOpenExternalLinks(True)
        view.setMarkdown(notes or "（此版本没有附带的更新说明）")
        lay.addWidget(view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        btn = QPushButton("继续使用", dlg)
        btn.setObjectName("PrimaryBtn")
        btn.clicked.connect(dlg.accept)
        row.addWidget(btn)
        lay.addLayout(row)
        dlg.exec()

    def maybe_show_whats_new(self) -> None:
        """启动时调用：刚更新过（或上次版本不同）就显示本次更新日志，只显示一次。"""
        try:
            wiz = getattr(self, "_first_run_wizard", None)
            if wiz is not None and wiz.isVisible():
                return  # 首次向导关闭后会再次调用
            from app.whats_new import consume_whats_new

            first_run = bool(
                getattr(self, "_first_run_at_start", not bool(getattr(self.settings, "first_run_done", True)))
            )
            payload = consume_whats_new(VERSION, first_run=first_run)
        except Exception as exc:  # noqa: BLE001 - 更新日志失败不影响启动
            log.debug("读取更新日志失败: %s", exc)
            return
        if payload:
            self.log(f"更新日志：v{payload.get('version', '')}")
            self._show_update_notes(payload)

    def _export_diagnostics(self) -> None:
        """导出诊断包（版本 / 模型状态 / 显卡 / 日志尾部），用于反馈问题。"""
        try:
            from app import diagnostics

            fn = getattr(diagnostics, "write_diagnostics_zip", None)
            if not callable(fn):
                raise RuntimeError("诊断模块不可用")
            path = Path(fn())
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出诊断信息", f"导出失败：{exc}")
            self.log(f"导出诊断信息失败：{exc}")
            return
        self.log(f"诊断信息已导出：{path}")
        box = QMessageBox(self)
        box.setWindowTitle("导出诊断信息")
        box.setText(
            f"已导出到：\n{path}\n\n"
            "包含版本、模型状态、显卡信息与日志尾部，不含录音和字幕内容。"
        )
        btn_open = box.addButton("打开所在文件夹", QMessageBox.ButtonRole.ActionRole)
        box.addButton("确定", QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        if box.clickedButton() is btn_open:
            try:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------ 首次使用向导
    def _hotkey_lines_for_wizard(self) -> list[str]:
        lines: list[str] = []
        try:
            if self.hotkeys is not None:
                for item in self.hotkeys.describe():
                    action, label, spec, ok = item[0], item[1], item[2], item[3]
                    suffix = "" if ok else "（当前被占用，需改键）"
                    lines.append(f"{spec}    {label}{suffix}")
        except Exception:  # noqa: BLE001
            lines = []
        if not lines:
            try:
                from app.ui.hotkeys import ACTION_LABELS, DEFAULT_MAPPING

                lines = [
                    f"{spec}    {ACTION_LABELS.get(action, action)}"
                    for action, spec in DEFAULT_MAPPING.items()
                ]
            except Exception:  # noqa: BLE001
                lines = []
        return lines

    def maybe_show_first_run(self) -> None:
        """首次启动时弹出 3 步引导；已完成 / 跳过过则不再自动弹。"""
        if bool(getattr(self.settings, "first_run_done", False)):
            return
        if getattr(self, "_first_run_shown", False):
            return
        self._first_run_shown = True
        try:
            from app.ui.first_run import FirstRunWizard

            wiz = FirstRunWizard(self, model_status(), self._hotkey_lines_for_wizard())
            self._apply_language_now(wiz)
        except Exception as exc:  # noqa: BLE001 - 向导模块缺失不影响使用
            log.debug("首次使用向导不可用: %s", exc)
            return
        self._first_run_wizard = wiz
        wiz.open_models_requested.connect(lambda: self._on_first_run_open_models(wiz))
        wiz.start_live_requested.connect(lambda: self._on_first_run_start_live(wiz))
        wiz.finished_ok.connect(self._on_first_run_finished)
        try:
            wiz.show()
        except Exception:  # noqa: BLE001
            pass

    def _on_first_run_finished(self, _ok: bool) -> None:
        self.settings.first_run_done = True
        try:
            self.settings.save()
        except Exception:  # noqa: BLE001
            pass
        QTimer.singleShot(800, self.maybe_show_whats_new)

    def _on_first_run_open_models(self, wizard) -> None:
        self.settings.first_run_done = True
        try:
            self.settings.save()
        except Exception:  # noqa: BLE001
            pass
        try:
            wizard.hide()
        except Exception:  # noqa: BLE001
            pass
        self._switch_page(2)
        self.log("首次使用向导：已打开模型页")
        QTimer.singleShot(800, self.maybe_show_whats_new)

    def _on_first_run_start_live(self, wizard) -> None:
        self.settings.first_run_done = True
        try:
            self.settings.save()
        except Exception:  # noqa: BLE001
            pass
        try:
            wizard.hide()
        except Exception:  # noqa: BLE001
            pass
        self._switch_page(0)
        QTimer.singleShot(0, self.toggle_live)
        QTimer.singleShot(1200, self.maybe_show_whats_new)

    def _reopen_first_run(self) -> None:
        self.settings.first_run_done = False
        self._first_run_shown = False
        self._switch_page(3)
        self.maybe_show_first_run()

    def _reset_hotkeys(self) -> None:
        for action, field in self.hk_fields.items():
            field.setText(self._hk_defaults.get(action, ""))
        self._update_hotkey_status()

    def _reload_hotkeys(self) -> None:
        if self.hotkeys is None:
            self.hk_status.setText(self._tr_dynamic("热键未绑定（由主程序注册）"))
            return
        n = 0
        try:
            n = self.hotkeys.reload(self.hotkey_mapping())
        except Exception as exc:  # noqa: BLE001
            self.log(f"重新注册热键失败：{exc}")
        self.settings.hotkeys = self._collect_hotkeys()
        self.hk_status.setText(self._tr_dynamic(f"已注册 {n} 个热键"))
        # 用户主动改键后重新给一次提醒机会：如果还是冲突，横幅会再次出现
        self.settings.hotkey_banner_dismissed = False
        self._update_hotkey_status()

    def _collect_hotkeys(self):
        from app.config import HotkeySettings

        hk = HotkeySettings()
        for action, field in self.hk_fields.items():
            text = field.text().strip()
            if text and hasattr(hk, action):
                setattr(hk, action, text)
        return hk

    def _update_hotkey_status(self) -> None:
        if self.hotkeys is None:
            self.hk_status.setText(self._tr_dynamic("热键由主程序注册；保存后下次启动生效"))
            return
        try:
            desc = self.hotkeys.describe()
        except Exception:  # noqa: BLE001
            return
        ok = sum(1 for d in desc if d[3])
        fail = [d[1] for d in desc if not d[3]]
        text = f"已注册 {ok}/{len(desc)}"
        if fail:
            text += "；未注册：" + "、".join(fail)
        self.hk_status.setText(self._tr_dynamic(text))
        self._update_hotkey_banner()

    def _save_settings(self) -> None:
        s = self.settings
        s.live.source = self.cb_source.currentData() or "loopback"
        dev = self.cb_device.currentData()
        if dev is not None:
            s.live.device_id = dev
        s.live.src_lang = self.cb_src_lang.currentData() or "auto"
        s.live.tgt_lang = self.cb_tgt_lang.currentData() or "zh"
        s.live.tts = self.cb_tts.isChecked()
        s.live.refine = self.cb_refine.isChecked()
        s.live.speech_engine = self.cb_speech.currentData() or "local"
        s.live.asr_engine = self.cb_asr.currentData() or "auto"
        s.live.s2st_model = self.cb_s2st.currentData() or ""
        s.live.punctuation = bool(getattr(self, "cb_live_punct", None) is None or self.cb_live_punct.isChecked())
        s.live.pause_on_silence = bool(
            getattr(self, "cb_live_silence", None) is None or self.cb_live_silence.isChecked()
        )
        aw_hwnd, aw_pid, aw_title = self._selected_audio_window()
        s.live.audio_window_hwnd = aw_hwnd
        s.live.audio_window_pid = aw_pid
        s.live.audio_window_title = aw_title
        s.live.file_path = getattr(self, "_audio_file", "") or s.live.file_path

        s.screen.interval_s = float(self.sb_interval.value())
        s.screen.tgt_lang = self.cb_screen_tgt.currentData() or "zh"
        s.screen.cover = self.cb_screen_cover.isChecked()
        s.screen.show_original = self.cb_screen_orig.isChecked()
        s.screen.window_hwnd = self._capture_window_hwnd()
        s.screen.window_title = self._capture_window_title()
        s.screen.ocr_lang = (
            self.cb_ocr_lang.currentData() or "auto" if hasattr(self, "cb_ocr_lang") else "auto"
        )
        s.glossary_path = self.le_glossary_path.text().strip() if hasattr(self, "le_glossary_path") else ""
        s.glossary_enabled = bool(getattr(self, "cb_glossary_enabled", None) is None or self.cb_glossary_enabled.isChecked())
        s.history_enabled = bool(getattr(self, "cb_history_enabled", None) is None or self.cb_history_enabled.isChecked())
        s.history_keep = int(self.sb_history_keep.value()) if hasattr(self, "sb_history_keep") else 20
        s.reduce_motion = bool(getattr(self, "cb_reduce_motion", None) is not None and self.cb_reduce_motion.isChecked())
        s.live_mt_mode = self.cb_live_mt.currentData() or "quality"
        s.screen_mt_mode = self.cb_screen_mt.currentData() or "quality"

        s.subtitle.font_size = self.sb_sub_font.value()
        s.subtitle.opacity = float(self.sb_sub_opacity.value())
        s.subtitle.position = self.cb_sub_pos.currentData() or "bottom"
        s.subtitle.max_lines = self.sb_sub_lines.value()
        s.subtitle.idle_hide_s = float(self.sb_sub_idle.value())
        s.subtitle.show_original = self.cb_sub_orig.isChecked()
        s.ui_preset = self.cb_ui_preset.currentData() or "standard"
        s.auto_update = bool(self.cb_auto_update.isChecked())
        s.auto_install_update = bool(self.cb_auto_install.isChecked())
        s.update_channel = (
            self.cb_update_channel.currentData() if hasattr(self, "cb_update_channel") else None
        ) or "stable"
        old_language = str(getattr(s, "language", "system") or "system")
        if hasattr(self, "cb_language"):
            s.language = self.cb_language.currentData() or "system"
        s.theme = (
            self.cb_theme.currentData() if getattr(self, "cb_theme", None) else None
        ) or s.theme
        s.subtitle.click_through = bool(self.cb_sub_click.isChecked())
        custom = self.subtitle.custom_pos
        s.subtitle.pos = [custom.x(), custom.y()] if custom is not None else None
        s.subtitle.width = self.subtitle.style_width
        if custom is not None:
            s.subtitle.position = "custom"
        s.screen.panel_pos = (
            [self.panel.pos().x(), self.panel.pos().y()]
            if self.panel.manual_pos is not None
            else s.screen.panel_pos
        )
        s.screen.panel_size = (
            [self.panel.width(), self.panel.height()]
            if self.panel.manual_size is not None
            else None
        )

        s.hotkeys = self._collect_hotkeys()
        if self._region is not None:
            s.last_region = self._region.to_dict()

        try:
            s.save()
            self.settings_hint.setText(self._tr_dynamic("配置已保存"))
            self.log("配置已保存")
        except Exception as exc:  # noqa: BLE001
            self.settings_hint.setText(self._tr_dynamic(f"保存失败：{exc}"))
            self.log(f"配置保存失败：{exc}")
        self.apply_settings()
        if str(getattr(s, "language", "system") or "system") != old_language:
            self.settings_hint.setText(self._tr_dynamic("配置已保存；界面语言将在重启程序后生效"))
            self.log(f"界面语言已改为 {s.language}，重启程序后生效")
        if self.hotkeys is not None:
            try:
                self.hotkeys.reload(self.hotkey_mapping())
            except Exception as exc:  # noqa: BLE001
                self.log(f"热键重新注册失败：{exc}")
            self._update_hotkey_status()

    # ==================================================================
    # 其它
    # ==================================================================
    def _switch_page(self, index: int) -> None:
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            self._nav_buttons[index].setChecked(True)
            self._update_nav_hint()
            self._sync_log_margins()
            if index == 2:  # 模型页
                self._refresh_model_page()

    def _update_nav_hint(self) -> None:
        # 固定显示全局热键，不随页面轮换：同一位置的内容每次切换都变反而找不到
        self._nav_hint.setText(
            self._tr_dynamic("全局热键\nL 同传 · S 框选\nT 单次 · P 面板\nH 字幕 · Q 退出")
        )

    def _toggle_log(self, on: bool) -> None:
        self._log_wrap.setVisible(on)
        self.log_view.setVisible(on)
        self._btn_log.setText(self._tr_dynamic("日志 ▾" if on else "日志"))
        self._sync_log_margins()

    def _sync_log_margins(self, *_args) -> None:
        """日志卡与页面卡片共用左右栅格：右侧让出当前页滚动条占掉的宽度。"""
        wrap = getattr(self, "_log_wrap", None)
        if wrap is None:
            return
        area = self.stack.widget(self.stack.currentIndex())
        # 滚动条范围变化的瞬间 viewport 宽度还没更新，延后一轮事件循环再量
        QTimer.singleShot(0, lambda: self._apply_log_margins(area))

    def _apply_log_margins(self, area) -> None:
        wrap = getattr(self, "_log_wrap", None)
        if wrap is None or area is not self.stack.widget(self.stack.currentIndex()):
            return
        extra = max(0, area.width() - area.viewport().width())
        lay = wrap.layout()
        m = lay.contentsMargins()
        if m.right() != 28 + extra:
            lay.setContentsMargins(28, m.top(), 28 + extra, m.bottom())

    def _update_title_state(self) -> None:
        if self._live_running and self._screen_running:
            self._title_state.setText(self._tr_dynamic("同传 + 屏幕翻译"))
            color = theme.SUCCESS
        elif self._live_running:
            self._title_state.setText(self._tr_dynamic("同传中"))
            color = theme.SUCCESS
        elif self._screen_running:
            self._title_state.setText(self._tr_dynamic("屏幕翻译中"))
            color = theme.SUCCESS  # “运行中”统一用绿色，不按功能换色
        else:
            self._title_state.setText(self._tr_dynamic("空闲"))
            color = theme.MUTED
        self._title_state.setStyleSheet(f"color: {color}; font-size: 12px;")
        self._set_dot_color(self._status_dot, color)
        self._set_dot_color(getattr(self, "_live_dot", None), color)
        self._set_dot_color(
            getattr(self, "_screen_dot", None),
            theme.SUCCESS if self._screen_running else theme.MUTED,
        )

    def _set_badge_style(self, object_name: str) -> None:
        """兼容旧接口：标题状态文本不再使用底色徽标。"""
        return

    @staticmethod
    def _set_dot_color(dot: QLabel | None, color: str) -> None:
        if dot is not None:
            dot.setStyleSheet(f"color: {color};")

    # ==================================================================
    # 主题
    # ==================================================================
    def _on_theme_combo(self, _index: int = 0) -> None:
        key = self.cb_theme.currentData()
        if key:
            self._set_theme(str(key))

    def _set_theme(self, key: str) -> None:
        """切换界面主题：system / light / dark / 国风配色 / 高对比度（兼容旧的 blue / white 键）。"""
        key = {"blue": "dark", "white": "light"}.get(key, key)
        valid = {k for k, _label in theme.THEME_CHOICES}
        if key not in valid:
            key = theme.DEFAULT_THEME
        resolved = theme.resolve_name(key)
        changed = resolved != theme.theme_name() or key != theme.theme_choice()
        self.settings.theme = key

        app = QApplication.instance()
        if app is not None and (changed or not getattr(app, "_simul_theme_font", None)):
            theme.apply(app, key)

        # 标题栏主题菜单：勾选当前项
        for menu_key, act in getattr(self, "_theme_actions", {}).items():
            try:
                act.setChecked(menu_key == key)
            except Exception:  # noqa: BLE001
                pass

        # 设置页下拉（防递归）
        combo = getattr(self, "cb_theme", None)
        if combo is not None:
            combo.blockSignals(True)
            self._select_data(combo, key)
            combo.blockSignals(False)

        self._refresh_nav_icons()
        self._refresh_table_colors()
        self._update_title_state()
        try:
            from app.ui import win_effects

            win_effects.set_dark_mode(win_effects.hwnd_of(self), theme.theme().dark)
        except Exception:  # noqa: BLE001
            pass
        if changed and self._theme_ready and hasattr(self, "log_view"):
            label = theme.THEMES[resolved].label
            self.log(f"已切换主题：{label}")

    def _refresh_nav_icons(self) -> None:
        """按选中态给三个导航按钮换图标颜色（未选中 MUTED / 选中 PRIMARY）。"""
        kinds = ("mic", "display", "box", "sliders")
        for kind, btn in zip(kinds, getattr(self, "_nav_buttons", [])):
            color = theme.PRIMARY if btn.isChecked() else theme.MUTED
            btn.setIcon(_make_nav_icon(kind, color))

    def _refresh_table_colors(self) -> None:
        """主题切换后刷新已有表格行的前景色（原文灰、译文亮、时间/延迟灰）。"""
        mut, txt = theme.MUTED, theme.TEXT
        plans = (
            (getattr(self, "live_table", None), (mut, mut, txt, mut)),
            (getattr(self, "screen_table", None), (mut, txt)),
        )
        for table, colors in plans:
            if table is None:
                continue
            for row in range(table.rowCount()):
                for col, color in enumerate(colors):
                    item = table.item(row, col)
                    if item is not None:
                        item.setForeground(QBrush(QColor(color)))

    def _update_metrics(self) -> None:
        # 运行时长
        if self._live_running and self._live_started_at:
            elapsed = max(0.0, time.monotonic() - self._live_started_at)
            h, rem = divmod(int(elapsed), 3600)
            m, sec = divmod(rem, 60)
            self.lbl_runtime.setText(f"{h:02d}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}")
        else:
            self.lbl_runtime.setText("00:00")
        self.lbl_count.setText(str(self._translated_count))

        if self._latencies:
            avg = sum(self._latencies) / len(self._latencies)
            self.lbl_latency.setText(f"{avg * 1000:.0f} ms")
            self._latency_label.setText(self._tr_dynamic(f"延迟  {avg * 1000:.0f} ms"))
        else:
            self.lbl_latency.setText("—")
            self._latency_label.setText(self._tr_dynamic("延迟  —"))

        rtf = self._rtf_value()
        self.lbl_rtf.setText(f"{rtf:.2f}" if rtf is not None else "—")

    def _rtf_value(self) -> float | None:
        ctrl = self.live
        if ctrl is None:
            return None
        for attr in ("rtf", "RTF"):
            v = getattr(ctrl, attr, None)
            if isinstance(v, (int, float)):
                return float(v)
        stats = getattr(ctrl, "stats", None)
        if callable(stats):
            try:
                stats = stats()
            except Exception:  # noqa: BLE001 - 控制器状态读取失败不影响指标
                stats = None
        if isinstance(stats, dict):
            v = stats.get("rtf")
            if isinstance(v, (int, float)):
                return float(v)
        return None

    def _tick(self) -> None:
        self._update_metrics()
        now = time.monotonic()
        if now - getattr(self, "_last_model_poll", 0.0) >= 1.0:
            self._last_model_poll = now
            self._refresh_model_states()

    def _on_source_changed(self, *args) -> None:
        source = self.cb_source.currentData()
        self.btn_file.setVisible(source == "file")
        is_window = source == "window"
        self.cb_device.setEnabled(source not in ("file", "window"))
        if hasattr(self, "_device_row"):
            self._device_row.setVisible(not is_window)
            self._audio_window_row.setVisible(is_window)
            self.lbl_device.setText(self._tr_dynamic("音频窗口" if is_window else "设备"))
        if is_window and hasattr(self, "cb_audio_window"):
            self._refresh_audio_windows()
        self._fill_devices()
        if hasattr(self, "cb_asr"):
            self._apply_asr_engine_ui()

    # ------------------------------------------------------ 窗口声音（按窗口抓取音频）
    def _selected_audio_window(self) -> tuple[int, int, str]:
        """当前下拉选中的窗口 → (hwnd, pid, title)；不管当前音源是什么。"""
        combo = getattr(self, "cb_audio_window", None)
        if combo is None:
            return (
                int(getattr(self.settings.live, "audio_window_hwnd", 0) or 0),
                int(getattr(self.settings.live, "audio_window_pid", 0) or 0),
                str(getattr(self.settings.live, "audio_window_title", "") or ""),
            )
        try:
            hwnd = int(combo.currentData() or 0)
        except (TypeError, ValueError):
            hwnd = 0
        if not hwnd:
            return 0, 0, ""
        pids = getattr(self, "_audio_win_pids", {}) or {}
        pid, title = pids.get(
            hwnd,
            (
                int(getattr(self.settings.live, "audio_window_pid", 0) or 0),
                str(getattr(self.settings.live, "audio_window_title", "") or combo.currentText()),
            ),
        )
        if not title:
            title = combo.currentText()
        return hwnd, int(pid or 0), str(title)

    def _audio_window_info(self) -> tuple[int, int, str]:
        """当前音源是「窗口声音」时返回 (hwnd, pid, title)，否则 (0, 0, "")。"""
        if self.cb_source.currentData() != "window":
            return 0, 0, ""
        return self._selected_audio_window()

    def _refresh_audio_windows(self, select_hwnd: int | None = None) -> None:
        """重新枚举可抓取声音的窗口；保留/恢复上次选择，窗口消失时清空选择。"""
        combo = getattr(self, "cb_audio_window", None)
        if combo is None:
            return
        wins: list = []
        try:
            from app.engine.window_capture import list_windows

            wins = list(list_windows(exclude_pids={os.getpid()}))
        except Exception as exc:  # noqa: BLE001 - 枚举失败时只保留占位项
            log.debug("枚举音频窗口失败: %s", exc)
            wins = []
        if select_hwnd is None:
            select_hwnd = int(combo.currentData() or 0) or int(
                getattr(self.settings.live, "audio_window_hwnd", 0) or 0
            )
        remembered = int(getattr(self.settings.live, "audio_window_hwnd", 0) or 0)
        pids: dict[int, tuple[int, str]] = {}
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("选择要抓取声音的窗口…", 0)
        for w in wins:
            try:
                hwnd = int(getattr(w, "hwnd", 0) or 0)
                pid = int(getattr(w, "pid", 0) or 0)
                title = str(getattr(w, "title", "") or "").strip()
                proc = str(getattr(w, "process", "") or "").strip()
            except Exception:  # noqa: BLE001
                continue
            if not hwnd or not pid or not title:
                continue
            label = f"{title}（{proc}）" if proc else title
            combo.addItem(label[:80], hwnd)
            pids[hwnd] = (pid, title)
        self._audio_win_pids = pids
        idx = combo.findData(int(select_hwnd or 0)) if select_hwnd else -1
        if select_hwnd and idx < 0:
            combo.setCurrentIndex(0)
            self.settings.live.audio_window_hwnd = 0
            self.settings.live.audio_window_pid = 0
            self.settings.live.audio_window_title = ""
            if remembered:
                self.log("之前选择的窗口声音来源已关闭，请重新选择窗口")
        else:
            combo.setCurrentIndex(idx if idx >= 0 else 0)
            if combo.currentData():
                pid, title = pids.get(int(combo.currentData()), (0, combo.currentText()))
                self.settings.live.audio_window_hwnd = int(combo.currentData())
                self.settings.live.audio_window_pid = int(pid or 0)
                self.settings.live.audio_window_title = str(title)
        combo.blockSignals(False)
        self._sync_audio_window_tooltip()

    def _on_audio_window_selected(self, _index: int = 0) -> None:
        if self._applying_settings or not hasattr(self, "cb_audio_window"):
            return
        combo = self.cb_audio_window
        try:
            hwnd = int(combo.currentData() or 0)
        except (TypeError, ValueError):
            hwnd = 0
        if hwnd:
            alive = True
            try:
                from app.engine.window_capture import is_window

                alive = bool(is_window(hwnd))
            except Exception:  # noqa: BLE001
                alive = True
            if not alive:
                combo.blockSignals(True)
                combo.setCurrentIndex(0)
                combo.blockSignals(False)
                self.settings.live.audio_window_hwnd = 0
                self.settings.live.audio_window_pid = 0
                self.settings.live.audio_window_title = ""
                self.log("所选窗口已关闭，请重新选择窗口声音来源")
                self._sync_audio_window_tooltip()
                return
            pid, title = (getattr(self, "_audio_win_pids", {}) or {}).get(
                hwnd, (0, str(combo.currentText()))
            )
            self.settings.live.audio_window_hwnd = hwnd
            self.settings.live.audio_window_pid = int(pid or 0)
            self.settings.live.audio_window_title = str(title)
            self.log(f"窗口声音：{title}")
        else:
            self.settings.live.audio_window_hwnd = 0
            self.settings.live.audio_window_pid = 0
            self.settings.live.audio_window_title = ""
        self._sync_audio_window_tooltip()

    def _sync_audio_window_tooltip(self) -> None:
        combo = getattr(self, "cb_audio_window", None)
        if combo is None:
            return
        base = (
            "选择要抓取声音的窗口：只捕获该窗口所在进程播放的声音（浏览器/播放器/会议软件）；"
            "若系统不支持进程回环，自动回退到该窗口所在的播放设备"
        )
        if combo.currentData():
            combo.setToolTip(f"{combo.currentText()}\n{base}")
        else:
            combo.setToolTip(base)

    def _choose_audio_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择音频文件", "", "音频文件 (*.wav *.flac *.mp3 *.m4a);;所有文件 (*.*)"
        )
        if path:
            self._audio_file = path
            self.btn_file.setText(Path(path).name)
            self.btn_file.setToolTip(path)
            self.log(f"已选择音频文件：{path}")

    def _fill_devices(self, force: bool = False, select_id: str = "") -> None:
        source = self.cb_source.currentData() or "loopback"
        current = select_id or (self.cb_device.currentData() or "")
        devices: list = []
        if source not in ("file", "window"):
            devices = self._load_devices()
        self.cb_device.blockSignals(True)
        self.cb_device.clear()
        want_loopback = source == "loopback"
        shown = []
        for dev in devices:
            try:
                if bool(getattr(dev, "is_loopback", False)) != want_loopback:
                    continue
                label = dev.label() if hasattr(dev, "label") else str(getattr(dev, "name", dev))
                self.cb_device.addItem(label, getattr(dev, "id", ""))
                shown.append(dev)
            except Exception:  # noqa: BLE001
                continue
        if not shown:
            fallback = "默认系统声音" if want_loopback else "默认麦克风"
            self.cb_device.addItem(f"{fallback}（自动）", "")
        self.cb_device.blockSignals(False)
        if current:
            self._select_data(self.cb_device, current)

    def _load_devices(self) -> list:
        try:
            from app.engine.audio import list_devices

            try:
                return list(list_devices(include_loopback=True))
            except TypeError:
                return list(list_devices())
        except Exception as exc:  # noqa: BLE001 - 引擎未就绪时给出空列表
            self.log(f"枚举音频设备失败：{exc}")
            return []

    def _load_languages(self) -> list[tuple[str, str]]:
        try:
            from app.engine.lang import SUPPORTED, display_name

            codes = list(SUPPORTED.keys()) if isinstance(SUPPORTED, dict) else list(SUPPORTED)
            items: list[tuple[str, str]] = [("auto", "自动检测")]
            for code in codes:
                code = str(code)
                if code == "auto":
                    continue
                try:
                    name = str(display_name(code))
                except Exception:  # noqa: BLE001
                    name = code
                items.append((code, name or code))
            return items
        except Exception:  # noqa: BLE001 - 语言模块未就绪时用内置表
            return list(FALLBACK_LANGS)

    def _populate_language_combos(self) -> None:
        langs = self._load_languages()
        keep_src = self.cb_src_lang.currentData() if self.cb_src_lang.count() else None
        keep_tgt = self.cb_tgt_lang.currentData() if self.cb_tgt_lang.count() else None
        keep_screen = (
            self.cb_screen_tgt.currentData() if self.cb_screen_tgt.count() else None
        )
        for combo in (self.cb_src_lang, self.cb_tgt_lang, self.cb_screen_tgt):
            combo.blockSignals(True)
            combo.clear()
            for code, name in langs:
                if combo is not self.cb_src_lang and code == "auto":
                    continue
                combo.addItem(name, code)
            combo.blockSignals(False)
        if keep_src:
            self._select_data(self.cb_src_lang, keep_src)
        if keep_tgt:
            self._select_data(self.cb_tgt_lang, keep_tgt)
        if keep_screen:
            self._select_data(self.cb_screen_tgt, keep_screen)

    @staticmethod
    def _select_data(combo: QComboBox, value) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _change_models_dir(self) -> None:
        """选择新的模型目录：校验 ASCII/可写，可选迁移现有模型。"""
        from app.engine import model_cache

        current = Path(app_config.MODELS_DIR)
        picked = QFileDialog.getExistingDirectory(
            self, "选择模型存储目录", str(current)
        )
        if not picked:
            return
        target = Path(picked).resolve()
        if target == current:
            return
        if not app_config.models_dir_is_ascii(target):
            QMessageBox.warning(
                self,
                "目录不可用",
                "模型目录必须是纯 ASCII 路径（不能包含中文、空格以外的特殊字符或 emoji）。\n"
                "部分 C++ 推理库对非 ASCII 路径会直接报错。\n\n"
                "例如：D:\\SimulTranslate\\models",
            )
            return
        try:
            target.mkdir(parents=True, exist_ok=True)
            probe = target / ".simul_write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "目录不可写", f"无法写入 {target}：\n{exc}")
            return

        existing = []
        if current.exists():
            existing = [p for p in current.iterdir()]
        size = 0
        for p in existing:
            try:
                size += sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else p.stat().st_size
            except OSError:
                pass
        move = False
        if existing:
            text = (
                f"当前目录有 {len(existing)} 项模型文件（{size / 1024 ** 3:.2f} GB）。\n\n"
                f"新目录：{target}\n\n"
                "要不要把现有模型一起移动过去？（移动大文件需要一些时间，期间请勿关闭程序）"
            )
            box = QMessageBox(self)
            box.setWindowTitle("更改模型目录")
            box.setText(text)
            b_move = box.addButton("移动并切换", QMessageBox.ButtonRole.AcceptRole)
            b_keep = box.addButton("只切换目录", QMessageBox.ButtonRole.ActionRole)
            box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is b_move:
                move = True
            elif box.clickedButton() is not b_keep:
                return

        if move:
            self._move_models(current, target)

        self.settings.models_dir = str(target)
        try:
            self.settings.save()
        except Exception:  # noqa: BLE001
            pass
        app_config.set_models_dir(target)
        model_cache.refresh_states()
        self._reset_model_downloader()
        self._refresh_model_page()
        self.model_dir_label.setText(str(target))
        if hasattr(self, "model_path_label"):
            self.model_path_label.setText(str(target))
        self._set_model_hint(
            "模型目录已切换到 " + str(target) + "，重启程序后翻译/识别会使用新目录。"
        )
        self._refresh_model_states(force=True)
        self.log(f"模型目录已切换：{target}")

    def _reset_model_downloader(self) -> None:
        """目录变了，下载器要重建（它缓存了 models_dir）。"""
        old = getattr(self, "_model_downloader", None)
        if old is not None:
            try:
                old.cancel()
            except Exception:  # noqa: BLE001
                pass
        self._model_downloader = None

    def _move_models(self, src: Path, dst: Path) -> None:
        import shutil

        entries = [p for p in src.iterdir()] if src.exists() else []
        if not entries:
            return
        dlg = QProgressDialog("正在移动模型…", "", 0, len(entries), self)
        dlg.setWindowTitle("移动模型")
        dlg.setCancelButton(None)
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.setMinimumDuration(0)
        dlg.setValue(0)
        errors: list[str] = []
        for i, entry in enumerate(entries):
            dlg.setLabelText(f"正在移动：{entry.name}")
            QApplication.processEvents()
            target = dst / entry.name
            try:
                if target.exists():
                    continue
                shutil.move(str(entry), str(target))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{entry.name}: {exc}")
            dlg.setValue(i + 1)
        dlg.close()
        dlg.deleteLater()
        if errors:
            QMessageBox.warning(
                self,
                "部分文件未移动",
                "以下文件移动失败（可能正被占用）：\n\n" + "\n".join(errors[:8]),
            )

    def _open_models_dir(self) -> None:
        path = Path(app_config.MODELS_DIR)
        try:
            path.mkdir(parents=True, exist_ok=True)
        except Exception:  # noqa: BLE001
            pass
        opened = False
        try:
            opened = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except Exception:  # noqa: BLE001
            opened = False
        if not opened and os.name == "nt":
            try:
                os.startfile(str(path))  # type: ignore[attr-defined]
                opened = True
            except Exception as exc:  # noqa: BLE001
                self.log(f"打开模型目录失败：{exc}")
        self.log(f"打开模型目录：{path}")

    def _center_on_screen(self) -> None:
        scr = QGuiApplication.primaryScreen()
        if scr is None:
            return
        g = scr.availableGeometry()
        self.move(g.center() - self.rect().center() + QPoint(0, 0))

    def _init_tray(self) -> None:
        """托盘为可选项；不可用时静默跳过（关闭即退出）。"""
        try:
            from PySide6.QtWidgets import QSystemTrayIcon

            if not QSystemTrayIcon.isSystemTrayAvailable():
                return
            tray_icon: QIcon | None = None
            try:
                base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2]))
                ico_path = base / "assets" / "app.ico"
                if ico_path.exists():
                    maybe = QIcon(str(ico_path))
                    if not maybe.isNull():
                        tray_icon = maybe
            except Exception:  # noqa: BLE001 - 图标读取失败时用自绘兜底
                tray_icon = None
            if tray_icon is None:
                pm = QPixmap(32, 32)
                pm.fill(Qt.GlobalColor.transparent)
                painter = QPainter(pm)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                painter.setBrush(QColor(theme.PRIMARY))
                painter.setPen(Qt.PenStyle.NoPen)
                painter.drawRoundedRect(0, 0, 32, 32, 8, 8)
                painter.setPen(QColor("#0b1220"))
                f = QFont(theme.font_family())
                f.setPixelSize(19)
                f.setBold(True)
                painter.setFont(f)
                painter.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "译")
                painter.end()
                tray_icon = QIcon(pm)
            tray = QSystemTrayIcon(tray_icon, self)
            from PySide6.QtWidgets import QMenu

            menu = QMenu(self)
            menu.addAction("显示主窗口", self._restore_from_tray)
            menu.addAction("开始 / 停止同传", self.toggle_live)
            menu.addAction("开始 / 停止屏幕翻译", self._toggle_screen_from_tray)
            menu.addAction("显示/隐藏字幕", self.toggle_subtitle)
            menu.addAction("显示/隐藏悬浮面板", self.toggle_panel)
            menu.addAction("屏幕翻译一次", self.screen_once)
            menu.addSeparator()
            menu.addAction("退出", self._quit_app)
            self._apply_language_now(menu)
            tray.setContextMenu(menu)
            tray.setToolTip(APP_NAME_CN)
            tray.activated.connect(
                lambda reason: self._restore_from_tray()
                if reason == QSystemTrayIcon.ActivationReason.Trigger
                else None
            )
            tray.show()
            self._tray = tray
            self.cb_close_tray.setVisible(True)
        except Exception as exc:  # noqa: BLE001 - 托盘不可用不影响主功能
            log.debug("托盘不可用: %s", exc)
            self._tray = None

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def on_external_show(self) -> None:
        """第二个实例唤起 / 托盘双击：把主窗口还原并置前。"""
        try:
            if self.isMinimized():
                self.showNormal()
            self.show()
            self.raise_()
            self.activateWindow()
        except Exception as exc:  # noqa: BLE001
            log.debug("还原主窗口失败: %s", exc)

    def _toggle_screen_from_tray(self) -> None:
        if self._screen_running:
            self._on_stop_screen()
        else:
            self._on_start_screen()

    def _quit_app(self) -> None:
        self._force_quit = True
        self.close()

    def is_live_running(self) -> bool:
        return self._live_running

    def is_screen_running(self) -> bool:
        return self._screen_running

    # ---------------------------------------------------------- 原生窗口效果
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not getattr(self, "_native_ready", False):
            self._native_ready = True
            QTimer.singleShot(0, self._apply_native_effects)
        if not getattr(self, "_initial_focus_set", False):
            self._initial_focus_set = True
            QTimer.singleShot(0, self._apply_initial_focus)

    def _apply_initial_focus(self) -> None:
        """启动时把键盘焦点给主操作，而不是标题栏第一个图标（避免一开窗就有焦点环）。"""
        try:
            focus = QApplication.focusWidget()
            if focus is None or focus is self._btn_theme or isinstance(focus, _WinBtn):
                self.btn_start_live.setFocus(Qt.FocusReason.OtherFocusReason)
        except Exception:  # noqa: BLE001 - 焦点设置失败不影响功能
            pass

    def _apply_native_effects(self) -> None:
        """Win11：圆角 + 深色标题栏。

        Mica 材质实测会被壁纸细节干扰（导航栏半透明会透出桌面），这里默认
        只用纯色 Fluent 底色，保留 ``theme.set_mica()`` 供以后做开关。
        """
        try:
            from app.ui import win_effects

            win_effects.polish_window(self, dark=theme.theme().dark, backdrop=False)
        except Exception:  # noqa: BLE001 - 原生效果失败不影响界面
            log.debug("原生窗口效果不可用", exc_info=True)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and hasattr(self, "_btn_max"):
            self._btn_max.set_kind("restore" if self.isMaximized() else "max")

    # ---------------------------------------------------------- 事件
    def closeEvent(self, event) -> None:  # noqa: N802
        if (
            self._tray is not None
            and self.cb_close_tray.isChecked()
            and not getattr(self, "_force_quit", False)
        ):
            event.ignore()
            self.hide()
            self.log("已最小化到托盘")
            return
        for fn in (self._save_settings_quietly, self._stop_controllers_quietly):
            try:
                fn()
            except Exception:  # noqa: BLE001
                pass
        for mode in ("live", "screen"):
            try:
                self._finish_session(mode)
            except Exception:  # noqa: BLE001
                pass
        self._restore_resize_hook()
        try:
            self.subtitle.hide_()
            self.panel.close_panel()
            self.overlay.hide()
            self.reader.close()
        except Exception:  # noqa: BLE001
            pass
        if self._tray is not None:
            try:
                self._tray.hide()
            except Exception:  # noqa: BLE001
                pass
        event.accept()

    def _save_settings_quietly(self) -> None:
        """退出前落盘，避免用户调过的字号/热键丢失（lead 要求）。"""
        if not getattr(self, "_save_on_close", True):
            return
        try:
            self._save_settings()
        except Exception as exc:  # noqa: BLE001
            log.debug("退出保存配置失败: %s", exc)

    def _stop_controllers_quietly(self) -> None:
        for ctrl in (self.live, self.screen):
            if ctrl is None:
                continue
            try:
                if bool(getattr(ctrl, "is_running", False)):
                    ctrl.stop()
            except Exception as exc:  # noqa: BLE001
                log.debug("停止控制器失败: %s", exc)


__all__ = ["MainWindow", "FALLBACK_LANGS"]
