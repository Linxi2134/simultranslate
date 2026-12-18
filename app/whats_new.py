"""更新后「更新内容」提示的纯逻辑（只用标准库，不依赖 Qt，便于单元测试）。

数据文件
--------
状态保存在 ``app.config.CONFIG_DIR / "update_notes.json"``（每次调用时读取
``CONFIG_DIR``，测试可用 ``state_path`` 注入别的路径）::

    {
      "schema": 1,
      "last_version": "1.8.0",
      "pending": {
        "version": "1.8.0",
        "notes": "…（Markdown / 纯文本，最长 20000 字符）",
        "published_at": "2026-12-18T00:00:00Z",
        "source": "release",
        "recorded_at": 1766000000.0
      }
    }

``pending`` 是更新器在下载 / 安装新版本时调用 :func:`record_pending_release` 写下的
发布说明；下次以该版本启动时由 :func:`consume_whats_new` 取出并清空（只展示一次）。
没有 pending 记录（例如用户手动覆盖安装，或旧版本更新器还不认识本功能）时，只要
``last_version`` 与当前版本不同，就回退读取随包的 ``CHANGELOG.md`` 中当前版本的
小节；小节缺失时给一句通用提示。全新安装（没有 ``last_version`` 且
``first_run=True``）不展示，只记下当前版本。

所有读写都是尽力而为：状态文件损坏、缺失或写不进去都不会抛异常。状态写入采用
「同目录临时文件 + fsync + ``os.replace``」，不会留下半个 JSON 或临时文件。
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from app import config as app_config
from app.update import version_key as _version_key

__all__ = [
    "MAX_NOTES_CHARS",
    "STATE_FILENAME",
    "STATE_SCHEMA",
    "changelog_section",
    "consume_whats_new",
    "default_state_path",
    "get_last_version",
    "get_pending_release",
    "normalize_version",
    "read_changelog_text",
    "record_installed_version",
    "record_pending_release",
    "set_last_version",
]

log = logging.getLogger(__name__)

STATE_FILENAME = "update_notes.json"
STATE_SCHEMA = 1
#: 单次展示的更新说明最长字符数（Release 说明与 CHANGELOG 小节共用）
MAX_NOTES_CHARS = 20000
#: 随包更新日志的文件名（打包时由 PyInstaller spec 放到 _MEIPASS 根目录）
CHANGELOG_FILENAME = "CHANGELOG.md"
_GENERIC_NOTE = "已更新到 v{version}。本次更新没有附带详细说明。"
_MAX_VERSION_CHARS = 64
_MAX_META_CHARS = 64
_MAX_SOURCE_CHARS = 32

#: 二级标题：``## [1.8.0] - 2026-12-18`` / ``## 1.8.0`` / ``## [1.8.0](链接)``
_SECTION_HEADING_RE = re.compile(r"^##\s+(?:\[([^\]]+)\]|([^\s]+))")
#: 一到二级标题都算小节结束；``###`` 小标题属于小节内容，保留
_ANY_HEADING_RE = re.compile(r"^#{1,2}\s")


# --------------------------------------------------------------------------
# 版本与状态路径
# --------------------------------------------------------------------------
def normalize_version(version: object) -> str:
    """规范化版本号：去首尾空白，去掉开头的 ``v`` / ``V``（如 ``v1.8.0`` → ``1.8.0``）。"""
    text = str(version or "").strip()
    if len(text) > 1 and text[0] in ("v", "V") and text[1].isdigit():
        text = text[1:].strip()
    return text


def _same_version(a: object, b: object) -> bool:
    """两个版本号是否指同一版本（忽略 ``v`` 前缀与 ``1.8`` / ``1.8.0`` 的写法差异）。"""
    left, right = normalize_version(a), normalize_version(b)
    if not left or not right:
        return False
    if left == right:
        return True
    return _version_key(left) == _version_key(right)


def default_state_path() -> Path:
    """默认状态文件：``app.config.CONFIG_DIR / "update_notes.json"``（调用时读取配置）。"""
    return Path(app_config.CONFIG_DIR) / STATE_FILENAME


def _resolve_path(state_path: Path | str | None) -> Path:
    return Path(state_path) if state_path is not None else default_state_path()


# --------------------------------------------------------------------------
# 状态读写（损坏 / IO 失败一律静默降级）
# --------------------------------------------------------------------------
def _cap_text(text: object, limit: int = MAX_NOTES_CHARS) -> str:
    """去首尾空白并把超长文本截到 ``limit`` 字符以内（截断时补省略号）。"""
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    if limit <= 1:
        return value[:limit]
    return value[: limit - 1].rstrip() + "…"


def _empty_state() -> dict:
    return {"last_version": "", "pending": None}


def _clean_pending(raw: object) -> dict | None:
    """校验 / 规范化 pending 记录；形状不对或版本为空时视为没有。"""
    if not isinstance(raw, dict):
        return None
    version = normalize_version(raw.get("version"))[:_MAX_VERSION_CHARS]
    if not version:
        return None
    notes = raw.get("notes")
    published = raw.get("published_at")
    source = raw.get("source")
    recorded = raw.get("recorded_at")
    # bool 是 int 的子类：显式排除，避免 true/false 被当成时间戳
    if isinstance(recorded, bool) or not isinstance(recorded, (int, float)):
        recorded = 0.0
    return {
        "version": version,
        "notes": _cap_text(notes if isinstance(notes, str) else ""),
        "published_at": str(published)[:_MAX_META_CHARS] if isinstance(published, str) else "",
        "source": (
            str(source).strip()[:_MAX_SOURCE_CHARS]
            if isinstance(source, str) and source.strip()
            else "release"
        ),
        "recorded_at": float(recorded),
    }


def _read_state(path: Path) -> dict:
    """读状态文件；缺失、损坏、类型不对都返回空状态，绝不抛异常。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 损坏 / 不存在 / 无权限都按无状态处理
        return _empty_state()
    if not isinstance(data, dict):
        return _empty_state()
    last = data.get("last_version")
    return {
        "last_version": normalize_version(last)[:_MAX_VERSION_CHARS] if isinstance(last, str) else "",
        "pending": _clean_pending(data.get("pending")),
    }


