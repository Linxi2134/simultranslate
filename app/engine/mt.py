"""NLLB-200-distilled-600M（CTranslate2 int8）翻译引擎。

设计要点（踩坑记录见 docs/MT.md）：

1. **源端必须手工补 ``</s>``**。该 CT2 模型的 config.json 是
   ``add_source_bos=false / add_source_eos=false``，CTranslate2 不会自动加；
   缺了源端 EOS，NLLB 会退化成重复乱码（例如 "We are today today today…"）。
2. **源端前置 NLLB 语言 token**（``zho_Hans``），目标端用
   ``target_prefix=[[tgt_token]]``；返回值里包含该 prefix token，解码时要跳过。
3. ``tokenizer.json`` 的后处理会额外塞 ``</s> <unk>``，所以编码用
   ``add_special_tokens=False``，并由本模块自己拼语言 token 与 EOS。
4. 语言 token 的 **id** 在 tokenizer.json 与 shared_vocabulary.txt 之间有 1 的偏移，
   但 **token 字符串** 两边一致，因此全程只用字符串与 CT2 交互，绝不混用 id。

对外接口见 ARCH.md「MT」节。
"""
from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from pathlib import Path

from . import lang as langmod

try:  # 正常情况（app 包内导入）
    from ..config import MT_DIR as _DEFAULT_MT_DIR
except Exception:  # noqa: BLE001 - 单文件运行/测试时的兜底
    try:
        from app.config import MT_DIR as _DEFAULT_MT_DIR  # type: ignore[no-redef]
    except Exception:  # noqa: BLE001
        import os

        _DEFAULT_MT_DIR = (
            Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
            / "SimulTranslate"
            / "models"
            / "nllb-200-distilled-600M-ct2-int8"
        )

_log = logging.getLogger(__name__)

__all__ = ["Translator"]

# NLLB 解码器必需的源端结束符
_EOS = "</s>"
_UNK = "<unk>"

# 句末标点：中英日韩混排都能切开
_SENT_END_CHARS = "。！？；;…\n\r"
# 次级切分（长句兜底）
_SECONDARY_RE = re.compile(r"(?<=[，,、：:；;）)】\]”\"])\s*")

# 汉字/假名（不含谚文：韩语用空格分词，不能删空格）
_HAN_KANA = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\u31f0-\u31ff"

_SPACE_NEAR_CJK = re.compile(rf"(?<=[{_HAN_KANA}])[ \t]+|[ \t]+(?=[{_HAN_KANA}])")
_MULTI_SPACE = re.compile(r"[ \t]{2,}")
_MULTI_NL = re.compile(r"\n{3,}")

# 中文目标语言的全角标点替换（数字之间的 . , 不动，避免破坏 1.5 / 3,000）
_FW_COMMA = re.compile(rf"(?<=[{_HAN_KANA}]),(?!\d)")
_FW_PERIOD = re.compile(rf"(?<=[{_HAN_KANA}])\.(?!\d)")
_FW_QUESTION = re.compile(rf"(?<=[{_HAN_KANA}])\?")
_FW_EXCLAM = re.compile(rf"(?<=[{_HAN_KANA}])!")
_FW_COLON = re.compile(rf"(?<=[{_HAN_KANA}]):(?!\d)")
_FW_SEMI = re.compile(rf"(?<=[{_HAN_KANA}]);")

_NO_SPACE_LANGS = frozenset({"zh", "ja", "yue"})
_FULLWIDTH_LANGS = frozenset({"zh", "yue"})
# 需要"不插入空格"拼接分块的译文语言
_NO_JOIN_SPACE_LANGS = frozenset({"zh", "ja", "yue", "ko", "th"})

_REQUIRED_FILES = ("model.bin", "tokenizer.json")


