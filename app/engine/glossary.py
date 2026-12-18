"""用户术语表：在机器翻译输出之后做确定性的术语替换。

本模块只依赖标准库，可被翻译引擎、控制器和 UI 安全导入（不依赖 Qt / numpy）。
它只负责“文本进、文本出”，不读写配置，也不关心界面；由调用方决定启用与路径。

术语表文件（UTF-8，可带 BOM）支持两种格式：

- 文本：``源术语<TAB>目标术语[<TAB>目标语言过滤]``；行内没有 TAB 时按 CSV 解析
  （交给 :mod:`csv`，支持带引号的字段与引号里的逗号）。``#`` 开头的行和空行忽略。
- JSON：``[[源, 目标], ...]``、``[{"src": ..., "tgt": ...}, ...]`` 或
  ``{"源": "目标", ...}``。第 3 个元素/字段可选，是目标语言过滤（逗号分隔）。

替换规则：
- 源术语按长度从长到短优先匹配，整段文本只扫描一次——替换结果不会再被别的条目
  二次替换（``AI -> 人工智能`` 与 ``人工智能 -> AGI`` 同时存在时不会连锁）；
- 默认区分大小写；``case_sensitive=False`` 时不区分；
- 第 3 列/字段是“目标语言”过滤（如 ``zh,en``），只有 ``apply`` 的 ``lang`` 命中
  时才生效；同一源词的语言限定条目优先于通用条目（``lang`` 为空时只用通用条目）；
- 纯子串匹配（不是正则，也不加词边界）：短英文词可能命中更长单词的内部。

线程安全：:class:`Glossary` 是不可变快照，:func:`set_glossary` /
:func:`reset_glossary` 原子替换模块级引用；:func:`apply_glossary` 每次只取一次
快照，不会出现“半新半旧”的替换。
"""
from __future__ import annotations

import csv
import json
import os
import re
import threading
from collections.abc import Iterable, Mapping
from typing import Any

__all__ = [
    "Glossary",
    "load_glossary",
    "set_glossary",
    "reset_glossary",
    "get_glossary",
    "apply_glossary",
    "configure",
]

#: 公开条目类型：``(源, 目标)``；带目标语言过滤时为 ``(源, 目标, "zh,en")``。
Entry = tuple[str, str] | tuple[str, str, str]

#: 语言过滤列里的通配写法：出现时该条目不限制目标语言。
_WILDCARD_LANGS = frozenset({"*", "any", "all"})


# --------------------------------------------------------------------------- 小工具
def _norm_lang(lang: Any) -> str:
    """把 ``zh-CN`` / ``zh_Hans`` / ``EN`` 等语言标签归一成基础短码。"""
    tag = str(lang or "").strip().lower().replace("_", "-")
    if not tag or tag == "auto":
        return ""
    return tag.split("-", 1)[0]


def _parse_lang_filter(raw: Any) -> tuple[str, ...]:
    """解析第 3 列/字段的语言过滤；返回 ``()`` 表示通用（不限语言）。"""
    if raw is None:
        return ()
    if isinstance(raw, (list, tuple, set, frozenset)):
        parts = [str(x) for x in raw]
    else:
        parts = str(raw).split(",")
    out: list[str] = []
    for part in parts:
        low = str(part).strip().lower()
        if not low:
            continue
        if low in _WILDCARD_LANGS:
            return ()
        tag = _norm_lang(low)
        if tag and tag not in out:
            out.append(tag)
    return tuple(out)


def _format_lang_filter(langs: tuple[str, ...]) -> str:
    return ",".join(langs)


def _coerce_entry(item: Any) -> tuple[str, str, tuple[str, ...]] | None:
    """把 ``(src, tgt[, langs])`` 或 ``{"src", "tgt", ...}`` 归一成内部记录。

    无效条目返回 ``None``（调用方跳过）；空白源词按“跳过”处理。
    """
    if isinstance(item, Mapping):
        src = item.get("src", item.get("source"))
        tgt = item.get("tgt", item.get("target", item.get("dst")))
        langs_raw = item.get(
            "lang", item.get("langs", item.get("language", item.get("languages")))
        )
    elif isinstance(item, (tuple, list)):
        if len(item) < 2:
            return None
        src, tgt = item[0], item[1]
        langs_raw = item[2] if len(item) >= 3 else None
    else:
        return None
    if src is None or tgt is None:
        return None
    src_text = str(src).strip()
    if not src_text:
        return None
    return src_text, str(tgt).strip(), _parse_lang_filter(langs_raw)


