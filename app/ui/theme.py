"""主题系统：深色 / 浅色 / 科技蓝 / 纯白蓝 四套配色 + 全局 QSS。

用法::

    from app.ui import theme
    theme.apply(QApplication.instance(), "dark")   # 启动时
    theme.apply(QApplication.instance(), "light")  # 运行中切换

约定：

- ``THEMES`` 是四套 :class:`Theme` 调色板；``apply()`` 会同步更新本模块的
  大写颜色常量（``theme.TEXT`` 等），旧代码无需改动即可跟随主题。
- 需要重绘的浮层（字幕窗、屏幕面板、选区遮罩）用 ``theme.on_changed(fn)``
  注册回调，在主题切换后重新套用内联样式。
- QSS 里的 objectName（``#Card`` / ``#NavBtn`` / ``#PrimaryBtn`` …）是各窗口
  与主题之间的契约，新增控件时优先复用这些名字。

只依赖 PySide6-Essentials。
"""
from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Callable

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication


# --------------------------------------------------------------------------
# 调色板
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Theme:
    """一套主题的全部颜色。字段名与模块级大写常量一一对应。"""

    key: str
    label: str
    dark: bool
    bg: str
    bg_deep: str
    panel: str
    panel_hover: str
    elevated: str
    primary: str
    primary_hover: str
    primary_pressed: str
    on_primary: str
    grad_from: str
    grad_to: str
    success: str
    warning: str
    error: str
    text: str
    muted: str
    border: str
    border_strong: str
    # 浮层专用（字幕窗 / 屏幕面板）
    sub_bg: str
    sub_border: str
    panel_bg: str

    def as_dict(self) -> dict[str, object]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


THEMES: dict[str, Theme] = {
    "dark": Theme(
        key="dark",
        label="深色",
        dark=True,
        bg="#101318",
        bg_deep="#0b0e13",
        panel="#171b22",
        panel_hover="#20252e",
        elevated="#1f242d",
        primary="#4c8dff",
        primary_hover="#6aa1ff",
        primary_pressed="#3a76e0",
        on_primary="#0a1220",
        grad_from="#4c8dff",
        grad_to="#8b5cf6",
        success="#34c759",
        warning="#ff9f0a",
        error="#ff453a",
        text="#e8ecf3",
        muted="#8a93a3",
        border="#252b36",
        border_strong="#394150",
        sub_bg="#0a0d12",
        sub_border="#788aa4",
        panel_bg="#141820",
    ),
    "light": Theme(
        key="light",
        label="浅色",
        dark=False,
        bg="#eef2f8",
        bg_deep="#e5ebf4",
        panel="#ffffff",
        panel_hover="#f2f6fd",
        elevated="#f8fafd",
        primary="#2563eb",
        primary_hover="#3b7bf0",
        primary_pressed="#1d4fd0",
        on_primary="#ffffff",
        grad_from="#2563eb",
        grad_to="#7c3aed",
        success="#16a34a",
        warning="#d97706",
        error="#dc2626",
        text="#16202e",
        muted="#5f6b7a",
        border="#dde3ec",
        border_strong="#c4cedd",
        sub_bg="#ffffff",
        sub_border="#b9c4d6",
        panel_bg="#ffffff",
    ),
    "blue": Theme(
        key="blue",
        label="科技蓝",
        dark=True,
        bg="#06101f",
        bg_deep="#081627",
        panel="#0d1f36",
        panel_hover="#12304f",
        elevated="#11294a",
        primary="#38bdf8",
        primary_hover="#5fcdfb",
        primary_pressed="#0ea5e9",
        on_primary="#04121f",
        grad_from="#38bdf8",
        grad_to="#6366f1",
        success="#34d399",
        warning="#fbbf24",
        error="#fb7185",
        text="#e6f1ff",
        muted="#8ba7c7",
        border="#16304e",
        border_strong="#1e4468",
        sub_bg="#04101d",
        sub_border="#2d5b82",
        panel_bg="#081a2e",
    ),
    "white": Theme(
        key="white",
        label="纯白蓝",
        dark=False,
        bg="#ffffff",
        bg_deep="#f3f7ff",
        panel="#f8faff",
        panel_hover="#edf4ff",
        elevated="#ffffff",
        primary="#1d6ef2",
        primary_hover="#3b84f7",
        primary_pressed="#1559cc",
        on_primary="#ffffff",
        grad_from="#1d6ef2",
        grad_to="#0ea5e9",
        success="#15803d",
        warning="#b45309",
        error="#b91c1c",
        text="#101a2c",
        muted="#66758c",
        border="#e3eaf6",
        border_strong="#c9d8f0",
        sub_bg="#ffffff",
        sub_border="#afc4e4",
        panel_bg="#ffffff",
    ),
}

