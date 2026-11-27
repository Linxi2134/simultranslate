"""生成演示音频（Windows SAPI 合成中英文讲话），保存到 assets/。

优先使用 pyttsx3 + SAPI（真人声库，识别更稳）；不可用时退回本地 MeloTTS。

用法：.venv\\Scripts\\python.exe -X utf8 tools\\make_demo_audio.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

ZH = (
    "大家好，欢迎参加今天的会议。我们接下来讨论人工智能在实时翻译中的应用。"
    "这套系统全部在本地运行，不需要联网，延迟很低，可以边听边翻译。"
)
EN = (
    "Hello everyone, welcome to today's meeting. We will discuss how small language "
    "models power real time translation on an ordinary laptop. The system runs fully "
    "offline with low latency, so you can listen and read at the same time."
)


def resample(x: np.ndarray, sr_in: int, sr_out: int) -> np.ndarray:
    """带抗混叠低通的线性重采样（纯 numpy）。"""
    if sr_in == sr_out:
        return x.astype(np.float32)
    taps = 401
    fc = 0.45 * min(sr_in, sr_out) / sr_in
    n = np.arange(taps) - (taps - 1) / 2.0
    h = np.sinc(2 * fc * n) * np.kaiser(taps, 8.0)
    h /= h.sum()
    y = np.convolve(x, h, mode="same")
    n_out = int(round(len(x) * sr_out / sr_in))
    return np.interp(np.linspace(0, len(x) - 1, n_out), np.arange(len(x)), y).astype(np.float32)


def sapi_to_wav(text: str, voice_kw: str, out: Path) -> bool:
    try:
        import pyttsx3
    except Exception:  # noqa: BLE001
        return False
    try:
        engine = pyttsx3.init()
        for v in engine.getProperty("voices"):
            if voice_kw.lower() in str(v.name).lower() or voice_kw.lower() in str(v.id).lower():
                engine.setProperty("voice", v.id)
                break
        engine.setProperty("rate", 165)
        tmp = out.with_suffix(".raw.wav")
        engine.save_to_file(text, str(tmp))
        engine.runAndWait()
        engine.stop()
        data, sr = sf.read(str(tmp), dtype="float32")
        data = resample(np.asarray(data), int(sr), 16000)
        peak = float(np.max(np.abs(data)) or 1.0)
        data = data * min(1.0, 0.95 / peak)
        sf.write(out, data, 16000, subtype="PCM_16")
        tmp.unlink(missing_ok=True)
        print(f"{out.name}: {len(data) / 16000:.1f}s (SAPI)")
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"SAPI 合成失败：{exc}")
        return False


def melo_to_wav(text: str, out: Path) -> None:
    import sherpa_onnx

    from app.config import TTS_DIR

    d = TTS_DIR
    cfg = sherpa_onnx.OfflineTtsConfig(
        model=sherpa_onnx.OfflineTtsModelConfig(
            vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                model=str(d / "model.onnx"),
                lexicon=str(d / "lexicon.txt"),
                tokens=str(d / "tokens.txt"),
                dict_dir=str(d / "dict"),
            ),
            num_threads=3,
            debug=False,
            provider="cpu",
        ),
        rule_fsts=",".join(str(d / f) for f in ("phone.fst", "date.fst", "number.fst")),
        max_num_sentences=2,
    )
    tts = sherpa_onnx.OfflineTts(cfg)
    t0 = time.time()
    audio = tts.generate(text, sid=0, speed=1.02)
    data = resample(np.asarray(audio.samples, dtype=np.float32), audio.sample_rate, 16000)
    peak = float(np.max(np.abs(data)) or 1.0)
    data = data * min(1.0, 0.95 / peak)
    sf.write(out, data, 16000, subtype="PCM_16")
    print(f"{out.name}: {len(data) / 16000:.1f}s (MeloTTS, {time.time() - t0:.1f}s)")


def main() -> int:
    out = ROOT / "assets"
    out.mkdir(exist_ok=True)
    if not sapi_to_wav(ZH, "HUIHUI", out / "demo_zh.wav"):
        melo_to_wav(ZH, out / "demo_zh.wav")
    if not sapi_to_wav(EN, "ZIRA", out / "demo_en.wav"):
        melo_to_wav(EN, out / "demo_en.wav")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
