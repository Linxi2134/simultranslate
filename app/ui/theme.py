"""深色专业主题：调色板常量 + 全局 QSS + 字体。

用法::

    from app.ui import theme
    theme.apply(QApplication.instance())

只依赖 PySide6-Essentials。所有颜色以大写常量导出，供各窗口在自定义绘制 /
富文本中使用；QSS 中通过 ``#Card`` / ``#PrimaryBtn`` 等 objectName 生效。
"""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

# --------------------------------------------------------------------------
# 调色板
# --------------------------------------------------------------------------
BG = "#14171c"            # 窗口背景
BG_DEEP = "#0f1216"       # 更深的区域（日志、表格底色）
PANEL = "#1c2027"         # 面板 / 卡片
PANEL_HOVER = "#232833"   # 面板悬停
ELEVATED = "#252b35"      # 浮起元素（输入框、菜单）
PRIMARY = "#4c8dff"       # 主色（科技蓝）
PRIMARY_HOVER = "#6aa1ff"
PRIMARY_PRESSED = "#3a76e0"
SUCCESS = "#34c759"
WARNING = "#ff9f0a"
ERROR = "#ff453a"
TEXT = "#e6e9ef"          # 主文字
MUTED = "#8b93a1"         # 次要文字
BORDER = "#2a303b"
BORDER_STRONG = "#3a4250"

#: 供代码引用的颜色表（便于序列化 / 文档展示）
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


def font_family() -> str:
    """优先中文字体，缺失则回退 Segoe UI。"""
    try:
        families = set(QFontDatabase.families())
    except Exception:  # noqa: BLE001 - 字体数据库不可用时直接回退
        families = set()
    for name in FONT_FAMILY_CANDIDATES:
        if name in families:
            return name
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