class Translator:
    """NLLB-200 翻译器（懒加载、线程安全、带缓存与长文本切分）。

    典型用法::

        tr = Translator()                 # 只记录配置，不做任何 IO
        tr.load()                         # 首次加载约 0.5-2s
        tr.translate("今天天气不错", "zh", "en")
        tr.translate_many(["你好", "谢谢"], "auto", "en")
        tr.close()

    ``is_ready`` 表示"已成功加载、可以直接翻译"；仅文件存在时为 ``False``，
    用 ``models_present`` 查询模型文件是否齐全。
    """

    def __init__(
        self,
        model_dir: Path | None = None,
        threads: int = 4,
        compute_type: str = "int8",
        beam_size: int = 2,
        max_batch: int = 4,
        device: str | None = None,
    ) -> None:
        self.model_dir: Path = Path(model_dir) if model_dir else Path(_DEFAULT_MT_DIR)
        self.threads: int = max(1, int(threads))
        self.compute_type: str = compute_type
        self.beam_size: int = max(1, int(beam_size))
        self.max_batch: int = max(1, int(max_batch))
        self.device: str | None = device

        # 解码参数（调优记录见 docs/MT.md）
        self.max_chunk_tokens: int = 380
        self.max_decoding_length: int = 512
        self.repetition_penalty: float = 1.05
        self.no_repeat_ngram_size: int = 4
        self.cache_capacity: int = 512

        self._tok = None
        self._ct2 = None
        self._vocab_set: set[str] | None = None

        self._load_lock = threading.RLock()
        self._gen_lock = threading.Lock()
        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._tok_count_cache: dict[str, int] = {}
        self._stats = {
            "translate_calls": 0,  # translate/translate_many 调用次数
            "segments": 0,  # 实际送进模型的片段数
            "cache_hits": 0,
            "batch_calls": 0,  # CT2 translate_batch 调用次数
            "loads": 0,
        }

    # ------------------------------------------------------------ 状态

    @property
    def models_present(self) -> bool:
        """模型文件是否齐全（不触发加载）。"""
        try:
            return all((self.model_dir / name).is_file() for name in _REQUIRED_FILES)
        except OSError:
            return False

    @property
    def is_ready(self) -> bool:
        """是否已加载完成、可立即翻译。"""
        return self._ct2 is not None and self._tok is not None

    @property
    def stats(self) -> dict[str, int]:
        """运行统计（UI 展示/测试用）。"""
        with self._cache_lock:
            self._stats["cache_entries"] = len(self._cache)
            return dict(self._stats)

    # ------------------------------------------------------------ 加载

    def load(self) -> None:
        """加载模型。可重复调用：已加载则直接返回；多线程并发调用只会加载一次。"""
        if self.is_ready:
            return
        with self._load_lock:
            if self.is_ready:  # double-checked：等锁期间别人已经加载完
                return
            missing = [n for n in _REQUIRED_FILES if not (self.model_dir / n).is_file()]
            if not (self.model_dir / "shared_vocabulary.txt").is_file():
                missing.append("shared_vocabulary.txt")
            if missing:
                raise FileNotFoundError(
                    f"MT 模型文件缺失: {', '.join(missing)}\n"
                    f"模型目录: {self.model_dir}\n"
                    f"请先运行:  .venv\\Scripts\\python.exe tools\\fetch_models.py --mt"
                )
            try:
                import ctranslate2
                from tokenizers import Tokenizer
            except ImportError as exc:  # pragma: no cover - 依赖已固定
                raise RuntimeError(
                    f"缺少依赖 {exc.name}，请在项目 venv 中安装 ctranslate2 与 tokenizers"
                ) from exc

            tok = Tokenizer.from_file(str(self.model_dir / "tokenizer.json"))
            device = self.device
            compute_type = self.compute_type
            if device is None:
                try:
                    from app.engine import gpu

                    device = "cuda" if gpu.cuda_enabled() else "cpu"
                except Exception:  # noqa: BLE001
                    device = "cpu"
                if device == "cuda" and compute_type == "int8":
                    compute_type = "int8_float16"
            ct2 = ctranslate2.Translator(
                str(self.model_dir),
                device=device,
                compute_type=compute_type,
                inter_threads=1,
                intra_threads=self.threads,
            )
            self.device = device
            self._tok = tok
            self._ct2 = ct2
            self._tok_count_cache.clear()
            self._stats["loads"] += 1
            _log.info(
                "NLLB 已加载: %s (device=%s, compute_type=%s, threads=%d, beam=%d)",
                self.model_dir,
                device,
                compute_type,
                self.threads,
                self.beam_size,
            )

    def _ensure_loaded(self) -> None:
        if not self.is_ready:
            self.load()

    def warmup(self) -> None:
        """预热：跑两条最短的双向样例，避免第一句真实翻译承担初始化开销。"""
        self.load()
        for src, tgt, probe in (("zh", "en", "预热"), ("en", "zh", "Warm up.")):
            try:
                self.translate(probe, src, tgt)
            except Exception:  # noqa: BLE001 - 预热失败不该影响主流程
                _log.warning("warmup 翻译失败: %s->%s", src, tgt, exc_info=True)

    def close(self) -> None:
        """释放模型（可再次 load）。"""
        with self._gen_lock:
            self._ct2 = None
            self._tok = None
            self._vocab_set = None
            with self._cache_lock:
                self._cache.clear()
            self._tok_count_cache.clear()

    def __enter__(self) -> "Translator":
        self.load()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------ 翻译

    def translate(self, text: str, src_lang: str, tgt_lang: str) -> str:
        """翻译单条文本；``src_lang="auto"`` 时自动检测源语言。"""
        return self.translate_many([text], src_lang, tgt_lang)[0]

    def translate_many(
        self, texts: list[str], src_lang: str, tgt_lang: str
    ) -> list[str]:
        """批量翻译（一次 CT2 调用尽量吃满 batch），返回与输入等长的列表。

        - 空串/纯空白 -> ``""``
        - 源语言==目标语言 -> 原样返回（不做无意义的前后处理）
        - ``auto`` 对每条文本各自检测（批内允许混合语言）
        - 相同 ``(原文, 源, 目标)`` 命中缓存则不再进模型
        """
        if isinstance(texts, str):
            texts = [texts]
        texts = list(texts)
        self._stats["translate_calls"] += 1
        if not texts:
            return []

        tgt = langmod.normalize(tgt_lang)
        if tgt == "auto":
            raise ValueError("目标语言不能是 auto")
        src_req = langmod.normalize(src_lang)

        results: list[str] = [""] * len(texts)
        pending: list[tuple[int, str, str]] = []  # (index, text, src)

        for i, raw in enumerate(texts):
            src_text = (raw or "").strip()
            if not src_text:
                continue
            src = langmod.detect_lang_ext(src_text) if src_req == "auto" else src_req
            if src == tgt:
                results[i] = src_text
                continue
            cached = self._cache_get((src_text, src, tgt))
            if cached is not None:
                results[i] = cached
                self._stats["cache_hits"] += 1
                continue
            pending.append((i, src_text, src))

        if not pending:
            return results

        self._ensure_loaded()

        # 拆块并去重（同一批里重复的片段只翻译一次）
        jobs: list[tuple[str, str, str]] = []  # (src_nllb, tgt_nllb, chunk)
        job_index: dict[tuple[str, str, str], int] = {}
        item_chunks: list[list[int]] = []
        for _, src_text, src in pending:
            nllb_src = langmod.NLLB_CODES[src]
            nllb_tgt = langmod.NLLB_CODES[tgt]
            chunk_ids: list[int] = []
            for chunk in self._split_chunks(src_text):
                key = (nllb_src, nllb_tgt, chunk)
                idx = job_index.get(key)
                if idx is None:
                    idx = len(jobs)
                    job_index[key] = idx
                    jobs.append(key)
                chunk_ids.append(idx)
            item_chunks.append(chunk_ids)

        translated = self._run_jobs(jobs)

        for (out_i, src_text, src), chunk_ids in zip(pending, item_chunks):
            parts = [translated[cid] for cid in chunk_ids]
            text = self._join_chunks(parts, tgt)
            text = self._postprocess(text, tgt)
            results[out_i] = text
            self._cache_put((src_text, src, tgt), text)
        return results

    # ------------------------------------------------------------ 内部：编码/解码

    def _encode(self, text: str) -> list[str]:
        """文本 -> CT2 词表 token 字符串（不含任何特殊符号）。"""
        ids = self._tok.encode(text, add_special_tokens=False).ids
        tokens = [self._tok.id_to_token(i) for i in ids]
        return [t for t in tokens if t]

    def _token_count(self, text: str) -> int:
        n = self._tok_count_cache.get(text)
        if n is None:
            n = len(self._encode(text))
            if len(self._tok_count_cache) > 4096:
                self._tok_count_cache.clear()
            self._tok_count_cache[text] = n
        return n

    def _decode(self, tokens: list[str], tgt_nllb: str) -> str:
        if tokens and tokens[0] == tgt_nllb:
            tokens = tokens[1:]
        ids = []
        for t in tokens:
            i = self._tok.token_to_id(t)
            if i is not None:
                ids.append(i)
        return self._tok.decode(ids, skip_special_tokens=True)

    def _vocab(self) -> set[str]:
        if self._vocab_set is None:
            path = self.model_dir / "shared_vocabulary.txt"
            try:
                self._vocab_set = set(
                    path.read_text(encoding="utf-8", errors="replace").splitlines()
                )
            except OSError:
                self._vocab_set = set()
        return self._vocab_set

    # ------------------------------------------------------------ 内部：批量推理

    def _run_jobs(self, jobs: list[tuple[str, str, str]]) -> list[str]:
        """把 (src_nllb, tgt_nllb, chunk) 送进 CT2，返回对应译文列表。

        ``max_batch`` 是交互场景（1-4 句）的批大小；一次要翻很多块（长文本/
        批量文档）时自动放大到 32，实测 19 块 427 字：batch=4 用 5.6s，
        batch=16 用 3.5s——CPU 上凑大 batch 的收益远大于单条低延迟。
        """
        results: list[str] = [""] * len(jobs)
        self._ensure_loaded()
        batch = self.max_batch
        if len(jobs) > batch * 2:
            batch = min(32, max(batch, 8), len(jobs))
        with self._gen_lock:
            for start in range(0, len(jobs), batch):
                group = jobs[start : start + batch]
                sources = [
                    [src_nllb] + self._encode(chunk) + [_EOS]
                    for src_nllb, _, chunk in group
                ]
                prefixes = [[tgt_nllb] for _, tgt_nllb, _ in group]
                outs = self._call_ct2(sources, prefixes)
                for k, out in enumerate(outs):
                    hyp = out.hypotheses[0] if out.hypotheses else []
                    results[start + k] = self._decode(hyp, group[k][1])
                self._stats["batch_calls"] += 1
                self._stats["segments"] += len(group)
        return results

    def _call_ct2(self, sources: list[list[str]], prefixes: list[list[str]]):
        kwargs = dict(
            target_prefix=prefixes,
            beam_size=self.beam_size,
            max_batch_size=self.max_batch,
            max_decoding_length=self.max_decoding_length,
            repetition_penalty=self.repetition_penalty,
            no_repeat_ngram_size=self.no_repeat_ngram_size,
            max_input_length=1024,
        )
        try:
            return self._ct2.translate_batch(sources, **kwargs)
        except Exception as exc:  # noqa: BLE001 - 词表外的 token：替换成 unk 重试一次
            vocab = self._vocab()
            sanitized = [
                [t if t in vocab else _UNK for t in src] for src in sources
            ]
            if sanitized == sources:
                raise
            _log.warning("CT2 报错(%s)，已把词表外 token 替换为 <unk> 后重试", exc)
            return self._ct2.translate_batch(sanitized, **kwargs)

    # ------------------------------------------------------------ 内部：切分

    def _split_sentences(self, text: str) -> list[str]:
        out: list[str] = []
        buf: list[str] = []
        n = len(text)
        for i, ch in enumerate(text):
            buf.append(ch)
            if ch in _SENT_END_CHARS:
                out.append("".join(buf))
                buf = []
            elif ch in ".!?":
                # 英文句号/问号/感叹号：后面是空格或结尾才算句末（避免 1.5、e.g.）
                nxt = text[i + 1] if i + 1 < n else " "
                if nxt in " \t\n\r" or i + 1 >= n:
                    out.append("".join(buf))
                    buf = []
        if buf:
            out.append("".join(buf))
        return [s for s in out if s.strip()]

    def _hard_split(self, sentence: str) -> list[str]:
        """超长单句：按次级标点 -> 硬切字符。"""
        limit = self.max_chunk_tokens
        pieces = [p for p in _SECONDARY_RE.split(sentence) if p]
        out: list[str] = []
        for piece in pieces:
            while self._token_count(piece) > limit and len(piece) > 1:
                tok_n = self._token_count(piece)
                keep = max(1, int(len(piece) * limit / max(tok_n, 1) * 0.9))
                keep = min(len(piece) - 1, keep)
                out.append(piece[:keep])
                piece = piece[keep:]
            if piece:
                out.append(piece)
        return out

    def _split_chunks(self, text: str) -> list[str]:
        """切块：一句一块（超长句再按标点/长度硬切）。

        为什么是"一句一块"而不是"凑到 400 token"：NLLB-200-distilled-600M 在
        多句输入下会**丢掉最后一句**（实测 4 句进、3 句出；400 token 的整段
        直接少了结尾 3 句）。NLLB 本身又是按句对训练的，逐句送反而更忠实。
        整批一次 translate_batch 提交，吞吐不受影响。详见 docs/MT.md。
        """
        text = text.strip()
        if not text:
            return []
        limit = self.max_chunk_tokens
        chunks: list[str] = []
        for sentence in self._split_sentences(text):
            if self._token_count(sentence) <= limit:
                chunks.append(sentence)
            else:
                chunks.extend(self._hard_split(sentence))
        return [c for c in chunks if c.strip()] or [text]

    # ------------------------------------------------------------ 内部：拼接/后处理

    def _join_chunks(self, parts: list[str], tgt: str) -> str:
        parts = [p.strip() for p in parts if p and p.strip()]
        if not parts:
            return ""
        if len(parts) == 1:
            return parts[0]
        joiner = "" if tgt in _NO_JOIN_SPACE_LANGS else " "
        return joiner.join(parts)

    def _postprocess(self, text: str, tgt: str) -> str:
        """清空格子 + 中文场景去空格/转全角标点；英文单词间空格保持不动。"""
        if not text:
            return ""
        t = text.replace("\u200b", "").replace("\ufeff", "")
        t = t.replace("\r", "\n")
        if tgt in _NO_SPACE_LANGS:
            t = _SPACE_NEAR_CJK.sub("", t)
        t = _MULTI_SPACE.sub(" ", t)
        t = _MULTI_NL.sub("\n\n", t)
        t = t.strip()
        if tgt in _FULLWIDTH_LANGS:
            t = _FW_COMMA.sub("，", t)
            t = _FW_PERIOD.sub("。", t)
            t = _FW_QUESTION.sub("？", t)
            t = _FW_EXCLAM.sub("！", t)
            t = _FW_COLON.sub("：", t)
            t = _FW_SEMI.sub("；", t)
            # 结尾单个 ASCII 句号 -> 中文句号，仅当它前面是汉字/假名
            # （"U.S.A."、"3." 这类以拉丁字母/数字结尾的缩写保持原样）
            if t.endswith(".") and not t.endswith("..") and _FW_PERIOD.match(t, len(t) - 1):
                t = t[:-1] + "。"
            t = t.strip()
        return t

    # ------------------------------------------------------------ 内部：缓存

    def _cache_get(self, key: tuple[str, str, str]) -> str | None:
        with self._cache_lock:
            value = self._cache.get(key)
            if value is not None:
                self._cache.move_to_end(key)
            return value

    def _cache_put(self, key: tuple[str, str, str], value: str) -> None:
        if not value:
            return
        with self._cache_lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > self.cache_capacity:
                self._cache.popitem(last=False)

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()
