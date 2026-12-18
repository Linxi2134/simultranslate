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
import types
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
# 低增益人声/小音量回放：RMS 0.006–0.008 ≈ -44.4 ~ -41.9 dBFS（旧恢复阈值 0.01 达不到）
QUIET_A = np.full(1600, 0.006, dtype=np.float32)
QUIET_B = np.full(1600, 0.007, dtype=np.float32)
QUIET_C = np.full(1600, 0.008, dtype=np.float32)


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


class FakeClock:
    """可手动推进的假单调时钟；用来替换 live_pipeline 里的 time.monotonic。"""

    def __init__(self, start: float | None = None) -> None:
        self.t = time.monotonic() if start is None else float(start)

    def __call__(self) -> float:
        return self.t


class TimedEvents(Events):
    """额外记录每条 status 发出时的假时钟读数（验证无声音提示出现的时机）。"""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__()
        self.clock = clock
        self.status_times: list[tuple[str, float]] = []

    def status(self, message) -> None:
        super().status(message)
        self.status_times.append((str(message), float(self.clock.t)))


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


class ClockedQueue:
    """按 (item, dt) 依次返回的假 _audio_q；dt 只推进假时钟，不真实 sleep。"""

    def __init__(self, items, clock: FakeClock) -> None:
        self.items = list(items)
        self.clock = clock

    def get(self, timeout=None):
        item, dt = self.items.pop(0)
        self.clock.t += float(dt)
        return item

    def put_nowait(self, item) -> None:
        self.items.append((item, 0.0))


