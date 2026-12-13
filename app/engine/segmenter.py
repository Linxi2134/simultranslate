"""增量切分：把流式 ASR 的 partial 文本切成"可翻译的提交片段"。

契约（docs/ARCH.md）::

    class LiveSegmenter:
        def __init__(self, min_commit_chars: int = 4, max_chars: int = 80,
                     stability_ms: int = 700)
        def update(self, partial: str, now: float, endpoint: bool) -> list[str]
        def flush(self, now: float) -> str
        def reset(self) -> None

提交策略（优先级从高到低）：

1. ``endpoint`` → 整段提交，并复位准备下一句。
2. 标点（。！？，、；：,.!?;:…）→ 提交到最后一个标点。
3. **局部一致性（local agreement）**——连续说话时的主力：
   相邻两次 partial 的公共前缀就是"两次假设都认可"的内容，退回一小段
   （中文 2 字 / 英文 1 个词）作为安全前缀；当安全前缀比已提交部分多出
   ``min_chunk_chars``（纯英文还要求 ≥ ``min_chunk_words`` 个词）时提交。
   这样连续讲话时每 1~2 秒就能出一次字幕，不必等静音端点。
4. partial 稳定 ≥ ``stability_ms``（ASR 停更/停顿）→ 提交稳定前缀，英文不切碎单词。
5. 超过 ``max_chars`` → 强制切（标点 > 空格 > 硬切），保证单片不超长；
   落在 ``min_commit_chars`` 之前的标点/空格不算切点（太短的片段没有翻译价值），
   否则待提交文本会一直增长。

去重：内部维护"已提交前缀"（原串的精确前缀 + 长度），已提交内容绝不重复提交。
若 ASR 改写导致 partial 不再是已提交前缀的延伸，则只处理新增尾部
（宁可丢弃被改写的头部，也不重复出字幕），由 ``revised`` 标记暴露给调用方。

注：``sherpa-onnx`` 的中英双语 zipformer **不输出标点**，所以真实同传里主要靠
"局部一致性 + 稳定性 + max_chars"，标点只在接入标点模型/其他音源时才出现。

``now`` 用 ``time.monotonic()`` 之类的单调秒；同一实例内必须同一时间基准。
"""
from __future__ import annotations

import re

PUNCT = set("。！？，、；：,.!?;:…\n")
_SPACE_RE = re.compile(r"[ \t\u3000]+")

__all__ = ["LiveSegmenter", "PUNCT"]


def _norm(text: str) -> str:
    """规范化：半角/全角空格统一、连续空白压缩、去首尾空白。"""
    if not text:
        return ""
    p = text.replace("\u3000", " ").replace("\r", " ").replace("\n", " ")
    p = _SPACE_RE.sub(" ", p)
    return p.strip()


def _is_word_char(ch: str) -> bool:
    """英文/数字字符（可以构成一个"词"）。"""
    return ch.isascii() and ch.isalnum()


def _is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (
        0x2E80 <= o <= 0x9FFF
        or 0xF900 <= o <= 0xFAFF
        or 0x3040 <= o <= 0x30FF
        or 0xAC00 <= o <= 0xD7AF
    )


