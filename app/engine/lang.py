"""语言短码表与 NLLB 语言码映射。

约定：
- 对外一律使用短码（``zh``/``en``/``ja``…），``auto`` 仅用于源语言。
- NLLB-200 使用 ``xxx_Yyyy`` 形式（lang_script），见 :data:`NLLB_CODES`。
- 本模块不依赖 ctranslate2 / tokenizers，可被 UI、控制器安全导入。

``detect_lang`` 是 ARCH.md 约定的接口：返回 :func:`detect_lang_ext` 判定出的
受支持短码（``zh``/``en``/``ja``/``ko``/``ru``/``th``/``ar``/``hi``），翻译引擎
内部走的是 :func:`detect_lang_ext`。
"""
from __future__ import annotations

import re

__all__ = [
    "SUPPORTED",
    "SOURCE_LANGS",
    "TARGET_LANGS",
    "NLLB_CODES",
    "display_name",
    "display_name_en",
    "nllb_code",
    "normalize",
    "is_supported",
    "detect_lang",
    "detect_lang_ext",
    "has_cjk",
    "lang_ratio",
]

# 界面展示顺序：自动检测 → 中/英 → 其余常用语言
SUPPORTED: list[str] = [
    "auto",
    "zh",
    "en",
    "ja",
    "ko",
    "fr",
    "de",
    "es",
    "ru",
    "pt",
    "it",
    "ar",
    "yue",
    "vi",
    "th",
    "id",
    "tr",
    "hi",
    "nl",
    "pl",
    "uk",
]

# 源语言可以是“自动检测”；目标语言不行。
SOURCE_LANGS: list[str] = list(SUPPORTED)
TARGET_LANGS: list[str] = [c for c in SUPPORTED if c != "auto"]

# 短码 -> NLLB-200 语言码
NLLB_CODES: dict[str, str] = {
    "zh": "zho_Hans",
    "en": "eng_Latn",
    "ja": "jpn_Jpan",
    "ko": "kor_Hang",
    "fr": "fra_Latn",
    "de": "deu_Latn",
    "es": "spa_Latn",
    "ru": "rus_Cyrl",
    "pt": "por_Latn",
    "it": "ita_Latn",
    "ar": "arb_Arab",
    "yue": "yue_Hant",
    "vi": "vie_Latn",
    "th": "tha_Thai",
    "id": "ind_Latn",
    "tr": "tur_Latn",
    "hi": "hin_Deva",
    "nl": "nld_Latn",
    "pl": "pol_Latn",
    "uk": "ukr_Cyrl",
}

_NAMES_ZH: dict[str, str] = {
    "auto": "自动检测",
    "zh": "中文（简体）",
    "en": "英语",
    "ja": "日语",
    "ko": "韩语",
    "fr": "法语",
    "de": "德语",
    "es": "西班牙语",
    "ru": "俄语",
    "pt": "葡萄牙语",
    "it": "意大利语",
    "ar": "阿拉伯语",
    "yue": "粤语",
    "vi": "越南语",
    "th": "泰语",
    "id": "印尼语",
    "tr": "土耳其语",
    "hi": "印地语",
    "nl": "荷兰语",
    "pl": "波兰语",
    "uk": "乌克兰语",
}

_NAMES_EN: dict[str, str] = {
    "auto": "Auto detect",
    "zh": "Chinese (Simplified)",
    "en": "English",
    "ja": "Japanese",
    "ko": "Korean",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "ru": "Russian",
    "pt": "Portuguese",
    "it": "Italian",
    "ar": "Arabic",
    "yue": "Cantonese",
    "vi": "Vietnamese",
    "th": "Thai",
    "id": "Indonesian",
    "tr": "Turkish",
    "hi": "Hindi",
    "nl": "Dutch",
    "pl": "Polish",
    "uk": "Ukrainian",
}

