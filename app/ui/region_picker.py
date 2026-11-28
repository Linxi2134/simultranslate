"""屏幕区域框选：全屏半透明覆盖层 + 拖拽矩形 → :class:`ScreenRegion`（物理像素）。

设计要点
--------
* **每屏一个覆盖层窗口**（不是一个大窗口横跨虚拟桌面）：混合 DPI 时 Qt 只按"窗口所在屏"
  的缩放比渲染，跨屏大窗口会把另一块屏的内容画歪；每屏一个窗口天然对齐。
* 拖拽的坐标记在 **Qt 逻辑坐标** 里，每屏各自把自己的那份矩形画出来；松手时用
  :func:`app.engine.screen.region_from_logical_rect` 按"矩形所在屏"逐屏换算成物理像素
  （屏幕原点不能简单乘 dpr）。
* 拖拽过程中实时显示尺寸（物理像素，也就是真正送去 OCR 的像素尺寸）。
* 松手即确认（:attr:`selected`）；Esc / 右键取消（:attr:`cancelled`）。
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QGuiApplication,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import QWidget

from app.engine.screen import region_from_logical_rect, screen_scale
from app.models import ScreenRegion
from app.ui import theme

__all__ = ["RegionPicker", "pick", "MIN_SELECTION"]

MIN_SELECTION = 8  # 逻辑像素；小于这个尺寸视为误触，直接取消


# 配色一律在绘制时按当前主题取，重新打开框选即用新主题色（框选是短时操作，
# 覆盖层存活期间不强制跟随切换）。
def _accent() -> QColor:
    """选区描边 / 尺寸标签文字：主题主色。"""
    return theme.qcolor("primary")


def _mask() -> QColor:
    """遮罩浓度：深色主题更浓，浅色主题更淡。"""
    if theme.theme().dark:
        return theme.qcolor("#04080e", 130 / 255)
    return theme.qcolor("#0f172a", 95 / 255)


def _badge_bg() -> QColor:
    """尺寸标签底色（主题面板色，高不透明度保证可读）。"""
    return theme.qcolor(theme.PANEL_BG, 0.90)


def _hint_bg() -> QColor:
    """顶部提示条底色。"""
    return theme.qcolor(theme.PANEL_BG, 0.84)


def _hint_text() -> QColor:
    return theme.qcolor("text")


def _outline() -> QColor:
    """选区外侧压暗描边（深浅主题都压黑，保证与背景区分）。"""
    return theme.qcolor("#000000", 0.47)


class _OverlayWindow(QWidget):
    """单屏覆盖层：暗色遮罩 + 十字光标 + 选区镂空 + 尺寸标签。"""

    def __init__(self, picker: "RegionPicker", qscreen, is_primary: bool) -> None:
        super().__init__(None)
        self._picker = picker
        self._qscreen = qscreen
        self.is_primary = is_primary
        self.scale = screen_scale(qscreen) or 1.0

        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setWindowTitle("框选屏幕区域")
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setGeometry(qscreen.geometry())

    # -- 绘制 -------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802 (Qt 命名)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), _mask())

        selection = self._picker.selection_in(self)
        if selection is not None and selection.width() > 0 and selection.height() > 0:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            painter.fillRect(selection, Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(_outline(), 3))
            painter.drawRect(selection.adjusted(0, 0, -1, -1))
            painter.setPen(QPen(_accent(), 1))
            painter.drawRect(selection.adjusted(0, 0, -1, -1))
            self._paint_size_badge(painter, selection)

        if not self._picker.dragging:
            self._paint_hint(painter)

    def _paint_size_badge(self, painter: QPainter, selection: QRect) -> None:
        width, height = self._picker.physical_size(self)
        font = QFont("Microsoft YaHei UI", 9)
        font.setBold(True)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        text = f"{width} × {height} px"
        pad_x, pad_y = 7, 3
        badge = QRect(
            0,
            0,
            metrics.horizontalAdvance(text) + pad_x * 2,
            metrics.height() + pad_y * 2,
        )
        anchor = self._picker.cursor_local(self)
        if anchor is None:
            anchor = selection.bottomRight()
        badge.moveTopLeft(QPoint(anchor.x() + 14, anchor.y() + 16))
        if badge.right() > self.width() - 6:
            badge.moveRight(self.width() - 6)
        if badge.bottom() > self.height() - 6:
            badge.moveBottom(self.height() - 6)
        badge.moveLeft(max(6, badge.left()))
        badge.moveTop(max(6, badge.top()))

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_badge_bg())
        painter.drawRoundedRect(badge, 6, 6)
        painter.setPen(_accent())
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, text)

    def _paint_hint(self, painter: QPainter) -> None:
        font = QFont("Microsoft YaHei UI", 11)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        text = "拖拽框选屏幕区域（松手确认）  ·  Esc 或右键取消"
        pad_x, pad_y = 14, 8
        box = QRect(
            0,
            0,
            metrics.horizontalAdvance(text) + pad_x * 2,
            metrics.height() + pad_y * 2,
        )
        cx = self.width() // 2
        box.moveCenter(QPoint(cx, max(48, self.height() // 6)))
        if box.left() < 6:
            box.moveLeft(6)
        if box.right() > self.width() - 6:
            box.moveRight(self.width() - 6)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(_hint_bg())
        painter.drawRoundedRect(box, 8, 8)
        painter.setPen(_hint_text())
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    # -- 输入 -------------------------------------------------------------------
    @staticmethod
    def _global_point(event) -> QPoint:
        pos: QPointF = event.globalPosition()
        return pos.toPoint()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            self._picker._on_press(self._global_point(event))
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._picker.cancel()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._picker._on_move(self._global_point(event))
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._picker._on_release(self._global_point(event))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self._picker.cancel()
            event.accept()
            return
        super().keyPressEvent(event)


class RegionPicker(QObject):
    """屏幕区域框选器。

    ``start()`` 打开覆盖层；拖拽 → :attr:`selected`（ScreenRegion，物理像素 + dpr +
    screen_name）；Esc / 右键 / 空拖拽 → :attr:`cancelled`。
    同一实例可以反复 start。
    """

    selected = Signal(object)  # ScreenRegion
    cancelled = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._overlays: list[_OverlayWindow] = []
        self._active = False
        self._dragging = False
        self._origin = QPoint()
        self._cursor = QPoint()
        self._selection = QRect()

    # -- 只读状态 ----------------------------------------------------------------
    @property
    def is_active(self) -> bool:
        return self._active

    @property
    def dragging(self) -> bool:
        return self._dragging

    @property
    def overlays(self) -> tuple[QWidget, ...]:
        """当前覆盖层窗口（测试/集成用）。"""
        return tuple(self._overlays)

    @property
    def selection(self) -> QRect:
        """当前选区（Qt 逻辑坐标，虚拟桌面全局坐标）。"""
        return QRect(self._selection)

    # -- 生命周期 ----------------------------------------------------------------
    def start(self) -> None:
        if self._active:
            return
        app = QGuiApplication.instance()
        if app is None:
            raise RuntimeError("RegionPicker 需要已创建的 QGuiApplication")
        screens = [s for s in app.screens() if s is not None]
        if not screens:
            raise RuntimeError("没有可用的屏幕")
        self._reset_state()
        primary = app.primaryScreen()
        app.installEventFilter(self)
        for qscreen in screens:
            try:
                overlay = _OverlayWindow(self, qscreen, qscreen is primary)
            except Exception:
                continue
            overlay.show()
            overlay.raise_()
            self._overlays.append(overlay)
        if not self._overlays:
            app.removeEventFilter(self)
            raise RuntimeError("覆盖层创建失败")
        self._active = True
        target = self._overlay_under(QCursor.pos()) or self._overlays[0]
        target.activateWindow()
        target.setFocus(Qt.FocusReason.OtherFocusReason)
        # 首次曝光事件偶尔会被合并掉，导致遮罩只画了局部（只看到尺寸标签、看不到暗色蒙层）；
        # 这里同步强制完整重绘一次，保证覆盖层一出现就是完整遮罩。
        for overlay in self._overlays:
            overlay.repaint()

    def cancel(self) -> None:
        if not self._active:
            return
        self._teardown()
        self.cancelled.emit()

    def _teardown(self) -> None:
        app = QGuiApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        for overlay in self._overlays:
            try:
                overlay.hide()
                overlay.close()
                overlay.deleteLater()
            except Exception:
                pass
        self._overlays = []
        self._active = False
        self._reset_state()

    def _reset_state(self) -> None:
        self._dragging = False
        self._origin = QPoint()
        self._cursor = QPoint()
        self._selection = QRect()

    # -- 交互回调（由覆盖层调用） ------------------------------------------------
    def _on_press(self, global_pos: QPoint) -> None:
        if not self._active:
            return
        self._dragging = True
        self._origin = global_pos
        self._cursor = global_pos
        self._update_selection()

    def _on_move(self, global_pos: QPoint) -> None:
        if not self._active:
            return
        if not self._dragging:
            return
        self._cursor = global_pos
        self._update_selection()

    def _on_release(self, global_pos: QPoint) -> None:
        if not self._active or not self._dragging:
            return
        self._cursor = global_pos
        self._dragging = False
        self._update_selection()
        rect = self._selection
        if rect.width() < MIN_SELECTION or rect.height() < MIN_SELECTION:
            self.cancel()
            return
        region = region_from_logical_rect(rect.x(), rect.y(), rect.width(), rect.height())
        if region is None or not region.is_valid:
            self.cancel()
            return
        self._teardown()
        self.selected.emit(region)

    def _update_selection(self) -> None:
        dx = self._cursor.x() - self._origin.x()
        dy = self._cursor.y() - self._origin.y()
        x = min(self._origin.x(), self._cursor.x())
        y = min(self._origin.y(), self._cursor.y())
        self._selection = QRect(x, y, abs(dx), abs(dy))
        for overlay in self._overlays:
            overlay.update()

    # -- 覆盖层查询 --------------------------------------------------------------
    def _overlay_under(self, global_pos: QPoint) -> _OverlayWindow | None:
        for overlay in self._overlays:
            if overlay.frameGeometry().contains(global_pos):
                return overlay
        return None

    def selection_in(self, overlay: _OverlayWindow) -> QRect | None:
        """选区在该覆盖层本地坐标下的部分（跨屏时只返回落在这块屏上的那块）。"""
        rect = self._selection
        if rect.isNull() or rect.width() <= 0 or rect.height() <= 0:
            return None
        top_left = overlay.mapFromGlobal(rect.topLeft())
        bottom_right = overlay.mapFromGlobal(rect.bottomRight())
        local = QRect(top_left, bottom_right).normalized()
        clipped = local.intersected(overlay.rect())
        if clipped.width() <= 0 or clipped.height() <= 0:
            return None
        return clipped

    def cursor_local(self, overlay: _OverlayWindow) -> QPoint | None:
        if not self._dragging:
            return None
        return overlay.mapFromGlobal(self._cursor)

    def physical_size(self, overlay: _OverlayWindow) -> tuple[int, int]:
        """当前选区的物理像素尺寸（该覆盖层所在屏的缩放比）。"""
        rect = self._selection
        scale = overlay.scale or 1.0
        return (
            max(1, int(round(rect.width() * scale))),
            max(1, int(round(rect.height() * scale))),
        )

    # -- 全局按键兜底 ------------------------------------------------------------
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if self._active and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.cancel()
                return True
        return super().eventFilter(obj, event)


_PICK_APP = None  # 保持对临时 QApplication 的引用，避免被 GC


def pick(picker: RegionPicker | None = None, app=None) -> ScreenRegion | None:
    """便捷函数：阻塞式框选，返回 ScreenRegion；取消返回 None（需要事件循环）。"""
    from PySide6.QtCore import QEventLoop
    from PySide6.QtWidgets import QApplication

    global _PICK_APP
    application = QApplication.instance()
    if application is None:
        application = app or QApplication([])
        _PICK_APP = application

    owner = picker or RegionPicker()
    loop = QEventLoop()
    result: dict[str, ScreenRegion | None] = {"region": None}

    def _on_selected(region) -> None:
        result["region"] = region
        loop.quit()

    def _on_cancelled() -> None:
        result["region"] = None
        loop.quit()

    owner.selected.connect(_on_selected)
    owner.cancelled.connect(_on_cancelled)
    try:
        owner.start()
        loop.exec()
    finally:
        owner.selected.disconnect(_on_selected)
        owner.cancelled.disconnect(_on_cancelled)
        if owner.is_active:
            owner.cancel()
    return result["region"]


if __name__ == "__main__":  # 手动试跑：python -m app.ui.region_picker
    import sys

    from PySide6.QtWidgets import QApplication

    qapp = QApplication(sys.argv)
    picker = RegionPicker()
    picker.selected.connect(lambda r: print("selected:", r, flush=True))
    picker.cancelled.connect(lambda: print("cancelled", flush=True))
    picker.start()
    sys.exit(qapp.exec())
