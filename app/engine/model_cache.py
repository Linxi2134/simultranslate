"""模型单例缓存：同传与屏幕翻译共享 ASR/MT/OCR/TTS，避免重复加载与内存翻倍。

- ``get_translator(mode)``：按模式返回 HybridTranslator（fast/quality 各一个）。
- ``get_asr()`` / ``get_ocr()`` / ``get_tts()``：进程内单例。
- ``preload(mode)``：后台线程预热翻译+识别模型，首次点「开始」无需等待。
"""
from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)

_lock = threading.RLock()
_translators: dict[str, object] = {}
_asr = None
_ocr = None
_tts = None
_preload_thread: threading.Thread | None = None


def get_translator(mode: str = "fast"):
    from app.engine.mt_hybrid import HybridTranslator

    mode = mode if mode in ("fast", "quality", "bili", "bili-2b", "bili-9b", "bili-35b") else "fast"
    with _lock:
        tr = _translators.get(mode)
        if tr is None:
            tr = HybridTranslator(mode=mode, threads=6)
            _translators[mode] = tr
        return tr


def get_asr(num_threads: int = 2):
    global _asr
    from app.engine.asr import StreamingASR

    with _lock:
        if _asr is None:
            _asr = StreamingASR(num_threads=num_threads)
        return _asr


def get_ocr(min_score: float = 0.5, num_threads: int = 4):
    global _ocr
    from app.engine.ocr import OcrEngine

    with _lock:
        if _ocr is None:
            _ocr = OcrEngine(min_score=min_score, num_threads=num_threads)
        return _ocr


def get_tts():
    global _tts
    from app.engine.tts import Speaker

    with _lock:
        if _tts is None:
            _tts = Speaker()
        return _tts


def preload(mode: str = "fast") -> threading.Thread:
    """后台加载翻译 + 识别模型（幂等）。"""
    global _preload_thread
    with _lock:
        if _preload_thread is not None and _preload_thread.is_alive():
            return _preload_thread

        def work() -> None:
            try:
                tr = get_translator(mode)
                tr.load()
                tr.warmup()
                log.info("模型预热完成：%s", getattr(tr, "engine_name", "?"))
            except Exception as exc:  # noqa: BLE001
                log.warning("翻译模型预热失败：%s", exc)
            try:
                asr = get_asr()
                asr.load()
                log.info("ASR 预热完成")
            except Exception as exc:  # noqa: BLE001
                log.warning("ASR 预热失败：%s", exc)

        _preload_thread = threading.Thread(target=work, name="model-preload", daemon=True)
        _preload_thread.start()
        return _preload_thread


def shutdown() -> None:
    global _asr, _ocr, _tts
    with _lock:
        for tr in _translators.values():
            try:
                tr.close()
            except Exception:  # noqa: BLE001
                pass
        _translators.clear()
        for obj in (_asr, _ocr, _tts):
            try:
                if obj is not None and hasattr(obj, "close"):
                    obj.close()
            except Exception:  # noqa: BLE001
                pass
        _asr = _ocr = _tts = None