def _iter_entries(entries: Any) -> Iterable[Any]:
    """把传入的 entries 规整成可迭代对象（``None`` → 空；映射 → items）。"""
    if entries is None:
        return ()
    if isinstance(entries, Mapping):
        return entries.items()
    return entries


# --------------------------------------------------------------------------- 编译计划
class _Plan:
    """某一种目标语言下的最终匹配计划：一个合并的正则 + 查表替换。"""

    __slots__ = ("pattern", "replace")

    def __init__(self, rules: list[tuple[str, str]], case_sensitive: bool) -> None:
        if not rules:
            self.pattern: re.Pattern[str] | None = None
            self.replace = None
            return
        # 长词优先：同一位置先尝试更长的源术语；“但是”先于“但”。
        ordered = sorted(rules, key=lambda pair: len(pair[0]), reverse=True)
        lookup: dict[str, str] = {}
        parts: list[str] = []
        for src, tgt in ordered:
            key = src if case_sensitive else src.casefold()
            if key in lookup:
                continue
            lookup[key] = tgt
            parts.append(re.escape(src))
        flags = 0 if case_sensitive else re.IGNORECASE

        def _replace(match: re.Match[str]) -> str:
            raw = match.group(0)
            key = raw if case_sensitive else raw.casefold()
            # 极少数 Unicode 忽略大小写命中查不到时退回原文，不影响其它条目。
            return lookup.get(key, raw)

        self.pattern = re.compile("|".join(parts), flags)
        self.replace = _replace

    def sub(self, text: str) -> str:
        if self.pattern is None:
            return text
        return self.pattern.sub(self.replace, text)


# --------------------------------------------------------------------------- 术语表
class Glossary:
    """不可变的术语表快照：构造后不会改变，可安全在线程间共享。"""

    __slots__ = ("_case_sensitive", "_records", "_entries", "_plans", "_filter_langs", "_lock")

    def __init__(
        self,
        entries: Iterable[Entry] = (),
        *,
        case_sensitive: bool = True,
    ) -> None:
        self._case_sensitive = bool(case_sensitive)
        # 键： (归一后的源词, 语言过滤元组)；后出现的同名同范围条目覆盖先出现的。
        records: dict[
            tuple[str, tuple[str, ...]], tuple[str, str, tuple[str, ...]]
        ] = {}
        for item in _iter_entries(entries):
            parsed = _coerce_entry(item)
            if parsed is None:
                continue
            src, tgt, langs = parsed
            key_src = src if self._case_sensitive else src.casefold()
            records[(key_src, langs)] = (src, tgt, langs)
        self._records = records
        self._entries: tuple[Entry, ...] = tuple(
            (src, tgt) if not langs else (src, tgt, _format_lang_filter(langs))
            for src, tgt, langs in records.values()
        )
        self._filter_langs = frozenset(lang for _, _, langs in records.values() for lang in langs)
        self._plans: dict[str, _Plan] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ 属性
    @property
    def entries(self) -> tuple[Entry, ...]:
        """全部条目（文件顺序、去重后）；带语言过滤的条目是 3 元组。"""
        return self._entries

    @property
    def case_sensitive(self) -> bool:
        return self._case_sensitive

    def __len__(self) -> int:
        return len(self._entries)

    def __bool__(self) -> bool:
        return bool(self._entries)

    def __repr__(self) -> str:
        return (
            f"Glossary({len(self._entries)} 条, "
            f"case_sensitive={self._case_sensitive})"
        )

    # ------------------------------------------------------------------ 应用
    def _build_plan(self, lang: str) -> _Plan:
        """合并“通用条目 + 当前目标语言限定条目”；限定条目覆盖同名通用条目。"""
        rules: dict[str, tuple[str, str]] = {}
        for (key_src, langs), (src, tgt, _langs) in self._records.items():
            if not langs:
                rules[key_src] = (src, tgt)
        if lang:
            for (key_src, langs), (src, tgt, _langs) in self._records.items():
                if lang in langs:
                    rules[key_src] = (src, tgt)
        return _Plan(list(rules.values()), self._case_sensitive)

    def _plan_for(self, lang: str) -> _Plan:
        tag = _norm_lang(lang)
        if tag not in self._filter_langs:
            tag = ""  # 没有该语言的限定条目：与通用计划完全相同
        plan = self._plans.get(tag)
        if plan is None:
            plan = self._build_plan(tag)
            with self._lock:
                plan = self._plans.setdefault(tag, plan)
        return plan

    def apply(self, text: str, lang: str = "") -> str:
        """对文本做一次术语替换；空文本原样返回，不抛异常。

        ``lang`` 是目标语言标签（如 ``zh`` / ``en`` / ``zh-CN``），用于匹配条目
        的第 3 列语言过滤；``lang`` 为空时只应用通用条目。
        """
        if not text or not isinstance(text, str):
            return text
        plan = self._plan_for(lang)
        return plan.sub(text)


