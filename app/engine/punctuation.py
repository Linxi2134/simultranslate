"""保守的规则式标点恢复：给流式 ASR 的整句无标点文本补上标点。

只依赖标准库与字符规则，不加载模型；:func:`restore_punctuation` 绝不抛出异常，
并且**幂等**（恢复后的文本再次传入会原样返回）。

支持的范围：

- 中文（``lang`` 以 ``zh`` 开头，或 ``auto`` 时检测到汉字）：在少量连接词前补
  “，”（分句够长、且前面没有现成标点时）；按句末语气词/疑问词补“？”，否则补
  “。”。
- 英文（``lang`` 以 ``en`` 开头，或 ``auto`` 时只含拉丁文本）：首字母大写；按
  句首疑问词补“？”，否则补“。”。
- 其它语言（如 ``ja``/``ko``）原样返回；``auto`` 下含假名/谚文的文本也不猜。

有意保持保守（已知边界）：

- 不主动生成感叹号；不把已有的句末标点改成别的标点；
- 只处理句末标点，不在句中的逗号后做任何加工；
- 已有句末标点（含右引号/右括号收尾）的文本不再追加，但连接词前缺的逗号仍会补；
- 疑问判断是关键词启发式（故 ``我不知道他为什么走了`` 这类间接疑问也会加“？”，
  ``无论如何``/``无论多少`` 做了排除，但 ``我在家呢`` 这类语气词会被当成疑问）；
- 连接词规则是启发式，遇到兼类词（``尽管``/``同时``/``不过`` 等）可能少加或
  误加逗号；为避免“逗号成灾”，补逗号的数量与左侧分句长度都有上限/下限。
"""
from __future__ import annotations

import re
import unicodedata

__all__ = [
    "restore_punctuation",
    "TERMINAL_PUNCTUATION",
    "CLOSING_CHARS",
    "WEAK_TRAILING",
    "ZH_CONNECTIVES",
    "ZH_CONNECTIVE_GUARDS",
    "ZH_CONNECTIVE_MIN_LEFT",
    "ZH_QUESTION_PARTICLES",
    "ZH_QUESTION_WORDS",
    "EN_QUESTION_WORDS",
]

# --------------------------------------------------------------------------- 常量
#: 句末标点：以这些字符结尾（或其后只跟右引号/右括号）就认为句子已结束。
TERMINAL_PUNCTUATION: str = "。！？!?．.…"
#: 可以跟在句末标点后的收尾符号：右引号（中英文）、右括号、右书名号等。
CLOSING_CHARS: str = "\"'”’」』）)]】》〉〕｝"
#: 句尾残留的“弱标点”：补句末标点前会去掉，避免出现“，。”/“，,”。
WEAK_TRAILING: str = "，,、；;：:"

#: 中文连接词：只有这些词前面才可能补逗号（按长度从长到短匹配）。
ZH_CONNECTIVES: tuple[str, ...] = (
    "但是",
    "不过",
    "而且",
    "并且",
    "因为",
    "所以",
    "然后",
    "另外",
    "此外",
    "同时",
    "如果",
    "虽然",
    "尽管",
    "因此",
    "于是",
    "或者",
    "否则",
    "比如",
    "但",
)

#: 连接词的“伪命中”保护：``词 -> (前一字禁区, 后一字禁区)``。
#: 例：``不但``/``不但是`` 不拆 ``但是``，``之所以`` 不拆 ``所以``，
#: ``另外一个人`` 不拆 ``另外``，``与此同时`` 不拆 ``同时``。
ZH_CONNECTIVE_GUARDS: dict[str, tuple[str, str]] = {
    "但是": ("不非", ""),
    "但": ("不非", "愿凡是"),
    "不过": ("", "如是分问关期敏瘾硬头尔去来"),
    "另外": ("", "一二三四五六七八九十两半几个些的位名种样"),
    "同时": ("此不", "代期"),
    "所以": ("之", "然"),
    "因此": ("", "事人"),
    "因为": ("不是非", ""),
    "如果": ("假", ""),
    "尽管": ("", "吃说问用拿做去来看试买玩住睡坐找放休"),
}

#: 个别连接词要求左侧分句更长才补逗号（兼类词误报多，宁可少补）。
ZH_CONNECTIVE_MIN_LEFT: dict[str, int] = {
    "尽管": 6,
    "同时": 5,
}

#: 补逗号的默认门槛：左侧分句至少这么多个字符、连接词右侧至少还剩这么多字符。
ZH_MIN_COMMA_LEFT: int = 3
ZH_MIN_COMMA_RIGHT: int = 2
#: 逗号数量上限：``max(2, 去逗号后的长度 // 16)``（已有逗号也占额度）。
ZH_COMMA_MIN_COUNT: int = 2
ZH_COMMA_CHARS_PER_COMMA: int = 16

