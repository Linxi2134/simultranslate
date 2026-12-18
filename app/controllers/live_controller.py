"""同传控制器：把 LivePipeline 包装成 Qt 信号。"""
from __future__ import annotations

import threading
import time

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

    def level(self, value: float) -> None:
        self.ctrl.level.emit(float(value))


class LiveController(QObject):
    partial = Signal(int, str)
    committed = Signal(int, str)
    translated = Signal(int, str, str, float)
    refined = Signal(int, list, str, str, float)
    status = Signal(str)
    error = Signal(str)
    runningChanged = Signal(bool)
    statsUpdated = Signal(dict)
    level = Signal(float)  # 输入电平 0..1（RMS dBFS：-60dB → 0，0dBFS → 1）

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._pipeline = None
        self._thread: threading.Thread | None = None
        self._events = _Events(self)
        # 保护 _pipeline 的"检查并替换"；信号也在锁内发，保证 runningChanged 的先后
        # 顺序与 start()/stop() 的先后一致（可重入：槽函数里再调 start/stop 不会死锁）
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 状态
    @property
    def is_running(self) -> bool:
        return self._pipeline is not None and self._pipeline.running

    def stats(self) -> dict:
        return self._pipeline.stats() if self._pipeline is not None else {}

    # ------------------------------------------------------------------ 控制
    def start(self, cfg: LiveConfig) -> None:
        from app.engine.live_pipeline import LivePipeline

        with self._lock:
            old = self._pipeline
            if old is not None:
                boot = self._thread
                if old.running or (boot is not None and boot.is_alive()):
                    return
                # 旧管线的线程都已结束（watcher 还没来得及清理）：直接换新的
                # （_stop_orphan 会阻塞 3s join 已结束的线程，放在锁外）
                orphan = old
            else:
                orphan = None
            pipeline = LivePipeline(cfg, self._events)
            self._pipeline = pipeline
            # 启动线程也必须在锁里登记：否则并发的 start() 看不到"正在启动"，
            # 会另起一条管线
            boot = threading.Thread(
                target=self._bootstrap, args=(pipeline,), name="live-boot", daemon=True
            )
            self._thread = boot
        if orphan is not None:
            self._stop_orphan(orphan)
        self.status.emit("正在加载同传模型…")
        boot.start()
        threading.Thread(
            target=self._watch, args=(pipeline, boot), name="live-watch", daemon=True
        ).start()

    def _bootstrap(self, pipeline) -> None:
        """后台加载模型并启动管线；启动期间被 stop()/新 start() 取代时保持静默。"""
        with self._lock:
            if self._pipeline is not pipeline:
                return  # 还没开始加载就被取代：不必白加载一遍模型
        try:
            pipeline.start()
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if self._pipeline is pipeline:
                    self._pipeline = None
                    self.error.emit(f"同传启动失败：{exc}")
                    self.runningChanged.emit(False)
                    return
            self._stop_orphan(pipeline)  # 已被取代：只负责把孤儿管线停掉
            return
        with self._lock:
            if self._pipeline is pipeline:
                self.runningChanged.emit(True)
                return
        # start() 期间用户已停止/重启：stop() 当时还停不到这些线程，这里补停
        self._stop_orphan(pipeline)

    @staticmethod
    def _stop_orphan(pipeline) -> None:
        try:
            pipeline.stop()
        except Exception:  # noqa: BLE001 - 后台线程不应因清理失败而崩溃
            pass

    def _watch(self, pipeline, boot: threading.Thread) -> None:
        """等该管线的线程全部结束后把 UI 归位（音频播完 / 采集失败时回到"已停止"）。"""
        boot.join()
        while pipeline.running:
            time.sleep(0.2)
        with self._lock:
            if self._pipeline is not pipeline:
                return  # 已被 stop()/shutdown() 取代：保持静默
            self._pipeline = None
            self.runningChanged.emit(False)
            self.status.emit("同传已停止")

    def update_config(self, cfg: LiveConfig) -> None:
        """运行中原地替换管线的 cfg（不重建管线、不换翻译器）；无管线时什么都不做。

        ``src_lang`` / ``tgt_lang`` / ``refine`` 从下一段开始生效（``_mt_loop`` 逐条
        读取 ``self.cfg``，``_finish_utterance`` 读 ``refine``）。``mt_mode`` /
        ``tts`` / ``speech_engine`` / ``s2st_model`` 对应的翻译器/朗读器/在线客户端
        是 ``_setup`` 里按启动时的 cfg 创建的，本次运行内不生效，下次 ``start()`` 才生效。
        ``pause_on_silence`` 从下一块音频起生效，``punctuation`` 从下一句提交起生效
        （流水线在喂音频 / 提交整句时逐次读取 ``self.cfg``）。
        管线还在启动中时同样直接赋值（赋值给当前存在的管线对象）。
        """
        pipe = self._pipeline
        if pipe is not None:
            pipe.cfg = cfg

    def stop(self) -> None:
        with self._lock:
            pipe = self._pipeline
            boot = self._thread
            self._pipeline = None  # 先清空：watcher/_bootstrap 发现被取代就不发信号
            self._thread = None
            self.runningChanged.emit(False)
            self.status.emit("同传已停止")
        if pipe is not None:
            threading.Thread(target=pipe.stop, name="live-stop", daemon=True).start()
        # 信号是在锁内发的，槽函数可能就在启动线程里调 stop()：不能 join 自己
        if boot is not None and boot is not threading.current_thread():
            boot.join(timeout=0.5)

    def shutdown(self) -> None:
        with self._lock:
            pipe = self._pipeline
            self._pipeline = None
        if pipe is not None:
            try:
                pipe.stop()
            except Exception:  # noqa: BLE001
                pass
