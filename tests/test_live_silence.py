"""实时流水线细节测试：输入电平、静音自动暂停、断句补标点（无需模型 / 音频硬件）。

用法（项目根目录）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_live_silence

全部用假 ASR / 假切分器 / 假音源驱动真实循环代码，CI 里只需要 numpy。
"""
from __future__ import annotations

import queue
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
from app.engine.live_pipeline import (  # noqa: E402
    LivePipeline,
    _LevelTracker,
    _SilenceGate,
    _rms_amplitude,
    _rms_level,
    _smooth_level,
)
from app.models import LiveConfig  # noqa: E402

try:  # 控制器依赖 PySide6；缺失时只跳过控制器相关用例
    from app.controllers import live_controller as LC  # noqa: E402
except Exception:  # noqa: BLE001
    LC = None

SILENCE = np.zeros(1600, dtype=np.float32)  # 100ms @16k，RMS=0
LOUD = np.full(1600, 0.2, dtype=np.float32)  # RMS=0.2 ≈ -14 dBFS，远高于恢复阈值


# ------------------------------------------------------------------ 测试替身
class Events:
    """LivePipeline 事件协议的最小实现；故意没有 level，验证旧事件对象仍兼容。"""

    def __init__(self) -> None:
        # 注意：不能和事件方法同名（partial/committed/...），否则会遮蔽方法
        self.partial_items: list[tuple] = []
        self.committed_items: list[tuple] = []
        self.translated_items: list[tuple] = []
        self.refined_items: list[tuple] = []
        self.statuses: list[str] = []
        self.errors: list[str] = []
        self.stats_data: list[dict] = []

    def partial(self, seg_id, text) -> None:
        self.partial_items.append((seg_id, text))

    def committed(self, seg_id, text) -> None:
        self.committed_items.append((seg_id, text))

    def translated(self, *args) -> None:
        self.translated_items.append(args)

    def refined(self, *args) -> None:
        self.refined_items.append(args)

    def status(self, message) -> None:
        self.statuses.append(str(message))

    def error(self, message) -> None:
        self.errors.append(str(message))

    def stats(self, data) -> None:
        self.stats_data.append(dict(data))


class LevelEvents(Events):
    def __init__(self) -> None:
        super().__init__()
        self.levels: list[float] = []

    def level(self, value) -> None:
        self.levels.append(float(value))


class FakeStream:
    def __init__(self, owner: "FakeASR") -> None:
        self.owner = owner
        self.text_value = owner.text_value
        self.accepted: list[np.ndarray] = []
        self.resets = 0

    def accept(self, chunk) -> None:
        arr = np.asarray(chunk, dtype=np.float32)
        self.accepted.append(arr.copy())
        self.owner.accepted_shapes.append(int(arr.size))

    def decode(self) -> str:
        return self.text_value

    def text(self) -> str:
        return self.text_value

    def is_endpoint(self) -> bool:
        return False

    def reset(self) -> None:
        self.resets += 1
        self.owner.resets += 1


class FakeASR:
    def __init__(self, text_value: str = "") -> None:
        self.text_value = text_value
        self.streams: list[FakeStream] = []
        self.accepted_shapes: list[int] = []
        self.resets = 0

    def new_stream(self) -> FakeStream:
        stream = FakeStream(self)
        self.streams.append(stream)
        return stream


class FakeSegmenter:
    def __init__(self) -> None:
        self.resets = 0
        self.updates: list[tuple] = []

    def reset(self) -> None:
        self.resets += 1

    def update(self, text, now, endpoint=False):
        self.updates.append((text, now, endpoint))
        return []

    def flush(self, now) -> str:
        return ""


class PieceSegmenter(FakeSegmenter):
    """update 时依次吐出预置的"已提交片段"，用来验证补标点只作用于整句。"""

    def __init__(self, pieces: list[str]) -> None:
        super().__init__()
        self.pieces = list(pieces)

    def update(self, text, now, endpoint=False):
        super().update(text, now, endpoint=endpoint)
        if self.pieces:
            return [self.pieces.pop(0)]
        return []


