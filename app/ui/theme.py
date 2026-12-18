"""Fluent 设计系统：Windows 11 配色、字号阶梯与全局 QSS。

用法::

    from app.ui import theme
    theme.apply(QApplication.instance(), "system")   # 启动（跟随系统）
    theme.apply(QApplication.instance(), "dark")     # 运行中切换

约定：

- ``THEMES`` 只有 ``light`` / ``dark`` 两套真实调色板；用户可选项多一个
  ``system``（跟随系统），由 :func:`resolve_name` 解析成实际调色板。
- ``apply()`` 会同步更新本模块的大写颜色常量（``theme.TEXT`` 等），
  旧代码无需改动即可跟随主题。
- 需要重绘的浮层（字幕窗、屏幕面板、选区遮罩）用 ``theme.on_changed(fn)``
  注册回调，在主题切换后重新套用内联样式。
- QSS 里的 objectName（``#Card`` / ``#NavBtn`` / ``#PrimaryBtn`` …）是各窗口
  与主题之间的契约，新增控件时优先复用这些名字。
- ``mica=True`` 时窗口外壳透明，交给 DWM 的 Mica 材质透出（仅 Win11 22H2+），
  否则使用纯色背景。

只依赖 PySide6-Essentials。
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QGuiApplication, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QApplication

from app.ui import win_effects


# --------------------------------------------------------------------------
# 调色板（Windows 11 Fluent）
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
    #: 三级文字（更弱的说明文字）
    faint: str = "#8A8A8A"
    #: 卡片在 Mica 上的薄膜色（含 alpha 由 QSS 组合）
    card: str = "#FFFFFF"

    def as_dict(self) -> dict[str, object]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


THEMES: dict[str, Theme] = {
    "light": Theme(
        key="light",
        label="浅色",
        dark=False,
        bg="#F3F3F3",
        bg_deep="#EBEBEB",
        panel="#FFFFFF",
        panel_hover="#F5F5F5",
        elevated="#FFFFFF",
        primary="#0067C0",
        primary_hover="#0F7BD1",
        primary_pressed="#005BA8",
        on_primary="#FFFFFF",
        grad_from="#0067C0",
        grad_to="#0067C0",
        success="#0F7B0F",
        warning="#9D5D00",
        error="#C42B1C",
        text="#1B1B1B",
        muted="#5C5C5C",
        border="#E3E3E3",
        border_strong="#D2D2D2",
        sub_bg="#F3F3F3",
        sub_border="#B6B6B6",
        panel_bg="#FFFFFF",
        faint="#666666",
        card="#FFFFFF",
    ),
    "dark": Theme(
        key="dark",
        label="深色",
        dark=True,
        bg="#202020",
        bg_deep="#1A1A1A",
        panel="#2C2C2C",
        panel_hover="#333333",
        elevated="#2D2D2D",
        primary="#60CDFF",
        primary_hover="#7ED8FF",
        primary_pressed="#48B8E8",
        on_primary="#101010",
        grad_from="#60CDFF",
        grad_to="#60CDFF",
        success="#6CCB5F",
        warning="#FCE100",
        error="#FF99A4",
        text="#F5F5F5",
        muted="#B9B9B9",
        border="#3B3B3B",
        border_strong="#4C4C4C",
        sub_bg="#202020",
        sub_border="#4C4C4C",
        panel_bg="#2C2C2C",
        faint="#9A9A9A",
        card="#2C2C2C",
    ),
}

#: 用户可选主题（含"跟随系统"）
THEME_CHOICES: list[tuple[str, str]] = [
    ("system", "跟随系统"),
    ("light", "浅色"),
    ("dark", "深色"),
]
THEME_LABELS = THEME_CHOICES

#: 默认选项：跟随系统
DEFAULT_THEME = "system"

#: 当前实际调色板名（light / dark）
_name: str = "light"
#: 当前用户选择（可能为 system）
_choice: str = DEFAULT_THEME
_mica: bool = False

_listeners: list[Callable[[str], None]] = []


def resolve_name(choice: str) -> str:
    """把用户选择（system / light / dark）解析成真实调色板 key。"""
    if choice == "system":
        return "light" if win_effects.system_uses_light_theme() else "dark"
    if choice in THEMES:
        return choice
    return "light"


def _sync_globals(t: Theme) -> None:
    g = globals()
    for f in fields(t):
        if f.name in ("key", "label", "dark"):
            continue
        g[f.name.upper()] = getattr(t, f.name)


_sync_globals(THEMES[_name])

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

#: Segoe UI Variable 是 Win11 的系统字体；中文回退微软雅黑
FONT_FAMILY_CANDIDATES = (
    "Segoe UI Variable Text",
    "Segoe UI",
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "Arial",
)
FONT_DISPLAY_CANDIDATES = (
    "Segoe UI Variable Display",
    "Segoe UI",
    "Microsoft YaHei UI",
    "Microsoft YaHei",
)

#: 正文字号（px）
DEFAULT_FONT_SIZE = 13


def _refresh_colors() -> None:
    t = THEMES[_name]
    COLORS.clear()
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
def _pick(candidates: tuple[str, ...], default: str = "Segoe UI") -> str:
    try:
        families = set(QFontDatabase.families())
    except Exception:  # noqa: BLE001 - 字体数据库不可用时直接回退
        families = set()
    for fam in candidates:
        if fam in families:
            return fam
    return default


def font_family() -> str:
    """正文西文字体（Segoe UI Variable Text）。"""
    return _pick(FONT_FAMILY_CANDIDATES)


def display_font_family() -> str:
    """标题西文字体（Segoe UI Variable Display）。"""
    return _pick(FONT_DISPLAY_CANDIDATES)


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
    """当前实际调色板名（light / dark）。"""
    return _name


def theme_choice() -> str:
    """当前用户选择（system / light / dark）。"""
    return _choice


def is_mica() -> bool:
    return _mica


def on_changed(callback: Callable[[str], None]) -> None:
    """注册主题切换回调（参数为新的调色板 key）。重复注册会被忽略。"""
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
# 勾选图标（QSS 里没有矢量勾，运行时画一张 PNG）
# --------------------------------------------------------------------------
_CHECK_CACHE: dict[str, str] = {}


def check_icon(color: str, size: int = 14) -> str:
    """生成勾选图标并返回 QSS ``url()`` 可用的正斜杠路径；失败返回空串。"""
    if QGuiApplication.instance() is None:
        return ""
    key = f"{color}-{size}"
    cached = _CHECK_CACHE.get(key)
    if cached and Path(cached).exists():
        return cached
    try:
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(color), 1.9)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        f = size / 14.0
        p.drawPolyline(
            [
                QPointF(3.0 * f, 7.2 * f),
                QPointF(5.8 * f, 10.2 * f),
                QPointF(11.2 * f, 4.2 * f),
            ]
        )
        p.end()
        out_dir = Path(tempfile.gettempdir()) / "simul_theme"
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"check_{color.strip('#')}_{size}.png"
        pm.save(str(path), "PNG")
        url = str(path).replace("\\", "/")
        _CHECK_CACHE[key] = url
        return url
    except Exception:  # noqa: BLE001
        return ""


# --------------------------------------------------------------------------
# QSS
# --------------------------------------------------------------------------
def _font_css() -> str:
    """QSS 用的字体名；导入期尚无 QApplication 时返回静态回退值。"""
    if QGuiApplication.instance() is None:
        return "Segoe UI"
    return font_family()


def build_qss(t: Theme, mica: bool = False) -> str:
    """按主题生成全局 QSS（objectName 契约见模块文档）。"""
    family = _font_css()
    # Mica 模式下外壳透明，只给内容层薄膜色
    shell = "transparent" if mica else t.bg
    nav_bg = rgba(t.bg_deep, 0.34) if mica else t.bg_deep
    bar_bg = rgba(t.bg_deep, 0.28) if mica else t.bg_deep
    card_bg = rgba(t.panel, 0.76) if mica else t.panel
    input_bg = rgba(t.elevated, 0.90) if mica else t.elevated
    field_bg = rgba(t.text, 0.035) if t.dark else rgba("#000000", 0.030)
    hover_layer = rgba("#FFFFFF", 0.055) if t.dark else rgba("#000000", 0.042)
    pressed_layer = rgba("#FFFFFF", 0.030) if t.dark else rgba("#000000", 0.020)
    check = check_icon("#FFFFFF" if not t.dark else "#101010")
    check_css = f"image: url({check});" if check else "image: none;"
    # 数字框箭头由 _SpinMixin 在 paintEvent 里画：QSS 的 ::up-arrow 图片在 Windows
    # 原生样式下不渲染，只会在框角留下半截默认三角
    arrow_css = (
        "QSpinBox::up-arrow, QDoubleSpinBox::up-arrow,\n"
        "QSpinBox::down-arrow, QDoubleSpinBox::down-arrow { image: none; }\n"
    )
    accent_border = rgba(t.primary, 0.55)

    return f"""