# --------------------------------------------------------------------------- 读取文件
def _parse_json_entries(data: Any) -> list[Entry]:
    """解析 JSON 术语表的三种形态；结构不合法时抛 ``ValueError``（带定位信息）。"""
    out: list[Entry] = []
    if isinstance(data, Mapping):
        for src_raw, tgt_raw in data.items():
            src = str(src_raw).strip() if src_raw is not None else ""
            if not src:
                continue
            if isinstance(tgt_raw, Mapping):
                tgt_text = tgt_raw.get("tgt", tgt_raw.get("target", tgt_raw.get("dst")))
                langs = _parse_lang_filter(
                    tgt_raw.get("lang", tgt_raw.get("langs", tgt_raw.get("language")))
                )
                if tgt_text is None:
                    raise ValueError(f"JSON 条目 {src!r} 缺少目标术语")
            elif tgt_raw is None or isinstance(tgt_raw, (list, tuple, set)):
                raise ValueError(f"JSON 条目 {src!r} 的目标术语必须是字符串")
            else:
                tgt_text = tgt_raw
                langs = ()
            tgt = str(tgt_text).strip()
            out.append((src, tgt) if not langs else (src, tgt, _format_lang_filter(langs)))
        return out

    if isinstance(data, list):
        for idx, item in enumerate(data, 1):
            if isinstance(item, Mapping):
                src_raw = item.get("src", item.get("source"))
                tgt_raw = item.get("tgt", item.get("target", item.get("dst")))
                langs_raw = item.get(
                    "lang", item.get("langs", item.get("language", item.get("languages")))
                )
            elif isinstance(item, (list, tuple)):
                if len(item) < 2:
                    raise ValueError(f"JSON 第 {idx} 项至少需要 2 个元素 [源, 目标]")
                src_raw, tgt_raw = item[0], item[1]
                langs_raw = item[2] if len(item) >= 3 else None
            else:
                raise ValueError(
                    f"JSON 第 {idx} 项既不是 [源, 目标]，也不是含 src/tgt 的对象"
                )
            if src_raw is None or tgt_raw is None:
                raise ValueError(f"JSON 第 {idx} 项缺少 src 或 tgt")
            src = str(src_raw).strip()
            if not src:
                continue
            tgt = str(tgt_raw).strip()
            langs = _parse_lang_filter(langs_raw)
            out.append((src, tgt) if not langs else (src, tgt, _format_lang_filter(langs)))
        return out

    raise ValueError("JSON 顶层必须是数组或对象（源术语 → 目标术语）")


def _parse_text_entries(raw: str) -> list[Entry]:
    """按行解析 TSV/CSV 文本：有 TAB 用 TAB 分列，否则用 csv 读一行。"""
    out: list[Entry] = []
    for lineno, line in enumerate(raw.splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "\t" in line:
            cells = line.split("\t")
        else:
            try:
                cells = next(csv.reader([line]), [])
            except csv.Error as exc:
                raise ValueError(f"第 {lineno} 行 CSV 解析失败：{exc}") from exc
        if len(cells) < 2:
            raise ValueError(
                f"第 {lineno} 行至少需要 2 列（源术语<TAB>目标术语，或用逗号分隔）"
            )
        src = cells[0].strip()
        tgt = cells[1].strip()
        if not src:
            continue  # 空源词（如只有分隔符的行）跳过
        langs_raw = cells[2] if len(cells) > 2 else ""
        langs = _parse_lang_filter(langs_raw)
        out.append((src, tgt) if not langs else (src, tgt, _format_lang_filter(langs)))
    return out


def load_glossary(path: str | os.PathLike) -> list[Entry]:
    """读取术语表文件，返回按文件顺序排列的条目（已去空白、跳过空源词）。

    - UTF-8（自动接受 BOM）。文本格式与 JSON 格式见模块文档；``.json`` 后缀按
      JSON 解析，其它后缀若内容以 ``{``/``[`` 开头也会先尝试 JSON。
    - 文件不存在抛 ``FileNotFoundError``；编码错误抛 ``UnicodeDecodeError``；
      格式错误抛 ``ValueError``（信息里带行号或 JSON 位置）。
    - 带语言过滤的条目返回 ``(源, 目标, "zh,en")`` 三元组，可直接再传给
      :class:`Glossary` 保持过滤信息。
    """
    file_path = os.fspath(path)
    lower = str(file_path).lower()
    with open(file_path, "r", encoding="utf-8-sig", newline="") as handle:
        raw = handle.read()
    raw = raw.lstrip("\ufeff")  # 极端情况（BOM 不在文件最开头）也剥掉
    body = raw.lstrip()
    is_json_file = lower.endswith(".json")
    if is_json_file:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"JSON 解析失败（第 {exc.lineno} 行第 {exc.colno} 列）：{exc.msg}"
            ) from exc
        return _parse_json_entries(data)
    if body.startswith("{") or body.startswith("["):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return _parse_text_entries(raw)
        return _parse_json_entries(data)
    return _parse_text_entries(raw)


