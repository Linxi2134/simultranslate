"""窗口声音采集测试（numpy-only：不需要声卡 / proc-tap / pycaw / Qt / 真实窗口）。

用法（项目根目录）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_window_audio

覆盖：
- ``WindowAudioSource`` + 假的 ``ProcessAudioCapture``：48k 立体声 float32 → 16k 单声道
  100ms 分块、均值混音 / RMS / 主频保持、stop 及时返回、进程无音频也不挂起、启动失败中文报错；
- 回退链：proc-tap 失败 → pycaw 定位进程所在扬声器（endpoint）→ 默认扬声器（loopback）；
- 纯函数：``locate_process_endpoint``（假会话）、``window_pid``、``process_name``、
  ``proctap_available``、PCM 解码/降采样；
- ``audio.create_source("window", ...)`` 与 ``LivePipeline._make_source`` 的 window 分支、
  回退说明进入启动状态文案。

不打开任何真实音频设备；回退音源用假的 ``audio.LoopbackSource`` 替身。
"""
from __future__ import annotations

import math
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine import audio as A  # noqa: E402
from app.engine import window_audio as W  # noqa: E402
from app.engine.live_pipeline import LivePipeline  # noqa: E402
from app.models import AudioDeviceInfo  # noqa: E402

SRC_RATE = 48000
OUT_RATE = W.SAMPLE_RATE  # 16000
CHUNK_FRAMES = 480  # proc-tap 每块：480 立体声帧 = 10ms @48k = 960 float32 = 3840 字节
OUT_PER_CHUNK = 160  # 每块 → 160 采样 @16k
BLOCK_SAMPLES = 1600  # 默认 block_ms=100 → 1600 采样 @16k


# ------------------------------------------------------------------ 工具 / 测试替身
def _sine_pcm(
    freq: float = 1000.0,
    amp_left: float = 0.5,
    amp_right: float = 0.3,
    frames: int = CHUNK_FRAMES,
    start_frame: int = 0,
    rate: int = SRC_RATE,
) -> tuple[bytes, int]:
    """生成一块 proc-tap 风格的 48k 立体声 float32 PCM（L/R 幅值可不同，验证取均值）。"""
    idx = np.arange(start_frame, start_frame + frames, dtype=np.float64)
    phase = 2.0 * np.pi * freq * idx / float(rate)
    stereo = np.stack([amp_left * np.sin(phase), amp_right * np.sin(phase)], axis=1).astype("<f4")
    return stereo.tobytes(), int(frames)


def _rms(x: np.ndarray) -> float:
    arr = np.asarray(x, dtype=np.float64)
    return float(np.sqrt(np.mean(arr * arr))) if arr.size else 0.0


def _read_until(src, want_frames: int, timeout: float = 3.0) -> tuple[np.ndarray, list[int]]:
    """持续 read() 直到攒够 want_frames；返回 (拼接数据, 每次 read 得到的块长列表)。"""
    chunks: list[np.ndarray] = []
    sizes: list[int] = []
    got = 0
    deadline = time.perf_counter() + timeout
    while got < want_frames and time.perf_counter() < deadline:
        block = src.read(timeout=0.05)
        if block is None:
            if getattr(src, "error", None) is not None:
                raise AssertionError(f"采集线程异常: {src.error}")
            continue
        chunks.append(np.asarray(block))
        sizes.append(int(block.size))
        got += int(block.size)
    data = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
    return data, sizes


class FakeProcessAudioCapture:
    """假的 proc-tap 采集器：不碰声卡；start() 起线程连续回调 48k 立体声 float32 块。

    与真实实现一致：回调签名 ``(pcm_bytes, num_frames)``，且 ``num_frames`` 传 -1
    （帧数必须由字节长度推算，不能依赖它）。
    """

    behavior = "tone"  # tone | no_data | start_error | init_error
    total_chunks = 60
    interval = 0.002
    instances: list["FakeProcessAudioCapture"] = []

    @classmethod
    def reset(cls) -> None:
        cls.behavior = "tone"
        cls.total_chunks = 60
        cls.interval = 0.002
        cls.instances = []

    def __init__(self, pid: int, on_data=None, resample_quality: str = "best") -> None:
        if FakeProcessAudioCapture.behavior == "init_error":
            raise OSError("模拟原生扩展加载失败")
        self.pid = int(pid)
        self.on_data = on_data
        self.resample_quality = resample_quality
        self.format = {
            "sample_rate": 48000,
            "channels": 2,
            "bits_per_sample": 32,
            "sample_format": "float32",
        }
        self.started = False
        self.stopped = False
        self.closed = False
        self._stop_ev = threading.Event()
        self._worker: threading.Thread | None = None
        FakeProcessAudioCapture.instances.append(self)

    def start(self) -> None:
        if FakeProcessAudioCapture.behavior == "start_error":
            raise RuntimeError("模拟 proc-tap 启动失败")
        self.started = True
        if FakeProcessAudioCapture.behavior == "no_data":
            return
        self._worker = threading.Thread(target=self._emit_loop, name="fake-proctap", daemon=True)
        self._worker.start()

    def _emit_loop(self) -> None:
        emitted = 0
        frame0 = 0
        while not self._stop_ev.is_set() and emitted < FakeProcessAudioCapture.total_chunks:
            data, frames = _sine_pcm(1000.0, 0.5, 0.3, CHUNK_FRAMES, frame0)
            frame0 += frames
            emitted += 1
            cb = self.on_data
            if cb is not None:
                cb(data, -1)  # 真实 proc-tap 也传 -1
            if self._stop_ev.wait(FakeProcessAudioCapture.interval):
                break

    def stop(self) -> None:
        self.stopped = True
        self._stop_ev.set()
        worker = self._worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=1.0)
        self._worker = None

    def close(self) -> None:
        self.closed = True
        self.stop()


