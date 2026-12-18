"""Fluent 设计系统：Windows 11 配色、字号阶梯与全局 QSS。

用法::

    from app.ui import theme
    theme.apply(QApplication.instance(), "system")   # 启动（跟随系统）
    theme.apply(QApplication.instance(), "dark")     # 运行中切换

约定：

- ``THEMES`` 收录全部真实调色板：Fluent ``light`` / ``dark``、九套中国传统色
  （``shiliu`` / ``ziluolan`` / ``dongfang`` / ``zhuqing`` / ``ehuang`` / ``indigo``
  为亮色，``dai`` / ``yaqing`` / ``songhua`` 为暗色），以及两套高对比度
  ``contrast_light`` / ``contrast_dark``。用户可选项多一个 ``system``（跟随系统），
  由 :func:`resolve_name` 解析成 ``light`` / ``dark``。
- ``apply()`` 会同步更新本模块的大写颜色常量（``theme.TEXT`` 等），
  旧代码无需改动即可跟随主题。
- 需要重绘的浮层（字幕窗、屏幕面板、选区遮罩）用 ``theme.on_changed(fn)``
  注册回调，在主题切换后重新套用内联样式。
- QSS 里的 objectName（``#Card`` / ``#NavBtn`` / ``#PrimaryBtn`` …）是各窗口
  与主题之间的契约，新增控件时优先复用这些名字。
- 高对比度主题在基础 QSS 之后追加 :func:`_high_contrast_qss` 增强层：实色描边、
  实色悬停层与更醒目的选中底色；既有 ``light`` / ``dark`` 的 QSS 保持原样。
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
    # ------------------------------------------------------------------
    # 中国传统色 · 亮色系
    # 浅色底取传统色加白/提亮，主色取深色块；主色均压到白字 ≥ 4.5:1。
    # ------------------------------------------------------------------
    # 石榴裙 · 暖纸：明月珰 #D6D4CD 作侧栏暖灰，石榴裙 #B3392F 作主色（白字 5.9:1）
    "shiliu": Theme(
        key="shiliu",
        label="石榴裙 · 暖纸",
        dark=False,
        bg="#E9E5DC",
        bg_deep="#D6D4CD",
        panel="#FAF7F0",
        panel_hover="#F0EBE1",
        elevated="#FFFDF8",
        primary="#B3392F",
        primary_hover="#C04438",
        primary_pressed="#8F2C24",
        on_primary="#FFFFFF",
        grad_from="#B3392F",
        grad_to="#A9342B",
        success="#2E6B3A",
        warning="#845600",
        error="#A62B20",
        text="#2A211C",
        muted="#5D5349",
        border="#CCC4B4",
        border_strong="#A99D8B",
        sub_bg="#FAF7F0",
        sub_border="#8B7A66",
        panel_bg="#FAF7F0",
        faint="#64574B",
        card="#FAF7F0",
    ),
    # 雪青 · 紫罗兰：雪青 #BDB5D7 作强描边，紫罗兰 #7356B1 作主色（白字 5.7:1）
    "ziluolan": Theme(
        key="ziluolan",
        label="雪青 · 紫罗兰",
        dark=False,
        bg="#E9E5F3",
        bg_deep="#D5CEE7",
        panel="#FBF9FF",
        panel_hover="#EFEBF8",
        elevated="#FFFFFF",
        primary="#7356B1",
        primary_hover="#7B5DBA",
        primary_pressed="#5B4097",
        on_primary="#FFFFFF",
        grad_from="#7356B1",
        grad_to="#6A4DA8",
        success="#2E6B44",
        warning="#845600",
        error="#A52B37",
        text="#241C38",
        muted="#51466B",
        border="#CFC6E0",
        border_strong="#BDB5D7",
        sub_bg="#FBF9FF",
        sub_border="#8F80B5",
        panel_bg="#FBF9FF",
        faint="#5D5278",
        card="#FBF9FF",
    ),
    # 浅云 · 东方既白：浅云 #EDEDF4 作底，东方既白 #8EA4CA 作强调描边；
    # 主色用同色相压深的板岩蓝 #3F5E96（白字 6.5:1），避免浅蓝配白字不达标。
    "dongfang": Theme(
        key="dongfang",
        label="浅云 · 东方既白",
        dark=False,
        bg="#EDEDF4",
        bg_deep="#DFE1EC",
        panel="#FAFBFE",
        panel_hover="#EEF0F8",
        elevated="#FFFFFF",
        primary="#3F5E96",
        primary_hover="#4B6CA6",
        primary_pressed="#334E80",
        on_primary="#FFFFFF",
        grad_from="#3F5E96",
        grad_to="#3A578E",
        success="#1F6B4A",
        warning="#7F5600",
        error="#A52B32",
        text="#1C2433",
        muted="#46536B",
        border="#CBD1DF",
        border_strong="#8EA4CA",
        sub_bg="#FAFBFE",
        sub_border="#8EA4CA",
        panel_bg="#FAFBFE",
        faint="#566277",
        card="#FAFBFE",
    ),
    # 竹青 · 新绿：竹青 #789262 作强描边，主色压深为 #4E6B3B（白字 6.0:1）
    "zhuqing": Theme(
        key="zhuqing",
        label="竹青 · 新绿",
        dark=False,
        bg="#EDF2E6",
        bg_deep="#D9E3CD",
        panel="#FAFCF6",
        panel_hover="#F0F5E9",
        elevated="#FFFFFF",
        primary="#4E6B3B",
        primary_hover="#5A7A45",
        primary_pressed="#40592F",
        on_primary="#FFFFFF",
        grad_from="#4E6B3B",
        grad_to="#486336",
        success="#2C6B2F",
        warning="#7D5500",
        error="#9E2F25",
        text="#1E2A16",
        muted="#4A5941",
        border="#C4D0B6",
        border_strong="#789262",
        sub_bg="#FAFCF6",
        sub_border="#789262",
        panel_bg="#FAFCF6",
        faint="#58684D",
        card="#FAFCF6",
    ),
    # 鹅黄 · 春晓：鹅黄 #F2D98C 的暖调作侧栏，主色取深琥珀 #8A6414（白字 5.4:1）
    "ehuang": Theme(
        key="ehuang",
        label="鹅黄 · 春晓",
        dark=False,
        bg="#FBF5E3",
        bg_deep="#F3E8C2",
        panel="#FFFDF6",
        panel_hover="#FAF2DB",
        elevated="#FFFFFF",
        primary="#8A6414",
        primary_hover="#906915",
        primary_pressed="#72520D",
        on_primary="#FFFFFF",
        grad_from="#8A6414",
        grad_to="#805B10",
        success="#3A6B25",
        warning="#805400",
        error="#A52B2B",
        text="#302815",
        muted="#655840",
        border="#E0D3A9",
        border_strong="#C9A94F",
        sub_bg="#FFFDF6",
        sub_border="#C9A94F",
        panel_bg="#FFFDF6",
        faint="#726043",
        card="#FFFDF6",
    ),
    # 靛青 · 月白：月白 #EAF1F6 作底，靛青 #177CB0 收进主按钮渐变的末端；
    # 纯色主色用略深的 #156F9E，让白字与浅底上的链接都达到 AA。
    "indigo": Theme(
        key="indigo",
        label="靛青 · 月白",
        dark=False,
        bg="#EAF1F6",
        bg_deep="#D3E3EE",
        panel="#FAFDFF",
        panel_hover="#EEF5FA",
        elevated="#FFFFFF",
        primary="#156F9E",
        primary_hover="#126A97",
        primary_pressed="#0E5A82",
        on_primary="#FFFFFF",
        grad_from="#156F9E",
        grad_to="#177CB0",
        success="#1F6B4A",
        warning="#7E5600",
        error="#A52B32",
        text="#132833",
        muted="#455C6B",
        border="#C1D2DE",
        border_strong="#7FA6BF",
        sub_bg="#FAFDFF",
        sub_border="#6E95AD",
        panel_bg="#FAFDFF",
        faint="#4F6574",
        card="#FAFDFF",
    ),
    # ------------------------------------------------------------------
    # 中国传统色 · 暗色系（主色为浅色，on_primary 用深墨色）
    # ------------------------------------------------------------------
    # 黛色 · 墨紫：黛色 #4A4266 作描边，月白紫 #C4B2F0 作主色（深字 9.5:1）
    "dai": Theme(
        key="dai",
        label="黛色 · 墨紫",
        dark=True,
        bg="#1C1927",
        bg_deep="#14111D",
        panel="#2A2439",
        panel_hover="#332C45",
        elevated="#332D45",
        primary="#C4B2F0",
        primary_hover="#D6C8FA",
        primary_pressed="#AD98E3",
        on_primary="#191322",
        grad_from="#C4B2F0",
        grad_to="#B8A4E8",
        success="#79D6A0",
        warning="#F2C66D",
        error="#FF9AA7",
        text="#F1EDF8",
        muted="#BDB5CE",
        border="#4A4266",
        border_strong="#655B8A",
        sub_bg="#1C1927",
        sub_border="#7A719D",
        panel_bg="#2A2439",
        faint="#A69DBB",
        card="#2A2439",
    ),
    # 鸦青 · 琥珀：鸦青 #424C50 作描边，琥珀 #CA6924 压在主按钮按下态，
    # 主色用提亮的琥珀 #E5A45B（墨字 8.6:1），暗底上依旧醒目。
    "yaqing": Theme(
        key="yaqing",
        label="鸦青 · 琥珀",
        dark=True,
        bg="#11181B",
        bg_deep="#0C1214",
        panel="#1B2529",
        panel_hover="#243136",
        elevated="#26333A",
        primary="#E5A45B",
        primary_hover="#F0B673",
        primary_pressed="#CA6924",
        on_primary="#1C1207",
        grad_from="#E5A45B",
        grad_to="#D9974C",
        success="#7BD89A",
        warning="#F2C66D",
        error="#FF9A9A",
        text="#EEF2F2",
        muted="#B2C0C2",
        border="#424C50",
        border_strong="#627175",
        sub_bg="#11181B",
        sub_border="#7F9196",
        panel_bg="#1B2529",
        faint="#94A6A9",
        card="#1B2529",
    ),
    # 松花 · 墨绿：松花 #BCE672 直接作主色（墨字 11.8:1），底色压到深墨绿
    "songhua": Theme(
        key="songhua",
        label="松花 · 墨绿",
        dark=True,
        bg="#131C16",
        bg_deep="#0D1510",
        panel="#1D2A21",
        panel_hover="#26362B",
        elevated="#283A2E",
        primary="#BCE672",
        primary_hover="#CEEF8D",
        primary_pressed="#A6D45D",
        on_primary="#13200E",
        grad_from="#BCE672",
        grad_to="#B2DE66",
        success="#7CDB96",
        warning="#F5C66B",
        error="#FF9B9B",
        text="#EEF5EA",
        muted="#B9CBB7",
        border="#3A4F41",
        border_strong="#5E7A64",
        sub_bg="#131C16",
        sub_border="#80997F",
        panel_bg="#1D2A21",
        faint="#9FB39D",
        card="#1D2A21",
    ),
    # ------------------------------------------------------------------
    # 高对比度（WCAG AAA）：纯白 / 纯黑表面，正文 21:1，描边 ≥ 4.5:1。
    # build_qss 会为这两个 key 追加实色描边与悬停层（见 HIGH_CONTRAST_KEYS）。
    # ------------------------------------------------------------------
    "contrast_light": Theme(
        key="contrast_light",
        label="高对比度 · 亮",
        dark=False,
        bg="#FFFFFF",
        bg_deep="#FFFFFF",
        panel="#FFFFFF",
        panel_hover="#E6E6E6",
        elevated="#FFFFFF",
        primary="#003C99",
        primary_hover="#002F7A",
        primary_pressed="#001F55",
        on_primary="#FFFFFF",
        grad_from="#003C99",
        grad_to="#003C99",
        success="#006400",
        warning="#7A3E00",
        error="#B00020",
        text="#000000",
        muted="#404040",
        border="#767676",
        border_strong="#000000",
        sub_bg="#FFFFFF",
        sub_border="#000000",
        panel_bg="#FFFFFF",
        faint="#4F4F4F",
        card="#FFFFFF",
    ),
    "contrast_dark": Theme(
        key="contrast_dark",
        label="高对比度 · 暗",
        dark=True,
        bg="#000000",
        bg_deep="#000000",
        panel="#000000",
        panel_hover="#262626",
        elevated="#0E0E0E",
        primary="#7CDBFF",
        primary_hover="#A6E8FF",
        primary_pressed="#5CC8EE",
        on_primary="#000000",
        grad_from="#7CDBFF",
        grad_to="#7CDBFF",
        success="#58E58A",
        warning="#FFD24D",
        error="#FF8A8A",
        text="#FFFFFF",
        muted="#D0D0D0",
        border="#9A9A9A",
        border_strong="#FFFFFF",
        sub_bg="#000000",
        sub_border="#FFFFFF",
        panel_bg="#000000",
        faint="#B8B8B8",
        card="#000000",
    ),
}

#: 用户可选主题（含"跟随系统"）
THEME_CHOICES: list[tuple[str, str]] = [
    ("system", "跟随系统"),
    ("light", "浅色"),
    ("dark", "深色"),
    # 中国传统色 · 亮色系
    ("shiliu", "石榴裙 · 暖纸"),
    ("ziluolan", "雪青 · 紫罗兰"),
    ("dongfang", "浅云 · 东方既白"),
    ("zhuqing", "竹青 · 新绿"),
    ("ehuang", "鹅黄 · 春晓"),
    ("indigo", "靛青 · 月白"),
    # 中国传统色 · 暗色系
    ("dai", "黛色 · 墨紫"),
    ("yaqing", "鸦青 · 琥珀"),
    ("songhua", "松花 · 墨绿"),
    # 高对比度（无障碍）
    ("contrast_light", "高对比度 · 亮"),
    ("contrast_dark", "高对比度 · 暗"),
]
THEME_LABELS = THEME_CHOICES

#: 高对比度主题 key：build_qss 会为它们追加实色描边/悬停层
HIGH_CONTRAST_KEYS: tuple[str, ...] = ("contrast_light", "contrast_dark")

#: 默认选项：跟随系统
DEFAULT_THEME = "system"

#: 当前实际调色板名（THEMES 的 key）
_name: str = "light"
#: 当前用户选择（可能为 system）
_choice: str = DEFAULT_THEME
_mica: bool = False

_listeners: list[Callable[[str], None]] = []


def resolve_name(choice: str) -> str:
    """把用户选择解析成真实调色板 key。

    ``system`` 按系统亮暗解析成 ``light`` / ``dark``；命中 ``THEMES`` 的选择
    （包括传统色与高对比度主题）原样返回；未知值回退 ``light``。
    """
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
    """当前实际调色板名（``THEMES`` 的 key）。"""
    return _name


def theme_choice() -> str:
    """当前用户选择（``system`` 或某个 ``THEMES`` 的 key）。"""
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


def _high_contrast_qss(t: Theme) -> str:
    """高对比度主题在基础 QSS 之后追加的增强层。

    基础 QSS 大量使用 ``rgba(text, 0.08)`` 这类淡描边与 4%~6% 的悬停层，适合
    Fluent，却达不到高对比度的要求。这里用 ``border`` / ``border_strong``
    （对面板 ≥ 3:1 的实色）和 ``panel_hover`` 等实色覆盖相应规则；只对
    ``HIGH_CONTRAST_KEYS`` 追加，既有 ``light`` / ``dark`` 的 QSS 与改动前逐字节一致。
    """
    # 表格 / 列表选中：主色 30% 叠在面板上，正文与灰色列仍保持可读
    sel_bg = rgba(t.primary, 0.30)
    return f"""