* {{ outline: 0; }}
QWidget {{
    color: {t.text};
    background: transparent;
    font-family: "{family}", "Microsoft YaHei UI";
}}
QMainWindow, QDialog {{ background: {shell}; }}
QToolTip {{
    background: {t.panel};
    color: {t.text};
    border: 1px solid {t.border};
    border-radius: 4px;
    padding: 6px 9px;
    font-size: 12px;
}}

/* ---------------- 外框 / 标题栏 ---------------- */
#Root {{
    background: {shell};
    border: 1px solid {rgba(t.text, 0.10)};
    border-radius: 8px;
}}
#TitleBar {{ background: {bar_bg}; }}
#LogoMark {{
    background: {t.primary};
    border-radius: 6px;
    color: {t.on_primary};
    font-size: 13px;
    font-weight: 600;
}}
#AppTitle {{
    color: {t.text};
    font-size: 13px;
    font-weight: 600;
}}
#AppSubtitle {{ color: {t.muted}; font-size: 11px; }}
#VersionChip {{ color: {t.faint}; font-size: 11px; }}
#WinBtn, #WinCloseBtn {{
    background: transparent;
    border: none;
    border-radius: 4px;
    color: {t.text};
    font-size: 12px;
    padding: 0px;
    min-width: 44px;
    max-width: 44px;
    min-height: 30px;
    max-height: 30px;
}}
#WinBtn:hover {{ background: {hover_layer}; }}
#WinBtn:pressed {{ background: {pressed_layer}; }}
#WinCloseBtn:hover {{ background: #C42B1C; color: #FFFFFF; }}
#WinBtn:focus, #WinCloseBtn:focus {{
    border: 1px solid {t.primary};
    background: {hover_layer};
}}
#TitleState {{
    color: {t.muted};
    font-size: 12px;
}}

