"""主题调色板回归测试（unittest，不依赖 pytest）。

覆盖三块：

1. 主题目录：THEME_CHOICES 顺序 / 唯一 / 标签，THEMES 字段完整，QSS 可生成；
2. 对比度：新增传统色与高对比度主题的正文、弱化文字、主色按钮、语义色、描边；
3. 真实 QApplication：逐个 ``theme.apply`` 新主题、跟随系统、切回浅色。

没有 PySide6 时整份测试会 skip（theme.py 本身依赖 PySide6）；有 PySide6 但
不需要 QApplication 的目录 / 对比度 / QSS 检查仍可在无显示环境运行。

运行::

    $env:PYTHONIOENCODING='utf-8'
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_theme_palettes -v
"""
from __future__ import annotations

import os
import re
import unittest
from dataclasses import fields
from unittest import mock

try:  # pragma: no cover - 缺失 PySide6 的环境走 skip
    from PySide6.QtWidgets import QApplication

    from app.ui import theme
except Exception:  # noqa: BLE001 - 测试必须能在无 Qt 环境优雅跳过
    QApplication = None  # type: ignore[assignment]
    theme = None  # type: ignore[assignment]
    HAS_QT = False
else:
    HAS_QT = True

REQUIRES_QT = unittest.skipUnless(HAS_QT, "需要 PySide6")

#: 既有前三项：id 与显示名都不能变
BASE_CHOICES = [("system", "跟随系统"), ("light", "浅色"), ("dark", "深色")]

#: 用户点名要的三套传统色
USER_PALETTES = ("shiliu", "ziluolan", "dongfang")
#: 自选亮色 / 暗色传统色
EXTRA_LIGHT = ("zhuqing", "ehuang", "indigo")
EXTRA_DARK = ("dai", "yaqing", "songhua")
#: 两套高对比度
CONTRAST = ("contrast_light", "contrast_dark")
NEW_IDS = USER_PALETTES + EXTRA_LIGHT + EXTRA_DARK + CONTRAST
#: 期望的完整顺序：基础三项 → 亮色系 → 暗色系 → 高对比度
EXPECTED_IDS = ["system", "light", "dark", *USER_PALETTES, *EXTRA_LIGHT, *EXTRA_DARK, *CONTRAST]

HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


# --------------------------------------------------------------------------
# WCAG 2.x 相对亮度 / 对比度（独立实现，不复用 theme.py 的 QColor，避免自证）
# --------------------------------------------------------------------------
def _rgb(hex_color: str) -> tuple[int, int, int]:
    value = hex_color.strip().lstrip("#")
    if len(value) != 6:
        raise ValueError(f"不是 6 位十六进制颜色：{hex_color!r}")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def relative_luminance(hex_color: str) -> float:
    """WCAG 相对亮度（sRGB 线性化）。"""

    def linear(channel: int) -> float:
        c = channel / 255.0
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(v) for v in _rgb(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg: str, bg: str) -> float:
    """前 / 背景对比度，1.0 ~ 21.0。"""
    a, b = relative_luminance(fg), relative_luminance(bg)
    if a < b:
        a, b = b, a
    return (a + 0.05) / (b + 0.05)


def blend(fg: str, bg: str, alpha: float) -> str:
    """把 fg 以 alpha 叠在 bg 上，返回混合后的 #rrggbb（用于徽标淡底）。"""
    f, b = _rgb(fg), _rgb(bg)
    return "#" + "".join(
        f"{round(fv * alpha + bv * (1.0 - alpha)):02X}" for fv, bv in zip(f, b)
    )


def _theme(key: str):
    return theme.THEMES[key]


