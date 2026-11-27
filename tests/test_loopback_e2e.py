"""端到端验证：SAPI 合成语音 → 默认扬声器播放 → WASAPI loopback 采集 → 流式 ASR。

验证「系统声音 → 识别」全链路在真机上可行（无需麦克风）。流程：

1. 用 Windows SAPI（System.Speech）合成中文 / 英文 wav（16k/16bit/mono）；
2. 用 soundcard 把 wav 播放到默认扬声器（后台线程）；
3. 同时用 LoopbackSource 采集系统声音（16k float32 mono）；
4. 按 50ms 块喂给 StreamingASR，打印逐步识别结果、端点时间、端到端延迟；
5. 断言识别文本包含关键内容。

用法（项目根目录，必须用项目 venv）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 tests\\test_loopback_e2e.py
    .venv\\Scripts\\python.exe -X utf8 tests\\test_loopback_e2e.py --offline   # 只测 SAPI 合成 + 离线识别
"""
from __future__ import annotations

import base64
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine import audio as audio_mod  # noqa: E402
from app.engine.asr import StreamingASR  # noqa: E402

SAMPLE_RATE = 16000

# 断言用的关键词（真机实测：Huihui 语音 + 本 ASR 模型）
CN_TEXT = "你好，欢迎使用同传小译。"
CN_VOICE = "Microsoft Huihui Desktop"
CN_KEYWORDS = ("你好", "欢迎", "同传", "小译", "使用")
EN_TEXT = "Hello world, welcome to this translation demo."
EN_VOICE = "Microsoft Zira Desktop"
EN_KEYWORDS = ("HELLO", "WORLD", "WELCOME", "TRANSLATION", "DEMO")

PS_HEAD = """
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
"""


def ps_run(script: str, timeout: float = 120.0) -> subprocess.CompletedProcess:
    """用 -EncodedCommand 执行 PowerShell（避免中文/引号转义问题）。"""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        timeout=timeout,
    )