/* ================= 高对比度增强（仅 contrast_* 主题） ================= */
/* ---------- 外框 / 标题栏 / 侧栏 ---------- */
#Root {{ border: 2px solid {t.border_strong}; }}
#TitleBar {{ border-bottom: 1px solid {t.border}; }}
#NavBar {{ border-right: 1px solid {t.border}; }}
#WinBtn:hover, #WinBtn:pressed {{ background: {t.panel_hover}; color: {t.text}; }}
#WinBtn:focus, #WinCloseBtn:focus {{
    border: 2px solid {t.primary};
    background: {t.panel_hover};
}}
#WinCloseBtn:hover {{ background: {t.error}; color: {t.on_primary}; }}
#NavBtn:hover {{ background: {t.panel_hover}; }}
#NavBtn:checked {{
    background: {t.panel_hover};
    border-left: 3px solid {t.primary};
}}
#Divider {{ background: {t.border}; }}
#SettingsFoot {{ background: transparent; border-top: 1px solid {t.border}; }}
#Card {{ border: 1px solid {t.border}; }}
#PathLabel {{ border: 1px solid {t.border}; }}
#ReaderRoot {{ border: 1px solid {t.border}; }}
#ReaderHeader {{ border-bottom: 1px solid {t.border}; }}
#ModelRow {{ border-bottom: 1px solid {t.border}; }}
#StatusBar {{ border-top: 1px solid {t.border}; }}

