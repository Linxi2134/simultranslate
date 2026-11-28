"""沉浸式覆盖层：把译文直接画在原文段落的矩形上，盖住原文、保留页面其他内容。

与 ScreenPanel 的“覆盖模式”不同：面板覆盖整个选区；本覆盖层按 OCR 段落逐块绘制，
只遮住文字块，页面图片、留白、其它控件仍可见。

坐标：``TranslatedLine.box`` 是选区内的物理像素；窗口放在选区逻辑坐标处，绘制时按
``dpr`` 换算到窗口局部坐标。背景色从截图对应区域采样，深浅文字自动取反色。
"""
from __future__ import annotations

import numpy as np
from PySide6.QtCore import QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QRegion
from PySide6.QtWidgets import QMenu, QWidget

from app.models import ScreenRegion, TranslatedLine
from app.ui import theme


def _is_heading(text: str) -> bool:
    text = (text or "").strip()
    if not text or len(text) > 70:
        return False
    return not any(ch in text for ch in "。！？.!?；;")


class OverlayWindow(QWidget):
    """无边框、置顶、透明的段落覆盖层。右键刷新/关闭，Esc 关闭。"""

    refreshRequested = Signal()
    closed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._capture_excluded = False
        self._click_through = False
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._region: ScreenRegion | None = None
        self._lines: list[TranslatedLine] = []
        self._image = None
        self._bg_fallback = QColor(theme.SUB_BG)

    # ------------------------------------------------------------------ 数据
    def set_content(
        self,
        region: ScreenRegion,
        lines: list[TranslatedLine],
        image=None,
    ) -> None:
        self._region = region
        self._lines = list(lines or [])
        self._image = image
        lx, ly, lw, lh = region.logical_rect()
        self.setGeometry(int(lx), int(ly), max(40, int(lw)), max(40, int(lh)))
        self._update_mask()
        was_visible = self.isVisible()
        self.show()
        if not was_visible:
            self.raise_()
            self.activateWindow()
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._apply_capture_exclusion()
        self.update()

    def _apply_capture_exclusion(self) -> None:
        """尽量让覆盖层不被自己的截图/OCR 捕获，避免“翻译自己”。"""
        if self._capture_excluded:
            return
        try:
            import ctypes

            hwnd = int(self.winId())
            # WDA_EXCLUDEFROMCAPTURE，Win10 2004+
            self._capture_excluded = bool(
                ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x11)
            )
        except Exception:  # noqa: BLE001
            self._capture_excluded = False

    @property
    def capture_excluded(self) -> bool:
        return self._capture_excluded

    def set_click_through(self, on: bool) -> None:
        """持续覆盖模式：整层鼠标穿透，页面可正常滚动/点击。"""
        self._click_through = bool(on)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, bool(on))
        self.setFocusPolicy(
            Qt.FocusPolicy.NoFocus if on else Qt.FocusPolicy.StrongFocus
        )

    def _update_mask(self) -> None:
        """只让文字块接收鼠标，页面其它区域可正常点击/滚动。"""
        region = self._region
        if region is None:
            self.clearMask()
            return
        dpr = region.dpr or 1.0
        mask = QRegion()
        for line in self._lines:
            x1, y1, x2, y2 = line.box
            rect = QRect(
                int(x1 / dpr) - 4,
                int(y1 / dpr) - 4,
                max(8, int((x2 - x1) / dpr) + 8),
                max(8, int((y2 - y1) / dpr) + 8),
            )
            mask = mask.united(QRegion(rect))
        if not mask.isEmpty():
            self.setMask(mask)

    def clear(self) -> None:
        self._lines = []
        self._image = None
        self.hide()

    # ------------------------------------------------------------------ 绘制
    def paintEvent(self, event) -> None:  # noqa: N802
        region = self._region
        if region is None or not self._lines:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        dpr = region.dpr or 1.0
        for line in self._lines:
            text = (line.dst or "").strip()
            if not text:
                continue
            x1, y1, x2, y2 = line.box
            lx = x1 / dpr
            ly = y1 / dpr
            w = max(20.0, (x2 - x1) / dpr)
            h = max(12.0, (y2 - y1) / dpr)
            rect = QRectF(lx - 2, ly - 2, w + 4, h + 4)
            bg = self._sample_bg(line.box, dpr)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, 4, 4)

            color = QColor("#101010") if _luma(bg) > 0.55 else QColor("#f5f5f5")
            heading = _is_heading(text)
            font = self._fit_font(text, rect, heading)
            painter.setFont(font)
            painter.setPen(QPen(color))
            painter.drawText(
                rect.adjusted(5, 3, -5, -3),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap),
                text,
            )

    def _sample_bg(self, box: tuple[int, int, int, int], dpr: float) -> QColor:
        img = self._image
        if img is None:
            return QColor(self._bg_fallback)
        try:
            x1, y1, x2, y2 = (int(v) for v in box)
            h, w = img.shape[:2]
            x1 = max(0, min(w - 1, x1))
            x2 = max(x1 + 1, min(w, x2))
            y1 = max(0, min(h - 1, y1))
            y2 = max(y1 + 1, min(h, y2))
            crop = img[y1:y2, x1:x2]
            if crop.size == 0:
                return QColor(self._bg_fallback)
            # 取四条边的像素，避开文字笔画；中位数近似背景色
            edge = np.concatenate(
                [
                    crop[0, :, :].reshape(-1, 3),
                    crop[-1, :, :].reshape(-1, 3),
                    crop[:, 0, :].reshape(-1, 3),
                    crop[:, -1, :].reshape(-1, 3),
                ],
                axis=0,
            )
            med = np.median(edge, axis=0)
            return QColor(int(med[0]), int(med[1]), int(med[2]))
        except Exception:  # noqa: BLE001
            return QColor(self._bg_fallback)

    def _fit_font(self, text: str, rect: QRectF, heading: bool) -> QFont:
        inner_w = max(20, int(rect.width()) - 10)
        inner_h = max(12, int(rect.height()) - 6)
        start = max(12, min(40, int(inner_h * (0.72 if heading else 0.62))))
        start = max(start, 18 if heading else 13)
        flags = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop | Qt.TextFlag.TextWordWrap)
        for px in range(start, 8, -1):
            f = QFont(theme.font_family())
            f.setPixelSize(px)
            f.setBold(heading)
            fm = QFontMetrics(f)
            br = fm.boundingRect(0, 0, inner_w, 10000, flags, text)
            if br.width() <= inner_w + 2 and br.height() <= inner_h:
                return f
        f = QFont(theme.font_family())
        f.setPixelSize(9)
        f.setBold(heading)
        return f

    # ------------------------------------------------------------------ 交互
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.RightButton:
            menu = QMenu(self)
            act_refresh = menu.addAction("重新识别并覆盖")
            act_hide = menu.addAction("隐藏覆盖层")
            act = menu.exec(event.globalPosition().toPoint())
            if act is act_refresh:
                self.refreshRequested.emit()
            elif act is act_hide:
                self.hide()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self.closed.emit()
        super().closeEvent(event)


def _luma(color: QColor) -> float:
    return (0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()) / 255.0


__all__ = ["OverlayWindow"]