class FakeSource:
    """最小音源：模拟实时/文件音源读出若干块后 finished（不碰声卡）。"""

    def __init__(self, blocks) -> None:
        self.blocks = list(blocks)
        self.finished = False

    def read(self, timeout: float = 0.25):
        if self.blocks:
            return self.blocks.pop(0)
        self.finished = True
        return None

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


class PacedQueue:
    """按 (item, delay) 依次返回的假 _audio_q；None 表示音频结束。"""

    def __init__(self, items) -> None:
        self.items = list(items)

    def get(self, timeout=None):
        item, delay = self.items.pop(0)
        if delay:
            time.sleep(delay)
        return item

    def put_nowait(self, item) -> None:
        self.items.append((item, 0.0))


class BlockingSilenceQueue:
    """先按节奏返回若干静音块，之后阻塞等 stop() 通过 put_nowait 放哨兵。"""

    def __init__(self, block, count: int = 3, delay: float = 0.02) -> None:
        self.block = block
        self.left = count
        self.delay = delay
        self._q: queue.Queue = queue.Queue()

    def get(self, timeout: float = 0.15):
        if self.left > 0:
            self.left -= 1
            time.sleep(self.delay)
            return self.block
        return self._q.get(timeout=timeout)

    def put_nowait(self, item) -> None:
        self._q.put_nowait(item)


def make_pipeline(events=None, **cfg_overrides) -> LivePipeline:
    cfg = LiveConfig(
        source="file",
        file_path="",
        src_lang="zh",
        tgt_lang="en",
        tts=False,
        refine=False,
        pause_on_silence=True,
        punctuation=False,
    )
    for key, value in cfg_overrides.items():
        setattr(cfg, key, value)
    pipe = LivePipeline(cfg, events if events is not None else Events())
    pipe._asr = FakeASR()
    pipe._segmenter = FakeSegmenter()
    return pipe


# ------------------------------------------------------------------ 电平
class RmsLevelTest(unittest.TestCase):
    def test_rms_amplitude(self) -> None:
        self.assertEqual(_rms_amplitude(np.zeros(0, dtype=np.float32)), 0.0)
        self.assertAlmostEqual(
            _rms_amplitude(np.full(100, 0.25, dtype=np.float32)), 0.25, places=6
        )
        self.assertAlmostEqual(
            _rms_amplitude(np.array([0.0, 2.0], dtype=np.float32)), 2 ** 0.5, places=5
        )
        self.assertEqual(_rms_amplitude(np.array([np.nan, 0.5], dtype=np.float32)), 0.0)

    def test_rms_level_mapping(self) -> None:
        self.assertEqual(_rms_level(np.zeros(0, dtype=np.float32)), 0.0)
        self.assertEqual(_rms_level(np.zeros(1600, dtype=np.float32)), 0.0)
        # 满幅常量 → RMS=1 → 0 dBFS → 1.0；超过 0 dBFS 截断到 1
        self.assertEqual(_rms_level(np.ones(1600, dtype=np.float32)), 1.0)
        self.assertEqual(_rms_level(np.full(1600, 2.0, dtype=np.float32)), 1.0)
        # 映射公式 clamp((db + 60) / 60, 0, 1)：-30 dBFS → 0.5，-60 dBFS → 0
        self.assertAlmostEqual(
            _rms_level(np.full(1600, 10 ** (-30 / 20), dtype=np.float32)), 0.5, delta=0.002
        )
        self.assertAlmostEqual(
            _rms_level(np.full(1600, 10 ** (-60 / 20), dtype=np.float32)), 0.0, delta=0.002
        )
        self.assertEqual(_rms_level(np.full(1600, 0.0005, dtype=np.float32)), 0.0)
        # 随幅值单调递增
        amps = [0.001, 0.003, 0.01, 0.05, 0.2, 0.8]
        levels = [_rms_level(np.full(160, a, dtype=np.float32)) for a in amps]
        self.assertEqual(levels, sorted(levels))
        # 非有限值按静音处理，不产生 NaN 电平
        self.assertEqual(_rms_level(np.array([np.nan, 0.5], dtype=np.float32)), 0.0)

    def test_smooth_level_fast_attack_slow_release(self) -> None:
        up = _smooth_level(0.0, 1.0)
        self.assertGreater(up, 0.5)  # 快起
        self.assertLess(up, 1.0)
        down = _smooth_level(1.0, 0.0)
        self.assertLess(down, 1.0)
        self.assertGreater(down, 0.5)  # 慢落
        self.assertEqual(_smooth_level(0.4, 0.4), 0.4)

    def test_level_tracker_throttles_to_about_12_per_second(self) -> None:
        tracker = _LevelTracker()
        loud = np.ones(160, dtype=np.float32)
        values = []
        for i in range(101):  # 0..1.00s，每 10ms 喂一块
            value = tracker.feed(loud, i * 0.01)
            if value is not None:
                values.append(value)
        self.assertGreaterEqual(len(values), 10)
        self.assertLessEqual(len(values), 13)  # 1 秒窗口含 t=0 首帧，约 12 次
        self.assertTrue(all(0.0 <= v <= 1.0 for v in values))
        # 间隔内的块被限频丢弃，不重复发
        tracker.reset()
        self.assertIsNotNone(tracker.feed(loud, 0.0))
        self.assertIsNone(tracker.feed(loud, 0.02))
        self.assertIsNone(tracker.feed(loud, 0.05))
        self.assertIsNotNone(tracker.feed(loud, 0.09))

    def test_level_tracker_attacks_fast_and_releases_slowly(self) -> None:
        tracker = _LevelTracker()
        loud = np.ones(160, dtype=np.float32)
        silent = np.zeros(160, dtype=np.float32)
        v1 = tracker.feed(loud, 0.0)
        v2 = tracker.feed(loud, 0.2)
        self.assertIsNotNone(v1)
        self.assertIsNotNone(v2)
        self.assertGreater(v2, v1)
        self.assertLess(v1, 1.0)
        v3 = tracker.feed(silent, 0.4)
        self.assertLess(v3, v2)
        self.assertGreater(v3, 0.0)  # 一阶慢落，不会一步归零
        prev = v3
        for i in range(20):  # 持续静音后逐步衰减到接近 0
            cur = tracker.feed(silent, 0.6 + i * 0.2)
            self.assertLess(cur, prev)
            prev = cur
        self.assertLess(prev, 0.05)