/* ---------------- 侧栏 ---------------- */
#NavBar {{
    background: {nav_bg};
    border: none;
    border-right: 1px solid {rgba(t.text, 0.08)};
}}
#NavSection {{
    color: {t.faint};
    font-size: 11px;
    font-weight: 400;
    padding: 0 10px;
}}
#NavBtn {{
    background: transparent;
    border: none;
    color: {t.text};
    text-align: left;
    padding: 7px 10px 7px 12px;
    font-size: 13px;
    border-radius: 4px;
    border-left: 3px solid transparent;
}}
#NavBtn:hover {{ background: {hover_layer}; }}
#NavBtn:checked {{
    background: {hover_layer};
    border-left: 3px solid {t.primary};
    font-weight: 600;
}}
#NavHint {{ color: {t.faint}; font-size: 11px; }}
#NavFoot {{ background: transparent; border: none; }}

/* ---------------- 内容区 / 页头 ---------------- */
#ContentArea {{ background: {shell}; }}
#PageTitle {{
    color: {t.text};
    font-size: 26px;
    font-weight: 600;
}}
#PageDesc {{ color: {t.muted}; font-size: 13px; }}
#Eyebrow {{ color: {t.muted}; font-size: 11px; }}
#Hint {{ color: {t.muted}; font-size: 12px; }}
#Muted {{ color: {t.muted}; }}
#SectionTitle {{
    color: {t.text};
    font-size: 14px;
    font-weight: 600;
}}
#Divider {{ background: {rgba(t.text, 0.08)}; max-height: 1px; min-height: 1px; border: none; }}
/* 设置页底栏：保存按钮不再悬在最后一张卡片下面 */
#SettingsFoot {{
    background: {rgba(t.text, 0.025)};
    border: none;
    border-top: 1px solid {rgba(t.text, 0.08)};
}}