def run_with_clock(pipe: LivePipeline, items, clock: FakeClock | None = None) -> FakeClock:
    """用假时钟同步跑一遍 _run_loop_body：items = [(chunk, dt), ...]，dt 累加到假时钟。"""
    clock = clock if clock is not None else FakeClock()
    pipe._audio_q = ClockedQueue(items, clock)
    fake_time = types.SimpleNamespace(monotonic=clock, perf_counter=time.perf_counter)
    with mock.patch.object(LP, "time", fake_time):
        pipe._run_loop_body()
    return clock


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
        gate = _SilenceGate(threshold=0.003, resume=0.005, pause_s=6.0)
        self.assertIsNone(gate.feed(0.0, 0.0))
        self.assertIsNone(gate.feed(0.0, 5.99))
        self.assertIsNone(gate.feed(0.02, 6.5))  # 中途有声音：静音计时清零
        self.assertIsNone(gate.feed(0.0, 7.0))
        self.assertIsNone(gate.feed(0.0, 12.99))
        self.assertEqual(gate.feed(0.0, 13.0), "pause")
        self.assertTrue(gate.paused)

    def test_pause_fires_once_then_resume_needs_consecutive_loud_blocks(self) -> None:
        gate = _SilenceGate(
            threshold=0.003, resume=0.01, pause_s=6.0, resume_blocks=2, hold_s=0.0
        )
        gate.feed(0.0, 0.0)
        self.assertEqual(gate.feed(0.0, 6.0), "pause")
        for t in (6.1, 7.0, 100.0):
            self.assertIsNone(gate.feed(0.0, t))
        # 高于静音阈值但低于恢复阈值：仍暂停（滞回）
        self.assertIsNone(gate.feed(0.005, 101.0))
        self.assertTrue(gate.paused)
        self.assertIsNone(gate.feed(0.009, 101.1))
        self.assertTrue(gate.paused)
        # 单块达到恢复阈值不算（挡住一次爆音/点击），必须连续 2 块
        self.assertIsNone(gate.feed(0.01, 101.2))
        self.assertEqual(gate.loud_run, 1)
        self.assertTrue(gate.paused)
        self.assertIsNone(gate.feed(0.002, 101.3))  # 中间夹弱块：连续计数清零
        self.assertEqual(gate.loud_run, 0)
        self.assertTrue(gate.paused)
        self.assertIsNone(gate.feed(0.01, 101.4))
        self.assertEqual(gate.loud_run, 1)
        self.assertEqual(gate.feed(0.01, 101.5), "resume")  # 连续第 2 块才恢复
        self.assertFalse(gate.paused)
        self.assertEqual(gate.loud_run, 0)
        self.assertIsNone(gate.feed(0.2, 103.0))  # 只报一次 resume
        # 恢复后重新累计：再次静音 6 秒才会再次 pause
        self.assertIsNone(gate.feed(0.0, 104.0))
        self.assertIsNone(gate.feed(0.0, 109.99))
        self.assertEqual(gate.feed(0.0, 110.0), "pause")

    def test_defaults_lower_resume_level_for_quiet_speech(self) -> None:
        """默认恢复阈值降到 0.004（≈-48 dBFS）：RMS 0.006–0.008 的安静语音能恢复。"""
        self.assertGreater(LP.SILENCE_RESUME_RMS, LP.SILENCE_RMS_THRESHOLD)  # 保留滞回
        self.assertLessEqual(LP.SILENCE_RESUME_RMS, 0.006)  # 低增益人声必须能达到
        self.assertIn(LP.SILENCE_RESUME_BLOCKS, (2, 3))
        gate = _SilenceGate()
        self.assertAlmostEqual(gate.threshold, 0.003)
        self.assertAlmostEqual(gate.resume, 0.004)
        self.assertEqual(gate.resume_blocks, LP.SILENCE_RESUME_BLOCKS)
        gate.feed(0.0, 0.0)
        self.assertEqual(gate.feed(0.0, 6.0), "pause")
        # 只有 0.0035（高于静音阈值、低于恢复阈值）：再久也不恢复
        for i in range(10):
            self.assertIsNone(gate.feed(0.0035, 7.0 + i * 0.1))
        self.assertTrue(gate.paused)
        # 安静语音 0.006–0.007：连续两块即恢复
        self.assertIsNone(gate.feed(0.006, 8.0))
        self.assertEqual(gate.loud_run, 1)
        self.assertEqual(gate.feed(0.007, 8.1), "resume")
        self.assertFalse(gate.paused)
        self.assertEqual(gate.loud_run, 0)

    def test_resume_threshold_has_relative_floor(self) -> None:
        """恢复阈值 = max(下限, 静音阈值 × 1.33)：阈值调高时自动抬高，不会和静音阈值贴死。"""
        gate = _SilenceGate(
            threshold=0.01, resume=0.005, pause_s=1.0, resume_blocks=2, hold_s=0.0
        )
        self.assertAlmostEqual(gate.resume, 0.0133)
        gate.feed(0.0, 0.0)
        self.assertEqual(gate.feed(0.0, 1.0), "pause")
        for t in (2.0, 2.1, 2.2):
            self.assertIsNone(gate.feed(0.012, t))  # 高于静音阈值、低于相对恢复阈值 0.0133：仍暂停
        self.assertTrue(gate.paused)
        self.assertIsNone(gate.feed(0.014, 3.0))
        self.assertEqual(gate.feed(0.014, 3.1), "resume")
        self.assertFalse(gate.paused)
        # 阈值调低时恢复阈值保留下限 0.004
        low = _SilenceGate(threshold=0.001, resume=0.004, pause_s=1.0)
        self.assertAlmostEqual(low.resume, 0.004)

    def test_threshold_is_strictly_below(self) -> None:
        gate = _SilenceGate(threshold=0.003, resume=0.005, pause_s=1.0)
        gate.feed(0.0, 0.0)
        # 恰好等于阈值算"有声"：清零静音计时
        self.assertIsNone(gate.feed(0.003, 0.8))
        self.assertIsNone(gate.feed(0.0, 1.0))
        self.assertEqual(gate.feed(0.0, 2.0), "pause")

    def test_holdoff_after_resume_prevents_ping_pong(self) -> None:
        """恢复后有保护期：期间持续静音也不暂停；保护期结束还需重新连续静音 pause_s 秒。"""
        gate = _SilenceGate(
            threshold=0.003, resume=0.005, pause_s=1.0, resume_blocks=2, hold_s=3.0
        )
        gate.feed(0.0, 0.0)
        self.assertEqual(gate.feed(0.0, 1.0), "pause")
        self.assertIsNone(gate.feed(0.006, 2.0))  # 候选 1
        self.assertEqual(gate.feed(0.006, 2.5), "resume")  # 候选 2 → 恢复，保护到 5.5
        self.assertAlmostEqual(gate.hold_until, 5.5)
        # 保护期内持续静音（时长已超过 pause_s=1s）也不暂停、不累计
        for t in (2.6, 3.0, 4.0, 5.0, 5.49):
            self.assertIsNone(gate.feed(0.0, t))
            self.assertFalse(gate.paused)
            self.assertIsNone(gate.silent_since)
        # 保护期结束后重新累计：再连续静音 1s 才再次暂停
        self.assertIsNone(gate.feed(0.0, 5.5))
        self.assertIsNone(gate.feed(0.0, 6.0))  # 只静音了 0.5s：还不够
        self.assertFalse(gate.paused)
        self.assertEqual(gate.feed(0.0, 6.5), "pause")
        self.assertTrue(gate.paused)

    def test_configure_and_reset(self) -> None:
        gate = _SilenceGate(
            threshold=0.003, resume=0.005, pause_s=1.0, resume_blocks=2, hold_s=1.0
        )
        gate.feed(0.0, 0.0)
        self.assertEqual(gate.feed(0.0, 1.0), "pause")
        self.assertIsNone(gate.feed(0.006, 1.5))
        self.assertEqual(gate.loud_run, 1)
        self.assertEqual(gate.feed(0.006, 1.6), "resume")  # 连续第 2 块 → 恢复并进入保护期
        self.assertFalse(gate.paused)
        self.assertIsNotNone(gate.hold_until)
        # 运行中调参（configure）：恢复阈值随静音阈值联动
        gate.configure(threshold=0.01, resume=0.005, pause_s=1.0, resume_blocks=2, hold_s=0.0)
        self.assertAlmostEqual(gate.resume, 0.0133)
        gate.reset()
        self.assertFalse(gate.paused)
        self.assertIsNone(gate.silent_since)
        self.assertEqual(gate.loud_run, 0)
        self.assertIsNone(gate.hold_until)
        # reset 后重新累计：1 秒静音才暂停，且按新的恢复阈值 0.0133 判定
        self.assertIsNone(gate.feed(0.0, 500.0))
        self.assertEqual(gate.feed(0.0, 501.0), "pause")
        self.assertIsNone(gate.feed(0.012, 502.0))
        self.assertTrue(gate.paused)
        self.assertIsNone(gate.feed(0.014, 503.0))
        self.assertEqual(gate.feed(0.014, 503.1), "resume")
        self.assertFalse(gate.paused)