def _payload(last_version: str, pending: dict | None) -> dict:
    record = None
    if pending is not None:
        record = {
            "version": pending.get("version", ""),
            "notes": pending.get("notes", ""),
            "published_at": pending.get("published_at", ""),
            "source": pending.get("source", "release"),
            "recorded_at": pending.get("recorded_at", 0.0),
        }
    return {"schema": STATE_SCHEMA, "last_version": last_version, "pending": record}


def _write_state(path: Path, last_version: str, pending: dict | None) -> bool:
    """原子写状态文件：同目录临时文件 + fsync + ``os.replace``。

    失败（磁盘满、无权限等）只记日志并返回 False，绝不把异常抛给启动流程；
    失败时清掉临时文件，不留下半个 JSON。
    """
    tmp_name = ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(_payload(last_version, pending), ensure_ascii=False, indent=2))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        return True
    except Exception as exc:  # noqa: BLE001 - 写状态失败不影响更新提示与启动
        log.warning("写入更新提示状态失败：%s", exc)
        try:
            if tmp_name:
                Path(tmp_name).unlink(missing_ok=True)
        except OSError:
            pass
        return False


# --------------------------------------------------------------------------
# 对外状态 API
# --------------------------------------------------------------------------
def get_last_version(*, state_path: Path | str | None = None) -> str:
    """读取已记录的上次运行版本（没有记录 / 文件损坏时返回空串）。"""
    return _read_state(_resolve_path(state_path))["last_version"]


def set_last_version(version: str, *, state_path: Path | str | None = None) -> None:
    """记录上次运行版本（保留已有的 pending 记录）；写失败只记日志，不抛异常。"""
    path = _resolve_path(state_path)
    state = _read_state(path)
    _write_state(path, normalize_version(version)[:_MAX_VERSION_CHARS], state["pending"])


def record_installed_version(version: str, *, state_path: Path | str | None = None) -> None:
    """记录「当前已安装并运行过的版本」，等价于 :func:`set_last_version`。"""
    set_last_version(version, state_path=state_path)


def get_pending_release(*, state_path: Path | str | None = None) -> dict | None:
    """只读查看待展示的发布说明记录（不消费）；没有则返回 None。"""
    return _read_state(_resolve_path(state_path))["pending"]