/* ---------------- 卡片 / 指标 ---------------- */
#Card {{
    background: {card_bg};
    border: 1px solid {rgba(t.text, 0.08)};
    border-radius: 8px;
}}
#CardAccent {{ background: {t.primary}; border-radius: 1px; min-width: 2px; max-width: 2px; }}
#CardTitle {{
    color: {t.text};
    font-size: 14px;
    font-weight: 600;
}}
#CardHint {{ color: {t.muted}; font-size: 12px; }}
#StatCard {{ background: transparent; border: none; }}
#StatValue {{
    color: {t.text};
    font-size: 22px;
    font-weight: 600;
}}
#StatLabel {{ color: {t.muted}; font-size: 11px; }}
#MetricValue {{
    color: {t.text};
    font-size: 15px;
    font-weight: 600;
}}
#MetricLabel {{ color: {t.muted}; font-size: 12px; }}
#PathLabel {{
    color: {t.muted};
    background: {field_bg};
    border: 1px solid {rgba(t.text, 0.08)};
    border-radius: 4px;
    padding: 6px 10px;
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 12px;
}}

/* ---------------- 整页阅读 ---------------- */
#ReaderRoot {{
    background: {t.panel};
    border: 1px solid {rgba(t.text, 0.12)};
    border-radius: 8px;
}}
#ReaderHeader {{ background: {t.panel}; border-bottom: 1px solid {rgba(t.text, 0.08)}; }}
#ReaderTitle {{
    color: {t.text};
    font-size: 15px;
    font-weight: 600;
}}
#ReaderMeta {{ color: {t.faint}; font-size: 12px; }}
#ReaderBody {{ background: {t.panel}; }}
#ReaderPara {{ color: {t.text}; }}
#ReaderSrc {{ color: {t.muted}; }}
#ReaderHeading {{ color: {t.text}; font-weight: 600; }}
#ReaderStatus {{ color: {t.faint}; font-size: 12px; }}

/* ---------------- 按钮 ---------------- */
QPushButton {{
    background: {input_bg};
    border: 1px solid {rgba(t.text, 0.10)};
    border-bottom-color: {rgba(t.text, 0.18)};
    border-radius: 4px;
    color: {t.text};
    padding: 5px 14px;
    font-size: 13px;
    min-height: 20px;
}}
QPushButton:hover {{ background: {t.panel_hover}; }}
QPushButton:pressed {{ background: {pressed_layer}; color: {t.muted}; }}
/* 键盘焦点环：全窗口 outline:0 之后，Tab 走到按钮上必须还能看见焦点 */
QPushButton:focus {{
    border: 1px solid {t.primary};
    border-bottom: 2px solid {t.primary};
}}
QPushButton:disabled {{
    background: {rgba(t.text, 0.03)};
    border-color: {rgba(t.text, 0.10)};
    color: {t.faint};
}}
#PrimaryBtn {{
    background: {t.primary};
    border: 1px solid {rgba(t.text, 0.10)};
    border-bottom-color: rgba(0, 0, 0, 0.20);
    color: {t.on_primary};
    font-weight: 600;
    padding: 5px 18px;
    min-height: 20px;
    border-radius: 4px;
}}
#PrimaryBtn:hover {{ background: {t.primary_hover}; }}
#PrimaryBtn:pressed {{ background: {t.primary_pressed}; }}
#PrimaryBtn:focus {{ border: 1px solid {rgba(t.text, 0.55)}; }}
#PrimaryBtn:disabled {{
    background: {rgba(t.text, 0.05)};
    border-color: {rgba(t.text, 0.10)};
    color: {t.faint};
}}
#DangerBtn {{
    background: {rgba(t.error, 0.10)};
    border: 1px solid {rgba(t.error, 0.45)};
    color: {t.error};
    padding: 5px 18px;
    min-height: 20px;
    border-radius: 4px;
    font-weight: 600;
}}
#DangerBtn:hover {{ background: {rgba(t.error, 0.16)}; }}
#DangerBtn:pressed {{ background: {rgba(t.error, 0.22)}; }}
#DangerBtn:focus {{ border: 1px solid {t.error}; }}
#DangerBtn:disabled {{
    background: {rgba(t.text, 0.03)};
    border-color: {rgba(t.text, 0.10)};
    color: {t.faint};
    font-weight: 400;
}}
#GhostBtn {{
    background: transparent;
    border: 1px solid {rgba(t.text, 0.10)};
    color: {t.muted};
    padding: 5px 12px;
    min-height: 20px;
    border-radius: 4px;
}}
#GhostBtn:hover {{ background: {hover_layer}; color: {t.text}; }}
#GhostBtn:checked {{ background: {hover_layer}; color: {t.text}; border-color: {accent_border}; }}
#GhostBtn:focus, #SmallBtn:focus, #IconBtn:focus {{
    border: 1px solid {t.primary};
    color: {t.text};
}}
#LinkBtn:focus {{ color: {t.text}; text-decoration: underline; }}
#LinkBtn {{
    background: transparent;
    border: none;
    color: {t.primary};
    padding: 2px 4px;
}}
#LinkBtn:hover {{ color: {t.primary_hover}; }}
#SmallBtn {{
    background: transparent;
    border: 1px solid {rgba(t.text, 0.10)};
    border-radius: 4px;
    color: {t.text};
    padding: 0px;
    font-size: 12px;
    min-height: 18px;
}}
#SmallBtn:hover {{ background: {hover_layer}; }}
#IconBtn {{
    background: transparent;
    border: none;
    border-radius: 4px;
    color: {t.muted};
    padding: 0px;
    min-width: 32px;
    max-width: 32px;
    min-height: 28px;
    max-height: 28px;
}}
#IconBtn:hover {{ background: {hover_layer}; color: {t.text}; }}