class CaptureLevelTest(unittest.TestCase):
    def test_level_emitted_from_capture_loop(self) -> None:
        """电平在采集循环里算，对文件音源/设备音源一视同仁。"""
        events = LevelEvents()
        pipe = make_pipeline(events)
        pipe._source = FakeSource([LOUD * 0.5, np.zeros(1600, dtype=np.float32), LOUD])
        pipe._stop.clear()
        pipe._capture_loop()
        self.assertEqual(events.errors, [])
        self.assertTrue(events.levels, "采集循环没有发出任何电平")
        self.assertTrue(all(0.0 <= v <= 1.0 for v in events.levels))
        # 采集循环把块和结束哨兵照常放进队列
        drained = []
        while True:
            item = pipe._audio_q.get_nowait()
            if item is None:
                break
            drained.append(item)
        self.assertEqual(len(drained), 3)

    def test_events_without_level_method_still_work(self) -> None:
        """旧事件对象没有 level() 时不能崩（level 是可选事件）。"""
        events = Events()
        pipe = make_pipeline(events)
        pipe._source = FakeSource([LOUD])
        pipe._stop.clear()
        pipe._capture_loop()
        self.assertEqual(events.errors, [])

    def test_run_loop_emits_zero_level_when_audio_ends(self) -> None:
        events = LevelEvents()
        pipe = make_pipeline(events)
        pipe._level_last = 0.42  # 模拟采集线程刚发过非零电平
        pipe._audio_q = queue.Queue()
        pipe._audio_q.put(None)
        pipe._run_loop()
        self.assertEqual(events.levels, [0.0])
        self.assertIn("音频已结束", events.statuses)
        self.assertTrue(pipe._stop.is_set())


