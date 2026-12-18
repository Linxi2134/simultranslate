"""会话导出：SRT / TXT / Markdown / JSON（纯标准库，不依赖 Qt）。

时间约定
--------
所有“可读时间”都由 ``TranscriptEntry.ts``（Unix epoch 秒，即 ``time.time()``）
换算为**本地时区**的墙上时钟：

- SRT：``HH:MM:SS,mmm``（毫秒四舍五入；跨午夜/跨小时自动进位）。
- TXT：``[HH:MM:SS]``（秒以下截断）。
- Markdown：表格中的 ``HH:MM:SS``，以及元数据里的生成时间 ``YYYY-MM-DD HH:MM:SS``。

**不是**相对第一条记录的偏移量（本地历史记录没有配套视频时间轴）。也正因如此，
SRT 的每条字幕开始时间就是该条记录的 ``ts``，结束时间按如下规则推算：

- 非最后一条：``end = ts + clamp(下一条.ts - ts, 0.5s, 8.0s)``（乱序/同一时刻按 0.5s 处理）；
- 最后一条：``end = ts + 3.0s``。

导出通用规则
------------
- 记录顺序与传入顺序一致（不重新排序、不去重）。
- ``kind`` 非 ``None`` 时只保留 ``entry.kind == kind`` 的记录（如 ``"live"`` / ``"screen"``），
  后续所有时间推算（含 SRT 的“下一条”）都只看筛选后的记录。
- 双语（``bilingual=True``，默认）输出原文 + 译文；``bilingual=False`` 只输出译文。
- 空输入（或筛选后为空）：SRT 为 ``""``，TXT 为 ``""``，Markdown 只有一级标题，
  JSON 为 ``"[]"``；``export_transcript`` 对空结果照常写出对应内容（空文件或 ``[]``）。
"""
from __future__ import annotations

import json
import math
import os
import time
from collections.abc import Iterable
from pathlib import Path

from app.session_store import TranscriptEntry

#: SRT 非末条字幕的最短显示时长（秒）
SRT_MIN_CUE_SECONDS = 0.5
#: SRT 非末条字幕的最长显示时长（秒）
SRT_MAX_CUE_SECONDS = 8.0
#: SRT 最后一条字幕的显示时长（秒）
SRT_LAST_CUE_SECONDS = 3.0

#: :func:`export_transcript` 支持的规范格式名
EXPORT_FORMATS = ("srt", "txt", "md", "json")

_SRT_MIN_MS = int(round(SRT_MIN_CUE_SECONDS * 1000.0))
_SRT_MAX_MS = int(round(SRT_MAX_CUE_SECONDS * 1000.0))
_SRT_LAST_MS = int(round(SRT_LAST_CUE_SECONDS * 1000.0))

#: 明确指定的格式（不区分大小写，可带前导点）
_FORMAT_ALIASES = {
    "srt": "srt",
    "txt": "txt",
    "text": "txt",
    "md": "md",
    "markdown": "md",
    "json": "json",
}
#: 按路径后缀路由（不区分大小写）；未列出的后缀（含无后缀）按 ``.txt`` 处理
_SUFFIX_FORMATS = {".srt": "srt", ".txt": "txt", ".md": "md", ".json": "json"}


# --------------------------------------------------------------------------- #
# 内部工具
# --------------------------------------------------------------------------- #
def _ms(ts: float) -> int:
    """epoch 秒 → 自 epoch 起的整数毫秒（四舍五入；负数/非法一律按 0 处理）。"""
    try:
        value = float(ts)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(value) or value <= 0.0:
        return 0
    return int(round(value * 1000.0))


def _srt_from_ms(total_ms: int) -> str:
    """整数毫秒 → 本地墙上时钟 ``HH:MM:SS,mmm``。"""
    secs, millis = divmod(int(total_ms), 1000)
    lt = time.localtime(secs)
    return f"{lt.tm_hour:02d}:{lt.tm_min:02d}:{lt.tm_sec:02d},{millis:03d}"


def _hms(ts: float) -> str:
    """epoch 秒 → 本地墙上时钟 ``HH:MM:SS``（秒以下截断，用于 TXT / Markdown）。"""
    try:
        value = float(ts)
    except (TypeError, ValueError):
        value = 0.0
    if not math.isfinite(value) or value <= 0.0:
        value = 0.0
    lt = time.localtime(int(math.floor(value)))
    return f"{lt.tm_hour:02d}:{lt.tm_min:02d}:{lt.tm_sec:02d}"


def _normalize(text: object) -> str:
    """统一换行、去掉首尾空白；内部换行保留（TXT/Markdown 作为多行块）。"""
    if text is None:
        return ""
    value = str(text).replace("\r\n", "\n").replace("\r", "\n")
    return value.strip()


