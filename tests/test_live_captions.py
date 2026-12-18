"""Windows 实时字幕读取与断句测试（app/engine/live_captions.py）。

默认运行的是纯 Python 断句器测试 + 无副作用的 reader 构造测试；**不会启动
Windows 实时字幕、也不会播放音频**。真实 LiveCaptions 往返测试用
``SIMUL_TEST_WLC=1`` 显式开启（本机人工验证用，CI 默认跳过）。

真实快照夹具 ``tests/data/wlc_demo_snapshots.json``：本机 Windows 11 的
LiveCaptionsDesktopWindow → CaptionsTextBlock 全文，0.2 s 采样，播放
assets/demo_en.wav 期间录制（含前一次播放遗留的旧字幕基线）。
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine.live_captions import (  # noqa: E402
    LiveCaptionsError,
    LiveCaptionsReader,
    LiveCaptionsStream,
    live_captions_available,
    parse_ready_language,
    split_sentences,
    wlc_language_matches,
)

FIXTURE = Path(__file__).with_name("data") / "wlc_demo_snapshots.json"


def _replay(snaps, *, baseline: str = "", **kwargs):
    """回放 [(t, text), ...]，返回 (finals, partials, stream, all_events)。"""
    stream = LiveCaptionsStream(**kwargs)
    stream.reset(baseline)
    finals: list[tuple[float, str]] = []
    partials: list[tuple[float, str]] = []
    events: list[tuple[float, str, str]] = []
    for t, text in snaps:
        for kind, value in stream.update(text, t):
            events.append((float(t), kind, value))
            if kind == "final":
                finals.append((float(t), value))
            elif kind == "partial":
                partials.append((float(t), value))
    return finals, partials, stream, events


class TestSplitSentences(unittest.TestCase):
    def test_english_sentences(self) -> None:
        complete, tail = split_sentences("Hello there. How are you? Fine!")
        self.assertEqual(complete, ["Hello there.", "How are you?", "Fine!"])
        self.assertEqual(tail, "")

    def test_decimal_and_abbreviation_do_not_split(self) -> None:
        complete, tail = split_sentences("It costs 3.5 dollars. Next part")
        self.assertEqual(complete, ["It costs 3.5 dollars."])
        self.assertEqual(tail, "Next part")
        complete, tail = split_sentences("Version 2.0 is here. Great")
        self.assertEqual(complete, ["Version 2.0 is here."])
        self.assertEqual(tail, "Great")

    def test_closing_quote_is_kept_with_sentence(self) -> None:
        complete, tail = split_sentences('He said "hi." Then he left.')
        self.assertEqual(complete, ['He said "hi."', "Then he left."])
        self.assertEqual(tail, "")

    def test_chinese_sentences(self) -> None:
        complete, tail = split_sentences("大家好。欢迎参加今天的会议！我们开始吧。")
        self.assertEqual(complete, ["大家好。", "欢迎参加今天的会议！", "我们开始吧。"])
        self.assertEqual(tail, "")
        complete, tail = split_sentences("大家好。欢迎参加")
        self.assertEqual(complete, ["大家好。"])
        self.assertEqual(tail, "欢迎参加")

    def test_newlines(self) -> None:
        complete, tail = split_sentences("Hello.\nWorld.")
        self.assertEqual(complete, ["Hello.", "World."])
        self.assertEqual(tail, "")
        complete, tail = split_sentences("大家好。\n欢迎参加今天的会议！\n我们开始吧。")
        self.assertEqual(complete, ["大家好。", "欢迎参加今天的会议！", "我们开始吧。"])
        self.assertEqual(tail, "")

    def test_empty_and_whitespace(self) -> None:
        self.assertEqual(split_sentences(""), ([], ""))
        self.assertEqual(split_sentences("   \n\t "), ([], ""))
        self.assertEqual(split_sentences("hello"), ([], "hello"))


class TestRecordedLiveCaptionsSequence(unittest.TestCase):
    """回放本机真实录制的 WLC 滚动全文（含旧基线、晚到修订、0.2s 采样）。"""

    @classmethod
    def setUpClass(cls) -> None:
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.snaps = [(float(x[0]), x[1]) for x in data["snaps"]]

    def _check(self, stable_s: float) -> None:
        baseline = self.snaps[0][1]
        finals, partials, _stream, events = _replay(
            self.snaps, baseline=baseline, stable_s=stable_s
        )
        got = [text for _t, text in finals]
        self.assertEqual(
            got,
            [
                "Hello everyone, welcome to today's meeting.",
                "We will discuss how small language models power real time translation on an ordinary laptop.",
                "The system runs fully offline with low latency so you can listen and read at the same time.",
            ],
            f"stable_s={stable_s}: finals={got!r}",
        )
        self.assertEqual(len(got), len(set(got)), "不应重复翻译同一句")
        # 旧基线（两次旧字幕）不应再被翻译
        for t, _text in finals:
            self.assertGreater(t, 3.0, "不应在开始时把旧基线字幕当新内容 emit")
        # 不应出现晚到修订前的假句 / 滚动裁头残片
        joined = " | ".join(got)
        for bad in ("We will.", "so you can.", "the system runs."):
            self.assertNotIn(bad, joined)
        self.assertFalse(any(t.startswith("he system") for t in got))
        # 结尾 partial 应清空
        self.assertEqual(partials[-1][1] if partials else "", "")

    def test_stable_1_0(self) -> None:
        self._check(1.0)

    def test_stable_1_2(self) -> None:
        self._check(1.2)

    def test_stable_1_4(self) -> None:
        self._check(1.4)

    def test_same_snapshot_repeated_no_events(self) -> None:
        stream = LiveCaptionsStream(stable_s=1.0)
        stream.reset("")
        self.assertEqual(stream.update("Hello there.", 0.0), [])
        ev = stream.update("Hello there.", 1.0)
        self.assertIn(("final", "Hello there."), ev)
        # 已稳定后，继续收到一模一样快照不应再发任何事件
        for t in (1.1, 1.5, 2.0):
            self.assertEqual(stream.update("Hello there.", t), [])


class TestStreamRules(unittest.TestCase):
    def test_stable_window_before_final(self) -> None:
        stream = LiveCaptionsStream(stable_s=1.0)
        stream.reset("")
        self.assertEqual(stream.update("Hello there", 0.0), [("partial", "Hello there")])
        # 0.5s 时补上句号：从现在起计时，之前 0.5s 不算“完整句稳定”
        ev = stream.update("Hello there.", 0.5)
        self.assertEqual(ev, [("partial", "")])
        self.assertEqual(stream.update("Hello there.", 1.0), [])
        ev = stream.update("Hello there.", 1.5)
        self.assertIn(("final", "Hello there."), ev)

    def test_revision_before_stable_is_not_translated_twice(self) -> None:
        snaps = [
            (0.0, "We will discuss how small language models power real time translation on an ordinary laptop the system runs."),
            (1.3, "We will discuss how small language models power real time translation on an ordinary laptop. The system runs fully offline with low latency."),
            (2.5, "We will discuss how small language models power real time translation on an ordinary laptop. The system runs fully offline with low latency."),
            (3.7, "We will discuss how small language models power real time translation on an ordinary laptop. The system runs fully offline with low latency."),
            (4.9, "We will discuss how small language models power real time translation on an ordinary laptop. The system runs fully offline with low latency."),
        ]
        finals, _p, _s, _e = _replay(snaps, stable_s=1.0)
        got = [t for _ts, t in finals]
        self.assertEqual(
            got,
            [
                "We will discuss how small language models power real time translation on an ordinary laptop.",
                "The system runs fully offline with low latency.",
            ],
        )
        self.assertNotIn("the system runs.", " ".join(got))

    def test_rolling_buffer_leading_fragment_is_ignored(self) -> None:
        full = "The system runs fully offline with low latency so you can listen and read at the same time."
        trimmed = (
            "he system runs fully offline with low latency so you can listen and read at the same time.\n"
            "Hello everyone, welcome to today's meeting."
        )
        snaps = [(0.0, full), (1.1, full), (1.2, trimmed), (2.0, trimmed), (3.2, trimmed), (4.4, trimmed)]
        finals, _p, _s, _e = _replay(snaps, stable_s=1.0)
        got = [t for _ts, t in finals]
        self.assertEqual(got, [full, "Hello everyone, welcome to today's meeting."])
        self.assertFalse(any(t.startswith("he system") for t in got))

    def test_idle_flush_then_tail_only_after_punctuation(self) -> None:
        snaps = [
            (0.0, "I think this is"),
            (2.0, "I think this is"),
            (2.5, "I think this is"),
            (4.6, "I think this is a good idea."),
            (5.8, "I think this is a good idea."),
            (6.9, "I think this is a good idea."),
        ]
        finals, _p, _s, _e = _replay(snaps, stable_s=1.0, idle_flush_s=2.4)
        self.assertEqual([t for _ts, t in finals], ["I think this is", "a good idea."])

    def test_idle_flush_longer_continuation(self) -> None:
        snaps = [
            (0.0, "I think this is"),
            (2.5, "I think this is"),
            (4.6, "I think this is a good idea and"),
            (6.0, "I think this is a good idea and more"),
            (7.0, "I think this is a good idea and more"),
            (8.1, "I think this is a good idea and more"),
            (8.2, "I think this is a good idea and more."),
            (9.4, "I think this is a good idea and more."),
        ]
        finals, _p, _s, _e = _replay(snaps, stable_s=1.0, idle_flush_s=2.4)
        got = [t for _ts, t in finals]
        self.assertEqual(got[0], "I think this is")
        self.assertEqual(got[-1], "a good idea and more.")
        self.assertEqual(sum("I think this is" in t for t in got), 1, got)

    def test_chinese_finals(self) -> None:
        snap = "大家好。欢迎参加今天的会议！我们开始吧。"
        finals, partials, _s, _e = _replay(
            [(0.0, snap), (1.1, snap), (2.2, snap)], stable_s=1.0
        )
        self.assertEqual(
            [t for _ts, t in finals], ["大家好。", "欢迎参加今天的会议！", "我们开始吧。"]
        )
        self.assertEqual(partials[-1][1] if partials else "", "")

    def test_baseline_consumed_but_new_same_sentence_still_emitted(self) -> None:
        snap = "Old one. Old two. New one."
        snaps = [(t, snap) for t in (0.0, 1.1, 2.2, 3.3)]
        finals, _p, _s, _e = _replay(snaps, baseline="Old one. Old two.", stable_s=1.0)
        self.assertEqual([t for _ts, t in finals], ["New one."])

    def test_baseline_suppresses_old_duplicated_and_new_same_still_emitted(self) -> None:
        # 基线是两份旧字幕；新语音恰好又说同样两句 —— 旧的两次被基线消耗，新的两次仍应 emit
        old = "Hello everyone, welcome to today's meeting."
        base = f"{old} We will discuss it.\n{old} We will discuss it."
        snap = f"{base}\n{old} We will discuss it."
        snaps = [(0.0, snap), (1.1, snap), (2.2, snap), (3.3, snap)]
        finals, _p, _s, _e = _replay(snaps, baseline=base, stable_s=1.0)
        self.assertEqual([t for _ts, t in finals], [old, "We will discuss it."])

    def test_repeated_sentence_after_clear_is_emitted_again(self) -> None:
        snaps = [
            (0.0, "Thank you."),
            (1.1, "Thank you."),
            (2.2, "Thank you."),
            (2.3, ""),
            (2.4, "Thank you."),
            (3.5, "Thank you."),
            (4.6, "Thank you."),
        ]
        finals, _p, _s, _e = _replay(snaps, stable_s=1.0)
        self.assertEqual([t for _ts, t in finals], ["Thank you.", "Thank you."])

    def test_max_partial_chars_forces_final(self) -> None:
        text = "word " * 40 + "end"
        finals, _p, _s, _e = _replay(
            [(0.0, text), (0.1, text)], stable_s=1.0, max_partial_chars=40
        )
        self.assertEqual(len(finals), 1)
        self.assertEqual(finals[0][1], text.strip())

    def test_empty_and_odd_inputs_do_not_crash(self) -> None:
        stream = LiveCaptionsStream()
        stream.reset("")
        for value in ("", "   ", None, 123, "\n\n"):
            self.assertEqual(stream.update(value, 0.0), [])  # type: ignore[arg-type]
        stream.reset(None)  # type: ignore[arg-type]
        self.assertEqual(stream.update("Hello", 0.0), [("partial", "Hello")])


class TestReaderBasics(unittest.TestCase):
    def test_available_returns_bool(self) -> None:
        value = live_captions_available()
        self.assertIsInstance(value, bool)
        if sys.platform != "win32":
            self.assertFalse(value)

    def test_construct_without_uia_has_no_side_effects(self) -> None:
        reader = LiveCaptionsReader()
        self.assertFalse(reader.started)
        self.assertEqual(reader.read_text(), "")
        reader.stop(restore=True)  # 未启动时 stop 是无害的
        self.assertFalse(reader.started)

    def test_error_is_runtime_error(self) -> None:
        self.assertTrue(issubclass(LiveCaptionsError, RuntimeError))

    @unittest.skipUnless(
        sys.platform == "win32"
        and os.environ.get("SIMUL_TEST_WLC") == "1"
        and live_captions_available(),
        "真实 Windows 实时字幕测试：仅在 SIMUL_TEST_WLC=1 的 Windows 11 上运行",
    )
    def test_real_reader_roundtrip(self) -> None:
        reader = LiveCaptionsReader(start_timeout=15.0)
        baseline = reader.start()
        try:
            self.assertTrue(reader.started)
            self.assertIsInstance(baseline, str)
            text = reader.read_text()
            self.assertIsInstance(text, str)
        finally:
            reader.stop(restore=True)
        self.assertFalse(reader.started)


class _FakeInvoke:
    def __init__(self, callback):
        self.callback = callback
        self.calls = 0

    def Invoke(self) -> bool:  # noqa: N802 - uiautomation 的 PascalCase 接口
        self.calls += 1
        self.callback()
        return True


class _FakeControl:
    """最小 UIA 控件树节点：只实现 reader 引导页处理用到的 GetChildren/AutomationId/Name。"""

    def __init__(self, aid="", name="", children=None, on_invoke=None):
        self.AutomationId = aid
        self.Name = name
        self._children = list(children or [])
        self._invoke = _FakeInvoke(on_invoke) if on_invoke is not None else None

    def GetChildren(self):  # noqa: N802
        return list(self._children)

    def GetInvokePattern(self):  # noqa: N802
        return self._invoke


class TestReaderStartupPrompts(unittest.TestCase):
    """v1.12.1：实时字幕启动引导页处理（v1.12.0 遇到 ContinueButton 页会一直不出字）。"""

    def _reader_with_tree(self, root) -> LiveCaptionsReader:
        reader = LiveCaptionsReader()
        reader._win = root  # noqa: SLF001 - 单元测试注入假 UIA 树
        return reader

    def test_ready_page_parses_language(self) -> None:
        root = _FakeControl(
            children=[_FakeControl("ReadyToCaptionTextBlock", "已准备好在 英语(美国) 中显示实时字幕")]
        )
        reader = self._reader_with_tree(root)
        reader._ensure_captions_ready()  # noqa: SLF001
        self.assertEqual(reader.language_name, "英语(美国)")

    def test_continue_button_is_clicked_then_ready(self) -> None:
        root = _FakeControl()
        ready = _FakeControl("ReadyToCaptionTextBlock", "已准备好在 简体中文(中国大陆) 中显示实时字幕")

        def click() -> None:
            root._children = [ready]  # noqa: SLF001

        cont = _FakeControl("ContinueButton", "继续", on_invoke=click)
        root._children = [cont]  # noqa: SLF001
        reader = self._reader_with_tree(root)
        reader._ensure_captions_ready()  # noqa: SLF001
        self.assertEqual(cont._invoke.calls, 1)  # noqa: SLF001
        self.assertEqual(reader.language_name, "简体中文(中国大陆)")

    def test_download_or_setup_prompt_raises_actionable_error(self) -> None:
        for aid, name in (
            ("DownloadButton", "是，继续"),
            ("CancelInstallButton", "取消"),
            ("SettingUpLiveCaptionsTextBlock", "设置实时字幕"),
            ("DownloadProgressText", "正在下载语言文件"),
        ):
            root = _FakeControl(children=[_FakeControl(aid, name)])
            reader = self._reader_with_tree(root)
            with self.assertRaises(LiveCaptionsError, msg=aid) as ctx:
                reader._ensure_captions_ready()  # noqa: SLF001
            self.assertIn("下载", str(ctx.exception))
            self.assertIn("Win+Ctrl+L", str(ctx.exception))

    def test_no_prompt_and_no_ready_returns_without_raising(self) -> None:
        # CaptionsTextBlock 已出现（空）表示已在聆听状态：立即返回，不干等超时
        reader = self._reader_with_tree(_FakeControl(children=[_FakeControl("CaptionsTextBlock", "")]))
        reader._ensure_captions_ready()  # noqa: SLF001
        self.assertEqual(reader.language_name, "")

    def test_parse_ready_language_variants(self) -> None:
        self.assertEqual(parse_ready_language("已准备好在 英语(美国) 中显示实时字幕"), "英语(美国)")
        self.assertEqual(
            parse_ready_language("Ready to caption in English (United States)"),
            "English (United States)",
        )
        self.assertEqual(parse_ready_language(""), "")
        self.assertEqual(parse_ready_language("随便一段文字"), "")

    def test_language_matches(self) -> None:
        self.assertTrue(wlc_language_matches("英语(美国)", "en"))
        self.assertTrue(wlc_language_matches("简体中文(中国大陆)", "zh"))
        self.assertTrue(wlc_language_matches("日语(日本)", "ja"))
        self.assertTrue(wlc_language_matches("Korean (South Korea)", "ko"))
        self.assertFalse(wlc_language_matches("英语(美国)", "ja"))
        self.assertFalse(wlc_language_matches("英语(美国)", "zh"))
        self.assertFalse(wlc_language_matches("英语(美国)", "es"))  # WLC 没有西语
        self.assertTrue(wlc_language_matches("", "ja"))  # 语言未知时不误报
        self.assertTrue(wlc_language_matches("英语(美国)", "auto"))  # 自动检测不做判断


if __name__ == "__main__":
    unittest.main(verbosity=2)