/* ---------------- 输入类 ---------------- */
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
    background: {input_bg};
    border: 1px solid {rgba(t.text, 0.10)};
    border-bottom-color: {rgba(t.text, 0.22)};
    border-radius: 4px;
    color: {t.text};
    padding: 5px 9px;
    min-height: 20px;
    max-height: 20px;
    selection-background-color: {t.primary};
    selection-color: {t.on_primary};
}}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    background: {t.panel_hover};
}}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-bottom: 2px solid {t.primary};
    padding-bottom: 3px;
}}
QCheckBox:focus {{ color: {t.primary}; }}
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background: {rgba(t.text, 0.03)};
    color: {t.faint};
    border-color: {rgba(t.text, 0.06)};
}}
QComboBox::drop-down {{ border: none; width: 26px; background: transparent; }}
/* 数字框内部的 QLineEdit 不再套一层输入框样式（否则出现双层边框） */
QAbstractSpinBox > QLineEdit {{
    background: transparent;
    border: none;
    border-radius: 0;
    padding: 0px 4px 0px 0px;
    min-height: 0px;
    max-height: 20px;
}}
QComboBox QAbstractItemView {{
    background: {t.panel};
    border: 1px solid {rgba(t.text, 0.12)};
    border-radius: 8px;
    color: {t.text};
    selection-background-color: {t.primary};
    selection-color: {t.on_primary};
    padding: 4px;
    outline: 0;
    font-size: 13px;
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 20px;
    height: 12px;
    border: none;
    background: transparent;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 20px;
    height: 12px;
    border: none;
    background: transparent;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {hover_layer};
}}
{arrow_css}
QCheckBox {{ spacing: 8px; color: {t.text}; font-size: 13px; }}
QCheckBox::indicator {{
    width: 18px;
    height: 18px;
    border-radius: 4px;
    border: 1px solid {rgba(t.text, 0.42)};
    background: {input_bg};
}}
QCheckBox::indicator:hover {{ border-color: {t.primary}; }}
QCheckBox::indicator:checked {{
    background: {t.primary};
    border-color: {t.primary};
    {check_css}
}}
QCheckBox:disabled {{ color: {t.faint}; }}
QRadioButton {{ spacing: 8px; color: {t.text}; font-size: 13px; }}
QSlider::groove:horizontal {{ height: 4px; background: {rgba(t.text, 0.20)}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {t.primary}; border-radius: 2px; }}
QSlider::handle:horizontal {{
    background: {t.primary};
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}
QSlider::handle:horizontal:hover {{ background: {t.primary_hover}; }}

/* ---------------- 表格 / 列表 ---------------- */
QTableWidget, QTableView, QListWidget {{
    background: transparent;
    alternate-background-color: transparent;
    border: none;
    color: {t.text};
    gridline-color: transparent;
    selection-background-color: {rgba(t.primary, 0.14)};
    selection-color: {t.text};
}}
QTableWidget::item, QListWidget::item {{
    padding: 5px 8px;
    border: none;
    border-bottom: 1px solid {rgba(t.text, 0.06)};
}}
QTableWidget::item:selected, QListWidget::item:selected {{
    background: {rgba(t.primary, 0.14)};
    color: {t.text};
}}
QHeaderView::section {{
    background: transparent;
    color: {t.muted};
    border: none;
    border-bottom: 1px solid {rgba(t.text, 0.10)};
    padding: 6px 8px;
    font-size: 12px;
    font-weight: 400;
}}
QTableCornerButton::section {{ background: transparent; border: none; }}

/* ---------------- 进度条 / 模型行 ---------------- */
QProgressBar {{
    background: {rgba(t.text, 0.10)};
    border: none;
    border-radius: 3px;
    color: {t.muted};
    font-size: 11px;
    text-align: center;
    min-height: 8px;
    max-height: 8px;
}}
QProgressBar::chunk {{ background: {t.primary}; border-radius: 3px; }}
QProgressBar#ModelBar {{ min-height: 8px; max-height: 8px; }}
#ModelRow {{ border: none; border-bottom: 1px solid {rgba(t.text, 0.06)}; }}

/* ---------------- 滚动条 ---------------- */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{
    background: {rgba(t.text, 0.36)};
    border-radius: 3px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{ background: {rgba(t.text, 0.52)}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{
    background: {rgba(t.text, 0.36)};
    border-radius: 3px;
    min-width: 28px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0px; height: 0px; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}

/* ---------------- 日志 / 文本 ---------------- */
QPlainTextEdit {{
    background: {field_bg};
    border: 1px solid {rgba(t.text, 0.07)};
    border-radius: 6px;
    color: {t.muted};
    font-family: "Consolas", "Cascadia Mono", monospace;
    font-size: 12px;
    padding: 8px;
    selection-background-color: {t.primary};
    selection-color: {t.on_primary};
}}
QTextEdit {{
    background: {field_bg};
    border: 1px solid {rgba(t.text, 0.07)};
    border-radius: 6px;
    color: {t.text};
    padding: 8px;
}}

/* ---------------- 状态 / 徽标 ---------------- */
#Dot {{ font-size: 11px; }}
#Badge, #Chip {{
    background: {rgba(t.text, 0.06)};
    border: none;
    border-radius: 4px;
    padding: 3px 8px;
    font-size: 11px;
    color: {t.muted};
}}
#BadgeOk, #ChipOk {{
    background: {rgba(t.success, 0.12)};
    border: none;
    border-radius: 4px;
    padding: 3px 8px;
    font-size: 11px;
    color: {t.success};
}}
#BadgeOff, #ChipWarn {{
    background: {rgba(t.warning, 0.14)};
    border: none;
    border-radius: 4px;
    padding: 3px 8px;
    font-size: 11px;
    color: {t.warning};
}}
#StatusBar {{
    background: {bar_bg};
    border: none;
    border-top: 1px solid {rgba(t.text, 0.08)};
}}
#StatusText {{ color: {t.faint}; font-size: 12px; }}
#UpdateBanner {{
    background: {rgba(t.primary, 0.10)};
    border: none;
    border-bottom: 1px solid {rgba(t.primary, 0.28)};
}}
#UpdateBannerText {{ color: {t.text}; font-size: 12px; }}
/* 横幅底色带主色，描边太浅会看不见 */
#UpdateBanner #GhostBtn {{ border-color: {rgba(t.text, 0.30)}; color: {t.text}; }}
/* 启动时热键被占用的提醒条：警示色底，与更新提示条区分开 */
#WarnBanner {{
    background: {rgba(t.warning, 0.12)};
    border: none;
    border-bottom: 1px solid {rgba(t.warning, 0.40)};
}}
#WarnBannerText {{ color: {t.text}; font-size: 12px; }}
#WarnBanner #GhostBtn {{ border-color: {rgba(t.text, 0.30)}; color: {t.text}; }}