# ------------------------------------------------------------------ 静音门控纯逻辑
class SilenceGateTest(unittest.TestCase):
    def test_requires_sustained_continuous_silence(self) -> None:
        gate = _SilenceGate(threshold=0.003, resume=0.01, pause_s=6.0)
        self.assertIsNone(gate.feed(0.0, 0.0))
        self.assertIsNone(gate.feed(0.0, 5.99))
        self.assertIsNone(gate.feed(0.02, 6.5))  # 中途有声音：静音计时清零
        self.assertIsNone(gate.feed(0.0, 7.0))
        self.assertIsNone(gate.feed(0.0, 12.99))
        self.assertEqual(gate.feed(0.0, 13.0), "pause")
        self.assertTrue(gate.paused)

    def test_pause_fires_once_then_resume_with_hysteresis(self) -> None:
        gate = _SilenceGate(threshold=0.003, resume=0.01, pause_s=6.0)
        gate.feed(0.0, 0.0)
        self.assertEqual(gate.feed(0.0, 6.0), "pause")
        for t in (6.1, 7.0, 100.0):
            self.assertIsNone(gate.feed(0.0, t))
        self.assertIsNone(gate.feed(0.005, 101.0))  # 高于静音阈值但不到恢复阈值：仍暂停
        self.assertTrue(gate.paused)
        self.assertEqual(gate.feed(0.01, 102.0), "resume")  # 达到恢复阈值即恢复
        self.assertFalse(gate.paused)
        self.assertIsNone(gate.feed(0.2, 103.0))  # 只报一次 resume
        # 恢复后重新累计：再次静音 6 秒才会再次 pause
        self.assertIsNone(gate.feed(0.0, 104.0))
        self.assertIsNone(gate.feed(0.0, 109.99))
        self.assertEqual(gate.feed(0.0, 110.0), "pause")

    def test_threshold_is_strictly_below(self) -> None:
        gate = _SilenceGate(threshold=0.003, resume=0.01, pause_s=1.0)
        gate.feed(0.0, 0.0)
        # 恰好等于阈值算"有声"：清零静音计时
        self.assertIsNone(gate.feed(0.003, 0.8))
        self.assertIsNone(gate.feed(0.0, 1.0))
        self.assertEqual(gate.feed(0.0, 2.0), "pause")

    def test_reset_clears_state(self) -> None:
        gate = _SilenceGate(pause_s=1.0)
        gate.feed(0.0, 0.0)
        gate.feed(0.0, 1.0)
        self.assertTrue(gate.paused)
        gate.reset()
        self.assertFalse(gate.paused)
        self.assertIsNone(gate.silent_since)
        self.assertIsNone(gate.feed(0.0, 500.0))  # 新一轮需要重新累计 1 秒
        self.assertEqual(gate.feed(0.0, 501.0), "pause")


