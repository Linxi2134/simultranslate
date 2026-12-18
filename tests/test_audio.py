"""音频采集测试：设备枚举、WavFileSource 一致性/实时节奏、loopback 真实采集、重采样。

用法（项目根目录，必须用项目 venv）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 tests\\test_audio.py

loopback 用例在静音环境下也能通过（只验证能打开、能出块、格式正确），
声卡切到有声音时会打印更大幅值。
"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import ASR_DIR  # noqa: E402
from app.engine import audio as A  # noqa: E402
from app.models import AudioDeviceInfo  # noqa: E402

SAMPLE_RATE = A.SAMPLE_RATE
TEST_WAV = ASR_DIR / "test_wavs" / "1.wav"
TEST_WAV_8K = ASR_DIR / "test_wavs" / "8k.wav"


def drain(src: A.AudioSource, extra_s: float = 1.5) -> np.ndarray:
    """把音源的所有块取完（直到 finished 且队列空）。"""
    chunks: list[np.ndarray] = []
    t_end = time.perf_counter() + extra_s + 30.0
    while time.perf_counter() < t_end:
        block = src.read(timeout=0.2)
        if block is not None:
            chunks.append(block)
            continue
        if src.finished:
            break
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(chunks)


def fft_peak(x: np.ndarray, sr: int) -> float:
    if x.size == 0:
        return 0.0
    spec = np.abs(np.fft.rfft(x * np.hanning(x.size)))
    return float(np.argmax(spec) * sr / x.size)


class AudioTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="simultrans_audio_"))

    # ------------------------------------------------------------------ 设备
    def test_01_list_devices(self) -> None:
        devices = A.list_devices(include_loopback=True)
        self.assertTrue(devices, "没有枚举到任何音频设备")
        loopbacks = [d for d in devices if d.is_loopback]
        mics = [d for d in devices if not d.is_loopback]
        ids = [d.id for d in devices]
        self.assertEqual(len(ids), len(set(ids)), "设备 id 有重复")
        for d in devices:
            self.assertIsInstance(d, AudioDeviceInfo)
            self.assertTrue(d.id)
            self.assertTrue(d.name)
            self.assertGreaterEqual(d.channels, 1)
        print(f"\n  设备: {len(devices)} 个（loopback {len(loopbacks)} / 麦克风 {len(mics)}）")
        for d in devices:
            print(f"    {'LOOP' if d.is_loopback else 'MIC '} {'默认' if d.is_default else '    '} {d.label()}")
        self.assertTrue(loopbacks, "没有 loopback 设备（系统声音不可采集）")
        dl = A.default_loopback()
        print(f"  default_loopback = {dl.label() if dl else None}")
        self.assertIsNotNone(dl)
        assert dl is not None
        self.assertTrue(dl.is_loopback)
        self.assertTrue(dl.is_default, "默认 loopback 未标记为默认设备")
        # include_loopback=False 时不应含 loopback
        only_mic = A.list_devices(include_loopback=False)
        self.assertTrue(all(not d.is_loopback for d in only_mic))

    # ------------------------------------------------------------------ WAV
    def test_02_wavfile_16k_consistency(self) -> None:
        """16k 单声道 wav：读出的数据与 soundfile 原数据完全一致。"""
        self.assertTrue(TEST_WAV.is_file(), f"缺少测试 wav: {TEST_WAV}")
        import soundfile as sf

        raw, sr = sf.read(str(TEST_WAV), dtype="float32", always_2d=False)
        raw = A.to_mono(raw)
        self.assertEqual(sr, SAMPLE_RATE, "测试 wav 不是 16k，用例前提不成立")

        src = A.WavFileSource(str(TEST_WAV), realtime=False, block_ms=100)
        self.assertAlmostEqual(src.duration, raw.size / SAMPLE_RATE, places=3)
        with src:
            got = drain(src)
        self.assertEqual(got.dtype, np.float32)
        self.assertEqual(got.ndim, 1)
        self.assertEqual(got.size, raw.size, f"采样点数不一致: {got.size} vs {raw.size}")
        maxdiff = float(np.abs(got - raw).max())
        print(f"\n  16k wav: {raw.size / SAMPLE_RATE:.2f}s, {got.size} 采样, maxdiff={maxdiff:.2e}")
        self.assertLess(maxdiff, 1e-6)
        self.assertTrue(src.finished)

    def test_03_wavfile_8k_resample(self) -> None:
        """8k 单声道 wav：自动线性插值到 16k，时长保持。"""
        self.assertTrue(TEST_WAV_8K.is_file(), f"缺少测试 wav: {TEST_WAV_8K}")
        import soundfile as sf

        info = sf.info(str(TEST_WAV_8K))
        self.assertEqual(info.samplerate, 8000)
        src = A.WavFileSource(str(TEST_WAV_8K), realtime=False, block_ms=100)
        with src:
            got = drain(src)
        self.assertEqual(src.src_rate, 8000)
        expect = info.frames * SAMPLE_RATE / 8000
        print(
            f"\n  8k wav: 原 {info.frames} 采样 @8k = {info.duration:.2f}s → "
            f"{got.size} 采样 @16k = {got.size / SAMPLE_RATE:.2f}s"
        )
        self.assertAlmostEqual(got.size, expect, delta=4)
        self.assertAlmostEqual(got.size / SAMPLE_RATE, info.duration, delta=0.02)

    def test_04_wavfile_realtime_pacing(self) -> None:
        """realtime=True 时按真实时间节奏出块（1s 音频 ≈ 1s 读完）。"""
        import soundfile as sf

        sr = 16000
        t = np.arange(int(sr * 1.0), dtype=np.float32) / sr
        sig = (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        path = self.tmp / "tone_1s.wav"
        sf.write(str(path), sig, sr, subtype="PCM_16")

        src = A.WavFileSource(str(path), realtime=True, block_ms=100)
        t0 = time.perf_counter()
        with src:
            got = drain(src)
        wall = time.perf_counter() - t0
        print(f"\n  realtime: 1.00s 音频, wall={wall:.2f}s, 块数={src.blocks}, 采样={got.size}")
        self.assertAlmostEqual(got.size / SAMPLE_RATE, 1.0, delta=0.05)
        self.assertGreater(wall, 0.85, "realtime=True 没有按实时节奏产出")
        self.assertLess(wall, 3.0, "realtime=True 过慢")

    # ------------------------------------------------------------------ loopback
    def test_05_loopback_capture_1s(self) -> None:
        """打开默认 loopback，采集 1 秒（静音也可以）。"""
        dev = A.default_loopback()
        self.assertIsNotNone(dev, "没有 loopback 设备")
        assert dev is not None
        src = A.LoopbackSource(device=dev, block_ms=100)
        t0 = time.perf_counter()
        with src:
            time.sleep(0.2)  # 等录音线程进入
            got = A.collect(src, 1.0)
        wall = time.perf_counter() - t0
        self.assertIsNone(src.error, f"loopback 采集线程异常: {src.error}")
        self.assertEqual(got.dtype, np.float32)
        self.assertEqual(got.ndim, 1)
        dur = got.size / SAMPLE_RATE
        peak = float(np.abs(got).max()) if got.size else 0.0
        rms = float(np.sqrt(np.mean(got**2))) if got.size else 0.0
        print(
            f"\n  loopback({dev.name}): {got.size} 采样 = {dur:.2f}s, wall={wall:.2f}s, "
            f"块数={src.blocks}, 块均值={got.size / max(src.blocks, 1):.0f} 采样, "
            f"peak={peak:.4f} rms={rms:.5f}, 采样率(设备)={src.recorder_rate}"
        )
        self.assertAlmostEqual(dur, 1.0, delta=0.35)
        self.assertLess(peak, 1.0001)
        self.assertGreater(src.blocks, 3, "块数过少，采集线程可能没跑")

    def test_06_loopback_paused_returns_none(self) -> None:
        """未 start() 的源 read() 超时应返回 None，而不是阻塞/抛错。"""
        dev = A.default_loopback()
        self.assertIsNotNone(dev)
        src = A.LoopbackSource(device=dev)
        t0 = time.perf_counter()
        self.assertIsNone(src.read(timeout=0.05))
        self.assertLess(time.perf_counter() - t0, 0.5)
        self.assertFalse(src.is_running)

    # ------------------------------------------------------------------ 重采样 / 工厂
    def test_07_resample_linear_48k_to_16k(self) -> None:
        sr_in, sr_out = 48000, 16000
        t = np.arange(sr_in, dtype=np.float32) / sr_in
        sig = (0.5 * np.sin(2 * np.pi * 1000 * t)).astype(np.float32)
        out = A.resample_linear(sig, sr_in, sr_out)
        peak = fft_peak(out, sr_out)
        print(f"\n  48k→16k: {sig.size}→{out.size} 采样, 主频 {peak:.1f}Hz（应 ≈1000Hz）")
        self.assertEqual(out.size, sr_out)
        self.assertAlmostEqual(peak, 1000.0, delta=10.0)
        # 空输入 / 同采样率直通
        self.assertEqual(A.resample_linear(np.zeros(0, np.float32), 48000, 16000).size, 0)
        same = A.resample_linear(sig, 48000, 48000)
        self.assertEqual(same.size, sig.size)
        # 立体声 → 单声道
        st = np.stack([sig, sig], axis=1)
        mono = A.to_mono(st)
        self.assertEqual(mono.shape, (sig.size,))
        self.assertAlmostEqual(float(mono[10]), float(sig[10]), places=6)

    def test_08_create_source_factory(self) -> None:
        src = A.create_source("loopback")
        self.assertIsInstance(src, A.LoopbackSource)
        mic = A.create_source("mic")
        self.assertIsInstance(mic, A.MicSource)
        wav = self.tmp / "mini.wav"
        import soundfile as sf

        sf.write(str(wav), np.zeros(1600, dtype=np.float32), 16000)
        fsrc = A.create_source("file", file_path=str(wav))
        self.assertIsInstance(fsrc, A.WavFileSource)
        with self.assertRaises(RuntimeError):
            A.create_source("file")
        with self.assertRaises(RuntimeError):
            A.create_source("nope")
        print("\n  工厂: loopback/mic/file 均正确，缺失参数与未知类型抛 RuntimeError")

    def test_09_mic_capture_optional(self) -> None:
        """麦克风可用时采集 0.5s；默认设备打不开时验证自动回退到其它麦克风。"""
        dev = A.default_microphone()
        if dev is None:
            self.skipTest("没有麦克风设备")
        src = A.MicSource(device=dev, block_ms=100)
        try:
            with src:
                time.sleep(0.2)
                got = A.collect(src, 0.5)
        except RuntimeError as exc:
            self.skipTest(f"麦克风打不开: {exc}")
        if src.error:
            self.skipTest(f"本机麦克风不可采集（环境限制）: {src.error}")
        peak = float(np.abs(got).max()) if got.size else 0.0
        actual = src.device.name if src.device else "?"
        print(
            f"\n  麦克风: 请求={dev.name} 实际={actual} ({got.size / SAMPLE_RATE:.2f}s, "
            f"peak={peak:.4f}, 原生采样率={src.recorder_rate})"
        )
        if src.fallback_note:
            print(f"  回退: {src.fallback_note}")
        if got.size:
            self.assertAlmostEqual(got.size / SAMPLE_RATE, 0.5, delta=0.3)
        else:
            self.skipTest("麦克风没返回数据")


class _FakeRecorder:
    """假 soundcard 录音器：按脚本抛错/返回数据，脚本用完后持续返回静音。"""

    def __init__(self, script) -> None:
        self.script = list(script)
        self.calls = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def record(self, numframes):
        self.calls += 1
        item = self.script.pop(0) if self.script else np.zeros(numframes, dtype=np.float32)
        if isinstance(item, Exception):
            raise item
        return item


class _StubDeviceSource(A._DeviceSource):
    """不打开真实设备：_open 直接返回假录音器，用来验证读错误重试逻辑。"""

    is_loopback_required = False

    def __init__(self, recorder, device) -> None:
        super().__init__(device=device, block_ms=10, allow_fallback=False)
        self._fake_recorder = recorder

    def _resolve_device(self):
        return self.device

    def _open_mic(self, sc, device):
        return object()

    def _open(self, mic):
        return self._fake_recorder, A.SAMPLE_RATE, 160


class AudioRobustnessTest(unittest.TestCase):
    """设备采集健壮性（假录音器，无需声卡）：瞬时读错误重试、持续错误抛错。"""

    @staticmethod
    def _device():
        return AudioDeviceInfo(id="fake-mic", name="假麦克风", is_loopback=False, is_default=True)

    @staticmethod
    def _wait(predicate, timeout: float = 3.0) -> bool:
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            if predicate():
                return True
            time.sleep(0.01)
        return bool(predicate())

    def test_transient_read_errors_are_retried(self):
        rec = _FakeRecorder(
            [
                RuntimeError("瞬时抖动"),
                None,
                np.zeros(160, np.float32),
                RuntimeError("又抖一下"),
                np.ones(160, np.float32),
            ]
        )
        src = _StubDeviceSource(rec, self._device())
        with mock.patch.object(A, "_sc", lambda: None), mock.patch.object(
            A, "_READ_RETRY_WAIT", 0.005
        ):
            src.start()
            try:
                ok = self._wait(lambda: src.frames >= 320)
            finally:
                src.stop()
        self.assertTrue(ok, f"瞬时错误后没有恢复采集（frames={src.frames}, error={src.error}）")
        self.assertIsNone(src.error)
        self.assertGreaterEqual(src.blocks, 2)
        self.assertGreaterEqual(rec.calls, 5)

    def test_persistent_read_errors_eventually_fail(self):
        rec = _FakeRecorder([RuntimeError("设备挂了")] * 20)
        src = _StubDeviceSource(rec, self._device())
        with mock.patch.object(A, "_sc", lambda: None), mock.patch.object(
            A, "_READ_RETRY_WAIT", 0.005
        ):
            src.start()
            try:
                ok = self._wait(lambda: src.error is not None)
            finally:
                src.stop()
        self.assertTrue(ok, "持续读失败没有上报错误")
        self.assertIn("录音失败", src.error or "")
        self.assertEqual(src.frames, 0)


def main() -> int:
    print("=== 音频设备 ===")
    for d in A.list_devices():
        print(f"  {'LOOP' if d.is_loopback else 'MIC '} {d.label()}  id={d.id}")
    print(f"  default_loopback = {A.default_loopback()}")
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(AudioTest))
    suite.addTests(loader.loadTestsFromTestCase(AudioRobustnessTest))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