/* ---------------- 菜单 ---------------- */
QMenu {{
    background: {t.panel};
    border: 1px solid {rgba(t.text, 0.12)};
    border-radius: 8px;
    padding: 4px;
}}
QMenu::item {{
    padding: 6px 24px 6px 12px;
    border-radius: 4px;
    color: {t.text};
    font-size: 13px;
}}
QMenu::item:selected {{ background: {hover_layer}; }}
QMenu::separator {{ height: 1px; background: {rgba(t.text, 0.08)}; margin: 4px 8px; }}
QMenuBar {{ background: {bar_bg}; color: {t.text}; }}
QSizeGrip {{ background: transparent; }}
"""


QSS = build_qss(THEMES[_name])


# --------------------------------------------------------------------------
# 应用
# --------------------------------------------------------------------------
def _build_palette(t: Theme) -> QPalette:
    """QPalette 兜底：QSS 覆盖不到的原生控件也跟随主题。"""
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor(t.bg))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(t.text))
    pal.setColor(QPalette.ColorRole.Base, QColor(t.elevated))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(t.panel))
    pal.setColor(QPalette.ColorRole.Text, QColor(t.text))
    pal.setColor(QPalette.ColorRole.Button, QColor(t.elevated))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor(t.text))
    pal.setColor(QPalette.ColorRole.BrightText, QColor("#FFFFFF"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(t.primary))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(t.on_primary))
    pal.setColor(QPalette.ColorRole.ToolTipBase, QColor(t.panel))
    pal.setColor(QPalette.ColorRole.ToolTipText, QColor(t.text))
    pal.setColor(QPalette.ColorRole.Link, QColor(t.primary))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(t.faint))
    disabled = QPalette.ColorGroup.Disabled
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
        QPalette.ColorRole.HighlightedText,
    ):
        pal.setColor(disabled, role, QColor(t.faint))
    return pal


def apply(
    app: "QApplication | None" = None,
    name: str | None = None,
    mica: bool | None = None,
) -> QApplication:
    """应用主题；``name`` 可为 system / light / dark（省略时沿用当前选择）。"""
    global _name, _choice, _mica, QSS
    if app is None:
        app = QApplication.instance()
    if app is None:
        raise RuntimeError("theme.apply() 需要已创建的 QApplication")

    if name is None:
        name = getattr(app, "_simul_theme_choice", None) or _choice
    if name not in ("system", "light", "dark"):
        name = DEFAULT_THEME
    resolved = resolve_name(name)
    if mica is not None:
        _mica = bool(mica) and win_effects.MICA_SUPPORTED
    _choice = name
    _name = resolved
    t = THEMES[resolved]
    _sync_globals(t)
    _refresh_colors()
    QSS = build_qss(t, mica=_mica)

    try:
        app.setStyle("Fusion")
    except Exception:  # noqa: BLE001 - 无 Fusion 时继续
        pass
    app.setPalette(_build_palette(t))
    family = font_family()
    font = QFont(family)
    font.setPixelSize(DEFAULT_FONT_SIZE)
    font.setHintingPreference(QFont.HintingPreference.PreferDefaultHinting)
    app.setFont(font)
    app.setStyleSheet(QSS)
    app.setProperty("simulTheme", resolved)
    setattr(app, "_simul_theme_name", resolved)
    setattr(app, "_simul_theme_choice", name)
    setattr(app, "_simul_theme_font", family)
    _notify()
    return app


def set_mica(enabled: bool) -> None:
    """切换 Mica 模式并重刷 QSS（需已 apply 过）。"""
    global _mica, QSS
    enabled = bool(enabled) and win_effects.MICA_SUPPORTED
    if enabled == _mica:
        return
    _mica = enabled
    app = QApplication.instance()
    if app is None:
        return
    QSS = build_qss(THEMES[_name], mica=_mica)
    app.setStyleSheet(QSS)
    _notify()


__all__ = [
    "Theme",
    "THEMES",
    "THEME_CHOICES",
    "THEME_LABELS",
    "DEFAULT_THEME",
    "DEFAULT_FONT_SIZE",
    "COLORS",
    "QSS",
    "apply",
    "build_qss",
    "check_icon",
    "display_font_family",
    "font_family",
    "is_mica",
    "off_changed",
    "on_changed",
    "qcolor",
    "resolve_name",
    "rgba",
    "set_mica",
    "theme",
    "theme_choice",
    "theme_name",
]