# ------------------------------------------------------------------ 静音门控接进 ASR 循环
class SilenceRunLoopTest(unittest.TestCase):
    def test_silence_pauses_once_then_loud_block_resumes_and_resets(self) -> None:
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.SILENCE_PAUSE_S = 0.03  # 实例级调参：缩短等待，测试不必真等 6 秒
        pipe._audio_q = PacedQueue(
            [
                (SILENCE, 0.0),
                (SILENCE, 0.02),
                (SILENCE, 0.02),
                (SILENCE, 0.0),  # 暂停生效后应被丢弃
                (LOUD, 0.0),  # 恢复阈值以上：重新喂 ASR
                (None, 0.0),
            ]
        )
        pipe._run_loop_body()
        self.assertEqual(events.errors, [])
        self.assertEqual(events.statuses.count(LP.SILENCE_PAUSED_STATUS), 1)
        self.assertEqual(events.statuses.count(LP.SILENCE_RESUMED_STATUS), 1)
        self.assertLess(
            events.statuses.index(LP.SILENCE_PAUSED_STATUS),
            events.statuses.index(LP.SILENCE_RESUMED_STATUS),
        )
        stream = pipe._asr.streams[0]
        loud_accepted = [c for c in stream.accepted if float(np.max(np.abs(c))) > 0.05]
        self.assertEqual(len(loud_accepted), 1, "恢复后的声音块应且只应喂给 ASR 一次")
        self.assertLessEqual(len(stream.accepted), 3, "暂停后不应再把静音块喂给 ASR")
        self.assertGreaterEqual(stream.resets, 2, "暂停收尾与恢复前都应重置识别流")
        self.assertGreaterEqual(pipe._segmenter.resets, 2)
        self.assertFalse(pipe._silence_gate.paused)

    def test_pause_on_silence_false_keeps_old_behavior(self) -> None:
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=False)
        pipe.SILENCE_PAUSE_S = 0.0  # 若误用门控，第一块静音就会立刻暂停
        pipe._audio_q = PacedQueue(
            [(SILENCE, 0.01), (SILENCE, 0.01), (SILENCE, 0.01), (SILENCE, 0.01), (None, 0.0)]
        )
        pipe._run_loop_body()
        self.assertEqual(events.errors, [])
        self.assertFalse(any("静音中" in s for s in events.statuses))
        self.assertFalse(any("恢复识别" in s for s in events.statuses))
        stream = pipe._asr.streams[0]
        self.assertEqual(len(stream.accepted), 4, "关闭开关时静音块应全部照旧喂给 ASR")
        self.assertEqual(stream.resets, 0)
        self.assertFalse(pipe._silence_gate.paused)

    def test_stop_while_paused_returns_promptly(self) -> None:
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.SILENCE_PAUSE_S = 0.03
        pipe._audio_q = BlockingSilenceQueue(SILENCE, count=3, delay=0.02)
        thread = threading.Thread(target=pipe._run_loop_body, name="test-live-asr", daemon=True)
        pipe._threads = [thread]
        try:
            thread.start()
            deadline = time.monotonic() + 3.0
            while (
                time.monotonic() < deadline
                and LP.SILENCE_PAUSED_STATUS not in events.statuses
            ):
                time.sleep(0.01)
            self.assertIn(LP.SILENCE_PAUSED_STATUS, events.statuses, "没有进入静音暂停")
            t0 = time.perf_counter()
            pipe.stop(timeout=1.0)
            elapsed = time.perf_counter() - t0
        finally:
            pipe._stop.set()
            thread.join(timeout=2.0)
        self.assertFalse(thread.is_alive(), "暂停中 stop() 后识别线程未退出")
        self.assertLess(elapsed, 0.8, f"暂停中 stop() 耗时过长: {elapsed:.3f}s")
        self.assertFalse(pipe.running)
        self.assertEqual(pipe._threads, [])
        self.assertTrue(pipe._stop.is_set())