# --------------------------------------------------------------------------
# 1. 主题目录 / 字段 / QSS（无需 QApplication）
# --------------------------------------------------------------------------
@REQUIRES_QT
class ThemeCatalogTests(unittest.TestCase):
    def test_choices_keep_base_order_and_are_unique(self):
        choices = theme.THEME_CHOICES
        self.assertIs(theme.THEME_LABELS, theme.THEME_CHOICES)
        self.assertEqual(choices[:3], BASE_CHOICES, "前三个选项必须保持 跟随系统/浅色/深色")
        ids = [cid for cid, _ in choices]
        labels = [label for _, label in choices]
        self.assertEqual(len(ids), len(set(ids)), f"主题 id 重复：{ids}")
        self.assertEqual(len(labels), len(set(labels)), f"主题显示名重复：{labels}")
        self.assertTrue(all(label.strip() for label in labels))
        # 要求的主题族齐备；自选色至少 3 套
        self.assertTrue(set(USER_PALETTES) <= set(ids), "缺少用户建议的三种传统色")
        self.assertTrue(set(CONTRAST) <= set(ids), "缺少 contrast_light / contrast_dark")
        extra = set(ids) - {"system", "light", "dark"} - set(USER_PALETTES) - set(CONTRAST)
        self.assertGreaterEqual(len(extra), 3, "至少还要有 3 套自选传统色")
        # 顺序：基础三项 → 亮色系 → 暗色系 → 高对比度
        self.assertEqual(ids, EXPECTED_IDS)

    def test_every_choice_is_resolvable(self):
        ids = [cid for cid, _ in theme.THEME_CHOICES]
        self.assertEqual(set(theme.THEMES), set(ids) - {"system"})
        self.assertNotIn("system", theme.THEMES, "system 是选择项，不是真实调色板")
        for key, label in theme.THEME_CHOICES:
            with self.subTest(theme=key):
                if key == "system":
                    self.assertIn(theme.resolve_name(key), ("light", "dark"))
                    continue
                self.assertIn(key, theme.THEMES)
                self.assertEqual(theme.resolve_name(key), key, "新主题不应被解析成 system/light/dark")
                self.assertEqual(theme.THEMES[key].key, key)
                self.assertEqual(theme.THEMES[key].label, label)
                self.assertIsInstance(theme.THEMES[key].dark, bool)

    def test_theme_fields_match_dataclass(self):
        field_names = {f.name for f in fields(theme.Theme)}
        self.assertIn("key", field_names)
        self.assertIn("label", field_names)
        self.assertIn("dark", field_names)
        for key, t in theme.THEMES.items():
            with self.subTest(theme=key):
                data = t.as_dict()
                self.assertEqual(set(data), field_names)
                for f in fields(theme.Theme):
                    self.assertTrue(hasattr(t, f.name), f"{key} 缺少字段 {f.name}")
                for name in field_names - {"key", "label", "dark"}:
                    value = getattr(t, name)
                    self.assertIsInstance(value, str, f"{key}.{name} 应为颜色字符串")
                    self.assertRegex(value, HEX_RE, f"{key}.{name}={value!r} 不是 #rrggbb")

    def test_build_qss_for_every_theme(self):
        base_markers = (
            "QMainWindow",
            "#Root",
            "#TitleBar",
            "#Card",
            "#PrimaryBtn",
            "QPushButton",
            "QComboBox",
            "QMenu",
            "QToolTip",
        )
        for key, t in theme.THEMES.items():
            for mica in (False, True):
                with self.subTest(theme=key, mica=mica):
                    qss = theme.build_qss(t, mica=mica)
                    self.assertIsInstance(qss, str)
                    self.assertGreater(len(qss), 10000, "QSS 不应为空壳")
                    self.assertNotIn("{{", qss, "f-string 花括号未展开")
                    self.assertNotIn("}}", qss, "f-string 花括号未展开")
                    for marker in base_markers:
                        self.assertIn(marker, qss, f"{key} 的 QSS 缺少基础规则 {marker}")
            qss = theme.build_qss(t)
            self.assertEqual(qss, theme.build_qss(t), "build_qss 应当可重复生成相同结果")
            self.assertIn(t.primary, qss, f"{key} 的主色未进入 QSS")
            self.assertIn(t.panel, qss, f"{key} 的面板色未进入 QSS")
            self.assertIn(t.text, qss, f"{key} 的正文色未进入 QSS")
            is_hc = key in theme.HIGH_CONTRAST_KEYS
            self.assertEqual(is_hc, key in CONTRAST)
            self.assertEqual("高对比度增强" in qss, is_hc)

    def test_primary_button_uses_gradient_only_when_grad_fields_differ(self):
        # 既有 light/dark 的 grad_from == grad_to == primary：QSS 与旧版逐字节一致（纯色）
        for key in ("light", "dark"):
            qss = theme.build_qss(theme.THEMES[key])
            self.assertNotIn("qlineargradient", qss)
            self.assertIn(f"background: {theme.THEMES[key].primary};", qss)
        for key in NEW_IDS:
            t = _theme(key)
            qss = theme.build_qss(t)
            if t.grad_from == t.grad_to:
                self.assertNotIn("qlineargradient", qss, key)
            else:
                self.assertIn(
                    f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {t.grad_from}, stop:1 {t.grad_to})",
                    qss,
                    f"{key} 未使用 grad_from / grad_to",
                )
        # 高对比度保持纯色，不引入装饰性渐变
        for key in CONTRAST:
            self.assertNotIn("qlineargradient", theme.build_qss(_theme(key)))

    def test_high_contrast_qss_adds_solid_borders_and_hover_layer(self):
        for key in CONTRAST:
            t = _theme(key)
            qss = theme.build_qss(t)
            self.assertIn("高对比度增强", qss)
            tail = qss[qss.index("高对比度增强"):]
            # 实色描边取 border / border_strong，而不是基础 QSS 的 8%~12% 透明字色
            self.assertIn(f"#Root {{ border: 2px solid {t.border_strong}; }}", tail)
            self.assertIn(f"border: 1px solid {t.border}", tail)
            self.assertIn(f"border: 2px solid {t.border_strong}", tail)
            self.assertIn(f"background: {t.panel_hover};", tail)
            self.assertIn(f"selection-background-color: {theme.rgba(t.primary, 0.30)};", tail)
            self.assertIn(f"QMenu {{ border: 1px solid {t.border}; }}", tail)
            self.assertIn(f"QToolTip {{ border: 2px solid {t.border_strong}; }}", tail)
        for key in ("light", "dark", "shiliu", "yaqing"):
            self.assertNotIn("高对比度增强", theme.build_qss(_theme(key)))