class FakeLoopbackSource:
    """假的 audio.LoopbackSource：记录构造参数；start 后由 read() 吐出预置块，不碰声卡。"""

    created: list["FakeLoopbackSource"] = []
    blocks_per_instance: list[list[np.ndarray]] = []
    fail_start: list[bool] = []  # 依次消费：True = 该实例 start() 抛错
    fail_read: list[bool] = []  # 依次消费：True = 该实例 read() 抛错

    @classmethod
    def reset(cls) -> None:
        cls.created = []
        cls.blocks_per_instance = []
        cls.fail_start = []
        cls.fail_read = []

    def __init__(self, device=None, block_ms: int = 100, allow_fallback: bool = True) -> None:
        self.device = device
        self.block_ms = block_ms
        self.allow_fallback = allow_fallback
        self.started = False
        self.stopped = False
        self.finished = False
        self.blocks = (
            list(FakeLoopbackSource.blocks_per_instance.pop(0))
            if FakeLoopbackSource.blocks_per_instance
            else []
        )
        self.fail_start = FakeLoopbackSource.fail_start.pop(0) if FakeLoopbackSource.fail_start else False
        self.fail_read = FakeLoopbackSource.fail_read.pop(0) if FakeLoopbackSource.fail_read else False
        FakeLoopbackSource.created.append(self)

    def start(self) -> None:
        if self.fail_start:
            raise RuntimeError("模拟回退设备打不开")
        self.started = True

    def read(self, timeout: float = 0.2):
        if self.fail_read:
            raise RuntimeError("模拟回退采集失败")
        if self.blocks:
            return self.blocks.pop(0)
        time.sleep(0.01)  # 模拟阻塞等待，不让搬运线程空转
        return None

    def stop(self) -> None:
        self.stopped = True


def _session(pid: int, name: str, state: int = 1, identifier=None) -> SimpleNamespace:
    """构造一个假音频会话（字段同 pycaw.utils.AudioSession：Process.pid/.name()、State、Identifier）。"""
    proc = SimpleNamespace(pid=int(pid), name=(lambda _n=str(name): _n))
    return SimpleNamespace(Process=proc, ProcessId=int(pid), State=state, Identifier=identifier)


class _RecEvents:
    """_setup() 只用到 status / error 的最小事件记录器。"""

    def __init__(self) -> None:
        self.statuses: list[str] = []
        self.errors: list[str] = []

    def status(self, message) -> None:
        self.statuses.append(str(message))

    def error(self, message) -> None:
        self.errors.append(str(message))


class _FakeASR:
    is_ready = True


class _FakeTranslator:
    is_ready = True
    engine_name = ""


class _FakeSegmenter:
    def reset(self) -> None:
        pass


# ------------------------------------------------------------------ 解码 / 降采样纯函数
class DecodeHelpersTest(unittest.TestCase):
    def test_decode_process_chunk_48k_stereo_float32_to_16k_mono(self) -> None:
        data, frames = _sine_pcm(1000.0, 0.5, 0.3, CHUNK_FRAMES, 0)
        self.assertEqual(len(data), CHUNK_FRAMES * 2 * 4)  # 480 帧 × 2 声道 × 4 字节
        self.assertEqual(frames, CHUNK_FRAMES)
        pcm = W._decode_process_chunk(data)
        self.assertEqual(pcm.dtype, np.float32)
        self.assertEqual(pcm.ndim, 1)
        self.assertEqual(pcm.size, OUT_PER_CHUNK, "480 帧 @48k（10ms）应变为 160 采样 @16k")
        # L 幅 0.5 / R 幅 0.3 同相 → 均值幅 0.4；1kHz 正弦 RMS = 0.4/√2 ≈ 0.2828
        # （3 抽头盒式平均在 1kHz 处增益 ≈ 0.994，故允许约 1% 偏差）
        self.assertAlmostEqual(_rms(pcm), 0.4 / math.sqrt(2.0), delta=0.008)
        self.assertGreater(float(np.max(np.abs(pcm))), 0.35)
        self.assertLess(float(np.max(np.abs(pcm))), 0.42)

    def test_decode_tolerates_empty_odd_and_non_bytes_input(self) -> None:
        self.assertEqual(W._decode_process_chunk(b"").size, 0)
        self.assertEqual(W._decode_process_chunk(b"\x00\x01\x02").size, 0)  # 不足一个 float32
        self.assertEqual(W._decode_process_chunk(None).size, 0)
        self.assertEqual(W._decode_process_chunk("not bytes").size, 0)
        # 10 个 float32 = 5 个立体声帧 → 单声道 5 采样 → 48k→16k 只取整 3 个 → 1 采样
        self.assertEqual(W._decode_process_chunk(np.ones(10, dtype="<f4").tobytes()).size, 1)
        # 单声道 / 偶数长度不抛异常
        self.assertEqual(W._decode_process_chunk(np.ones(96, dtype="<f4").tobytes(), 48000, 1).size, 32)

    def test_downmix_box_average_and_linear_fallback(self) -> None:
        # 48k 常数 0.3 → 每 3 个取均值 → 16k 常数 0.3
        out = W._downmix_to_16k(np.full(480, 0.3, dtype=np.float32), 48000)
        self.assertEqual(out.size, 160)
        self.assertEqual(out.dtype, np.float32)
        self.assertTrue(np.allclose(out, 0.3))
        # 非整数倍：退回线性插值，时长保持（44.1k 1s → 16k 约 16000 采样）
        tone = np.sin(2 * np.pi * 440 * np.arange(44100) / 44100.0).astype(np.float32)
        out2 = W._downmix_to_16k(tone, 44100)
        self.assertAlmostEqual(out2.size, 16000, delta=2)
        # 同采样率直通 / 空输入
        same = W._downmix_to_16k(np.arange(10, dtype=np.float32), 16000)
        self.assertEqual(same.size, 10)
        self.assertEqual(W._downmix_to_16k(np.zeros(0, np.float32), 48000).size, 0)