/* ---------- 按钮 ---------- */
QPushButton {{
    background: {t.elevated};
    border: 1px solid {t.border};
    border-bottom: 2px solid {t.border_strong};
    color: {t.text};
}}
QPushButton:hover {{ background: {t.panel_hover}; }}
QPushButton:pressed {{ background: {t.panel_hover}; color: {t.text}; }}
QPushButton:focus {{ border: 2px solid {t.primary}; }}
QPushButton:disabled {{
    background: {t.elevated};
    border: 1px solid {t.border};
    color: {t.faint};
}}
#PrimaryBtn {{
    background: {t.primary};
    border: 1px solid {t.text};
    color: {t.on_primary};
}}
#PrimaryBtn:hover {{ background: {t.primary_hover}; }}
#PrimaryBtn:pressed {{ background: {t.primary_pressed}; }}
#PrimaryBtn:focus {{ border: 2px solid {t.text}; }}
#PrimaryBtn:disabled {{
    background: {t.elevated};
    border: 1px solid {t.border};
    color: {t.faint};
}}
#DangerBtn {{ border: 2px solid {t.error}; }}
#DangerBtn:hover {{ background: {rgba(t.error, 0.16)}; }}
#DangerBtn:pressed {{ background: {rgba(t.error, 0.22)}; }}
#DangerBtn:focus {{ border: 2px solid {t.text}; }}
#DangerBtn:disabled {{
    background: {t.elevated};
    border: 1px solid {t.border};
    color: {t.faint};
}}
#GhostBtn {{ border: 1px solid {t.border}; color: {t.muted}; }}
#GhostBtn:hover {{ background: {t.panel_hover}; color: {t.text}; }}
#GhostBtn:checked {{
    background: {t.panel_hover};
    border: 2px solid {t.primary};
    color: {t.text};
}}
#GhostBtn:focus, #SmallBtn:focus, #IconBtn:focus {{
    border: 2px solid {t.primary};
    color: {t.text};
}}
#SmallBtn {{ border: 1px solid {t.border}; color: {t.text}; }}
#SmallBtn:hover {{ background: {t.panel_hover}; }}
#IconBtn {{ color: {t.muted}; }}
#IconBtn:hover {{ background: {t.panel_hover}; color: {t.text}; }}
#LinkBtn {{ color: {t.primary}; }}
#LinkBtn:hover {{ color: {t.primary_hover}; }}

