"""让「滚轮区域」也能拖动窗口。

Qt 的 ``QScrollArea`` 会吃掉鼠标按下事件，导致只有标题栏/边缘能拖窗口，
正文、卡片、页面空白处按下去毫无反应——这是"有些页面拖不动"的根因。

这里用事件过滤器接管**非交互控件**上的按下拖动：按钮、输入框、表格、
可选中文字等一律放行，只把空白处/普通标签当成拖动把手。
"""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSpinBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollBar,
    QSizeGrip,
    QSlider,
    QTextEdit,
    QWidget,
)

#: 这些控件自己要用鼠标，不能当拖动把手
_INTERACTIVE = (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSpinBox,
    QComboBox,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QScrollBar,
    QSlider,
    QSizeGrip,
)


def _blocked(widget: QWidget) -> bool:
    """控件本身是否需要鼠标（含可选中的 QLabel）。"""
    if isinstance(widget, _INTERACTIVE):
        return True
    if isinstance(widget, QLabel):
        flags = widget.textInteractionFlags()
        if flags & Qt.TextInteractionFlag.TextSelectableByMouse:
            return True
    return False


class DragArea(QObject):
    """装在某个容器（通常是 QScrollArea 的 viewport）上，拖动即移动窗口。

    - 只在左键按下且落点不是交互控件时接管；
    - 移动超过 3px 才真正移动窗口，避免误触把单击吃掉；
    - 松开时调用 ``on_release``（用于保存面板/字幕窗位置）。
    """

    def __init__(
        self,
        window: QWidget,
        on_release: Callable[[], None] | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent or window)
        self._win = window
        self._on_release = on_release
        self._offset = None
        self._start = None
        self._moved = False

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.Type.MouseButtonPress:
            if event.button() != Qt.MouseButton.LeftButton:
                return False
            target = obj if isinstance(obj, QWidget) else None
            if target is None or _blocked(target):
                return False
            pos = event.globalPosition().toPoint()
            self._offset = pos - self._win.frameGeometry().topLeft()
            self._start = pos
            self._moved = False
            return False  # 放行：让滚动区域自己处理（保留滚轮/点击）
        if etype == QEvent.Type.MouseMove and self._offset is not None:
            if not (event.buttons() & Qt.MouseButton.LeftButton):
                self._offset = None
                return False
            pos = event.globalPosition().toPoint()
            if not self._moved and self._start is not None:
                if (pos - self._start).manhattanLength() < 4:
                    return False
            self._moved = True
            self._win.move(pos - self._offset)
            return True
        if etype == QEvent.Type.MouseButtonRelease and self._offset is not None:
            moved = self._moved
            self._offset = None
            self._moved = False
            if moved and self._on_release is not None:
                try:
                    self._on_release()
                except Exception:  # noqa: BLE001 - 保存位置失败不影响使用
                    pass
            return moved
        return False


def install(window: QWidget, container: QWidget, on_release: Callable[[], None] | None = None) -> DragArea:
    """给 ``container`` 安装拖动过滤器，返回过滤器（需由调用方持有引用）。"""
    area = DragArea(window, on_release=on_release, parent=window)
    container.installEventFilter(area)
    # 容器里的子控件冒泡上来的事件也会到容器，但直接落点若是子控件，
    # 事件先发给子控件；QWidget 默认忽略后会冒泡到容器，由过滤器接管。
    return area


__all__ = ["DragArea", "install"]
