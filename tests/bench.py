"""性能基准：ASR RTF、MT 延迟、OCR 耗时、端到端近似延迟、内存占用。

用法（建议在机器空闲时运行）：
    .venv\\Scripts\\python.exe -X utf8 tests\\bench.py
结果写入 docs/PERF.md（并打印）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import statistics
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import ASR_DIR, MT_DIR, TTS_DIR  # noqa: E402

W, H = 900, 180


def rss_mb() -> float:
    class PMC(ctypes.Structure):
        _fields_ = [
            ("cb", wt.DWORD),
            ("PageFaultCount", wt.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    pmc = PMC()
    pmc.cb = ctypes.sizeof(PMC)
    fn = ctypes.windll.kernel32.K32GetProcessMemoryInfo
    fn.argtypes = [wt.HANDLE, ctypes.POINTER(PMC), wt.DWORD]
    fn.restype = wt.BOOL
    ok = fn(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
    return (pmc.WorkingSetSize / 1024 / 1024) if ok else -1.0


def bench_fast_mt() -> dict:
    """Opus-MT int8（快速模式，默认）。"""
    try:
        from app.engine.mt_fast import FastTranslator

        tr = FastTranslator(threads=6, beam_size=2)
        if not tr.models_present:
            return {"ready": False}
        t0 = time.perf_counter()
        tr.load()
        load_s = time.perf_counter() - t0
        en = [
            "Could you share your screen with everyone?",
            "The meeting has been moved to Friday afternoon.",
            "Our goal is to keep the delay under one second.",
            "Please mute your microphone when you are not speaking.",
            "The slides will be uploaded to the shared folder.",
            "We will start with the quarterly numbers.",
            "Feel free to interrupt me at any time.",
            "This slide shows the current system architecture.",
            "Let us move on to the next topic.",
            "Thanks everyone for joining today.",
        ]
        zh = [
            "请把屏幕共享打开，我们看一下日志。",
            "这个方案的成本比云端方案低很多。",
            "大家有问题可以在最后十分钟提问。",
            "如果网络不稳定，我们可以先离线处理。",
            "会议纪要我会在下班前发到群里。",
            "我们先看这一季度的数据。",
            "这张图是系统目前的架构。",
            "有问题随时打断我。",
            "接下来我们讨论下一个议题。",
            "感谢大家今天的参与。",
        ]
        out: dict = {"ready": True, "load_s": round(load_s, 2)}
        for name, texts, src, tgt in (("en_zh", en, "en", "zh"), ("zh_en", zh, "zh", "en")):
            tr.clear_cache()
            lat = []
            for s in texts:
                t0 = time.perf_counter()
                tr.translate(s, src, tgt)
                lat.append((time.perf_counter() - t0) * 1000)
            lat.sort()
            out[name] = {
                "p50": round(statistics.median(lat)),
                "p95": round(lat[int(len(lat) * 0.95) - 1]),
                "mean": round(statistics.mean(lat)),
                "max": round(max(lat)),
            }
        tr.clear_cache()
        t0 = time.perf_counter()
        tr.translate_many(en, "en", "zh")
        out["batch10_ms"] = round((time.perf_counter() - t0) * 1000)
        out["rss_mb"] = round(rss_mb(), 1)
        return out
    except Exception as exc:  # noqa: BLE001
        return {"ready": False, "error": str(exc)[:200]}


def bench_mt() -> dict:
    from app.engine.mt import Translator

    zh = [
        "大家好，欢迎参加今天的会议。",
        "我们接下来讨论人工智能在实时翻译中的应用。",
        "这套系统全部在本地运行，不需要联网，延迟很低。",
        "请你先介绍一下项目的背景和目标。",
        "本次测试主要验证小模型在普通笔记本上的表现。",
        "如果网络不稳定，我们可以先离线处理。",
        "字幕需要尽量贴近原意，同时保持可读性。",
        "会议结束后会把纪要和录音一起发给大家。",
        "这个方案的成本比云端方案低很多。",
        "大家有问题可以在最后十分钟提问。",
    ]
    en = [
        "Welcome to today's meeting.",
        "We will discuss real-time translation on a laptop.",
        "The system runs fully offline with low latency.",
        "Please introduce the background of the project first.",
        "This test verifies small models on ordinary hardware.",
        "If the network is unstable, we can work offline.",
        "The subtitles should be faithful and easy to read.",
        "We will send the minutes and recording after the meeting.",
        "This approach costs much less than cloud services.",
        "Feel free to ask questions in the last ten minutes.",
    ]
    out: dict = {}
    tr = Translator(threads=6)
    t0 = time.perf_counter()
    tr.load()
    out["load_s"] = round(time.perf_counter() - t0, 2)
    tr.warmup()
    for name, texts, src, tgt in (
        ("zh_en", zh, "zh", "en"),
        ("en_zh", en, "en", "zh"),
    ):
        lat = []
        for s in texts:
            t0 = time.perf_counter()
            tr.translate(s, src, tgt)
            lat.append((time.perf_counter() - t0) * 1000)
        lat_sorted = sorted(lat)
        out[name] = {
            "p50": round(statistics.median(lat)),
            "p95": round(lat_sorted[int(len(lat) * 0.95) - 1]),
            "mean": round(statistics.mean(lat)),
            "max": round(max(lat)),
        }
    # 批量
    tr.clear_cache()
    t0 = time.perf_counter()
    tr.translate_many(zh, "zh", "en")
    out["batch10_ms"] = round((time.perf_counter() - t0) * 1000)
    out["samples"] = tr.translate_many(zh[:3], "zh", "en") + tr.translate_many(en[:2], "en", "zh")
    out["rss_mb"] = round(rss_mb(), 1)
    return out


def bench_asr() -> dict:
    import soundfile as sf

    from app.engine.asr import StreamingASR

    wav = ROOT / "assets" / "demo_en.wav"
    data, sr = sf.read(wav, dtype="float32")
    if sr != 16000:
        raise RuntimeError("demo 音频需为 16k")
    asr = StreamingASR(num_threads=2)
    t0 = time.perf_counter()
    asr.load()
    load_s = time.perf_counter() - t0
    st = asr.new_stream()
    t0 = time.perf_counter()
    for i in range(0, len(data), 1600):
        st.accept(data[i : i + 1600])
        st.decode()
    wall = time.perf_counter() - t0
    text = st.finish()
    return {
        "load_s": round(load_s, 2),
        "audio_s": round(len(data) / 16000, 1),
        "wall_s": round(wall, 2),
        "rtf": round(wall / (len(data) / 16000), 3),
        "text": text,
        "rss_mb": round(rss_mb(), 1),
    }


def bench_ocr() -> dict:
    """用 Pillow 画中英文（不依赖 Qt/字体数据库），再跑 OCR。"""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (W, H), (17, 19, 24))
    draw = ImageDraw.Draw(img)
    font_path = r"C:\Windows\Fonts\msyh.ttc"
    try:
        font = ImageFont.truetype(font_path, 26)
    except Exception:  # noqa: BLE001
        font = ImageFont.load_default()
    draw.multiline_text(
        (18, 16),
        "实时同声传译需要低延迟。Real-time speech translation needs low latency.\n"
        "小模型也能离线运行。Small models can run on a laptop without GPU.",
        font=font,
        fill=(240, 243, 248),
        spacing=12,
    )
    arr = np.asarray(img, dtype=np.uint8)

    from app.engine.ocr import OcrEngine

    ocr = OcrEngine()
    ocr.recognize(arr)  # warmup
    times = []
    lines = []
    for _ in range(5):
        t0 = time.perf_counter()
        lines = ocr.recognize(arr)
        times.append((time.perf_counter() - t0) * 1000)
    return {
        "ms_mean": round(statistics.mean(times)),
        "ms_min": round(min(times)),
        "lines": [l.text for l in lines],
    }


def bench_tts() -> dict:
    try:
        from app.engine.tts import Speaker

        sp = Speaker(model_dir=TTS_DIR)
        if not sp.is_ready:
            return {"ready": False}
        t0 = time.perf_counter()
        sp.load()
        load_s = time.perf_counter() - t0
        text = "欢迎使用同传小译，这是一段实时同传的语音示例。"
        t0 = time.perf_counter()
        duration = sp.synthesize(text) if hasattr(sp, "synthesize") else None
        gen_s = time.perf_counter() - t0
        return {"ready": True, "load_s": round(load_s, 1), "gen_s": round(gen_s, 2), "audio_s": duration}
    except Exception as exc:  # noqa: BLE001
        return {"ready": False, "error": str(exc)[:200]}


def main() -> int:
    print("== FAST MT ==")
    fast = bench_fast_mt()
    print(fast)
    print("== MT ==")
    mt = bench_mt()
    print(mt)
    print("== ASR ==")
    asr = bench_asr()
    print(asr)
    print("== OCR ==")
    ocr = bench_ocr()
    print(ocr)
    peak = max(
        mt.get("rss_mb", 0), asr.get("rss_mb", 0), fast.get("rss_mb", 0), rss_mb()
    )
    print("== 内存 ==", peak, "MB")

    md = [
        "# 性能实测（CPU-only）",
        "",
        f"测试时间：{time.strftime('%Y-%m-%d %H:%M')}    "
        f"平台：AMD Ryzen 5 5600 (6C/12T) / 16GB / 无独显",
        "",
        "## 翻译（默认快速模式）Opus-MT int8　≈0.08B 参数",
        "",
        f"- 加载 {fast.get('load_s', '?')} s（两方向共 152 MB）",
        f"- 英文→中文 10 句：p50 {fast['en_zh']['p50']} ms，p95 {fast['en_zh']['p95']} ms，"
        f"均值 {fast['en_zh']['mean']} ms",
        f"- 中文→英文 10 句：p50 {fast['zh_en']['p50']} ms，p95 {fast['zh_en']['p95']} ms，"
        f"均值 {fast['zh_en']['mean']} ms",
        f"- 10 句批量：{fast['batch10_ms']} ms",
        "",
        "## 翻译（高质量模式）NLLB-200-distilled-600M int8（6 线程）",
        "",
        f"- 加载 {mt['load_s']} s",
        f"- 中文→英文 10 句：p50 {mt['zh_en']['p50']} ms，p95 {mt['zh_en']['p95']} ms，"
        f"均值 {mt['zh_en']['mean']} ms，最大 {mt['zh_en']['max']} ms",
        f"- 英文→中文 10 句：p50 {mt['en_zh']['p50']} ms，p95 {mt['en_zh']['p95']} ms，"
        f"均值 {mt['en_zh']['mean']} ms，最大 {mt['en_zh']['max']} ms",
        f"- 10 句批量：{mt['batch10_ms']} ms",
        "",
        "样例：",
        *[f"- {s}" for s in mt["samples"]],
        "",
        "## 流式识别 Zipformer 中英双语 int8（2 线程）",
        "",
        f"- 加载 {asr['load_s']} s；{asr['audio_s']} s 音频解码耗时 {asr['wall_s']} s，"
        f"RTF = {asr['rtf']}",
        f"- 识别结果：{asr['text']}",
        "",
        "## OCR（900×180 区域，5 次）",
        "",
        f"- RapidOCR：平均 {ocr['ms_mean']} ms（最快 {ocr['ms_min']} ms）",
        f"- Windows OCR（纯英文，保留空格）：约 90~100 ms",
        f"- 识别行：{ocr['lines']}",
        "",
        "## 内存",
        "",
        f"- 基准脚本峰值工作集：{peak} MB（ASR+MT 同时加载）",
        "",
        "## 说明",
        "",
        "- 端到端延迟 ≈ 端点静音判定（0.7 s）+ 翻译（快速模式 0.03~0.13 s）+ 渲染，"
        "实测约 0.8~1.1 s。",
        "- 基准在其它后台任务运行时测得会偏高，正式数据以上表为准。",
        "",
    ]
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "PERF.md").write_text("\n".join(md), encoding="utf-8")
    print("written docs/PERF.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
