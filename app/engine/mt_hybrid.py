"""翻译门面：在 Opus-MT（快）、NLLB-600M（高质量）与 B站在线之间路由。

- ``mode="fast"``：中英方向走 Opus-MT（约 70~130ms），其它语言自动回退 NLLB。
- ``mode="quality"``：全部走 NLLB-600M（约 400~600ms）。
- ``mode="bili"``：走 B站 Index-Translate 在线接口（质量更好，需联网；失败自动
  回退本地 NLLB）。
- ``auto`` 源语言按文本检测后再选择引擎。

pipeline 只依赖本类的 ``is_ready / load / warmup / translate / translate_many``。
"""
from __future__ import annotations

import logging
import re
import threading
from pathlib import Path

from app.engine.lang import detect_lang_ext, normalize
from app.engine.mt import Translator as NllbTranslator
from app.engine.mt_bili import BiliTranslator
from app.engine.mt_fast import FastTranslator, MODEL_DIRS

try:  # 术语表是纯 Python 的可选增强；模块缺失时退化为恒等变换
    from app.engine.glossary import apply_glossary
except ImportError:  # pragma: no cover - 正常安装始终带 glossary.py

    def apply_glossary(text: str, lang: str = "") -> str:  # type: ignore[no-redef]
        """术语表模块不可用时的兜底：译文原样返回。"""
        return text


log = logging.getLogger(__name__)

__all__ = ["HybridTranslator", "SUPPORTED_MODES", "BILI_MODELS"]

#: B站在线引擎的三种规模（2B 快 / 9B 均衡 / 35B-A3B 预览）
BILI_MODELS: dict[str, str] = {
    "bili": "Index-Translate-2B",       # 兼容旧配置
    "bili-2b": "Index-Translate-2B",
    "bili-9b": "Index-Translate-9B",
    "bili-35b": "Index-Translate-35B-A3B",
}

SUPPORTED_MODES = ("fast", "quality", *BILI_MODELS)

_DEGENERATE = re.compile(r"(.{2,6})\1{2,}")


def _degenerate(text: str) -> bool:
    """检测 Opus-MT 偶发的重复退化输出（如“常设常设常设单位”）。"""
    return bool(text) and bool(_DEGENERATE.search(text))


def _fix_terms(dst: str, src: str, tgt: str) -> str:
    """少量术语纠正（模型把 OCR 译成“电脑CR”之类的已知问题）。"""
    if not dst:
        return dst
    if tgt in ("zh", "yue"):
        if "OCR" in src.upper():
            dst = dst.replace("电脑CR", "OCR").replace("电脑 OCR", "OCR").replace("电脑cr", "OCR")
        if "CPU" in src.upper():
            dst = dst.replace("电脑处理器", "CPU")
    return dst