#: 中文句末疑问语气词。
ZH_QUESTION_PARTICLES: tuple[str, ...] = ("吗", "呢", "么", "嘛")
#: 以“么”结尾但这些字在前时不是语气词：什么/这么/那么/怎么/多么/要么。
ZH_MO_NON_PARTICLE_PREV: str = "什这那怎多要"
#: 中文疑问词：句中任意位置出现即倾向判为疑问句。
ZH_QUESTION_WORDS: tuple[str, ...] = (
    "为什么",
    "怎么",
    "怎样",
    "如何",
    "哪里",
    "哪儿",
    "哪个",
    "哪些",
    "谁",
    "什么时候",
    "几点",
    "多久",
    "是否",
    "是不是",
    "能不能",
    "可不可以",
    "有没有",
    "多少",
    "要不要",
    "会不会",
    "对不对",
)
#: 前面紧挨这些词时不算疑问（“无论如何”“无论多少”）。
_ZH_QUESTION_WORD_GUARDS: dict[str, tuple[str, ...]] = {
    "如何": ("无论", "不管", "不论"),
    "多少": ("无论", "不管", "不论", "不计"),
}

#: 英文句首疑问词（后面跟空格或句末时才算疑问句）。
EN_QUESTION_WORDS: tuple[str, ...] = (
    "what",
    "why",
    "how",
    "when",
    "where",
    "who",
    "which",
    "is",
    "are",
    "do",
    "does",
    "did",
    "can",
    "could",
    "would",
    "should",
    "will",
)

_ZH_CONNECTIVE_RE = re.compile(
    "|".join(re.escape(word) for word in sorted(ZH_CONNECTIVES, key=len, reverse=True))
)
_EN_QUESTION_RE = re.compile(
    r"^[^A-Za-z0-9]*(" + "|".join(EN_QUESTION_WORDS) + r")(?:\s+|$)",
    re.IGNORECASE,
)
#: “What a nice day” 是感叹，不是疑问（按句首 what 规则会误判，单独排除）。
_EN_WHAT_A_RE = re.compile(r"^[^A-Za-z0-9]*what\s+an?(?:\s+|$)", re.IGNORECASE)
_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN_RE = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]")
_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")


# --------------------------------------------------------------------------- 通用小工具
def _is_boundary(ch: str) -> bool:
    """标点（含引号/括号）或空白都算分句边界。"""
    if ch.isspace():
        return True
    return unicodedata.category(ch).startswith("P")


def _split_trailing(text: str) -> tuple[str, str]:
    """拆出末尾的右引号/右括号等收尾符号：返回 ``(主体, 收尾串)``。"""
    idx = len(text)
    while idx > 0 and text[idx - 1] in CLOSING_CHARS:
        idx -= 1
    return text[:idx], text[idx:]


def _trim_weak_tail(core: str) -> str:
    """去掉句尾残留的弱标点/空白（仅在确认没有句末标点、准备补标点时调用）。"""
    end = len(core)
    while end > 0 and (core[end - 1] in WEAK_TRAILING or core[end - 1].isspace()):
        end -= 1
    return core[:end]