# ------------------------------------------------------------------ 静音门控接进 ASR 循环
class SilenceRunLoopTest(unittest.TestCase):
    def test_silence_pauses_once_then_loud_blocks_resume_and_reset(self) -> None:
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.SILENCE_PAUSE_S = 0.03  # 实例级调参：缩短等待，测试不必真等 6 秒
        run_with_clock(
            pipe,
            [
                (SILENCE, 0.0),
                (SILENCE, 0.02),
                (SILENCE, 0.02),  # 连续静音达到 0.04s ≥ 0.03：本块触发暂停（不喂）
                (SILENCE, 0.01),  # 暂停生效后应被丢弃
                (LOUD, 0.01),  # 达到恢复阈值第 1 块：候选，暂存不喂
                (LOUD, 0.01),  # 连续第 2 块：确认恢复；两块一起补喂
                (None, 0.0),
            ],
        )
        self.assertEqual(events.errors, [])
        self.assertEqual(events.statuses.count(LP.SILENCE_PAUSED_STATUS), 1)
        self.assertEqual(events.statuses.count(LP.SILENCE_RESUMED_STATUS), 1)
        self.assertLess(
            events.statuses.index(LP.SILENCE_PAUSED_STATUS),
            events.statuses.index(LP.SILENCE_RESUMED_STATUS),
        )
        stream = pipe._asr.streams[0]
        # 暂停前的 2 块静音正常喂入；暂停后的静音被丢弃；恢复确认的 2 块 LOUD 都补喂
        self.assertEqual(len(stream.accepted), 4, "暂停期间只应补喂确认恢复的两块声音")
        for got in stream.accepted[:2]:
            self.assertTrue(np.allclose(got, SILENCE), "暂停生效前的前两块静音应正常喂入")
        for got in stream.accepted[2:]:
            self.assertTrue(np.allclose(got, LOUD), "恢复确认后应把候选块与本块都喂给 ASR，不丢开头")
        self.assertGreaterEqual(stream.resets, 2, "暂停收尾与恢复前都应重置识别流")
        self.assertGreaterEqual(pipe._segmenter.resets, 2)
        self.assertFalse(pipe._silence_gate.paused)

    def test_low_level_speech_resumes_after_pause_without_losing_leading_blocks(self) -> None:
        """RMS 0.006–0.008 的低增益人声（旧恢复阈值 0.01 达不到）暂停后能恢复，候选块不丢。"""
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.SILENCE_PAUSE_S = 0.03
        run_with_clock(
            pipe,
            [
                (SILENCE, 0.0),
                (SILENCE, 0.02),
                (SILENCE, 0.02),  # 连续静音 0.04s ≥ 0.03：暂停
                (QUIET_A, 0.01),  # 0.006 ≥ 默认恢复阈值 0.004：候选第 1 块，暂存不喂
                (QUIET_B, 0.01),  # 0.007：连续第 2 块 → 确认恢复，两块一起补喂
                (QUIET_C, 0.01),  # 0.008：恢复后的安静语音正常喂
                (None, 0.0),
            ],
        )
        self.assertEqual(events.errors, [])
        self.assertEqual(events.statuses.count(LP.SILENCE_PAUSED_STATUS), 1)
        self.assertEqual(events.statuses.count(LP.SILENCE_RESUMED_STATUS), 1)
        self.assertLess(
            events.statuses.index(LP.SILENCE_PAUSED_STATUS),
            events.statuses.index(LP.SILENCE_RESUMED_STATUS),
        )
        stream = pipe._asr.streams[0]
        # 2 块暂停前静音 + 恢复确认的候选 QUIET_A/QUIET_B + 恢复后的 QUIET_C = 5
        self.assertEqual(len(stream.accepted), 5, "恢复确认块与恢复后的安静语音都应喂给 ASR")
        for got in stream.accepted[:2]:
            self.assertTrue(np.allclose(got, SILENCE))
        for got, want in zip(stream.accepted[2:], (QUIET_A, QUIET_B, QUIET_C)):
            self.assertTrue(np.allclose(got, want), "恢复开头不能丢块/错序")
        self.assertGreaterEqual(stream.resets, 2, "暂停收尾与恢复前都应重置识别流")
        self.assertFalse(pipe._silence_gate.paused)

    def test_isolated_blip_does_not_resume_or_feed_asr(self) -> None:
        """暂停后单个爆音/点击（达到恢复阈值但下一块即回落）不恢复、不喂 ASR。"""
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.SILENCE_PAUSE_S = 0.03
        blip = np.full(1600, 0.2, dtype=np.float32)
        run_with_clock(
            pipe,
            [
                (SILENCE, 0.0),
                (SILENCE, 0.02),
                (SILENCE, 0.02),  # 暂停
                (blip, 0.01),  # 候选第 1 块
                (SILENCE, 0.01),  # 随即回落：候选作废
                (None, 0.0),
            ],
        )
        self.assertEqual(events.errors, [])
        self.assertEqual(events.statuses.count(LP.SILENCE_PAUSED_STATUS), 1)
        self.assertEqual(events.statuses.count(LP.SILENCE_RESUMED_STATUS), 0, "单个爆音不应恢复识别")
        stream = pipe._asr.streams[0]
        self.assertEqual(len(stream.accepted), 2, "只有暂停前的前两块静音被喂入")
        self.assertTrue(all(np.allclose(c, SILENCE) for c in stream.accepted))
        self.assertFalse(
            any(float(np.max(np.abs(c))) > 0.05 for c in stream.accepted),
            "暂停期间的候选爆音不应喂给 ASR",
        )
        self.assertTrue(pipe._silence_gate.paused)
        self.assertEqual(pipe._silence_gate.loud_run, 0)

    def test_single_blip_is_dropped_then_quiet_speech_resumes_normally(self) -> None:
        """一次爆音作废后，后续真正连续的安静语音仍能正常确认恢复，且只喂入确认的块。"""
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.SILENCE_PAUSE_S = 0.03
        blip = np.full(1600, 0.2, dtype=np.float32)
        run_with_clock(
            pipe,
            [
                (SILENCE, 0.0),
                (SILENCE, 0.02),
                (SILENCE, 0.02),  # 暂停
                (blip, 0.01),
                (SILENCE, 0.01),  # 爆音作废
                (QUIET_A, 0.01),
                (QUIET_A, 0.01),  # 安静语音连续两块 → 恢复
                (None, 0.0),
            ],
        )
        self.assertEqual(events.errors, [])
        self.assertEqual(events.statuses.count(LP.SILENCE_PAUSED_STATUS), 1)
        self.assertEqual(events.statuses.count(LP.SILENCE_RESUMED_STATUS), 1)
        stream = pipe._asr.streams[0]
        # 2 块暂停前静音 + 确认恢复的两块安静语音；爆音与暂停中的静音都不喂
        self.assertEqual(len(stream.accepted), 4)
        self.assertTrue(all(np.allclose(c, SILENCE) for c in stream.accepted[:2]))
        for got in stream.accepted[2:]:
            self.assertTrue(np.allclose(got, QUIET_A), "只应喂入确认恢复的两块安静语音")
        self.assertFalse(pipe._silence_gate.paused)

    def test_no_ping_pong_between_pause_and_resume_around_threshold(self) -> None:
        """恢复保护期内持续静音不再暂停；保护期结束后仍需重新连续静音 pause_s 秒才再暂停。"""
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.SILENCE_PAUSE_S = 0.05
        pipe.SILENCE_REPAUSE_HOLD_S = 0.45  # 缩短保护期便于测试（与 0.1s 步长错开，避免浮点边界）
        items: list[tuple] = [
            (SILENCE, 0.0),
            (SILENCE, 0.03),
            (SILENCE, 0.03),  # 连续静音 0.06s ≥ 0.05：第 1 次暂停（t≈0.06）
            (SILENCE, 0.01),  # 暂停中丢弃
            (QUIET_A, 0.01),  # 候选 1（随后被静音打断，作废）
            (SILENCE, 0.01),
            (QUIET_A, 0.01),  # 候选 1
            (QUIET_A, 0.01),  # 候选 2 → 恢复（两块都补喂），t≈0.11，保护期到 ≈0.56
        ]
        # t≈0.21~0.61 连续静音：前 4 块在保护期内不暂停；第 5 块（t≈0.61 > 0.56）起重新累计静音
        items += [(SILENCE, 0.1)] * 5
        # 重新累计后 +0.03s 还不够（仍喂 ASR）；再 +0.03s 累计 0.06s ≥ 0.05 → 第 2 次暂停
        items += [(SILENCE, 0.03), (SILENCE, 0.03), (None, 0.0)]
        run_with_clock(pipe, items)
        self.assertEqual(events.errors, [])
        pause_at = [i for i, s in enumerate(events.statuses) if s == LP.SILENCE_PAUSED_STATUS]
        resume_at = [i for i, s in enumerate(events.statuses) if s == LP.SILENCE_RESUMED_STATUS]
        self.assertEqual(len(pause_at), 2, f"应在两轮持续静音后各暂停一次: {events.statuses}")
        self.assertEqual(len(resume_at), 1)
        self.assertLess(pause_at[0], resume_at[0])
        self.assertLess(resume_at[0], pause_at[1])
        stream = pipe._asr.streams[0]
        # 接受块：暂停前的 2 块静音 + 恢复确认的 2 块 quiet + 保护期内 5 块静音
        # + 保护期刚结束开始累计的 1 块静音 = 10 块；再次暂停的那一块不喂。
        self.assertEqual(len(stream.accepted), 10, "保护期内及再次暂停前的静音块仍应正常喂给 ASR")
        self.assertTrue(all(np.allclose(c, SILENCE) for c in stream.accepted[:2]))
        self.assertTrue(np.allclose(stream.accepted[2], QUIET_A))
        self.assertTrue(np.allclose(stream.accepted[3], QUIET_A))
        self.assertTrue(all(np.allclose(c, SILENCE) for c in stream.accepted[4:]))
        self.assertTrue(pipe._silence_gate.paused)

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


