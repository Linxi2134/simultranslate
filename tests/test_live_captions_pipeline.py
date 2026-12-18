"""Windows 实时字幕接入 LivePipeline 的测试（numpy-only：不启动 WLC / 不碰音频 / 不用 Qt）。

用法（项目根目录）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_live_captions_pipeline

全部用假 reader / 假翻译器 / 假音源驱动真实的识别/翻译线程，验证：
- auto / live_captions / local 三种 asr_engine 的选择与文件音源限制；
- WLC 模式不建音源、不起采集线程、不加载本地 ASR/TTS、不播报、不重复补标点；
- 基线旧字幕不重复翻译，partial / committed / translated / refined / stats 事件照常；
- 停止时收尾未完成尾句、恢复实时字幕窗口；auto 启动失败回退本地流式 ASR；无文字提示。
"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine import live_pipeline as LP  # noqa: E402
from app.engine import model_cache  # noqa: E402
from app.engine.live_captions import LiveCaptionsError  # noqa: E402
from app.engine.live_pipeline import LivePipeline  # noqa: E402
from app.models import LiveConfig  # noqa: E402

LOUD = np.full(1600, 0.2, dtype=np.float32)  # 100ms @16k 的假音频块（只给回退本地用）


# ------------------------------------------------------------------ 测试替身
class Events:
    """LivePipeline 事件协议的最小记录器（带 Event，便于测试等待）。"""

    def __init__(self) -> None:
        self.partial_items: list[tuple[int, str]] = []
        self.committed_items: list[tuple[int, str]] = []
        self.translated_items: list[tuple[int, str, str, float]] = []
        self.refined_items: list[tuple] = []
        self.statuses: list[str] = []
        self.errors: list[str] = []
        self.stats_data: list[dict] = []
        self.levels: list[float] = []
        self.partial_evt = threading.Event()
        self.committed_evt = threading.Event()
        self.translated_evt = threading.Event()
        self.hint_evt = threading.Event()

    def partial(self, seg_id, text) -> None:
        self.partial_items.append((seg_id, text))
        if text:
            self.partial_evt.set()

    def committed(self, seg_id, text) -> None:
        self.committed_items.append((seg_id, text))
        self.committed_evt.set()

    def translated(self, seg_id, src, dst, latency) -> None:
        self.translated_items.append((seg_id, src, dst, latency))
        self.translated_evt.set()

    def refined(self, *args) -> None:
        self.refined_items.append(args)

    def status(self, message) -> None:
        self.statuses.append(str(message))
        if "没有收到 Windows 实时字幕文字" in str(message):
            self.hint_evt.set()

    def error(self, message) -> None:
        self.errors.append(str(message))

    def stats(self, data) -> None:
        self.stats_data.append(dict(data))

    def level(self, value) -> None:
        self.levels.append(float(value))

    def wait_for(self, predicate, timeout: float = 4.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return bool(predicate())


class FakeReader:
    """假的 Windows 实时字幕 reader：start() 返回基线，read_text() 按脚本返回滚动全文。

    script = [(全文, 连续返回次数), ...]；脚本用完后一直返回最后一段全文。
    记录 start/read 所在的线程名（验证二者都在 live-asr 线程里），以及 stop(restore=?) 调用。
    """

    def __init__(self, baseline: str = "", script=None, start_error=None) -> None:
        self.baseline = baseline
        self.script = [(str(text), int(count)) for text, count in (script or [])]
        self.start_error = start_error
        self.language_name = ""
        self.start_calls = 0
        self.read_count = 0
        self.stop_calls: list[bool] = []
        self.start_threads: list[str] = []
        self.read_threads: list[str] = []
        self._i = 0
        self._left = self.script[0][1] if self.script else 0
        self._last = ""

    def start(self) -> str:
        self.start_calls += 1
        self.start_threads.append(threading.current_thread().name)
        if self.start_error is not None:
            raise self.start_error
        return self.baseline

    def read_text(self) -> str:
        self.read_count += 1
        self.read_threads.append(threading.current_thread().name)
        if self._i < len(self.script):
            text = self.script[self._i][0]
            self._left -= 1
            if self._left <= 0:
                self._i += 1
                if self._i < len(self.script):
                    self._left = self.script[self._i][1]
            self._last = text
        return self._last

    def stop(self, restore: bool = True) -> None:
        self.stop_calls.append(bool(restore))


class FakeTranslator:
    is_ready = True
    engine_name = "fake-mt"

    def __init__(self) -> None:
        self.load_calls = 0
        self.calls: list[tuple[str, str, str]] = []
        self._lock = threading.Lock()

    def load(self) -> None:
        self.load_calls += 1

    def translate(self, text: str, src: str, tgt: str) -> str:
        with self._lock:
            self.calls.append((text, src, tgt))
        return "ZH:" + text


class FakeSpeaker:
    playing = False

    def __init__(self) -> None:
        self.say_calls: list[tuple[str, str]] = []
        self.load_calls = 0
        self.stop_calls = 0

    def load(self) -> None:
        self.load_calls += 1

    def say(self, text, lang) -> None:
        self.say_calls.append((text, lang))

    def stop(self) -> None:
        self.stop_calls += 1


class FakeSource:
    """假音源：read() 依次吐出预置块，吐完标 finished（只给回退本地用）。"""

    def __init__(self, blocks=()) -> None:
        self.blocks = list(blocks)
        self.finished = False
        self.started = False
        self.stopped = False
        self.fallback_note = ""

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def read(self, timeout: float = 0.25):
        if self.blocks:
            time.sleep(0.005)
            return self.blocks.pop(0)
        self.finished = True
        return None


class FakeStream:
    def __init__(self, text: str) -> None:
        self.text_value = text
        self.accepted = 0

    def accept(self, chunk) -> None:
        self.accepted += 1

    def decode(self) -> str:
        return self.text_value

    def text(self) -> str:
        return self.text_value

    def is_endpoint(self) -> bool:
        return False

    def reset(self) -> None:
        pass


class FakeASR:
    is_ready = True

    def __init__(self, text: str = "local words") -> None:
        self.text_value = text
        self.load_calls = 0
        self.new_stream_calls = 0
        self.stream: FakeStream | None = None

    def load(self) -> None:
        self.load_calls += 1

    def new_stream(self) -> FakeStream:
        self.new_stream_calls += 1
        self.stream = FakeStream(self.text_value)
        return self.stream


class PieceSegmenter:
    """第一次 update 吐出一个预置片段，之后不再吐（只用 numpy 的标准库假切分器）。"""

    def __init__(self, pieces=()) -> None:
        self.pieces = list(pieces)
        self.resets = 0

    def reset(self) -> None:
        self.resets += 1

    def update(self, text, now, endpoint=False):
        return [self.pieces.pop(0)] if self.pieces else []

    def flush(self, now) -> str:
        return ""


def make_cfg(**overrides) -> LiveConfig:
    cfg = LiveConfig(
        source="loopback",
        src_lang="en",
        tgt_lang="zh",
        tts=False,
        refine=False,
        punctuation=True,
        speech_engine="local",
        s2st_model="",
        asr_engine="live_captions",
        num_threads=1,
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


# ------------------------------------------------------------------ WLC 主流程
class WlcPipelineTest(unittest.TestCase):
    def _make_pipeline(self, script, *, baseline="Old sentence.", **cfg_overrides):
        events = Events()
        reader = FakeReader(baseline, script)
        translator = FakeTranslator()
        speaker = FakeSpeaker()
        cfg = make_cfg(**cfg_overrides)
        pipe = LivePipeline(
            cfg, events, translator=translator, speaker=speaker, captions=reader
        )
        # 测试里缩短稳定窗口/轮询/统计间隔；空闲收尾保持较大，避免半句被提前 final
        pipe.WLC_STABLE_S = 0.05
        pipe.WLC_IDLE_FLUSH_S = 5.0
        pipe.WLC_POLL_S = 0.01
        pipe.WLC_STATS_INTERVAL_S = 0.05
        pipe.WLC_NO_TEXT_HINT_S = 100.0
        return pipe, events, reader, translator, speaker

    def test_live_captions_events_and_no_local_resources(self) -> None:
        """完整走一遍：旧基线不翻、partial→final→提交→翻译/精修，全程不碰本地 ASR/音源/TTS。"""
        script = [
            ("Old sentence. Hello world", 12),  # 半句：发 partial
            ("Old sentence. Hello world.", 24),  # 补上句号：稳定后 final
            ("Old sentence. Hello world. Second one", 10),  # 下一句半句
            ("Old sentence. Hello world. Second one.", 40),  # 下一句 final
        ]
        pipe, events, reader, translator, speaker = self._make_pipeline(
            script, tts=True, speech_engine="s2tt-2b", s2st_model="2b"
        )
        restore_calls: list[str] = []

        def fake_restore(text: str, lang: str = "auto") -> str:
            restore_calls.append(text)
            return "BROKEN"

        with mock.patch.object(
            LP, "live_captions_available", return_value=True
        ), mock.patch.object(
            model_cache, "get_asr", side_effect=AssertionError("WLC 不应加载本地 ASR")
        ), mock.patch.object(
            model_cache, "get_tts", side_effect=AssertionError("WLC 不应加载 TTS")
        ), mock.patch.object(
            model_cache, "get_translator", side_effect=AssertionError("已注入翻译器")
        ), mock.patch.object(
            pipe, "_make_source", side_effect=AssertionError("WLC 不应创建音源")
        ), mock.patch.object(LP, "restore_punctuation", fake_restore):
            try:
                pipe.start()
                self.assertTrue(pipe.running)
                self.assertEqual(
                    [t.name for t in pipe._threads],
                    ["live-asr", "live-mt", "live-echo"],
                    "WLC 模式只应有识别/翻译/直译三个线程，不能有采集线程",
                )
                self.assertIs(pipe._run_thread, pipe._threads[0])
                self.assertTrue(
                    events.wait_for(
                        lambda: len(events.translated_items) >= 2
                        and len(events.refined_items) >= 2
                        and any(s["segments"] == 2 for s in events.stats_data)
                    ),
                    f"没有等到翻译/精修事件: committed={events.committed_items} "
                    f"translated={events.translated_items} refined={events.refined_items} "
                    f"errors={events.errors}",
                )
                self.assertTrue(pipe._audio_q.empty(), "WLC 模式不应往音频队列放块")
                self.assertEqual(pipe._utt_items, [])
            finally:
                pipe.stop(timeout=2.0)

        self.assertEqual(events.errors, [])
        # 旧基线 "Old sentence." 不翻译；只翻新说的两句（顺序保持）
        self.assertEqual(
            events.committed_items,
            [(1, "Hello world."), (2, "Second one.")],
            f"提交文本/段号不对: {events.committed_items}",
        )
        self.assertEqual(
            [(seg, src, dst) for seg, src, dst, _ in events.translated_items],
            [
                (1, "Hello world.", "ZH:Hello world."),
                (2, "Second one.", "ZH:Second one."),
            ],
        )
        # S2TT 配置在 WLC 下不采集音频：走 _finish_utterance 的本地整句精修回退
        self.assertEqual(
            [(r[1], r[2], r[3]) for r in events.refined_items],
            [([1], "Hello world.", "ZH:Hello world."), ([2], "Second one.", "ZH:Second one.")],
            f"精修事件不对: {events.refined_items}",
        )
        # partial：半句实时显示，提交前清空当前段
        self.assertIn((1, "Hello world"), events.partial_items)
        self.assertIn((2, "Second one"), events.partial_items)
        self.assertIn((1, ""), events.partial_items)
        self.assertIn((2, ""), events.partial_items)
        # WLC 文本自带标点：不再调用补标点模块，原句不被改坏
        self.assertEqual(restore_calls, [], "WLC 模式不应再补标点")
        self.assertTrue(all("BROKEN" not in text for _, text in events.committed_items))
        # 不加载/不播报 TTS：即使注入了 speaker、cfg.tts=True
        self.assertEqual(speaker.say_calls, [], "WLC 模式不应朗读")
        self.assertEqual(speaker.load_calls, 0)
        self.assertIsNone(pipe._asr)
        self.assertIsNone(pipe._source)
        self.assertIsNone(pipe._echo_client)
        self.assertIsNone(pipe._echo_player)
        # 停止时 stop() 只会往音频队列放一个结束哨兵；WLC 模式全程没有产生过音频块
        self.assertIsNone(pipe._audio_q.get_nowait())
        self.assertTrue(pipe._audio_q.empty())
        # 状态：WLC 模式说明 + 被忽略能力的提示 + 保留『同传已开始』前缀
        self.assertIn(LP.WLC_MODE_STATUS, events.statuses)
        self.assertIn(LP.WLC_TTS_IGNORED_STATUS, events.statuses)
        self.assertIn(LP.WLC_S2TT_IGNORED_STATUS, events.statuses)
        self.assertIn(LP.WLC_S2ST_IGNORED_STATUS, events.statuses)
        self.assertEqual(events.statuses[-1], LP.WLC_STARTED_STATUS)
        self.assertTrue(events.statuses[-1].startswith("同传已开始"))
        # 统计：有 stats 事件，audio_s=0、rtf=0（没有音频，也不累计 _asr_seconds）
        self.assertTrue(events.stats_data, "WLC 模式也应周期发送 stats")
        self.assertTrue(all(s["audio_s"] == 0.0 for s in events.stats_data))
        self.assertTrue(all(s["rtf"] == 0.0 for s in events.stats_data))
        self.assertEqual(max(s["segments"] for s in events.stats_data), 2)
        self.assertEqual(pipe._asr_seconds, 0.0)
        # 电平：启动时发一次 0，全程为 0
        self.assertTrue(events.levels)
        self.assertTrue(all(v == 0.0 for v in events.levels))
        # reader 线程约束：start()/read_text() 都在 live-asr 线程；stop(restore=True) 已被调用
        self.assertEqual(reader.start_calls, 1)
        self.assertEqual(reader.start_threads, ["live-asr"])
        self.assertEqual(set(reader.read_threads), {"live-asr"})
        self.assertTrue(reader.stop_calls, "停止后应调用 reader.stop")
        self.assertTrue(all(reader.stop_calls), "reader.stop 必须 restore=True")
        # 停止后状态
        self.assertFalse(pipe.running)
        self.assertEqual(pipe._threads, [])
        self.assertTrue(pipe._stop.is_set())

    def test_stop_flushes_trailing_partial(self) -> None:
        """显式停止时把稳定窗口未满/尚未收尾的尾句强制 final 并提交（不丢最后半句）。"""
        events = Events()
        tail = "trailing words without punctuation"
        reader = FakeReader("Old sentence.", [(tail, 10_000)])
        pipe = LivePipeline(
            make_cfg(asr_engine="live_captions", source="loopback"),
            events,
            translator=FakeTranslator(),
            captions=reader,
        )
        pipe.WLC_STABLE_S = 5.0
        pipe.WLC_IDLE_FLUSH_S = 5.0
        pipe.WLC_POLL_S = 0.01
        pipe.WLC_NO_TEXT_HINT_S = 0.05  # 新文字已收到，不应触发"无文字"提示
        with mock.patch.object(LP, "live_captions_available", return_value=True), mock.patch.object(
            model_cache, "get_asr", side_effect=AssertionError("WLC 不应加载本地 ASR")
        ):
            try:
                pipe.start()
                self.assertTrue(
                    events.wait_for(lambda: (1, tail) in events.partial_items),
                    f"没有看到尾句 partial: {events.partial_items}",
                )
                self.assertEqual(events.committed_items, [], "稳定窗口未满前不应提交")
                pipe.stop(timeout=2.0)
            finally:
                pipe.stop(timeout=2.0)
        self.assertEqual(events.errors, [])
        self.assertEqual(
            [text for _, text in events.committed_items],
            [tail],
            "停止时应把未完成的尾句收尾提交",
        )
        self.assertEqual(events.partial_items[-1][1], "", "尾句收尾后应清空 partial")
        self.assertNotIn(LP.WLC_NO_TEXT_HINT_STATUS, events.statuses)
        self.assertTrue(reader.stop_calls and all(reader.stop_calls))
        self.assertFalse(pipe.running)

    def test_no_new_text_hint_is_emitted_once(self) -> None:
        """启动后只有旧基线/空文本、长时间没有新字幕文字：发一次提示（旧基线不翻译）。"""
        events = Events()
        reader = FakeReader("Old sentence.", [("Old sentence.", 10_000)])
        pipe = LivePipeline(
            make_cfg(asr_engine="live_captions", source="loopback"),
            events,
            translator=FakeTranslator(),
            captions=reader,
        )
        pipe.WLC_POLL_S = 0.01
        pipe.WLC_NO_TEXT_HINT_S = 0.12  # 生产默认 8s，测试缩短
        with mock.patch.object(LP, "live_captions_available", return_value=True), mock.patch.object(
            model_cache, "get_asr", side_effect=AssertionError("WLC 不应加载本地 ASR")
        ):
            try:
                pipe.start()
                self.assertTrue(
                    events.hint_evt.wait(3.0),
                    f"没有发出无文字提示: statuses={events.statuses}",
                )
                time.sleep(0.15)
                self.assertEqual(
                    events.statuses.count(LP.WLC_NO_TEXT_HINT_STATUS),
                    1,
                    "无文字提示只应发一次，不能刷屏",
                )
                self.assertEqual(events.committed_items, [], "旧基线字幕不应被翻译")
            finally:
                pipe.stop(timeout=2.0)
        self.assertEqual(events.errors, [])
        hint = LP.WLC_NO_TEXT_HINT_STATUS
        for keyword in ("Windows 实时字幕", "源语言", "音频", "实时字幕"):
            self.assertIn(keyword, hint)

    def test_language_mismatch_warns_and_hint_names_current_language(self) -> None:
        """实时字幕是英语、源语言却是日语：启动后立刻提示实际语言；无文字提示也带语言名。"""
        events = Events()
        reader = FakeReader("Old sentence.", [("Old sentence.", 10_000)])
        reader.language_name = "英语(美国)"
        pipe = LivePipeline(
            make_cfg(asr_engine="live_captions", src_lang="ja"),
            events,
            translator=FakeTranslator(),
            captions=reader,
        )
        pipe.WLC_POLL_S = 0.01
        pipe.WLC_NO_TEXT_HINT_S = 0.12
        with mock.patch.object(LP, "live_captions_available", return_value=True), mock.patch.object(
            model_cache, "get_asr", side_effect=AssertionError("WLC 不应加载本地 ASR")
        ):
            try:
                pipe.start()
                self.assertTrue(
                    events.wait_for(
                        lambda: any("当前语言为「英语(美国)」" in s for s in events.statuses)
                    ),
                    f"应提示实时字幕语言与源语言不一致: {events.statuses}",
                )
                self.assertTrue(events.hint_evt.wait(3.0), f"未发出带语言名的提示: {events.statuses}")
                self.assertTrue(
                    any(
                        "当前实时字幕语言：英语(美国)" in s and "没有收到 Windows 实时字幕文字" in s
                        for s in events.statuses
                    ),
                    events.statuses,
                )
            finally:
                pipe.stop(timeout=2.0)
        self.assertEqual(events.errors, [])


# ------------------------------------------------------------------ asr_engine 选择 / 错误 / 回退
class AsrEngineSelectionTest(unittest.TestCase):
    def _pipe(self, **cfg_overrides):
        events = Events()
        pipe = LivePipeline(
            make_cfg(**cfg_overrides),
            events,
            translator=FakeTranslator(),
            captions=FakeReader("", [("X.", 1)]),
        )
        return pipe, events

    def test_resolve_asr_mode_matrix(self) -> None:
        with mock.patch.object(LP, "live_captions_available", return_value=True):
            pipe, _ = self._pipe(asr_engine="auto", source="loopback")
            self.assertEqual(pipe._resolve_asr_mode(), "live_captions")
            pipe._asr = FakeASR()  # 运行期/构造时注入的本地 ASR 优先
            self.assertEqual(pipe._resolve_asr_mode(), "local")
            pipe, _ = self._pipe(asr_engine="auto", source="file")
            self.assertEqual(pipe._resolve_asr_mode(), "local", "auto 下文件音源始终本地")
            pipe, _ = self._pipe(asr_engine="auto", source="window")
            self.assertEqual(pipe._resolve_asr_mode(), "live_captions")
            pipe, _ = self._pipe(asr_engine="local", source="loopback")
            self.assertEqual(pipe._resolve_asr_mode(), "local")
            pipe, _ = self._pipe(asr_engine="live_captions", source="loopback")
            self.assertEqual(pipe._resolve_asr_mode(), "live_captions")
            pipe._asr = FakeASR()
            self.assertEqual(
                pipe._resolve_asr_mode(), "live_captions", "显式 live_captions 强制 WLC"
            )
            pipe, _ = self._pipe(asr_engine="no-such-engine", source="loopback")
            self.assertEqual(pipe._resolve_asr_mode(), "live_captions", "未知值按 auto 处理")
        with mock.patch.object(LP, "live_captions_available", return_value=False):
            pipe, _ = self._pipe(asr_engine="auto", source="loopback")
            self.assertEqual(pipe._resolve_asr_mode(), "local", "系统不可用时 auto 回本地")
            pipe, _ = self._pipe(asr_engine="live_captions", source="loopback")
            self.assertEqual(pipe._resolve_asr_mode(), "live_captions")

    def test_auto_with_live_captions_available_uses_wlc(self) -> None:
        events = Events()
        reader = FakeReader("", [("Auto sentence.", 60)])
        pipe = LivePipeline(
            make_cfg(asr_engine="auto", source="loopback"),
            events,
            translator=FakeTranslator(),
            captions=reader,
        )
        pipe.WLC_STABLE_S = 0.03
        pipe.WLC_POLL_S = 0.01
        pipe.WLC_NO_TEXT_HINT_S = 100.0
        called = threading.Event()

        def fail_get_asr(*_args, **_kwargs):
            called.set()
            raise AssertionError("auto 选中 WLC 后不应加载本地 ASR")

        with mock.patch.object(LP, "live_captions_available", return_value=True), mock.patch.object(
            model_cache, "get_asr", side_effect=fail_get_asr
        ):
            try:
                pipe.start()
                self.assertTrue(
                    events.wait_for(lambda: bool(events.translated_items)),
                    f"auto 没有走 WLC: statuses={events.statuses} errors={events.errors}",
                )
            finally:
                pipe.stop(timeout=2.0)
        self.assertEqual(events.errors, [])
        self.assertFalse(called.is_set(), "不应调用 model_cache.get_asr")
        self.assertEqual(events.committed_items, [(1, "Auto sentence.")])
        self.assertEqual(
            events.translated_items[0][1:3], ("Auto sentence.", "ZH:Auto sentence.")
        )
        self.assertEqual(reader.start_calls, 1)
        self.assertEqual(events.statuses[-1], LP.WLC_STARTED_STATUS)
        self.assertIsNone(pipe._asr)
        self.assertIsNone(pipe._source)

    def test_auto_unavailable_or_file_stays_on_local_path(self) -> None:
        """auto + 不可用，或 auto + 文件音源：走原有本地流式 ASR 路径，不启动 reader。"""
        for source, available in (("loopback", False), ("file", True)):
            with self.subTest(source=source, available=available):
                events = Events()
                reader = FakeReader("Old.", [("Old.", 10)])
                asr = FakeASR("local words")
                seg = PieceSegmenter(["local words"])
                src = FakeSource([LOUD])
                cfg = make_cfg(
                    asr_engine="auto",
                    source=source,
                    file_path="demo.wav",
                    refine=False,
                    punctuation=False,
                )
                pipe = LivePipeline(
                    cfg,
                    events,
                    translator=FakeTranslator(),
                    segmenter=seg,
                    source=src,
                    captions=reader,
                )
                with mock.patch.object(
                    LP, "live_captions_available", return_value=available
                ), mock.patch.object(
                    model_cache, "get_asr", return_value=asr
                ) as get_asr, mock.patch.object(
                    model_cache, "get_tts", side_effect=AssertionError("未启用 TTS")
                ):
                    try:
                        pipe.start()
                        self.assertTrue(
                            events.wait_for(lambda: bool(events.translated_items)),
                            f"本地路径没有产出译文: statuses={events.statuses} "
                            f"errors={events.errors}",
                        )
                    finally:
                        pipe.stop(timeout=2.0)
                self.assertEqual(events.errors, [])
                self.assertEqual(pipe._asr_mode, "local")
                get_asr.assert_called_once_with(cfg.num_threads)
                self.assertIs(pipe._asr, asr)
                self.assertEqual([text for _, text in events.committed_items], ["local words"])
                self.assertEqual(
                    events.translated_items[0][1:3], ("local words", "ZH:local words")
                )
                self.assertTrue(src.started, "本地路径应启动音源")
                self.assertTrue(any(s.startswith("同传已开始") for s in events.statuses))
                self.assertEqual(reader.start_calls, 0, "auto 走本地时不应启动 WLC reader")
                self.assertEqual(reader.read_count, 0)
                self.assertEqual(pipe._captions_reader, reader)
                self.assertFalse(pipe._captions_mode_active)
                self.assertEqual(pipe._threads, [])
                self.assertFalse(pipe.running)

    def test_live_captions_with_file_source_errors_without_starting(self) -> None:
        events = Events()
        translator = FakeTranslator()
        reader = FakeReader("", [("X.", 5)])
        pipe = LivePipeline(
            make_cfg(asr_engine="live_captions", source="file", file_path="demo.wav"),
            events,
            translator=translator,
            captions=reader,
        )
        with mock.patch.object(LP, "live_captions_available", return_value=True), mock.patch.object(
            model_cache, "get_asr", side_effect=AssertionError("不应加载本地 ASR")
        ):
            with self.assertRaises(LiveCaptionsError) as ctx:
                pipe.start()
        message = str(ctx.exception)
        self.assertIn("实时字幕不能识别音频文件", message)
        self.assertIn("本地流式 ASR", message)
        self.assertEqual(events.errors, [LP.WLC_FILE_ERROR])
        self.assertIn("音频文件", LP.WLC_FILE_ERROR)
        self.assertIn("本地流式 ASR", LP.WLC_FILE_ERROR)
        self.assertEqual(translator.load_calls, 0, "文件音源校验应在加载模型之前失败")
        self.assertIsNone(pipe._asr)
        self.assertIsNone(pipe._source)
        self.assertEqual(pipe._threads, [])
        self.assertFalse(pipe.running)
        self.assertEqual(reader.start_calls, 0)
        self.assertEqual(reader.stop_calls, [])

    def test_live_captions_unavailable_reports_actionable_error(self) -> None:
        events = Events()
        pipe = LivePipeline(
            make_cfg(asr_engine="live_captions", source="loopback"),
            events,
            translator=FakeTranslator(),
        )
        with mock.patch.object(LP, "live_captions_available", return_value=False), mock.patch.object(
            model_cache, "get_asr", side_effect=AssertionError("不应加载本地 ASR")
        ):
            with self.assertRaises(LiveCaptionsError) as ctx:
                pipe.start()
        self.assertEqual(events.errors, [LP.WLC_UNAVAILABLE_ERROR])
        self.assertIn("实时字幕", str(ctx.exception))
        self.assertIn("本地流式 ASR", str(ctx.exception))
        self.assertIn("本地流式 ASR", LP.WLC_UNAVAILABLE_ERROR)
        self.assertEqual(pipe._threads, [])
        self.assertFalse(pipe.running)
        self.assertIsNone(pipe._captions_reader, "不可用时应直接报错，不创建 reader")

    def test_live_captions_start_failure_reports_error_and_stops(self) -> None:
        """显式 live_captions：reader.start() 抛 LiveCaptionsError → 报识别失败并停止，不自动回退。"""
        events = Events()
        reader = FakeReader("", start_error=LiveCaptionsError("模拟：未启用实时字幕"))
        pipe = LivePipeline(
            make_cfg(asr_engine="live_captions", source="loopback"),
            events,
            translator=FakeTranslator(),
            captions=reader,
        )
        with mock.patch.object(LP, "live_captions_available", return_value=True), mock.patch.object(
            model_cache,
            "get_asr",
            side_effect=AssertionError("显式 live_captions 失败不应回退加载本地 ASR"),
        ):
            try:
                pipe.start()
                self.assertTrue(
                    events.wait_for(lambda: bool(events.errors)),
                    f"没有报识别失败: statuses={events.statuses}",
                )
                deadline = time.monotonic() + 2.0
                while pipe.running and time.monotonic() < deadline:
                    time.sleep(0.01)
            finally:
                pipe.stop(timeout=2.0)
        self.assertEqual(events.errors, ["识别失败：模拟：未启用实时字幕"])
        self.assertTrue(pipe._stop.is_set())
        self.assertEqual(reader.start_calls, 1)
        self.assertTrue(reader.stop_calls, "启动失败后也应恢复实时字幕窗口")
        self.assertTrue(all(reader.stop_calls))
        self.assertIsNone(pipe._asr, "显式 live_captions 不应回退本地 ASR")
        self.assertIsNone(pipe._source)
        self.assertFalse(pipe.running)
        self.assertEqual(pipe._threads, [])

    def test_auto_falls_back_to_local_asr_when_reader_start_fails(self) -> None:
        """auto 选中的 WLC 启动失败（LiveCaptionsError）：提示后加载本地 ASR/音源并继续本地识别。"""
        events = Events()
        reader = FakeReader("", start_error=LiveCaptionsError("模拟：实时字幕启动失败"))
        asr = FakeASR("local words")
        seg = PieceSegmenter(["local words"])
        src = FakeSource([LOUD])
        cfg = make_cfg(
            asr_engine="auto", source="loopback", refine=False, punctuation=False, tts=False
        )
        pipe = LivePipeline(
            cfg,
            events,
            translator=FakeTranslator(),
            segmenter=seg,
            source=src,
            captions=reader,
        )
        fallback = LP.WLC_FALLBACK_STATUS.format(reason="模拟：实时字幕启动失败")
        with mock.patch.object(LP, "live_captions_available", return_value=True), mock.patch.object(
            model_cache, "get_asr", return_value=asr
        ) as get_asr, mock.patch.object(
            model_cache, "get_tts", side_effect=AssertionError("未启用 TTS")
        ):
            try:
                pipe.start()
                self.assertTrue(
                    events.wait_for(lambda: bool(events.translated_items)),
                    f"auto 回退本地后没有产出译文: statuses={events.statuses} "
                    f"errors={events.errors}",
                )
                self.assertIn(
                    "live-capture",
                    [t.name for t in pipe._threads],
                    "回退本地后应补起采集线程",
                )
                deadline = time.monotonic() + 3.0
                while pipe.running and time.monotonic() < deadline:
                    time.sleep(0.01)
            finally:
                pipe.stop(timeout=2.0)
        self.assertEqual(events.errors, [])
        self.assertEqual(events.statuses.count(fallback), 1)
        self.assertIn(fallback, events.statuses)
        self.assertIn("回退本地流式 ASR", fallback)
        self.assertEqual(pipe._asr_mode, "local")
        get_asr.assert_called_once_with(cfg.num_threads)
        self.assertIs(pipe._asr, asr)
        self.assertEqual(asr.load_calls, 0, "is_ready=True 的 ASR 不应重复 load")
        self.assertEqual(events.committed_items, [(1, "local words")])
        self.assertEqual(
            events.translated_items[0][1:3], ("local words", "ZH:local words")
        )
        self.assertTrue(src.started, "回退后应启动本地音源")
        self.assertTrue(src.stopped, "本地音源结束后应停止")
        self.assertTrue(reader.stop_calls and all(reader.stop_calls))
        self.assertIn("音频已结束", events.statuses)
        self.assertFalse(pipe.running)
        self.assertEqual(pipe._threads, [])
        self.assertTrue(pipe._stop.is_set())


if __name__ == "__main__":
    unittest.main(verbosity=2)
