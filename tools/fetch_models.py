"""模型下载 / 校验工具。

用法（在项目根目录，使用项目 venv）：
    .venv\\Scripts\\python.exe tools\\fetch_models.py --all
    .venv\\Scripts\\python.exe tools\\fetch_models.py --asr
    .venv\\Scripts\\python.exe tools\\fetch_models.py --check

模型目录默认 %LOCALAPPDATA%\\SimulTranslate\\models（纯 ASCII 路径，避免部分
C++ 推理库对中文路径的编码问题）。可用 --dir 或环境变量 SIMULTRANS_MODELS 覆盖。
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ASR_ARCHIVE = "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20"
ASR_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    + ASR_ARCHIVE
    + ".tar.bz2"
)
ASR_SIZE = 511_274_346

TTS_ARCHIVE = "vits-melo-tts-zh_en"
TTS_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
    + TTS_ARCHIVE
    + ".tar.bz2"
)
TTS_SIZE = 167_006_755

MT_REPO = "JustFrederik/nllb-200-distilled-600M-ct2-int8"
MT_FILES = [
    ("model.bin", 622_595_991),
    ("config.json", None),
    ("tokenizer.json", 17_331_176),
    ("special_tokens_map.json", None),
    ("sentencepiece.bpe.model", None),
    ("shared_vocabulary.txt", None),
    ("tokenizer_config.json", None),
]
MT_DIR = "nllb-200-distilled-600M-ct2-int8"

FAST_MT = {
    "opus-mt-en-zh-ct2-int8": "Zoowr/opus-mt-en-zh-ct2-int8",
    "opus-mt-zh-en-ct2-int8": "jiangzhuo9357/opus-mt-zh-en-ct2",
}
FAST_MT_FILES = ["model.bin", "config.json", "shared_vocabulary.json", "source.spm", "target.spm"]
FAST_MT_SIZE = {"model.bin": 79_567_635}

HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")
HF_MIRRORS = [HF_ENDPOINT, "https://hf-mirror.com"]


def default_models_dir() -> Path:
    env = os.environ.get("SIMULTRANS_MODELS")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "SimulTranslate" / "models"


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"


def _download_once(url: str, dst: Path, expect: int | None, resume: bool) -> None:
    part = dst.with_suffix(dst.suffix + ".part")
    have = part.stat().st_size if (resume and part.exists()) else 0
    if expect is not None and have >= expect:
        part.replace(dst)
        return
    headers = {"User-Agent": "Mozilla/5.0 SimulTranslate/1.0"}
    if have:
        headers["Range"] = f"bytes={have}-"
    req = urllib.request.Request(url, headers=headers)
    mode = "ab" if have else "wb"
    t0 = time.time()
    last = t0
    done = have
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = expect
        if resp.status == 200 and have:
            # 服务端不支持断点续传
            have, done, mode = 0, 0, "wb"
        cl = resp.headers.get("Content-Length")
        if cl and total is None:
            total = int(cl) + have
        with open(part, mode) as f:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                now = time.time()
                if now - last >= 0.5:
                    last = now
                    spd = (done - have) / max(now - t0, 1e-6)
                    pct = f"{done * 100 / total:5.1f}%" if total else "  ???"
                    print(
                        f"\r  {dst.name}: {pct} {human(done)}"
                        f"{'/' + human(total) if total else ''} {human(spd)}/s   ",
                        end="",
                        flush=True,
                    )
    print()
    if expect is not None:
        got = part.stat().st_size
        if got != expect:
            raise RuntimeError(f"{dst.name} 大小不符: {got} != {expect}")
    part.replace(dst)


def download(urls: list[str], dst: Path, expect: int | None = None, retries: int = 3) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and (expect is None or dst.stat().st_size == expect):
        print(f"  [skip] {dst.name} ({human(dst.stat().st_size)})")
        return
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        for url in urls:
            try:
                print(f"  下载 {url} -> {dst}")
                _download_once(url, dst, expect, resume=True)
                return
            except Exception as e:  # noqa: BLE001
                last_err = e
                print(f"  [失败] {url}: {e}")
        if attempt < retries:
            time.sleep(2 * attempt)
    raise RuntimeError(f"下载失败: {dst}: {last_err}")


def extract(archive: Path, models_dir: Path) -> None:
    target = models_dir / archive.name.replace(".tar.bz2", "")
    if target.exists() and any(target.iterdir()):
        print(f"  [skip] 已解压 {target.name}")
        return
    print(f"  解压 {archive.name} ...")
    with tarfile.open(archive, "r:bz2") as tf:
        tf.extractall(models_dir)
    print(f"  完成 -> {target}")


def fetch_asr(models_dir: Path) -> None:
    print("[ASR] sherpa-onnx 流式 Zipformer 中英双语")
    archive = models_dir / f"{ASR_ARCHIVE}.tar.bz2"
    download([ASR_URL], archive, ASR_SIZE)
    extract(archive, models_dir)
    d = models_dir / ASR_ARCHIVE
    if not (d / "tokens.txt").exists():
        raise RuntimeError("ASR 模型缺少 tokens.txt")
    if not any(d.glob("*int8*.onnx")):
        print("  [warn] 未找到 int8 模型，将使用 fp32")


def fetch_mt(models_dir: Path) -> None:
    print("[MT] NLLB-200-distilled-600M (CTranslate2 int8)")
    d = models_dir / MT_DIR
    for name, size in MT_FILES:
        urls = [f"{base}/{MT_REPO}/resolve/main/{name}" for base in HF_MIRRORS]
        download(urls, d / name, size)
    if not (d / "model.bin").exists() or not (d / "tokenizer.json").exists():
        raise RuntimeError("NLLB 模型不完整")


def fetch_tts(models_dir: Path) -> None:
    print("[TTS] vits-melo-tts-zh_en（可选，中英混读）")
    archive = models_dir / f"{TTS_ARCHIVE}.tar.bz2"
    download([TTS_URL], archive, TTS_SIZE)
    extract(archive, models_dir)
    d = models_dir / TTS_ARCHIVE
    if not (d / "model.onnx").exists():
        raise RuntimeError("TTS 模型缺少 model.onnx")


def fetch_fast_mt(models_dir: Path) -> None:
    print("[FAST-MT] Opus-MT 中英双向（CTranslate2 int8，约 76MB/方向）")
    for name, repo in FAST_MT.items():
        d = models_dir / name
        for f in FAST_MT_FILES:
            urls = [f"{base}/{repo}/resolve/main/{f}" for base in HF_MIRRORS]
            download(urls, d / f, FAST_MT_SIZE.get(f))
    for name in FAST_MT:
        if not (models_dir / name / "model.bin").exists():
            raise RuntimeError(f"快速翻译模型不完整: {name}")


def status(models_dir: Path) -> dict[str, bool]:
    asr = models_dir / ASR_ARCHIVE
    mt = models_dir / MT_DIR
    tts = models_dir / TTS_ARCHIVE
    return {
        "ASR (Zipformer 中英双语)": (asr / "tokens.txt").exists()
        and any(asr.glob("*.onnx")),
        "MT (NLLB-600M int8)": (mt / "model.bin").exists()
        and (mt / "tokenizer.json").exists(),
        "快速 MT (Opus-MT int8)": all(
            (models_dir / n / "model.bin").exists()
            and (models_dir / n / "source.spm").exists()
            for n in FAST_MT
        ),
        "TTS (MeloTTS 中英)": (tts / "model.onnx").exists(),
        "OCR (PP-OCRv4, 随 pip 包)": _ocr_ok(),
    }


def _ocr_ok() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description="同传小译 模型下载/校验")
    ap.add_argument("--dir", default=str(default_models_dir()), help="模型目录")
    ap.add_argument("--all", action="store_true", help="下载全部模型")
    ap.add_argument("--asr", action="store_true")
    ap.add_argument("--mt", action="store_true")
    ap.add_argument("--fast", action="store_true", help="只下载 Opus-MT 快速翻译模型")
    ap.add_argument("--tts", action="store_true")
    ap.add_argument("--check", action="store_true", help="只检查状态")
    args = ap.parse_args()

    models_dir = Path(args.dir)
    models_dir.mkdir(parents=True, exist_ok=True)
    print(f"模型目录: {models_dir}")
    given = any([args.asr, args.mt, args.fast, args.tts, args.check])
    todo = args.all or not given
    if todo or args.asr:
        fetch_asr(models_dir)
    if todo or args.mt:
        fetch_mt(models_dir)
    if todo or args.fast:
        fetch_fast_mt(models_dir)
    if todo or args.tts:
        fetch_tts(models_dir)

    print("\n模型状态:")
    for k, ok in status(models_dir).items():
        print(f"  {'✓' if ok else '✗'} {k}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