class HybridTranslator:
    def __init__(
        self,
        mode: str = "fast",
        threads: int = 6,
        fast_beam: int = 2,
        nllb_beam: int = 2,
        models_dir: Path | None = None,
        device: str | None = None,
    ) -> None:
        self.mode = mode if mode in SUPPORTED_MODES else "quality"
        self.threads = threads
        self.fast = (
            FastTranslator(models_dir=models_dir, threads=threads, beam_size=fast_beam)
            if self.mode == "fast"
            else None
        )
        self.bili = (
            BiliTranslator(model=BILI_MODELS[self.mode]) if self.mode in BILI_MODELS else None
        )
        self.nllb = NllbTranslator(
            model_dir=models_dir / "nllb-200-distilled-600M-ct2-int8"
            if models_dir
            else None,
            threads=threads,
            beam_size=nllb_beam,
            device=device,
        )
        self._lock = threading.RLock()
        self._nllb_loaded = False
        self._fast_loaded = False
        self._bili_loaded = False
        self.fallback_reason = ""

    # ------------------------------------------------------------------ 状态
    @property
    def models_present(self) -> bool:
        if self.bili is not None:
            return True
        return bool(self.fast and self.fast.models_present) or self.nllb.models_present

    @property
    def is_ready(self) -> bool:
        return self._bili_loaded or self._fast_loaded or self._nllb_loaded

    def supports_fast(self, src_lang: str, tgt_lang: str) -> bool:
        return bool(self.fast and self.fast.supports(src_lang, tgt_lang))

    # ------------------------------------------------------------------ 加载
    def load(self) -> None:
        with self._lock:
            if self._bili_loaded or self._fast_loaded or self._nllb_loaded:
                return
            if self.bili is not None:
                self.bili.load()
                self._bili_loaded = True
                log.info("在线翻译引擎已就绪（%s）", self.bili.model)
                return
            if self.mode == "fast" and self.fast is not None:
                if self.fast.models_present:
                    try:
                        self.fast.load()
                        self._fast_loaded = True
                        log.info("快速翻译引擎已加载（Opus-MT int8）")
                        return
                    except Exception as exc:  # noqa: BLE001
                        self.fallback_reason = f"Opus-MT 加载失败：{exc}"
                        log.warning(self.fallback_reason)
                else:
                    self.fallback_reason = "未找到 Opus-MT 模型（运行 fetch_models.py --fast）"
                    log.warning(self.fallback_reason)
            self.nllb.load()
            self._nllb_loaded = True

    def _ensure_nllb(self) -> NllbTranslator:
        if not self._nllb_loaded:
            self.nllb.load()
            self._nllb_loaded = True
        return self.nllb

    def warmup(self) -> None:
        self.load()
        if self.bili is not None:
            return
        try:
            if self._fast_loaded:
                self.fast.warmup()
            if self._nllb_loaded:
                self.nllb.warmup()
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        with self._lock:
            if self.fast is not None:
                self.fast.close()
            if self.bili is not None:
                self.bili.close()
            self.nllb.close()
            self._fast_loaded = self._nllb_loaded = self._bili_loaded = False

    # ------------------------------------------------------------------ 翻译
    def translate(self, text: str, src_lang: str, tgt_lang: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        src = self._resolve_src(text, src_lang)
        tgt = normalize(tgt_lang)
        # 术语表只作用在“引擎输出”上：先拿到译文，再做一次性的用户术语替换。
        return apply_glossary(self._translate_raw(text, src, tgt), tgt)

    def _translate_raw(self, text: str, src: str, tgt: str) -> str:
        """按已解析的源/目标语言实际路由到各引擎（不含空文本判断与术语表后处理）。"""
        if src == tgt:
            return text
        if self._bili_loaded and self.bili is not None:
            try:
                return _fix_terms(self.bili.translate(text, src, tgt), text, tgt)
            except Exception as exc:  # noqa: BLE001
                self.fallback_reason = f"在线翻译失败，回退 NLLB：{exc}"
                log.warning(self.fallback_reason)
                if not self.nllb.models_present:
                    raise
                return _fix_terms(self._ensure_nllb().translate(text, src, tgt), text, tgt)
        if self._fast_loaded and self.fast is not None and self.fast.supports(src, tgt):
            try:
                dst = self.fast.translate(text, src, tgt)
                if not _degenerate(dst):
                    return _fix_terms(dst, text, tgt)
                # 重复退化：用 NLLB 重译这一小段（仅偶发时付出额外延迟）
                if not self.nllb.models_present:
                    # fast 模式只装了 Opus-MT：没有 NLLB 可回退，退化输出也照常返回
                    return _fix_terms(dst, text, tgt)
                self.fallback_reason = "Opus-MT 输出退化，已用 NLLB 重译"
                return _fix_terms(self._ensure_nllb().translate(text, src, tgt), text, tgt)
            except Exception as exc:  # noqa: BLE001
                self.fallback_reason = f"Opus-MT 翻译失败，回退 NLLB：{exc}"
                log.warning(self.fallback_reason)
                if not self.nllb.models_present:
                    raise
        return _fix_terms(self._ensure_nllb().translate(text, src, tgt), text, tgt)

    def translate_many(self, texts: list[str], src_lang: str, tgt_lang: str) -> list[str]:
        texts = list(texts or [])
        if not texts:
            return []
        if self._bili_loaded and self.bili is not None:
            tgt = normalize(tgt_lang)
            try:
                out = list(self.bili.translate_many(texts, src_lang, tgt_lang))
            except Exception as exc:  # noqa: BLE001
                self.fallback_reason = f"在线翻译失败，回退 NLLB：{exc}"
                log.warning(self.fallback_reason)
                if not self.nllb.models_present:
                    raise
                out = []
            out += [""] * (len(texts) - len(out))
            fixed = [_fix_terms(dst, src, tgt) for dst, src in zip(out, texts)]
            # 在线结果为空的条目（请求失败）才用本地引擎补译，其余保留在线译文
            todo = [
                i for i, (dst, src) in enumerate(zip(fixed, texts)) if not dst and (src or "").strip()
            ]
            if not todo:
                return [apply_glossary(dst, tgt) for dst in fixed]
            if not self.nllb.models_present:
                if not any(fixed):
                    raise RuntimeError(self.bili.last_error or "在线翻译失败")
                self.fallback_reason = f"在线翻译 {len(todo)} 条失败且未安装 NLLB：{self.bili.last_error}"
                log.warning(self.fallback_reason)
                return [apply_glossary(dst, tgt) for dst in fixed]
            nllb = self._ensure_nllb()
            for i in todo:
                fixed[i] = _fix_terms(nllb.translate(texts[i], src_lang, tgt_lang), texts[i], tgt)
            self.fallback_reason = f"在线翻译 {len(todo)} 条失败，已回退 NLLB：{self.bili.last_error}"
            log.warning(self.fallback_reason)
            return [apply_glossary(dst, tgt) for dst in fixed]
        if self._fast_loaded and self.fast is not None:
            tgt = normalize(tgt_lang)
            srcs = [self._resolve_src(t, src_lang) for t in texts]
            if all(s == srcs[0] for s in srcs) and self.fast.supports(srcs[0], tgt):
                try:
                    out = self.fast.translate_many(texts, srcs[0], tgt)
                    fixed: list[str] = []
                    for dst, t in zip(out, texts):
                        if _degenerate(dst):
                            # 退化条目单独重译；术语表留到列表末尾统一做一次，避免二次替换
                            fixed.append(self._translate_raw((t or "").strip(), srcs[0], tgt))
                        else:
                            fixed.append(_fix_terms(dst, t, tgt))
                    return [apply_glossary(dst, tgt) for dst in fixed]
                except Exception as exc:  # noqa: BLE001
                    self.fallback_reason = f"Opus-MT 批量翻译失败，回退 NLLB：{exc}"
                    log.warning(self.fallback_reason)
                    if not self.nllb.models_present:
                        raise
        # 逐条走 translate：每条输出都在 translate 里应用一次术语表
        return [self.translate(t, src_lang, tgt_lang) for t in texts]

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _resolve_src(text: str, src_lang: str) -> str:
        src = normalize(src_lang)
        if src == "auto":
            return detect_lang_ext(text)
        return src

    @property
    def engine_name(self) -> str:
        if self._bili_loaded:
            return f"{self.bili.model} (online)"
        if self._fast_loaded:
            return "Opus-MT (fast)"
        if self._nllb_loaded:
            return "NLLB-600M (quality)"
        return "unloaded"

    def describe(self) -> str:
        parts = [f"mode={self.mode}", f"engine={self.engine_name}"]
        if self.fallback_reason:
            parts.append(f"fallback={self.fallback_reason}")
        return "; ".join(parts)