THEME_LABELS: list[tuple[str, str]] = [(t.key, t.label) for t in THEMES.values()]

DEFAULT_THEME = "dark"

#: 当前主题（模块级大写常量由 apply() 同步）
_name: str = DEFAULT_THEME


def _sync_globals(t: Theme) -> None:
    g = globals()
    for f in fields(t):
        if f.name in ("key", "label", "dark"):
            continue
        g[f.name.upper()] = getattr(t, f.name)


_sync_globals(THEMES[DEFAULT_THEME])

COLORS: dict[str, str] = {
    "bg": BG,
    "bg_deep": BG_DEEP,
    "panel": PANEL,
    "panel_hover": PANEL_HOVER,
    "elevated": ELEVATED,
    "primary": PRIMARY,
    "primary_hover": PRIMARY_HOVER,
    "primary_pressed": PRIMARY_PRESSED,
    "success": SUCCESS,
    "warning": WARNING,
    "error": ERROR,
    "text": TEXT,
    "muted": MUTED,
    "border": BORDER,
    "border_strong": BORDER_STRONG,
}

FONT_FAMILY_CANDIDATES = ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Arial")
DEFAULT_FONT_SIZE = 10

_listeners: list[Callable[[str], None]] = []


def _refresh_colors() -> None:
    t = THEMES[_name]
    COLORS.update(
        {
            "bg": t.bg,
            "bg_deep": t.bg_deep,
            "panel": t.panel,
            "panel_hover": t.panel_hover,
            "elevated": t.elevated,
            "primary": t.primary,
            "primary_hover": t.primary_hover,
            "primary_pressed": t.primary_pressed,
            "success": t.success,
            "warning": t.warning,
            "error": t.error,
            "text": t.text,
            "muted": t.muted,
            "border": t.border,
            "border_strong": t.border_strong,
        }
    )


# --------------------------------------------------------------------------
# 工具函数
# --------------------------------------------------------------------------
def font_family() -> str:
    """优先中文字体，缺失则回退 Segoe UI。"""
    try:
        families = set(QFontDatabase.families())
    except Exception:  # noqa: BLE001 - 字体数据库不可用时直接回退
        families = set()
    for fam in FONT_FAMILY_CANDIDATES:
        if fam in families:
            return fam
    return "Segoe UI"


def qcolor(name: str, alpha: float | None = None) -> QColor:
    """按常量名取 QColor（可选 0..1 alpha）。"""
    c = QColor(COLORS.get(name, name))
    if alpha is not None:
        c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def rgba(hex_color: str, alpha: float) -> str:
    """把 ``#rrggbb`` 转成 QSS 可用的 ``rgba(r, g, b, a)``。"""
    c = QColor(hex_color)
    a = max(0.0, min(1.0, alpha))
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {a:.3f})"


def theme() -> Theme:
    """当前主题对象。"""
    return THEMES[_name]


def theme_name() -> str:
    return _name


def on_changed(callback: Callable[[str], None]) -> None:
    """注册主题切换回调（参数为新的主题 key）。重复注册会被忽略。"""
    if callback not in _listeners:
        _listeners.append(callback)


def off_changed(callback: Callable[[str], None]) -> None:
    try:
        _listeners.remove(callback)
    except ValueError:
        pass


def _notify() -> None:
    for cb in list(_listeners):
        try:
            cb(_name)
        except Exception:  # noqa: BLE001 - 回调失败不能影响主题切换
            pass


