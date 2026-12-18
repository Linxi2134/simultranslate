"""app.i18n（英文界面静态文案）回归测试 —— unittest，不依赖 pytest。

覆盖三块：
1. 纯函数：``normalize_language`` / ``tr`` 的默认、显式中文、英文与未知文案；
2. 翻译表质量：条目数、非空、值不等同键、值不含中文、字面量无重复键、关键条目；
3. Qt walker（无 PySide6 时整类 skip，用 offscreen 平台）：标签/按钮/复选框、
   placeholder、tooltip、窗口标题、下拉项（信号与 currentIndex 不变）、表头、
   页签、分组标题、SpinBox 后缀、菜单 action、幂等、zh no-op、异常隔离。

运行::

    $env:PYTHONIOENCODING='utf-8'
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_i18n -v
"""
from __future__ import annotations

import ast
import os
import re
import unittest
from pathlib import Path

from app.i18n import (
    DEFAULT_LANGUAGE,
    EN_MESSAGES,
    LANGUAGES,
    apply_language,
    normalize_language,
    tr,
)

try:  # pragma: no cover - 缺 PySide6 的环境走 skip
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QGroupBox,
        QLabel,
        QLineEdit,
        QMenu,
        QPlainTextEdit,
        QPushButton,
        QSpinBox,
        QTableWidget,
        QTableWidgetItem,
        QTabWidget,
        QTextEdit,
        QVBoxLayout,
        QWidget,
    )
except Exception:  # noqa: BLE001 - 测试必须能在无 Qt 环境优雅跳过
    HAS_QT = False
else:
    HAS_QT = True

REQUIRES_QT = unittest.skipUnless(HAS_QT, "需要 PySide6")

#: 汉字（含扩展 A 与兼容区）；用于“英文值里不许残留中文”的断言
CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")

#: 翻译表里唯一允许不含汉字的键：语言下拉里的外语原名（同样是静态选项文案）
NON_CJK_KEYS = {"한국어", "Français", "Deutsch", "Español", "Русский"}


class TestNormalizeLanguage(unittest.TestCase):
    """语言值规整：英文的各种写法都落到 en，其它一律 zh。"""

    def test_english_variants(self):
        for value in ("en", "EN", "En", "en-US", "en_US", " en-US ", "en-us.UTF-8", "EN_gb"):
            with self.subTest(value=value):
                self.assertEqual(normalize_language(value), "en")

    def test_chinese_and_unknown_fall_back_to_zh(self):
        for value in (None, "", "zh", "ZH", "zh-CN", "zh_CN", "中文", "english", "eng", "fr", " en us", 123, object()):
            with self.subTest(value=value):
                self.assertEqual(normalize_language(value), "zh")

    def test_configured_languages_round_trip(self):
        self.assertEqual(normalize_language(LANGUAGES[0][0]), "zh")
        self.assertEqual(normalize_language(LANGUAGES[1][0]), "en")


class TestTr(unittest.TestCase):
    """tr：中文默认原样返回；英文精确匹配；未知文案与怪输入绝不抛异常。"""

    def test_default_and_chinese_return_original(self):
        for lang in (None, "", "zh", "zh-CN", "ZH"):
            with self.subTest(lang=lang):
                self.assertEqual(tr("开始同传", lang), "开始同传")
                self.assertEqual(tr("还没收录的文案", lang), "还没收录的文案")

    def test_default_language_is_chinese(self):
        self.assertEqual(DEFAULT_LANGUAGE, "zh")
        self.assertEqual(tr("保存配置"), "保存配置")

    def test_english_translates_known_entries(self):
        self.assertEqual(tr("同传小译", "en"), "SimulTranslate")
        self.assertEqual(tr("开始同传", "en"), "Start Interpreting")
        self.assertEqual(tr("保存配置", "en"), "Save Settings")
        self.assertEqual(tr("关闭", "en"), "Close")
        self.assertEqual(tr("开始同传", "EN-us"), "Start Interpreting")

    def test_unknown_or_empty_is_unchanged(self):
        for text in ("Hello", "还没收录的文案", "", "AI", "v1.2.3"):
            with self.subTest(text=text):
                self.assertEqual(tr(text, "en"), text)

    def test_never_raises_on_odd_input(self):
        self.assertIsNone(tr(None, "en"))  # type: ignore[arg-type]
        self.assertEqual(tr(123, "en"), 123)  # type: ignore[arg-type]
        self.assertEqual(tr("开始同传", object()), "开始同传")  # type: ignore[arg-type]

    def test_is_idempotent(self):
        once = tr("检查更新", "en")
        self.assertEqual(once, "Check for Updates")
        self.assertEqual(tr(once, "en"), once)