# 常见别名（浏览器/系统/用户配置里可能出现的写法）
_ALIASES: dict[str, str] = {
    "": "auto",
    "auto": "auto",
    "detect": "auto",
    "automatic": "auto",
    "自动": "auto",
    "自动检测": "auto",
    "zh-cn": "zh",
    "zh_cn": "zh",
    "zh-hans": "zh",
    "zh_hans": "zh",
    "zh-cn-hans": "zh",
    "chs": "zh",
    "cmn": "zh",
    "chinese": "zh",
    "中文": "zh",
    "汉语": "zh",
    "普通话": "zh",
    "zh-hant": "zh",
    "zh-tw": "zh",
    "zh-hk": "yue",
    "yue-hant": "yue",
    "cantonese": "yue",
    "粤语": "yue",
    "粵語": "yue",
    "en-us": "en",
    "en-gb": "en",
    "en_us": "en",
    "eng": "en",
    "english": "en",
    "英语": "en",
    "ja-jp": "ja",
    "jp": "ja",
    "jpn": "ja",
    "japanese": "ja",
    "日语": "ja",
    "日本語": "ja",
    "ko-kr": "ko",
    "kr": "ko",
    "kor": "ko",
    "korean": "ko",
    "韩语": "ko",
    "한국어": "ko",
    "fr-fr": "fr",
    "fra": "fr",
    "fre": "fr",
    "french": "fr",
    "法语": "fr",
    "de-de": "de",
    "deu": "de",
    "ger": "de",
    "german": "de",
    "德语": "de",
    "es-es": "es",
    "spa": "es",
    "spanish": "es",
    "西班牙语": "es",
    "ru-ru": "ru",
    "rus": "ru",
    "russian": "ru",
    "俄语": "ru",
    "pt-br": "pt",
    "por": "pt",
    "portuguese": "pt",
    "葡萄牙语": "pt",
    "it-it": "it",
    "ita": "it",
    "italian": "it",
    "意大利语": "it",
    "ar-sa": "ar",
    "ara": "ar",
    "arb": "ar",
    "arabic": "ar",
    "阿拉伯语": "ar",
    "vi-vn": "vi",
    "vie": "vi",
    "vietnamese": "vi",
    "越南语": "vi",
    "th-th": "th",
    "tha": "th",
    "thai": "th",
    "泰语": "th",
    "id-id": "id",
    "ind": "id",
    "indonesian": "id",
    "印尼语": "id",
    "tr-tr": "tr",
    "tur": "tr",
    "turkish": "tr",
    "土耳其语": "tr",
    "hi-in": "hi",
    "hin": "hi",
    "hindi": "hi",
    "印地语": "hi",
    "nl-nl": "nl",
    "nld": "nl",
    "dut": "nl",
    "dutch": "nl",
    "荷兰语": "nl",
    "pl-pl": "pl",
    "pol": "pl",
    "polish": "pl",
    "波兰语": "pl",
    "uk-ua": "uk",
    "ukr": "uk",
    "ukrainian": "uk",
    "乌克兰语": "uk",
}


def display_name(code: str) -> str:
    """语言短码 -> 界面显示名（中文）。未知码原样返回，保证 UI 不崩。"""
    key = normalize(code, strict=False)
    return _NAMES_ZH.get(key, code or "")


def display_name_en(code: str) -> str:
    """语言短码 -> 英文显示名。未知码原样返回。"""
    key = normalize(code, strict=False)
    return _NAMES_EN.get(key, code or "")


def is_supported(code: str, allow_auto: bool = True) -> bool:
    """是否为受支持的短码（``auto`` 视参数而定）。"""
    key = (code or "").strip().lower().replace(" ", "")
    key = _ALIASES.get(key, key)
    if key == "auto":
        return allow_auto
    return key in NLLB_CODES


def normalize(code: str, strict: bool = True) -> str:
    """把各种写法归一成短码。

    ``zh-CN``/``zh-Hans``/``chinese``/``中文`` -> ``zh``；
    ``""``/``auto`` -> ``auto``。``strict=True`` 时未知码抛 ``ValueError``，
    否则原样（小写去空格）返回。
    """
    if code is None:
        key = "auto"
    else:
        key = str(code).strip().lower().replace(" ", "").replace("_", "-")
        # 先查别名表（含下划线原样形式），再退化到精确短码
        key = _ALIASES.get(key, _ALIASES.get(key.replace("-", "_"), key))
    if key == "auto":
        return "auto"
    if key in NLLB_CODES:
        return key
    # 允许 "zho-Hans" 之类的 NLLB 码直接传入
    for short, nllb in NLLB_CODES.items():
        if key == nllb.lower() or key == nllb.lower().replace("_", "-"):
            return short
    if strict:
        raise ValueError(f"不支持的语言代码: {code!r}（可用: {', '.join(SUPPORTED)}）")
    return key


def nllb_code(code: str) -> str:
    """短码 -> NLLB-200 语言码（``zh`` -> ``zho_Hans``）。

    ``auto`` 不能映射（必须先检测），未知码抛 ``ValueError``。
    """
    key = normalize(code)
    if key == "auto":
        raise ValueError("源语言为 auto 时请先调用 detect_lang() 检测出具体语言")
    return NLLB_CODES[key]


# ---------------------------------------------------------------- 语言检测

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def has_cjk(text: str) -> bool:
    """是否包含汉字。"""
    return bool(_CJK_RE.search(text or ""))