# --------------------------------------------------------------------------
# QSS
# --------------------------------------------------------------------------
QSS = f"""
* {{
    outline: 0;
}}
QWidget {{
    color: {TEXT};
    background: transparent;
}}
QMainWindow, QDialog {{
    background: {BG};
}}
QToolTip {{
    background: {ELEVATED};
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 6px;
    padding: 5px 8px;
}}

/* ---------------- 结构 ---------------- */
#Root {{
    background: {BG};
    border: 1px solid {BORDER_STRONG};
    border-radius: 10px;
}}
#TitleBar {{
    background: {BG_DEEP};
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
    border-bottom: 1px solid {BORDER};
}}
#AppTitle {{
    color: {TEXT};
    font-size: 12pt;
    font-weight: 600;
}}
#AppSubtitle {{
    color: {MUTED};
    font-size: 9pt;
}}
#NavBar {{
    background: {BG_DEEP};
    border-right: 1px solid {BORDER};
    border-bottom-left-radius: 10px;
}}
#NavBtn {{
    background: transparent;
    border: none;
    border-left: 3px solid transparent;
    color: {MUTED};
    text-align: left;
    padding: 11px 16px;
    font-size: 10.5pt;
    border-radius: 0;
}}
#NavBtn:hover {{
    background: {PANEL};
    color: {TEXT};
}}
#NavBtn:checked {{
    background: {PANEL};
    color: {TEXT};
    border-left: 3px solid {PRIMARY};
    font-weight: 600;
}}
#StatusBar {{
    background: {BG_DEEP};
    border-top: 1px solid {BORDER};
    border-bottom-left-radius: 10px;
    border-bottom-right-radius: 10px;
}}
#ContentArea {{
    background: {BG};
}}
#WinBtn {{
    background: transparent;
    border: none;
    border-radius: 6px;
    color: {MUTED};
    font-size: 12pt;
    padding: 0px;
    min-width: 34px;
    max-width: 34px;
    min-height: 26px;
    max-height: 26px;
}}
#WinBtn:hover {{
    background: {PANEL_HOVER};
    color: {TEXT};
}}
#WinCloseBtn {{
    background: transparent;
    border: none;
    border-radius: 6px;
    color: {MUTED};
    font-size: 12pt;
    min-width: 34px;
    max-width: 34px;
    min-height: 26px;
    max-height: 26px;
}}
#WinCloseBtn:hover {{
    background: {ERROR};
    color: #ffffff;
}}

/* ---------------- 卡片 / 标题 ---------------- */
#Card {{
    background: {PANEL};
    border: 1px solid {BORDER};
    border-radius: 10px;
}}
#CardTitle {{
    color: {TEXT};
    font-size: 11pt;
    font-weight: 600;
}}
#SectionTitle {{
    color: {MUTED};
    font-size: 9.5pt;
    font-weight: 600;
}}
#Muted {{
    color: {MUTED};
}}
#Hint {{
    color: {MUTED};
    font-size: 9pt;
}}
#MetricValue {{
    color: {TEXT};
    font-size: 15pt;
    font-weight: 600;
}}
#MetricLabel {{
    color: {MUTED};
    font-size: 9pt;
}}
#PageTitle {{
    color: {TEXT};
    font-size: 16pt;
    font-weight: 600;
}}
#PageDesc {{
    color: {MUTED};
    font-size: 9.5pt;
}}
#PathLabel {{
    color: {TEXT};
    background: {BG_DEEP};
    border: 1px solid {BORDER};
    border-radius: 6px;
    padding: 7px 10px;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 9pt;
}}

/* ---------------- 按钮 ---------------- */
QPushButton {{
    background: {ELEVATED};
    border: 1px solid {BORDER_STRONG};
    border-radius: 7px;
    color: {TEXT};
    padding: 7px 16px;
    font-size: 10pt;
}}
QPushButton:hover {{
    background: {PANEL_HOVER};
    border-color: {PRIMARY};
}}
QPushButton:pressed {{
    background: {PANEL};
}}
QPushButton:disabled {{
    background: {PANEL};
    border-color: {BORDER};
    color: {MUTED};
}}
#PrimaryBtn {{
    background: {PRIMARY};
    border: 1px solid {PRIMARY};
    color: #0b1220;
    font-weight: 600;
    padding: 8px 22px;
}}
#PrimaryBtn:hover {{
    background: {PRIMARY_HOVER};
    border-color: {PRIMARY_HOVER};
}}
#PrimaryBtn:pressed {{
    background: {PRIMARY_PRESSED};
}}
#PrimaryBtn:disabled {{
    background: {PANEL};
    border-color: {BORDER};
    color: {MUTED};
}}
#DangerBtn {{
    background: {ELEVATED};
    border: 1px solid {ERROR};
    color: {ERROR};
    font-weight: 600;
    padding: 8px 22px;
}}
#DangerBtn:hover {{
    background: {rgba(ERROR, 0.16)};
}}
#DangerBtn:disabled {{
    background: {PANEL};
    border-color: {BORDER};
    color: {MUTED};
}}
#GhostBtn {{
    background: transparent;
    border: 1px solid {BORDER_STRONG};
    color: {MUTED};
    padding: 5px 12px;
}}
#GhostBtn:hover {{
    color: {TEXT};
    border-color: {PRIMARY};
}}
#SmallBtn {{
    padding: 4px 10px;
    font-size: 9pt;
    border-radius: 6px;
}}

/* ---------------- 输入类 ---------------- */
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
    background: {ELEVATED};
    border: 1px solid {BORDER_STRONG};
    border-radius: 7px;
    color: {TEXT};
    padding: 6px 10px;
    min-height: 20px;
    selection-background-color: {PRIMARY};
    selection-color: #0b1220;
}}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: {PRIMARY};
}}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {PRIMARY};
}}
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background: {PANEL};
    color: {MUTED};
    border-color: {BORDER};
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
    background: transparent;
}}
QComboBox QAbstractItemView {{
    background: {ELEVATED};
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    color: {TEXT};
    selection-background-color: {PRIMARY};
    selection-color: #0b1220;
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
QCheckBox {{
    spacing: 8px;
    color: {TEXT};
}}
QCheckBox::indicator {{
    width: 17px;
    height: 17px;
    border-radius: 5px;
    border: 1px solid {BORDER_STRONG};
    background: {ELEVATED};
}}
QCheckBox::indicator:hover {{
    border-color: {PRIMARY};
}}
QCheckBox::indicator:checked {{
    background: {PRIMARY};
    border-color: {PRIMARY};
    image: none;
}}
QCheckBox:disabled {{
    color: {MUTED};
}}
QRadioButton {{
    spacing: 8px;
    color: {TEXT};
}}
QSlider::groove:horizontal {{
    height: 4px;
    background: {BORDER_STRONG};
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {PRIMARY};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    background: {TEXT};
    width: 14px;
    height: 14px;
    margin: -6px 0;
    border-radius: 7px;
}}
QSlider::handle:horizontal:hover {{
    background: {PRIMARY_HOVER};
}}

/* ---------------- 表格 / 列表 ---------------- */
QTableWidget, QTableView, QListWidget {{
    background: {BG_DEEP};
    alternate-background-color: {PANEL};
    border: 1px solid {BORDER};
    border-radius: 8px;
    color: {TEXT};
    gridline-color: {BORDER};
    selection-background-color: {rgba(PRIMARY, 0.22)};
    selection-color: {TEXT};
}}
QTableWidget::item, QListWidget::item {{
    padding: 6px 8px;
    border: none;
}}
QTableWidget::item:selected, QListWidget::item:selected {{
    background: {rgba(PRIMARY, 0.22)};
    color: {TEXT};
}}
QHeaderView::section {{
    background: {PANEL};
    color: {MUTED};
    border: none;
    border-bottom: 1px solid {BORDER};
    padding: 6px 8px;
    font-size: 9pt;
    font-weight: 600;
}}
QTableCornerButton::section {{
    background: {PANEL};
    border: none;
}}

/* ---------------- 滚动条 ---------------- */
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {BORDER_STRONG};
    border-radius: 5px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: {MUTED};
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {BORDER_STRONG};
    border-radius: 5px;
    min-width: 28px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    width: 0px;
    height: 0px;
}}
QScrollBar::add-page, QScrollBar::sub-page {{
    background: transparent;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}

/* ---------------- 日志 ---------------- */
QPlainTextEdit {{
    background: {BG_DEEP};
    border: 1px solid {BORDER};
    border-radius: 8px;
    color: #b8c0cc;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 9pt;
    padding: 8px;
    selection-background-color: {PRIMARY};
    selection-color: #0b1220;
}}
QTextEdit {{
    background: {BG_DEEP};
    border: 1px solid {BORDER};
    border-radius: 8px;
    color: {TEXT};
    padding: 8px;
}}

/* ---------------- 状态灯 / 徽标 ---------------- */
#Dot {{
    font-size: 12pt;
}}
#Badge {{
    background: {ELEVATED};
    border: 1px solid {BORDER_STRONG};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 8.5pt;
    color: {MUTED};
}}
#BadgeOk {{
    background: {rgba(SUCCESS, 0.14)};
    border: 1px solid {rgba(SUCCESS, 0.45)};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 8.5pt;
    color: {SUCCESS};
}}
#BadgeOff {{
    background: {rgba(WARNING, 0.12)};
    border: 1px solid {rgba(WARNING, 0.40)};
    border-radius: 9px;
    padding: 2px 9px;
    font-size: 8.5pt;
    color: {WARNING};
}}

/* ---------------- 菜单 ---------------- */
QMenu {{
    background: {ELEVATED};
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    padding: 6px;
}}
QMenu::item {{
    padding: 7px 22px 7px 14px;
    border-radius: 5px;
    color: {TEXT};
}}
QMenu::item:selected {{
    background: {PRIMARY};
    color: #0b1220;
}}
QMenu::separator {{
    height: 1px;
    background: {BORDER};
    margin: 5px 8px;
}}
QMenuBar {{
    background: {BG_DEEP};
    color: {TEXT};
}}
"""


