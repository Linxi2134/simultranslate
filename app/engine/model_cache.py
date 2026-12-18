"""模型单例缓存：同传与屏幕翻译共享 ASR/MT/OCR/TTS，避免重复加载与内存翻倍。

- ``get_translator(mode)``：按模式返回 HybridTranslator（fast/quality 各一个）。
- ``get_asr()`` / ``get_ocr()`` / ``get_tts()``：进程内单例；``get_ocr`` 按 Windows OCR
  语言偏好（``windows_lang``）区分引擎，语言变化时替换旧引擎。
- ``preload(mode)``：后台线程预热翻译+识别模型，首次点「开始」无需等待。
"""
from __future__ import annotations

import logging
import threading

log = logging.getLogger(__name__)

_lock = threading.RLock()
_state_lock = threading.RLock()
_translators: dict[str, object] = {}
_asr = None
_ocr = None
_ocr_lang = "auto"  # 当前 _ocr 对应的 windows_lang 偏好（规范化后）
_tts = None
_preload_thread: threading.Thread | None = None

#: 各本地模型的准备状态：missing / available / loading / ready / online / error
_states: dict[str, dict] = {}
_online_keys: set[str] = set()


def set_online(key: str, online: bool, detail: str = "") -> None:
    """标记某个模型走在线引擎（不依赖本地文件）；关闭时恢复按文件判断。"""
    with _state_lock:
        if online:
            _online_keys.add(key)
            _states[key] = {"state": "online", "detail": detail or "在线引擎"}
        else:
            _online_keys.discard(key)
            if _states.get(key, {}).get("state") == "online":
                _states[key] = {"state": "available", "detail": "已下载，未加载"}


def _set_state(key: str, state: str, detail: str = "") -> None:
    with _state_lock:
        _states[key] = {"state": state, "detail": detail}


def states() -> dict[str, dict]:
    """返回模型状态快照（不读磁盘）。"""
    with _state_lock:
        return {k: dict(v) for k, v in _states.items()}


def refresh_states() -> dict[str, dict]:
    """按模型文件是否存在刷新状态；加载中/已加载/在线状态保持不变。"""
    try:
        from app.config import model_status

        present = model_status()
    except Exception as exc:  # noqa: BLE001
        log.warning("读取模型状态失败：%s", exc)
        present = {}
    with _state_lock:
        for key, ok in present.items():
            cur = _states.get(key, {})
            online = key in _online_keys
            if online:
                _states[key] = {"state": "online", "detail": cur.get("detail") or "在线引擎"}
                continue
            if not ok:
                _states[key] = {"state": "missing", "detail": "未找到模型文件"}
            elif cur.get("state") in ("loading", "ready", "error"):
                continue
            else:
                _states[key] = {"state": "available", "detail": "已下载，未加载"}
        return {k: dict(v) for k, v in _states.items()}


def status_summary() -> tuple[int, int, bool]:
    """(已就绪/可用数量, 总数, 是否有缺失或错误)。"""
    st = states()
    keys = ("asr", "mt", "mt_fast", "ocr", "tts")
    ok = sum(1 for k in keys if st.get(k, {}).get("state") in ("ready", "available", "online"))
    bad = any(
        st.get(k, {}).get("state") in ("missing", "error") for k in keys
    )
    return ok, len(keys), bad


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


def _norm_ocr_lang(windows_lang: str | None) -> str:
    """规范化 OCR 语言偏好：None / 空白 → ``auto``，其余去首尾空白。"""
    return (str(windows_lang) if windows_lang is not None else "").strip() or "auto"


def get_ocr(min_score: float = 0.5, num_threads: int = 4, windows_lang: str = "auto"):
    """返回进程内共享的 OCR 引擎；``windows_lang`` 是缓存键的一部分。

    只保留一个 OCR 引擎（onnx 模型常驻内存）：语言偏好不同（大小写不敏感）时关闭旧引擎、
    按新语言重建；相同语言重复调用返回同一个对象。默认 ``auto`` 与旧行为一致。
    """
    global _ocr, _ocr_lang
    from app.engine.ocr import OcrEngine

    lang = _norm_ocr_lang(windows_lang)
    with _lock:
        if _ocr is not None and _ocr_lang.lower() != lang.lower():
            old = _ocr
            _ocr = None
            _ocr_lang = "auto"
            try:
                old.close()
            except Exception:  # noqa: BLE001 - 旧引擎清理失败不应阻断新建
                pass
        if _ocr is None:
            _ocr = OcrEngine(min_score=min_score, num_threads=num_threads, windows_lang=lang)
            _ocr_lang = lang
        return _ocr


def get_tts():
    global _tts
    from app.engine.tts import Speaker

    with _lock:
        if _tts is None:
            _tts = Speaker()
        return _tts


def preload(mode: str = "fast") -> threading.Thread:
    """后台加载翻译 + 识别模型（幂等），并更新模型准备状态。"""
    global _preload_thread
    with _lock:
        if _preload_thread is not None and _preload_thread.is_alive():
            return _preload_thread

        refresh_states()

        def work() -> None:
            if mode in ("bili", "bili-2b", "bili-9b", "bili-35b"):
                set_online("mt", True, "B站 Index-Translate")
            else:
                set_online("mt", False)
                _set_state("mt", "loading", "正在加载翻译模型…")
                try:
                    tr = get_translator(mode)
                    tr.load()
                    tr.warmup()
                    _set_state(
                        "mt",
                        "ready",
                        str(getattr(tr, "engine_name", "") or "翻译模型已加载"),
                    )
                    log.info("模型预热完成：%s", getattr(tr, "engine_name", "?"))
                except Exception as exc:  # noqa: BLE001
                    _set_state("mt", "error", str(exc))
                    log.warning("翻译模型预热失败：%s", exc)
            _set_state("asr", "loading", "正在加载识别模型…")
            try:
                asr = get_asr()
                asr.load()
                _set_state("asr", "ready", "识别模型已加载")
                log.info("ASR 预热完成")
            except Exception as exc:  # noqa: BLE001
                _set_state("asr", "error", str(exc))
                log.warning("ASR 预热失败：%s", exc)

        _preload_thread = threading.Thread(target=work, name="model-preload", daemon=True)
        _preload_thread.start()
        return _preload_thread


def shutdown() -> None:
    global _asr, _ocr, _ocr_lang, _tts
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
        _ocr_lang = "auto"
    with _state_lock:
        _states.clear()
        _online_keys.clear()
