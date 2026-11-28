"""同传控制器：把 LivePipeline 包装成 Qt 信号。"""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal

from app.models import LiveConfig


class _Events:
    """LivePipeline 的事件回调 → Qt 信号（跨线程安全）。"""

    def __init__(self, ctrl: "LiveController") -> None:
        self.ctrl = ctrl

    def partial(self, seg_id: int, text: str) -> None:
        self.ctrl.partial.emit(int(seg_id), text)

    def committed(self, seg_id: int, text: str) -> None:
        self.ctrl.committed.emit(int(seg_id), text)

    def translated(self, seg_id: int, src: str, dst: str, latency: float) -> None:
        self.ctrl.translated.emit(int(seg_id), src, dst, float(latency))

    def refined(self, utt_id: int, seg_ids: list, src: str, dst: str, latency: float) -> None:
        self.ctrl.refined.emit(int(utt_id), list(seg_ids), src, dst, float(latency))

    def status(self, message: str) -> None:
        self.ctrl.status.emit(str(message))

    def error(self, message: str) -> None:
        self.ctrl.error.emit(str(message))

    def stats(self, data: dict) -> None:
        self.ctrl.statsUpdated.emit(dict(data))


class LiveController(QObject):
    partial = Signal(int, str)
    committed = Signal(int, str)
    translated = Signal(int, str, str, float)
    refined = Signal(int, list, str, str, float)
    status = Signal(str)
    error = Signal(str)
    runningChanged = Signal(bool)
    statsUpdated = Signal(dict)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._pipeline = None
        self._thread: threading.Thread | None = None
        self._events = _Events(self)

    # ------------------------------------------------------------------ 状态
    @property
    def is_running(self) -> bool:
        return self._pipeline is not None and self._pipeline.running

    def stats(self) -> dict:
        return self._pipeline.stats() if self._pipeline is not None else {}

    # ------------------------------------------------------------------ 控制
    def start(self, cfg: LiveConfig) -> None:
        if self._pipeline is not None:
            return
        from app.engine.live_pipeline import LivePipeline

        self._pipeline = LivePipeline(cfg, self._events)
        self.status.emit("正在加载同传模型…")
        self._thread = threading.Thread(target=self._bootstrap, name="live-boot", daemon=True)
        self._thread.start()

    def _bootstrap(self) -> None:
        try:
            self._pipeline.start()
        except Exception as exc:  # noqa: BLE001
            self.error.emit(f"同传启动失败：{exc}")
            self._pipeline = None
            self.runningChanged.emit(False)
            return
        self.runningChanged.emit(True)

    def stop(self) -> None:
        pipe = self._pipeline
        self._pipeline = None
        if pipe is not None:
            threading.Thread(target=pipe.stop, name="live-stop", daemon=True).start()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
            self._thread = None
        self.runningChanged.emit(False)
        self.status.emit("同传已停止")

    def shutdown(self) -> None:
        if self._pipeline is not None:
            try:
                self._pipeline.stop()
            except Exception:  # noqa: BLE001
                pass
        self._pipeline = None