/* ---------- 输入类 ---------- */
QComboBox, QLineEdit, QSpinBox, QDoubleSpinBox {{
    background: {t.elevated};
    border: 1px solid {t.border};
    border-bottom: 2px solid {t.border_strong};
    color: {t.text};
}}
QComboBox:hover, QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    background: {t.panel_hover};
}}
QComboBox:focus, QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-bottom: 2px solid {t.primary};
    padding-bottom: 3px;
}}
QComboBox:disabled, QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background: {rgba(t.text, 0.04)};
    border: 1px solid {rgba(t.text, 0.08)};
    color: {rgba(t.text, 0.38)};
}}
QComboBox QAbstractItemView {{ border: 1px solid {t.border}; }}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {t.panel_hover};
}}
QCheckBox::indicator {{ border: 2px solid {t.border}; background: {t.elevated}; }}
QCheckBox::indicator:hover {{ border-color: {t.primary}; }}
QCheckBox::indicator:checked {{ background: {t.primary}; border-color: {t.primary}; }}
QCheckBox:disabled {{ color: {rgba(t.text, 0.38)}; }}
QCheckBox::indicator:disabled {{ border-color: {rgba(t.text, 0.18)}; background: {rgba(t.text, 0.04)}; }}
QSlider::groove:horizontal {{ background: {t.border}; }}

