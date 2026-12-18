"""更新检查/下载的 Qt 封装：网络请求在后台线程，结果用信号回主线程。"""
from __future__ import annotations

import threading
import tempfile
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from app.update import ReleaseInfo, check_for_update, install_update


class UpdateManager(QObject):
    """只负责网络与安装，对话框由主窗口决定。"""

    status = Signal(str)
    updateAvailable = Signal(object)   # ReleaseInfo
    upToDate = Signal()
    failed = Signal(str)
    progress = Signal(int)
    installing = Signal(str)           # 更新脚本路径

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._busy = False
        self._lock = threading.Lock()  # _busy 由工作线程写、主线程读，必须加锁
        self.manual = False

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    def check(self, manual: bool = False, channel: str = "stable") -> bool:
        """按指定更新通道检查（stable / beta）；已有任务在跑时返回 False。"""
        with self._lock:
            if self._busy:
                return False
            self._busy = True
            self.manual = manual
            self.channel = channel or "stable"
        self.status.emit("正在检查更新…")
        threading.Thread(
            target=self._check_worker, args=(self.channel,), name="update-check", daemon=True
        ).start()
        return True

    def install(self, info: ReleaseInfo) -> bool:
        with self._lock:
            if self._busy:
                return False
            self._busy = True
        self.status.emit("正在下载更新…")
        threading.Thread(
            target=self._install_worker, args=(info,), name="update-install", daemon=True
        ).start()
        return True

    def _reset(self) -> None:
        with self._lock:
            self._busy = False

    # ------------------------------------------------------------------
    def _check_worker(self, channel: str = "stable") -> None:
        try:
            try:
                info = check_for_update(use_cache=not self.manual, channel=channel)
            except TypeError:
                # 旧版 app.update 不认识 channel：退回默认行为
                info = check_for_update(use_cache=not self.manual)
        except Exception as exc:  # noqa: BLE001 - 网络错误统一报给 UI
            self._reset()
            self.failed.emit(f"检查更新失败：{exc}")
            return
        self._reset()
        if info is None:
            self.status.emit("已是最新版本")
            self.upToDate.emit()
        else:
            self.status.emit(f"发现新版本 v{info.version}")
            self.updateAvailable.emit(info)

    def _install_worker(self, info: ReleaseInfo) -> None:
        try:
            cache_dir = Path(tempfile.gettempdir()) / "SimulTranslate-update-cache"
            try:
                # 已校验的完整包复用：同一版本 + SHA-256 一致时不必重下 195MB（不是二进制差分）
                batch = install_update(
                    info,
                    progress=self.progress.emit,
                    relaunch=True,
                    download_cache_dir=cache_dir,
                )
            except TypeError:
                batch = install_update(
                    info,
                    progress=self.progress.emit,
                    relaunch=True,
                )
        except Exception as exc:  # noqa: BLE001
            self._reset()
            self.failed.emit(f"更新失败：{exc}")
            return
        self._reset()
        self.installing.emit(str(batch))
