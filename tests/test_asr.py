"""流式 ASR 测试：模型自带 test_wavs 分块喂入、RTF、端点检测、格式兼容。

用法（项目根目录，必须用项目 venv）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 tests\\test_asr.py

输出会打印每个 wav 的识别文本、音频时长、解码耗时、RTF、单块解码延迟分位数。
"""
from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import ASR_DIR  # noqa: E402
from app.engine.asr import SAMPLE_RATE, StreamingASR  # noqa: E402

CHUNK_MS = 100
CHUNK = SAMPLE_RATE * CHUNK_MS // 1000  # 1600 采样

# 真机实测（int8 模型，greedy）的关键词的子集，避免依赖完整句子
EXPECT = {
    "0.wav": [("昨天",), ("MONDAY", "星期三")],
    "1.wav": [("这是",), ("ALWAYS",)],
    "2.wav": [("FREQUENTLY",)],
    "3.wav": [("时态",)],
}


def load_wav_mono16k(path: Path) -> np.ndarray:
    import soundfile as sf

    data, sr = sf.read(str(path), dtype="float32", always_2d=False)
    if np.asarray(data).ndim > 1:
        data = np.asarray(data).mean(axis=1)
    data = np.asarray(data, dtype=np.float32)
    if sr != SAMPLE_RATE:
        n = int(round(data.size * SAMPLE_RATE / sr))
        idx = np.linspace(0.0, data.size - 1.0, n)
        data = np.interp(idx, np.arange(data.size), data).astype(np.float32)
    return data


def wav_files() -> list[Path]:
    d = ASR_DIR / "test_wavs"
    if not d.is_dir():
        return []
    return sorted(p for p in d.glob("*.wav") if p.name != "8k.wav")


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    i = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
    return s[i]


