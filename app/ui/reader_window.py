"""整页阅读窗口：把框选区域的 OCR 段落按原文顺序排成干净的双语/译文文章。

与悬浮面板的区别：
- 面板贴边显示、只显示最近几行，适合字幕/小区域；
- 阅读窗口按段落保留完整文章，可滚动、调字号、切换双语/仅译文、复制、刷新。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.models import ScreenRegion, TranslatedLine
from app.ui import theme


class _Paragraph(QWidget):
    def __init__(self, line: TranslatedLine, heading: bool, parent=None) -> None:
        super().__init__(parent)
        self._line = line
        self._heading = heading
        self._font_px = 19
        self._show_source = True
        self._src = ""
        self._dst = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)
        self.src_label = QLabel(self)
        self.src_label.setObjectName("ReaderSrc")
        self.src_label.setWordWrap(True)
        self.src_label.setTextFormat(Qt.TextFormat.RichText)
        self.src_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.dst_label = QLabel(self)
        self.dst_label.setObjectName("ReaderHeading" if heading else "ReaderPara")
        self.dst_label.setWordWrap(True)
        self.dst_label.setTextFormat(Qt.TextFormat.RichText)
        self.dst_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.dst_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        lay.addWidget(self.src_label)
        lay.addWidget(self.dst_label)
        self.set_line(line)

    def set_line(self, line: TranslatedLine) -> None:
        self._line = line
        self._src = (line.src or "").strip()
        self._dst = (line.dst or line.src or "").strip()
        self._heading = _is_heading(line)
        self.dst_label.setObjectName("ReaderHeading" if self._heading else "ReaderPara")
        self.dst_label.style().unpolish(self.dst_label)
        self.dst_label.style().polish(self.dst_label)
        self._render()

    def apply_style(self, font_px: int, show_source: bool) -> None:
        self._font_px = int(font_px)
        self._show_source = bool(show_source)
        self._render()

    def _render(self) -> None:
        src_px = max(11, int(self._font_px * 0.66))
        dst_px = int(self._font_px * (1.25 if self._heading else 1.0))
        for label, px, bold in (
            (self.src_label, src_px, False),
            (self.dst_label, dst_px, self._heading),
        ):
            f = QFont(theme.font_family())
            f.setPixelSize(px)
            f.setBold(bold)
            label.setFont(f)
        self.src_label.setText(_rich(self._src, 1.6, src_px, False, theme.MUTED))
        self.dst_label.setText(_rich(self._dst, 1.72, dst_px, self._heading, theme.TEXT))
        self.src_label.setVisible(bool(self._show_source and self._src))


def _rich(text: str, line_height: float, px: int, bold: bool = False, color: str = "") -> str:
    """把纯文本包成富文本。

    QLabel 的 QSS 没有 line-height，且富文本用的是 QTextDocument 自己的字号，
    所以行高、字号、颜色都写进 HTML。
    """
    from html import escape

    body = escape(text or "").replace("\n", "<br>")
    css = f"line-height:{int(line_height * 100)}%;font-size:{px}px;"
    if bold:
        css += "font-weight:600;"
    if color:
        css += f"color:{color};"
    return f'<div style="{css}">{body}</div>'


def _is_heading(line: TranslatedLine) -> bool:
    text = (line.dst or line.src or "").strip()
    if not text or len(text) > 70:
        return False
    return not any(ch in text for ch in "。！？.!?；;")


class ReaderWindow(QWidget):
    """整页阅读：段落化显示翻译结果。"""

    refreshRequested = Signal()
    overlayRequested = Signal()
    closed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("同传小译 · 整页翻译")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Window
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.resize(780, 840)
        self._lines: list[TranslatedLine] = []
        self._font_px = 19
        self._show_source = True
        self._drag_pos: QPoint | None = None
        self._build_ui()
        self.apply_theme()
        theme.on_changed(self._on_theme_changed)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        """按住标题栏区域拖动窗口（无边框窗口没有系统标题栏）。"""
        if event.button() == Qt.MouseButton.LeftButton and event.position().y() <= 52:
            handle = self.windowHandle()
            if handle is not None and hasattr(handle, "startSystemMove"):
                try:
                    if handle.startSystemMove():
                        event.accept()
                        return
                except Exception:  # noqa: BLE001
                    pass
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def _on_theme_changed(self, _name: str = "") -> None:
        self.apply_theme()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        root = QFrame(self)
        root.setObjectName("ReaderRoot")
        outer.addWidget(root)
        root_lay = QVBoxLayout(root)
        root_lay.setContentsMargins(0, 0, 0, 0)
        root_lay.setSpacing(0)

        header = QFrame(root)
        header.setObjectName("ReaderHeader")
        header.setFixedHeight(52)
        head = QHBoxLayout(header)
        head.setContentsMargins(20, 0, 8, 0)
        head.setSpacing(6)

        def _sep() -> QFrame:
            line = QFrame(header)
            line.setFixedSize(1, 16)
            line.setStyleSheet(f"background: {theme.rgba(theme.TEXT, 0.10)};")
            return line

        title = QLabel("整页翻译", header)
        title.setObjectName("ReaderTitle")
        head.addWidget(title)
        self.meta = QLabel("等待识别…", header)
        self.meta.setObjectName("ReaderMeta")
        head.addWidget(self.meta)
        head.addStretch(1)

        self.btn_refresh = QPushButton("重新识别", header)
        self.btn_refresh.setObjectName("GhostBtn")
        self.btn_refresh.setFixedHeight(28)
        self.btn_refresh.clicked.connect(self.refreshRequested.emit)
        head.addWidget(self.btn_refresh)

        head.addWidget(_sep())

        self.btn_source = QPushButton("双语", header)
        self.btn_source.setObjectName("GhostBtn")
        self.btn_source.setCheckable(True)
        self.btn_source.setChecked(True)
        self.btn_source.setFixedHeight(28)
        self.btn_source.toggled.connect(self._on_source_toggled)
        head.addWidget(self.btn_source)

        self.btn_small = QPushButton("A−", header)
        self.btn_small.setObjectName("SmallBtn")
        self.btn_small.setFixedSize(36, 28)
        self.btn_small.clicked.connect(lambda: self._change_font(-2))
        head.addWidget(self.btn_small)
        self.btn_big = QPushButton("A+", header)
        self.btn_big.setObjectName("SmallBtn")
        self.btn_big.setFixedSize(36, 28)
        self.btn_big.clicked.connect(lambda: self._change_font(2))
        head.addWidget(self.btn_big)

        head.addWidget(_sep())

        self.btn_copy = QPushButton("复制译文", header)
        self.btn_copy.setObjectName("GhostBtn")
        self.btn_copy.setFixedHeight(28)
        self.btn_copy.clicked.connect(self._copy)
        head.addWidget(self.btn_copy)

        self.btn_overlay = QPushButton("覆盖原文", header)
        self.btn_overlay.setObjectName("GhostBtn")
        self.btn_overlay.setFixedHeight(28)
        self.btn_overlay.setToolTip("把译文直接画在原文段落位置（覆盖层）")
        self.btn_overlay.clicked.connect(self.overlayRequested.emit)
        head.addWidget(self.btn_overlay)

        self.btn_top = QPushButton("置顶", header)
        self.btn_top.setObjectName("GhostBtn")
        self.btn_top.setCheckable(True)
        self.btn_top.setChecked(True)
        self.btn_top.setFixedHeight(28)
        self.btn_top.toggled.connect(self._on_top_toggled)
        head.addWidget(self.btn_top)

        self.btn_close = QPushButton("✕", header)
        self.btn_close.setObjectName("WinCloseBtn")
        self.btn_close.clicked.connect(self.close)
        head.addWidget(self.btn_close)
        root_lay.addWidget(header)

        self.scroll = QScrollArea(root)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.content = QWidget()
        self.content.setObjectName("ReaderBody")
        self.content_lay = QVBoxLayout(self.content)
        self.content_lay.setContentsMargins(40, 30, 40, 36)
        self.content_lay.setSpacing(22)
        self.content_lay.addStretch(1)
        self.scroll.setWidget(self.content)
        root_lay.addWidget(self.scroll, 1)
        from app.ui import drag

        self._drag = drag.install(self, self.scroll.viewport())

        footer = QFrame(root)
        foot = QHBoxLayout(footer)
        foot.setContentsMargins(18, 6, 14, 8)
        self.status = QLabel("", footer)
        self.status.setObjectName("ReaderStatus")
        foot.addWidget(self.status, 1)
        root_lay.addWidget(footer)

    # ------------------------------------------------------------------ 数据
    def set_paragraphs(self, lines: list[TranslatedLine], status: str = "") -> None:
        self._lines = [ln for ln in list(lines or []) if (ln.src or "").strip() or (ln.dst or "").strip()]
        old = self.scroll.verticalScrollBar().value()
        while self.content_lay.count() > 1:
            item = self.content_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        for line in self._lines:
            para = _Paragraph(line, _is_heading(line), self.content)
            para.apply_style(self._font_px, self._show_source)
            self.content_lay.insertWidget(self.content_lay.count() - 1, para)
        self.meta.setText(f"{len(self._lines)} 段")
        if status:
            self.status.setText(status)
        elif not self._lines:
            self.status.setText("未检测到可翻译文字，请重新框选区域")
        else:
            self.status.setText("可滚动阅读 · 点击「重新识别」刷新")
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(old))

    def set_status(self, text: str) -> None:
        self.status.setText(str(text))

    def clear(self) -> None:
        self.set_paragraphs([], "")

    def show_near(self, region: ScreenRegion | None) -> None:
        screen = QGuiApplication.primaryScreen()
        if region is not None and screen is not None:
            x, y, w, h = region.logical_rect()
            geo = screen.availableGeometry()
            width = min(820, max(560, int(geo.width() * 0.42)))
            height = min(860, max(520, int(geo.height() * 0.82)))
            px = int(x + w + 16)
            if px + width > geo.right() - 8:
                px = int(x - width - 16)
            if px < geo.left() + 8:
                px = geo.center().x() - width // 2
            py = max(geo.top() + 8, min(int(y), geo.bottom() - height - 8))
            self.resize(width, height)
            self.move(QPoint(px, py))
        else:
            self.resize(780, 840)
            self.move(QGuiApplication.primaryScreen().availableGeometry().center() - self.rect().center())
        self.show()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------------ 操作
    def _change_font(self, delta: int) -> None:
        self._font_px = max(14, min(40, self._font_px + delta))
        for i in range(self.content_lay.count()):
            w = self.content_lay.itemAt(i).widget()
            if isinstance(w, _Paragraph):
                w.apply_style(self._font_px, self._show_source)

    def _on_source_toggled(self, on: bool) -> None:
        self._show_source = bool(on)
        self.btn_source.setText("双语" if on else "仅译文")
        self._change_font(0)

    def _on_top_toggled(self, on: bool) -> None:
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, bool(on))
        self.show()

    def _copy(self) -> None:
        text = "\n\n".join((ln.dst or ln.src or "").strip() for ln in self._lines if (ln.dst or ln.src))
        QApplication.clipboard().setText(text)
        self.status.setText(f"已复制 {len(self._lines)} 段译文")

    # ------------------------------------------------------------------ 主题
    def apply_theme(self) -> None:
        for i in range(self.content_lay.count()):
            w = self.content_lay.itemAt(i).widget()
            if isinstance(w, _Paragraph):
                w.apply_style(self._font_px, self._show_source)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.closed.emit()
        super().closeEvent(event)


__all__ = ["ReaderWindow"]