# --------------------------------------------------------------------------
# 2. 对比度（纯函数，无需 QApplication）
# --------------------------------------------------------------------------
@REQUIRES_QT
class PaletteContrastTests(unittest.TestCase):
    def test_new_palettes_body_text_and_primary_button(self):
        for key in NEW_IDS:
            t = _theme(key)
            need = 7.0 if key in CONTRAST else 4.5
            with self.subTest(theme=key):
                # 正文：面板、页面底、输入框、悬停底、侧栏、卡片
                for surface_name in ("panel", "bg", "elevated", "panel_hover", "bg_deep", "card"):
                    ratio = contrast_ratio(t.text, getattr(t, surface_name))
                    self.assertGreaterEqual(
                        ratio, need, f"{key} text/{surface_name} = {ratio:.2f} < {need}"
                    )
                # 主色按钮及其悬停 / 按下 / 渐变两端（都显示 on_primary）
                for color_name in ("primary", "primary_hover", "primary_pressed", "grad_from", "grad_to"):
                    ratio = contrast_ratio(t.on_primary, getattr(t, color_name))
                    self.assertGreaterEqual(
                        ratio, need, f"{key} on_primary/{color_name} = {ratio:.2f} < {need}"
                    )
                # 链接 / 焦点色（primary 作为文字）在面板与页面底上
                for surface_name in ("panel", "bg"):
                    ratio = contrast_ratio(t.primary, getattr(t, surface_name))
                    self.assertGreaterEqual(
                        ratio, need, f"{key} primary/{surface_name} = {ratio:.2f} < {need}"
                    )

    def test_new_palettes_muted_and_faint_text(self):
        for key in NEW_IDS:
            t = _theme(key)
            hc = key in CONTRAST
            with self.subTest(theme=key):
                for surface_name in ("panel", "bg", "elevated", "panel_hover", "bg_deep"):
                    ratio = contrast_ratio(t.muted, getattr(t, surface_name))
                    self.assertGreaterEqual(
                        ratio, 4.5 if hc else 3.5, f"{key} muted/{surface_name} = {ratio:.2f}"
                    )
                # 我们的新主题把 muted 都做到 ≥ 4.5:1（高于普通主题的 3.5 下限）
                self.assertGreaterEqual(contrast_ratio(t.muted, t.panel), 4.5, key)
                # 三级文字 faint 用于小号说明（版本号、导航分组标题等）
                for surface_name in ("panel", "bg"):
                    ratio = contrast_ratio(t.faint, getattr(t, surface_name))
                    self.assertGreaterEqual(
                        ratio, 4.5, f"{key} faint/{surface_name} = {ratio:.2f}"
                    )

    def test_high_contrast_muted_text_remains_readable(self):
        for key in CONTRAST:
            t = _theme(key)
            with self.subTest(theme=key):
                for surface_name in ("panel", "bg", "elevated", "panel_hover", "bg_deep", "card"):
                    ratio = contrast_ratio(t.muted, getattr(t, surface_name))
                    self.assertGreaterEqual(
                        ratio, 4.5, f"{key} muted/{surface_name} = {ratio:.2f} < 4.5"
                    )
                self.assertGreaterEqual(contrast_ratio(t.faint, t.panel), 4.5, key)

    def test_semantic_colors_readable_on_panel_and_badge_tint(self):
        for key in NEW_IDS:
            t = _theme(key)
            need = 7.0 if key in CONTRAST else 4.5
            with self.subTest(theme=key):
                for color_name, alpha in (("success", 0.12), ("warning", 0.14), ("error", 0.10)):
                    color = getattr(t, color_name)
                    on_panel = contrast_ratio(color, t.panel)
                    self.assertGreaterEqual(on_panel, need, f"{key} {color_name}/panel = {on_panel:.2f}")
                    # #BadgeOk / #BadgeOff / #DangerBtn 用同色低透明度作底
                    tint = blend(color, t.panel, alpha)
                    on_tint = contrast_ratio(color, tint)
                    self.assertGreaterEqual(
                        on_tint, 4.5, f"{key} {color_name} on {alpha:.0%} tint = {on_tint:.2f}"
                    )

    def test_borders_are_visible(self):
        for key in NEW_IDS:
            t = _theme(key)
            with self.subTest(theme=key):
                if key in CONTRAST:
                    # 高对比度：border / border_strong 对面板、页面底、输入框都必须 ≥ 3:1
                    for surface_name in ("panel", "bg", "elevated"):
                        surface = getattr(t, surface_name)
                        for color_name in ("border", "border_strong"):
                            ratio = contrast_ratio(getattr(t, color_name), surface)
                            self.assertGreaterEqual(
                                ratio, 3.0,
                                f"{key} {color_name}/{surface_name} = {ratio:.2f} < 3.0",
                            )
                else:
                    on_panel = contrast_ratio(t.border, t.panel)
                    on_bg = contrast_ratio(t.border, t.bg)
                    self.assertGreaterEqual(on_panel, 1.4, f"{key} border/panel = {on_panel:.2f}")
                    self.assertGreaterEqual(on_bg, 1.3, f"{key} border/bg = {on_bg:.2f}")
                    strong = contrast_ratio(t.border_strong, t.panel)
                    self.assertGreater(strong, on_panel, f"{key} border_strong 应比 border 更明显")

    def test_high_contrast_surfaces_are_pure_white_or_black(self):
        light = _theme("contrast_light")
        dark = _theme("contrast_dark")
        self.assertFalse(light.dark)
        self.assertTrue(dark.dark)
        for t, pure, ink, on_primary in (
            (light, "#FFFFFF", "#000000", "#FFFFFF"),
            (dark, "#000000", "#FFFFFF", "#000000"),
        ):
            with self.subTest(theme=t.key):
                for name in ("bg", "bg_deep", "panel", "card"):
                    self.assertEqual(getattr(t, name).upper(), pure, f"{t.key}.{name} 应为纯色")
                self.assertEqual(t.text.upper(), ink)
                self.assertEqual(t.on_primary.upper(), on_primary)
                self.assertGreaterEqual(contrast_ratio(t.text, t.panel), 7.0)
                self.assertGreaterEqual(contrast_ratio(t.text, t.bg), 7.0)
                self.assertGreaterEqual(contrast_ratio(t.on_primary, t.primary), 7.0)

    def test_existing_light_dark_keep_baseline_accessibility(self):
        # 既有两套 Fluent 主题不要求达到新主题的余量，但基本可读性不能回退
        for key in ("light", "dark"):
            t = _theme(key)
            with self.subTest(theme=key):
                self.assertGreaterEqual(contrast_ratio(t.text, t.panel), 4.5)
                self.assertGreaterEqual(contrast_ratio(t.muted, t.panel), 3.5)
                self.assertGreaterEqual(contrast_ratio(t.on_primary, t.primary), 4.5)
                self.assertGreaterEqual(contrast_ratio(t.primary, t.panel), 4.5)
                self.assertGreaterEqual(contrast_ratio(t.border, t.panel), 1.2, "描边不能消失")


