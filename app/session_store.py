"""同传会话历史：数据模型 + 本地 JSON 存储（纯标准库，不依赖 Qt）。

约定
----
- 每个会话一个 UTF-8 JSON 文件：``<history_dir>/<id>.json``，顶层带 ``schema`` 版本号。
- 写入是原子的：先在**同目录**写 ``.<id>.<随机>.tmp``，``flush`` + ``fsync`` 后用
  ``os.replace`` 覆盖目标；中途失败不会留下半个文件或临时文件。
- 损坏的文件不会让程序崩溃：``list()`` 跳过，``load()`` 返回 ``None``，``save()`` 可覆盖。
- 会话 id 会用作文件名：非法字符（``<>:"/\\|?*`` 与控制字符）替换为 ``_``；
  正常的 ``YYYYMMDD-HHMMSS-<mode>`` 形式不受影响。空 id 抛 ``ValueError``。
- ``TranscriptEntry.ts`` 是 Unix epoch 秒（``time.time()``），与界面显示的
  ``HH:MM:SS`` 字符串无关；请勿从显示文本反推时间戳。

典型用法（UI 侧）::

    store = SessionStore()
    session = store.new_session("live")        # id 同秒唯一，如 20261218-173512-live
    session.entries.append(TranscriptEntry(ts=time.time(), src="Hello", dst="你好", latency=0.42))
    session.ended_at = time.time()
    store.save(session)
    store.prune(20)                            # 只保留最新 20 条历史
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app import config

#: 历史文件 schema 版本（写入 ``Session.to_dict()["schema"]``；读取时高于本版本的视为不兼容）
SCHEMA_VERSION = 1
#: 历史记录在 ``app.config.CONFIG_DIR`` 下的子目录名
HISTORY_SUBDIR = "history"

_JSON_SUFFIX = ".json"
_ILLEGAL_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_STEMS = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


# --------------------------------------------------------------------------- #
# 取值兜底（容忍旧版本/字段缺失；类型明显错误时抛 ValueError 供上层判为损坏）
# --------------------------------------------------------------------------- #
def _coerce_float(value: Any, default: float) -> float:
    if value is None:
        return float(default)
    if isinstance(value, bool):
        raise ValueError(f"期望数值，得到 bool: {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"期望数值，得到 {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"数值必须是有限数: {value!r}")
    return number


def _coerce_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    raise ValueError(f"期望字符串，得到 {type(value).__name__}: {value!r}")


# --------------------------------------------------------------------------- #
# 数据模型
# --------------------------------------------------------------------------- #
@dataclass
class TranscriptEntry:
    """一条字幕/翻译记录。

    Attributes:
        ts: 该行出现时的 Unix epoch 秒（``time.time()``）。
        src: 原文。
        dst: 译文。
        latency: 该行翻译耗时（秒），仅作记录。
        kind: ``"live"``（实时同传）或 ``"screen"``（屏幕翻译）。
    """

    ts: float
    src: str
    dst: str
    latency: float = 0.0
    kind: str = "live"

    def to_dict(self) -> dict:
        """转为可 JSON 序列化的 dict（字段固定：ts/src/dst/latency/kind）。"""
        return {
            "ts": float(self.ts),
            "src": "" if self.src is None else str(self.src),
            "dst": "" if self.dst is None else str(self.dst),
            "latency": float(self.latency or 0.0),
            "kind": str(self.kind or "live"),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "TranscriptEntry":
        """从 dict 还原；缺失的可选字段用默认值，类型错误抛 ``ValueError``。"""
        if not isinstance(d, dict):
            raise ValueError(f"记录必须是 dict，得到 {type(d).__name__}")
        kind = d.get("kind", "live")
        if kind is None or kind == "":
            kind = "live"
        if not isinstance(kind, str):
            raise ValueError(f"kind 必须是字符串: {kind!r}")
        latency = _coerce_float(d.get("latency"), 0.0)
        return cls(
            ts=_coerce_float(d.get("ts"), 0.0),
            src=_coerce_str(d.get("src"), ""),
            dst=_coerce_str(d.get("dst"), ""),
            latency=latency if latency >= 0.0 else 0.0,
            kind=kind,
        )


def _format_duration(seconds: float) -> str:
    """把秒数格式化为中文时长：``45 秒`` / ``2 分 30 秒`` / ``1 小时 0 分 5 秒``。"""
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        value = 0.0
    if not math.isfinite(value) or value <= 0.0:
        total = 0
    else:
        total = int(round(value))
    if total < 60:
        return f"{total} 秒"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours} 小时 {minutes} 分 {secs} 秒"
    return f"{minutes} 分 {secs} 秒"


@dataclass
class Session:
    """一次同传/屏幕翻译会话。``id`` 可排序，如 ``"20261218-173512-live"``。"""

    id: str
    mode: str  # "live" | "screen"
    started_at: float
    ended_at: float = 0.0  # 0 表示尚未结束
    entries: list[TranscriptEntry] = field(default_factory=list)

    def to_dict(self) -> dict:
        """转为可落盘的 dict（含 ``schema`` 版本号）。"""
        return {
            "schema": SCHEMA_VERSION,
            "id": str(self.id),
            "mode": str(self.mode or "live"),
            "started_at": float(self.started_at),
            "ended_at": max(0.0, float(self.ended_at or 0.0)),
            "entries": [e.to_dict() for e in self.entries],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Session":
        """从 dict 还原。

        缺失 ``schema`` 视为 1；``schema`` 高于 :data:`SCHEMA_VERSION` 或字段类型
        明显不对时抛 ``ValueError``（存储层据此把文件判为损坏/不兼容并跳过）。
        """
        if not isinstance(d, dict):
            raise ValueError(f"会话必须是 dict，得到 {type(d).__name__}")
        schema = d.get("schema", 1)
        if schema is None:
            schema = 1
        if isinstance(schema, bool) or not isinstance(schema, int):
            raise ValueError(f"schema 必须是整数: {schema!r}")
        if schema < 1 or schema > SCHEMA_VERSION:
            raise ValueError(f"不支持的 schema 版本: {schema}")
        session_id = d.get("id")
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError(f"会话缺少有效 id: {session_id!r}")
        mode = d.get("mode", "live")
        if not isinstance(mode, str) or not mode:
            mode = "live"
        raw_entries = d.get("entries", [])
        if raw_entries is None:
            raw_entries = []
        if not isinstance(raw_entries, list):
            raise ValueError(f"entries 必须是 list，得到 {type(raw_entries).__name__}")
        return cls(
            id=session_id,
            mode=mode,
            started_at=_coerce_float(d.get("started_at"), 0.0),
            ended_at=max(0.0, _coerce_float(d.get("ended_at"), 0.0)),
            entries=[TranscriptEntry.from_dict(item) for item in raw_entries],
        )

    @property
    def duration(self) -> float:
        """会话时长（秒，不小于 0）。``ended_at`` 未设置（<=0）时取最后一条记录的时间。"""
        end = float(self.ended_at or 0.0)
        if end <= 0.0:
            try:
                end = max((float(e.ts) for e in self.entries), default=float(self.started_at))
            except (TypeError, ValueError):
                end = float(self.started_at)
        return max(0.0, end - float(self.started_at or 0.0))

    @property
    def summary(self) -> str:
        """一行摘要，如 ``"12 条 · 2 分 30 秒"``（条数 · 时长）。"""
        return f"{len(self.entries)} 条 · {_format_duration(self.duration)}"


# --------------------------------------------------------------------------- #
# 路径 / 文件名
# --------------------------------------------------------------------------- #
def history_dir() -> Path:
    """默认历史目录：``app.config.CONFIG_DIR / "history"``（运行时读取配置，便于测试覆盖）。"""
    return Path(config.CONFIG_DIR) / HISTORY_SUBDIR


def _safe_stem(session_id: str) -> str:
    """把会话 id 转成安全的文件名主干（不含 ``.json``）；空/非法 id 抛 ``ValueError``。"""
    if not isinstance(session_id, str):
        raise ValueError("会话 id 必须是字符串")
    stem = _ILLEGAL_FILENAME.sub("_", session_id).strip()
    while stem.endswith(".") or stem.endswith(" "):
        stem = stem[:-1]
    while stem.startswith("."):
        stem = "_" + stem[1:]
    if not stem:
        raise ValueError("会话 id 不能为空")
    if stem.split(".")[0].upper() in _RESERVED_STEMS:
        stem = "_" + stem
    return stem


def make_session_id(mode: str = "live", ts: float | None = None) -> str:
    """按本地时间生成可排序的会话 id：``YYYYMMDD-HHMMSS-<mode>``，如 ``20261218-173512-live``。"""
    when = time.time() if ts is None else float(ts)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(when))
    tag = re.sub(r"[^0-9A-Za-z_-]+", "-", str(mode or "live")).strip("-") or "live"
    return f"{stamp}-{tag}"


def new_session(mode: str = "live", *, now: float | None = None) -> Session:
    """新建会话对象（不落盘、不查重）。

    同一秒内连续调用可能得到相同 id：要保证唯一请用 :meth:`SessionStore.new_session`；
    即使直接用本函数，:meth:`SessionStore.save` 在发现撞名且并非同一会话时也会自动
    追加 ``-2``、``-3``… 后缀。
    """
    when = time.time() if now is None else float(now)
    return Session(id=make_session_id(mode, when), mode=mode, started_at=when)


# --------------------------------------------------------------------------- #
# 存储
# --------------------------------------------------------------------------- #
class SessionStore:
    """会话历史目录的读写门面。

    Args:
        directory: 历史目录；``None`` 时使用 :func:`history_dir`。目录不存在时
            ``list()`` 返回空、``save()`` 自动创建。
    """

    def __init__(self, directory: Path | str | None = None) -> None:
        if directory is None or str(directory) == "":
            directory = history_dir()
        self.directory: Path = Path(directory)
        self._lock = threading.RLock()
        self._reserved: set[str] = set()

    # ---- 路径辅助 ---------------------------------------------------------
    def path_for(self, session_id: str) -> Path:
        """会话 id 对应的文件路径（不检查是否存在）；空/非法 id 抛 ``ValueError``。"""
        return self.directory / f"{_safe_stem(session_id)}{_JSON_SUFFIX}"

    def _exists(self, session_id: str) -> bool:
        try:
            return self.path_for(session_id).exists()
        except ValueError:
            return False

    @staticmethod
    def _same_session(existing: Session, incoming: Session) -> bool:
        """同一会话的再次保存（更新）→ True；撞名/别名但并非同一会话 → False（需改名避让）。"""
        return (
            existing.id == incoming.id
            and existing.mode == incoming.mode
            and existing.started_at == incoming.started_at
        )

    @staticmethod
    def _read_file(path: Path) -> Session | None:
        """读取单个会话文件；任何损坏/不兼容都返回 ``None``。"""
        try:
            raw = path.read_text(encoding="utf-8-sig")
            data = json.loads(raw)
            return Session.from_dict(data)
        except (OSError, UnicodeDecodeError, ValueError, TypeError, RecursionError):
            return None

    @staticmethod
    def _atomic_write(target: Path, stem: str, blob: bytes) -> None:
        """同目录临时文件 + fsync + os.replace；失败时清理临时文件并原样抛出异常。"""
        directory = target.parent
        fd, tmp_name = tempfile.mkstemp(prefix=f".{stem}.", suffix=".tmp", dir=str(directory))
        tmp_path = Path(tmp_name)
        try:
            try:
                handle = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            with handle:
                handle.write(blob)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except BaseException:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    # ---- 写入 -------------------------------------------------------------
    def save(self, session: Session) -> Path:
        """原子保存会话，返回最终写入的文件路径。

        - 目标 ``<id>.json`` 已存在：若是**同一会话**（同 id、同 mode、同 started_at）
          则覆盖更新；若是**另一会话**（典型：同一秒内启动的第二个会话）则自动把
          ``session.id`` 改为 ``<id>-2``（必要时 ``-3``…）并存到新文件，绝不覆盖旧会话。
        - ``session.id`` 为空/非法时抛 ``ValueError``；写盘失败抛 ``OSError`` 且保留旧文件。
        """
        if not isinstance(session, Session):
            raise TypeError("save() 需要 Session 实例")
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            stem = _safe_stem(session.id)
            target = self.directory / f"{stem}{_JSON_SUFFIX}"
            if target.exists():
                existing = self._read_file(target)
                if existing is not None and not self._same_session(existing, session):
                    base = session.id
                    n = 2
                    while True:
                        candidate = f"{base}-{n}"
                        cand_stem = _safe_stem(candidate)
                        cand_target = self.directory / f"{cand_stem}{_JSON_SUFFIX}"
                        if not cand_target.exists():
                            session.id = candidate
                            stem, target = cand_stem, cand_target
                            break
                        n += 1
            payload = json.dumps(session.to_dict(), ensure_ascii=False, indent=2) + "\n"
            self._atomic_write(target, stem, payload.encode("utf-8"))
            self._reserved.add(session.id)
            return target

    def new_session(self, mode: str = "live", *, now: float | None = None) -> Session:
        """新建一个 id 在本实例与磁盘上都未被占用的会话（同秒重复调用依次加 ``-2``、``-3``…）。

        返回的会话尚未落盘；把 ``now`` 同时用作 ``started_at``，方便测试注入固定时间。
        """
        when = time.time() if now is None else float(now)
        base = make_session_id(mode, when)
        with self._lock:
            candidate = base
            n = 2
            while candidate in self._reserved or self._exists(candidate):
                candidate = f"{base}-{n}"
                n += 1
            self._reserved.add(candidate)
        return Session(id=candidate, mode=mode, started_at=when)

    # ---- 读取 -------------------------------------------------------------
    def load(self, session_id: str) -> Session | None:
        """按 id 读取会话（含全部 entries）；不存在、id 非法或文件损坏返回 ``None``。"""
        try:
            path = self.path_for(session_id)
        except ValueError:
            return None
        if not path.is_file():
            return None
        return self._read_file(path)

    def list(self) -> list[Session]:
        """返回全部可读会话（已加载 entries），按 ``started_at`` 降序（最新在前）。

        启动时间相同的会话按 id 降序（同秒内自动加后缀的较新会话排在前面）。
        损坏/不兼容的 ``*.json`` 被跳过；目录不存在时返回 ``[]``。
        """
        try:
            paths = sorted(self.directory.glob(f"*{_JSON_SUFFIX}"))
        except OSError:
            return []
        sessions: list[Session] = []
        for path in paths:
            if path.name.startswith("."):
                continue
            try:
                if not path.is_file():
                    continue
            except OSError:
                continue
            session = self._read_file(path)
            if session is not None:
                sessions.append(session)
        sessions.sort(key=lambda s: (s.started_at, s.id), reverse=True)
        return sessions

    # ---- 删除 / 清理 ------------------------------------------------------
    def delete(self, session_id: str) -> bool:
        """删除会话文件；成功返回 ``True``，不存在/非法 id/删除失败返回 ``False``。"""
        try:
            path = self.path_for(session_id)
        except ValueError:
            return False
        with self._lock:
            try:
                path.unlink()
            except OSError:
                return False
            self._reserved.discard(session_id)
            return True

    def prune(self, keep: int = 20) -> int:
        """只保留最新的 ``keep`` 个会话，删除更旧的，返回实际删除数量。

        ``keep <= 0`` 删除全部可读会话。按 :meth:`list` 的“最新在前”排序；损坏文件
        不计入保留数、也不会被本方法删除。
        """
        try:
            keep_n = max(0, int(keep))
        except (TypeError, ValueError):
            keep_n = 20
        sessions = self.list()
        removed = 0
        for session in sessions[keep_n:]:
            if self.delete(session.id):
                removed += 1
        return removed


def save_session(session: Session, store: SessionStore | None = None) -> Path:
    """用给定（默认新建）的 :class:`SessionStore` 保存会话，返回写入路径。"""
    return (store if store is not None else SessionStore()).save(session)
