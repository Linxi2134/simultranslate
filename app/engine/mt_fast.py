"""Opus-MT（Marian）快速翻译：CTranslate2 int8，中英双向，单句约 70~130 ms。

比 NLLB-600M 快 4~7 倍，质量略逊（更直译）。用于「快速」模式；其它语言
由 ``HybridTranslator`` 自动回退到 NLLB。

关键点：Marian 的 config.json 是 ``add_source_eos=false``，源端必须手动补
``</s>``，否则会出现整段重复（与 NLLB 的坑相同）。
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from pathlib import Path

import numpy as np

from app import config as app_config

MODEL_DIRS = {
    ("en", "zh"): "opus-mt-en-zh-ct2-int8",
    ("zh", "en"): "opus-mt-zh-en-ct2-int8",
}
_REQUIRED = ("model.bin", "config.json", "source.spm", "target.spm")

__all__ = ["FastTranslator", "SUPPORTED_PAIRS"]


def _cjk_ratio(text: str) -> float:
    if not text:
        return 0.0
    cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff")
    return cjk / max(1, len(text))


class _Direction:
    """单个方向的模型 + 分词器（懒加载）。"""

    def __init__(self, model_dir: Path, threads: int, beam: int) -> None:
        self.model_dir = model_dir
        self.threads = threads
        self.beam = beam
        self.sp_src = None
        self.sp_tgt = None
        self.ct2 = None
        self.load_time = 0.0

    @property
    def present(self) -> bool:
        try:
            return all((self.model_dir / f).is_file() for f in _REQUIRED)
        except OSError:
            return False

    def load(self) -> None:
        if self.ct2 is not None:
            return
        import ctranslate2
        from sentencepiece import SentencePieceProcessor

        t0 = time.perf_counter()
        self.sp_src = SentencePieceProcessor(model_file=str(self.model_dir / "source.spm"))
        self.sp_tgt = SentencePieceProcessor(model_file=str(self.model_dir / "target.spm"))
        self.ct2 = ctranslate2.Translator(
            str(self.model_dir),
            device="cpu",
            compute_type="int8",
            inter_threads=1,
            intra_threads=self.threads,
        )
        self.load_time = time.perf_counter() - t0

    def translate(self, text: str) -> str:
        self.load()
        tokens = list(self.sp_src.EncodeAsPieces(text)) + ["</s>"]
        out = self.ct2.translate_batch(
            [tokens],
            beam_size=self.beam,
            max_decoding_length=320,
            repetition_penalty=1.05,
        )
        hyp = out[0].hypotheses[0] if out and out[0].hypotheses else []
        if hyp and hyp[-1] == "</s>":
            hyp = hyp[:-1]
        return self.sp_tgt.DecodePieces(hyp)


class FastTranslator:
    """中英双向快速翻译器（线程安全、带缓存）。"""

    def __init__(self, models_dir: Path | None = None, threads: int = 6, beam_size: int = 2) -> None:
        root = Path(models_dir) if models_dir else app_config.MODELS_DIR
        self.models_dir = root
        self.threads = max(1, int(threads))
        self.beam_size = max(1, int(beam_size))
        # 两个方向一次建好：_dirs 之后不再增删，is_ready / models_present 遍历时
        # 不会被另一个线程的 _get() 改出 "dictionary changed size during iteration"
        self._dirs: dict[tuple[str, str], _Direction] = {
            pair: _Direction(root / dirname, self.threads, self.beam_size)
            for pair, dirname in MODEL_DIRS.items()
        }
        self._lock = threading.RLock()
        self._cache: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._cache_cap = 1024
        self.stats = {"calls": 0, "cache_hits": 0}

    # ---------------------------------------------------------------- 状态
    @property
    def models_present(self) -> bool:
        return any(self._get(pair).present for pair in MODEL_DIRS)

    @property
    def is_ready(self) -> bool:
        """至少一个方向已加载。"""
        return any(d.ct2 is not None for d in self._dirs.values())

    def supports(self, src_lang: str, tgt_lang: str) -> bool:
        return (src_lang, tgt_lang) in MODEL_DIRS

    def load(self, pairs: list[tuple[str, str]] | None = None) -> None:
        targets = pairs or list(MODEL_DIRS)
        with self._lock:
            for pair in targets:
                d = self._get(pair)
                if not d.present:
                    continue
                d.load()

    def warmup(self) -> None:
        self.load()
        probes = {("en", "zh"): "Hello.", ("zh", "en"): "你好。"}
        for pair, text in probes.items():
            if self._get(pair).present:
                try:
                    self.translate(text, pair[0], pair[1])
                except Exception:  # noqa: BLE001
                    pass

    def close(self) -> None:
        with self._lock:
            for d in self._dirs.values():
                d.ct2 = None
                d.sp_src = d.sp_tgt = None
            self._cache.clear()

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    # ---------------------------------------------------------------- 翻译
    def translate(self, text: str, src_lang: str, tgt_lang: str) -> str:
        text = (text or "").strip()
        if not text:
            return ""
        pair = (src_lang, tgt_lang)
        if pair not in MODEL_DIRS:
            raise ValueError(f"FastTranslator 不支持 {src_lang}->{tgt_lang}")
        key = (src_lang, tgt_lang, text)
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                self.stats["cache_hits"] += 1
                return cached
        dst = self._get(pair).translate(text)
        dst = self._postprocess(dst, tgt_lang)
        with self._lock:
            self._cache[key] = dst
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_cap:
                self._cache.popitem(last=False)
            self.stats["calls"] += 1
        return dst

    def translate_many(self, texts: list[str], src_lang: str, tgt_lang: str) -> list[str]:
        """批量翻译：命中缓存的直接返回，其余一次 CT2 batch 调用。"""
        texts = list(texts or [])
        if not texts:
            return []
        pair = (src_lang, tgt_lang)
        if pair not in MODEL_DIRS:
            raise ValueError(f"FastTranslator 不支持 {src_lang}->{tgt_lang}")
        results: list[str] = [""] * len(texts)
        pending: list[int] = []
        with self._lock:
            for i, raw in enumerate(texts):
                text = (raw or "").strip()
                if not text:
                    continue
                cached = self._cache.get((src_lang, tgt_lang, text))
                if cached is not None:
                    self._cache.move_to_end((src_lang, tgt_lang, text))
                    self.stats["cache_hits"] += 1
                    results[i] = cached
                else:
                    pending.append(i)
        if not pending:
            return results
        d = self._get(pair)
        d.load()
        items = [(i, (texts[i] or "").strip()) for i in pending]
        batch = [list(d.sp_src.EncodeAsPieces(t)) + ["</s>"] for _, t in items]
        outs = d.ct2.translate_batch(
            batch,
            beam_size=d.beam,
            max_decoding_length=320,
            repetition_penalty=1.05,
            max_batch_size=8,
        )
        for (i, text), out in zip(items, outs):
            hyp = out.hypotheses[0] if out.hypotheses else []
            if hyp and hyp[-1] == "</s>":
                hyp = hyp[:-1]
            dst = self._postprocess(d.sp_tgt.DecodePieces(hyp), tgt_lang)
            results[i] = dst
            with self._lock:
                self._cache[(src_lang, tgt_lang, text)] = dst
                self.stats["calls"] += 1
        with self._lock:
            while len(self._cache) > self._cache_cap:
                self._cache.popitem(last=False)
        return results

    # ---------------------------------------------------------------- 内部
    def _get(self, pair: tuple[str, str]) -> _Direction:
        return self._dirs[pair]

    @staticmethod
    def _postprocess(text: str, tgt_lang: str) -> str:
        import re

        t = (text or "").replace("\u200b", "").strip()
        if _cjk_ratio(t) > 0.3 or tgt_lang in ("zh", "yue"):
            t = re.sub(r"(?<=[\u3400-\u9fff])[ \t]+|[ \t]+(?=[\u3400-\u9fff])", "", t)
            t = re.sub(r"(?<=[\u3400-\u9fff]),", "，", t)
            t = re.sub(r"(?<=[\u3400-\u9fff])\.(?!\d)", "。", t)
        t = re.sub(r"[ \t]{2,}", " ", t)
        return t.strip()
