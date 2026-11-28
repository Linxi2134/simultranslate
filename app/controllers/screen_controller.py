"""屏幕翻译控制器：把 ScreenPipeline 包装成 Qt 信号。"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, Signal

from app.models import ScreenConfig, ScreenRegion


@dataclass
class _GrabCard:
    """跨线程抓图请求：管线线程发信号，UI 线程隐藏面板→截图→恢复。"""

    region: ScreenRegion
    event: threading.Event = field(default_factory=threading.Event)
    img: object | None = None
    error: Exception | None = None


class _Events:
    def __init__(self, ctrl: "ScreenController") -> None:
        self.ctrl = ctrl

    def lines(self, items: list) -> None:
        self.ctrl.lines.emit(list(items))

    def status(self, message: str) -> None:
        self.ctrl.status.emit(str(message))

    def error(self, message: str) -> None:
        self.ctrl.error.emit(str(message))


class ScreenController(QObject):
    lines = Signal(list)
    status = Signal(str)
    error = Signal(str)
    runningChanged = Signal(bool)
    grabRequested = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._pipeline = None
        self._events = _Events(self)
        self._thread: threading.Thread | None = None
        self._cfg: ScreenConfig | None = None
        self._exclude_rects: list[tuple[int, int, int, int]] = []
        self.ui_grab = False  # MainWindow 连接 grabRequested 后置 True

    def set_exclude_rects(self, rects: list[tuple[int, int, int, int]]) -> None:
        """设置需要从 OCR 截图中涂黑的窗口矩形（物理屏幕坐标）。"""
        self._exclude_rects = [(int(a), int(b), int(c), int(d)) for a, b, c, d in rects]
        if self._pipeline is not None:
            self._pipeline.exclude_rects = list(self._exclude_rects)

    def grab_sync(self, region: ScreenRegion, timeout: float = 1.5):
        """在 UI 线程抓图（覆盖模式会先临时隐藏面板），返回 RGB ndarray。"""
        card = _GrabCard(region)
        self.grabRequested.emit(card)
        if not card.event.wait(timeout):
            raise RuntimeError("抓图超时（UI 线程未响应）")
        if card.error is not None:
            raise card.error
        return card.img

    @property
    def is_running(self) -> bool:
        return self._pipeline is not None and self._pipeline.running

    @property
    def last_lines(self) -> list:
        return getattr(self._pipeline, "_last_lines", []) if self._pipeline else []

    @property
    def last_image(self):
        return getattr(self._pipeline, "last_image", None) if self._pipeline else None

    def start(self, cfg: ScreenConfig) -> None:
        if cfg.region is None or not cfg.region.is_valid:
            self.error.emit("请先框选屏幕区域（默认 Ctrl+Alt+S）")
            return
        if self._pipeline is not None:
            self._pipeline.cfg = cfg
            self._cfg = cfg
            return
        from app.engine.screen_pipeline import ScreenPipeline

        self._cfg = cfg
        grabber = self.grab_sync if self.ui_grab else None
        self._pipeline = ScreenPipeline(cfg, self._events, grabber=grabber)
        self._pipeline.exclude_rects = list(self._exclude_rects)
        self.status.emit("正在加载屏幕翻译模型…")
        self._thread = threading.Thread(target=self._bootstrap, name="screen-boot", daemon=True)
        self._thread.start()

    def _bootstrap(self) -> None:
        try:
            self._pipeline.start()
        except Exception as exc:  # noqa: BLE001
            self.error.emit(f"屏幕翻译启动失败：{exc}")
            self._pipeline = None
            self.runningChanged.emit(False)
            return
        self.runningChanged.emit(True)

    def update_region(self, region: ScreenRegion) -> None:
        if self._cfg is not None:
            self._cfg.region = region
        if self._pipeline is not None:
            self._pipeline.cfg.region = region

    def set_interval(self, interval_s: float) -> None:
        if self._cfg is not None:
            self._cfg.interval_s = max(0.3, float(interval_s))
        if self._pipeline is not None:
            self._pipeline.cfg.interval_s = max(0.3, float(interval_s))

    def stop(self) -> None:
        pipe = self._pipeline
        self._pipeline = None
        if pipe is not None:
            threading.Thread(target=pipe.stop, name="screen-stop", daemon=True).start()
        self.runningChanged.emit(False)
        self.status.emit("屏幕翻译已停止")

    def translate_once(self, region: ScreenRegion | None = None) -> None:
        from app.engine.screen_pipeline import ScreenPipeline

        cfg = self._cfg or ScreenConfig(region=region)
        if region is not None:
            cfg.region = region
        if cfg.region is None:
            self.error.emit("请先框选屏幕区域（默认 Ctrl+Alt+S）")
            return
        if self._pipeline is None:
            grabber = self.grab_sync if self.ui_grab else None
            self._pipeline = ScreenPipeline(cfg, self._events, grabber=grabber)
            self._pipeline.exclude_rects = list(self._exclude_rects)
            self._cfg = cfg

        def work() -> None:
            try:
                self._pipeline.translate_once(cfg.region)
            except Exception as exc:  # noqa: BLE001
                self.error.emit(f"屏幕翻译失败：{exc}")

        threading.Thread(target=work, name="screen-once", daemon=True).start()

    def shutdown(self) -> None:
        if self._pipeline is not None:
            try:
                self._pipeline.stop()
            except Exception:  # noqa: BLE001
                pass
        self._pipeline = None
