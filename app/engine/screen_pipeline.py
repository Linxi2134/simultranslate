"""屏幕小范围翻译流水线：截图 → OCR → 逐行翻译 → 输出列表。

两种截图来源（``ScreenConfig.window_hwnd``）：

* ``0``：按 ``ScreenConfig.region`` 用 mss 截屏（原有行为）；
* 非 ``0``：持续捕捉该顶层窗口（``app.engine.window_capture``，PrintWindow 窗口自渲染），
  每轮重取窗口客户区，窗口移动/缩放会通过 ``events.region`` 通知 UI，最小化/关闭只发
  ``status`` 不报错。
"""
from __future__ import annotations

import hashlib
import queue
import re
import threading
import time
from typing import Protocol

import numpy as np

from app.models import OcrLine, ScreenConfig, ScreenRegion, TranslatedLine

_WINDOW_GLYPHS = re.compile(r"[口□×✕✖✗▢▣◻◼]+$")


def clean_ocr_lines(
    lines: list[OcrLine], region_w: int = 0, region_h: int = 0
) -> list[OcrLine]:
    """去掉窗口控件符号、空白行、纯符号行；并过滤区域顶部的标题栏噪声。"""
    out: list[OcrLine] = []
    for ln in lines:
        text = _WINDOW_GLYPHS.sub("", ln.text).strip(" |·•")
        if len(text) < 2:
            continue
        if not any(ch.isalnum() or "\u3400" <= ch <= "\u9fff" for ch in text):
            continue
        out.append(OcrLine(text=text, box=ln.box, score=ln.score) if text != ln.text else ln)
    # 选区顶部、高度明显偏小且很短的首行，通常是窗口标题栏（如 "英文文章(演示)"）
    if len(out) >= 2 and region_w > 0 and region_h > 0:
        heights = sorted(ln.box[3] - ln.box[1] for ln in out[1:])
        med = heights[len(heights) // 2] if heights else 0
        first = out[0]
        h = first.box[3] - first.box[1]
        title_like = (
            first.box[1] <= region_h * 0.1
            and len(first.text) <= 25
            and med > 0
            and h <= med * 0.8
        )
        if title_like:
            out = out[1:]
    return out


class ScreenEvents(Protocol):
    def lines(self, items: list[TranslatedLine]) -> None: ...
    def status(self, message: str) -> None: ...
    def error(self, message: str) -> None: ...
    def region(self, region: ScreenRegion) -> None: ...


def _has_translatable(text: str) -> bool:
    for ch in text:
        if ch.isalpha():
            return True
        if "\u4e00" <= ch <= "\u9fff":
            return True
    return False


def group_paragraphs(
    lines: list[OcrLine], max_gap_ratio: float = 0.8, min_overlap: float = 0.2
) -> list[list[OcrLine]]:
    """把垂直相邻、水平重叠的文本行合并成段落（输入需已按 y 排序）。"""
    groups: list[list[OcrLine]] = []
    for ln in lines:
        if not ln.text.strip():
            continue
        if groups:
            last = groups[-1][-1]
            h = max(1, last.box[3] - last.box[1])
            gap = ln.box[1] - last.box[3]
            overlap = min(last.box[2], ln.box[2]) - max(last.box[0], ln.box[0])
            width = max(1, min(last.box[2] - last.box[0], ln.box[2] - ln.box[0]))
            if gap <= h * max_gap_ratio and overlap >= width * min_overlap:
                groups[-1].append(ln)
                continue
        groups.append([ln])
    return groups


class ScreenPipeline:
    def __init__(
        self,
        cfg: ScreenConfig,
        events: ScreenEvents,
        translator=None,
        ocr=None,
        grabber=None,
    ) -> None:
        self.cfg = cfg
        self.events = events
        self._translator = translator
        self._ocr = ocr
        self._grabber = grabber
        self._stop = threading.Event()
        self._wake = threading.Event()   # 唤醒周期循环立即刷新（request_refresh）
        self._force_next = False         # 下一次 _pass 忽略"画面未变化"缓存
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()          # 保护翻译缓存
        self._pass_lock = threading.Lock()     # 串行化 _pass：周期循环与单次翻译互不穿插
        self._cache: dict[tuple[str, str, str], str] = {}
        self._last_hash = ""
        self._last_lines: list[TranslatedLine] = []
        # 窗口模式：上一次通知给 UI 的客户区矩形 / 窗口句柄（变化才发 events.region）
        self._last_window_region: ScreenRegion | None = None
        self._last_window_hwnd = 0
        # 需要在 OCR 前涂黑的窗口矩形（物理屏幕坐标，含面板/字幕窗），避免翻译自己
        self.exclude_rects: list[tuple[int, int, int, int]] = []
        self.last_ocr_ms = 0.0
        self.last_mt_ms = 0.0
        self.last_image = None  # 最近一次截图（RGB），供覆盖层采样背景色

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._setup()
        self._stop.clear()
        self._wake.clear()
        self._thread = threading.Thread(target=self._run, name="screen-pipe", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()  # 立刻从等待中醒来
        t = self._thread
        if t is not None:
            t.join(timeout=3.0)
            # 还没退干净（单轮识别/翻译超时）就保留引用：start() 看到它还活着
            # 就不会另起一个循环线程，避免出现两个循环
            if not t.is_alive():
                self._thread = None

    @property
    def running(self) -> bool:
        """周期循环在跑且未被要求停止（循环线程自行退出后为 False）。"""
        return self.loop_alive and not self._stop.is_set()

    @property
    def loop_alive(self) -> bool:
        """周期循环线程是否还在跑（``stop()`` 之后线程收尾期间为 False）。"""
        t = self._thread
        return t is not None and t.is_alive()

    def request_refresh(self) -> None:
        """请求周期循环立即重新截图识别（忽略"画面未变化"缓存）。

        循环正在运行时由控制器调用，替代"再开一个线程跑一次"的并发做法。
        请求在下一轮 ``_pass`` 生效，即使它到达时上一轮还没跑完也不会丢。
        """
        self._force_next = True
        self._wake.set()

    def _setup(self) -> None:
        from app.engine import model_cache

        if self._translator is None:
            self._translator = model_cache.get_translator(self.cfg.mt_mode)
        if self._ocr is None:
            # ASR+MT+OCR 并发时 onnxruntime 不要吃满全部线程（实测 4 线程更快）
            lang = getattr(self.cfg, "ocr_lang", "auto") or "auto"
            try:
                self._ocr = model_cache.get_ocr(
                    min_score=self.cfg.min_score, num_threads=4, windows_lang=lang
                )
            except TypeError:
                # 旧版 model_cache.get_ocr 没有 windows_lang 参数：退回两参数调用
                self._ocr = model_cache.get_ocr(
                    min_score=self.cfg.min_score, num_threads=4
                )
        self.events.status("正在加载屏幕翻译模型…")
        if not getattr(self._translator, "is_ready", False):
            try:
                self._translator.load()
            except Exception as exc:  # noqa: BLE001
                self.events.error(f"翻译模型加载失败：{exc}")
                raise
        eng = getattr(self._translator, "engine_name", "")
        self.events.status(f"屏幕翻译已就绪（{eng or 'mt'}）")

    # ------------------------------------------------------------------ 主循环
    def _run(self) -> None:
        from app.engine.screen import close_thread_grabber

        try:
            while not self._stop.is_set():
                region = self.cfg.region  # 每轮重读：update_region / update_config 下一轮生效
                # 窗口模式不依赖 region：区域由目标窗口的客户区决定（每轮在 _pass_locked 里取）
                if not self._window_hwnd() and (region is None or not region.is_valid):
                    self.events.error("未选择屏幕区域")
                    return
                t0 = time.perf_counter()
                try:
                    self._pass(region)
                except Exception as exc:  # noqa: BLE001
                    self.events.error(f"屏幕翻译失败：{exc}")
                elapsed = time.perf_counter() - t0
                self._wake.wait(max(0.05, self.cfg.interval_s - elapsed))
                self._wake.clear()  # 清掉本次唤醒；紧接的 _stop 检查保证 stop() 不会被漏掉
        finally:
            # mss 实例是线程私有的，线程结束时必须释放，否则 GDI 句柄泄漏
            close_thread_grabber()

    def translate_once(self, region: ScreenRegion | None = None) -> list[TranslatedLine]:
        """同步执行一次截图+识别+翻译（供热键"立即翻译"使用）。"""
        if self._translator is None or self._ocr is None:
            self._setup()
        region = region or self.cfg.region
        if not self._window_hwnd() and (region is None or not region.is_valid):
            self.events.error("未选择屏幕区域")
            return []
        out = self._pass(region, force=True)  # 强制重新识别
        if not out:
            # 单次翻译必须给 UI 一个空结果（周期模式会保留上一帧，避免闪烁）
            self.events.lines([])
        return out

    def _pass(
        self, region: ScreenRegion | None, force: bool = False
    ) -> list[TranslatedLine]:
        """截图+识别+翻译一遍；``force`` 忽略"画面未变化"缓存。周期循环与单次翻译共用。"""
        with self._pass_lock:
            if self._force_next:  # request_refresh() 的请求
                force = True
                self._force_next = False
            return self._pass_locked(region, force)

    def _window_hwnd(self) -> int:
        """当前配置的窗口句柄；0 = 按 ``cfg.region`` 框选区域截图。"""
        try:
            return int(getattr(self.cfg, "window_hwnd", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def _note_window_region(self, hwnd: int, region: ScreenRegion) -> None:
        """窗口模式：客户区变化（含首次）时通过 ``events.region`` 通知 UI 跟随。"""
        last = self._last_window_region
        key = (
            region.left,
            region.top,
            region.width,
            region.height,
            region.dpr,
            region.screen_name,
        )
        if last is not None and self._last_window_hwnd == hwnd and (
            last.left,
            last.top,
            last.width,
            last.height,
            last.dpr,
            last.screen_name,
        ) == key:
            return
        self._last_window_region = region
        self._last_window_hwnd = hwnd
        notify = getattr(self.events, "region", None)  # 旧的事件对象可能没有 region
        if callable(notify):
            try:
                notify(region)
            except Exception:  # noqa: BLE001 - UI 通知失败不应打断识别循环
                pass

    @staticmethod
    def _captured_from_screen(window_capture) -> bool:
        """最近一次 capture_window 是否走了屏幕 BitBlt 回退（这种图会拍到浮窗）。"""
        getter = getattr(window_capture, "_last_capture_source", None)
        if not callable(getter):
            return False
        try:
            return str(getter() or "") == "screen"
        except Exception:  # noqa: BLE001
            return False

    def _pass_locked(
        self, region: ScreenRegion | None, force: bool
    ) -> list[TranslatedLine]:
        from app.engine.screen import grab

        hwnd = self._window_hwnd()
        from_screen = False
        if hwnd:
            # 窗口模式：每轮重新取客户区（窗口可能移动/缩放），再抓窗口自身。
            # 不走 UI grabber：PrintWindow 自己渲染窗口，浮窗压在目标窗口上也不会把
            # 截图拍成空白/拍进浮窗。
            from app.engine import window_capture

            wregion = window_capture.window_rect(hwnd)
            if wregion is None or not wregion.is_valid:
                self.events.status("目标窗口已最小化或已关闭")
                return []
            self._note_window_region(hwnd, wregion)
            img = window_capture.capture_window(hwnd)
            if img is None or getattr(img, "size", 0) == 0:
                self.events.status(
                    "无法捕捉该窗口（可能被最小化或使用了独占渲染），请改用框选区域"
                )
                return []
            region = wregion
            from_screen = self._captured_from_screen(window_capture)
        else:
            img = self._grabber(region) if self._grabber is not None else grab(region)
            self._last_window_region = None
            self._last_window_hwnd = 0
        self.last_image = img.copy()
        # 窗口模式下 PrintWindow 的位图不含浮窗（浮窗是另一个顶层窗口），不能按 exclude_rects
        # 涂黑——否则浮窗压住的那块原文会被涂没。只有屏幕 BitBlt 回退的图才会拍到浮窗，
        # 这时才需要涂黑，避免 OCR 翻译自己的译文。
        if not hwnd or from_screen:
            self._mask_exclusions(img, region)
        dig = hashlib.blake2b(img.tobytes(), digest_size=8).digest()
        if not force and dig == self._last_hash and self._last_lines:
            return self._last_lines
        self._last_hash = dig

        t0 = time.perf_counter()
        ocr_lines: list[OcrLine] = clean_ocr_lines(
            self._ocr.recognize(img), region.width, region.height
        )
        self.last_ocr_ms = (time.perf_counter() - t0) * 1000
        if not ocr_lines:
            if self._last_lines:
                self._last_lines = []
                self.events.lines([])
            return []

        # 把同一段落的相邻行合并后再翻译：上下文更完整、MT 调用次数更少
        groups = group_paragraphs(ocr_lines)

        t1 = time.perf_counter()
        texts: list[str] = [self._join_group(g) for g in groups]
        dst_map: dict[int, str] = {}
        todo: list[int] = []
        for idx, text in enumerate(texts):
            if not text:
                continue
            cached = self._cache_lookup(text)
            if cached is not None:
                dst_map[idx] = cached
            elif _has_translatable(text):
                todo.append(idx)
            else:
                dst_map[idx] = text
        if todo:
            batch = [texts[i] for i in todo]
            try:
                results = self._translator.translate_many(
                    batch, self.cfg.src_lang, self.cfg.tgt_lang
                )
            except Exception as exc:  # noqa: BLE001
                self.events.error(f"翻译失败：{exc}")
                results = [""] * len(batch)
            for idx, dst in zip(todo, results):
                dst = (dst or "").strip()
                dst_map[idx] = dst
                if dst:
                    self._cache_store(texts[idx], dst)

        out: list[TranslatedLine] = []
        for idx, group in enumerate(groups):
            text = texts[idx]
            if not text:
                continue
            x1 = min(ln.box[0] for ln in group)
            y1 = min(ln.box[1] for ln in group)
            x2 = max(ln.box[2] for ln in group)
            y2 = max(ln.box[3] for ln in group)
            out.append(
                TranslatedLine(
                    src=text,
                    dst=dst_map.get(idx, ""),
                    box=(x1, y1, x2, y2),
                    y=y1,
                    height=y2 - y1,
                )
            )
        self.last_mt_ms = (time.perf_counter() - t1) * 1000
        self._last_lines = out
        self.events.lines(out)
        return out

    def _mask_exclusions(self, img: np.ndarray, region: ScreenRegion) -> None:
        """把面板/字幕窗所在的矩形涂黑，OCR 就不会读到自己的译文。"""
        if not self.exclude_rects:
            return
        h, w = img.shape[:2]
        for (left, top, rw, rh) in list(self.exclude_rects):
            x1 = max(0, int(left) - region.left)
            y1 = max(0, int(top) - region.top)
            x2 = min(w, int(left + rw) - region.left)
            y2 = min(h, int(top + rh) - region.top)
            if x2 > x1 and y2 > y1:
                img[y1:y2, x1:x2] = 0

    @staticmethod
    def _join_group(group: list[OcrLine]) -> str:
        """同段落文本拼接：中文直接相连，拉丁文用空格连接。"""
        parts = [ln.text.strip() for ln in group if ln.text.strip()]
        if not parts:
            return ""
        joined = "".join(parts)
        cjk = sum(1 for ch in joined if "\u3400" <= ch <= "\u9fff")
        sep = "" if cjk > len(joined) * 0.3 else " "
        return sep.join(parts)

    def _cache_lookup(self, text: str) -> str | None:
        src = self.cfg.src_lang
        if src == "auto":
            from app.engine.lang import detect_lang_ext

            src = detect_lang_ext(text)
        with self._lock:
            return self._cache.get((src, self.cfg.tgt_lang, text))

    def _cache_store(self, text: str, dst: str) -> None:
        src = self.cfg.src_lang
        if src == "auto":
            from app.engine.lang import detect_lang_ext

            src = detect_lang_ext(text)
        with self._lock:
            if len(self._cache) > 2000:
                self._cache.clear()
            self._cache[(src, self.cfg.tgt_lang, text)] = dst

    def _translate(self, text: str) -> str:
        if not _has_translatable(text):
            return text
        cached = self._cache_lookup(text)
        if cached is not None:
            return cached
        try:
            dst = self._translator.translate(text, self.cfg.src_lang, self.cfg.tgt_lang)
        except Exception as exc:  # noqa: BLE001
            self.events.error(f"翻译失败：{exc}")
            return ""
        dst = (dst or "").strip()
        if dst:
            self._cache_store(text, dst)
        return dst