# --------------------------------------------------------------------------
# QSS
# --------------------------------------------------------------------------
def build_qss(t: Theme) -> str:
    """按主题生成全局 QSS（objectName 契约见模块文档）。"""
    return f"""
* {{ outline: 0; }}
QWidget {{
    color: {t.text};
    background: transparent;
    font-size: 10pt;
}}
QMainWindow, QDialog {{ background: {t.bg}; }}
QToolTip {{
    background: {t.elevated};
    color: {t.text};
    border: 1px solid {t.border_strong};
    border-radius: 7px;
    padding: 6px 9px;
}}

/* ---------------- 外框 / 标题栏 ---------------- */
#Root {{
    background: {t.bg};
    border: 1px solid {t.border_strong};
    border-radius: 14px;
}}
#TitleBar {{
    background: {t.bg_deep};
    border-top-left-radius: 14px;
    border-top-right-radius: 14px;
    border-bottom: 1px solid {t.border};
}}
#LogoMark {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 {t.grad_from}, stop:1 {t.grad_to});
    border-radius: 9px;
    color: #ffffff;
    font-size: 13pt;
    font-weight: 700;
}}
#AppTitle {{
    color: {t.text};
    font-size: 13pt;
    font-weight: 600;
}}
#AppSubtitle {{
    color: {t.muted};
    font-size: 8.5pt;
}}
#VersionChip {{
    color: {t.muted};
    background: {t.elevated};
    border: 1px solid {t.border};
    border-radius: 8px;
    padding: 1px 7px;
    font-size: 8pt;
}}
#WinBtn {{
    background: transparent;
    border: none;
    border-radius: 7px;
    color: {t.muted};
    font-size: 12pt;
    padding: 0px;
    min-width: 34px;
    max-width: 34px;
    min-height: 28px;
    max-height: 28px;
}}
#WinBtn:hover {{ background: {t.panel_hover}; color: {t.text}; }}
#WinCloseBtn {{
    background: transparent;
    border: none;
    border-radius: 7px;
    color: {t.muted};
    font-size: 12pt;
    min-width: 34px;
    max-width: 34px;
    min-height: 28px;
    max-height: 28px;
}}
#WinCloseBtn:hover {{ background: {t.error}; color: #ffffff; }}

/* ---------------- 侧栏 ---------------- */
#NavBar {{
    background: {t.bg_deep};
    border-right: 1px solid {t.border};
    border-bottom-left-radius: 14px;
}}
#NavSection {{
    color: {t.muted};
    font-size: 8pt;
    font-weight: 600;
    padding: 0 12px;
}}
#NavBtn {{
    background: transparent;
    border: none;
    border-left: 3px solid transparent;
    color: {t.muted};
    text-align: left;
    padding: 10px 12px 10px 13px;
    font-size: 10.5pt;
    border-radius: 8px;
}}
#NavBtn:hover {{ background: {t.panel}; color: {t.text}; }}
#NavBtn:checked {{
    background: {rgba(t.primary, 0.15)};
    color: {t.text};
    border-left: 3px solid {t.primary};
    font-weight: 600;
}}
#NavHint {{
    color: {t.muted};
    font-size: 8pt;
    padding: 2px 4px;
}}
#NavFoot {{
    background: {t.panel};
    border: 1px solid {t.border};
    border-radius: 9px;
}}

/* ---------------- 内容区 / 页头 ---------------- */
#ContentArea {{ background: {t.bg}; }}
#PageTitle {{
    color: {t.text};
    font-size: 19pt;
    font-weight: 600;
}}
#PageDesc {{
    color: {t.muted};
    font-size: 9.5pt;
}}
#Eyebrow {{
    color: {t.primary};
    font-size: 8pt;
    font-weight: 700;
}}
#Hint {{ color: {t.muted}; font-size: 8.8pt; }}
#Muted {{ color: {t.muted}; }}
#SectionTitle {{
    color: {t.text};
    font-size: 10pt;
    font-weight: 600;
}}
#Divider {{ background: {t.border}; max-height: 1px; min-height: 1px; border: none; }}

/* ---------------- 卡片 / 指标 ---------------- */
#Card {{
    background: {t.panel};
    border: 1px solid {t.border};
    border-radius: 12px;
}}
#CardAccent {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop:0 {t.grad_from}, stop:1 {t.grad_to});
    border-radius: 2px;
    min-width: 3px;
    max-width: 3px;
}}
#CardTitle {{
    color: {t.text};
    font-size: 11pt;
    font-weight: 600;
}}
#CardHint {{
    color: {t.muted};
    font-size: 8.8pt;
}}
#StatCard {{
    background: {t.bg_deep};
    border: 1px solid {t.border};
    border-radius: 10px;
}}
#StatValue {{
    color: {t.text};
    font-size: 18pt;
    font-weight: 700;
}}
#StatLabel {{
    color: {t.muted};
    font-size: 8.3pt;
}}
#MetricValue {{
    color: {t.text};
    font-size: 15pt;
    font-weight: 600;
}}
#MetricLabel {{
    color: {t.muted};
    font-size: 9pt;
}}
#PathLabel {{
    color: {t.text};
    background: {t.bg_deep};
    border: 1px solid {t.border};
    border-radius: 7px;
    padding: 7px 10px;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 9pt;
}}

/* ---------------- 整页阅读 ---------------- */
#ReaderRoot {{
    background: {t.bg};
    border: 1px solid {t.border_strong};
    border-radius: 10px;
}}
#ReaderHeader {{
    background: {t.bg_deep};
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
    border-bottom: 1px solid {t.border};
}}
#ReaderTitle {{
    color: {t.text};
    font-size: 13pt;
    font-weight: 600;
}}
#ReaderMeta {{ color: {t.muted}; font-size: 9pt; }}
#ReaderBody {{ background: {t.bg}; }}
#ReaderPara {{ color: {t.text}; }}
#ReaderSrc {{ color: {t.muted}; }}
#ReaderHeading {{ color: {t.text}; font-weight: 600; }}
#ReaderStatus {{ color: {t.muted}; font-size: 9pt; }}

/* ---------------- 按钮 ---------------- */
QPushButton {{
    background: {t.elevated};
    border: 1px solid {t.border_strong};
    border-radius: 8px;
    color: {t.text};
    padding: 7px 16px;
    font-size: 10pt;
}}
QPushButton:hover {{
    background: {t.panel_hover};
    border-color: {t.primary};
}}
QPushButton:pressed {{ background: {t.panel}; }}
QPushButton:disabled {{
    background: {t.panel};
    border-color: {t.border};
    color: {t.muted};
}}
#PrimaryBtn {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {t.grad_from}, stop:1 {t.grad_to});
    border: none;
    color: {t.on_primary};
    font-weight: 600;
    padding: 9px 22px;
    border-radius: 9px;
}}
#PrimaryBtn:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {t.primary_hover}, stop:1 {t.grad_to});
}}
#PrimaryBtn:pressed {{ background: {t.primary_pressed}; }}
#PrimaryBtn:disabled {{
    background: {t.panel};
    border: 1px solid {t.border};
    color: {t.muted};
}}
#DangerBtn {{
    background: {rgba(t.error, 0.10)};
    border: 1px solid {rgba(t.error, 0.55)};
    color: {t.error};
    font-weight: 600;
    padding: 9px 22px;
    border-radius: 9px;
}}
#DangerBtn:hover {{ background: {rgba(t.error, 0.18)}; }}
#DangerBtn:disabled {{
    background: {t.panel};
    border-color: {t.border};
    color: {t.muted};
}}
#GhostBtn {{
    background: transparent;
    border: 1px solid {t.border_strong};
    color: {t.muted};
    padding: 5px 12px;
    border-radius: 7px;
}}
#GhostBtn:hover {{ color: {t.text}; border-color: {t.primary}; }}
#LinkBtn {{
    background: transparent;
    border: none;
    color: {t.primary};
    padding: 2px 4px;
}}
#LinkBtn:hover {{ color: {t.primary_hover}; }}
#SmallBtn {{ padding: 4px 10px; font-size: 9pt; border-radius: 7px; }}

/* ---------------- 输入类 ---------------- */
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
    background: {t.elevated};
    border: 1px solid {t.border_strong};
    border-radius: 8px;
    color: {t.text};
    padding: 6px 10px;
    min-height: 20px;
    selection-background-color: {t.primary};
    selection-color: {t.on_primary};
}}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover,
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {t.primary};
}}
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background: {t.panel};
    color: {t.muted};
    border-color: {t.border};
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
    background: transparent;
}}
QComboBox QAbstractItemView {{
    background: {t.elevated};
    border: 1px solid {t.border_strong};
    border-radius: 8px;
    color: {t.text};
    selection-background-color: {t.primary};
    selection-color: {t.on_primary};
    padding: 4px;
    outline: 0;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    width: 0px;
    height: 0px;
    border: none;
    background: transparent;
}}
QCheckBox {{ spacing: 8px; color: {t.text}; }}
QCheckBox::indicator {{
    width: 17px;
    height: 17px;
    border-radius: 5px;
    border: 1px solid {t.border_strong};
    background: {t.elevated};
}}
QCheckBox::indicator:hover {{ border-color: {t.primary}; }}
QCheckBox::indicator:checked {{
    background: {t.primary};
    border-color: {t.primary};
    image: none;
}}
QCheckBox:disabled {{ color: {t.muted}; }}
QRadioButton {{ spacing: 8px; color: {t.text}; }}
QSlider::groove:horizontal {{
    height: 4px;
    background: {t.border_strong};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{ background: {t.primary}; border-radius: 2px; }}
QSlider::handle:horizontal {{
    background: {t.text};
    width: 14px;
    height: 14px;
    margin: -6px 0;
    border-radius: 7px;
}}
QSlider::handle:horizontal:hover {{ background: {t.primary_hover}; }}

/* ---------------- 表格 / 列表 ---------------- */
QTableWidget, QTableView, QListWidget {{
    background: {t.bg_deep};
    alternate-background-color: {rgba(t.panel, 0.65)};
    border: 1px solid {t.border};
    border-radius: 9px;
    color: {t.text};
    gridline-color: transparent;
    selection-background-color: {rgba(t.primary, 0.20)};
    selection-color: {t.text};
}}
QTableWidget::item, QListWidget::item {{
    padding: 7px 8px;
    border: none;
    border-bottom: 1px solid {rgba(t.border, 0.55)};
}}
QTableWidget::item:selected, QListWidget::item:selected {{
    background: {rgba(t.primary, 0.20)};
    color: {t.text};
}}
QHeaderView::section {{
    background: {t.panel};
    color: {t.muted};
    border: none;
    border-bottom: 1px solid {t.border};
    padding: 7px 8px;
    font-size: 8.8pt;
    font-weight: 600;
}}
QTableCornerButton::section {{ background: {t.panel}; border: none; }}

/* ---------------- 滚动条 ---------------- */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{
    background: {t.border_strong};
    border-radius: 5px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{ background: {t.muted}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{
    background: {t.border_strong};
    border-radius: 5px;
    min-width: 28px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0px; height: 0px; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}

/* ---------------- 日志 / 文本 ---------------- */
QPlainTextEdit {{
    background: {t.bg_deep};
    border: 1px solid {t.border};
    border-radius: 9px;
    color: {t.muted};
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 9pt;
    padding: 8px;
    selection-background-color: {t.primary};
    selection-color: {t.on_primary};
}}
QTextEdit {{
    background: {t.bg_deep};
    border: 1px solid {t.border};
    border-radius: 9px;
    color: {t.text};
    padding: 8px;
}}

/* ---------------- 状态 / 徽标 ---------------- */
#Dot {{ font-size: 11pt; }}
#Badge {{
    background: {t.elevated};
    border: 1px solid {t.border_strong};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 8.3pt;
    color: {t.muted};
}}
#BadgeOk {{
    background: {rgba(t.success, 0.13)};
    border: 1px solid {rgba(t.success, 0.40)};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 8.3pt;
    color: {t.success};
}}
#BadgeOff {{
    background: {rgba(t.warning, 0.12)};
    border: 1px solid {rgba(t.warning, 0.38)};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 8.3pt;
    color: {t.warning};
}}
#StatusBar {{
    background: {t.bg_deep};
    border-top: 1px solid {t.border};
    border-bottom-left-radius: 14px;
    border-bottom-right-radius: 14px;
}}
#StatusText {{ color: {t.muted}; font-size: 8.5pt; }}
#Chip {{
    background: {t.panel};
    border: 1px solid {t.border};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 8.2pt;
    color: {t.muted};
}}
#ChipOk {{
    background: {rgba(t.success, 0.12)};
    border: 1px solid {rgba(t.success, 0.35)};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 8.2pt;
    color: {t.success};
}}
#ChipWarn {{
    background: {rgba(t.warning, 0.10)};
    border: 1px solid {rgba(t.warning, 0.32)};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 8.2pt;
    color: {t.warning};
}}

/* ---------------- 菜单 ---------------- */
QMenu {{
    background: {t.elevated};
    border: 1px solid {t.border_strong};
    border-radius: 9px;
    padding: 6px;
}}
QMenu::item {{
    padding: 7px 22px 7px 14px;
    border-radius: 6px;
    color: {t.text};
}}
QMenu::item:selected {{ background: {t.primary}; color: {t.on_primary}; }}
QMenu::separator {{ height: 1px; background: {t.border}; margin: 5px 8px; }}
QMenuBar {{ background: {t.bg_deep}; color: {t.text}; }}
"""