# --------------------------------------------------------------------------
# 3. 真实 QApplication 的 apply / resolve / 切回
# --------------------------------------------------------------------------
@REQUIRES_QT
class ApplyWithQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 无显示环境也能跑：没有现成 QApplication 时用 offscreen 平台创建
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self._orig_choice = theme.theme_choice()
        self._orig_mica = theme.is_mica()
        # 每个用例从确定的浅色 + 非 Mica 状态起步
        theme.apply(self.app, "light", mica=False)

    def tearDown(self):
        try:
            theme.apply(self.app, self._orig_choice, mica=self._orig_mica)
        except Exception:  # noqa: BLE001 - 清理失败不应掩盖真正的断言失败
            theme.apply(self.app, "light", mica=False)

    def test_apply_each_new_theme_syncs_state_and_globals(self):
        color_fields = [f.name for f in fields(theme.Theme) if f.name not in ("key", "label", "dark")]
        for key in NEW_IDS:
            with self.subTest(theme=key):
                t = theme.THEMES[key]
                theme.apply(self.app, key)
                self.assertEqual(theme.theme_choice(), key)
                self.assertEqual(theme.theme_name(), key)
                self.assertIs(theme.theme(), t)
                self.assertEqual(self.app.property("simulTheme"), key)
                self.assertEqual(getattr(self.app, "_simul_theme_name", None), key)
                self.assertEqual(getattr(self.app, "_simul_theme_choice", None), key)
                self.assertEqual(theme.QSS, theme.build_qss(t))
                self.assertEqual(self.app.styleSheet(), theme.QSS)
                # 模块级大写常量（旧代码直接读 theme.TEXT / theme.PRIMARY …）全部跟着切
                for name in color_fields:
                    self.assertEqual(
                        getattr(theme, name.upper()), getattr(t, name),
                        f"{key}: theme.{name.upper()} 未同步",
                    )
                self.assertEqual(theme.COLORS["primary"], t.primary)
                self.assertEqual(theme.COLORS["text"], t.text)
                self.assertEqual(theme.COLORS["bg"], t.bg)
                self.assertEqual(theme.PRIMARY, t.primary)
                self.assertEqual(theme.ON_PRIMARY, t.on_primary)
                self.assertEqual(theme.FAINT, t.faint)
                self.assertEqual(theme.SUB_BG, t.sub_bg)
                self.assertEqual(theme.PANEL_BG, t.panel_bg)
                self.assertEqual(theme.BORDER_STRONG, t.border_strong)

    def test_listeners_receive_the_new_theme_key(self):
        seen: list[str] = []
        callback = seen.append
        theme.on_changed(callback)
        try:
            for key in ("shiliu", "contrast_dark", "light"):
                theme.apply(self.app, key)
            self.assertEqual(seen[-3:], ["shiliu", "contrast_dark", "light"])
        finally:
            theme.off_changed(callback)

    def test_system_still_follows_os_and_new_keys_bypass_it(self):
        with mock.patch.object(
            theme.win_effects, "system_uses_light_theme", return_value=True
        ) as probe:
            theme.apply(self.app, "system")
            self.assertEqual(theme.theme_choice(), "system")
            self.assertEqual(theme.theme_name(), "light")
            self.assertEqual(self.app.property("simulTheme"), "light")
            self.assertTrue(probe.called)
            probe.reset_mock()
            # 新 key 不能被当成 system / 也不能被白名单回退
            theme.apply(self.app, "shiliu")
            self.assertEqual(theme.theme_choice(), "shiliu")
            self.assertEqual(theme.theme_name(), "shiliu")
            self.assertFalse(probe.called, "传统色主题不应走 system 解析分支")
        with mock.patch.object(
            theme.win_effects, "system_uses_light_theme", return_value=False
        ) as probe:
            theme.apply(self.app, "system")
            self.assertEqual(theme.theme_choice(), "system")
            self.assertEqual(theme.theme_name(), "dark")
            self.assertEqual(self.app.property("simulTheme"), "dark")
            probe.reset_mock()
            theme.apply(self.app, "contrast_dark")
            self.assertEqual(theme.theme_choice(), "contrast_dark")
            self.assertEqual(theme.theme_name(), "contrast_dark")
            self.assertFalse(probe.called, "高对比度暗主题不应只因 dark=True 就解析成 dark")
        self.assertIn(theme.resolve_name("system"), ("light", "dark"))

    def test_switching_back_to_light_restores_fluent_palette(self):
        for key in ("shiliu", "dai", "contrast_dark"):
            with self.subTest(theme=key):
                theme.apply(self.app, key)
                self.assertEqual(theme.theme_name(), key)
                theme.apply(self.app, "light")
                self.assertEqual(theme.theme_choice(), "light")
                self.assertEqual(theme.theme_name(), "light")
                self.assertIs(theme.theme(), theme.THEMES["light"])
                for name in ("bg", "panel", "primary", "text", "muted", "border", "on_primary", "faint"):
                    self.assertEqual(
                        getattr(theme, name.upper()), getattr(theme.THEMES["light"], name)
                    )
                self.assertEqual(theme.QSS, theme.build_qss(theme.THEMES["light"]))
                self.assertEqual(self.app.styleSheet(), theme.QSS)
                self.assertNotIn("高对比度增强", theme.QSS)

    def test_unknown_theme_falls_back_and_reapply_keeps_choice(self):
        theme.apply(self.app, "definitely-not-a-theme")
        self.assertEqual(theme.theme_choice(), theme.DEFAULT_THEME)
        self.assertIn(theme.theme_name(), ("light", "dark"))
        theme.apply(self.app, "dai")
        self.assertEqual(theme.theme_choice(), "dai")
        # name=None 时沿用 app 上记录的选择（不能把 dai 回落成 system / light）
        theme.apply(self.app)
        self.assertEqual(theme.theme_choice(), "dai")
        self.assertEqual(theme.theme_name(), "dai")
        self.assertEqual(self.app.property("simulTheme"), "dai")

    def test_contrast_theme_applies_high_contrast_qss(self):
        for key in CONTRAST:
            with self.subTest(theme=key):
                theme.apply(self.app, key)
                self.assertIn("高对比度增强", self.app.styleSheet())
                t = theme.THEMES[key]
                self.assertEqual(theme.TEXT, t.text)
                self.assertEqual(theme.BG, t.bg)
                self.assertIs(theme.THEMES[theme.theme_name()], t)

if __name__ == "__main__":
    unittest.main(verbosity=2)