def _one_line(text: object) -> str:
    """压成单行（内部换行折叠为空格），用于 SRT 文本行。"""
    return " ".join(part.strip() for part in _normalize(text).split("\n") if part.strip())


def _select(entries: Iterable[TranscriptEntry], kind: str | None) -> list[TranscriptEntry]:
    """物化可迭代对象；``kind`` 非 ``None`` 时按 kind 精确筛选（保持原顺序）。"""
    items = list(entries or ())
    if kind is not None:
        items = [item for item in items if getattr(item, "kind", "live") == kind]
    return items


# --------------------------------------------------------------------------- #
# 时间戳
# --------------------------------------------------------------------------- #
def srt_timestamp(ts: float) -> str:
    """把 epoch 秒格式化为 SRT 时间戳 ``HH:MM:SS,mmm``（本地时区，毫秒四舍五入）。

    >>> srt_timestamp(local_datetime_2026_12_18_17_35_12_345)  # doctest: +SKIP
    '17:35:12,345'
    """
    return _srt_from_ms(_ms(ts))


# --------------------------------------------------------------------------- #
# SRT
# --------------------------------------------------------------------------- #
def _cue_text_lines(entry: TranscriptEntry, bilingual: bool) -> list[str]:
    """单条字幕的文本行：双语为原文行 + 译文行；均为空时用 ``…`` 占位避免空字幕块。"""
    src = _one_line(getattr(entry, "src", ""))
    dst = _one_line(getattr(entry, "dst", ""))
    if bilingual:
        lines = [line for line in (src, dst) if line]
    else:
        lines = [dst] if dst else []
    return lines or ["…"]


def to_srt(entries: Iterable[TranscriptEntry], *, bilingual: bool = True, kind: str | None = None) -> str:
    """导出 SubRip ``.srt`` 文本；空输入返回 ``""``。

    - 每条记录一个字幕块，序号从 1 递增，块间空一行，末尾带换行。
    - 开始 = ``entry.ts``；结束 = ``ts + clamp(下一条.ts - ts, 0.5s, 8.0s)``，最后一条 = ``ts + 3s``。
    - 记录内部的换行在 SRT 中折叠为空格（保持“原文一行、译文一行”的单条字幕结构）。
    - ``bilingual=True``：原文行在上、译文行在下；``False``：只输出译文。
    """
    items = _select(entries, kind)
    if not items:
        return ""
    starts = [_ms(item.ts) for item in items]
    cues: list[str] = []
    last_index = len(items) - 1
    for index, item in enumerate(items):
        start = starts[index]
        if index < last_index:
            delta = starts[index + 1] - start
            delta = min(max(delta, _SRT_MIN_MS), _SRT_MAX_MS)
        else:
            delta = _SRT_LAST_MS
        end = start + delta
        lines = _cue_text_lines(item, bilingual)
        cues.append(
            f"{index + 1}\n{_srt_from_ms(start)} --> {_srt_from_ms(end)}\n" + "\n".join(lines)
        )
    return "\n\n".join(cues) + "\n"


# --------------------------------------------------------------------------- #
# TXT
# --------------------------------------------------------------------------- #
def to_txt(entries: Iterable[TranscriptEntry], *, bilingual: bool = True, kind: str | None = None) -> str:
    """导出纯文本；空输入返回 ``""``。

    每条记录一块，块间空一行，末尾带换行::

        [HH:MM:SS] 原文
        译文

    原文/译文内部换行保留为多行块。``bilingual=False`` 时只输出 ``[HH:MM:SS] 译文``。
    原文为空时把译文接在时间标签后；译文为空时省略译文行。
    """
    blocks: list[str] = []
    for item in _select(entries, kind):
        src = _normalize(getattr(item, "src", ""))
        dst = _normalize(getattr(item, "dst", ""))
        label = f"[{_hms(item.ts)}]"
        if bilingual:
            if src:
                lines = [f"{label} {src}"]
                if dst:
                    lines.append(dst)
            else:
                lines = [f"{label} {dst}".rstrip()]
        else:
            lines = [f"{label} {dst}".rstrip()]
        blocks.append("\n".join(lines))
    if not blocks:
        return ""
    return "\n\n".join(blocks) + "\n"


# --------------------------------------------------------------------------- #
# Markdown
# --------------------------------------------------------------------------- #
def _md_inline(text: object, *, line_break: bool = False, escape_pipe: bool = True) -> str:
    """Markdown/HTML 安全转义：``& < >`` 实体化，反斜杠转义；表格内再转义竖线、换行转 ``<br>``。"""
    value = _normalize(text)
    if not line_break:
        value = " ".join(part.strip() for part in value.split("\n") if part.strip())
    out = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    out = out.replace("\\", "\\\\")
    if escape_pipe:
        out = out.replace("|", "\\|")
    if line_break:
        out = out.replace("\n", "<br>")
    return out