class TestMessagesQuality(unittest.TestCase):
    """翻译表本身的质量约束。"""

    def test_size_is_substantial(self):
        # 当前 430 条；门槛取 150，防止后续误删大量条目
        self.assertGreaterEqual(len(EN_MESSAGES), 150)

    def test_keys_and_values_are_clean_strings(self):
        for key, value in EN_MESSAGES.items():
            with self.subTest(key=key):
                self.assertIsInstance(key, str)
                self.assertIsInstance(value, str)
                self.assertTrue(key, "键不能为空")
                self.assertTrue(value.strip(), "英文值不能为空")
                self.assertNotEqual(key, value, "值不能与键相同（无需收录恒等映射）")

    def test_values_have_no_chinese(self):
        offenders = [(key, value) for key, value in EN_MESSAGES.items() if CJK_RE.search(value)]
        self.assertEqual(offenders, [], f"英文值里不应残留汉字: {offenders[:5]}")

    def test_keys_are_chinese_or_language_names(self):
        no_cjk = {key for key in EN_MESSAGES if not CJK_RE.search(key)}
        self.assertTrue(all(key.strip() for key in no_cjk))
        self.assertLessEqual(no_cjk, NON_CJK_KEYS, f"意外的非中文键: {no_cjk - NON_CJK_KEYS}")

    def test_literal_keys_have_no_silent_duplicates(self):
        """dict 字面量重复键不会有运行时告警，用 AST 查一遍。"""
        source = (Path(__file__).resolve().parents[1] / "app" / "i18n.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        literal_keys: list[str] = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.AnnAssign)
                and isinstance(node.target, ast.Name)
                and node.target.id == "EN_MESSAGES"
                and isinstance(node.value, ast.Dict)
            ):
                literal_keys = [ast.literal_eval(k) for k in node.value.keys]
        self.assertEqual(len(literal_keys), len(EN_MESSAGES), "字面量条目数应与运行时一致")
        self.assertEqual(len(literal_keys), len(set(literal_keys)), "EN_MESSAGES 字面量存在重复键")

    def test_key_screen_and_dialog_messages(self):
        expected = {
            "同传小译": "SimulTranslate",
            "同声传译": "Live Interpreting",
            "音源与语言": "Audio Source & Language",
            "最近字幕": "Recent Subtitles",
            "区域与识别": "Region & Recognition",
            "最近 OCR 结果": "Recent OCR Results",
            "模型列表": "Model List",
            "字幕与屏幕": "Subtitles & Screen",
            "识别、术语与记录": "Recognition, Glossary & History",
            "模型与存储": "Models & Storage",
            "关于与更新": "About & Updates",
            "确定": "OK",
            "取消": "Cancel",
            "继续使用": "Continue",
        }
        for key, value in expected.items():
            with self.subTest(key=key):
                self.assertEqual(EN_MESSAGES.get(key), value)
                self.assertEqual(tr(key, "en"), value)

    def test_language_labels_are_mapped_without_cjk(self):
        # 界面语言下拉：中文 → Chinese；English 本来就不需要翻译
        self.assertEqual(tr("中文", "en"), "Chinese")
        self.assertEqual(tr("English", "en"), "English")
        self.assertNotIn("English", EN_MESSAGES)