# ------------------------------------------------------------------ 进程直采（假 proc-tap）
class WindowProcessCaptureTest(unittest.TestCase):
    def setUp(self) -> None:
        FakeProcessAudioCapture.reset()
        patcher = mock.patch.object(W, "ProcessAudioCapture", FakeProcessAudioCapture)
        patcher.start()
        self.addCleanup(patcher.stop)
        name_patcher = mock.patch.object(W, "process_name", return_value="cloudmusic.exe")
        name_patcher.start()
        self.addCleanup(name_patcher.stop)

    def _started(self, **kwargs) -> W.WindowAudioSource:
        kwargs.setdefault("pid", 4321)
        src = W.WindowAudioSource(**kwargs)
        src.start()
        self.addCleanup(src.stop)
        return src

    def test_48k_stereo_float32_becomes_16k_mono_100ms_blocks(self) -> None:
        FakeProcessAudioCapture.behavior = "tone"
        FakeProcessAudioCapture.total_chunks = 60  # 60 × 10ms = 0.6s 音频
        src = self._started(title="假音乐窗口", block_ms=100, allow_fallback=False)
        self.assertEqual(src.capture_mode, "process")
        self.assertEqual(src.fallback_note, "")
        self.assertEqual(src.target_pid, 4321)
        self.assertEqual(src.target_name, "cloudmusic.exe")
        fake = FakeProcessAudioCapture.instances[-1]
        self.assertEqual(fake.pid, 4321)
        self.assertTrue(fake.started)
        self.assertEqual(fake.format["sample_rate"], 48000)
        self.assertEqual(fake.format["channels"], 2)

        got, sizes = _read_until(src, 60 * OUT_PER_CHUNK, timeout=3.0)
        self.assertEqual(got.size, 9600, "48k 的 0.6s 音频应得到 16k 的 0.6s（9600 采样）")
        self.assertEqual(got.dtype, np.float32)
        self.assertEqual(got.ndim, 1)
        # 每次 read 的块都来自整块 1600 采样（100ms）入队（read 可能把已到达的多块拼接）
        self.assertTrue(all(s >= BLOCK_SAMPLES and s % BLOCK_SAMPLES == 0 for s in sizes), sizes)
        self.assertEqual(src.frames, 9600)
        self.assertEqual(src.blocks, 6, "每 100ms 推一块：0.6s 应为 6 块（不是 60 块 10ms 小块）")
        self.assertEqual(src.dropped, 0)
        # RMS：L 0.5 / R 0.3 → 均值幅 0.4 → 1kHz RMS ≈ 0.281（盒式平均略衰减）
        self.assertAlmostEqual(_rms(got), 0.4 / math.sqrt(2.0), delta=0.012)
        # 主频仍是 1kHz（没有把 48k 数据直接当 16k 用，也没有只留一个声道）
        spec = np.abs(np.fft.rfft(got * np.hanning(got.size)))
        peak_hz = float(np.argmax(spec)) * OUT_RATE / got.size
        self.assertAlmostEqual(peak_hz, 1000.0, delta=15.0)
        # 不依赖 num_frames（假采集器传 -1）：按字节长度算出了正确的帧数
        self.assertIsNone(src.error)
        t0 = time.perf_counter()
        src.stop()
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 1.0, f"stop() 太慢: {elapsed:.3f}s")
        self.assertFalse(src.is_running)
        self.assertIsNone(src.error)
        self.assertTrue(fake.stopped and fake.closed, "stop() 应停掉并关闭 proc-tap 采集器")
        # stop() 幂等
        fake2 = FakeProcessAudioCapture.instances[-1]
        src.stop()
        self.assertFalse(src.is_running)
        self.assertTrue(fake2.stopped)

    def test_stop_returns_quickly_when_process_produces_no_audio(self) -> None:
        FakeProcessAudioCapture.behavior = "no_data"
        src = self._started(pid=4321, block_ms=100, allow_fallback=False)
        self.assertEqual(src.capture_mode, "process")
        time.sleep(0.05)
        self.assertIsNone(src.read(timeout=0.05), "无音频时 read 超时应返回 None，不抛错")
        self.assertTrue(src.is_running)
        t0 = time.perf_counter()
        src.stop()
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 1.0, f"无数据时 stop() 太慢: {elapsed:.3f}s")
        self.assertFalse(src.is_running)
        self.assertIsNone(src.error)
        fake = FakeProcessAudioCapture.instances[-1]
        self.assertTrue(fake.stopped and fake.closed)

    def test_start_failure_raises_chinese_runtime_error_without_fallback(self) -> None:
        for behavior, expect in (("start_error", "模拟 proc-tap 启动失败"), ("init_error", "模拟原生扩展加载失败")):
            with self.subTest(behavior=behavior):
                FakeProcessAudioCapture.reset()
                FakeProcessAudioCapture.behavior = behavior
                with mock.patch.object(A, "LoopbackSource") as loop_cls:
                    src = W.WindowAudioSource(pid=4321, title="x", allow_fallback=False)
                    with self.assertRaises(RuntimeError) as ctx:
                        src.start()
                msg = str(ctx.exception)
                self.assertIn("无法捕获窗口声音", msg)
                self.assertIn(expect, msg)
                self.assertFalse(src.is_running)
                self.assertEqual(src.capture_mode, "")
                self.assertEqual(src.fallback_note, "")
                loop_cls.assert_not_called()
                if behavior == "start_error":
                    self.assertEqual(FakeProcessAudioCapture.instances[-1].stopped, True, "启动失败也应关闭采集器")

    def test_no_target_process_without_fallback_raises_clear_error(self) -> None:
        with mock.patch.object(A, "LoopbackSource") as loop_cls, mock.patch.object(
            W, "window_pid", return_value=0
        ):
            src = W.WindowAudioSource(hwnd=0x7FFF_FFF0, pid=0, allow_fallback=False)
            with self.assertRaises(RuntimeError) as ctx:
                src.start()
        msg = str(ctx.exception)
        self.assertIn("无法捕获窗口声音", msg)
        self.assertIn("进程", msg)
        loop_cls.assert_not_called()
        self.assertEqual(FakeProcessAudioCapture.instances, [], "没有目标进程时不应启动 proc-tap")

    def test_hwnd_is_resolved_to_pid_when_pid_missing(self) -> None:
        FakeProcessAudioCapture.total_chunks = 10
        with mock.patch.object(W, "window_pid", return_value=4321) as pid_of, mock.patch.object(
            W, "process_name", return_value="cloudmusic.exe"
        ):
            src = self._started(hwnd=0x1234, pid=0, allow_fallback=False)
        pid_of.assert_called_once_with(0x1234)
        self.assertEqual(src.target_pid, 4321)
        self.assertEqual(src.target_name, "cloudmusic.exe")
        self.assertEqual(FakeProcessAudioCapture.instances[-1].pid, 4321)
        self.assertEqual(src.capture_mode, "process")

    def test_explicit_pid_wins_over_hwnd(self) -> None:
        FakeProcessAudioCapture.total_chunks = 10
        with mock.patch.object(W, "window_pid", side_effect=AssertionError("不应解析 hwnd")) as pid_of:
            src = self._started(hwnd=0x1234, pid=4321, allow_fallback=False)
        pid_of.assert_not_called()
        self.assertEqual(src.target_pid, 4321)

    def test_restart_after_stop_captures_again(self) -> None:
        FakeProcessAudioCapture.total_chunks = 20  # 0.2s → 2 块
        src = W.WindowAudioSource(pid=4321, allow_fallback=False)
        src.start()
        got1, _ = _read_until(src, 20 * OUT_PER_CHUNK, timeout=2.0)
        self.assertEqual(got1.size, 2 * BLOCK_SAMPLES)
        src.stop()
        self.assertFalse(src.is_running)
        src.start()
        try:
            self.assertEqual(src.capture_mode, "process")
            got2, _ = _read_until(src, 20 * OUT_PER_CHUNK, timeout=2.0)
            self.assertEqual(got2.size, 2 * BLOCK_SAMPLES, "stop() 后重新 start() 应能再次采集")
            self.assertIsNone(src.error)
        finally:
            src.stop()
        self.assertEqual(len(FakeProcessAudioCapture.instances), 2, "每次 start() 使用新的 proc-tap 实例")
        self.assertTrue(all(f.stopped for f in FakeProcessAudioCapture.instances))