class AsrTest(unittest.TestCase):
    asr: StreamingASR

    @classmethod
    def setUpClass(cls) -> None:
        cls.asr = StreamingASR(num_threads=2)
        if not cls.asr.is_ready:
            raise unittest.SkipTest(f"ASR 模型未就绪: {cls.asr.describe()}")
        t0 = time.perf_counter()
        cls.asr.load()
        cls.load_wall = time.perf_counter() - t0
        # 预热：跑一小段静音，把首次调用的内存/线程初始开销从 RTF 里排除
        warm = cls.asr.new_stream()
        warm.accept(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))
        warm.decode()
        warm.reset()
        print(f"\n[ASR] {cls.asr.describe()}  load={cls.load_wall:.2f}s")

    def test_01_model_ready(self) -> None:
        files = self.asr.model_files
        self.assertIsNotNone(files)
        assert files is not None
        for k in ("tokens", "encoder", "decoder", "joiner"):
            self.assertIn(k, files)
            self.assertTrue(Path(files[k]).is_file(), f"{k} 不存在: {files[k]}")
        self.assertTrue(self.asr.using_int8, f"未使用 int8 模型: {files}")
        self.assertLess(self.load_wall, 30.0, "加载时间过长")
        print(f"  模型文件: {', '.join(Path(v).name for v in files.values())}")
        print(f"  int8={self.asr.using_int8} loaded={self.asr.loaded} load={self.load_wall:.2f}s")

    def test_02_streaming_rtf_and_text(self) -> None:
        """按 100ms 块流式喂入，逐块解码，统计 RTF 与单块延迟。"""
        files = wav_files()
        self.assertTrue(files, f"没有找到 test_wavs: {ASR_DIR / 'test_wavs'}")
        print("\n  文件      时长    块数  解码耗时   RTF    p50/ms p95/ms max/ms  文本")
        for path in files:
            audio = load_wav_mono16k(path)
            stream = self.asr.new_stream()
            chunk_us: list[float] = []
            text = ""
            t0 = time.perf_counter()
            for i in range(0, audio.size, CHUNK):
                block = audio[i : i + CHUNK]
                stream.accept(block)
                a = time.perf_counter()
                text = stream.decode()
                chunk_us.append((time.perf_counter() - a) * 1000.0)
            wall = time.perf_counter() - t0
            dur = audio.size / SAMPLE_RATE
            rtf = stream.decode_time / dur if dur else 0.0
            print(
                f"  {path.name:<8} {dur:5.2f}s {len(chunk_us):5d} "
                f"{stream.decode_time:8.3f}s {rtf:6.3f} "
                f"{pct(chunk_us, .5):7.2f}{pct(chunk_us, .95):7.2f}{max(chunk_us):7.2f}  {text}"
            )
            self.assertLess(rtf, 0.3, f"{path.name} RTF={rtf:.3f} 超过 0.3（验收线）")
            self.assertLess(wall, dur, f"{path.name} 解码速度跟不上实时")
            self.assertAlmostEqual(stream.duration, dur, places=2)

            up = text.upper()
            for keys in EXPECT.get(path.name, []):
                self.assertTrue(
                    any(k.upper() in up for k in keys),
                    f"{path.name} 识别结果缺少关键词 {keys}: {text!r}",
                )

    def test_03_endpoint_detection(self) -> None:
        """尾部静音触发 is_endpoint；reset() 后可继续识别下一句。"""
        files = wav_files()
        self.assertTrue(files)
        path = files[1] if len(files) > 1 else files[0]
        audio = load_wav_mono16k(path)
        stream = self.asr.new_stream()

        endpoint_at = None
        silence_s = 0.0
        for i in range(0, audio.size, CHUNK):
            stream.accept(audio[i : i + CHUNK])
            stream.decode()
        silence = np.zeros(SAMPLE_RATE * 4, dtype=np.float32)  # 最多喂 4s 静音
        for i in range(0, silence.size, CHUNK):
            stream.accept(silence[i : i + CHUNK])
            stream.decode()
            silence_s = (i + CHUNK) / SAMPLE_RATE
            if stream.is_endpoint():
                endpoint_at = silence_s
                break
        text1 = stream.text()
        print(f"\n  端点: {endpoint_at} (尾部静音秒数)，识别={text1!r}")
        self.assertIsNotNone(endpoint_at, "尾部静音未触发端点检测")
        assert endpoint_at is not None
        self.assertLess(endpoint_at, 2.5, f"端点触发过慢: {endpoint_at:.2f}s")
        self.assertGreater(endpoint_at, 0.5, f"端点触发过早: {endpoint_at:.2f}s")

        # reset 后可复用（下一句）
        stream.reset()
        self.assertEqual(stream.text(), "")
        self.assertFalse(stream.is_endpoint())
        audio2 = load_wav_mono16k(files[2] if len(files) > 2 else files[0])
        for i in range(0, audio2.size, CHUNK):
            stream.accept(audio2[i : i + CHUNK])
            stream.decode()
        text2 = stream.finish()
        print(f"  reset 后第二句识别: {text2!r}")
        self.assertGreater(len(text2.strip()), 2, "reset 后无法继续识别")
        self.assertNotEqual(text2, text1, "reset 后文本没有更新")

    def test_04_accept_formats(self) -> None:
        """accept() 兼容 int16 / 立体声输入。"""
        files = wav_files()
        self.assertTrue(files)
        base = load_wav_mono16k(files[1])

        def _run(samples: np.ndarray) -> str:
            st = self.asr.new_stream()
            for i in range(0, samples.shape[0], CHUNK):
                st.accept(samples[i : i + CHUNK])
                st.decode()
            return st.finish()

        t_float = _run(base)
        t_int16 = _run((base * 32767.0).astype(np.int16))
        stereo = np.stack([base, base], axis=1)
        t_stereo = _run(stereo)
        print(f"\n  float32 mono: {t_float!r}\n  int16:        {t_int16!r}\n  立体声:       {t_stereo!r}")
        self.assertEqual(t_float, t_int16)
        self.assertEqual(t_float, t_stereo)
        self.assertGreater(len(t_float), 2)

    def test_05_missing_model_reports_unready(self) -> None:
        """模型目录不存在时 is_ready=False，new_stream() 抛 RuntimeError（不崩）。"""
        missing = StreamingASR(model_dir=Path(ASR_DIR).parent / "__no_such_asr_model__")
        self.assertFalse(missing.is_ready)
        self.assertFalse(missing.loaded)
        with self.assertRaises(RuntimeError):
            missing.new_stream()
        print(f"\n  缺失模型提示: {missing.describe()}")


def main() -> int:
    if not ASR_DIR.is_dir():
        print(f"[warn] ASR 模型目录不存在: {ASR_DIR}")
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.TestLoader().loadTestsFromTestCase(AsrTest)
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