@REQUIRES_QT
class TestSourceConstantsCovered(unittest.TestCase):
    """从源码常量出发，确认静态选项 / 文案确实有英文条目（缺 PySide6 时 skip）。"""

    def test_theme_choices_all_covered(self):
        from app.ui import theme

        choices = list(theme.THEME_CHOICES)
        self.assertEqual(len(choices), 14, "当前应有 14 个主题（含 3 套国风亮色 / 3 套国风暗色 / 高对比度）")
        missing = [label for _key, label in choices if label not in EN_MESSAGES]
        self.assertEqual(missing, [], f"主题名未覆盖: {missing}")
        translations = [EN_MESSAGES[label] for _key, label in choices]
        self.assertEqual(len(set(translations)), len(choices), "主题英文名不应互相重复")
        self.assertEqual(EN_MESSAGES["石榴裙 · 暖纸"], "Pomegranate · Warm Paper")
        self.assertEqual(EN_MESSAGES["高对比度 · 暗"], "High Contrast · Dark")

    def test_hotkey_action_labels_covered(self):
        from app.ui.hotkeys import ACTION_LABELS

        missing = [label for label in ACTION_LABELS.values() if label not in EN_MESSAGES]
        self.assertEqual(missing, [], f"热键动作名未覆盖: {missing}")

    def test_ui_preset_labels_covered(self):
        from app.config import UI_PRESET_LABELS

        missing = [label for _key, label in UI_PRESET_LABELS if label not in EN_MESSAGES]
        self.assertEqual(missing, [], f"界面预设名未覆盖: {missing}")

    def test_first_run_static_texts_covered(self):
        from app.ui import first_run

        texts: list[str] = [
            first_run.WINDOW_TITLE,
            first_run.DOWNLOAD_BTN_TEXT,
            first_run.ALL_READY_TEXT,
            first_run.OPTIONAL_MISSING_TEXT,
            *first_run.STEP_TITLES,
            *first_run.DEFAULT_HOTKEY_LINES,
            *first_run.TIPS,
        ]
        for name, desc in first_run.SOURCE_ITEMS:
            texts.extend([name, desc])
        for _key, label, _required in first_run.MODEL_ROWS:
            texts.append(label)
        missing = [text for text in texts if text not in EN_MESSAGES]
        self.assertEqual(missing, [], f"首次向导文案未覆盖: {missing}")
        self.assertEqual(EN_MESSAGES[first_run.WINDOW_TITLE], "Welcome to SimulTranslate")

    def test_engine_language_names_covered(self):
        from app.engine.lang import SUPPORTED, display_name

        missing = [str(display_name(code)) for code in SUPPORTED if str(display_name(code)) not in EN_MESSAGES]
        # 英文名本身就是英文（English 等）；显示名为纯英文且不在表里的不算缺失
        missing = [name for name in missing if CJK_RE.search(name)]
        self.assertEqual(missing, [], f"语言下拉名称未覆盖: {missing}")

    def test_model_specs_covered(self):
        from app.engine.model_download import MODEL_SPECS

        missing = []
        for spec in MODEL_SPECS:
            for text in (spec.title, spec.detail):
                if CJK_RE.search(text) and text not in EN_MESSAGES:
                    missing.append(text)
        self.assertEqual(missing, [], f"模型名 / 说明未覆盖: {missing}")

    def test_main_window_static_label_lists_covered(self):
        from app.ui import main_window

        labels = [label for _code, label in main_window.SOURCE_LABELS + main_window.POSITION_LABELS]
        labels += [label for _key, label in main_window.MODEL_LABELS if CJK_RE.search(label)]
        missing = [label for label in labels if label not in EN_MESSAGES]
        self.assertEqual(missing, [], f"主窗口标签表未覆盖: {missing}")