def sapi_voices() -> list[str]:
    ps = PS_HEAD + """
$s.GetInstalledVoices() | ForEach-Object { Write-Output $_.VoiceInfo.Name }
$s.Dispose()
"""
    try:
        out = ps_run(ps, timeout=30)
    except Exception:  # noqa: BLE001
        return []
    text = out.stdout.decode("utf-8", "replace")
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def sapi_synthesize(text: str, out_path: Path, voice: str = "", rate: int = 0) -> Path:
    """SAPI 合成 16k/16bit/mono wav。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    safe_voice = (voice or "").replace("'", "''")
    safe_out = str(out_path).replace("'", "''")
    safe_text = text.replace("'", "''")
    select = f"try {{ $s.SelectVoice('{safe_voice}') }} catch {{ Write-Output \"[warn] 缺少语音: {safe_voice}\" }}"
    ps = PS_HEAD + f"""
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
{select}
$s.Rate = {int(rate)}
$s.SetOutputToWaveFile('{safe_out}', $fmt)
$s.Speak('{safe_text}')
$s.Dispose()
Write-Output '[ok]'
"""
    res = ps_run(ps)
    if res.returncode != 0 or not out_path.is_file():
        err = res.stderr.decode("utf-8", "replace") or res.stdout.decode("utf-8", "replace")
        raise RuntimeError(f"SAPI 合成失败: {err[:400]}")
    return out_path


def load_wav(path: Path) -> tuple[np.ndarray, int]:
    import soundfile as sf

    data, sr = sf.read(str(path), dtype="float32", always_2d=False)
    mono = audio_mod.to_mono(data)
    return mono, int(sr)


def tone(seconds: float, freq: float = 440.0, amp: float = 0.35, sr: int = 48000) -> np.ndarray:
    t = np.arange(int(seconds * sr), dtype=np.float32) / float(sr)
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def find_active_route(prefer_default: bool = True) -> dict:
    """找出"扬声器 → 对应 loopback"这条真正有声的链路。

    默认设备可能未连接（耳机拔掉但仍是默认），逐个 loopback 设备播放 0.4s
    440Hz 测试音并采集 0.7s，返回第一个采到明显信号的设备。
    """
    import soundcard as sc

    devs = [d for d in audio_mod.list_devices(include_loopback=True) if d.is_loopback]
    if prefer_default:
        devs.sort(key=lambda d: (not d.is_default,))
    results = []
    for dev in devs:
        entry = {"device": dev, "peak": 0.0, "error": ""}
        try:
            spk = sc.get_speaker(dev.id)
        except Exception as exc:  # noqa: BLE001
            entry["error"] = f"get_speaker: {exc}"
            results.append(entry)
            continue
        src = audio_mod.LoopbackSource(device=dev, block_ms=50, allow_fallback=False)
        try:
            src.start()
            time.sleep(0.15)
            with spk.player(samplerate=48000) as player:
                player.play(tone(0.4))
            got = audio_mod.collect(src, 0.7)
            entry["peak"] = float(np.abs(got).max()) if got.size else 0.0
        except Exception as exc:  # noqa: BLE001
            entry["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            src.stop()
        results.append(entry)
        if entry["peak"] > 5e-3:
            return {"route": entry, "all": results}
    best = max(results, key=lambda e: e["peak"], default={"device": None, "peak": 0.0, "error": "无 loopback 设备"})
    return {"route": best, "all": results}


def last_loud_time(x: np.ndarray, sr: int = SAMPLE_RATE, thresh: float = 0.01, win: int = 320) -> float:
    """最后一段"明显有声"样本所在时刻（秒）。win=320 → 20ms 分辨率。

    阈值取 peak 的 15%（至少 0.01），避免系统背景音（音乐/提示音）把尾部静音
    算成"有声"，那样语尾静音时长就失去意义。
    """
    n = x.size // win
    if n == 0:
        return 0.0
    amps = np.abs(x[: n * win].reshape(n, win)).max(axis=1)
    peak = float(amps.max()) if amps.size else 0.0
    lim = max(float(thresh), peak * 0.15)
    loud = np.nonzero(amps > lim)[0]
    if loud.size == 0:
        return 0.0
    return float((loud[-1] + 1) * win) / sr


class LoopbackE2ETest(unittest.TestCase):
    """SAPI → 播放 → loopback → ASR 全链路。"""

    route: dict = {}
    voices: list[str] = []

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="simultrans_e2e_"))
        cls.voices = sapi_voices()
        cls.asr = StreamingASR()
        if not cls.asr.is_ready:
            raise unittest.SkipTest(f"ASR 模型未就绪: {cls.asr.describe()}")
        cls.asr.load()
        found = find_active_route()
        cls.route = found
        print("\n=== 音频链路探测 ===")
        for e in found["all"]:
            flag = "✓" if e["peak"] > 5e-3 else "✗"
            print(
                f"  {flag} loopback peak={e['peak']:.4f} | "
                f"{e['device'].name if e['device'] else '?'} "
                f"{'(默认)' if e['device'] and e['device'].is_default else ''} {e['error']}"
            )
        route = found["route"]
        print(
            f"  → 使用: {route['device'].name if route['device'] else '无'} "
            f"peak={route['peak']:.4f}"
        )
        if route["device"] is None or route["peak"] <= 5e-3:
            raise unittest.SkipTest("没有可用的 loopback 音频回环链路（无声音输出或被静音）")

    # ------------------------------------------------------------------ 工具
    def _run_roundtrip(self, wav_path: Path, label: str) -> dict:
        """播放 wav 同时 loopback 采集并流式识别，返回统计。"""
        import soundcard as sc

        data, sr = load_wav(wav_path)
        dev = self.route["route"]["device"]
        speaker = sc.get_speaker(dev.id)

        stream = self.asr.new_stream()
        src = audio_mod.LoopbackSource(device=dev, block_ms=50, allow_fallback=False)
        captured: list[np.ndarray] = []
        play_done = threading.Event()
        play_error: list[str] = []

        def _play() -> None:
            try:
                with speaker.player(samplerate=sr) as player:
                    player.play(data)
            except Exception as exc:  # noqa: BLE001
                play_error.append(f"{type(exc).__name__}: {exc}")
            finally:
                play_done.set()

        src.start()
        time.sleep(0.2)  # 让 loopback 先跑起来
        th = threading.Thread(target=_play, name="e2e-play", daemon=True)
        t_start = time.perf_counter()
        th.start()

        text = ""
        endpoint_at: float | None = None
        tail_start: float | None = None
        t_play_end: float | None = None
        first_text_at: float | None = None
        deadline = t_start + data.size / max(sr, 1) + 6.0
        while time.perf_counter() < deadline:
            block = src.read(timeout=0.05)
            if block is not None:
                captured.append(block)
                stream.accept(block)
                text = stream.decode()
                if first_text_at is None and text.strip():
                    first_text_at = time.perf_counter()
            if t_play_end is None and play_done.is_set():
                t_play_end = time.perf_counter()
            if t_play_end is not None:
                if tail_start is None:
                    tail_start = time.perf_counter()
                elif time.perf_counter() - tail_start > 2.5:
                    break
            if stream.is_endpoint():
                endpoint_at = time.perf_counter()
                text = stream.decode()
                break
        src.stop()
        th.join(timeout=2.0)
        total = time.perf_counter() - t_start
        wave = np.concatenate(captured) if captured else np.zeros(0, dtype=np.float32)
        speech_end_s = last_loud_time(wave)
        tail_latency = max(0.0, wave.size / SAMPLE_RATE - speech_end_s) if endpoint_at else None

        stats = {
            "label": label,
            "play_s": round(data.size / max(sr, 1), 2),
            "capture_s": round(wave.size / SAMPLE_RATE, 2),
            "speech_end_s": round(speech_end_s, 2),
            "peak": round(float(np.abs(wave).max()) if wave.size else 0.0, 4),
            "rms": round(float(np.sqrt(np.mean(wave**2))) if wave.size else 0.0, 4),
            "text": text,
            "endpoint": endpoint_at is not None,
            "endpoint_after_play": round(endpoint_at - t_play_end, 2) if endpoint_at and t_play_end else None,
            "first_text_s": round(first_text_at - t_start, 2) if first_text_at else None,
            "tail_latency_s": round(tail_latency, 2) if tail_latency is not None else None,
            "total_wall": round(total, 2),
            "asr_rtf": round(stream.rtf, 3),
            "play_error": play_error,
        }
        print(f"\n--- {label} ---")
        print(f"  播放 {stats['play_s']}s | 采集 {stats['capture_s']}s | peak={stats['peak']} rms={stats['rms']}")
        print(f"  识别: {text!r}")
        print(
            f"  首字 {stats['first_text_s']}s | 语尾静音 {stats['tail_latency_s']}s 后判端点"
            f"（语音止于采集 {stats['speech_end_s']}s / 共 {stats['capture_s']}s）| "
            f"端点={stats['endpoint']}（播放结束后 {stats['endpoint_after_play']}s）| "
            f"wall={stats['total_wall']}s | ASR RTF={stats['asr_rtf']}"
        )
        if stats["play_error"]:
            print(f"  播放错误: {stats['play_error']}")
        return stats

    # ------------------------------------------------------------------ 用例
    def test_1_sapi_cn_roundtrip(self) -> None:
        wav = sapi_synthesize(CN_TEXT, self.tmp / "sapi_cn.wav", CN_VOICE)
        stats = self._run_roundtrip(wav, "中文：SAPI 合成 → 扬声器 → loopback → ASR")
        self.assertGreater(stats["peak"], 5e-3, "loopback 没采到声音")
        hits = [k for k in CN_KEYWORDS if k in stats["text"]]
        self.assertGreaterEqual(
            len(hits), 2, f"中文识别命中关键词过少: {hits} / 文本={stats['text']!r}"
        )
        self.assertTrue(stats["endpoint"], "没有触发端点检测")
        self.assertIsNotNone(stats["endpoint_after_play"], "没有测到端点延迟")
        assert stats["endpoint_after_play"] is not None
        self.assertLess(stats["endpoint_after_play"], 3.0, f"播放结束后端点延迟过高: {stats['endpoint_after_play']}s")
        self.assertLess(stats["asr_rtf"], 0.3, f"ASR RTF 超过验收线: {stats['asr_rtf']}")

    def test_2_sapi_en_roundtrip(self) -> None:
        wav = sapi_synthesize(EN_TEXT, self.tmp / "sapi_en.wav", EN_VOICE)
        stats = self._run_roundtrip(wav, "英文：SAPI 合成 → 扬声器 → loopback → ASR")
        self.assertGreater(stats["peak"], 5e-3, "loopback 没采到声音")
        up = stats["text"].upper()
        hits = [k for k in EN_KEYWORDS if k in up]
        self.assertGreaterEqual(
            len(hits), 2, f"英文识别命中关键词过少: {hits} / 文本={stats['text']!r}"
        )

    def test_3_offline_recognize_synthesized(self) -> None:
        """不走声卡：SAPI 合成的 wav 直接喂 ASR（验证合成文本本身可识别，隔离声卡问题）。"""
        wav = sapi_synthesize(CN_TEXT, self.tmp / "sapi_cn_offline.wav", CN_VOICE)
        data, sr = load_wav(wav)
        if sr != SAMPLE_RATE:
            data = audio_mod.resample_linear(data, sr, SAMPLE_RATE)
        stream = self.asr.new_stream()
        for i in range(0, data.size, 1600):
            stream.accept(data[i : i + 1600])
            stream.decode()
        stream.accept(np.zeros(SAMPLE_RATE, dtype=np.float32))
        text = stream.finish()
        print(f"\n--- 离线识别 SAPI 中文 wav ---\n  音频 {data.size / SAMPLE_RATE:.2f}s\n  识别: {text!r}")
        hits = [k for k in CN_KEYWORDS if k in text]
        self.assertGreaterEqual(len(hits), 2, f"离线识别命中关键词过少: {hits} / {text!r}")

    def test_4_pipeline_wav_to_segments(self) -> None:
        """整条链路（除 MT）：WavFileSource → StreamingASR → LiveSegmenter。

        这段就是 LiveController 内部应有的调用顺序（可直接照抄）：
        read() → accept() → decode() → seg.update(text, now, stream.is_endpoint())
        → 端点时 stream.reset()；停止时 seg.flush()。

        输入 = 1.wav 前 3s + 2s 静音 + 2.wav 前 3s + 2s 静音（两句话 → 两次端点）。
        """
        import soundfile as sf

        from app.config import ASR_DIR
        from app.engine.audio import WavFileSource
        from app.engine.segmenter import LiveSegmenter

        head = np.zeros(SAMPLE_RATE * 2, dtype=np.float32)
        parts: list[np.ndarray] = []
        for name in ("1.wav", "2.wav"):
            data, sr = load_wav(ASR_DIR / "test_wavs" / name)
            if sr != SAMPLE_RATE:
                data = audio_mod.resample_linear(data, sr, SAMPLE_RATE)
            parts.append(data[: SAMPLE_RATE * 3])
            parts.append(head)
        mix = np.concatenate(parts)
        wav = self.tmp / "pipeline_2utt.wav"
        sf.write(str(wav), mix, SAMPLE_RATE, subtype="PCM_16")

        stream = self.asr.new_stream()
        seg = LiveSegmenter(min_commit_chars=4, max_chars=40, stability_ms=700)
        src = WavFileSource(str(wav), realtime=True, block_ms=100)
        segments: list[str] = []
        utterances: list[str] = []
        pending = ""
        endpoints = 0
        t0 = time.perf_counter()
        with src:
            while True:
                block = src.read(0.1)
                now = time.perf_counter()
                if block is None:
                    if src.finished:
                        break
                    continue
                stream.accept(block)
                pending = stream.decode()
                segments.extend(seg.update(pending, now, stream.is_endpoint()))
                if stream.is_endpoint():
                    endpoints += 1
                    utterances.append(pending)
                    pending = ""
                    stream.reset()
                    # seg 在 endpoint=True 时已自复位，这里再 reset() 只是防御性写法
                    seg.reset()
        tail = seg.flush(time.perf_counter())
        if tail:
            segments.append(tail)
        if pending.strip():
            utterances.append(pending)
        wall = time.perf_counter() - t0
        glue = "".join(segments)
        print(
            f"\n--- 整链（除 MT）: {wav.name} ---\n"
            f"  音频 {src.duration:.2f}s, wall {wall:.2f}s, 端点 {endpoints} 次, "
            f"ASR RTF {stream.rtf:.3f}\n"
            f"  提交片段 {len(segments)} 条: {segments}\n"
            f"  每句识别: {utterances}"
        )
        clean = lambda s: "".join(s.split())  # noqa: E731
        self.assertGreaterEqual(endpoints, 2, "两句话应触发两次端点")
        self.assertGreaterEqual(len(segments), 2, "整链应产出多个可翻译片段")
        self.assertEqual(clean(glue), clean("".join(utterances)), "片段拼接与逐句识别不一致（丢字/重复）")
        self.assertLess(stream.rtf, 0.3, f"整链 ASR RTF 超过验收线: {stream.rtf:.3f}")
        self.assertLess(wall, src.duration + 3.0, "整链速度跟不上实时")


def _print_devices() -> None:
    print("=== 音频设备 ===")
    for d in audio_mod.list_devices():
        print(f"  {'LOOP' if d.is_loopback else 'MIC '} {'默认' if d.is_default else '    '} {d.name} ch={d.channels}")
        print(f"       id={d.id}")
    print(f"  default_loopback = {audio_mod.default_loopback()}")
    print("=== SAPI 语音 ===")
    for v in sapi_voices():
        print(f"  {v}")


def main() -> int:
    _print_devices()
    argv = [a for a in sys.argv[1:] if not a.startswith("-")]
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromTestCase(LoopbackE2ETest)
    if "--offline" in sys.argv:
        suite = loader.loadTestsFromName("tests.test_loopback_e2e.LoopbackE2ETest.test_3_offline_recognize_synthesized")
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