def _build_palette() -> QPalette:
    """QPalette 兜底：QSS 覆盖不到的原生控件（tooltip/menu 阴影等）也用深色。"""
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(BG))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Base, QColor(BG_DEEP))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(PANEL))
    pal.setColor(QPalette.ColorRole.Text, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Button, QColor(ELEVATED))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(PRIMARY))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#0b1220"))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(ELEVATED))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(TEXT))
    pal.setColor(QPalette.ColorRole.Link, QColor(PRIMARY))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(MUTED))
    disabled = QPalette.ColorGroup.Disabled
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
        QPalette.ColorRole.HighlightedText,
    ):
        pal.setColor(disabled, role, QColor(MUTED))
    return pal


def apply(app: "QApplication | None" = None) -> QApplication:
    """应用 Fusion 风格、深色调色板、中文字体与全局 QSS。

    ``app`` 省略时取 ``QApplication.instance()``（必须已创建）。
    """
    if app is None:
        app = QApplication.instance()
    if app is None:
        raise RuntimeError("theme.apply() 需要已创建的 QApplication")
    try:
        app.setStyle("Fusion")
    except Exception:  # noqa: BLE001 - 无 Fusion 时继续
        pass
    app.setPalette(_build_palette())
    family = font_family()
    font = QFont(family)
    font.setPointSize(DEFAULT_FONT_SIZE)
    font.setHintingPreference(QFont.HintingPreference.PreferDefaultHinting)
    app.setFont(font)
    app.setStyleSheet(QSS)
    # 记住实际使用的字体族，供日志/文档输出
    setattr(app, "_simul_theme_font", family)
    return app


__all__ = [
    "BG",
    "BG_DEEP",
    "PANEL",
    "PANEL_HOVER",
    "ELEVATED",
    "PRIMARY",
    "PRIMARY_HOVER",
    "PRIMARY_PRESSED",
    "SUCCESS",
    "WARNING",
    "ERROR",
    "TEXT",
    "MUTED",
    "BORDER",
    "BORDER_STRONG",
    "COLORS",
    "QSS",
    "apply",
    "font_family",
    "qcolor",
    "rgba",
]