def _script_of(ch: str) -> str | None:
    """返回字符所属脚本: cjk / kana / hangul / latin / cyrillic / thai / arabic /
    devanagari / None。"""
    if "\u3040" <= ch <= "\u30ff" or "\u31f0" <= ch <= "\u31ff":
        return "kana"
    if "\u1100" <= ch <= "\u11ff" or "\u3130" <= ch <= "\u318f" or "\uac00" <= ch <= "\ud7af":
        return "hangul"
    if "\u3400" <= ch <= "\u4dbf" or "\u4e00" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff":
        return "cjk"
    if ("a" <= ch <= "z") or ("A" <= ch <= "Z") or "\u00c0" <= ch <= "\u024f":
        return "latin"
    if "\u0400" <= ch <= "\u052f" or "\u2de0" <= ch <= "\u2dff" or "\ua640" <= ch <= "\ua69f":
        return "cyrillic"
    if "\u0e00" <= ch <= "\u0e7f":
        return "thai"
    if "\u0600" <= ch <= "\u06ff" or "\u0750" <= ch <= "\u077f" or "\ufb50" <= ch <= "\ufdff" or "\ufe70" <= ch <= "\ufeff":
        return "arabic"
    if "\u0900" <= ch <= "\u097f" or "\ua8e0" <= ch <= "\ua8ff":
        return "devanagari"
    return None


def _count_scripts(text: str) -> dict[str, int]:
    """各脚本的字符数：``{"cjk", "kana", "hangul", "latin", "cyrillic", "thai",
    "arabic", "devanagari"}``。"""
    counts = {
        "cjk": 0, "kana": 0, "hangul": 0, "latin": 0,
        "cyrillic": 0, "thai": 0, "arabic": 0, "devanagari": 0,
    }
    for ch in text or "":
        s = _script_of(ch)
        if s is not None:
            counts[s] += 1
    return counts


#: 脚本 -> 短码（必须在 NLLB_CODES 里；未知脚本不映射，落到 "en"）
_SCRIPT_LANGS: dict[str, str] = {
    "cyrillic": "ru",
    "thai": "th",
    "arabic": "ar",
    "devanagari": "hi",
}


def detect_lang_ext(text: str) -> str:
    """更细的语言检测：返回受支持的短码（均在 :data:`NLLB_CODES` 内）。

    规则（从强到弱）：
    1. 含假名 -> ``ja``；含谚文 -> ``ko``（日韩文本常带汉字，必须先判假名/谚文）。
    2. 西里尔 -> ``ru``、泰文 -> ``th``、阿拉伯文 -> ``ar``、天城文 -> ``hi``
       （对应脚本的字母数不少于汉字数时；其余未知脚本仍落到 ``en``）。
    3. 汉字数 >= 拉丁字母数 -> ``zh``，否则 ``en``；纯数字/符号 -> ``en``。
    """
    t = (text or "").strip()
    if not t:
        return "en"
    c = _count_scripts(t)
    cjk, kana, hangul, latin = c["cjk"], c["kana"], c["hangul"], c["latin"]
    if kana and kana * 4 >= max(cjk, 1):
        return "ja"
    if hangul and hangul * 4 >= max(cjk + kana, 1):
        return "ko"
    if kana >= 2 and cjk == 0:
        return "ja"
    if hangul >= 2 and cjk == 0:
        return "ko"
    for script, code in _SCRIPT_LANGS.items():
        n = c[script]
        # 该脚本的字母数不少于汉字/拉丁字母时才认定（中文或英文里夹一两个外文词不算）
        if n and n >= cjk and n >= latin:
            return code if code in NLLB_CODES else "en"
    if cjk == 0 and latin == 0:
        # 纯符号/数字：按 CJK 占比无法判断，默认英文（NLLB 对纯数字最稳）
        return "en"
    return "zh" if cjk >= latin else "en"


def detect_lang(text: str) -> str:
    """ARCH 约定接口：返回 :func:`detect_lang_ext` 的判定结果。

    与过去"只返回 ``zh``/``en``"的区别：日语、韩语、俄语等不再被当作中文/英文
    送进翻译器（否则译文是错的），返回的都是 :data:`NLLB_CODES` 里的短码。
    """
    return detect_lang_ext(text)


def lang_ratio(text: str) -> tuple[float, float]:
    """返回 (CJK 字符占比, 拉丁字母占比)，只统计字母类字符；全空返回 (0.0, 0.0)。

    标点、数字、空白不计入分母，便于测试断言译文脚本是否正确。
    """
    cjk = kana = hangul = latin = 0
    for ch in text or "":
        s = _script_of(ch)
        if s == "cjk":
            cjk += 1
        elif s == "kana":
            kana += 1
        elif s == "hangul":
            hangul += 1
        elif s == "latin":
            latin += 1
    total = cjk + kana + hangul + latin
    if total == 0:
        return 0.0, 0.0
    return (cjk + kana + hangul) / total, latin / total