def record_pending_release(
    version: str,
    notes: str,
    *,
    published_at: str = "",
    source: str = "release",
    state_path: Path | str | None = None,
) -> None:
    """记下「安装完这个版本后要展示的发布说明」。

    由更新器 / 界面在下载并安装更新时调用（``notes`` 一般取
    :attr:`ReleaseInfo.notes`）：``version`` 与 ``notes`` 会去空白、版本去 ``v``
    前缀，说明截到 :data:`MAX_NOTES_CHARS` 以内；写状态文件是原子的。不修改
    ``last_version``。版本号为空时不记录；写失败只记日志，不抛异常。
    """
    normalized = normalize_version(version)[:_MAX_VERSION_CHARS]
    if not normalized:
        log.warning("忽略空版本号的更新说明记录")
        return
    path = _resolve_path(state_path)
    state = _read_state(path)
    state["pending"] = {
        "version": normalized,
        "notes": _cap_text(notes if isinstance(notes, str) else str(notes or "")),
        "published_at": str(published_at or "")[:_MAX_META_CHARS],
        "source": (str(source or "").strip() or "release")[:_MAX_SOURCE_CHARS],
        "recorded_at": time.time(),
    }
    _write_state(path, state["last_version"], state["pending"])


# --------------------------------------------------------------------------
# 随包 CHANGELOG
# --------------------------------------------------------------------------
def _changelog_candidates() -> list[Path]:
    """随包 CHANGELOG.md 的候选位置：打包后的 _MEIPASS 优先，其次源码项目根目录。"""
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(str(meipass)) / CHANGELOG_FILENAME)
    try:
        # 源码运行：app/whats_new.py 的上一级即项目根目录
        candidates.append(Path(__file__).resolve().parents[1] / CHANGELOG_FILENAME)
    except Exception:  # noqa: BLE001 - __file__ 异常时只是少一个候选
        pass
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.extend(
            [exe_dir / CHANGELOG_FILENAME, exe_dir / "_internal" / CHANGELOG_FILENAME]
        )
    unique: list[Path] = []
    for candidate in candidates:
        if candidate not in unique:
            unique.append(candidate)
    return unique


def read_changelog_text(changelog_path: Path | str | None = None) -> str:
    """读取 CHANGELOG 文本；显式给了 ``changelog_path`` 就只读它，否则找随包文件。

    找不到 / 读不了 / 为空时返回空串，不抛异常。
    """
    try:
        if changelog_path is not None:
            path = Path(changelog_path)
            if not path.is_file():
                return ""
            return path.read_text(encoding="utf-8-sig", errors="replace")
        for path in _changelog_candidates():
            try:
                if not path.is_file():
                    continue
                text = path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            if text.strip():
                return text
    except Exception:  # noqa: BLE001 - 路径异常等一律当作没有更新日志
        return ""
    return ""


def changelog_section(
    version: str,
    text: str | None = None,
    *,
    changelog_path: Path | str | None = None,
) -> str:
    """取出 CHANGELOG 中某个版本的 ``## [x.y.z]`` 小节正文（去掉标题行，截到 20000 字）。

    - ``text`` 为 None 时从随包 ``CHANGELOG.md`` 读取（``_MEIPASS`` → 项目根目录）；
      也可用 ``changelog_path`` 指定文件，或直接传入 ``text``；
    - 小节从匹配的二级标题（``## [1.8.0] - 日期`` / ``## 1.8.0``）之后开始，到下一个
      一 / 二级标题为止；``###`` 小标题和 ``-`` 列表原样保留（是 Markdown，界面可用
      ``QTextBrowser.setMarkdown`` 渲染）；
    - 版本比较忽略 ``v`` 前缀 / ``1.8`` 与 ``1.8.0`` 的写法差异；预发布后缀不同不算
      同一版本（``1.8.0-beta.1`` ≠ ``1.8.0``）；
    - 找不到文件或没有该版本小节时返回空串，不抛异常。
    """
    target = normalize_version(version)
    if not target:
        return ""
    if text is None:
        text = read_changelog_text(changelog_path)
    if not isinstance(text, str) or not text:
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    collected: list[str] = []
    inside = False
    for line in lines:
        if inside:
            if _ANY_HEADING_RE.match(line):
                break
            collected.append(line)
            continue
        heading = _SECTION_HEADING_RE.match(line)
        if heading is None:
            continue
        candidate = heading.group(1) or heading.group(2) or ""
        if _same_version(candidate, target):
            inside = True
    body = "\n".join(collected).strip()
    return _cap_text(body) if body else ""