# --------------------------------------------------------------------------- 全局快照
_lock = threading.RLock()
_current: Glossary = Glossary()


def get_glossary() -> Glossary:
    """返回当前生效的术语表快照（不可变；释放后仍可继续安全使用）。"""
    return _current


def _replace(snapshot: Glossary) -> None:
    """原子替换全局快照（模块内部使用）。"""
    global _current
    with _lock:
        _current = snapshot


def set_glossary(entries: Iterable[Entry] | None) -> None:
    """原子替换全局术语表；``entries`` 为 ``None`` 时清空。

    先在锁外构造不可变快照，再在锁内换引用；正在 ``apply`` 的线程继续用旧快照。
    """
    _replace(Glossary(entries or ()))


def reset_glossary() -> None:
    """恢复为空术语表（``apply_glossary`` 随即变成恒等变换）。"""
    _replace(Glossary())


def apply_glossary(text: str, lang: str = "") -> str:
    """对文本应用当前术语表；任何异常都返回原文（绝不抛出）。

    ``text`` 为空（或不是字符串）时原样返回。每次调用只读取一次快照，线程安全。
    """
    try:
        if not text or not isinstance(text, str):
            return text
        snapshot = get_glossary()
        if not snapshot:
            return text
        return snapshot.apply(text, lang)
    except Exception:  # noqa: BLE001 - 术语替换失败绝不能打断翻译/字幕
        return text


def configure(
    enabled: bool,
    path: str | os.PathLike | None = None,
) -> tuple[bool, str]:
    """按 UI 配置启用/停用术语表，返回 ``(是否成功, 给用户看的提示)``；绝不抛出。

    - ``enabled=False``：清空术语表，``(True, "术语表已停用")``；
    - ``path`` 为空：清空术语表，``(True, "未配置术语表")``；
    - 读取成功：原子替换快照，``(True, "已加载术语表 N 条")``；
    - 读取/格式错误：**清空旧术语表**并返回 ``(False, 原因)``，避免残留过期词表。
      常见原因：``术语表文件不存在：…``、``术语表路径不是文件：…``、
      ``术语表编码无效（请使用 UTF-8）：…``、``术语表格式无效：…``、
      ``无法读取术语表：…``。
    """
    try:
        if not enabled:
            reset_glossary()
            return True, "术语表已停用"
        clean = os.fsdecode(os.fspath(path)).strip() if path is not None else ""
        if not clean:
            reset_glossary()
            return True, "未配置术语表"
        if os.path.isdir(clean):
            reset_glossary()
            return False, f"术语表路径不是文件：{clean}"
        try:
            entries = load_glossary(clean)
        except FileNotFoundError:
            reset_glossary()
            return False, f"术语表文件不存在：{clean}"
        except UnicodeDecodeError as exc:
            reset_glossary()
            return False, f"术语表编码无效（请使用 UTF-8）：{exc.reason}"
        except PermissionError:
            reset_glossary()
            return False, f"无法读取术语表（权限不足）：{clean}"
        except OSError as exc:
            reset_glossary()
            return False, f"无法读取术语表：{exc}"
        except ValueError as exc:
            reset_glossary()
            return False, f"术语表格式无效：{exc}"
        snapshot = Glossary(entries)
        _replace(snapshot)
        return True, f"已加载术语表 {len(snapshot)} 条"
    except Exception as exc:  # noqa: BLE001 - 配置入口绝不抛出
        try:
            reset_glossary()
        except Exception:  # noqa: BLE001
            pass
        return False, f"术语表加载失败：{exc}"
