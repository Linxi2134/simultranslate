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
from unittest import mock

import app.i18n as i18n_module
from app.i18n import (
    DEFAULT_LANGUAGE,
    EN_MESSAGES,
    LANGUAGES,
    apply_language,
    normalize_language,
    system_language,
    tr,
    tr_dynamic,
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
        for value in ("zh", "ZH", "zh-CN", "zh_CN", "中文", "english", "eng", "fr", " en us", 123, object()):
            with self.subTest(value=value):
                self.assertEqual(normalize_language(value), "zh")

    def test_system_and_empty_follow_system_language(self):
        for value in ("system", "SYSTEM", "auto", "default", None, "", "  "):
            with self.subTest(value=value), mock.patch.object(
                i18n_module, "system_language", return_value="en"
            ):
                self.assertEqual(normalize_language(value), "en")
            with self.subTest(value=value), mock.patch.object(
                i18n_module, "system_language", return_value="zh"
            ):
                self.assertEqual(normalize_language(value), "zh")

    def test_system_language_value_is_supported(self):
        self.assertIn(system_language(), ("en", "zh"))

    def test_configured_languages_round_trip(self):
        self.assertEqual([code for code, _label in LANGUAGES], ["system", "zh", "en"])
        self.assertEqual(normalize_language("zh"), "zh")
        self.assertEqual(normalize_language("en"), "en")
        with mock.patch.object(i18n_module, "system_language", return_value="en"):
            self.assertEqual(normalize_language(LANGUAGES[0][0]), "en")


class TestTr(unittest.TestCase):
    """tr：中文默认原样返回；英文精确匹配；未知文案与怪输入绝不抛异常。"""

    def test_default_and_chinese_return_original(self):
        for lang in (None, "", "zh", "zh-CN", "ZH"):
            with self.subTest(lang=lang):
                self.assertEqual(tr("开始同传", lang), "开始同传")
                self.assertEqual(tr("还没收录的文案", lang), "还没收录的文案")

    def test_default_language_is_system(self):
        self.assertEqual(DEFAULT_LANGUAGE, "system")
        with mock.patch.object(i18n_module, "system_language", return_value="zh"):
            self.assertEqual(normalize_language(DEFAULT_LANGUAGE), "zh")
        with mock.patch.object(i18n_module, "system_language", return_value="en"):
            self.assertEqual(normalize_language(DEFAULT_LANGUAGE), "en")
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


# ---------------------------------------------------------------------------
# 运行期动态文案：tr_dynamic（纯函数）与主窗口真实控件上的联动
# ---------------------------------------------------------------------------


class TestTrDynamic(unittest.TestCase):
    """tr_dynamic：先复用 EN_MESSAGES 精确匹配，再按模板翻带变量的运行期文案。"""

    #: 「中文原文 → 英文」样例：每条模板至少一个，输入里的动态部分保持原样
    CASES = {
        # 精确匹配（静态表里的运行时状态 / 按钮文字）
        "运行中…": "Running…",
        "运行中": "Running",
        "已停止": "Stopped",
        "开始同传": "Start Interpreting",
        "静音中，已暂停识别（省 CPU）": "Muted — recognition paused (saves CPU)",
        "检测到声音，恢复识别": "Sound detected — recognition resumed",
        "正在加载同传模型…": "Loading interpreting models…",
        "同传已停止": "Interpreting stopped",
        "正在识别并翻译…": "Recognizing and translating…",
        "未检测到文本": "No text detected",
        "正在检查更新…": "Checking for updates…",
        "已是最新版本": "Already up to date",
        # 状态 / 错误前缀
        "同传已开始（B站 Index-Translate）": "Interpreting started (B站 Index-Translate)",
        "识别中：大家好": "Recognizing: 大家好",
        "错误：boom": "Error: boom",
        "抓取失败：timeout": "Capture failed: timeout",
        "翻译失败：boom": "Translation failed: boom",
        "覆盖层失败：boom": "Overlay failed: boom",
        "覆盖层已显示（3 段）": "Overlay shown (3 segments)",
        "已翻译 4 段 · 点击「重新识别」可刷新": "Translated 4 paragraphs · click Re-recognize to refresh",
        # 模型 chip / 汇总
        "ASR 已下载": "ASR Downloaded",
        "MT 在线": "MT Online",
        "快译 已下载": "Fast MT Downloaded",
        "快译 ✓": "Fast MT ✓",
        "快译 …": "Fast MT …",
        "快译 !": "Fast MT !",
        "快译 ✕": "Fast MT ✕",
        "快译：在线引擎": "Fast MT: Online engine",
        "ASR：已下载，未加载": "ASR: Downloaded, not loaded",
        "模型准备中 2/5": "Preparing models 2/5",
        "模型 3/5 · 缺 1": "Models 3/5 · 1 missing",
        "模型 4/5（可选缺）": "Models 4/5 (optional missing)",
        "模型 5/5": "Models 5/5",
        # 热键 / 指标 / 下载
        "已注册 3 个热键": "3 hotkeys registered",
        "已注册 3/4": "3/4 hotkeys registered",
        "延迟  321 ms": "Latency  321 ms",
        "延迟  —": "Latency  —",
        "下载全部缺失（2）": "Download All Missing (2)",
        "已清理 12.0 MB 临时文件": "Cleaned up 12.0 MB of temporary files",
        "下载中：语音识别 ASR 42% · 1.0 MB / 2.0 MB 8 线并发": (
            "Downloading: Speech Recognition (ASR) 42% · 1.0 MB / 2.0 MB 8 parallel connections"
        ),
        "下载中：翻译 NLLB-600M 100% · 2.0 MB / 2.0 MB 正在合并分块…": (
            "Downloading: Translation NLLB-600M 100% · 2.0 MB / 2.0 MB Merging chunks…"
        ),
        # 版本 / 更新
        "当前版本 v9.9.9": "Current version v9.9.9",
        "已忽略 v2.0.0，下次可在设置页手动检查": "Ignored v2.0.0; you can check again manually in Settings",
        "发现新版本 v2.0.0（当前 v1.9.0）": "New version v2.0.0 available (current v1.9.0)",
        "发现新版本 v2.0.0，正在自动下载安装…": "New version v2.0.0 found; downloading and installing automatically…",
        "发现新版本 v2.0.0（当前 v1.9.0）。\n\n源码运行模式不支持自动替换，请到发布页下载新版 EXE。": (
            "New version v2.0.0 available (current v1.9.0).\n\n"
            "Runs from source cannot self-update; download the new EXE from the releases page."
        ),
        "发现新版本 v2.0.0": "New version v2.0.0 available",
        "正在下载更新… 42%": "Downloading update… 42%",
        "当前已是最新版本 v1.9.0。": "You are running the latest version v1.9.0.",
        "检查更新失败：timeout": "Update check failed: timeout",
        "保存失败：denied": "Save failed: denied",
        # 选区信息 / 热键提醒横幅
        "位置 10, 20 · 尺寸 300×200 · DPR 1.25": "Position 10, 20 · Size 300×200 · DPR 1.25",
        "跟随窗口：记事本 · 位置 -1, -2 · 尺寸 300×200 · DPR 1.5 · DISPLAY1": (
            "Follow window: 记事本 · Position -1, -2 · Size 300×200 · DPR 1.5 · DISPLAY1"
        ),
    }

    def test_templates_cover_runtime_texts(self):
        for source, expected in self.CASES.items():
            with self.subTest(source=source):
                self.assertEqual(tr_dynamic(source, "en"), expected)
                self.assertEqual(tr_dynamic(source, "en-US"), expected)

    def test_hotkey_banner_names_are_translated(self):
        out = tr_dynamic(
            "有 2 个全局热键没有注册成功（可能被其它程序占用）：开始/停止同传、框选屏幕区域。"
            "可到「设置 → 热键」换一组组合键后重新注册。",
            "en",
        )
        self.assertIn("2 global hotkeys failed to register", out)
        self.assertIn("Start/stop interpreting", out)
        self.assertIn("Select screen region", out)
        self.assertNotIn("个全局热键", out)
        self.assertFalse(CJK_RE.search(out))

    def test_english_output_has_no_leftover_chinese_for_closed_templates(self):
        for source, expected in self.CASES.items():
            if source in (
                "同传已开始（B站 Index-Translate）",
                "识别中：大家好",
                "跟随窗口：记事本 · 位置 -1, -2 · 尺寸 300×200 · DPR 1.5 · DISPLAY1",
            ):
                continue  # 动态部分是用户数据（语音识别内容 / 窗口标题），允许保持原样
            with self.subTest(source=source):
                self.assertFalse(CJK_RE.search(expected), f"英文模板输出仍含中文: {expected!r}")

    def test_chinese_default_and_unknown_language_are_untouched(self):
        samples = list(self.CASES)
        for lang in (None, "", "zh", "zh-CN", "ZH", "fr"):
            for text in samples:
                with self.subTest(lang=lang, text=text):
                    self.assertEqual(tr_dynamic(text, lang), text)

    def test_unknown_and_already_english_texts_are_unchanged(self):
        for text in ("Hello", "还没收录的动态文案", "Running…", "Models 3/5 · 1 missing", "", "v1.2.3"):
            with self.subTest(text=text):
                self.assertEqual(tr_dynamic(text, "en"), text)

    def test_system_follows_system_language(self):
        with mock.patch.object(i18n_module, "system_language", return_value="en"):
            self.assertEqual(tr_dynamic("运行中…", "system"), "Running…")
            self.assertEqual(tr_dynamic("识别中：你好", "system"), "Recognizing: 你好")
        with mock.patch.object(i18n_module, "system_language", return_value="zh"):
            self.assertEqual(tr_dynamic("运行中…", "system"), "运行中…")

    def test_never_raises_on_odd_input(self):
        self.assertIsNone(tr_dynamic(None, "en"))  # type: ignore[arg-type]
        self.assertEqual(tr_dynamic(123, "en"), 123)  # type: ignore[arg-type]
        self.assertEqual(tr_dynamic("运行中…", object()), "运行中…")  # type: ignore[arg-type]
        self.assertEqual(tr_dynamic("识别中：", "en"), "识别中：", "缺少动态部分时不强行套模板")
        self.assertEqual(tr_dynamic("错误：\n第二行", "en"), "Error: \n第二行")

    def test_is_idempotent(self):
        for source, expected in self.CASES.items():
            with self.subTest(source=source):
                self.assertEqual(tr_dynamic(expected, "en"), expected)


@REQUIRES_QT
class TestMainWindowDynamicTexts(unittest.TestCase):
    """真实主窗口：运行期 setText 的文案在英文界面下变英文，中文界面保持原样。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def _make_window(self, language: str):
        from app.config import AppSettings
        from app.ui.main_window import MainWindow

        settings = AppSettings()
        settings.language = language
        settings.auto_update = False
        win = MainWindow(None, None, settings)
        win._save_on_close = False  # 单元测试不写用户配置
        self.addCleanup(self._dispose_window, win)
        return win

    @staticmethod
    def _dispose_window(win) -> None:
        try:
            win._clock.stop()
            win._update_timer.stop()
            win._save_on_close = False
            win.close()
            win.deleteLater()
            # 必须把 DeferredDelete 事件真正处理掉，否则后面的 theme.apply
            # （setStyleSheet 会 polish 所有窗口）可能被残留的待删窗口卡住。
            from PySide6.QtCore import QEvent
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None:
                app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()
        except Exception:  # noqa: BLE001 - 清理失败不影响测试结论
            pass

    def test_live_status_title_and_buttons_in_english(self):
        win = self._make_window("en")
        self.assertEqual(win.live_status.text(), "Controller not ready (standalone preview mode)")

        win._set_live_ui(True)
        self.assertEqual(win.btn_start_live.text(), "Running…")
        self.assertEqual(win.live_status.text(), "Running")
        self.assertEqual(win._title_state.text(), "Interpreting")

        win._on_live_partial(1, "hello")
        self.assertEqual(win.live_status.text(), "Recognizing: hello")
        win._on_live_status("静音中，已暂停识别（省 CPU）")
        self.assertEqual(win.live_status.text(), "Muted — recognition paused (saves CPU)")
        win._on_live_status("检测到声音，恢复识别")
        self.assertEqual(win.live_status.text(), "Sound detected — recognition resumed")

        win._set_live_ui(False)
        self.assertEqual(win.btn_start_live.text(), "Start Interpreting")
        self.assertEqual(win.live_status.text(), "Stopped")
        self.assertEqual(win._title_state.text(), "Idle")

        win._on_live_error("boom")
        self.assertEqual(win.live_status.text(), "Error: boom")
        win._set_live_ui(False)
        self.assertEqual(win.live_status.text(), "Error: boom", "英文错误状态不能被 Stopped 覆盖")
        self.assertEqual(win.btn_start_live.text(), "Start Interpreting")

    def test_screen_status_and_title_in_english(self):
        win = self._make_window("en")
        win._set_screen_ui(True)
        self.assertEqual(win.btn_start_screen.text(), "Running…")
        self.assertEqual(win._title_state.text(), "Screen Translating")

        win._on_screen_status("已停止")
        self.assertEqual(win.screen_status.text(), "Stopped")
        win.screen_status.setText("Ready")
        win._set_screen_ui(False)
        self.assertEqual(win.btn_start_screen.text(), "Start")
        self.assertEqual(win.screen_status.text(), "Ready", "英文 Ready 不应被当作非就绪")
        self.assertEqual(win._title_state.text(), "Idle")

        win.screen_status.setText("Generating overlay…")
        win._set_screen_ui(False)
        self.assertEqual(win.screen_status.text(), "Stopped")

        win._on_screen_error("boom")
        self.assertEqual(win.screen_status.text(), "Error: boom")

    def test_model_chips_summary_and_hint_in_english(self):
        win = self._make_window("en")
        win._render_model_states(
            {
                "asr": {"state": "available", "detail": "已下载，未加载"},
                "mt": {"state": "online", "detail": "在线引擎"},
                "mt_fast": {"state": "ready"},
                "ocr": {"state": "missing"},
                "tts": {"state": "missing"},
            }
        )
        self.assertEqual(win._badges["asr"].text(), "ASR Downloaded")
        self.assertEqual(win._badges["mt"].text(), "MT Online")
        self.assertEqual(win._badges["mt_fast"].text(), "Fast MT ✓")
        self.assertEqual(win._badges["ocr"].text(), "OCR ✕")
        self.assertEqual(win._badges["tts"].text(), "TTS ✕")
        self.assertEqual(win._model_summary.text(), "Models 3/5 · 1 missing")
        self.assertEqual(win._badges["asr"].toolTip(), "ASR: Downloaded, not loaded")
        self.assertEqual(win._badges["mt"].toolTip(), "MT: Online engine")
        for label in [*win._badges.values(), *win._model_labels.values()]:
            self.assertFalse(CJK_RE.search(label.text()), label.text())

        win._refresh_model_states(force=True)
        self.assertFalse(CJK_RE.search(win._model_summary.text()), win._model_summary.text())
        for label in win._badges.values():
            self.assertFalse(CJK_RE.search(label.text()), label.text())

        win._set_model_hint("下载中：语音识别 ASR 42% · 1.0 MB / 2.0 MB 8 线并发")
        self.assertEqual(
            win.model_page_hint.text(),
            "Downloading: Speech Recognition (ASR) 42% · 1.0 MB / 2.0 MB 8 parallel connections",
        )
        win._set_model_hint("已清理 12.0 MB 临时文件")
        self.assertEqual(win.model_page_hint.text(), "Cleaned up 12.0 MB of temporary files")

    def test_metrics_hotkeys_nav_log_version_and_update_in_english(self):
        win = self._make_window("en")
        win._latencies = []
        win._update_metrics()
        self.assertEqual(win._latency_label.text(), "Latency  —")
        win._latencies = [0.5]
        win._update_metrics()
        self.assertEqual(win._latency_label.text(), "Latency  500 ms")

        win._update_hotkey_status()
        self.assertFalse(CJK_RE.search(win.hk_status.text()), win.hk_status.text())
        win._update_nav_hint()
        self.assertTrue(win._nav_hint.text().startswith("Global hotkeys"))
        win._toggle_log(True)
        self.assertEqual(win._btn_log.text(), "Log ▾")
        win._toggle_log(False)
        self.assertEqual(win._btn_log.text(), "Log")
        self.assertTrue(win.lbl_current_version.text().startswith("Current version v"))

        win._on_update_status("已是最新版本")
        self.assertEqual(win.update_status.text(), "Already up to date")
        win._on_update_status("发现新版本 v9.9.9")
        self.assertEqual(win.update_status.text(), "New version v9.9.9 available")
        win._on_update_status("还没收录的更新状态")
        self.assertEqual(win.update_status.text(), "还没收录的更新状态", "未收录文案原样保留")

    def test_chinese_default_runtime_texts_are_unchanged(self):
        win = self._make_window("zh")
        self.assertEqual(win.live_status.text(), "控制器未就绪（独立预览模式）")

        win._set_live_ui(True)
        self.assertEqual(win.btn_start_live.text(), "运行中…")
        self.assertEqual(win.live_status.text(), "运行中")
        self.assertEqual(win._title_state.text(), "同传中")
        win._on_live_partial(1, "你好")
        self.assertEqual(win.live_status.text(), "识别中：你好")
        win._on_live_status("静音中，已暂停识别（省 CPU）")
        self.assertEqual(win.live_status.text(), "静音中，已暂停识别（省 CPU）")
        win._set_live_ui(False)
        self.assertEqual(win.btn_start_live.text(), "开始同传")
        self.assertEqual(win.live_status.text(), "已停止")
        self.assertEqual(win._title_state.text(), "空闲")
        win._on_live_error("boom")
        self.assertEqual(win.live_status.text(), "错误：boom")

        win._set_screen_ui(True)
        self.assertEqual(win.btn_start_screen.text(), "运行中…")
        self.assertEqual(win._title_state.text(), "屏幕翻译中")
        win._set_screen_ui(False)
        self.assertEqual(win.btn_start_screen.text(), "开始")
        self.assertEqual(win._title_state.text(), "空闲")

        win._render_model_states(
            {
                "asr": {"state": "available", "detail": "已下载，未加载"},
                "mt": {"state": "online", "detail": "在线引擎"},
                "mt_fast": {"state": "ready"},
                "ocr": {"state": "missing"},
                "tts": {"state": "missing"},
            }
        )
        self.assertEqual(win._badges["asr"].text(), "ASR 已下载")
        self.assertEqual(win._badges["mt"].text(), "MT 在线")
        self.assertEqual(win._badges["mt_fast"].text(), "快译 ✓")
        self.assertEqual(win._badges["ocr"].text(), "OCR ✕")
        self.assertEqual(win._model_summary.text(), "模型 3/5 · 缺 1")
        self.assertEqual(win._badges["asr"].toolTip(), "ASR：已下载，未加载")

        win._latencies = []
        win._update_metrics()
        self.assertEqual(win._latency_label.text(), "延迟  —")
        win._update_nav_hint()
        self.assertTrue(win._nav_hint.text().startswith("全局热键"))
        win._toggle_log(True)
        self.assertEqual(win._btn_log.text(), "日志 ▾")
        win._update_hotkey_status()
        self.assertEqual(win.hk_status.text(), "热键由主程序注册；保存后下次启动生效")
        self.assertTrue(win.lbl_current_version.text().startswith("当前版本 v"))

    def test_settings_language_system_follows_system_language(self):
        with mock.patch.object(i18n_module, "system_language", return_value="en"):
            win = self._make_window("system")
            win._set_live_ui(True)
            self.assertEqual(win.btn_start_live.text(), "Running…")
            self.assertEqual(win.live_status.text(), "Running")
            self.assertEqual(win._title_state.text(), "Interpreting")
        with mock.patch.object(i18n_module, "system_language", return_value="zh"):
            win = self._make_window("system")
            win._set_live_ui(True)
            self.assertEqual(win.btn_start_live.text(), "运行中…")
            self.assertEqual(win.live_status.text(), "运行中")
            self.assertEqual(win._title_state.text(), "同传中")


if __name__ == "__main__":
    unittest.main()