# ------------------------------------------------------------------ 长时间无声音提示
class NoSoundHintTest(unittest.TestCase):
    def test_loopback_digital_silence_hints_once_after_about_8s(self) -> None:
        clock = FakeClock()
        events = TimedEvents(clock)
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.cfg.source = "loopback"  # make_pipeline 默认是 file（不提示）
        t_start = clock.t
        run_with_clock(pipe, [(SILENCE, 0.1)] * 120 + [(None, 0.0)], clock)
        hint_times = [t for msg, t in events.status_times if msg == LP.NO_SOUND_HINT_STATUS]
        self.assertEqual(len(hint_times), 1, f"数字静音 12 秒应且只应提示一次: {events.statuses}")
        elapsed = hint_times[0] - t_start
        self.assertGreaterEqual(elapsed, 8.0, f"提示过早: {elapsed:.2f}s")
        self.assertLessEqual(elapsed, 8.2, f"提示太晚: {elapsed:.2f}s")
        self.assertIn("没有检测到声音", LP.NO_SOUND_HINT_STATUS)
        self.assertIn("设备", LP.NO_SOUND_HINT_STATUS)
        self.assertIn("窗口声音", LP.NO_SOUND_HINT_STATUS)
        # 6 秒暂停逻辑照旧，且暂停状态先于 8 秒无声音提示
        self.assertEqual(events.statuses.count(LP.SILENCE_PAUSED_STATUS), 1)
        self.assertLess(
            events.statuses.index(LP.SILENCE_PAUSED_STATUS),
            events.statuses.index(LP.NO_SOUND_HINT_STATUS),
        )

    def test_window_source_gets_window_specific_hint_once(self) -> None:
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.cfg.source = "window"
        run_with_clock(pipe, [(SILENCE, 0.1)] * 150 + [(None, 0.0)])
        self.assertEqual(events.statuses.count(LP.NO_SOUND_WINDOW_HINT_STATUS), 1)
        self.assertNotIn(LP.NO_SOUND_HINT_STATUS, events.statuses)
        self.assertIn("没有检测到声音", LP.NO_SOUND_WINDOW_HINT_STATUS)
        self.assertIn("窗口", LP.NO_SOUND_WINDOW_HINT_STATUS)
        self.assertEqual(events.statuses.count(LP.SILENCE_PAUSED_STATUS), 1)

    def test_no_hint_for_file_source_even_if_completely_silent(self) -> None:
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)  # source="file"
        run_with_clock(pipe, [(SILENCE, 0.1)] * 120 + [(None, 0.0)])
        self.assertEqual(events.errors, [])
        self.assertFalse(
            any("没有检测到声音" in s for s in events.statuses),
            f"文件音源（可能是正常静音片段/静音演示 wav）不应提示无声音: {events.statuses}",
        )
        # 文件音源的静音暂停仍照旧
        self.assertEqual(events.statuses.count(LP.SILENCE_PAUSED_STATUS), 1)

    def test_no_hint_when_any_sound_appeared_inside_first_8s(self) -> None:
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.cfg.source = "loopback"
        # 7.1s 处出现过一块明显声音（哪怕随后又长期静音），就不算"一直没有声音"
        items = [(SILENCE, 0.1)] * 70 + [(LOUD, 0.1)] + [(SILENCE, 0.1)] * 60 + [(None, 0.0)]
        run_with_clock(pipe, items)
        self.assertFalse(any("没有检测到声音" in s for s in events.statuses), events.statuses)
        self.assertEqual(events.statuses.count(LP.NO_SOUND_HINT_STATUS), 0)

    def test_quiet_but_real_audio_does_not_trigger_hint(self) -> None:
        """高于静音阈值的弱声（0.004）不算"没有声音"：不提示，也不触发暂停。"""
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=True)
        pipe.cfg.source = "window"
        quiet = np.full(1600, 0.004, dtype=np.float32)  # 高于静音阈值 0.003
        run_with_clock(pipe, [(quiet, 0.1)] * 110 + [(None, 0.0)])
        self.assertFalse(any("没有检测到声音" in s for s in events.statuses), events.statuses)
        self.assertEqual(events.statuses.count(LP.SILENCE_PAUSED_STATUS), 0)
        self.assertEqual(len(pipe._asr.streams[0].accepted), 110)

    def test_hint_still_fires_when_pause_on_silence_disabled(self) -> None:
        events = Events()
        pipe = make_pipeline(events, pause_on_silence=False)
        pipe.cfg.source = "loopback"
        run_with_clock(pipe, [(SILENCE, 0.1)] * 100 + [(None, 0.0)])
        self.assertEqual(events.statuses.count(LP.NO_SOUND_HINT_STATUS), 1)
        self.assertEqual(events.statuses.count(LP.SILENCE_PAUSED_STATUS), 0)
        self.assertEqual(len(pipe._asr.streams[0].accepted), 100, "关闭暂停时静音块照旧全部喂给 ASR")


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
