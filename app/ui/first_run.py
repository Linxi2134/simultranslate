"""首次运行向导（同传小译 / SimulTranslate）。

三步引导，自包含的 ``QDialog``：

1. 选择音源：说明系统声音（默认）/ 麦克风 / 音频文件，并介绍本地隐私；
2. 检查模型：按 ``model_status`` 展示各模型「已就绪 / 未下载」，缺必需模型时可请求打开模型页；
3. 开始使用：热键速览、小贴士与隐私说明。

本模块只依赖 PySide6 与 theme.py 约定的 objectName（Card / CardTitle / Hint / Muted /
PrimaryBtn / GhostBtn / LinkBtn / ChipOk / ChipWarn / PageTitle / PageDesc / PathLabel），
不导入 main_window，也不导入任何控制器。

父窗口接线建议::

    wiz = FirstRunWizard(self, model_status=config.model_status(), hotkey_lines=lines)
    wiz.open_models_requested.connect(self._on_first_run_open_models)
    wiz.start_live_requested.connect(self._on_first_run_start_live)
    wiz.finished_ok.connect(self._on_first_run_finished)
    wiz.exec()

信号语义（均在主线程同步直连）：

* ``open_models_requested``：用户点了「去下载模型」。向导**不会**关闭、也不会离开第 2 步；
  父窗口切到模型页后，下载完成可调用 :meth:`FirstRunWizard.set_model_status` 刷新状态。
* ``start_live_requested``：用户在第 3 步点了「开始同传」。先发本信号，随后走 ``accept()``：
  发 ``finished_ok(True)`` 并以 Accepted 关闭。
* ``finished_ok(bool)``：整个生命周期只发一次。``True`` = 完成（或点「开始同传」）；
  ``False`` = 跳过引导 / Esc / 点 X / 关闭 / 直接调用 ``reject()``。
  发 ``finished_ok(True)`` 时对话框尚未切到 Accepted；发 ``False`` 时也尚未隐藏，
  需要读取 ``result()`` 的槽请用 ``QTimer.singleShot(0, ...)`` 或等 ``exec()`` 返回。

可用的公开属性（便于父窗口或测试定位控件）：``stack``、``step_labels``、``model_chips``、
``summary_label``、``all_ready_chip``、``download_btn``、``hotkey_label``、``skip_btn``、
``back_btn``、``next_btn``、``start_btn``、``finish_btn``。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCloseEvent, QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

#: 向导固定宽度（逻辑像素）
WIZARD_WIDTH = 560
WINDOW_TITLE = "欢迎使用 同传小译"

#: 顶部步骤指示（也是第 1/2/3 页的标题）
STEP_TITLES: tuple[str, ...] = ("① 选择音源", "② 检查模型", "③ 开始使用")

#: 第 3 步默认热键速览（与 app.config.HotkeySettings 的默认值一致）
DEFAULT_HOTKEY_LINES: tuple[str, ...] = (
    "Ctrl+Alt+L  开始/停止同传",
    "Ctrl+Alt+S  框选屏幕区域",
    "Ctrl+Alt+T  屏幕翻译一次",
    "Ctrl+Alt+H  显示/隐藏字幕",
    "Ctrl+Alt+P  显示/隐藏悬浮面板",
    "Ctrl+Alt+Q  退出程序",
)

#: 第 1 步音源说明：(名称, 说明)
SOURCE_ITEMS: tuple[tuple[str, str], ...] = (
    ("系统声音（默认）", "抓取电脑正在播放的声音，适合网课、会议、视频。"),
    ("麦克风", "收录麦克风里的说话声，适合面对面交流、线下讲座。"),
    ("音频文件", "导入本地录音或视频文件，适合复盘会议、整理课程。"),
)

#: 模型清单：(model_status 的 key, 显示名称, 是否必需)
MODEL_ROWS: tuple[tuple[str, str, bool], ...] = (
    ("asr", "ASR 语音识别", True),
    ("mt", "MT 翻译", True),
    ("mt_fast", "快译 Opus-MT（可选）", False),
    ("ocr", "OCR 文字识别", True),
    ("tts", "TTS 语音朗读（可选）", False),
)

#: 第 3 步的小贴士（末行是隐私说明）
TIPS: tuple[str, ...] = (
    "随时可在「设置」页改键。",
    "字幕窗默认点击穿透，需拖动时点「移动字幕」。",
    "隐私：本地推理，音频与文本只在本机处理，不会上传。",
)

DOWNLOAD_BTN_TEXT = "去下载模型"
ALL_READY_TEXT = "全部就绪"
OPTIONAL_MISSING_TEXT = "可选模型未就绪，不影响基本使用"


def _normalise_status(model_status: dict[str, bool] | None) -> dict[str, bool]:
    """把外部状态表规整成 5 个 key 的 bool 字典；``None`` 视为全部未就绪。"""
    raw = model_status or {}
    return {key: bool(raw.get(key, False)) for key, _label, _required in MODEL_ROWS}


def _set_object_name(widget: QWidget, object_name: str) -> None:
    """改 objectName 后重新 polish，让新的 QSS 规则立即生效（不写死颜色，主题安全）。"""
    if widget.objectName() == object_name:
        return
    widget.setObjectName(object_name)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def _make_chip(text: str, parent: QWidget, object_name: str, min_width: int = 64) -> QLabel:
    """状态 pill：与主窗口模型页同款（ChipOk 绿 / ChipWarn 琥珀）。"""
    chip = QLabel(text, parent)
    chip.setObjectName(object_name)
    chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
    chip.setMinimumWidth(min_width)
    chip.setFixedHeight(22)
    return chip


class FirstRunWizard(QDialog):
    """首次运行向导（3 步，固定宽约 560px）。"""

    open_models_requested = Signal()
    start_live_requested = Signal()
    finished_ok = Signal(bool)

    def __init__(
        self,
        parent: QWidget | None = None,
        model_status: dict[str, bool] | None = None,
        hotkey_lines: list[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._done: bool = False
        self._model_status: dict[str, bool] = _normalise_status(model_status)
        self._required_ready: bool = False
        self._hotkey_lines: list[str] = (
            list(DEFAULT_HOTKEY_LINES) if hotkey_lines is None else [str(x) for x in hotkey_lines]
        )

        self.setWindowTitle(WINDOW_TITLE)
        # 有父窗口时是窗口模态；无父窗口 show() 时也按 window-modal 处理，exec() 同样是模态。
        self.setWindowModality(Qt.WindowModality.WindowModal)
        # 任务卡要求「置顶」：首次向导浮在主窗口和其它窗口之上（只改这一位，保留默认标题栏/关闭按钮）。
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setFixedWidth(WIZARD_WIDTH)

        self._build_ui()
        self._apply_model_status()
        self.go_to(0)
        self.adjustSize()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 20)
        root.setSpacing(14)

        title = QLabel("欢迎使用 同传小译", self)
        title.setObjectName("PageTitle")
        root.addWidget(title)

        subtitle = QLabel("三步完成首次设置，之后随时可以在「设置」页调整。", self)
        subtitle.setObjectName("PageDesc")
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        step_row = QHBoxLayout()
        step_row.setContentsMargins(0, 0, 0, 0)
        step_row.setSpacing(18)
        self.step_labels: list[QLabel] = []
        for text in STEP_TITLES:
            label = QLabel(text, self)
            label.setObjectName("Muted")
            self.step_labels.append(label)
            step_row.addWidget(label)
        step_row.addStretch(1)
        root.addLayout(step_row)

        self.stack = QStackedWidget(self)
        self.stack.addWidget(self._build_source_page())
        self.stack.addWidget(self._build_models_page())
        self.stack.addWidget(self._build_start_page())
        root.addWidget(self.stack)

        # ---- 底部操作栏：左「跳过引导」，右按步骤切换按钮 ----
        foot = QHBoxLayout()
        foot.setContentsMargins(0, 0, 0, 0)
        foot.setSpacing(8)

        self.skip_btn = QPushButton("跳过引导", self)
        self.skip_btn.setObjectName("LinkBtn")
        self.skip_btn.setFixedHeight(32)
        self.skip_btn.setAutoDefault(False)
        self.skip_btn.setToolTip("先不设置，直接进入主界面；之后随时可在「设置」页调整")
        self.skip_btn.clicked.connect(self.skip)
        foot.addWidget(self.skip_btn, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        foot.addStretch(1)

        self.back_btn = QPushButton("上一步", self)
        self.back_btn.setObjectName("GhostBtn")
        self.back_btn.setFixedHeight(32)
        self.back_btn.setAutoDefault(False)
        self.back_btn.clicked.connect(self._go_back)
        foot.addWidget(self.back_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.start_btn = QPushButton("开始同传", self)
        self.start_btn.setObjectName("GhostBtn")
        self.start_btn.setFixedHeight(32)
        self.start_btn.setAutoDefault(False)
        self.start_btn.setToolTip("关闭引导并立即开始同声传译")
        self.start_btn.clicked.connect(self._start_live)
        foot.addWidget(self.start_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.next_btn = QPushButton("下一步", self)
        self.next_btn.setObjectName("PrimaryBtn")
        self.next_btn.setFixedHeight(32)
        self.next_btn.setAutoDefault(True)
        self.next_btn.clicked.connect(self._go_next)
        foot.addWidget(self.next_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.finish_btn = QPushButton("完成", self)
        self.finish_btn.setObjectName("PrimaryBtn")
        self.finish_btn.setFixedHeight(32)
        self.finish_btn.setAutoDefault(True)
        self.finish_btn.setToolTip("完成引导，进入主界面")
        self.finish_btn.clicked.connect(self.accept)
        foot.addWidget(self.finish_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        root.addLayout(foot)

    def _build_source_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        card = QFrame(page)
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(20, 16, 20, 18)
        cl.setSpacing(12)
        head = QLabel("三种音源，按场景选择", card)
        head.setObjectName("CardTitle")
        cl.addWidget(head)

        for name, desc in SOURCE_ITEMS:
            row = QVBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(2)
            name_label = QLabel(name, card)
            name_label.setObjectName("CardTitle")
            desc_label = QLabel(desc, card)
            desc_label.setObjectName("Hint")
            desc_label.setWordWrap(True)
            row.addWidget(name_label)
            row.addWidget(desc_label)
            cl.addLayout(row)
        lay.addWidget(card)

        privacy = QFrame(page)
        privacy.setObjectName("Card")
        pl = QVBoxLayout(privacy)
        pl.setContentsMargins(20, 14, 20, 16)
        pl.setSpacing(4)
        phead = QLabel("隐私保护", privacy)
        phead.setObjectName("CardTitle")
        pl.addWidget(phead)
        ptext = QLabel(
            "本地推理，不上传音频：语音识别、翻译与朗读全部在本机完成，音频与文本不会离开这台电脑。",
            privacy,
        )
        ptext.setObjectName("Hint")
        ptext.setWordWrap(True)
        pl.addWidget(ptext)
        lay.addWidget(privacy)

        tip = QLabel("开始后可在「同传」页随时切换音源与语言，不必一次选对。", page)
        tip.setObjectName("Hint")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        lay.addStretch(1)
        return page

    def _build_models_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        intro = QLabel(
            "以下是同传与屏幕翻译需要的本地模型。缺少必需模型时请先下载；可选模型不影响基本使用。",
            page,
        )
        intro.setObjectName("Hint")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        card = QFrame(page)
        card.setObjectName("Card")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(20, 14, 20, 14)
        cl.setSpacing(8)

        head = QLabel("模型清单", card)
        head.setObjectName("CardTitle")
        cl.addWidget(head)

        rows_box = QVBoxLayout()
        rows_box.setContentsMargins(0, 0, 0, 0)
        rows_box.setSpacing(0)
        self.model_chips: dict[str, QLabel] = {}
        for key, label_text, _required in MODEL_ROWS:
            row = QFrame(card)
            row.setObjectName("ModelRow")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 6, 0, 6)
            rl.setSpacing(8)
            name = QLabel(label_text, row)
            name.setObjectName("ModelName")
            chip = _make_chip("", row, "ChipWarn")
            rl.addWidget(name, 1)
            rl.addWidget(chip, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.model_chips[key] = chip
            rows_box.addWidget(row)
        cl.addLayout(rows_box)

        # 缺模型时的提示行（左对齐、可换行）
        self.summary_label = QLabel("", card)
        self.summary_label.setObjectName("Hint")
        self.summary_label.setWordWrap(True)
        self.summary_label.setVisible(False)
        cl.addWidget(self.summary_label)

        # 状态行：右侧显示「全部就绪」pill 或「去下载模型」按钮
        status_row = QHBoxLayout()
        status_row.setContentsMargins(0, 0, 0, 0)
        status_row.setSpacing(8)
        status_row.addStretch(1)
        self.all_ready_chip = _make_chip(ALL_READY_TEXT, card, "ChipOk", min_width=72)
        self.all_ready_chip.setVisible(False)
        status_row.addWidget(
            self.all_ready_chip, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.download_btn = QPushButton(DOWNLOAD_BTN_TEXT, card)
        self.download_btn.setObjectName("GhostBtn")
        self.download_btn.setFixedHeight(32)
        self.download_btn.setAutoDefault(False)
        self.download_btn.setToolTip("前往主窗口的模型页下载缺少的模型")
        self.download_btn.clicked.connect(self._request_models)
        status_row.addWidget(
            self.download_btn, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        cl.addLayout(status_row)

        lay.addWidget(card)
        lay.addStretch(1)
        return page

    def _build_start_page(self) -> QWidget:
        page = QWidget(self)
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        hk_card = QFrame(page)
        hk_card.setObjectName("Card")
        hl = QVBoxLayout(hk_card)
        hl.setContentsMargins(20, 16, 20, 18)
        hl.setSpacing(10)
        hk_title = QLabel("快捷键速览", hk_card)
        hk_title.setObjectName("CardTitle")
        hl.addWidget(hk_title)
        self.hotkey_label = QLabel("\n".join(self._hotkey_lines), hk_card)
        self.hotkey_label.setObjectName("PathLabel")
        self.hotkey_label.setWordWrap(True)
        self.hotkey_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.hotkey_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        hl.addWidget(self.hotkey_label)
        lay.addWidget(hk_card)

        tip_card = QFrame(page)
        tip_card.setObjectName("Card")
        tl = QVBoxLayout(tip_card)
        tl.setContentsMargins(20, 14, 20, 16)
        tl.setSpacing(8)
        tip_title = QLabel("小贴士", tip_card)
        tip_title.setObjectName("CardTitle")
        tl.addWidget(tip_title)
        for text in TIPS:
            lab = QLabel(text, tip_card)
            lab.setObjectName("Hint")
            lab.setWordWrap(True)
            tl.addWidget(lab)
        lay.addWidget(tip_card)

        lay.addStretch(1)
        return page

    # -------------------------------------------------------------- 状态刷新
    def _apply_model_status(self) -> None:
        """按 ``self._model_status`` 刷新第 2 步的 chip、提示与按钮。"""
        missing_required: list[str] = []
        missing_optional: list[str] = []
        for key, label_text, required in MODEL_ROWS:
            ready = bool(self._model_status.get(key, False))
            chip = self.model_chips[key]
            chip.setText("已就绪" if ready else "未下载")
            _set_object_name(chip, "ChipOk" if ready else "ChipWarn")
            if not ready:
                (missing_required if required else missing_optional).append(label_text)
        self._required_ready = not missing_required

        self.all_ready_chip.setVisible(False)
        self.download_btn.setVisible(False)
        self.summary_label.setVisible(False)
        if missing_required:
            self.summary_label.setText(
                f"缺少必需模型：{'、'.join(missing_required)}，请点「{DOWNLOAD_BTN_TEXT}」"
            )
            self.summary_label.setVisible(True)
            self.download_btn.setVisible(True)
        elif missing_optional:
            self.summary_label.setText(OPTIONAL_MISSING_TEXT)
            self.summary_label.setVisible(True)
        else:
            self.all_ready_chip.setVisible(True)
        self._sync_controls()

    def set_model_status(self, model_status: dict[str, bool] | None) -> None:
        """更新模型就绪快照并刷新第 2 步（父窗口下载完成、向导仍打开时可调用）。"""
        self._model_status = _normalise_status(model_status)
        self._apply_model_status()
        if self.isVisible():
            # 提示行/按钮出现或消失会改变页面高度：让弹窗随内容贴合，避免内容被压扁
            self.adjustSize()

    # ------------------------------------------------------------ 步骤与按钮
    def current_step(self) -> int:
        return int(self.stack.currentIndex())

    def go_to(self, step: int) -> None:
        """跳到指定步骤（自动 clamp 到 0..2）；供测试或父窗口程序化调用。"""
        target = max(0, min(self.stack.count() - 1, int(step)))
        self.stack.setCurrentIndex(target)
        self._sync_step()

    def _sync_step(self) -> None:
        step = self.current_step()
        for i, label in enumerate(self.step_labels):
            _set_object_name(label, "CardTitle" if i == step else "Muted")
        self._sync_controls()

    def _sync_controls(self) -> None:
        step = self.current_step()
        self.back_btn.setVisible(step in (1, 2))
        self.next_btn.setVisible(step in (0, 1))
        can_next = step == 0 or self._required_ready
        self.next_btn.setEnabled(can_next)
        self.next_btn.setToolTip("" if can_next else "请先下载缺少的必需模型")
        # 回车默认键随步骤切换：第 1/2 步触发「下一步」，第 3 步触发「完成」
        self.next_btn.setDefault(step in (0, 1))
        self.finish_btn.setDefault(step == 2)
        self.start_btn.setVisible(step == 2)
        self.finish_btn.setVisible(step == 2)

    def _go_next(self) -> None:
        step = self.current_step()
        if step >= 2:
            return
        if step == 1 and not self._required_ready:
            return
        self.go_to(step + 1)

    def _go_back(self) -> None:
        self.go_to(self.current_step() - 1)

    def _request_models(self) -> None:
        """「去下载模型」：只发信号，不停留/不关闭由父窗口决定。"""
        if self._done:
            return
        self.open_models_requested.emit()

    def _start_live(self) -> None:
        """「开始同传」：先请求开始同传，再按“完成”关闭（finished_ok(True) 只发一次）。"""
        if self._done:
            return
        self.start_live_requested.emit()
        self.accept()

    # ------------------------------------------------------------ 结束与关闭
    def _emit_finished(self, ok: bool) -> None:
        """finished_ok 的唯一出口：先置 ``_done`` 再 emit，保证只发一次。"""
        if self._done:
            return
        self._done = True
        self.finished_ok.emit(ok)

    def accept(self) -> None:
        """完成：先发 finished_ok(True)，再交给 QDialog.accept()（result=Accepted）。"""
        if self._done:
            return
        self._emit_finished(True)
        super().accept()

    def reject(self) -> None:
        """以 Rejected 关闭（Esc / X 之外的直接拒绝路径）：未完成时按跳过发 False。"""
        if self._done:
            return
        self._emit_finished(False)
        super().reject()

    def skip(self) -> None:
        """跳过引导：先发 finished_ok(False)，再以 Rejected 关闭。"""
        if self._done:
            return
        self._emit_finished(False)
        super().reject()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt 覆写
        """Esc 等同于「跳过引导」（而不是静默 reject、漏发 finished_ok）。"""
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.skip()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 - Qt 覆写
        """点 X / 系统关闭：未完成则发 finished_ok(False)（仅一次），再按 Rejected 关闭。"""
        if not self._done:
            self._emit_finished(False)
        if self.isVisible():
            super().reject()  # 基类 reject 绕过本类覆写，避免重复发信号
        event.accept()


__all__ = [
    "FirstRunWizard",
    "WINDOW_TITLE",
    "WIZARD_WIDTH",
    "STEP_TITLES",
    "DEFAULT_HOTKEY_LINES",
    "SOURCE_ITEMS",
    "MODEL_ROWS",
    "TIPS",
    "DOWNLOAD_BTN_TEXT",
    "ALL_READY_TEXT",
    "OPTIONAL_MISSING_TEXT",
]
