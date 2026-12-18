"""屏幕翻译控制器：把 ScreenPipeline 包装成 Qt 信号。"""
from __future__ import annotations

import threading
import time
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

    def region(self, region: ScreenRegion) -> None:
        """窗口模式：目标窗口客户区变化（移动/缩放/首次捕捉）→ 转发给 UI。"""
        self.ctrl.regionChanged.emit(region)


class ScreenController(QObject):
    lines = Signal(list)
    status = Signal(str)
    error = Signal(str)
    runningChanged = Signal(bool)
    grabRequested = Signal(object)
    # 窗口模式（ScreenConfig.window_hwnd != 0）：目标窗口的客户区矩形（ScreenRegion）。
    # 首次捕捉与窗口移动/缩放时发出；最小化/关闭不发（只发 status）。
    regionChanged = Signal(object)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._pipeline = None
        self._events = _Events(self)
        self._thread: threading.Thread | None = None  # 启动线程（screen-boot）
        self._boot_pipe = None  # _thread 正在启动的管线
        self._gen = 0  # start() 的代次：watcher 用它识别"自己启动的那一轮已过期"
        # 保护 _pipeline / _gen 的"检查并替换"；信号也在锁内发，保证 runningChanged 的
        # 先后顺序与 start()/stop() 的先后一致（可重入：槽函数里再调 start/stop 不会死锁）
        self._lock = threading.RLock()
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

    def _loop_live(self, pipe) -> bool:
        """该管线是否已有周期循环线程，或启动线程还在为它加载模型。"""
        if pipe.loop_alive:
            return True
        boot = self._thread
        return boot is not None and boot.is_alive() and self._boot_pipe is pipe

    def start(self, cfg: ScreenConfig) -> None:
        # 窗口模式（window_hwnd != 0）不需要框选区域：区域每轮按窗口客户区取
        if not getattr(cfg, "window_hwnd", 0) and (
            cfg.region is None or not cfg.region.is_valid
        ):
            self.error.emit("请先框选屏幕区域（默认 Ctrl+Alt+S）")
            return
        from app.engine.screen_pipeline import ScreenPipeline

        with self._lock:
            pipe = self._pipeline
            if pipe is not None and self._loop_live(pipe):
                pipe.cfg = cfg  # 循环在跑：只换配置
                self._cfg = cfg
                return
            if pipe is None:
                grabber = self.grab_sync if self.ui_grab else None
                pipe = ScreenPipeline(cfg, self._events, grabber=grabber)
            else:
                # 管线还在但循环线程已退出（单次翻译之后 / 区域失效）：重启循环
                pipe.cfg = cfg
            pipe.exclude_rects = list(self._exclude_rects)
            self._pipeline = pipe
            self._cfg = cfg
            self._gen += 1
            gen = self._gen
            self._boot_pipe = pipe
            boot = threading.Thread(
                target=self._bootstrap, args=(pipe,), name="screen-boot", daemon=True
            )
            self._thread = boot
        self.status.emit("正在加载屏幕翻译模型…")
        boot.start()
        threading.Thread(
            target=self._watch, args=(pipe, boot, gen), name="screen-watch", daemon=True
        ).start()

    def _bootstrap(self, pipeline) -> None:
        """后台加载模型并启动周期循环；启动期间被 stop()/新 start() 取代时保持静默。"""
        with self._lock:
            if self._pipeline is not pipeline:
                return  # 还没开始加载就被取代：不必白加载一遍模型
        try:
            pipeline.start()
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if self._pipeline is pipeline:
                    self._pipeline = None
                    self.error.emit(f"屏幕翻译启动失败：{exc}")
                    self.runningChanged.emit(False)
                    return
            self._stop_orphan(pipeline)  # 已被取代：只负责把孤儿管线停掉
            return
        with self._lock:
            if self._pipeline is pipeline:
                self.runningChanged.emit(True)
                return
        # start() 期间用户已停止/重启：stop() 当时还停不到循环线程，这里补停
        self._stop_orphan(pipeline)

    @staticmethod
    def _stop_orphan(pipeline) -> None:
        try:
            pipeline.stop()
        except Exception:  # noqa: BLE001 - 后台线程不应因清理失败而崩溃
            pass

    def _watch(self, pipeline, boot: threading.Thread, gen: int) -> None:
        """循环线程自行退出（区域失效等）时把 UI 归位；已被 stop()/新 start() 取代则静默。"""
        boot.join()
        while pipeline.loop_alive:
            time.sleep(0.1)
        with self._lock:
            if self._pipeline is not pipeline or self._gen != gen:
                return
            self.runningChanged.emit(False)

    def update_config(self, cfg: ScreenConfig) -> None:
        """原地替换管线的 cfg（不重建管线、不换翻译器）；不发信号。

        ``region`` / ``window_hwnd`` / ``interval_s`` / ``src_lang`` / ``tgt_lang`` 从下一轮
        识别开始生效（周期循环每轮重读 ``self.cfg``）。``mt_mode`` 对应的翻译器、
        ``ocr_lang`` 对应的 OCR 引擎都是 ``_setup`` 里按启动时的 cfg 解析的，要到下次
        ``start()`` 才生效。管线还在启动中时同样直接赋值（赋值给当前存在的管线对象）；
        没有管线时只记住 cfg，供下次单次翻译使用。
        """
        pipe = self._pipeline
        if pipe is not None:
            pipe.cfg = cfg
        self._cfg = cfg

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
        with self._lock:
            pipe = self._pipeline
            self._pipeline = None  # 先清空：_bootstrap / watcher 发现被取代就保持静默
            self.runningChanged.emit(False)
            self.status.emit("屏幕翻译已停止")
        if pipe is not None:
            threading.Thread(target=pipe.stop, name="screen-stop", daemon=True).start()

    def translate_once(self, region: ScreenRegion | None = None) -> None:
        from app.engine.screen_pipeline import ScreenPipeline
        from app.engine.screen import close_thread_grabber

        cfg = self._cfg or ScreenConfig(region=region)
        if region is not None:
            cfg.region = region
        # 窗口模式不需要 region（每轮按窗口客户区取图）
        if not getattr(cfg, "window_hwnd", 0) and (
            cfg.region is None or not cfg.region.is_valid
        ):
            self.error.emit("请先框选屏幕区域（默认 Ctrl+Alt+S）")
            return
        with self._lock:
            pipe = self._pipeline
            if pipe is not None and self._loop_live(pipe):
                # 周期循环正在跑：不并发再跑一遍，让循环立刻重新识别
                if region is not None:
                    pipe.cfg.region = region
                pipe.request_refresh()
                return
            if pipe is None:
                grabber = self.grab_sync if self.ui_grab else None
                pipe = ScreenPipeline(cfg, self._events, grabber=grabber)
                pipe.exclude_rects = list(self._exclude_rects)
                self._pipeline = pipe
            else:
                pipe.cfg = cfg  # 循环已退出：沿用该管线（缓存/已加载模型），下次 start() 会重启循环
            self._cfg = cfg
        once_region = cfg.region

        def work() -> None:
            try:
                pipe.translate_once(once_region)
            except Exception as exc:  # noqa: BLE001
                self.error.emit(f"屏幕翻译失败：{exc}")
            finally:
                # mss 实例是线程私有的，线程结束时必须释放，否则 GDI 句柄泄漏
                close_thread_grabber()

        threading.Thread(target=work, name="screen-once", daemon=True).start()

    def shutdown(self) -> None:
        with self._lock:
            pipe = self._pipeline
            self._pipeline = None
        if pipe is not None:
            try:
                pipe.stop()
            except Exception:  # noqa: BLE001
                pass