# --------------------------------------------------------------------------- 中文
def _zh_comma_budget(text: str) -> int:
    """当前文本还能补多少个逗号。

    上限按“去掉逗号后的长度”计算（保证补完逗号再次调用时上限不变），已有逗号
    也占额度；这样长段落不会变成逗号汤，重复调用也幂等。
    """
    base = sum(1 for ch in text if ch not in "，,")
    limit = max(ZH_COMMA_MIN_COUNT, base // ZH_COMMA_CHARS_PER_COMMA)
    used = text.count("，") + text.count(",")
    return max(0, limit - used)


def _insert_zh_commas(text: str) -> str:
    """在合适的连接词前补“，”。单次从左到右扫描，结果幂等。"""
    budget = _zh_comma_budget(text)
    if budget <= 0:
        return text
    inserts: list[int] = []
    for match in _ZH_CONNECTIVE_RE.finditer(text):
        if budget <= 0:
            break
        word = match.group(0)
        start, end = match.start(), match.end()
        if start == 0:
            continue  # 句首连接词不补逗号（“因为…所以…”的“因为”）
        prev_ch = text[start - 1]
        if _is_boundary(prev_ch):
            continue  # 前面已有标点/空白，或紧跟在别的连接词/引号后
        if end < len(text) and _is_boundary(text[end]):
            continue  # 连接词后面已有标点（“但是，…”），不重复加
        bad_prev, bad_next = ZH_CONNECTIVE_GUARDS.get(word, ("", ""))
        if prev_ch in bad_prev:
            continue
        if end < len(text) and text[end] in bad_next:
            continue
        # 左侧分句：从最近的分隔符或已补的逗号之后算起。
        cut = -1
        for idx in range(start - 1, -1, -1):
            if _is_boundary(text[idx]):
                cut = idx
                break
        if inserts and inserts[-1] > cut:
            cut = inserts[-1]
        left_len = start - cut - 1
        if left_len < ZH_CONNECTIVE_MIN_LEFT.get(word, ZH_MIN_COMMA_LEFT):
            continue
        if len(text) - end < ZH_MIN_COMMA_RIGHT:
            continue
        inserts.append(start)
        budget -= 1
    if not inserts:
        return text
    out: list[str] = []
    last = 0
    for pos in inserts:
        out.append(text[last:pos])
        out.append("，")
        last = pos
    out.append(text[last:])
    return "".join(out)


def _zh_has_question_word(text: str) -> bool:
    """句中出现疑问词（排除“无论如何”“无论多少”这类固定搭配）。"""
    for word in ZH_QUESTION_WORDS:
        guards = _ZH_QUESTION_WORD_GUARDS.get(word)
        pos = 0
        while True:
            idx = text.find(word, pos)
            if idx < 0:
                break
            if guards and any(text[max(0, idx - len(g)):idx] == g for g in guards):
                pos = idx + len(word)
                continue
            return True
    return False


def _zh_is_question(core: str) -> bool:
    """判断去掉句末收尾符号后的中文主体是否疑问句。"""
    if len(core) >= 2:
        last = core[-1]
        if last in ZH_QUESTION_PARTICLES and not (
            last == "么" and core[-2] in ZH_MO_NON_PARTICLE_PREV
        ):
            return True
    return _zh_has_question_word(core)


def _restore_zh(text: str) -> str:
    s = text.strip()
    if not s:
        return text
    s = _insert_zh_commas(s)
    core, closers = _split_trailing(s)
    if core and core[-1] in TERMINAL_PUNCTUATION:
        return s
    trimmed = _trim_weak_tail(core)
    if not trimmed:
        return s
    if trimmed[-1] in TERMINAL_PUNCTUATION:  # 例如 “很好。,”：去掉弱标点后已结束
        return trimmed + closers
    mark = "？" if _zh_is_question(trimmed) else "。"
    return trimmed + mark + closers


# --------------------------------------------------------------------------- 英文
def _capitalize_first_alpha(text: str) -> str:
    """把第一个字母改成大写（只改这一个字母，其余大小写不动）。

    只在它前面全是非字母数字（引号/括号/空白）时处理；如果第一个字母数字是数字
    则保持原样（避免给 “3 ways” 硬加首字母大写）。
    """
    for idx, ch in enumerate(text):
        if ch.isdigit():
            return text
        if ch.isalpha():
            upper = ch.upper()
            if upper == ch:
                return text
            return text[:idx] + upper + text[idx + 1:]
    return text


def _en_is_question(core: str) -> bool:
    if _EN_WHAT_A_RE.match(core):
        return False
    return bool(_EN_QUESTION_RE.match(core))


def _restore_en(text: str) -> str:
    s = text.strip()
    if not s:
        return text
    s = _capitalize_first_alpha(s)
    core, closers = _split_trailing(s)
    if core and core[-1] in TERMINAL_PUNCTUATION:
        return s
    trimmed = _trim_weak_tail(core)
    if not trimmed:
        return s
    if trimmed[-1] in TERMINAL_PUNCTUATION:  # 例如 “ok.,”：去掉弱标点后已结束
        return trimmed + closers
    mark = "?" if _en_is_question(trimmed) else "."
    return trimmed + mark + closers


# --------------------------------------------------------------------------- 语言选择
def _detect_mode(text: str, lang: str) -> str | None:
    """返回 ``"zh"`` / ``"en"`` / ``None``（不处理）。

    显式语言优先：``zh*`` → 中文，``en*`` → 英文，其它语言一律不处理；
    ``auto``/空 时按内容猜：含汉字 → 中文，含拉丁字母 → 英文；含假名/谚文
    则不猜（多半是日/韩语，``auto`` 无法确认就不动）。
    """
    tag = str(lang or "auto").strip().lower().replace("_", "-")
    if tag in ("", "auto"):
        if _KANA_RE.search(text) or _HANGUL_RE.search(text):
            return None
        if _CJK_RE.search(text):
            return "zh"
        if _LATIN_RE.search(text):
            return "en"
        return None
    if tag.startswith("zh") or tag in ("yue", "cmn", "zho"):
        return "zh"
    if tag.startswith("en"):
        return "en"
    return None


# --------------------------------------------------------------------------- 公开入口
def restore_punctuation(text: str, lang: str = "auto") -> str:
    """为整句文本保守地补标点；绝不抛出异常，且幂等。

    ``lang``：``auto``（默认，按内容判断）/ ``zh`` / ``en``；``zh-CN``、``en-US``
    等标签按其前缀识别；其它语言原样返回。空串/纯空白原样返回（含空白本身）。
    """
    try:
        if not isinstance(text, str):
            if text is None:
                return ""
            try:
                return str(text)
            except Exception:  # noqa: BLE001
                return ""
        if not text or not text.strip():
            return text
        mode = _detect_mode(text, lang)
        if mode == "zh":
            return _restore_zh(text)
        if mode == "en":
            return _restore_en(text)
        return text
    except Exception:  # noqa: BLE001 - 标点恢复失败不能影响字幕输出
        return text if isinstance(text, str) else ""
