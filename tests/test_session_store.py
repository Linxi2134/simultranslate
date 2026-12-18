"""会话历史存储（app.session_store）与导出（app.exporters）的单元测试。

不依赖 Qt / 模型 / 网络 / 真实用户目录：历史目录一律用临时目录，默认目录测试也通过
mock 指向临时目录。所有“可读时间”断言都用本地 datetime 构造时间戳，跨时区可移植。

运行（项目根目录，项目 venv）::

    $env:PYTHONIOENCODING = "utf-8"
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_session_store -v

或直接执行本文件::

    .venv\\Scripts\\python.exe -X utf8 tests\\test_session_store.py
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import exporters, session_store  # noqa: E402
from app.exporters import (  # noqa: E402
    SRT_LAST_CUE_SECONDS,
    SRT_MAX_CUE_SECONDS,
    SRT_MIN_CUE_SECONDS,
    export_transcript,
    srt_timestamp,
    to_json,
    to_markdown,
    to_srt,
    to_txt,
)
from app.session_store import (  # noqa: E402
    HISTORY_SUBDIR,
    SCHEMA_VERSION,
    Session,
    SessionStore,
    TranscriptEntry,
    history_dir,
    make_session_id,
    new_session,
    save_session,
)


def local_ts(year: int, month: int, day: int, hour: int, minute: int, second: int, ms: int = 0) -> float:
    """本地时间 → epoch 秒（ms 为毫秒）。用本地 datetime 构造，测试不依赖运行机器时区。"""
    return datetime(year, month, day, hour, minute, second, ms * 1000).timestamp()


#: 固定“墙上时间”：本地 2026-12-18 17:35:12.345（毫秒部分用来验证 SRT 毫秒与 TXT 截断）
T0 = local_ts(2026, 12, 18, 17, 35, 12, 345)

_TIMING_RE = re.compile(
    r"^(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})$"
)


def _parse_srt(text: str) -> list[dict]:
    """把 SRT 文本拆成 [{index, start, end, lines}]；start/end 为当天的毫秒数（不跨午夜的用例）。"""
    if text == "":
        return []
    assert text.endswith("\n") and not text.endswith("\n\n"), repr(text[-30:])
    cues = []
    for block in text[:-1].split("\n\n"):
        lines = block.split("\n")
        assert len(lines) >= 3, repr(block)
        index = int(lines[0])
        match = _TIMING_RE.match(lines[1])
        assert match is not None, repr(lines[1])
        g = [int(x) for x in match.groups()]
        start = ((g[0] * 60 + g[1]) * 60 + g[2]) * 1000 + g[3]
        end = ((g[4] * 60 + g[5]) * 60 + g[6]) * 1000 + g[7]
        cues.append({"index": index, "start": start, "end": end, "lines": lines[2:]})
    return cues


def _ms_of_day(ts: float) -> int:
    """srt_timestamp(ts) 对应的当天毫秒数（仅用于白天时段断言）。"""
    g = [int(x) for x in re.findall(r"\d+", srt_timestamp(ts))]
    return ((g[0] * 60 + g[1]) * 60 + g[2]) * 1000 + g[3]


# =========================================================================== #
# 会话历史存储
# =========================================================================== #
class SessionStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="simultrans-test-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dir = self.root / "history"
        self.store = SessionStore(self.dir)

    # ---- 辅助 -------------------------------------------------------------
    def _session(self, sid: str, started: float, *, ended: float = 0.0, entries=None, mode: str = "live") -> Session:
        return Session(id=sid, mode=mode, started_at=started, ended_at=ended, entries=list(entries or []))

    def _entry(self, ts: float, src: str = "Hello", dst: str = "你好", kind: str = "live", latency: float = 0.0) -> TranscriptEntry:
        return TranscriptEntry(ts=ts, src=src, dst=dst, latency=latency, kind=kind)

    # ---- 数据模型 ---------------------------------------------------------
    def test_entry_roundtrip_defaults_and_validation(self) -> None:
        entry = TranscriptEntry(ts=T0, src="Hello", dst="你好", latency=0.42, kind="screen")
        self.assertEqual(
            entry.to_dict(),
            {"ts": T0, "src": "Hello", "dst": "你好", "latency": 0.42, "kind": "screen"},
        )
        self.assertEqual(TranscriptEntry.from_dict(entry.to_dict()), entry)
        self.assertEqual(TranscriptEntry.from_dict(entry.to_dict()).to_dict(), entry.to_dict())

        # 缺失可选字段 → 默认 latency=0.0 / kind="live"；int ts 归一为 float
        minimal = TranscriptEntry.from_dict({"ts": 5, "src": "a", "dst": "b"})
        self.assertEqual(minimal, TranscriptEntry(5.0, "a", "b", 0.0, "live"))
        self.assertIsInstance(minimal.ts, float)
        self.assertEqual(TranscriptEntry.from_dict({"ts": 5, "src": "a", "dst": "b", "kind": None}).kind, "live")
        self.assertEqual(TranscriptEntry.from_dict({"ts": 5, "src": "a", "dst": "b", "latency": -3}).latency, 0.0)

        for bad in (
            ["not", "a", "dict"],
            "text",
            None,
            {"ts": "abc", "src": "", "dst": ""},
            {"ts": float("nan"), "src": "", "dst": ""},
            {"ts": float("inf"), "src": "", "dst": ""},
            {"ts": True, "src": "", "dst": ""},
            {"ts": 1.0, "src": 123, "dst": ""},
            {"ts": 1.0, "src": "", "dst": ["x"]},
            {"ts": 1.0, "src": "", "dst": "", "kind": 7},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    TranscriptEntry.from_dict(bad)  # type: ignore[arg-type]

    def test_session_roundtrip_and_summary(self) -> None:
        entries = [self._entry(1000.0 + i, f"src{i}", f"译{i}", latency=0.1 * i) for i in range(12)]
        session = Session(id="20261218-173512-live", mode="live", started_at=1000.0, ended_at=1150.0, entries=entries)
        self.assertEqual(session.summary, "12 条 · 2 分 30 秒")
        self.assertEqual(session.duration, 150.0)

        data = session.to_dict()
        self.assertEqual(data["schema"], SCHEMA_VERSION)
        self.assertEqual(
            list(data.keys()), ["schema", "id", "mode", "started_at", "ended_at", "entries"]
        )
        self.assertEqual(data["entries"][3], entries[3].to_dict())
        restored = Session.from_dict(data)
        self.assertEqual(restored, session)
        self.assertEqual(restored.summary, "12 条 · 2 分 30 秒")
        # 缺省 schema 视为 1；缺省 ended_at / entries 用默认值
        self.assertEqual(
            Session.from_dict({"id": "old", "mode": "screen", "started_at": 10}),
            Session(id="old", mode="screen", started_at=10.0, ended_at=0.0, entries=[]),
        )

        # summary：条数 · 时长（四舍五入到秒）
        cases = [
            (Session("a", "live", 1000.0, 1045.0), "0 条 · 45 秒"),
            (Session("a", "live", 1000.0, 1044.6), "0 条 · 45 秒"),
            (Session("a", "live", 1000.0, 1000.4), "0 条 · 0 秒"),
            (Session("a", "live", 1000.0, 1000.6), "0 条 · 1 秒"),
            (Session("a", "live", 1000.0, 1059.4), "0 条 · 59 秒"),
            (Session("a", "live", 1000.0, 1060.0), "0 条 · 1 分 0 秒"),
            (Session("a", "live", 1000.0, 1000.0 + 3661.0), "0 条 · 1 小时 1 分 1 秒"),
            (Session("a", "live", 1000.0, 1000.0 + 3600.0), "0 条 · 1 小时 0 分 0 秒"),
            (Session("a", "live", 1000.0, 900.0), "0 条 · 0 秒"),  # ended < started → 0
        ]
        for item, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(item.summary, expected)

        # ended_at 未设置（<=0）→ 用最后一条记录的时间兜底
        running = Session("b", "live", 1000.0, 0.0, [self._entry(1060.0), self._entry(1125.0)])
        self.assertEqual(running.duration, 125.0)
        self.assertEqual(running.summary, "2 条 · 2 分 5 秒")
        self.assertEqual(Session("c", "live", 1000.0).summary, "0 条 · 0 秒")

        # 非法/不兼容内容
        for bad in (
            ["not", "a", "dict"],
            None,
            {"schema": SCHEMA_VERSION + 1, "id": "future", "mode": "live", "started_at": 1.0, "entries": []},
            {"schema": 0, "id": "zero", "mode": "live", "started_at": 1.0, "entries": []},
            {"schema": "1", "id": "str", "mode": "live", "started_at": 1.0, "entries": []},
            {"schema": True, "id": "bool", "mode": "live", "started_at": 1.0, "entries": []},
            {"schema": SCHEMA_VERSION, "mode": "live", "started_at": 1.0, "entries": []},  # 缺 id
            {"schema": SCHEMA_VERSION, "id": "   ", "mode": "live", "started_at": 1.0, "entries": []},
            {"schema": SCHEMA_VERSION, "id": "x", "mode": "live", "started_at": 1.0, "entries": "oops"},
            {"schema": SCHEMA_VERSION, "id": "x", "mode": "live", "started_at": "yesterday", "entries": []},
            {"schema": SCHEMA_VERSION, "id": "x", "mode": "live", "started_at": 1.0, "entries": [{"ts": "abc"}]},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    Session.from_dict(bad)  # type: ignore[arg-type]

    # ---- 保存 / 读取 ------------------------------------------------------
    def test_save_load_roundtrip_utf8_schema_and_copy(self) -> None:
        entries = [
            self._entry(T0, "Hello, 世界！", "你好，世界！", latency=0.32),
            self._entry(T0 + 2.0, 'He said "hi" & left', "他说“嗨”然后离开了", latency=0.5),
            self._entry(T0 + 5.5, "Screen text", "屏幕文字", kind="screen", latency=0.21),
            self._entry(T0 + 8.0, "line1\nline2", "第一行\n第二行"),
        ]
        session = Session(
            id="20261218-173512-live", mode="live", started_at=T0, ended_at=T0 + 150.25, entries=entries
        )
        self.assertFalse(self.dir.exists(), "构造 store 不应创建目录")
        path = self.store.save(session)
        self.assertEqual(path, self.dir / "20261218-173512-live.json")
        self.assertTrue(path.is_file())

        raw = path.read_text(encoding="utf-8")
        self.assertIn("你好，世界！", raw, "文件应为未转义的 UTF-8 中文")
        self.assertIn("屏幕文字", raw)
        self.assertNotIn("\\u4f60", raw)
        data = json.loads(raw)
        self.assertEqual(data["schema"], SCHEMA_VERSION)
        self.assertEqual(set(data), {"schema", "id", "mode", "started_at", "ended_at", "entries"})
        self.assertEqual(data["entries"], [e.to_dict() for e in entries])

        loaded = self.store.load(session.id)
        self.assertEqual(loaded, session)
        # 新实例（无内存状态）也能读回
        self.assertEqual(SessionStore(self.dir).load(session.id), session)

        # 返回的是独立副本：改写 loaded 不影响磁盘上的记录
        assert loaded is not None
        loaded.entries[0].src = "changed"
        loaded.entries.append(self._entry(T0 + 99))
        again = self.store.load(session.id)
        assert again is not None
        self.assertEqual([e.src for e in again.entries], [e.src for e in entries])
        self.assertEqual(len(again.entries), len(entries))

        # 第二个会话（不同 mode）同目录共存
        other = Session(id="20261218-174000-screen", mode="screen", started_at=T0 + 300, ended_at=T0 + 360, entries=[self._entry(T0 + 310, kind="screen")])
        other_path = self.store.save(other)
        self.assertEqual(other_path.name, "20261218-174000-screen.json")
        self.assertEqual(self.store.load(other.id), other)
        self.assertEqual(len(self.store.list()), 2)

        # load：不存在 / 非法 id → None
        self.assertIsNone(self.store.load("does-not-exist"))
        self.assertIsNone(self.store.load(""))
        self.assertIsNone(self.store.load("   "))
        self.assertIsNone(self.store.load(".."))
        empty_store = SessionStore(self.root / "missing-dir")
        self.assertIsNone(empty_store.load("anything"))

    def test_default_directory_uses_config_history_dir(self) -> None:
        cfg = self.root / "cfg"
        with mock.patch.object(session_store.config, "CONFIG_DIR", cfg):
            self.assertEqual(history_dir(), cfg / HISTORY_SUBDIR)
            default_store = SessionStore()
            self.assertEqual(default_store.directory, cfg / "history")
            self.assertFalse(cfg.exists(), "仅构造 SessionStore 不应创建目录")

            session = default_store.new_session("screen", now=local_ts(2026, 12, 18, 17, 35, 12))
            self.assertEqual(session.id, "20261218-173512-screen")
            path = save_session(session)  # 默认 store → history_dir()
            self.assertEqual(path, cfg / "history" / "20261218-173512-screen.json")
            self.assertTrue(path.is_file())
            self.assertEqual(SessionStore().load(session.id), session)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["schema"], SCHEMA_VERSION)
            # 显式传 store
            second = default_store.new_session("live", now=local_ts(2026, 12, 18, 17, 35, 12))
            explicit = save_session(second, default_store)
            self.assertEqual(explicit.parent, cfg / "history")
            self.assertEqual(len(SessionStore().list()), 2)
        # 用户真实配置目录未被测试触碰（退出 patch 后 history_dir 恢复指向真实位置）
        self.assertEqual(history_dir(), Path(session_store.config.CONFIG_DIR) / HISTORY_SUBDIR)

    def test_list_newest_first_with_entries(self) -> None:
        self.assertEqual(self.store.list(), [], "目录不存在时返回 []")
        self.assertFalse(self.dir.exists())

        old = self._session("20261218-170000-live", T0 - 300, ended=T0 - 200, entries=[self._entry(T0 - 290, "old", "旧")])
        newest = self._session("20261218-173512-live", T0, ended=T0 + 100, entries=[self._entry(T0, "new1", "新1"), self._entry(T0 + 1, "new2", "新2")])
        middle = self._session("20261218-172000-screen", T0 - 100, ended=T0, entries=[self._entry(T0 - 90, "mid", "中")], mode="screen")
        # 故意乱序保存
        for item in (middle, old, newest):
            self.store.save(item)

        listed = self.store.list()
        self.assertEqual([s.id for s in listed], [newest.id, middle.id, old.id])
        self.assertEqual([len(s.entries) for s in listed], [2, 1, 1])
        self.assertEqual(listed, [newest, middle, old])
        self.assertEqual(listed[0].summary, "2 条 · 1 分 40 秒")
        self.assertEqual(listed[1].mode, "screen")

        # 启动时间相同的会话按 id 降序（同秒后缀 “…-2” 较新，排在前面）
        tie_a = self._session("20261218-180000-live", T0 + 500)
        tie_b = self._session("20261218-180000-live-2", T0 + 500)
        self.store.save(tie_a)
        self.store.save(tie_b)
        ids = [s.id for s in self.store.list()]
        self.assertEqual(ids[:2], [tie_b.id, tie_a.id])
        self.assertEqual(len(ids), 5)

        # 非 .json 文件与子目录被忽略
        (self.dir / "notes.txt").write_text("ignore me", encoding="utf-8")
        (self.dir / "folder.json").mkdir()
        self.assertEqual(len(self.store.list()), 5)

    def test_delete(self) -> None:
        first = self._session("20261218-170000-live", T0 - 100, entries=[self._entry(T0 - 90)])
        second = self._session("20261218-173512-live", T0, entries=[self._entry(T0)])
        path_first = self.store.save(first)
        self.store.save(second)

        self.assertTrue(self.store.delete(first.id))
        self.assertFalse(path_first.exists())
        self.assertIsNone(self.store.load(first.id))
        self.assertEqual([s.id for s in self.store.list()], [second.id])
        self.assertFalse(self.store.delete(first.id), "重复删除返回 False")
        self.assertFalse(self.store.delete("no-such-session"))
        self.assertFalse(self.store.delete(""))
        self.assertFalse(self.store.delete("../escape"))
        self.assertTrue((self.dir / f"{second.id}.json").is_file(), "删除不应影响其他会话")
        # 目录不存在时删除也安全
        self.assertFalse(SessionStore(self.root / "nope").delete("anything"))

    def test_corrupt_files_are_skipped(self) -> None:
        good = self._session("20261218-173512-live", T0, ended=T0 + 9.0, entries=[self._entry(T0, "good", "好的")])
        self.store.save(good)

        good_dict = good.to_dict()
        bad_text = {
            "bad-json.json": "{not valid json",
            "empty.json": "",
            "array.json": "[]",
            "null.json": "null",
            "no-id.json": json.dumps({"mode": "live", "started_at": 1.0, "entries": []}),
            "entries-not-list.json": json.dumps({"id": "x", "started_at": 1.0, "entries": "oops"}),
            "bad-entry.json": json.dumps({"id": "x", "started_at": 1.0, "entries": [{"ts": "not-a-number", "src": "", "dst": ""}]}),
            "bad-started.json": json.dumps({"id": "x", "started_at": "yesterday", "entries": []}),
            "future-schema.json": json.dumps({"schema": SCHEMA_VERSION + 1, "id": "x", "started_at": 1.0, "entries": []}),
            "nan-ts.json": '{"id": "x", "started_at": 1.0, "entries": [{"ts": NaN, "src": "a", "dst": "b"}]}',
            "truncated.json": json.dumps(good_dict)[:60],
        }
        bad_names = list(bad_text)
        for name, body in bad_text.items():
            (self.dir / name).write_text(body, encoding="utf-8")
        (self.dir / "bad-utf8.json").write_bytes(b"\xff\xfe\x00{")
        bad_names.append("bad-utf8.json")

        # load：逐个返回 None，不抛异常
        for name in bad_names:
            with self.subTest(name=name):
                self.assertIsNone(self.store.load(name[: -len(".json")]))

        # list：只返回好文件
        self.assertEqual([s.id for s in self.store.list()], [good.id])

        # 好文件仍可正常保存 / 读取，损坏文件不阻塞新写入
        fresh = self._session("20261218-180000-live", T0 + 60, entries=[self._entry(T0 + 61, "fresh", "新")])
        self.assertIsInstance(self.store.save(fresh), Path)
        self.assertEqual([s.id for s in self.store.list()], [fresh.id, good.id])
        self.assertEqual(self.store.load(good.id), good)

        # prune 只清理可读会话，不触碰损坏文件
        self.assertEqual(self.store.prune(1), 1)
        self.assertEqual([s.id for s in self.store.list()], [fresh.id])
        for name in bad_names:
            self.assertTrue((self.dir / name).exists(), f"损坏文件不应被 prune 删除: {name}")

    def test_atomic_save_leaves_no_tmp_and_keeps_old_file_on_failure(self) -> None:
        entry1 = self._entry(T0, "first", "第一")
        entry2 = self._entry(T0 + 1.0, "second", "第二")
        original = self._session("20261218-173512-live", T0, entries=[entry1])
        target = self.store.save(original)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["20261218-173512-live.json"])

        # 同一会话更新：entries 增长 + ended_at 写入 → 原地覆盖，不留临时文件
        updated = self._session("20261218-173512-live", T0, ended=T0 + 10.0, entries=[entry1, entry2])
        self.assertEqual(self.store.save(updated), target)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["20261218-173512-live.json"])
        self.assertEqual(self.store.load(updated.id), updated)
        # 再保存几个会话也不留 .tmp
        for i in range(3):
            self.store.save(self._session(f"20261218-1735{i:02d}-live", T0 - 100 + i))
        expected_names = [
            "20261218-173500-live.json",
            "20261218-173501-live.json",
            "20261218-173502-live.json",
            "20261218-173512-live.json",
        ]
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), expected_names)
        self.assertFalse(any(p.suffix == ".tmp" for p in self.dir.iterdir()))

        # os.replace 失败：抛出 OSError，旧文件内容保持为上一次成功保存的版本，临时文件被清理
        broken_update = self._session("20261218-173512-live", T0, ended=T0 + 99.0, entries=[entry1, entry2, self._entry(T0 + 2, "third", "第三")])
        with mock.patch.object(session_store.os, "replace", side_effect=OSError("simulated replace failure")):
            with self.assertRaises(OSError):
                self.store.save(broken_update)
        self.assertEqual(self.store.load(updated.id), updated)
        names = sorted(p.name for p in self.dir.iterdir())
        self.assertEqual(names, expected_names)
        self.assertFalse(any(".tmp" in name for name in names))

        # 序列化阶段就失败（记录不是 TranscriptEntry）：同样不破坏旧文件、不留临时文件
        bad = Session(id=updated.id, mode=updated.mode, started_at=updated.started_at, entries=[object()])  # type: ignore[list-item]
        with self.assertRaises(AttributeError):
            self.store.save(bad)
        self.assertEqual(self.store.load(updated.id), updated)
        self.assertFalse(any(".tmp" in p.name for p in self.dir.iterdir()))

    def test_overwrite_existing_corrupt_file_with_same_id(self) -> None:
        sid = "20261218-173512-live"
        self.dir.mkdir(parents=True)
        (self.dir / f"{sid}.json").write_text("{half written", encoding="utf-8")
        session = self._session(sid, T0, entries=[self._entry(T0)])
        path = self.store.save(session)
        self.assertEqual(path.name, f"{sid}.json")
        self.assertEqual(self.store.load(sid), session)
        self.assertEqual([p.name for p in self.dir.iterdir()], [f"{sid}.json"])

    def test_save_rejects_empty_or_unsafe_ids(self) -> None:
        for bad_id in ("", "   ", ".", "..", "...", " . "):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValueError):
                    self.store.save(Session(id=bad_id, mode="live", started_at=T0))
                with self.assertRaises(ValueError):
                    self.store.path_for(bad_id)
        with self.assertRaises(TypeError):
            self.store.save("not a session")  # type: ignore[arg-type]
        self.assertEqual(list(self.dir.iterdir()) if self.dir.exists() else [], [])

    def test_unsafe_ids_are_sanitized_inside_directory(self) -> None:
        weird = Session(id="../evil/..\\escape", mode="live", started_at=T0, entries=[self._entry(T0, "x", "叉")])
        path = self.store.save(weird)
        self.assertEqual(path.parent.resolve(), self.dir.resolve(), "文件必须落在历史目录内")
        self.assertNotIn("/", path.name)
        self.assertNotIn("\\", path.name)
        self.assertTrue(path.name.endswith(".json"))
        self.assertFalse((self.root / "evil").exists())
        self.assertFalse((self.root / "escape.json").exists())
        # 用原始 id 仍能读回 / 列出 / 删除（内部走同一套转义）
        loaded = self.store.load(weird.id)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.id, "../evil/..\\escape")
        self.assertEqual(loaded.entries[0].src, "x")
        self.assertEqual([s.id for s in self.store.list()], [weird.id])
        self.assertTrue(self.store.delete(weird.id))
        self.assertEqual(list(self.dir.iterdir()), [])

        # Windows 保留名与隐藏文件名：加前缀，依然是普通文件
        for sid, expected_name in (("CON", "_CON.json"), (".hidden", "_hidden.json"), ("con.backup", "_con.backup.json")):
            with self.subTest(sid=sid):
                s = self._session(sid, T0)
                p = self.store.save(s)
                self.assertEqual(p.name, expected_name)
                self.assertEqual(self.store.load(sid), s)
                self.assertTrue(self.store.delete(sid))

    def test_same_second_ids_are_unique_and_sorted(self) -> None:
        when = local_ts(2026, 12, 18, 17, 35, 12)
        self.assertEqual(make_session_id("live", when), "20261218-173512-live")
        self.assertEqual(make_session_id("screen", when), "20261218-173512-screen")
        self.assertEqual(make_session_id("live", when), make_session_id("live", when), "纯函数：同一时间戳结果稳定")

        a = self.store.new_session("live", now=when)
        b = self.store.new_session("live", now=when)
        c = self.store.new_session("live", now=when)
        self.assertEqual(a.id, "20261218-173512-live")
        self.assertEqual(b.id, "20261218-173512-live-2")
        self.assertEqual(c.id, "20261218-173512-live-3")
        self.assertTrue(a.id < b.id < c.id, "同秒后缀仍保持可排序")
        self.assertEqual({a.mode, b.mode, c.mode}, {"live"})
        self.assertEqual({a.started_at, b.started_at, c.started_at}, {when})
        self.assertTrue(all(s.ended_at == 0.0 and s.entries == [] for s in (a, b, c)))

        screen = self.store.new_session("screen", now=when)
        self.assertEqual(screen.id, "20261218-173512-screen")
        self.assertNotIn(screen.id, {a.id, b.id, c.id})

        for s, label in ((a, "甲"), (b, "乙"), (c, "丙"), (screen, "屏")):
            s.entries.append(self._entry(when, label, label))
            s.ended_at = when + 5.0
            self.store.save(s)
        self.assertEqual(sorted(s.id for s in self.store.list()), sorted([a.id, b.id, c.id, screen.id]))
        # started_at 完全相同 → 按 id 降序："…-screen" > "…-live-3" > "…-live-2" > "…-live"
        # （真实时钟下 started_at 为浮点秒，通常已能区分先后；这里只要求确定性排序）
        self.assertEqual([s.id for s in self.store.list()], [screen.id, c.id, b.id, a.id])
        self.assertEqual(self.store.load(a.id).entries[0].src, "甲")
        self.assertEqual(self.store.load(b.id).entries[0].src, "乙")
        self.assertEqual(self.store.load(c.id).entries[0].src, "丙")
        self.assertEqual(self.store.load(screen.id).entries[0].src, "屏")

        # 新实例看得见磁盘上已有 id，继续分配不冲突
        d = SessionStore(self.dir).new_session("live", now=when)
        self.assertEqual(d.id, "20261218-173512-live-4")
        # 删除后空出的 id 可复用
        self.assertTrue(self.store.delete(b.id))
        reused = self.store.new_session("live", now=when)
        self.assertEqual(reused.id, "20261218-173512-live-2")
        # 默认 now（真实时钟）：只验证格式
        self.assertRegex(self.store.new_session("screen").id, r"^\d{8}-\d{6}-screen(-\d+)?$")

    def test_module_new_session_basic_shape(self) -> None:
        when = local_ts(2026, 12, 18, 17, 35, 12)
        s = new_session("live", now=when)
        self.assertEqual(s.id, "20261218-173512-live")
        self.assertEqual(s.mode, "live")
        self.assertEqual(s.started_at, when)
        self.assertEqual(s.ended_at, 0.0)
        self.assertEqual(s.entries, [])
        self.assertEqual(s.summary, "0 条 · 0 秒")
        now_s = new_session()
        self.assertEqual(now_s.mode, "live")
        self.assertRegex(now_s.id, r"^\d{8}-\d{6}-live$")
        self.assertLessEqual(abs(now_s.started_at - time.time()), 5.0)

    def test_collision_with_different_session_renames_instead_of_overwriting(self) -> None:
        store = SessionStore(self.root / "collision")
        when = local_ts(2026, 12, 18, 17, 35, 12)
        base = "20261218-173512-live"

        # 手工构造的同名会话（同一秒内启动，started_at 相差 0.1s）→ 第二个自动改名
        first = Session(id=base, mode="live", started_at=when + 0.1, entries=[self._entry(when + 0.2, "first", "第一")])
        second = Session(id=base, mode="live", started_at=when + 0.2, entries=[self._entry(when + 0.3, "second", "第二")])
        p1 = store.save(first)
        p2 = store.save(second)
        self.assertEqual(p1.name, f"{base}.json")
        self.assertEqual(first.id, base)
        self.assertEqual(second.id, f"{base}-2", "不同会话撞名应自动加后缀")
        self.assertEqual(p2.name, f"{base}-2.json")
        self.assertNotEqual(p1, p2)
        self.assertEqual(sorted(p.name for p in store.directory.iterdir()), [f"{base}-2.json", f"{base}.json"])
        self.assertEqual([s.id for s in store.list()], [f"{base}-2", base])
        self.assertEqual(store.load(base).entries[0].src, "first")
        self.assertEqual(store.load(f"{base}-2").entries[0].src, "second")

        # 再次保存 second（已改名）→ 仍写回自己的文件，不会又变成 -2-2
        second.entries.append(self._entry(when + 0.4, "second-b", "第二乙"))
        second.ended_at = when + 9.0
        p2_again = store.save(second)
        self.assertEqual(p2_again, p2)
        self.assertEqual(second.id, f"{base}-2")
        self.assertEqual(len(store.list()), 2)
        self.assertEqual(len(store.load(f"{base}-2").entries), 2)
        self.assertEqual(len(store.load(base).entries), 1)

        # 第三个同名会话 → -3
        third = Session(id=base, mode="live", started_at=when + 0.3)
        p3 = store.save(third)
        self.assertEqual(third.id, f"{base}-3")
        self.assertEqual(p3.name, f"{base}-3.json")

        # 同一会话的再次保存（同 id、同 mode、同 started_at）是更新，不产生新文件
        first.entries.append(self._entry(when + 0.5, "first-b", "第一乙"))
        first.ended_at = when + 3.0
        self.assertEqual(store.save(first), p1)
        self.assertEqual(len(store.list()), 3)
        self.assertEqual(len(store.load(base).entries), 2)

        # 另一 store 实例保存同名不同会话也安全（检查磁盘而非仅内存）
        other_store = SessionStore(self.root / "collision")
        fourth = Session(id=base, mode="screen", started_at=when + 0.1)
        self.assertEqual(other_store.save(fourth).name, f"{base}-4.json")
        self.assertEqual(fourth.id, f"{base}-4")
        self.assertEqual(len(store.list()), 4)

    def test_prune_keeps_newest(self) -> None:
        base = local_ts(2026, 12, 18, 17, 0, 0)
        sessions = [self._session(f"20261218-17000{i}-live", base + i * 10.0, ended=base + i * 10.0 + 5.0) for i in range(5)]
        for s in sessions:
            self.store.save(s)

        self.assertEqual(self.store.prune(2), 3)
        self.assertEqual([s.id for s in self.store.list()], [sessions[4].id, sessions[3].id])
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), [f"{sessions[3].id}.json", f"{sessions[4].id}.json"])
        self.assertEqual(self.store.prune(2), 0, "再次清理无变化")
        self.assertEqual(self.store.prune(10), 0, "keep 大于现有数量不删除")
        self.assertEqual(self.store.prune(), 0, "默认 keep=20")

        # 新目录 / 空目录
        self.assertEqual(SessionStore(self.root / "empty-dir").prune(2), 0)
        self.assertEqual(SessionStore(self.root / "empty-dir").prune(0), 0)

        # keep=1 只留最新；keep<=0 全部删除
        self.assertEqual(self.store.prune(1), 1)
        self.assertEqual([s.id for s in self.store.list()], [sessions[4].id])
        extra = self._session("20261218-180000-live", base + 500.0)
        self.store.save(extra)
        self.assertEqual(self.store.prune(0), 2)
        self.assertEqual(self.store.list(), [])
        self.assertEqual(list(self.dir.iterdir()), [])

        # 负数等价于 0；非法 keep 回退默认 20（不删除）
        for s in sessions[:3]:
            self.store.save(s)
        self.assertEqual(self.store.prune(-5), 3)
        self.assertEqual(self.store.list(), [])
        for s in sessions[:3]:
            self.store.save(s)
        self.assertEqual(self.store.prune(keep="oops"), 0)  # type: ignore[arg-type]
        self.assertEqual(len(self.store.list()), 3)

        # 按 started_at 判断新旧（而不是保存顺序 / 文件名）
        older_saved_late = self._session("zzzz-old", base - 100.0)
        self.store.save(older_saved_late)
        self.assertEqual(self.store.prune(3), 1)
        self.assertIsNone(self.store.load("zzzz-old"))
        self.assertEqual(len(self.store.list()), 3)


# =========================================================================== #
# 导出格式
# =========================================================================== #
class ExporterFixtures(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="simultrans-export-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _sample(self) -> list[TranscriptEntry]:
        return [
            TranscriptEntry(ts=T0, src="Hello, world!", dst="你好，世界！", latency=0.32, kind="live"),
            TranscriptEntry(ts=T0 + 2.0, src="Second line", dst="第二行", latency=0.5, kind="live"),
            TranscriptEntry(ts=T0 + 5.5, src="Screen text", dst="屏幕文字", latency=0.21, kind="screen"),
        ]


class SrtTest(ExporterFixtures):
    def test_timestamp_formatting_ms_and_rollover(self) -> None:
        cases = [
            (local_ts(2026, 12, 18, 17, 35, 12, 345), "17:35:12,345"),
            (local_ts(2026, 12, 18, 1, 2, 3, 4), "01:02:03,004"),
            (local_ts(2026, 12, 18, 0, 0, 0, 0), "00:00:00,000"),
            (local_ts(2026, 12, 18, 23, 59, 59, 0), "23:59:59,000"),
            (local_ts(2026, 12, 18, 9, 59, 59, 999), "09:59:59,999"),
            (local_ts(2026, 12, 18, 10, 0, 0, 0), "10:00:00,000"),
            (T0, "17:35:12,345"),
            # 毫秒四舍五入（不是截断）：123.456ms → 123ms；1.6ms → 2ms
            (local_ts(2026, 12, 18, 17, 35, 12, 0) + 0.123456, "17:35:12,123"),
            (local_ts(2026, 12, 18, 17, 35, 12, 1) + 0.0006, "17:35:12,002"),
            # 09:59:59.9996 → 进秒并跨小时
            (local_ts(2026, 12, 18, 9, 59, 59, 999) + 0.0006, "10:00:00,000"),
            # 23:59:59.9996 → 进秒并跨午夜回绕到 00:00:00
            (local_ts(2026, 12, 18, 23, 59, 59, 999) + 0.0006, "00:00:00,000"),
            # 23:59:58.500 → 不跨天
            (local_ts(2026, 12, 18, 23, 59, 58, 500), "23:59:58,500"),
        ]
        for ts, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(srt_timestamp(ts), expected)
                self.assertRegex(srt_timestamp(ts), r"^\d{2}:\d{2}:\d{2},\d{3}$")

        # epoch 0 按本地时区显示（不硬编码时区）；负数/非法值夹到 epoch 0，不抛异常
        lt = time.localtime(0)
        epoch_zero = f"{lt.tm_hour:02d}:{lt.tm_min:02d}:{lt.tm_sec:02d},000"
        self.assertEqual(srt_timestamp(0), epoch_zero)
        self.assertEqual(srt_timestamp(0.0), epoch_zero)
        self.assertEqual(srt_timestamp(-123.5), epoch_zero)
        self.assertEqual(srt_timestamp(float("nan")), epoch_zero)
        self.assertEqual(srt_timestamp("bad"), epoch_zero)  # type: ignore[arg-type]
        self.assertEqual(srt_timestamp(local_ts(2026, 12, 18, 17, 35, 12)), "17:35:12,000")

    def test_full_output_bilingual_and_timing(self) -> None:
        entries = self._sample()
        expected = "\n".join(
            [
                "1",
                "17:35:12,345 --> 17:35:14,345",
                "Hello, world!",
                "你好，世界！",
                "",
                "2",
                "17:35:14,345 --> 17:35:17,845",
                "Second line",
                "第二行",
                "",
                "3",
                "17:35:17,845 --> 17:35:20,845",
                "Screen text",
                "屏幕文字",
            ]
        ) + "\n"
        text = to_srt(entries)
        self.assertEqual(text, expected)
        cues = _parse_srt(text)
        self.assertEqual([c["index"] for c in cues], [1, 2, 3])
        # 第 1 条：到第 2 条的间隔 2.0s（在 0.5~8.0 内）→ 原样；第 2 条：到下一条 3.5s；末条固定 +3s
        self.assertEqual(cues[0]["end"] - cues[0]["start"], 2000)
        self.assertEqual(cues[1]["end"] - cues[1]["start"], 3500)
        self.assertEqual(cues[2]["end"] - cues[2]["start"], 3000)
        self.assertEqual(cues[0]["start"], _ms_of_day(T0))
        self.assertEqual(cues[0]["end"], cues[1]["start"])
        self.assertEqual(cues[1]["end"], cues[2]["start"])
        self.assertEqual(SRT_MIN_CUE_SECONDS, 0.5)
        self.assertEqual(SRT_MAX_CUE_SECONDS, 8.0)
        self.assertEqual(SRT_LAST_CUE_SECONDS, 3.0)

    def test_translation_only_and_text_sanitizing(self) -> None:
        entries = self._sample()
        text = to_srt(entries, bilingual=False)
        cues = _parse_srt(text)
        self.assertEqual([c["lines"] for c in cues], [["你好，世界！"], ["第二行"], ["屏幕文字"]])
        self.assertNotIn("Hello", text)
        # 时间轴不因 bilingual 改变
        self.assertEqual([(c["start"], c["end"]) for c in cues], [(c["start"], c["end"]) for c in _parse_srt(to_srt(entries))])

        tricky = [
            TranscriptEntry(ts=T0, src="Line A\nLine B\r\nLine C", dst="译文一\n译文二"),
            TranscriptEntry(ts=T0 + 1.0, src="  padded  ", dst="  留白  "),
            TranscriptEntry(ts=T0 + 2.0, src="Only source", dst=""),
            TranscriptEntry(ts=T0 + 3.0, src="", dst="Only translation"),
            TranscriptEntry(ts=T0 + 4.0, src=" \n\t ", dst="\r\n"),
            TranscriptEntry(ts=T0 + 5.0, src="a  -->  b", dst="c --> d"),
        ]
        cues = _parse_srt(to_srt(tricky))
        self.assertEqual(len(cues), 6, "每条记录一个字幕块，不合并、不丢弃")
        self.assertEqual(cues[0]["lines"], ["Line A Line B Line C", "译文一 译文二"])
        self.assertEqual(cues[1]["lines"], ["padded", "留白"])
        self.assertEqual(cues[2]["lines"], ["Only source"])
        self.assertEqual(cues[3]["lines"], ["Only translation"])
        self.assertEqual(cues[4]["lines"], ["…"], "原文译文皆空时用占位符，避免空字幕块")
        # 文本内容原样保留（只折叠换行、去首尾空白；"-->" 在文本行里不会破坏时间行解析）
        self.assertEqual(cues[5]["lines"], ["a  -->  b", "c --> d"])
        self.assertEqual([c["index"] for c in cues], [1, 2, 3, 4, 5, 6])
        # 空记录在仅译文模式下同样是占位符
        self.assertEqual(_parse_srt(to_srt(tricky, bilingual=False))[4]["lines"], ["…"])
        self.assertNotIn("\r", to_srt(tricky))

    def test_cue_timing_edge_cases(self) -> None:
        t = local_ts(2026, 12, 18, 10, 0, 0, 0)

        def e(offset: float, label: str = "x") -> TranscriptEntry:
            return TranscriptEntry(ts=t + offset, src=label, dst=label)

        # 间隔过小（0.1s）→ 抬到最短 0.5s
        cues = _parse_srt(to_srt([e(0.0, "a"), e(0.1, "b")]))
        self.assertEqual((cues[0]["start"], cues[0]["end"]), (_ms_of_day(t), _ms_of_day(t) + 500))
        self.assertEqual((cues[1]["start"], cues[1]["end"]), (_ms_of_day(t) + 100, _ms_of_day(t) + 100 + 3000))

        # 同一时刻 → 最短 0.5s
        cues = _parse_srt(to_srt([e(0.0, "a"), e(0.0, "b")]))
        self.assertEqual((cues[0]["start"], cues[0]["end"]), (_ms_of_day(t), _ms_of_day(t) + 500))
        self.assertEqual((cues[1]["start"], cues[1]["end"]), (_ms_of_day(t), _ms_of_day(t) + 3000))

        # 时间倒流（下一条比当前早）→ 仍按最短 0.5s，绝不产生 end <= start
        cues = _parse_srt(to_srt([e(0.0, "a"), e(5.0, "b"), e(2.0, "c")]))
        self.assertEqual(cues[0]["end"] - cues[0]["start"], 5000)
        self.assertEqual(cues[1]["start"], _ms_of_day(t) + 5000)
        self.assertEqual(cues[1]["end"] - cues[1]["start"], 500, "下一条时间倒流按最短时长处理")
        self.assertEqual(cues[2]["start"], _ms_of_day(t) + 2000, "开始时间仍取记录自身的 ts")
        self.assertEqual(cues[2]["end"] - cues[2]["start"], 3000, "最后一条固定 +3s")
        self.assertTrue(all(c["end"] > c["start"] for c in cues))

        # 间隔过大（20s）→ 压到最长 8s；恰好 8s / 恰好 0.5s 不缩放
        cues = _parse_srt(to_srt([e(0.0, "a"), e(20.0, "b"), e(28.0, "c"), e(28.5, "d")]))
        self.assertEqual(cues[0]["end"] - cues[0]["start"], 8000)
        self.assertEqual((cues[0]["start"], cues[0]["end"]), (_ms_of_day(t), _ms_of_day(t) + 8000))
        self.assertEqual(cues[1]["end"] - cues[1]["start"], 8000, "恰好 8.0s 保留")
        self.assertEqual(cues[2]["end"] - cues[2]["start"], 500, "恰好 0.5s 保留")
        self.assertEqual(cues[3]["end"] - cues[3]["start"], 3000)

        # 非整数间隔按毫秒精确衔接
        cues = _parse_srt(to_srt([e(0.0, "a"), e(2.345, "b")]))
        self.assertEqual(cues[0]["end"] - cues[0]["start"], 2345)
        self.assertEqual(cues[1]["start"], cues[0]["end"])

        # 末条跨午夜：23:59:59 开始 + 3s → 次日 00:00:02
        late = TranscriptEntry(ts=local_ts(2026, 12, 18, 23, 59, 59), src="last", dst="末条")
        text = to_srt([late])
        self.assertIn("23:59:59,000 --> 00:00:02,000", text)

    def test_kind_filter_and_empty(self) -> None:
        t = local_ts(2026, 12, 18, 10, 0, 0, 0)
        entries = [
            TranscriptEntry(ts=t, src="live-1", dst="直1", kind="live"),
            TranscriptEntry(ts=t + 1.0, src="screen-1", dst="屏1", kind="screen"),
            TranscriptEntry(ts=t + 20.0, src="live-2", dst="直2", kind="live"),
        ]
        live = _parse_srt(to_srt(entries, kind="live"))
        self.assertEqual([c["lines"] for c in live], [["live-1", "直1"], ["live-2", "直2"]])
        # 筛选后才计算“下一条”：live-1 的下一条是 20s 后的 live-2 → 压到最长 8s
        self.assertEqual((live[0]["end"] - live[0]["start"]), 8000)
        self.assertEqual(live[1]["start"], _ms_of_day(t) + 20000)
        self.assertEqual(live[1]["end"] - live[1]["start"], 3000)

        screen = _parse_srt(to_srt(entries, kind="screen"))
        self.assertEqual([c["lines"] for c in screen], [["screen-1", "屏1"]])
        self.assertEqual((screen[0]["start"], screen[0]["end"]), (_ms_of_day(t) + 1000, _ms_of_day(t) + 4000), "筛选后它是唯一/末条 → +3s")
        self.assertEqual([c["index"] for c in _parse_srt(to_srt(entries))], [1, 2, 3])

        # 空输入 / 全部被筛掉 / 生成器输入
        self.assertEqual(to_srt([]), "")
        self.assertEqual(to_srt(iter([])), "")
        self.assertEqual(to_srt(entries, kind="nope"), "")
        self.assertEqual(to_srt(self._sample(), bilingual=False)[:1], "1")


class TxtTest(ExporterFixtures):
    def test_full_output_bilingual_and_kind_filter(self) -> None:
        entries = self._sample()
        expected = "\n".join(
            [
                "[17:35:12] Hello, world!",
                "你好，世界！",
                "",
                "[17:35:14] Second line",
                "第二行",
                "",
                "[17:35:17] Screen text",
                "屏幕文字",
            ]
        ) + "\n"
        self.assertEqual(to_txt(entries), expected)
        self.assertNotIn("\r", to_txt(entries))

        self.assertEqual(
            to_txt(entries, bilingual=False),
            "[17:35:12] 你好，世界！\n\n[17:35:14] 第二行\n\n[17:35:17] 屏幕文字\n",
        )
        self.assertEqual(to_txt(entries, kind="screen"), "[17:35:17] Screen text\n屏幕文字\n")
        self.assertEqual(
            to_txt(entries, kind="live", bilingual=False),
            "[17:35:12] 你好，世界！\n\n[17:35:14] 第二行\n",
        )
        self.assertEqual(to_txt(entries, kind="nope"), "")
        self.assertEqual(to_txt(entries, kind="live"), "[17:35:12] Hello, world!\n你好，世界！\n\n[17:35:14] Second line\n第二行\n")

    def test_wall_clock_truncation_rollover_and_multiline(self) -> None:
        # 秒以下截断（.999 仍是原秒）；毫秒不进位
        self.assertEqual(
            to_txt([TranscriptEntry(ts=local_ts(2026, 12, 18, 17, 35, 12, 999), src="s", dst="d")]),
            "[17:35:12] s\nd\n",
        )
        # 09:59:59.999 → 10:00:00 各自正确显示
        self.assertEqual(
            to_txt(
                [
                    TranscriptEntry(ts=local_ts(2026, 12, 18, 9, 59, 59, 999), src="a", dst="甲"),
                    TranscriptEntry(ts=local_ts(2026, 12, 18, 10, 0, 0, 0), src="b", dst="乙"),
                ]
            ),
            "[09:59:59] a\n甲\n\n[10:00:00] b\n乙\n",
        )
        # 内部换行保留为多行块（TXT 不折叠），CRLF/CR 统一为 LF；首尾空白去除
        multiline = [
            TranscriptEntry(ts=local_ts(2026, 12, 18, 10, 0, 0), src="  First line\r\nSecond line\rThird  ", dst="\n第一行\n第二行\n"),
        ]
        self.assertEqual(to_txt(multiline), "[10:00:00] First line\nSecond line\nThird\n第一行\n第二行\n")
        self.assertNotIn("\r", to_txt(multiline))

    def test_empty_fields_and_empty_input(self) -> None:
        t = local_ts(2026, 12, 18, 10, 0, 0)
        only_dst = TranscriptEntry(ts=t, src="", dst="只有译文")
        only_src = TranscriptEntry(ts=t, src="只有原文", dst="")
        both_empty = TranscriptEntry(ts=t, src="  ", dst="\n")
        self.assertEqual(to_txt([only_dst]), "[10:00:00] 只有译文\n")
        self.assertEqual(to_txt([only_dst], bilingual=False), "[10:00:00] 只有译文\n")
        self.assertEqual(to_txt([only_src]), "[10:00:00] 只有原文\n")
        self.assertEqual(to_txt([only_src], bilingual=False), "[10:00:00]\n")
        self.assertEqual(to_txt([both_empty]), "[10:00:00]\n")
        self.assertEqual(to_txt([both_empty], bilingual=False), "[10:00:00]\n")
        self.assertNotIn(" \n", to_txt([both_empty]))
        self.assertEqual(to_txt([]), "")
        self.assertEqual(to_txt(iter([])), "")
        self.assertEqual(to_txt(self._sample(), kind="none"), "")
        # 生成器只消费一次
        self.assertEqual(to_txt(iter(self._sample())), to_txt(self._sample()))


class MarkdownTest(ExporterFixtures):
    NOW = local_ts(2026, 12, 18, 18, 0, 0)

    def test_full_output_structure_and_metadata(self) -> None:
        entries = self._sample()
        expected = "\n".join(
            [
                "# 同传记录",
                "",
                "- 记录条数：3 条",
                "- 生成时间：2026-12-18 18:00:00",
                "",
                "| # | 时间 | 原文 | 译文 |",
                "| ---: | --- | --- | --- |",
                "| 1 | 17:35:12 | Hello, world! | 你好，世界！ |",
                "| 2 | 17:35:14 | Second line | 第二行 |",
                "| 3 | 17:35:17 | Screen text | 屏幕文字 |",
            ]
        ) + "\n"
        md = to_markdown(entries, now=self.NOW)
        self.assertEqual(md, expected)
        self.assertTrue(md.startswith("# 同传记录\n\n"))
        self.assertTrue(md.endswith("|\n"))
        self.assertNotIn("\n\n\n", md)
        # 4 列表格：表头、分隔行、数据行都是 5 个竖线（行首 1 + 列间 3 + 行尾 1）
        table_rows = [line for line in md.splitlines() if line.startswith("|")]
        self.assertEqual(len(table_rows), 5)
        for row in table_rows:
            self.assertEqual(row.count("|"), 5, row)

    def test_translation_only_title_and_default_now(self) -> None:
        entries = self._sample()
        md = to_markdown(entries, bilingual=False, now=self.NOW)
        self.assertIn("| # | 时间 | 译文 |", md)
        self.assertIn("| ---: | --- | --- |", md)
        self.assertNotIn("原文", md)
        self.assertIn("| 1 | 17:35:12 | 你好，世界！ |", md)
        self.assertIn("| 3 | 17:35:17 | 屏幕文字 |", md)
        self.assertNotIn("Hello, world!", md)
        self.assertNotIn("Screen text", md)
        self.assertEqual(len([line for line in md.splitlines() if line.startswith("|")]), 5)

        custom = to_markdown(entries, title="产品会议 · 2026-12-18", now=self.NOW)
        self.assertTrue(custom.startswith("# 产品会议 · 2026-12-18\n\n"))
        self.assertIn("- 记录条数：3 条", custom)

        # now 缺省 = 当前时间
        md_now = to_markdown(entries)
        match = re.search(r"^- 生成时间：(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})$", md_now, re.M)
        self.assertIsNotNone(match, md_now)
        assert match is not None
        generated = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
        self.assertLess(abs((datetime.now() - generated).total_seconds()), 120.0)

    def test_special_characters_are_safe(self) -> None:
        t = local_ts(2026, 12, 18, 10, 0, 0)
        tricky = [
            TranscriptEntry(ts=t, src="a | b", dst="c | d"),
            TranscriptEntry(ts=t + 1.0, src="<script>alert('x')</script>", dst="Tom & Jerry"),
            TranscriptEntry(ts=t + 2.0, src="<b>bold?</b> &lt;already&gt;", dst="中文 & 符号 > 小于 < 大于"),
            TranscriptEntry(ts=t + 3.0, src="path\\to\\file | x", dst="反斜杠 \\ 竖线 |"),
            TranscriptEntry(ts=t + 4.0, src="Line A\r\nLine B\n\nLine C", dst="第一行\n第二行"),
            TranscriptEntry(ts=t + 5.0, src="", dst="只有译文"),
            TranscriptEntry(ts=t + 6.0, src="只有原文", dst=""),
        ]
        md = to_markdown(tricky, now=self.NOW)
        rows = md.splitlines()
        table = [line for line in rows if line.startswith("|")]
        self.assertEqual(len(table), 2 + len(tricky))
        # 每条数据行只能有 5 个“未转义”的列分隔符；转义后的 \| 不算分隔符
        for row in table[2:]:
            unescaped = len(re.findall(r"(?<!\\)\|", row.replace("\\\\", "")))
            self.assertEqual(unescaped, 5, row)

        self.assertIn("| 1 | 10:00:00 | a \\| b | c \\| d |", rows)
        self.assertIn("| 2 | 10:00:01 | &lt;script&gt;alert('x')&lt;/script&gt; | Tom &amp; Jerry |", rows)
        self.assertIn("| 3 | 10:00:02 | &lt;b&gt;bold?&lt;/b&gt; &amp;lt;already&amp;gt; | 中文 &amp; 符号 &gt; 小于 &lt; 大于 |", rows)
        self.assertIn("| 4 | 10:00:03 | path\\\\to\\\\file \\| x | 反斜杠 \\\\ 竖线 \\| |", rows)
        # 内部每个换行都映射为一个 <br>（含空行 → 连续两个 <br>），内容不丢字、不破坏表格行
        self.assertIn("| 5 | 10:00:04 | Line A<br>Line B<br><br>Line C | 第一行<br>第二行 |", rows)
        self.assertIn("| 6 | 10:00:05 |  | 只有译文 |", rows)
        self.assertIn("| 7 | 10:00:06 | 只有原文 |  |", rows)
        # 原文里的原始 HTML 标签不会以未转义形式出现在输出中；多行内容不破坏表格行数
        self.assertNotIn("<script>", md)
        self.assertNotIn("<b>", md)
        self.assertEqual(len(table), 9)
        # 原始换行不会出现在表格数据行里
        for row in table[2:]:
            self.assertNotIn("\r", row)

        # 标题同样转义（& < > 与反斜杠），换行折叠为空格；标题里的竖线无需转义（不在表格内）
        self.assertEqual(to_markdown([], title="A & <B>"), "# A &amp; &lt;B&gt;\n")
        self.assertEqual(to_markdown([], title="第一行\n第二行"), "# 第一行 第二行\n")
        self.assertEqual(to_markdown([], title="a|b"), "# a|b\n")
        self.assertEqual(to_markdown([], title="   "), "# 同传记录\n")
        self.assertEqual(to_markdown([], title=""), "# 同传记录\n")

    def test_kind_filter_and_empty(self) -> None:
        entries = self._sample()
        screen = to_markdown(entries, kind="screen", now=self.NOW)
        self.assertIn("- 记录条数：1 条", screen)
        self.assertIn("| 1 | 17:35:17 | Screen text | 屏幕文字 |", screen)
        self.assertNotIn("Hello, world!", screen)
        self.assertNotIn("| 2 |", screen)
        live = to_markdown(entries, kind="live", now=self.NOW)
        self.assertIn("- 记录条数：2 条", live)
        self.assertIn("| 2 | 17:35:14 | Second line | 第二行 |", live)
        self.assertNotIn("Screen text", live)

        # 空输入：只有标题行（不含元数据/表格）
        self.assertEqual(to_markdown([]), "# 同传记录\n")
        self.assertEqual(to_markdown([], title="会议纪要"), "# 会议纪要\n")
        self.assertEqual(to_markdown(entries, kind="nope", now=self.NOW), "# 同传记录\n")
        self.assertEqual(to_markdown(iter([])), "# 同传记录\n")
        self.assertNotIn("记录条数", to_markdown([]))
        self.assertNotIn("|", to_markdown([]))


class JsonTest(ExporterFixtures):
    def test_json_list_and_kind_filter(self) -> None:
        entries = self._sample()
        raw = to_json(entries)
        self.assertEqual(json.loads(raw), [e.to_dict() for e in entries])
        # 中文不转义（UTF-8 原文直出）
        self.assertIn("你好，世界！", raw)
        self.assertNotIn("\\u4f60", raw)
        self.assertEqual(raw, to_json(iter(entries)))
        # 字段齐全
        first = json.loads(raw)[0]
        self.assertEqual(set(first), {"ts", "src", "dst", "latency", "kind"})
        self.assertEqual(first["kind"], "live")
        self.assertEqual(json.loads(raw)[2]["kind"], "screen")

        self.assertEqual(json.loads(to_json(entries, kind="screen")), [entries[2].to_dict()])
        self.assertEqual(json.loads(to_json(entries, kind="live")), [entries[0].to_dict(), entries[1].to_dict()])
        self.assertEqual(to_json(entries, kind="nope"), "[]")
        self.assertEqual(to_json([]), "[]")
        self.assertEqual(to_json(iter([])), "[]")
        # JSON 不受双语开关影响（没有该参数，始终全字段）；原条目不被修改
        self.assertEqual(entries[0].src, "Hello, world!")
        self.assertNotIn("bilingual", to_json.__code__.co_varnames)

    def test_json_special_values_roundtrip(self) -> None:
        entries = [
            TranscriptEntry(ts=1.5, src='quote " and \\ slash', dst="换行\n保留", latency=0.0, kind="screen"),
            TranscriptEntry(ts=2.0, src="emoji 😀 中文", dst="<tag> | & '", latency=1.25),
        ]
        data = json.loads(to_json(entries))
        self.assertEqual(data, [e.to_dict() for e in entries])
        self.assertEqual(data[0]["dst"], "换行\n保留")
        self.assertEqual(data[1]["src"], "emoji 😀 中文")
        self.assertEqual([TranscriptEntry.from_dict(d) for d in data], entries)


class ExportTranscriptTest(ExporterFixtures):
    def setUp(self) -> None:
        super().setUp()
        self.out = self.root / "out"

    def test_suffix_routing_srt_txt_md_json(self) -> None:
        entries = self._sample()

        srt_path = export_transcript(self.out / "meeting.srt", entries)
        self.assertEqual(srt_path, self.out / "meeting.srt")
        self.assertEqual(srt_path.read_text(encoding="utf-8"), to_srt(entries))

        txt_path = export_transcript(self.out / "meeting.txt", entries)
        self.assertEqual(txt_path.read_text(encoding="utf-8"), to_txt(entries))

        md_path = export_transcript(self.out / "meeting.md", entries)
        md_text = md_path.read_text(encoding="utf-8")
        normalize = lambda text: re.sub(r"^- 生成时间：.*$", "- 生成时间：<T>", text, flags=re.M)  # noqa: E731
        self.assertEqual(normalize(md_text), normalize(to_markdown(entries)))
        self.assertTrue(md_text.startswith("# 同传记录\n"))

        json_path = export_transcript(self.out / "meeting.json", entries)
        json_text = json_path.read_text(encoding="utf-8")
        self.assertEqual(json_text, to_json(entries) + "\n")
        self.assertEqual(json.loads(json_text), [e.to_dict() for e in entries])
        self.assertTrue(json_text.endswith("\n"))

        # 返回值类型为 Path，且等于传入路径
        self.assertIsInstance(srt_path, Path)
        self.assertTrue(all(p.is_file() for p in (srt_path, txt_path, md_path, json_path)))

    def test_suffix_is_case_insensitive_and_unknown_defaults_to_txt(self) -> None:
        entries = self._sample()
        upper = export_transcript(self.out / "UPPER.SRT", entries)
        self.assertEqual(upper.read_text(encoding="utf-8"), to_srt(entries))
        mixed_json = export_transcript(self.out / "Mixed.Json", entries)
        self.assertEqual(json.loads(mixed_json.read_text(encoding="utf-8")), [e.to_dict() for e in entries])

        # 未识别后缀 / 无后缀 → 按 TXT 写出，不修改文件名
        for name in ("transcript.docx", "transcript", "transcript.srt.bak"):
            with self.subTest(name=name):
                path = export_transcript(self.out / name, entries)
                self.assertEqual(path, self.out / name)
                self.assertEqual(path.read_text(encoding="utf-8"), to_txt(entries))

    def test_explicit_fmt_override(self) -> None:
        entries = self._sample()
        # fmt 可位置传参或关键字传参；支持 "srt"/"txt"/"md"/"markdown"/"json"，可带点、大小写不敏感
        p1 = export_transcript(self.out / "a.dat", entries, "json")
        self.assertEqual(json.loads(p1.read_text(encoding="utf-8")), [e.to_dict() for e in entries])

        p2 = export_transcript(self.out / "b.dat", entries, fmt=".md")
        self.assertTrue(p2.read_text(encoding="utf-8").startswith("# 同传记录\n"))

        p3 = export_transcript(self.out / "c.dat", entries, fmt="MARKDOWN")
        self.assertTrue(p3.read_text(encoding="utf-8").startswith("# 同传记录\n"))

        p4 = export_transcript(self.out / "d.json", entries, "SRT")
        self.assertEqual(p4.read_text(encoding="utf-8"), to_srt(entries))

        p5 = export_transcript(self.out / "e.srt", entries, fmt="text")
        self.assertEqual(p5.read_text(encoding="utf-8"), to_txt(entries))

        p6 = export_transcript(self.out / "f.srt", entries, fmt="  .Txt ")
        self.assertEqual(p6.read_text(encoding="utf-8"), to_txt(entries))

        # fmt 为空白等价于 None → 走后缀路由
        p7 = export_transcript(self.out / "g.json", entries, "   ")
        self.assertEqual(json.loads(p7.read_text(encoding="utf-8")), [e.to_dict() for e in entries])

        # 未知显式格式 → ValueError，且不创建文件
        bad_path = self.out / "nested" / "bad.srt"
        for bad_fmt in ("pdf", "html", "xlsx", "srt2"):
            with self.subTest(bad_fmt=bad_fmt):
                with self.assertRaises(ValueError):
                    export_transcript(bad_path, entries, fmt=bad_fmt)
        self.assertFalse(bad_path.exists())

    def test_utf8_chinese_readback_and_lf_newlines(self) -> None:
        entries = self._sample()
        for suffix in (".srt", ".txt", ".md", ".json"):
            with self.subTest(suffix=suffix):
                path = export_transcript(self.out / f"中文文件名{suffix}", entries)
                raw_bytes = path.read_bytes()
                # UTF-8 无 BOM；中文以 UTF-8 字节存储
                self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"))
                self.assertIn("你好，世界！".encode("utf-8"), raw_bytes)
                self.assertNotIn(b"\r\n", raw_bytes, "统一 LF 换行")
                text = path.read_text(encoding="utf-8")
                self.assertIn("你好，世界！", text)
                self.assertIn("屏幕文字", text)
        # JSON 可被标准库按 UTF-8 重新解析
        data = json.loads((self.out / "中文文件名.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data), 3)
        self.assertEqual(data[0]["dst"], "你好，世界！")

    def test_kind_bilingual_and_generator(self) -> None:
        entries = self._sample()
        self.assertEqual(
            export_transcript(self.out / "k.srt", entries, kind="screen").read_text(encoding="utf-8"),
            to_srt(entries, kind="screen"),
        )
        self.assertEqual(
            export_transcript(self.out / "k.txt", entries, kind="live").read_text(encoding="utf-8"),
            to_txt(entries, kind="live"),
        )
        md_kind = export_transcript(self.out / "k.md", entries, kind="live").read_text(encoding="utf-8")
        self.assertIn("- 记录条数：2 条", md_kind)
        self.assertNotIn("Screen text", md_kind)
        self.assertEqual(
            json.loads(export_transcript(self.out / "k.json", entries, kind="screen").read_text(encoding="utf-8")),
            [entries[2].to_dict()],
        )
        # bilingual=False：SRT/TXT/MD 只出译文；JSON 仍全字段
        self.assertEqual(
            export_transcript(self.out / "t.srt", entries, bilingual=False).read_text(encoding="utf-8"),
            to_srt(entries, bilingual=False),
        )
        self.assertEqual(
            export_transcript(self.out / "t.txt", entries, bilingual=False).read_text(encoding="utf-8"),
            to_txt(entries, bilingual=False),
        )
        md_only = export_transcript(self.out / "t.md", entries, bilingual=False).read_text(encoding="utf-8")
        self.assertNotIn("原文", md_only)
        self.assertNotIn("Hello, world!", md_only)
        self.assertEqual(
            json.loads(export_transcript(self.out / "t.json", entries, bilingual=False).read_text(encoding="utf-8")),
            [e.to_dict() for e in entries],
        )
        # 生成器只消费一次
        gen = (e for e in entries)
        self.assertEqual(export_transcript(self.out / "gen.txt", gen).read_text(encoding="utf-8"), to_txt(entries))
        # 输入序列不被修改/清空
        self.assertEqual(len(entries), 3)
        self.assertEqual([e.src for e in entries], ["Hello, world!", "Second line", "Screen text"])

    def test_creates_parent_directories_and_accepts_str_path(self) -> None:
        entries = self._sample()
        nested = self.out / "a" / "b" / "c" / "deep.srt"
        self.assertFalse(nested.parent.exists())
        result = export_transcript(nested, entries)
        self.assertTrue(nested.is_file())
        self.assertEqual(result, nested)
        self.assertEqual(nested.read_text(encoding="utf-8"), to_srt(entries))

        as_str = self.out / "str-path.txt"
        result_str = export_transcript(str(as_str), entries)
        self.assertIsInstance(result_str, Path)
        self.assertEqual(result_str, as_str)
        self.assertEqual(as_str.read_text(encoding="utf-8"), to_txt(entries))

    def test_empty_entries_produce_valid_empty_outputs(self) -> None:
        for suffix, expected in (
            (".srt", ""),
            (".txt", ""),
            (".md", "# 同传记录\n"),
            (".json", "[]\n"),
        ):
            with self.subTest(suffix=suffix):
                path = export_transcript(self.out / f"empty{suffix}", [])
                self.assertTrue(path.is_file())
                text = path.read_text(encoding="utf-8")
                self.assertEqual(text, expected)
                if suffix == ".json":
                    self.assertEqual(json.loads(text), [])
                if suffix in (".srt", ".txt"):
                    self.assertEqual(path.read_bytes(), b"")
        # 筛选后为空同样合法
        entries = self._sample()
        self.assertEqual(export_transcript(self.out / "none.srt", entries, kind="nope").read_text(encoding="utf-8"), "")
        self.assertEqual(export_transcript(self.out / "none.md", entries, kind="nope").read_text(encoding="utf-8"), "# 同传记录\n")
        self.assertEqual(json.loads(export_transcript(self.out / "none.json", entries, kind="nope").read_text(encoding="utf-8")), [])
        self.assertEqual(export_transcript(self.out / "gen-empty.txt", iter([])).read_text(encoding="utf-8"), "")


# =========================================================================== #
# 独立性：不引入 Qt
# =========================================================================== #
class StandaloneTest(unittest.TestCase):
    def test_modules_are_qt_free(self) -> None:
        code = "\n".join(
            [
                "import sys",
                "import app.session_store, app.exporters",
                "roots = ('PySide6', 'PyQt5', 'PyQt6', 'shiboken6', 'shiboken2')",
                "loaded = sorted({m.split('.')[0] for m in sys.modules if m.split('.')[0] in roots})",
                "print('QT_MODULES=' + ','.join(loaded))",
            ]
        )
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("PYTHONPATH", None)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", code],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("QT_MODULES=\n", proc.stdout.replace("\r\n", "\n"), proc.stdout + proc.stderr)

    def test_exporter_constants_and_public_api(self) -> None:
        # 导出模块的公开函数齐全；常量与文档一致
        for name in ("srt_timestamp", "to_srt", "to_txt", "to_markdown", "to_json", "export_transcript"):
            self.assertTrue(callable(getattr(exporters, name)), name)
        self.assertEqual(exporters.EXPORT_FORMATS, ("srt", "txt", "md", "json"))
        for name in ("TranscriptEntry", "Session", "SessionStore", "save_session", "history_dir"):
            self.assertTrue(hasattr(session_store, name), name)
        self.assertEqual(session_store.SCHEMA_VERSION, 1)
        self.assertEqual(session_store.HISTORY_SUBDIR, "history")


if __name__ == "__main__":
    unittest.main(verbosity=2)