# --------------------------------------------------------------------------
# 启动时消费
# --------------------------------------------------------------------------
def _generic_notes(version: str) -> str:
    return _GENERIC_NOTE.format(version=version)


def _fallback_notes(version: str, changelog_path: Path | str | None) -> str:
    """没有 Release 说明时的回退：随包 CHANGELOG 对应小节，再没有就给通用提示。"""
    try:
        notes = changelog_section(version, changelog_path=changelog_path)
    except Exception:  # noqa: BLE001 - 回退失败不影响提示
        notes = ""
    return notes or _generic_notes(version)


def _make_item(version: str, notes: str) -> dict:
    return {
        "version": version,
        "notes": _cap_text(notes) or _generic_notes(version),
        "title": f"已更新到 v{version}",
    }


def consume_whats_new(
    current_version: str,
    *,
    first_run: bool = False,
    state_path: Path | str | None = None,
    changelog_path: Path | str | None = None,
) -> dict | None:
    """启动时调用：应展示更新日志则返回 ``{"version", "notes", "title"}``，否则 None。

    规则（按顺序）：

    1. 有 ``pending.version`` 与当前版本相同 → 返回 pending 里的发布说明（说明为空时
       回退 CHANGELOG / 通用提示），并清空 pending；一次性。
    2. 否则若 ``last_version`` 非空且与当前版本不同 → 读取随包 ``CHANGELOG.md`` 中
       当前版本的小节（缺失则用通用提示「已更新到 vX」）；更新 ``last_version``。
    3. 否则若没有任何 ``last_version`` 且 ``first_run=False`` → 视为从还没有本状态
       文件的旧版本升级上来，同样回退当前版本的 CHANGELOG（或通用提示）。
    4. 否则（``last_version`` 与当前相同，或全新安装 ``first_run=True``）→ 返回
       None，只记下 ``last_version``。

    无论返回与否都把 ``last_version`` 记为当前版本（去 ``v`` 前缀），所以同一版本
    再次调用返回 None。pending 与当前版本不一致时：比当前版本旧的 pending 直接
    丢弃；比当前版本新的 pending 保留（例如更新包已下载但替换尚未生效，下次真正
    升到该版本时仍会展示）。

    ``notes`` 是 Markdown 或纯文本，最长 :data:`MAX_NOTES_CHARS` 字符；``title`` 形如
    「已更新到 v1.8.0」。状态文件损坏按空状态处理；全部读写异常都不会抛出。
    """
    version = normalize_version(current_version)[:_MAX_VERSION_CHARS]
    if not version:
        return None
    path = _resolve_path(state_path)
    state = _read_state(path)
    last = state["last_version"]
    pending = state["pending"]
    item: dict | None = None

    if pending is not None and _same_version(pending.get("version"), version):
        notes = pending.get("notes") or ""
        if not notes:
            notes = _fallback_notes(version, changelog_path)
        item = _make_item(version, notes)
        pending = None
    else:
        if pending is not None:
            # 版本号里只有解析得出的数字部分可比；解析不了的 pending 视为过期
            try:
                stale = _version_key(pending.get("version", "")) < _version_key(version)
            except Exception:  # noqa: BLE001
                stale = True
            if stale:
                pending = None
        if last:
            if not _same_version(last, version):
                item = _make_item(version, _fallback_notes(version, changelog_path))
        elif not first_run:
            # 状态里没有 last_version（首次引入 / 文件损坏）且不是全新安装：按升级处理
            item = _make_item(version, _fallback_notes(version, changelog_path))
    _write_state(path, version, pending)
    return item


if __name__ == "__main__":  # pragma: no cover - 手工查看当前状态用
    import pprint

    pprint.pprint(_read_state(default_state_path()))
