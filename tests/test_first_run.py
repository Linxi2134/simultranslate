"""首次运行向导（app/ui/first_run.py）测试。

只在有 PySide6 的环境运行；只装 numpy 的 CI 会跳过整个测试类。
不需要 ``exec()``：用 ``show()`` + ``processEvents()`` 或直接点按钮 / 调方法。

运行（在 D:\\翻译 下）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_first_run -v
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 只装 numpy 的 CI 没有 PySide6：导入失败时把整个类 skip 掉（不能静默通过）
try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QDialog, QLabel, QWidget
except Exception as exc:  # noqa: BLE001 - 无 Qt 的 CI 直接跳过
    _QT_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"
    first_run = None
else:
    _QT_IMPORT_ERROR = ""
    from app.ui import first_run

_HAS_QT = first_run is not None

#: 保持 QApplication 存活（Qt 要求整个进程只有一个，且不能提前被 GC）
_QT_APP = None

_UNSET = object()


def _ensure_app() -> "QApplication":
    """整个测试进程复用一个 QApplication。"""
    global _QT_APP
    app = QApplication.instance()
    if app is None:
        # Windows 用默认平台；无显示环境（如 Linux CI）退回 offscreen，避免加载 xcb 失败
        if (
            sys.platform != "win32"
            and not os.environ.get("QT_QPA_PLATFORM")
            and not os.environ.get("DISPLAY")
            and not os.environ.get("WAYLAND_DISPLAY")
        ):
            os.environ["QT_QPA_PLATFORM"] = "offscreen"
        app = QApplication([sys.argv[0] or "test_first_run"])
        _QT_APP = app
    return app


def _model_keys() -> list[str]:
    return ["asr", "mt", "mt_fast", "ocr", "tts"]


def _all_ready() -> dict[str, bool]:
    return {key: True for key in _model_keys()}


def _status(**overrides: bool) -> dict[str, bool]:
    """全部就绪，再按关键字覆盖（如 ``_status(asr=False, mt=False)``）。"""
    status = _all_ready()
    status.update(overrides)
    return status


def _label_texts(widget: QWidget) -> list[str]:
    return [label.text() for label in widget.findChildren(QLabel)]


class _Recorder:
    """集中记录三个信号（代替 QSignalSpy，避免额外依赖 QtTest 的信号管道）。"""

    def __init__(self) -> None:
        self.finished: list[bool] = []
        self.opened: int = 0
        self.started: int = 0

    def on_finished(self, ok: bool) -> None:
        self.finished.append(bool(ok))

    def on_open_models(self) -> None:
        self.opened += 1

    def on_start_live(self) -> None:
        self.started += 1


@unittest.skipUnless(_HAS_QT, f"需要 PySide6（当前不可用：{_QT_IMPORT_ERROR}）")
class FirstRunWizardTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.app = _ensure_app()
        except Exception as exc:  # noqa: BLE001 - 无显示环境时整体跳过
            raise unittest.SkipTest(f"无法创建 QApplication：{type(exc).__name__}: {exc}")
        # 不强制 theme.apply：只验证 objectName 契约；避免给同进程的其它测试改全局样式

    def setUp(self) -> None:
        self._wizards: list[QWidget] = []
        self._parents: list[QWidget] = []
        self._recorders: list[_Recorder] = []

    def tearDown(self) -> None:
        for wizard in self._wizards:
            try:
                wizard.close()
                wizard.deleteLater()
            except Exception:  # noqa: BLE001 - 清理失败不影响结果
                pass
        for parent in self._parents:
            try:
                parent.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        self._pump()

    # ------------------------------------------------------------------ 工具
    def _pump(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.processEvents()

    def _make(
        self,
        model_status=_UNSET,
        hotkey_lines: list[str] | None = None,
        *,
        parent: QWidget | None = None,
        show: bool = False,
    ):
        if model_status is _UNSET:
            model_status = _all_ready()
        wizard = first_run.FirstRunWizard(
            parent=parent, model_status=model_status, hotkey_lines=hotkey_lines
        )
        self._wizards.append(wizard)
        if show:
            wizard.show()
            self._pump()
        return wizard

    def _watch(self, wizard) -> _Recorder:
        rec = _Recorder()
        wizard.finished_ok.connect(rec.on_finished)
        wizard.open_models_requested.connect(rec.on_open_models)
        wizard.start_live_requested.connect(rec.on_start_live)
        self._recorders.append(rec)
        return rec

    # ------------------------------------------------------------ 第 1 步 / 外观
    def test_public_api_and_initial_state(self) -> None:
        wizard = self._make()
        self.assertIsInstance(wizard, QDialog)
        for name in ("open_models_requested", "start_live_requested", "finished_ok"):
            self.assertTrue(hasattr(wizard, name), f"缺少信号 {name}")
        self.assertEqual(wizard.current_step(), 0)
        self.assertEqual(wizard.stack.currentIndex(), 0)
        self.assertEqual(wizard.stack.count(), 3)
        self.assertEqual(wizard.windowTitle(), "欢迎使用 同传小译")
        self.assertEqual(first_run.WIZARD_WIDTH, 560)
        self.assertEqual(wizard.minimumWidth(), 560)
        self.assertEqual(wizard.maximumWidth(), 560)
        self.assertEqual(wizard.width(), 560)
        self.assertFalse(wizard.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose))
        self.assertTrue(bool(wizard.windowFlags() & Qt.WindowType.Dialog))
        self.assertEqual(wizard.windowModality(), Qt.WindowModality.WindowModal)
        self.assertEqual(wizard.finished_ok.__class__.__name__, "SignalInstance")

    def test_step_indicator_and_steps(self) -> None:
        wizard = self._make()
        self.assertEqual(
            [label.text() for label in wizard.step_labels],
            ["① 选择音源", "② 检查模型", "③ 开始使用"],
        )
        for step in (0, 1, 2, 1, 0):
            wizard.go_to(step)
            self.assertEqual(wizard.current_step(), step)
            self.assertEqual(wizard.stack.currentIndex(), step)
            for index, label in enumerate(wizard.step_labels):
                self.assertEqual(
                    label.objectName(),
                    "CardTitle" if index == step else "Muted",
                    f"step {step}: 第 {index + 1} 个步骤标签 objectName 不对",
                )

    def test_parent_given_makes_window_modal_dialog(self) -> None:
        parent = QWidget()
        self._parents.append(parent)
        wizard = self._make(parent=parent)
        self.assertIs(wizard.parent(), parent)
        self.assertEqual(wizard.windowModality(), Qt.WindowModality.WindowModal)
        self.assertTrue(bool(wizard.windowFlags() & Qt.WindowType.Dialog))
        self.assertFalse(wizard.testAttribute(Qt.WidgetAttribute.WA_DeleteOnClose))

    def test_source_step_explains_sources_and_privacy(self) -> None:
        wizard = self._make()
        texts = "\n".join(_label_texts(wizard.stack.widget(0)))
        for needle in (
            "系统声音（默认）",
            "抓取电脑正在播放的声音",
            "麦克风",
            "音频文件",
            "本地推理，不上传音频",
            "不会离开这台电脑",
        ):
            self.assertIn(needle, texts)
        # 第 1 步只有「下一步」；左下角始终有「跳过引导」
        self.assertEqual(wizard.next_btn.text(), "下一步")
        self.assertEqual(wizard.next_btn.objectName(), "PrimaryBtn")
        self.assertFalse(wizard.next_btn.isHidden())
        self.assertTrue(wizard.next_btn.isEnabled())
        self.assertTrue(wizard.back_btn.isHidden())
        self.assertTrue(wizard.finish_btn.isHidden())
        self.assertEqual(wizard.skip_btn.text(), "跳过引导")
        self.assertEqual(wizard.skip_btn.objectName(), "LinkBtn")
        self.assertFalse(wizard.skip_btn.isHidden())
        # 第 1 步不需要模型状态也能进
        rec = self._watch(wizard)
        wizard.next_btn.click()
        self.assertEqual(wizard.current_step(), 1)
        self.assertEqual(rec.finished, [])

    # ------------------------------------------------------------------ 第 2 步
    def test_all_models_ready_shows_green_pill(self) -> None:
        wizard = self._make()
        wizard.go_to(1)
        self._pump()
        self.assertEqual(wizard.current_step(), 1)
        expected = {
            "asr": "ASR 语音识别",
            "mt": "MT 翻译",
            "mt_fast": "快译 Opus-MT（可选）",
            "ocr": "OCR 文字识别",
            "tts": "TTS 语音朗读（可选）",
        }
        self.assertEqual(list(wizard.model_chips), list(expected))
        for key, label in expected.items():
            chip = wizard.model_chips[key]
            self.assertEqual(chip.text(), "已就绪", key)
            self.assertEqual(chip.objectName(), "ChipOk", key)
            self.assertFalse(chip.isHidden(), key)
            self.assertIn(label, "\n".join(_label_texts(wizard.stack.widget(1))), key)
        self.assertEqual(wizard.all_ready_chip.text(), "全部就绪")
        self.assertEqual(wizard.all_ready_chip.objectName(), "ChipOk")
        self.assertFalse(wizard.all_ready_chip.isHidden())
        self.assertTrue(wizard.summary_label.isHidden())
        self.assertTrue(wizard.download_btn.isHidden())
        self.assertTrue(wizard.next_btn.isEnabled())
        self.assertEqual(wizard.next_btn.text(), "下一步")
        self.assertFalse(wizard.next_btn.isHidden())
        self.assertFalse(wizard.back_btn.isHidden())
        self.assertEqual(wizard.step_labels[1].objectName(), "CardTitle")

    def test_required_models_missing_shows_download_and_blocks_next(self) -> None:
        wizard = self._make(_status(asr=False, mt=False), show=True)
        rec = self._watch(wizard)
        wizard.go_to(1)
        self._pump()
        for key in ("asr", "mt"):
            self.assertEqual(wizard.model_chips[key].text(), "未下载", key)
            self.assertEqual(wizard.model_chips[key].objectName(), "ChipWarn", key)
        for key in ("mt_fast", "ocr", "tts"):
            self.assertEqual(wizard.model_chips[key].text(), "已就绪", key)
            self.assertEqual(wizard.model_chips[key].objectName(), "ChipOk", key)
        self.assertEqual(
            wizard.summary_label.text(),
            "缺少必需模型：ASR 语音识别、MT 翻译，请点「去下载模型」",
        )
        self.assertEqual(wizard.summary_label.objectName(), "Hint")
        self.assertFalse(wizard.summary_label.isHidden())
        self.assertFalse(wizard.download_btn.isHidden())
        self.assertEqual(wizard.download_btn.text(), "去下载模型")
        self.assertEqual(wizard.download_btn.objectName(), "GhostBtn")
        self.assertTrue(wizard.all_ready_chip.isHidden())
        # 必需模型缺失时「下一步」禁用，点了也不走
        self.assertFalse(wizard.next_btn.isEnabled())
        wizard.next_btn.click()
        self._pump()
        self.assertEqual(wizard.current_step(), 1)
        # 「去下载模型」：只发 open_models_requested；不关窗、不跳步、不发 finished_ok
        wizard.download_btn.click()
        self._pump()
        self.assertEqual(rec.opened, 1)
        self.assertEqual(rec.finished, [])
        self.assertEqual(rec.started, 0)
        self.assertEqual(wizard.current_step(), 1)
        self.assertFalse(wizard._done)
        self.assertTrue(wizard.isVisible())

    def test_all_required_missing_lists_every_missing_label(self) -> None:
        wizard = self._make(_status(asr=False, mt=False, ocr=False))
        wizard.go_to(1)
        self.assertEqual(
            wizard.summary_label.text(),
            "缺少必需模型：ASR 语音识别、MT 翻译、OCR 文字识别，请点「去下载模型」",
        )
        for key in ("asr", "mt", "ocr"):
            self.assertEqual(wizard.model_chips[key].objectName(), "ChipWarn", key)
        self.assertFalse(wizard.download_btn.isHidden())
        self.assertFalse(wizard.next_btn.isEnabled())
        # 必需 + 可选都缺时，仍优先提示必需模型
        both = self._make(_status(asr=False, mt=False, ocr=False, mt_fast=False, tts=False))
        both.go_to(1)
        self.assertTrue(both.summary_label.text().startswith("缺少必需模型："))
        self.assertFalse(both.download_btn.isHidden())
        self.assertTrue(both.all_ready_chip.isHidden())

    def test_optional_only_missing_allows_next(self) -> None:
        wizard = self._make(_status(mt_fast=False, tts=False), show=True)
        rec = self._watch(wizard)
        wizard.go_to(1)
        self._pump()
        for key in ("mt_fast", "tts"):
            self.assertEqual(wizard.model_chips[key].text(), "未下载", key)
            self.assertEqual(wizard.model_chips[key].objectName(), "ChipWarn", key)
        for key in ("asr", "mt", "ocr"):
            self.assertEqual(wizard.model_chips[key].text(), "已就绪", key)
            self.assertEqual(wizard.model_chips[key].objectName(), "ChipOk", key)
        self.assertEqual(wizard.summary_label.text(), "可选模型未就绪，不影响基本使用")
        self.assertFalse(wizard.summary_label.isHidden())
        self.assertTrue(wizard.download_btn.isHidden())
        self.assertTrue(wizard.all_ready_chip.isHidden())
        # 可选缺失不影响前进
        self.assertTrue(wizard.next_btn.isEnabled())
        wizard.next_btn.click()
        self._pump()
        self.assertEqual(wizard.current_step(), 2)
        self.assertEqual(rec.opened, 0)
        self.assertEqual(rec.finished, [])
        self.assertEqual(rec.started, 0)
        self.assertFalse(wizard._done)

    def test_none_or_partial_model_status_is_safe(self) -> None:
        wizard = self._make(None)
        wizard.go_to(1)
        for key in _model_keys():
            self.assertEqual(wizard.model_chips[key].text(), "未下载", key)
            self.assertEqual(wizard.model_chips[key].objectName(), "ChipWarn", key)
        self.assertEqual(
            wizard.summary_label.text(),
            "缺少必需模型：ASR 语音识别、MT 翻译、OCR 文字识别，请点「去下载模型」",
        )
        self.assertFalse(wizard.download_btn.isHidden())
        self.assertFalse(wizard.next_btn.isEnabled())
        self.assertTrue(wizard.all_ready_chip.isHidden())
        # 空字典与 None 一样：缺 key 一律当“未下载”
        empty = self._make({})
        empty.go_to(1)
        self.assertEqual(empty.model_chips["asr"].text(), "未下载")
        self.assertFalse(empty.next_btn.isEnabled())
        # 只给必需 key：可选 key 缺省 → 可选提示，不阻挡下一步
        partial = self._make({"asr": True, "mt": True, "ocr": True})
        partial.go_to(1)
        self.assertEqual(partial.summary_label.text(), "可选模型未就绪，不影响基本使用")
        self.assertTrue(partial.next_btn.isEnabled())
        # 必需缺一个、可选也缺 → 只提示必需
        partial2 = self._make({"asr": True, "ocr": True})
        partial2.go_to(1)
        self.assertEqual(
            partial2.summary_label.text(), "缺少必需模型：MT 翻译，请点「去下载模型」"
        )
        self.assertFalse(partial2.next_btn.isEnabled())

    def test_set_model_status_refreshes_while_open(self) -> None:
        wizard = self._make(_status(asr=False, mt=False), show=True)
        rec = self._watch(wizard)
        wizard.go_to(1)
        self._pump()
        self.assertFalse(wizard.next_btn.isEnabled())
        self.assertEqual(wizard.model_chips["asr"].objectName(), "ChipWarn")

        wizard.set_model_status(_status(mt_fast=False))
        self._pump()
        self.assertTrue(wizard.next_btn.isEnabled())
        self.assertEqual(wizard.model_chips["asr"].text(), "已就绪")
        self.assertEqual(wizard.model_chips["asr"].objectName(), "ChipOk")
        self.assertTrue(wizard.download_btn.isHidden())
        self.assertTrue(wizard.all_ready_chip.isHidden())
        self.assertEqual(wizard.summary_label.text(), "可选模型未就绪，不影响基本使用")

        wizard.set_model_status(_all_ready())
        self._pump()
        self.assertFalse(wizard.all_ready_chip.isHidden())
        self.assertTrue(wizard.summary_label.isHidden())

        wizard.set_model_status(None)
        self._pump()
        self.assertFalse(wizard.next_btn.isEnabled())
        self.assertTrue(wizard.all_ready_chip.isHidden())
        self.assertFalse(wizard.download_btn.isHidden())
        self.assertEqual(rec.finished, [])
        self.assertFalse(wizard._done)
        self.assertEqual(wizard.current_step(), 1)

    # ------------------------------------------------------------------ 第 3 步
    def test_default_hotkeys_when_none(self) -> None:
        expected = [
            "Ctrl+Alt+L  开始/停止同传",
            "Ctrl+Alt+S  框选屏幕区域",
            "Ctrl+Alt+T  屏幕翻译一次",
            "Ctrl+Alt+H  显示/隐藏字幕",
            "Ctrl+Alt+P  显示/隐藏悬浮面板",
            "Ctrl+Alt+Q  退出程序",
        ]
        self.assertEqual(list(first_run.DEFAULT_HOTKEY_LINES), expected)
        wizard = self._make(hotkey_lines=None)
        wizard.go_to(2)
        self.assertEqual(wizard.current_step(), 2)
        self.assertEqual(wizard.hotkey_label.text(), "\n".join(expected))
        for line in expected:
            self.assertIn(line, wizard.hotkey_label.text())
        # 显式空列表按空处理（不回落默认），不崩
        empty = self._make(hotkey_lines=[])
        empty.go_to(2)
        self.assertEqual(empty.hotkey_label.text(), "")

    def test_start_step_shows_custom_hotkeys_and_tips(self) -> None:
        custom = ["Alt+1  自定义动作一", "Alt+2  自定义动作二"]
        wizard = self._make(hotkey_lines=custom)
        wizard.go_to(2)
        self.assertEqual(wizard.hotkey_label.text(), "\n".join(custom))
        self.assertEqual(wizard.step_labels[2].objectName(), "CardTitle")
        self.assertEqual(wizard.step_labels[1].objectName(), "Muted")
        texts = "\n".join(_label_texts(wizard.stack.widget(2)))
        for needle in (
            "随时可在「设置」页改键",
            "字幕窗默认点击穿透，需拖动时点「移动字幕」",
            "本地推理",
            "不会上传",
        ):
            self.assertIn(needle, texts)
        # 第 3 步按钮：上一步 / 开始同传 / 完成（PrimaryBtn）/ 跳过引导
        self.assertEqual(wizard.finish_btn.text(), "完成")
        self.assertEqual(wizard.finish_btn.objectName(), "PrimaryBtn")
        self.assertFalse(wizard.finish_btn.isHidden())
        self.assertFalse(wizard.back_btn.isHidden())
        self.assertFalse(wizard.start_btn.isHidden())
        self.assertEqual(wizard.start_btn.text(), "开始同传")
        self.assertEqual(wizard.start_btn.objectName(), "GhostBtn")
        self.assertFalse(wizard.skip_btn.isHidden())
        self.assertTrue(wizard.next_btn.isHidden())
        self.assertEqual(
            [wizard.back_btn.text(), wizard.start_btn.text(), wizard.finish_btn.text(), wizard.skip_btn.text()],
            ["上一步", "开始同传", "完成", "跳过引导"],
        )

    def test_next_and_back_navigation(self) -> None:
        wizard = self._make(show=True)
        self.assertEqual(wizard.current_step(), 0)
        self.assertFalse(wizard.next_btn.isHidden())
        self.assertTrue(wizard.back_btn.isHidden())
        self.assertTrue(wizard.finish_btn.isHidden())
        self.assertTrue(wizard.start_btn.isHidden())
        wizard.next_btn.click()
        self._pump()
        self.assertEqual(wizard.current_step(), 1)
        self.assertFalse(wizard.back_btn.isHidden())
        self.assertFalse(wizard.next_btn.isHidden())
        wizard.next_btn.click()
        self._pump()
        self.assertEqual(wizard.current_step(), 2)
        self.assertTrue(wizard.next_btn.isHidden())
        self.assertFalse(wizard.finish_btn.isHidden())
        self.assertFalse(wizard.start_btn.isHidden())
        self.assertFalse(wizard.back_btn.isHidden())
        self.assertFalse(wizard.skip_btn.isHidden())
        wizard.back_btn.click()
        self._pump()
        self.assertEqual(wizard.current_step(), 1)
        wizard.back_btn.click()
        self._pump()
        self.assertEqual(wizard.current_step(), 0)

    def test_go_to_and_current_step_clamp(self) -> None:
        wizard = self._make()
        wizard.go_to(-5)
        self.assertEqual(wizard.current_step(), 0)
        self.assertEqual(wizard.stack.currentIndex(), 0)
        wizard.go_to(99)
        self.assertEqual(wizard.current_step(), 2)
        self.assertEqual(wizard.stack.currentIndex(), 2)
        wizard.go_to(1)
        self.assertEqual(wizard.current_step(), 1)
        wizard.go_to(0)
        self.assertEqual(wizard.current_step(), 0)
        wizard.go_to(2)
        self.assertEqual(wizard.current_step(), 2)
        self.assertEqual(wizard.step_labels[2].objectName(), "CardTitle")

    # ------------------------------------------------------------ 完成 / 跳过 / 关闭
    def test_finish_emits_true_once_and_accepts(self) -> None:
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        wizard.go_to(2)
        self._pump()
        wizard.finish_btn.click()
        self._pump()
        self.assertEqual(rec.finished, [True])
        self.assertEqual(wizard.result(), QDialog.DialogCode.Accepted.value)
        self.assertFalse(wizard.isVisible())
        self.assertTrue(wizard._done)
        # 已完成后再 accept / close：finished_ok 不重发，也不会变回 False
        wizard.accept()
        wizard.close()
        wizard.finish_btn.click()
        self._pump()
        self.assertEqual(rec.finished, [True])
        self.assertEqual(wizard.result(), QDialog.DialogCode.Accepted.value)
        self.assertEqual(rec.opened, 0)
        self.assertEqual(rec.started, 0)

    def test_accept_emits_before_dialog_result_changes(self) -> None:
        wizard = self._make(show=True)
        seen: list[tuple[bool, int, bool]] = []
        wizard.finished_ok.connect(lambda ok: seen.append((ok, wizard.result(), wizard.isVisible())))
        wizard.accept()
        self._pump()
        self.assertEqual(seen, [(True, 0, True)]), "finished_ok 应在对话框关闭/result 变更之前发出"
        self.assertEqual(wizard.result(), QDialog.DialogCode.Accepted.value)
        self.assertFalse(wizard.isVisible())

    def test_skip_emits_false_once_and_closes(self) -> None:
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        wizard.go_to(1)
        self._pump()
        wizard.skip_btn.click()
        self._pump()
        self.assertEqual(rec.finished, [False])
        self.assertEqual(wizard.result(), QDialog.DialogCode.Rejected.value)
        self.assertFalse(wizard.isVisible())
        self.assertTrue(wizard._done)
        # 跳过后再 skip / close / accept：不重发、不改结果
        wizard.skip()
        wizard.close()
        wizard.accept()
        self._pump()
        self.assertEqual(rec.finished, [False])
        self.assertEqual(wizard.result(), QDialog.DialogCode.Rejected.value)
        self.assertFalse(wizard.isVisible())
        self.assertEqual(rec.opened, 0)
        self.assertEqual(rec.started, 0)

    def test_close_button_emits_false_once(self) -> None:
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        wizard.close()
        self._pump()
        self.assertEqual(rec.finished, [False])
        self.assertFalse(wizard.isVisible())
        self.assertTrue(wizard._done)
        self.assertEqual(wizard.result(), QDialog.DialogCode.Rejected.value)
        wizard.close()
        self._pump()
        self.assertEqual(rec.finished, [False])

    def test_accept_then_close_does_not_emit_false(self) -> None:
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        wizard.accept()
        self._pump()
        wizard.close()
        self._pump()
        self.assertEqual(rec.finished, [True])
        self.assertEqual(wizard.result(), QDialog.DialogCode.Accepted.value)

    def test_hide_does_not_finish_and_accept_after_hide_still_emits_true(self) -> None:
        """父窗口可先 hide()（例如切到模型页 / 开始同传），hide 不算跳过、不发 finished_ok。"""
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        wizard.go_to(1)
        wizard.hide()
        self._pump()
        self.assertFalse(wizard.isVisible())
        self.assertEqual(rec.finished, [])
        self.assertFalse(wizard._done)
        # 隐藏后仍可再次显示，状态不变
        wizard.show()
        self._pump()
        self.assertTrue(wizard.isVisible())
        self.assertEqual(wizard.current_step(), 1)
        # 另一实例：hide() 后由「开始同传」路径调用 accept()，仍应发 finished_ok(True)
        second = self._make(show=True)
        rec2 = self._watch(second)
        second.go_to(2)
        second.hide()
        second.accept()
        self._pump()
        self.assertEqual(rec2.finished, [True])
        self.assertEqual(second.result(), QDialog.DialogCode.Accepted.value)
        self.assertFalse(second.isVisible())

    def test_reject_direct_emits_false_once(self) -> None:
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        wizard.reject()
        self._pump()
        self.assertEqual(rec.finished, [False])
        self.assertFalse(wizard.isVisible())
        self.assertEqual(wizard.result(), QDialog.DialogCode.Rejected.value)
        wizard.reject()
        self._pump()
        self.assertEqual(rec.finished, [False])

    def test_escape_key_acts_as_skip(self) -> None:
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        wizard.go_to(1)
        self._pump()
        QTest.keyClick(wizard, Qt.Key.Key_Escape)
        self._pump()
        self.assertEqual(rec.finished, [False])
        self.assertFalse(wizard.isVisible())
        self.assertTrue(wizard._done)
        self.assertEqual(wizard.result(), QDialog.DialogCode.Rejected.value)
        self.assertEqual(wizard.current_step(), 1)
        self.assertEqual(rec.opened, 0)
        self.assertEqual(rec.started, 0)

    def test_escape_event_ignored_when_done(self) -> None:
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        wizard.accept()
        self._pump()
        QTest.keyClick(wizard, Qt.Key.Key_Escape)
        self._pump()
        self.assertEqual(rec.finished, [True])
        self.assertEqual(wizard.result(), QDialog.DialogCode.Accepted.value)

    def test_escape_key_from_focused_button_also_skips(self) -> None:
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        wizard.next_btn.setFocus()
        self._pump()
        # 真实键盘路径：Esc 先给焦点按钮，按钮忽略后冒泡到 QDialog.keyPressEvent
        QTest.keyClick(wizard.next_btn, Qt.Key.Key_Escape)
        self._pump()
        self.assertEqual(rec.finished, [False])
        self.assertFalse(wizard.isVisible())

    def test_enter_key_via_default_button(self) -> None:
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        QTest.keyClick(wizard, Qt.Key.Key_Return)
        self._pump()
        self.assertEqual(wizard.current_step(), 1)
        self.assertEqual(rec.finished, [])
        QTest.keyClick(wizard, Qt.Key.Key_Return)
        self._pump()
        self.assertEqual(wizard.current_step(), 2)
        QTest.keyClick(wizard, Qt.Key.Key_Return)
        self._pump()
        self.assertEqual(rec.finished, [True])
        self.assertEqual(wizard.result(), QDialog.DialogCode.Accepted.value)

    def test_start_live_button_emits_then_completes(self) -> None:
        wizard = self._make(_status(mt_fast=False), show=True)
        rec = self._watch(wizard)
        order: list[object] = []
        wizard.start_live_requested.connect(lambda: order.append("start_live_requested"))
        wizard.finished_ok.connect(lambda ok: order.append(("finished_ok", ok)))
        wizard.go_to(2)
        self._pump()
        wizard.start_btn.click()
        self._pump()
        self.assertEqual(order, ["start_live_requested", ("finished_ok", True)])
        self.assertEqual(rec.started, 1)
        self.assertEqual(rec.finished, [True])
        self.assertEqual(wizard.result(), QDialog.DialogCode.Accepted.value)
        self.assertFalse(wizard.isVisible())
        self.assertTrue(wizard._done)
        # 已完成后不再重复发
        wizard.start_btn.click()
        wizard.accept()
        self._pump()
        self.assertEqual(rec.started, 1)
        self.assertEqual(rec.finished, [True])

    def test_skip_from_step3_emits_false(self) -> None:
        wizard = self._make(show=True)
        rec = self._watch(wizard)
        wizard.go_to(2)
        self._pump()
        self.assertFalse(wizard.skip_btn.isHidden())
        wizard.skip_btn.click()
        self._pump()
        self.assertEqual(rec.finished, [False])
        self.assertFalse(wizard.isVisible())
        self.assertEqual(rec.started, 0)
        self.assertEqual(rec.opened, 0)

    # ------------------------------------------------------------------ 布局
    def test_shown_dialog_is_fixed_width_and_not_clipped(self) -> None:
        wizard = self._make(show=True)
        self.assertEqual(wizard.width(), 560)
        stack_height = wizard.stack.height()
        self.assertGreater(stack_height, 0)
        for step in range(3):
            wizard.go_to(step)
            self._pump()
            page = wizard.stack.currentWidget()
            # 三页共用一个 QStackedWidget；页面最小高度不应超过栈高度（否则被裁切/滚动）
            self.assertLessEqual(
                page.minimumSizeHint().height(),
                stack_height,
                f"step {step} 的最小内容高度超过 stack 高度，页面可能被裁切",
            )
        # 页面里的按钮都在弹窗客户区内
        rect = wizard.rect()
        for button in (wizard.skip_btn, wizard.back_btn, wizard.start_btn, wizard.finish_btn):
            top_left = button.mapTo(wizard, button.rect().topLeft())
            self.assertTrue(rect.contains(top_left), button.text())
            self.assertGreaterEqual(top_left.x(), 0)
            self.assertLessEqual(top_left.y() + button.height(), rect.height())


if __name__ == "__main__":
    unittest.main(verbosity=2)
