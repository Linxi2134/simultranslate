"""TTS 测试：合成中英混读 wav，报告时长 / 合成耗时 / RTF，并验证异步播放出声。

用法（项目根目录，必须用项目 venv）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 tests\\test_tts.py

模型：%LOCALAPPDATA%\\SimulTranslate\\models\\vits-melo-tts-zh_en（缺 model/tokens 时 is_ready=False）。
注意：发布包里的 model.int8.onnx 在本机会 Protobuf 解析失败，Speaker 会自动退回 model.onnx。
"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import TTS_DIR  # noqa: E402
from app.engine import audio as A  # noqa: E402
from app.engine.tts import Speaker, resolve_tts_files  # noqa: E402

SENTENCE = "你好，欢迎使用同传小译。Hello world."


def peak_of(x: np.ndarray) -> float:
    return float(np.abs(x).max()) if x.size else 0.0


class TtsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="simultrans_tts_"))
        cls.spk = Speaker(num_threads=2)
        if not cls.spk.is_ready:
            raise unittest.SkipTest(f"TTS 模型未就绪: {cls.spk.describe()}")
        t0 = time.perf_counter()
        try:
            cls.spk.load()
        except RuntimeError as exc:
            raise unittest.SkipTest(f"TTS 模型加载失败: {exc}") from exc
        cls.load_wall = time.perf_counter() - t0

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.spk.close()
        except Exception:  # noqa: BLE001
            pass

    def test_01_model_ready(self) -> None:
        files = resolve_tts_files()
        self.assertIsNotNone(files)
        assert files is not None
        self.assertTrue(Path(files["tokens"]).is_file())
        print(f"\n  {self.spk.describe()}  load={self.load_wall:.2f}s  sr={self.spk.sample_rate}")
        print(f"  候选模型: {files.get('models')}")
        if self.spk._bad_models:  # noqa: SLF001 - 测试内窥
            print(f"  损坏/不可用: {[Path(p).name for p in self.spk._bad_models]}")
        self.assertTrue(self.spk.loaded)
        self.assertGreater(self.spk.sample_rate, 8000)

    def test_02_synthesize_mixed_and_save(self) -> None:
        """合成本任务要求的句子，保存 wav，报告时长/耗时/RTF。"""
        import soundfile as sf

        t0 = time.perf_counter()
        samples, sr = self.spk.synthesize(SENTENCE)
        wall = time.perf_counter() - t0
        dur = samples.size / sr
        out = self.tmp / "tts_zh_en.wav"
        sf.write(str(out), samples, sr, subtype="PCM_16")
        size = out.stat().st_size
        print(
            f"\n  文本: {SENTENCE}\n"
            f"  音频: {dur:.2f}s @ {sr}Hz, 峰值={peak_of(samples):.3f}, "
            f"合成耗时={wall:.2f}s, RTF={wall / dur:.3f}, wav={out} ({size / 1024:.0f}KB)"
        )
        self.assertGreater(dur, 1.5, "合成音频过短")
        self.assertLess(dur, 12.0, "合成音频过长")
        self.assertGreater(peak_of(samples), 0.02, "合成音频近似静音")
        self.assertLess(peak_of(samples), 1.01)
        self.assertFalse(np.isnan(samples).any(), "合成音频含 NaN")
        self.assertTrue(out.is_file() and size > 20_000)

    def test_03_language_cases(self) -> None:
        """纯中文 / 纯英文都要能合成，RTF 记录。"""
        cases = [("zh", "今天天气不错，我们来测试语音合成。"), ("en", "The quick brown fox jumps over the lazy dog.")]
        print("\n  语种  字符  音频s  耗时s   RTF   峰值")
        for lang, text in cases:
            t0 = time.perf_counter()
            samples, sr = self.spk.synthesize(text, lang=lang)
            wall = time.perf_counter() - t0
            dur = samples.size / sr
            print(f"  {lang:<4}  {len(text):3d}  {dur:5.2f}  {wall:5.2f}  {wall / dur:6.3f}  {peak_of(samples):.3f}")
            self.assertGreater(dur, 0.8, f"{lang} 音频过短")
            self.assertGreater(peak_of(samples), 0.02, f"{lang} 音频近似静音")

    def test_04_say_async_plays_audio(self) -> None:
        """say() 异步入队 → 后台合成并播放；用 loopback 采集确认真的出声。"""
        dev = A.default_loopback()
        text = "现在开始同声传译。"
        if dev is None:
            self.skipTest("没有 loopback 设备，跳过出声验证")
        src = A.LoopbackSource(device=dev, block_ms=50)
        captured: list[np.ndarray] = []
        t0 = time.perf_counter()
        try:
            src.start()
            time.sleep(0.2)
            ok = self.spk.say(text, lang="zh")
            self.assertTrue(ok, "say() 应返回 True")
            # 异步：先合成再播放，等 playing=True 再采集（否则采到的是静音）
            deadline = time.perf_counter() + 20.0
            while not self.spk.playing and self.spk.error is None:
                if time.perf_counter() > deadline:
                    break
                time.sleep(0.05)
            self.assertTrue(self.spk.playing, f"20s 内未开始播放：{self.spk.error}")
            got = A.collect(src, 1.5)
            self.spk.wait(timeout=20.0)
            if src.error:
                self.skipTest(f"loopback 不可用: {src.error}")
            captured.append(got)
        finally:
            src.stop()
        wave = np.concatenate(captured) if captured else np.zeros(0, dtype=np.float32)
        peak = peak_of(wave)
        print(
            f"\n  异步朗读: say()→完成 {time.perf_counter() - t0:.2f}s, "
            f"loopback peak={peak:.4f} ({dev.name}), stats={self.spk.stats}"
        )
        self.assertIsNone(self.spk.error, f"朗读出错: {self.spk.error}")
        self.assertIn(dev.name, src.device.name if src.device else "")
        self.assertGreater(peak, 1e-3, "loopback 没采到 TTS 声音（扬声器静音/接错设备？）")

    def test_05_stop_is_fast(self) -> None:
        """stop() 能迅速打断长文本播放。"""
        long_text = "这是一段比较长的朗读内容，用来验证停止功能是否及时生效。" * 3
        self.assertTrue(self.spk.say(long_text, lang="zh"))
        time.sleep(0.8)
        t0 = time.perf_counter()
        self.spk.stop()
        dt = time.perf_counter() - t0
        self.assertLess(dt, 2.5, f"stop() 用了 {dt:.2f}s，太慢")
        self.assertFalse(self.spk.playing)
        print(f"\n  stop() 耗时 {dt:.2f}s，队列已清空")

    def test_06_missing_model_degrades(self) -> None:
        """模型缺失时 is_ready=False，say() 直接返回 False（不抛异常）。"""
        missing = Speaker(model_dir=Path(TTS_DIR).parent / "__no_such_tts_model__")
        self.assertFalse(missing.is_ready)
        self.assertFalse(missing.say("你好"))
        self.assertEqual(missing.stats["say"], 0)
        print(f"\n  缺失模型: {missing.describe()} → say() 返回 False")


def main() -> int:
    print(f"TTS 模型目录: {TTS_DIR}")
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.TestLoader().loadTestsFromTestCase(TtsTest)
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
