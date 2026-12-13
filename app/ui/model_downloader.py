"""模型下载的 Qt 封装：线程里跑 urllib，进度用信号回主线程。"""
from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal

from app.engine import model_download as md


class ModelDownloader(QObject):
    """顺序下载多个模型，逐个发进度与完成信号。"""

    progress = Signal(str, int, int, str)   # key, done, total, note
    started = Signal(str)                   # key
    finished = Signal(str, bool, str)       # key, ok, message
    allFinished = Signal()

    def __init__(self, models_dir=None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._dir = models_dir or md.default_models_dir()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._running: set[str] = set()
        self._workers = md.DEFAULT_WORKERS

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def is_running(self, key: str) -> bool:
        return key in self._running

    def start(self, keys: list[str], workers: int | None = None) -> bool:
        if self.running:
            return False
        todo = [k for k in keys if k in md.SPEC_BY_KEY and not md.SPEC_BY_KEY[k].bundled]
        if not todo:
            return False
        self._cancel.clear()
        self._running = set(todo)
        self._workers = int(workers or md.DEFAULT_WORKERS)
        self._thread = threading.Thread(
            target=self._work, args=(todo,), name="model-download", daemon=True
        )
        self._thread.start()
        return True

    def cancel(self) -> None:
        self._cancel.set()

    # ------------------------------------------------------------------
    def _work(self, keys: list[str]) -> None:
        for key in keys:
            if self._cancel.is_set():
                self._running.discard(key)
                self.finished.emit(key, False, "已取消")
                continue
            self.started.emit(key)
            try:
                md.download_model(
                    key,
                    self._dir,
                    on_progress=lambda k, d, t, n: self.progress.emit(k, d, t, n),
                    cancelled=self._cancel.is_set,
                    workers=self._workers,
                )
                self.finished.emit(key, True, "已就绪")
            except md._Cancelled:  # noqa: SLF001 - 取消不是失败，str(exc) 是空串
                self.finished.emit(key, False, "已取消")
            except Exception as exc:  # noqa: BLE001 - 下载失败要把原因显示出来
                self.finished.emit(key, False, str(exc))
            finally:
                self._running.discard(key)
        self.allFinished.emit()


__all__ = ["ModelDownloader"]