# ------------------------------------------------------------------ 断句补标点
class PunctuationTest(unittest.TestCase):
    def test_committed_text_punctuated_only_when_enabled(self) -> None:
        calls: list[tuple] = []

        def fake_restore(text: str, lang: str = "auto") -> str:
            calls.append((text, lang))
            return text + "。"

        events = Events()
        pipe = make_pipeline(events, punctuation=True, src_lang="zh")
        with mock.patch.object(LP, "restore_punctuation", fake_restore):
            pipe._submit(1, "你好")
            self.assertEqual(events.committed_items, [(1, "你好。")])
            # 送翻译的也是补过标点的整句
            seg_id, queued, _, _ = pipe._mt_q.get_nowait()
            self.assertEqual((seg_id, queued), (1, "你好。"))
            self.assertEqual(calls, [("你好", "zh")])

            events_off = Events()
            pipe_off = make_pipeline(events_off, punctuation=False, src_lang="zh")
            pipe_off._submit(1, "你好")
            self.assertEqual(events_off.committed_items, [(1, "你好")])
            self.assertEqual(calls, [("你好", "zh")], "关闭 punctuation 时不应调用补标点")

            # 旧配置对象没有 punctuation 字段时按默认 True 处理
            events_compat = Events()
            pipe_compat = make_pipeline(events_compat, punctuation=True)
            delattr(pipe_compat.cfg, "punctuation")
            pipe_compat._submit(2, "再见")
            self.assertEqual(events_compat.committed_items, [(2, "再见。")])

    def test_punctuation_failure_falls_back_to_identity(self) -> None:
        events = Events()
        pipe = make_pipeline(events, punctuation=True, src_lang="zh")
        with mock.patch.object(LP, "restore_punctuation", side_effect=RuntimeError("boom")):
            pipe._submit(1, "原文")
        self.assertEqual(events.committed_items, [(1, "原文")])
        # 空文本/空回归结果也不应吞掉原文
        with mock.patch.object(LP, "restore_punctuation", return_value="   "):
            self.assertEqual(pipe._apply_punctuation("原文"), "原文")
        self.assertEqual(pipe._apply_punctuation(""), "")

    def test_partials_stay_raw_while_committed_is_punctuated(self) -> None:
        events = Events()
        pipe = make_pipeline(events, punctuation=True, src_lang="zh")
        pipe._asr = FakeASR(text_value="你好")
        pipe._segmenter = PieceSegmenter(["你好"])
        pipe._audio_q = PacedQueue([(LOUD, 0.0), (None, 0.0)])

        def fake_restore(text: str, lang: str = "auto") -> str:
            return text + "。"

        with mock.patch.object(LP, "restore_punctuation", fake_restore):
            pipe._run_loop_body()
        self.assertIn((1, "你好"), events.partial_items, "partial 必须保持 ASR 原始文本")
        self.assertEqual(events.committed_items, [(1, "你好。")])

    def test_runtime_cfg_swap_takes_effect_for_next_submit(self) -> None:
        """模拟 LiveController.update_config() 直接替换 cfg：下一句立即按新开关处理。"""
        events = Events()
        pipe = make_pipeline(events, punctuation=True, src_lang="zh")
        with mock.patch.object(LP, "restore_punctuation", lambda text, lang="auto": text + "。"):
            pipe._submit(1, "一")
            new_cfg = LiveConfig(
                source="file",
                file_path="",
                src_lang="zh",
                tgt_lang="en",
                tts=False,
                refine=False,
                pause_on_silence=True,
                punctuation=False,
            )
            pipe.cfg = new_cfg
            pipe._submit(2, "二")
        self.assertEqual(events.committed_items, [(1, "一。"), (2, "二")])


# ------------------------------------------------------------------ 设备回退
class SourceFallbackTest(unittest.TestCase):
    """保存的设备 id 失效 / 枚举异常时回退默认设备（不打开真实声卡）。"""

    def test_missing_saved_microphone_falls_back_to_default(self) -> None:
        from app.engine import audio as audio_mod

        pipe = make_pipeline(Events())
        pipe.cfg.source = "mic"
        pipe.cfg.device_id = "已拔掉的麦克风"
        with mock.patch.object(audio_mod, "find_device", return_value=None) as find, mock.patch.object(
            audio_mod, "MicSource", return_value="mic-src"
        ) as mic_cls:
            self.assertEqual(pipe._make_source(), "mic-src")
        find.assert_called_once()
        self.assertFalse(find.call_args.kwargs.get("include_loopback", True))
        mic_cls.assert_called_once_with(None)

    def test_loopback_enumeration_error_falls_back_to_default(self) -> None:
        from app.engine import audio as audio_mod

        pipe = make_pipeline(Events())
        pipe.cfg.source = "loopback"
        pipe.cfg.device_id = "stale-id"
        with mock.patch.object(
            audio_mod, "find_device", side_effect=RuntimeError("enum boom")
        ), mock.patch.object(audio_mod, "LoopbackSource", return_value="loop-src") as loop_cls:
            self.assertEqual(pipe._make_source(), "loop-src")
        loop_cls.assert_called_once_with(None)


# ------------------------------------------------------------------ 控制器转发
@unittest.skipIf(LC is None, "PySide6 不可用，跳过控制器电平转发测试")
class ControllerLevelTest(unittest.TestCase):
    def test_events_level_forwards_to_controller_signal(self) -> None:
        class DummySignal:
            def __init__(self) -> None:
                self.args: list[tuple] = []

            def emit(self, *args) -> None:
                self.args.append(args)

        class DummyCtrl:
            def __init__(self) -> None:
                self.level = DummySignal()

        ctrl = DummyCtrl()
        LC._Events(ctrl).level(0.42)
        self.assertEqual(ctrl.level.args, [(0.42,)])
        self.assertTrue(hasattr(LC.LiveController, "level"), "LiveController 缺少 level 信号")


if __name__ == "__main__":
    unittest.main(verbosity=2)