# ------------------------------------------------------------------ 回退链
class WindowFallbackTest(unittest.TestCase):
    TARGET_NAME = "cloudmusic.exe"

    def setUp(self) -> None:
        FakeLoopbackSource.reset()
        FakeProcessAudioCapture.reset()
        FakeProcessAudioCapture.behavior = "start_error"  # 默认让 proc-tap 启动失败
        patchers = [
            mock.patch.object(W, "ProcessAudioCapture", FakeProcessAudioCapture),
            mock.patch.object(A, "LoopbackSource", FakeLoopbackSource),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

    def _target_sessions(self):
        return [
            _session(111, "other.exe", 1, "{OTHER-SPEAKER}|\\Device\\HarddiskVolume4\\other.exe%b{0}"),
            _session(
                4321,
                "cloudmusic.exe",
                1,
                "{TARGET-SPEAKER}|\\Device\\HarddiskVolume4\\cloudmusic.exe%b{0}",
            ),
        ]

    def test_proctap_failure_falls_back_to_process_endpoint_speaker(self) -> None:
        FakeLoopbackSource.blocks_per_instance = [[np.full(BLOCK_SAMPLES, 0.25, dtype=np.float32)]]
        with mock.patch.object(W, "_live_sessions", return_value=self._target_sessions()) as sessions, mock.patch.object(
            W, "process_name", return_value=self.TARGET_NAME
        ):
            src = W.WindowAudioSource(pid=4321, title="云音乐", allow_fallback=True)
            src.start()
            self.addCleanup(src.stop)
            self.assertEqual(src.capture_mode, "endpoint")
            self.assertIn("扬声器", src.fallback_note)
            self.assertIn("proc-tap", src.fallback_note, "回退说明应带上 proc-tap 失败原因")
            self.assertIn("模拟 proc-tap 启动失败", src.fallback_note)
            self.assertTrue(sessions.called)
            self.assertEqual(len(FakeLoopbackSource.created), 1)
            delegate = FakeLoopbackSource.created[0]
            self.assertTrue(delegate.started)
            self.assertIsInstance(delegate.device, AudioDeviceInfo)
            self.assertEqual(delegate.device.id, "{TARGET-SPEAKER}")
            self.assertTrue(delegate.device.is_loopback)
            self.assertEqual(delegate.block_ms, 100)
            got, _ = _read_until(src, BLOCK_SAMPLES, timeout=2.0)
            self.assertEqual(got.size, BLOCK_SAMPLES)
            self.assertTrue(np.allclose(got, 0.25))
            self.assertEqual(src.frames, BLOCK_SAMPLES)
            self.assertEqual(src.blocks, 1)
            self.assertEqual(src.capture_mode, "endpoint")
        src.stop()
        self.assertTrue(delegate.stopped, "stop() 应同时停掉回退音源")
        self.assertFalse(src.is_running)
        self.assertIsNone(src.error)

    def test_proctap_unavailable_also_falls_back_to_endpoint(self) -> None:
        FakeLoopbackSource.blocks_per_instance = [[]]
        with mock.patch.object(W, "ProcessAudioCapture", None), mock.patch.object(
            W, "_load_process_capture", side_effect=ImportError("No module named 'proctap'")
        ), mock.patch.object(W, "_live_sessions", return_value=self._target_sessions()), mock.patch.object(
            W, "process_name", return_value=self.TARGET_NAME
        ):
            src = W.WindowAudioSource(pid=4321, allow_fallback=True)
            src.start()
            self.addCleanup(src.stop)
            self.assertEqual(src.capture_mode, "endpoint")
            self.assertIn("proc-tap", src.fallback_note)
            self.assertIn("不可用", src.fallback_note)
            self.assertEqual(FakeLoopbackSource.created[0].device.id, "{TARGET-SPEAKER}")

    def test_no_matching_session_falls_back_to_default_loopback(self) -> None:
        FakeLoopbackSource.blocks_per_instance = [[np.full(BLOCK_SAMPLES, 0.1, dtype=np.float32)]]
        sessions = [_session(999, "other.exe", 1, "{OTHER}|\\Device\\x")]
        with mock.patch.object(W, "_live_sessions", return_value=sessions), mock.patch.object(
            W, "process_name", return_value=""
        ):
            src = W.WindowAudioSource(pid=4321, allow_fallback=True)
            src.start()
            self.addCleanup(src.stop)
            self.assertEqual(src.capture_mode, "loopback")
            self.assertIn("默认扬声器", src.fallback_note)
            self.assertEqual(len(FakeLoopbackSource.created), 1)
            self.assertIsNone(FakeLoopbackSource.created[0].device, "默认回退不指定设备，由 LoopbackSource 取默认扬声器")
            got, _ = _read_until(src, BLOCK_SAMPLES, timeout=2.0)
            self.assertTrue(np.allclose(got, 0.1))

    def test_pycaw_unavailable_falls_back_to_default_loopback(self) -> None:
        FakeLoopbackSource.blocks_per_instance = [[]]
        with mock.patch.object(W, "_live_sessions", return_value=None), mock.patch.object(
            W, "process_name", return_value=self.TARGET_NAME
        ):
            src = W.WindowAudioSource(pid=4321, allow_fallback=True)
            src.start()
            self.addCleanup(src.stop)
            self.assertEqual(src.capture_mode, "loopback")
            self.assertEqual(len(FakeLoopbackSource.created), 1)
            self.assertIsNone(FakeLoopbackSource.created[0].device)
            self.assertIn("默认扬声器", src.fallback_note)

    def test_endpoint_delegate_start_failure_falls_back_to_default_loopback(self) -> None:
        FakeLoopbackSource.fail_start = [True]  # 第 1 个（endpoint）打不开
        FakeLoopbackSource.blocks_per_instance = [[], [np.full(BLOCK_SAMPLES, 0.15, dtype=np.float32)]]
        with mock.patch.object(W, "_live_sessions", return_value=self._target_sessions()), mock.patch.object(
            W, "process_name", return_value=self.TARGET_NAME
        ):
            src = W.WindowAudioSource(pid=4321, allow_fallback=True)
            src.start()
            self.addCleanup(src.stop)
            self.assertEqual(src.capture_mode, "loopback", "指定端点打不开时应继续回退默认扬声器")
            self.assertEqual(len(FakeLoopbackSource.created), 2)
            self.assertEqual(FakeLoopbackSource.created[0].device.id, "{TARGET-SPEAKER}")
            self.assertIsNone(FakeLoopbackSource.created[1].device)
            self.assertIn("打不开", src.fallback_note)
            self.assertIn("默认扬声器", src.fallback_note)
            got, _ = _read_until(src, BLOCK_SAMPLES, timeout=2.0)
            self.assertTrue(np.allclose(got, 0.15), "应采集到默认回退音源的块")

    def test_all_fallbacks_fail_raises_chinese_runtime_error(self) -> None:
        FakeLoopbackSource.fail_start = [True, True]
        FakeLoopbackSource.blocks_per_instance = [[], []]
        with mock.patch.object(W, "_live_sessions", return_value=self._target_sessions()), mock.patch.object(
            W, "process_name", return_value=self.TARGET_NAME
        ):
            src = W.WindowAudioSource(pid=4321, allow_fallback=True)
            with self.assertRaises(RuntimeError) as ctx:
                src.start()
        msg = str(ctx.exception)
        self.assertIn("无法捕获窗口声音", msg)
        self.assertIn("回退默认扬声器也失败", msg)
        self.assertIn("模拟回退设备打不开", msg)
        self.assertFalse(src.is_running)
        self.assertEqual(src.capture_mode, "")
        self.assertEqual(len(FakeLoopbackSource.created), 2)

    def test_fallback_disabled_does_not_touch_loopback(self) -> None:
        with mock.patch.object(W, "_live_sessions", side_effect=AssertionError("不应查询 pycaw")) as sessions:
            src = W.WindowAudioSource(pid=4321, allow_fallback=False)
            with self.assertRaises(RuntimeError) as ctx:
                src.start()
        self.assertIn("无法捕获窗口声音", str(ctx.exception))
        sessions.assert_not_called()
        self.assertEqual(FakeLoopbackSource.created, [])
        self.assertEqual(src.capture_mode, "")

    def test_endpoint_delegate_read_error_surfaces_via_read(self) -> None:
        FakeLoopbackSource.fail_read = [True]
        FakeLoopbackSource.blocks_per_instance = [[]]
        with mock.patch.object(W, "_live_sessions", return_value=self._target_sessions()), mock.patch.object(
            W, "process_name", return_value=self.TARGET_NAME
        ):
            src = W.WindowAudioSource(pid=4321, allow_fallback=True)
            src.start()
            self.addCleanup(src.stop)
            self.assertEqual(src.capture_mode, "endpoint")
            raised: RuntimeError | None = None
            deadline = time.perf_counter() + 2.0
            while time.perf_counter() < deadline:
                try:
                    got = src.read(timeout=0.05)
                except RuntimeError as exc:
                    raised = exc
                    break
                if got is None and src.error is not None:
                    # 错误可能已记录但还没到 read 抛出的时机：再读一次即可抛出
                    continue
            self.assertIsNotNone(raised, "回退采集读失败应通过 read() 抛 RuntimeError，而不是静默空转")
            assert raised is not None
            self.assertIn("无法捕获窗口声音", str(raised))
            self.assertIn("回退扬声器采集失败", str(raised))
            self.assertIn("模拟回退采集失败", str(raised))


# ------------------------------------------------------------------ locate_process_endpoint
class LocateEndpointTest(unittest.TestCase):
    def test_exact_pid_active_wins_over_earlier_same_name(self) -> None:
        sessions = [
            _session(111, "cloudmusic.exe", 1, "{SPK-NAME-FIRST}|\\Device\\a"),
            _session(222, "cloudmusic.exe", 0, "{SPK-TARGET-INACTIVE}|\\Device\\b"),
            _session(222, "other.exe", 1, "{SPK-TARGET-ACTIVE}|\\Device\\c"),
            _session(333, "cloudmusic.exe", 1, "{SPK-NAME-LATER}|\\Device\\d"),
        ]
        got = W.locate_process_endpoint(222, "cloudmusic.exe", _sessions=sessions)
        self.assertEqual(got, "{SPK-TARGET-ACTIVE}", "精确 pid 的活跃会话优先于同名进程")
        with mock.patch.object(W, "_live_sessions", side_effect=AssertionError("传了 _sessions 不应查真实会话")):
            self.assertEqual(W.locate_process_endpoint(333, "", _sessions=sessions), "{SPK-NAME-LATER}")

    def test_name_fallback_is_case_insensitive_and_skips_inactive(self) -> None:
        sessions = [
            _session(500, "Chrome.exe", 0, "{SPK-INACTIVE}|\\Device\\a"),
            _session(501, "CHROME.EXE", 1, "{SPK-ACTIVE}|\\Device\\b"),
            _session(600, "chrome.exe", 1, "{SPK-OTHER-ACTIVE}|\\Device\\c"),
        ]
        # 目标窗口 pid（999）没有自己的会话（常见于浏览器：窗口在 browser 进程，声音在别的进程）
        got = W.locate_process_endpoint(999, "chrome.exe", _sessions=sessions)
        self.assertEqual(got, "{SPK-ACTIVE}", "同名活跃会话里取先枚举到的；忽略大小写")
        self.assertEqual(W.locate_process_endpoint(999, "  Chrome.EXE ", _sessions=sessions), "{SPK-ACTIVE}")

    def test_inactive_only_sessions_return_none(self) -> None:
        sessions = [
            _session(222, "cloudmusic.exe", 0, "{SPK-INACTIVE}|\\Device\\a"),
            _session(222, "cloudmusic.exe", 2, "{SPK-EXPIRED}|\\Device\\b"),
        ]
        self.assertIsNone(W.locate_process_endpoint(222, "cloudmusic.exe", _sessions=sessions))
        self.assertIsNone(W.locate_process_endpoint(0, "cloudmusic.exe", _sessions=sessions))

    def test_malformed_identifiers_are_skipped(self) -> None:
        sessions = [
            _session(700, "app.exe", 1, None),
            _session(700, "app.exe", 1, ""),
            _session(700, "app.exe", 1, "   |\\Device\\x"),
            _session(700, "app.exe", 1, 12345),
            _session(700, "app.exe", 1, ["{LIST}|\\Device\\x"]),
            _session(700, "other.exe", 1, "{GOOD}|\\Device\\z"),
        ]
        self.assertEqual(W.locate_process_endpoint(700, "app.exe", _sessions=sessions), "{GOOD}")
        self.assertEqual(W._session_speaker_id("{A}.{B}|\\Device\\x%b{0}"), "{A}.{B}")
        self.assertEqual(W._session_speaker_id("  {A}.{B}  |rest"), "{A}.{B}")
        self.assertEqual(W._session_speaker_id(None), "")
        self.assertEqual(W._session_speaker_id("|rest"), "")

    def test_no_match_empty_and_unavailable_return_none(self) -> None:
        sessions = [_session(111, "other.exe", 1, "{SPK}|\\Device\\a")]
        self.assertIsNone(W.locate_process_endpoint(222, "cloudmusic.exe", _sessions=sessions))
        self.assertIsNone(W.locate_process_endpoint(0, "", _sessions=sessions))
        self.assertIsNone(W.locate_process_endpoint(222, "", _sessions=[]))
        self.assertIsNone(W.locate_process_endpoint(222, "", _sessions=()))
        with mock.patch.object(W, "_live_sessions", return_value=None):
            self.assertIsNone(W.locate_process_endpoint(222, "cloudmusic.exe"))
        with mock.patch.object(W, "_live_sessions", side_effect=OSError("COM 不可用")):
            self.assertIsNone(W.locate_process_endpoint(222, "cloudmusic.exe"), "pycaw/COM 异常不能抛给调用方")

    def test_sessions_without_process_object_can_still_match(self) -> None:
        # 真实 pycaw：Process 属性可能为 None（pid 0 的系统声音会话）；进程名匹配只认 Process.pid/name
        no_proc = SimpleNamespace(Process=None, ProcessId=800, State=1, Identifier="{SPK-NOPROC}|\\Device\\x")
        self.assertEqual(W.locate_process_endpoint(800, "", _sessions=[no_proc]), "{SPK-NOPROC}")
        self.assertIsNone(W.locate_process_endpoint(0, "cloudmusic.exe", _sessions=[no_proc]))

    def test_broken_session_objects_do_not_break_matching(self) -> None:
        class Exploding:
            @property
            def Process(self):
                raise RuntimeError("COM 炸了")

        class BadState:
            Process = None
            ProcessId = 900
            Identifier = "{SPK-BADSTATE}|\\Device\\x"

            @property
            def State(self):
                raise RuntimeError("state 炸了")

        sessions = [object(), Exploding(), BadState(), _session(900, "app.exe", 1, "{SPK-GOOD}|\\Device\\y")]
        self.assertEqual(W.locate_process_endpoint(900, "app.exe", _sessions=sessions), "{SPK-GOOD}")


# ------------------------------------------------------------------ window_pid / process_name / proctap_available
class WindowPidTest(unittest.TestCase):
    @staticmethod
    def _wc():
        from app.engine import window_capture

        return window_capture

    def test_zero_or_invalid_hwnd_returns_zero(self) -> None:
        for bad in (0, -1, -12345, None, "abc", "", [], 3.5):
            self.assertEqual(W.window_pid(bad), 0, f"hwnd={bad!r} 应返回 0")
        # 无效句柄（is_window 判否）：即使 window_pid 内部有其它兜底也不应返回非零 pid
        wc = self._wc()
        with mock.patch.object(wc, "is_window", return_value=False), mock.patch.object(
            wc, "_pid_of", side_effect=AssertionError("无效句柄不应再查进程")
        ):
            self.assertEqual(W.window_pid(0x7FFF_FFF0), 0)

    def test_non_windows_returns_zero(self) -> None:
        with mock.patch.object(W.sys, "platform", "linux"):
            self.assertEqual(W.window_pid(12345), 0)

    def test_public_window_list_is_used_first(self) -> None:
        wc = self._wc()
        infos = [SimpleNamespace(hwnd=100, pid=111), SimpleNamespace(hwnd=200, pid=222)]
        with mock.patch.object(wc, "is_window", return_value=True), mock.patch.object(
            wc, "list_windows", return_value=infos
        ) as list_windows, mock.patch.object(wc, "_pid_of", side_effect=AssertionError("不应走私有兜底")):
            self.assertEqual(W.window_pid(200), 222)
            list_windows.assert_called_once_with(include_minimized=True)
            # 枚举列表里没有（窗口被过滤）：才退回 _pid_of
            with mock.patch.object(wc, "_pid_of", return_value=333) as pid_of:
                self.assertEqual(W.window_pid(300), 333)
                pid_of.assert_called_once_with(300)

    def test_private_pid_of_fallback_when_not_enumerated(self) -> None:
        wc = self._wc()
        with mock.patch.object(wc, "is_window", return_value=True), mock.patch.object(
            wc, "list_windows", return_value=[]
        ), mock.patch.object(wc, "_pid_of", return_value=333) as pid_of:
            self.assertEqual(W.window_pid(0x1234), 333)
        pid_of.assert_called_once_with(0x1234)

    def test_missing_private_helper_still_safe(self) -> None:
        wc = self._wc()
        # _pid_of 缺失/抛错：仍有 ctypes 兜底；无效句柄最终返回 0，不抛异常
        with mock.patch.object(wc, "is_window", return_value=True), mock.patch.object(
            wc, "list_windows", return_value=[]
        ), mock.patch.object(wc, "_pid_of", side_effect=RuntimeError("boom")):
            got = W.window_pid(0x7FFF_FFF0)
        self.assertIsInstance(got, int)
        if sys.platform != "win32":
            self.assertEqual(got, 0)

    def test_process_name_edges(self) -> None:
        for bad in (0, -5, None, "abc"):
            self.assertEqual(W.process_name(bad), "", f"pid={bad!r} 应返回空串")
        got = W.process_name(os.getpid())
        self.assertIsInstance(got, str)
        # 本机有 psutil（或 Win32 查询）时，当前进程名非空
        if got:
            self.assertIn("python", got.lower())

    def test_proctap_available_is_false_safe(self) -> None:
        self.assertIsInstance(W.proctap_available(), bool)  # 装了 True / numpy-only CI False，都不抛异常
        with mock.patch.object(W.sys, "platform", "linux"):
            self.assertFalse(W.proctap_available())
        with mock.patch.object(W.importlib.util, "find_spec", return_value=None):
            self.assertFalse(W.proctap_available())
        with mock.patch.object(W.importlib.util, "find_spec", side_effect=[object(), object()]):
            self.assertTrue(W.proctap_available())
        with mock.patch.object(W.importlib.util, "find_spec", side_effect=[object(), None]):
            self.assertFalse(W.proctap_available(), "缺少 _native 扩展应判为不可用")
        with mock.patch.object(W.importlib.util, "find_spec", side_effect=ValueError("坏包")):
            self.assertFalse(W.proctap_available())


# ------------------------------------------------------------------ 工厂 / 流水线接线
class FactoryTest(unittest.TestCase):
    def test_create_source_window_returns_window_audio_source(self) -> None:
        src = A.create_source(
            "window",
            audio_window_hwnd=1234,
            audio_window_pid=4321,
            audio_window_title="云音乐",
            block_ms=50,
            allow_fallback=False,
        )
        self.assertIsInstance(src, W.WindowAudioSource)
        self.assertIsInstance(src, A.AudioSource)
        self.assertEqual(
            (src.hwnd, src.pid, src.title, src.block_ms, src.allow_fallback),
            (1234, 4321, "云音乐", 50, False),
        )
        self.assertEqual(src.capture_mode, "")
        self.assertEqual(src.fallback_note, "")
        # 默认参数
        src2 = A.create_source("window")
        self.assertIsInstance(src2, W.WindowAudioSource)
        self.assertEqual((src2.hwnd, src2.pid, src2.title, src2.block_ms, src2.allow_fallback), (0, 0, "", 100, True))
        # 旧位置参数（device_id / file_path / block_ms）对 window 类型无影响；出错不打开设备
        src3 = A.create_source("window", "some-device-id", "some.wav", 80, audio_window_pid=7)
        self.assertIsInstance(src3, W.WindowAudioSource)
        self.assertEqual((src3.block_ms, src3.pid), (80, 7))
        # audio.WindowAudioSource 懒导出与 window_audio 里是同一个类
        self.assertIs(A.WindowAudioSource, W.WindowAudioSource)
        self.assertIn("WindowAudioSource", A.__all__)
        self.assertTrue(hasattr(A, "__getattr__"))
        with self.assertRaises(AttributeError):
            _ = A.NoSuchAudioThing  # type: ignore[attr-defined]

    def test_existing_source_kinds_unchanged(self) -> None:
        with mock.patch.object(A, "LoopbackSource", return_value="loop-src") as loop_cls:
            self.assertEqual(A.create_source("loopback"), "loop-src")
            loop_cls.assert_called_once_with(device=None, block_ms=100)
        with mock.patch.object(A, "MicSource", return_value="mic-src") as mic_cls:
            self.assertEqual(A.create_source("mic", block_ms=60), "mic-src")
            mic_cls.assert_called_once_with(device=None, block_ms=60)
        with self.assertRaises(RuntimeError):
            A.create_source("file")
        with self.assertRaises(RuntimeError):
            A.create_source("nope")

    def test_pipeline_make_source_window_branch(self) -> None:
        cfg = SimpleNamespace(
            source="window",
            audio_window_hwnd=111,
            audio_window_pid=222,
            audio_window_title="标题",
            device_id="stale-device",
            file_path="",
        )
        src = LivePipeline(cfg, SimpleNamespace())._make_source()
        self.assertIsInstance(src, W.WindowAudioSource)
        self.assertEqual((src.hwnd, src.pid, src.title), (111, 222, "标题"))
        # 旧配置对象没有 audio_window_* 字段：按 0/"" 处理，不抛 AttributeError
        cfg_old = SimpleNamespace(source="window", device_id="", file_path="")
        src_old = LivePipeline(cfg_old, SimpleNamespace())._make_source()
        self.assertIsInstance(src_old, W.WindowAudioSource)
        self.assertEqual((src_old.hwnd, src_old.pid, src_old.title), (0, 0, ""))
        # 旧音源分支不受影响
        with mock.patch.object(A, "WavFileSource", return_value="wav-src") as wav_cls:
            cfg_file = SimpleNamespace(source="file", file_path="a.wav", device_id="")
            self.assertEqual(LivePipeline(cfg_file, SimpleNamespace())._make_source(), "wav-src")
            wav_cls.assert_called_once_with("a.wav", realtime=True)
        with mock.patch.object(A, "find_device", return_value=None), mock.patch.object(
            A, "LoopbackSource", return_value="loop-src"
        ) as loop_cls:
            cfg_loop = SimpleNamespace(source="loopback", device_id="", file_path="")
            self.assertEqual(LivePipeline(cfg_loop, SimpleNamespace())._make_source(), "loop-src")
            loop_cls.assert_called_once_with(None)
        with mock.patch.object(A, "MicSource", return_value="mic-src") as mic_cls:
            cfg_mic = SimpleNamespace(source="mic", device_id="", file_path="")
            self.assertEqual(LivePipeline(cfg_mic, SimpleNamespace())._make_source(), "mic-src")
            mic_cls.assert_called_once_with(None)

    def test_setup_status_carries_fallback_note_and_keeps_prefix(self) -> None:
        class FakeSource:
            def __init__(self, note: str) -> None:
                self.fallback_note = note
                self.started = False

            def start(self) -> None:
                self.started = True

        def run(note: str) -> tuple[_RecEvents, FakeSource]:
            events = _RecEvents()
            cfg = SimpleNamespace(
                source="window",
                src_lang="zh",
                tgt_lang="en",
                num_threads=1,
                mt_mode="quality",
                speech_engine="local",
                s2st_model="",
                tts=False,
                refine=False,
                punctuation=False,
                pause_on_silence=True,
            )
            src = FakeSource(note)
            pipe = LivePipeline(
                cfg,
                events,
                asr=_FakeASR(),
                translator=_FakeTranslator(),
                segmenter=_FakeSegmenter(),
                source=src,
            )
            pipe._setup()
            return events, src

        events, src = run("未找到窗口对应的进程；已改用默认扬声器（系统声音）")
        self.assertTrue(src.started)
        self.assertEqual(events.errors, [])
        joined = " | ".join(events.statuses)
        self.assertIn("同传已开始（", joined)
        self.assertIn("已改用默认扬声器", joined)
        self.assertTrue(any(s.startswith("同传已开始") for s in events.statuses), "保留『同传已开始』前缀")

        events_plain, _ = run("")
        # 普通音源（如 loopback）：不加括号，行为与旧版完全一致
        self.assertIn("同传已开始", events_plain.statuses)
        self.assertFalse(any(s.startswith("同传已开始（") for s in events_plain.statuses))


if __name__ == "__main__":
    unittest.main(verbosity=2)
