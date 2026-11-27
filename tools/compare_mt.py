"""对比 Opus-MT(int8) 与 NLLB-600M(int8) 的速度与译文质量。"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import ctranslate2
from sentencepiece import SentencePieceProcessor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.config import MODELS_DIR  # noqa: E402

EN = [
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
ZH = [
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


class Marian:
    def __init__(self, d: Path, threads: int = 6) -> None:
        self.sp_src = SentencePieceProcessor(model_file=str(d / "source.spm"))
        self.sp_tgt = SentencePieceProcessor(model_file=str(d / "target.spm"))
        t0 = time.perf_counter()
        self.tr = ctranslate2.Translator(
            str(d), device="cpu", compute_type="int8", inter_threads=1, intra_threads=threads
        )
        self.load_s = time.perf_counter() - t0

    def translate(self, text: str, beam: int = 1) -> str:
        tokens = self.sp_src.EncodeAsPieces(text)
        out = self.tr.translate_batch(
            [tokens], beam_size=beam, max_decoding_length=256, repetition_penalty=1.05
        )
        toks = out[0].hypotheses[0]
        if toks and toks[-1] == "</s>":
            toks = toks[:-1]
        return self.sp_tgt.DecodePieces(toks)


def bench(name: str, fn, texts: list[str]) -> list[str]:
    fn(texts[0])  # warmup
    res = []
    lat = []
    for t in texts:
        t0 = time.perf_counter()
        res.append(fn(t))
        lat.append((time.perf_counter() - t0) * 1000)
    import statistics

    print(f"{name}: p50={statistics.median(lat):.0f}ms mean={statistics.mean(lat):.0f}ms max={max(lat):.0f}ms")
    return res


def main() -> int:
    en_zh = Marian(MODELS_DIR / "opus-mt-en-zh-ct2-int8")
    zh_en = Marian(MODELS_DIR / "opus-mt-zh-en-ct2-int8")
    print(f"load: en-zh {en_zh.load_s:.1f}s, zh-en {zh_en.load_s:.1f}s")
    for beam in (1, 2):
        out1 = bench(f"opus en->zh beam={beam}", lambda t: en_zh.translate(t, beam), EN)
        out2 = bench(f"opus zh->en beam={beam}", lambda t: zh_en.translate(t, beam), ZH)
        print("  samples:", out1[:3], out2[:3])

    from app.engine.mt import Translator

    nllb = Translator(threads=6)
    nllb.load()
    nllb.warmup()
    n1 = bench("nllb en->zh", lambda t: nllb.translate(t, "en", "zh"), EN)
    n2 = bench("nllb zh->en", lambda t: nllb.translate(t, "zh", "en"), ZH)
    print("\n=== side by side en->zh ===")
    for s, a, b in zip(EN, out1, n1):
        print(f"EN: {s}\n  opus: {a}\n  nllb: {b}")
    print("\n=== side by side zh->en ===")
    for s, a, b in zip(ZH, out2, n2):
        print(f"ZH: {s}\n  opus: {a}\n  nllb: {b}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