@REQUIRES_QT
class TestApplyLanguageWidgets(unittest.TestCase):
    """真实 QWidget 上的 walker 行为（offscreen 平台，可在无显示环境运行）。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def _make_root(self) -> QWidget:
        root = QWidget()
        layout = QVBoxLayout(root)
        self.addCleanup(root.deleteLater)
        root._test_layout = layout  # type: ignore[attr-defined]
        return root

    def test_translates_labels_buttons_checkboxes_placeholder_tooltip(self):
        root = self._make_root()
        layout = root._test_layout  # type: ignore[attr-defined]
        title = QLabel("开始同传", root)
        save = QPushButton("保存配置", root)
        tts = QCheckBox("语音朗读译文（TTS）", root)
        unknown = QLabel("这是一条没有收录的文案", root)
        placeholder = QLineEdit(root)
        placeholder.setPlaceholderText("选择一条历史会话查看内容")
        tip = QLabel("模型 ?", root)
        tip.setToolTip("刷新")
        accessible = QLabel("关闭", root)
        accessible.setAccessibleName("关闭窗口")
        for widget in (title, save, tts, unknown, placeholder, tip, accessible):
            layout.addWidget(widget)
        root.setWindowTitle("历史记录")

        changed = apply_language(root, "en")

        self.assertGreater(changed, 0)
        self.assertEqual(title.text(), "Start Interpreting")
        self.assertEqual(save.text(), "Save Settings")
        self.assertEqual(tts.text(), "Read Translations Aloud (TTS)")
        self.assertEqual(placeholder.placeholderText(), "Select a history session to view its contents")
        self.assertEqual(tip.text(), "Models ?")
        self.assertEqual(tip.toolTip(), "Refresh")
        self.assertEqual(accessible.accessibleName(), "Close window")
        self.assertEqual(root.windowTitle(), "History")
        self.assertEqual(unknown.text(), "这是一条没有收录的文案", "未收录的中文必须原样保留")

        # 幂等：第二次全是英文，不再命中中文表
        self.assertEqual(apply_language(root, "en"), 0)
        self.assertEqual(title.text(), "Start Interpreting")

    def test_plaintext_and_textedit_placeholders(self):
        root = self._make_root()
        layout = root._test_layout  # type: ignore[attr-defined]
        plain = QPlainTextEdit(root)
        rich = QTextEdit(root)
        if hasattr(plain, "setPlaceholderText"):
            plain.setPlaceholderText("选择一条历史会话查看内容")
        if hasattr(rich, "setPlaceholderText"):
            rich.setPlaceholderText("选择 TSV / CSV / JSON 术语表（原文<TAB>译文）…")
        layout.addWidget(plain)
        layout.addWidget(rich)

        apply_language(root, "en")

        if hasattr(plain, "placeholderText"):
            self.assertEqual(plain.placeholderText(), "Select a history session to view its contents")
        if hasattr(rich, "placeholderText"):
            self.assertEqual(
                rich.placeholderText(), "Choose a TSV / CSV / JSON glossary (source<TAB>translation)…"
            )

    def test_combo_items_translate_without_signals_or_index_change(self):
        root = self._make_root()
        layout = root._test_layout  # type: ignore[attr-defined]
        combo = QComboBox(root)
        for label in ("自动检测", "中文（简体）", "English", "日本語", "未收录的语言"):
            combo.addItem(label)
        combo.setCurrentIndex(2)
        seen: list[int] = []
        combo.currentIndexChanged.connect(seen.append)
        combo.setToolTip("采集设备；完整名称见下拉列表")
        layout.addWidget(combo)

        changed = apply_language(root, "en")

        self.assertEqual(
            [combo.itemText(i) for i in range(combo.count())],
            ["Auto Detect", "Chinese (Simplified)", "English", "Japanese", "未收录的语言"],
        )
        self.assertEqual(combo.currentIndex(), 2, "翻译选项文字不能改变当前选中项")
        self.assertEqual(seen, [], "blockSignals 必须挡住 currentIndexChanged")
        self.assertEqual(combo.toolTip(), "Capture device; see the dropdown for full names")
        self.assertEqual(changed, 4)  # 3 个选项（自动检测 / 中文（简体）/ 日本語）+ 1 个 tooltip

    def test_table_headers_tabs_groupbox_spinbox(self):
        root = self._make_root()
        layout = root._test_layout  # type: ignore[attr-defined]
        table = QTableWidget(1, 4, root)
        table.setHorizontalHeaderLabels(["时间", "原文", "译文", "延迟"])
        table.setItem(0, 0, QTableWidgetItem("原文"))  # 用户数据，不能翻
        tabs = QTabWidget(root)
        tabs.addTab(QLabel("第一页"), "外观")
        tabs.addTab(QLabel("第二页"), "热键")
        group = QGroupBox("隐私保护", root)
        spin = QSpinBox(root)
        spin.setSuffix(" 秒")
        for widget in (table, tabs, group, spin):
            layout.addWidget(widget)

        apply_language(root, "en")

        self.assertEqual(
            [table.horizontalHeaderItem(i).text() for i in range(4)],
            ["Time", "Source", "Translation", "Latency"],
        )
        self.assertEqual(table.item(0, 0).text(), "原文", "单元格里的用户数据不应被翻译")
        self.assertEqual([tabs.tabText(i) for i in range(tabs.count())], ["Appearance", "Hotkeys"])
        self.assertEqual(group.title(), "Privacy Protection")
        self.assertEqual(spin.suffix(), " s")

    def test_menu_actions_are_translated(self):
        root = self._make_root()
        layout = root._test_layout  # type: ignore[attr-defined]
        menu = QMenu(root)
        follow = menu.addAction("跟随系统")
        ink = menu.addAction("黛色 · 墨紫")
        layout.addWidget(menu)

        changed = apply_language(root, "en")

        self.assertEqual(follow.text(), "Follow System")
        self.assertEqual(ink.text(), "Ink Violet")
        self.assertGreaterEqual(changed, 2)

    def test_zh_and_unknown_language_are_noop(self):
        root = self._make_root()
        layout = root._test_layout  # type: ignore[attr-defined]
        label = QLabel("开始同传", root)
        button = QPushButton("保存配置", root)
        layout.addWidget(label)
        layout.addWidget(button)

        self.assertEqual(apply_language(root, "zh"), 0)
        self.assertEqual(apply_language(root, "zh-CN"), 0)
        self.assertEqual(apply_language(root, "fr"), 0)
        self.assertEqual(label.text(), "开始同传")
        self.assertEqual(button.text(), "保存配置")

        # 英文也不反向翻回中文
        self.assertEqual(apply_language(root, "en"), 2)
        self.assertEqual(apply_language(root, "zh"), 0)
        self.assertEqual(label.text(), "Start Interpreting")

    def test_none_and_non_widget_roots_are_safe(self):
        self.assertEqual(apply_language(None, "en"), 0)
        self.assertEqual(apply_language(object(), "en"), 0)

    def test_broken_widget_does_not_block_others(self):
        class _BrokenLabel(QLabel):
            def text(self):  # noqa: D102 - 故意抛错，验证 walker 的异常隔离
                raise RuntimeError("boom")

        root = self._make_root()
        layout = root._test_layout  # type: ignore[attr-defined]
        broken = _BrokenLabel(root)
        healthy = QLabel("开始同传", root)
        layout.addWidget(broken)
        layout.addWidget(healthy)

        changed = apply_language(root, "en")

        self.assertEqual(healthy.text(), "Start Interpreting")
        self.assertEqual(changed, 1)


@REQUIRES_QT
class TestApplyLanguageToFirstRunWizard(unittest.TestCase):
    """真实首次使用向导：三步静态文案全部能翻成英文，且不破坏控件存取。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def test_wizard_static_ui_in_english(self):
        from app.ui.first_run import FirstRunWizard

        wiz = FirstRunWizard(model_status={"asr": True, "mt": True, "mt_fast": False, "ocr": True, "tts": False})
        self.addCleanup(wiz.deleteLater)
        wiz.set_model_status({"asr": True, "mt": True, "mt_fast": False, "ocr": True, "tts": False})

        changed = apply_language(wiz, "en")

        self.assertGreater(changed, 10)
        self.assertEqual(wiz.windowTitle(), "Welcome to SimulTranslate")
        self.assertEqual(wiz.skip_btn.text(), "Skip Setup")
        self.assertEqual(wiz.next_btn.text(), "Next")
        self.assertEqual(wiz.back_btn.text(), "Back")
        self.assertEqual([label.text() for label in wiz.step_labels], ["① Choose Audio Source", "② Check Models", "③ Get Started"])
        self.assertEqual(wiz.download_btn.text(), "Download Models")
        self.assertEqual(wiz.download_btn.toolTip(), "Go to the Models page in the main window to download missing models")
        self.assertEqual(wiz.hotkey_label.text().splitlines()[0], "Ctrl+Alt+L  Start/stop interpreting")
        self.assertEqual(apply_language(wiz, "en"), 0, "第二次应用应幂等")

    def test_wizard_custom_hotkey_lines_get_translated(self):
        """主窗口用 4 个空格拼接实际热键；被占用的行尾还有提示后缀。"""
        from app.ui.first_run import FirstRunWizard

        wiz = FirstRunWizard(
            hotkey_lines=[
                "Ctrl+Alt+L    开始/停止同传",
                "Ctrl+Alt+S    框选屏幕区域（当前被占用，需改键）",
                "Ctrl+Alt+Z    未绑定到动作的热键",
            ]
        )
        self.addCleanup(wiz.deleteLater)

        apply_language(wiz, "en")

        lines = wiz.hotkey_label.text().splitlines()
        self.assertEqual(lines[0], "Ctrl+Alt+L    Start/stop interpreting")
        self.assertEqual(lines[1], "Ctrl+Alt+S    Select screen region (in use — rebind)")
        self.assertEqual(lines[2], "Ctrl+Alt+Z    未绑定到动作的热键", "未知动作名原样保留")


if __name__ == "__main__":
    unittest.main()