/* ---------- 表格 / 列表 ---------- */
/* 主窗口会给单元格单独 setForeground：选中底色保持浅色可读，不改成主色反白 */
QTableWidget, QTableView, QListWidget {{
    selection-background-color: {sel_bg};
    selection-color: {t.text};
}}
QTableWidget::item, QListWidget::item {{ border-bottom: 1px solid {t.border}; }}
QTableWidget::item:selected, QListWidget::item:selected {{
    background: {sel_bg};
    color: {t.text};
}}
QHeaderView::section {{
    border-bottom: 1px solid {t.border_strong};
    color: {t.muted};
}}

/* ---------- 进度 / 滚动 / 文本区 ---------- */
QProgressBar {{ background: {rgba(t.text, 0.25)}; color: {t.text}; }}
QProgressBar::chunk {{ background: {t.primary}; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{ background: {t.border}; }}
QScrollBar::handle:vertical:hover {{ background: {t.border_strong}; }}
QPlainTextEdit, QTextEdit {{ border: 1px solid {t.border}; }}
QPlainTextEdit:focus, QTextEdit:focus {{ border: 2px solid {t.primary}; }}

/* ---------- 提示条 / 徽标 ---------- */
#UpdateBanner {{
    background: {rgba(t.primary, 0.16)};
    border-bottom: 2px solid {t.primary};
}}
#WarnBanner {{
    background: {rgba(t.warning, 0.18)};
    border-bottom: 2px solid {t.warning};
}}
#UpdateBanner #GhostBtn, #WarnBanner #GhostBtn {{
    border-color: {t.border_strong};
    color: {t.text};
}}