QSS = build_qss(THEMES[DEFAULT_THEME])


# --------------------------------------------------------------------------
# 应用
# --------------------------------------------------------------------------
def _build_palette(t: Theme) -> QPalette:
    """QPalette 兜底：QSS 覆盖不到的原生控件也跟随主题。"""
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(t.bg))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(t.text))
    pal.setColor(QPalette.ColorRole.Base, QColor(t.bg_deep))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(t.panel))
    pal.setColor(QPalette.ColorRole.Text, QColor(t.text))
    pal.setColor(QPalette.ColorRole.Button, QColor(t.elevated))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(t.text))
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(t.primary))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(t.on_primary))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(t.elevated))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(t.text))
    pal.setColor(QPalette.ColorRole.Link, QColor(t.primary))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(t.muted))
    disabled = QPalette.ColorGroup.Disabled
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
        QPalette.ColorRole.HighlightedText,
    ):
        pal.setColor(disabled, role, QColor(t.muted))
    return pal


def apply(app: "QApplication | None" = None, name: str | None = None) -> QApplication:
    """应用主题（``name`` 省略时沿用当前/已保存主题），返回 QApplication。"""
    global _name, QSS
    if app is None:
        app = QApplication.instance()
    if app is None:
        raise RuntimeError("theme.apply() 需要已创建的 QApplication")

    if name is None:
        name = getattr(app, "_simul_theme_name", None) or _name
    if name not in THEMES:
        name = DEFAULT_THEME
    t = THEMES[name]
    if name != _name:
        _name = name
    _sync_globals(t)
    _refresh_colors()
    QSS = build_qss(t)

    try:
        app.setStyle("Fusion")
    except Exception:  # noqa: BLE001 - 无 Fusion 时继续
        pass
    app.setPalette(_build_palette(t))
    family = font_family()
    font = QFont(family)
    font.setPointSize(DEFAULT_FONT_SIZE)
    font.setHintingPreference(QFont.HintingPreference.PreferDefaultHinting)
    app.setFont(font)
    app.setStyleSheet(QSS)
    app.setProperty("simulTheme", name)
    setattr(app, "_simul_theme_name", name)
    setattr(app, "_simul_theme_font", family)
    _notify()
    return app


__all__ = [
    "Theme",
    "THEMES",
    "THEME_LABELS",
    "DEFAULT_THEME",
    "COLORS",
    "QSS",
    "apply",
    "build_qss",
    "font_family",
    "off_changed",
    "on_changed",
    "qcolor",
    "rgba",
    "theme",
    "theme_name",
]