def _common_prefix_len(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def _last_punct_end(text: str) -> int:
    """最后一个标点之后的索引（无标点返回 0）。"""
    idx = 0
    for i, ch in enumerate(text):
        if ch in PUNCT:
            idx = i + 1
    return idx


def _trim_partial_word(text: str) -> str:
    """稳定性提交前的"词安全"裁剪。

    - 结尾是未完成的英文单词（最后字符为 ASCII 字母/数字）且串内有空格 → 退到最后一个空格前；
    - 整串就是一个英文词（没有空格）→ 返回 ""，即"现在没有任何安全的部分可提交"，
      等它长成多个词/出现标点再提交（避免把 "jum" 这类半截词当片段）；
    - 中文/标点结尾 → 原样返回。
    """
    if not text:
        return text
    last = text[-1]
    if not (last.isascii() and last.isalnum()):
        return text
    j = text.rfind(" ")
    if j <= 0:
        return ""  # 整串是同一个（可能是半截）英文词，先不提交
    return text[:j]


def _force_cut(text: str, max_chars: int, min_chars: int = 1) -> int:
    """超过上限时的切点：优先标点，其次空格，最后硬切（不切碎英文单词）。

    ``min_chars`` 之前的标点不算切点（太短的片段没有翻译价值）：此时改找
    ``>= min_chars`` 的空格，找不到就在上限处硬切。只有"硬切会切碎英文单词、
    且前面没有任何空格"时才会退到更早的空格（此时返回的切点会小于 ``min_chars``，
    因为不切碎单词优先）。
    """
    limit = min(len(text), max_chars)
    if limit <= 0:
        return 0
    minc = max(1, int(min_chars))
    seg = text[:limit]
    pi = _last_punct_end(seg)
    if pi >= minc:
        return pi
    j = seg.rfind(" ")
    if j >= minc:
        return j
    cut = limit
    if cut < len(text) and cut >= 1:
        a, b = text[cut - 1], text[cut]
        if _is_word_char(a) and _is_word_char(b):
            # 前面没有 >= min_chars 的空格才回退到这个更早的空格（宁短勿切碎单词）
            k = text.rfind(" ", 0, cut)
            if k > 0:
                cut = k
    return cut


class LiveSegmenter:
    """流式文本切分器（线程内使用；状态单流，多路请各建一个实例）。"""

    def __init__(
        self,
        min_commit_chars: int = 4,
        max_chars: int = 80,
        stability_ms: int = 700,
        min_chunk_chars: int = 10,
        min_chunk_words: int = 4,
        cjk_backoff: int = 2,
    ) -> None:
        self.min_commit_chars = max(1, int(min_commit_chars))
        self.max_chars = max(self.min_commit_chars, int(max_chars))
        self.stability_ms = max(0, int(stability_ms))
        self.min_chunk_chars = max(0, int(min_chunk_chars))
        self.min_chunk_words = max(1, int(min_chunk_words))
        self.cjk_backoff = max(1, int(cjk_backoff))
        self.revised = False  # 上次 reset 后是否发生过结果改写
        self.committed_count = 0
        self.agreement_commits = 0  # 由"局部一致性"触发的提交次数（诊断用）
        self._reset_state()

    # ------------------------------------------------------------------ 内部状态
    def _reset_state(self) -> None:
        self._clen = 0           # 已提交前缀在新 partial 中的长度
        self._committed = ""     # 已提交前缀原文（精确前缀，含空格）
        self._last_rest = ""     # 上一轮未提交尾部
        self._stable_since: float | None = None
        self._last_partial = ""  # 最近一次 partial
        self._prev_partial = ""  # 上一次"不同"的 partial（局部一致性用）

    # ------------------------------------------------------------------ 查询
    @property
    def committed(self) -> str:
        """当前句已提交的前缀（含原始空格/标点）。"""
        return self._committed

    @property
    def pending(self) -> str:
        """当前句尚未提交的尾部。"""
        return self._last_partial[self._clen :]

    # ------------------------------------------------------------------ 主流程
    def update(self, partial: str, now: float, endpoint: bool) -> list[str]:
        """喂入新的 partial，返回本次新提交的片段（0~2 条，已 strip）。"""
        p = _norm(partial)
        if not p:
            self._last_rest = ""
            return []

        # 结果被改写（不再是已提交前缀的延伸）→ 只处理新增尾部，避免重复
        if self._committed and not p.startswith(self._committed):
            self.revised = True
            if len(p) < self._clen:
                self._clen = len(p)
            self._committed = p[: self._clen]

        self._last_partial = p

        if endpoint:
            rest = p[self._clen :]
            out: list[str] = []
            piece = rest.strip()
            if piece:
                out.append(piece)
                self.committed_count += 1
            # 整句结束：复位，准备下一句
            self._reset_state()
            return out

        # 局部一致性：只在 partial 真的变了（=有新的解码假设）时才算
        prev = self._prev_partial
        agreed = self._agreement_cut(p, prev) if p != prev else 0
        self._prev_partial = p

        rest = p[self._clen :]
        if rest != self._last_rest:
            self._last_rest = rest
            self._stable_since = now

        out = []
        for _ in range(4):  # 单次最多处理 4 个切点（对外最多 2 条）
            rest = p[self._clen :]
            if not rest:
                break
            cut, by_agreement = self._choose_cut(rest, now, agreed)
            if cut <= 0:
                break
            piece = rest[:cut].strip()
            self._clen += cut
            self._committed = p[: self._clen]
            self._last_rest = p[self._clen :]
            self._stable_since = now
            if piece:
                out.append(piece)
                self.committed_count += 1
                if by_agreement:
                    self.agreement_commits += 1
                if len(out) >= 2:
                    break
        return out

    def flush(self, now: float) -> str:
        """强制提交剩余尾部（停止/切换音源时调用），返回提交的文本（可能为 ""）。"""
        rest = self._last_partial[self._clen :]
        piece = rest.strip()
        if piece:
            self.committed_count += 1
        self._reset_state()
        return piece

    def reset(self) -> None:
        """清空全部状态（新会话）。"""
        self._reset_state()
        self.revised = False
        self.committed_count = 0
        self.agreement_commits = 0

    # ------------------------------------------------------------------ 切点
    def _choose_cut(self, rest: str, now: float, agreed_abs: int) -> tuple[int, bool]:
        """返回 (rest 内的切点, 是否由局部一致性触发)。"""
        n = len(rest)
        minc = self.min_commit_chars
        cut = 0
        by_agreement = False
        forced = False

        # 2) 标点优先
        pe = _last_punct_end(rest)
        if pe >= minc:
            cut = pe
        else:
            # 3) 局部一致性
            if agreed_abs > self._clen:
                ac = agreed_abs - self._clen
                if ac > cut and self._piece_ok(rest[:ac]):
                    cut = ac
                    by_agreement = True
            # 4) 稳定提交（英文不切碎单词）
            if (
                self._stable_since is not None
                and (now - self._stable_since) * 1000.0 >= self.stability_ms
            ):
                trimmed = _trim_partial_word(rest)
                if (
                    len(trimmed) >= minc
                    and len(trimmed) > cut
                    and self._piece_ok(rest[: len(trimmed)])
                ):
                    cut = len(trimmed)
                    by_agreement = False

        # 5) 超长兜底：切点太短（< min_commit_chars）或超过 max_chars 时强制切，
        #    否则待提交文本会一直增长（标点落在 min_commit_chars 之前就是这种情况）
        if n > self.max_chars and (cut < minc or cut > self.max_chars):
            fc = _force_cut(rest, self.max_chars, minc)
            if fc > 0:
                cut = fc
                by_agreement = False
                forced = True

        # 强制切的结果即使短于 min_commit_chars 也照收（只有"不切碎英文单词"
        # 且前面没有 >= min_commit_chars 的空格"时才会这样），否则会卡住不再提交
        if cut <= 0 or (cut < minc and not forced):
            return 0, False
        return min(cut, n), by_agreement

    def _agreement_cut(self, p: str, prev: str) -> int:
        """局部一致性安全前缀在 ``p`` 中的绝对切点（0 = 没有可安全提交的内容）。"""
        if not prev or self.min_chunk_chars <= 0 or p == prev:
            return 0
        cp = _common_prefix_len(p, prev)  # 两次假设都认可的长度
        if cp <= self._clen:
            return 0
        cut = cp
        last = p[cut - 1]
        if last in PUNCT:
            pass  # 标点结尾：两次假设一致，可安全切在标点后
        elif _is_word_char(last):
            # 英文/数字：退到已提交前缀之后的最后一个空格（整词边界）
            j = p.rfind(" ", self._clen, cut)
            cut = j if j > self._clen else self._clen
        else:
            # 中文/其他：退 cjk_backoff 个字，避免改字
            cut = max(self._clen, cut - self.cjk_backoff)
        # 双保险：绝不落在英文单词中间
        while self._clen < cut < len(p) and _is_word_char(p[cut - 1]) and _is_word_char(p[cut]):
            cut -= 1
        if cut - self._clen < self.min_chunk_chars:
            return 0
        return cut

    def _piece_ok(self, piece: str) -> bool:
        """片段是否适合直接送翻译：纯英文片段至少 min_chunk_words 个词（或带标点收尾）。

        中文按字切分天然成"字串"，不做词数限制。
        """
        piece = piece.strip()
        if not piece:
            return False
        if any(_is_cjk(ch) for ch in piece):
            return True
        if piece[-1] in PUNCT:
            return True
        return len(piece.split()) >= self.min_chunk_words

    def __repr__(self) -> str:
        return (
            f"LiveSegmenter(min={self.min_commit_chars}, max={self.max_chars}, "
            f"stab={self.stability_ms}ms, chunk={self.min_chunk_chars}, "
            f"committed={self._committed!r}, pending={self.pending!r})"
        )