/* ---------- 菜单 / 提示 ---------- */
QMenu {{ border: 1px solid {t.border}; }}
QMenu::item:selected {{ background: {t.panel_hover}; }}
QMenu::separator {{ background: {t.border}; }}
QToolTip {{ border: 2px solid {t.border_strong}; }}
"""


def build_qss(t: Theme, mica: bool = False) -> str:
    """按主题生成全局 QSS（objectName 契约见模块文档）。"""
    family = _font_css()
    # Mica 模式下外壳透明，只给内容层薄膜色
    shell = "transparent" if mica else t.bg
    nav_bg = rgba(t.bg_deep, 0.34) if mica else t.bg_deep
    bar_bg = rgba(t.bg_deep, 0.28) if mica else t.bg_deep
    card_bg = rgba(t.card, 0.76) if mica else t.card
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
    # 主按钮底色：grad_from == grad_to（既有 light/dark、高对比度）保持纯色，
    # 传统色主题可用极轻的上下渐变增加层次；两端都按 on_primary 校验过对比度。
    if t.grad_from == t.grad_to:
        primary_bg = t.primary
    else:
        primary_bg = (
            "qlineargradient(x1:0, y1:0, x2:0, y2:1, "
            f"stop:0 {t.grad_from}, stop:1 {t.grad_to})"
        )

    qss = f"""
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
    background: {primary_bg};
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
    if t.key in HIGH_CONTRAST_KEYS:
        qss += _high_contrast_qss(t)
    return qss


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
    """应用主题；``name`` 可为 system 或 ``THEMES`` 的任意 key（省略时沿用当前选择）。"""
    global _name, _choice, _mica, QSS
    if app is None:
        app = QApplication.instance()
    if app is None:
        raise RuntimeError("theme.apply() 需要已创建的 QApplication")

    if name is None:
        name = getattr(app, "_simul_theme_choice", None) or _choice
    if name != "system" and name not in THEMES:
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
    "HIGH_CONTRAST_KEYS",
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