def to_markdown(
    entries: Iterable[TranscriptEntry],
    *,
    title: str = "同传记录",
    bilingual: bool = True,
    kind: str | None = None,
    now: float | None = None,
) -> str:
    """导出 Markdown：一级标题 + 元数据（记录条数、生成时间）+ 表格。

    - 空输入（或筛选后为空）只返回标题行 ``# {title}\\n``。
    - 表格列：双语 ``| # | 时间 | 原文 | 译文 |``；仅译文 ``| # | 时间 | 译文 |``。
    - 单元格内的 ``& < >`` 转为 HTML 实体、``\\`` 与 ``|`` 反斜杠转义、换行转 ``<br>``，
      因此原文里的表格竖线、HTML 标签、多行文本不会破坏表格结构。
    - ``now``：生成时间戳（epoch 秒），仅供测试/调用方覆盖，默认当前时间。
    """
    items = _select(entries, kind)
    safe_title = _md_inline(title, escape_pipe=False) or "同传记录"
    heading = f"# {safe_title}\n"
    if not items:
        return heading
    generated_at = time.time() if now is None else float(now)
    generated = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(generated_at))
    lines = [
        heading.rstrip("\n"),
        "",
        f"- 记录条数：{len(items)} 条",
        f"- 生成时间：{generated}",
        "",
    ]
    if bilingual:
        lines.append("| # | 时间 | 原文 | 译文 |")
        lines.append("| ---: | --- | --- | --- |")
    else:
        lines.append("| # | 时间 | 译文 |")
        lines.append("| ---: | --- | --- |")
    for index, item in enumerate(items, start=1):
        cells = [str(index), _hms(item.ts)]
        if bilingual:
            cells.append(_md_inline(getattr(item, "src", ""), line_break=True))
        cells.append(_md_inline(getattr(item, "dst", ""), line_break=True))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# JSON
# --------------------------------------------------------------------------- #
def to_json(entries: Iterable[TranscriptEntry], *, kind: str | None = None) -> str:
    """导出 JSON 数组字符串：每个元素为 ``TranscriptEntry.to_dict()``（ts/src/dst/latency/kind）。

    UTF-8 中文不转义（``ensure_ascii=False``），两空格缩进；空输入返回 ``"[]"``。
    始终输出全部字段（不受双语开关影响）。
    """
    items = [item.to_dict() for item in _select(entries, kind)]
    return json.dumps(items, ensure_ascii=False, indent=2)


# --------------------------------------------------------------------------- #
# 按路径导出
# --------------------------------------------------------------------------- #
def export_transcript(
    path: str | os.PathLike,
    entries: Iterable[TranscriptEntry],
    fmt: str | None = None,
    *,
    kind: str | None = None,
    bilingual: bool = True,
) -> Path:
    """把记录导出到 ``path``（UTF-8，LF 换行），必要时创建父目录，返回写入的路径。

    格式选择：

    - ``fmt`` 为 ``None``/空：按路径后缀（不区分大小写）——``.srt`` / ``.txt`` / ``.md`` /
      ``.json``；其它后缀或无后缀一律按 TXT 写入（**不修改**文件名）。
    - ``fmt`` 显式给出：``"srt"`` / ``"txt"`` / ``"md"``（或 ``"markdown"``）/ ``"json"``，
      可带前导点、不区分大小写；用于保存对话框里后缀与所选格式不一致的情况。未知格式抛
      ``ValueError``。

    ``kind`` 透传给各格式；``bilingual`` 对 SRT/TXT/Markdown 生效（JSON 始终全字段）。
    ``entries`` 可以是生成器（只消费一次）。文件内容分别等价于 ``to_srt`` / ``to_txt`` /
    ``to_markdown`` / ``to_json``（写文件时 JSON 末尾补一个换行）。空输入写出合法的空结果。
    """
    target = Path(path)
    items = list(entries or ())

    if fmt is not None and str(fmt).strip():
        key = str(fmt).strip().lower().lstrip(".")
        chosen = _FORMAT_ALIASES.get(key)
        if chosen is None:
            raise ValueError(f"不支持的导出格式: {fmt!r}（可选: {', '.join(EXPORT_FORMATS)}）")
    else:
        chosen = _SUFFIX_FORMATS.get(target.suffix.lower(), "txt")

    if chosen == "srt":
        text = to_srt(items, bilingual=bilingual, kind=kind)
    elif chosen == "txt":
        text = to_txt(items, bilingual=bilingual, kind=kind)
    elif chosen == "md":
        text = to_markdown(items, bilingual=bilingual, kind=kind)
    else:
        text = to_json(items, kind=kind) + "\n"

    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return target
