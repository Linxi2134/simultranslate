"""本地模型下载：带进度回调，供「模型」页和 tools/fetch_models.py 共用。

模型目录默认 ``%LOCALAPPDATA%\\SimulTranslate\\models``（纯 ASCII 路径）。
所有下载都支持断点续传（先写 ``.part``，完成后改名）。
"""
from __future__ import annotations

import os
import shutil
import tarfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

#: 默认并发连接数（多线下载）
DEFAULT_WORKERS = 6
#: 小于这个体积就不折腾多线
MULTI_MIN_SIZE = 4 * 1024 * 1024

# ---------------------------------------------------------------- 资源定义
ASR_ARCHIVE = "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20"
ASR_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    f"{ASR_ARCHIVE}.tar.bz2"
)
ASR_SIZE = 511_274_346

TTS_ARCHIVE = "vits-melo-tts-zh_en"
TTS_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/"
    f"{TTS_ARCHIVE}.tar.bz2"
)
TTS_SIZE = 167_006_755

MT_REPO = "JustFrederik/nllb-200-distilled-600M-ct2-int8"
MT_DIR = "nllb-200-distilled-600M-ct2-int8"
MT_FILES = [
    ("model.bin", 622_595_991),
    ("config.json", None),
    ("tokenizer.json", 17_331_176),
    ("special_tokens_map.json", None),
    ("sentencepiece.bpe.model", None),
    ("shared_vocabulary.txt", None),
    ("tokenizer_config.json", None),
]

FAST_MT = {
    "opus-mt-en-zh-ct2-int8": "Zoowr/opus-mt-en-zh-ct2-int8",
    "opus-mt-zh-en-ct2-int8": "jiangzhuo9357/opus-mt-zh-en-ct2",
}
FAST_MT_FILES = ["model.bin", "config.json", "shared_vocabulary.json", "source.spm", "target.spm"]
FAST_MT_SIZE = {"model.bin": 79_567_635}

HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://huggingface.co").rstrip("/")
HF_MIRRORS = [HF_ENDPOINT, "https://hf-mirror.com"]

ProgressFn = Callable[[str, int, int, str], None]


@dataclass(frozen=True)
class ModelSpec:
    key: str
    title: str
    detail: str
    size: int
    required: bool = True
    bundled: bool = False


MODEL_SPECS: list[ModelSpec] = [
    ModelSpec(
        "asr",
        "语音识别 ASR",
        "sherpa-onnx Zipformer 中英双语流式识别",
        ASR_SIZE,
    ),
    ModelSpec(
        "mt",
        "翻译 NLLB-600M",
        "CTranslate2 int8，质量优先（默认引擎）",
        sum(s for _, s in MT_FILES if s),
    ),
    ModelSpec(
        "mt_fast",
        "快速翻译 Opus-MT",
        "中英双向 CTranslate2 int8，省 CPU",
        sum(FAST_MT_SIZE.values()) * len(FAST_MT),
        required=False,
    ),
    ModelSpec(
        "tts",
        "语音合成 TTS",
        "MeloTTS 中英混读，语音朗读译文用",
        TTS_SIZE,
        required=False,
    ),
    ModelSpec(
        "ocr",
        "文字识别 OCR",
        "RapidOCR / Windows OCR，随程序提供",
        0,
        required=True,
        bundled=True,
    ),
]

SPEC_BY_KEY = {s.key: s for s in MODEL_SPECS}


def default_models_dir() -> Path:
    env = os.environ.get("SIMULTRANS_MODELS")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "SimulTranslate" / "models"


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}GB"


# ---------------------------------------------------------------- 下载实现
class _Cancelled(RuntimeError):
    pass


def probe_total(url: str) -> tuple[int | None, bool]:
    """探测文件总大小与是否支持 Range（返回 (size, range_ok)）。"""
    headers = {"User-Agent": "Mozilla/5.0 SimulTranslate/1.0", "Range": "bytes=0-0"}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as resp:
            cr = resp.headers.get("Content-Range")
            if resp.status == 206 and cr and "/" in cr:
                try:
                    return int(cr.rsplit("/", 1)[1]), True
                except ValueError:
                    return None, True
            cl = resp.headers.get("Content-Length")
            return (int(cl) if cl else None), False
    except Exception:  # noqa: BLE001 - 探测失败就走单线
        return None, False


def _download_multipart(
    url: str,
    dst: Path,
    total: int,
    workers: int,
    on_progress: Callable[[int, int, str], None],
    cancelled: Callable[[], bool],
) -> None:
    """多线分段下载：每个连接写自己的 part 文件，最后按序合并。

    分块布局（``总大小:线程数``）记在 ``.parts/layout.txt`` 里；续传时线程数或
    远端大小变了就整目录清掉重下，否则新旧两种布局的分块会混在一起。
    """
    parts_dir = dst.with_suffix(dst.suffix + ".parts")
    workers = max(1, min(workers, max(1, total // (4 * 1024 * 1024))))
    chunk = (total + workers - 1) // workers
    ranges: list[tuple[int, int, int]] = []
    for i in range(workers):
        start = i * chunk
        if start >= total:
            break
        ranges.append((i, start, min(total, start + chunk) - 1))
    if len(ranges) <= 1:
        _download_once(url, dst, total, on_progress, cancelled)
        return

    layout_file = parts_dir / "layout.txt"
    layout = f"{total}:{workers}"
    try:
        stale = layout_file.read_text(encoding="ascii").strip() != layout
    except (OSError, UnicodeDecodeError):
        stale = True
    if stale:
        # 没有布局记录（旧版本或首次下载）或布局变了：残留分块一律作废
        shutil.rmtree(parts_dir, ignore_errors=True)
        parts_dir.mkdir(parents=True, exist_ok=True)
        layout_file.write_text(layout, encoding="ascii")

    lock = threading.Lock()
    abort = threading.Event()
    done = 0
    for i, start, end in ranges:
        p = parts_dir / f"part{i:02d}"
        if p.exists():
            done += min(p.stat().st_size, end - start + 1)
    last = [0.0]

    def report(delta: int) -> None:
        nonlocal done
        with lock:
            done += delta
        now = time.time()
        if now - last[0] >= 0.25:
            last[0] = now
            on_progress(min(done, total), total, f"{len(ranges)} 线并发")

    def worker(i: int, start: int, end: int) -> None:
        path = parts_dir / f"part{i:02d}"
        length = end - start + 1
        got = path.stat().st_size if path.exists() else 0
        if got >= length:
            return
        headers = {
            "User-Agent": "Mozilla/5.0 SimulTranslate/1.0",
            "Range": f"bytes={start + got}-{end}",
        }
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as resp:
            if resp.status != 206:
                raise RuntimeError("服务器不支持分段下载")
            with open(path, "ab") as f:
                while True:
                    if abort.is_set() or cancelled():
                        raise _Cancelled()
                    data = resp.read(256 * 1024)
                    if not data:
                        break
                    f.write(data)
                    report(len(data))
        if path.stat().st_size != length:
            raise RuntimeError(f"分块 {i} 大小不符")

    report(0)
    try:
        with ThreadPoolExecutor(max_workers=len(ranges), thread_name_prefix="dl") as pool:
            futures = [pool.submit(worker, *r) for r in ranges]
            for fut in as_completed(futures):
                fut.result()
    except Exception:
        abort.set()
        raise
    on_progress(total, total, "正在合并分块…")
    merged = dst.with_suffix(dst.suffix + ".merging")
    with open(merged, "wb") as out:
        for i, _start, _end in ranges:
            with open(parts_dir / f"part{i:02d}", "rb") as f:
                shutil.copyfileobj(f, out, 1024 * 1024)
    merged.replace(dst)
    shutil.rmtree(parts_dir, ignore_errors=True)


def _download_file(
    urls: list[str],
    dst: Path,
    expect: int | None,
    on_progress: Callable[[int, int, str], None],
    cancelled: Callable[[], bool],
    workers: int = DEFAULT_WORKERS,
) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and (expect is None or dst.stat().st_size == expect):
        on_progress(expect or dst.stat().st_size, expect or dst.stat().st_size, "已存在")
        return
    last_err: Exception | None = None
    for url in urls:
        try:
            size, range_ok = expect, False
            if workers > 1:
                probed, probe_range = probe_total(url)
                size = probed or expect
                range_ok = probe_range
            part = dst.with_suffix(dst.suffix + ".part")
            if workers > 1 and range_ok and size and size >= MULTI_MIN_SIZE and not part.exists():
                _download_multipart(url, dst, size, workers, on_progress, cancelled)
            else:
                _download_once(url, dst, size or expect, on_progress, cancelled)
            return
        except _Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            last_err = exc
    raise RuntimeError(f"下载失败：{dst.name}（{last_err}）")


def _download_once(
    url: str,
    dst: Path,
    expect: int | None,
    on_progress: Callable[[int, int, str], None],
    cancelled: Callable[[], bool],
) -> None:
    part = dst.with_suffix(dst.suffix + ".part")
    have = part.stat().st_size if part.exists() else 0
    if expect is not None and have > expect:
        # 残留 .part 比目标文件还大（远端文件变小/换了版本）：续传只会拼出错误内容，
        # 从头下载（have 归零后按 "wb" 打开会自动截断）
        have = 0
    if expect is not None and have >= expect:
        part.replace(dst)
        return
    headers = {"User-Agent": "Mozilla/5.0 SimulTranslate/1.0"}
    if have:
        headers["Range"] = f"bytes={have}-"
    req = urllib.request.Request(url, headers=headers)
    mode = "ab" if have else "wb"
    done = have
    t0 = time.time()
    last = 0.0
    with urllib.request.urlopen(req, timeout=60) as resp:
        total = expect
        if resp.status == 200 and have:
            have, done, mode = 0, 0, "wb"
        cl = resp.headers.get("Content-Length")
        if cl and total is None:
            total = int(cl) + have
        with open(part, mode) as f:
            while True:
                if cancelled():
                    raise _Cancelled()
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                now = time.time()
                if now - last >= 0.25:
                    last = now
                    spd = (done - have) / max(now - t0, 1e-6)
                    on_progress(done, total or 0, f"{human_size(spd)}/s")
    if expect is not None:
        got = part.stat().st_size
        if got != expect:
            raise RuntimeError(f"{dst.name} 大小不符: {got} != {expect}")
    part.replace(dst)


def _extract(archive: Path, models_dir: Path) -> None:
    target = models_dir / archive.name.replace(".tar.bz2", "")
    if target.exists() and any(target.iterdir()):
        return
    with tarfile.open(archive, "r:bz2") as tf:
        try:
            tf.extractall(models_dir, filter="data")  # Python 3.12+
        except TypeError:  # pragma: no cover - 3.10/3.11 没有 filter 参数
            tf.extractall(models_dir)


def download_model(
    key: str,
    models_dir: Path,
    on_progress: ProgressFn | None = None,
    cancelled: Callable[[], bool] | None = None,
    workers: int = DEFAULT_WORKERS,
) -> None:
    """下载并安装单个模型；``on_progress(key, done, total, note)``。"""
    spec = SPEC_BY_KEY.get(key)
    if spec is None:
        raise KeyError(key)
    if spec.bundled:
        return
    report = on_progress or (lambda *_: None)
    stop = cancelled or (lambda: False)
    models_dir.mkdir(parents=True, exist_ok=True)

    if key == "asr":
        archive = models_dir / f"{ASR_ARCHIVE}.tar.bz2"
        _download_file([ASR_URL], archive, ASR_SIZE,
                       lambda d, t, n: report(key, d, t, n), stop, workers)
        report(key, ASR_SIZE, ASR_SIZE, "正在解压…")
        _extract(archive, models_dir)
        try:
            archive.unlink()
        except OSError:
            pass
    elif key == "tts":
        archive = models_dir / f"{TTS_ARCHIVE}.tar.bz2"
        _download_file([TTS_URL], archive, TTS_SIZE,
                       lambda d, t, n: report(key, d, t, n), stop, workers)
        report(key, TTS_SIZE, TTS_SIZE, "正在解压…")
        _extract(archive, models_dir)
        try:
            archive.unlink()
        except OSError:
            pass
    elif key == "mt":
        total = sum(s for _, s in MT_FILES if s)
        base_done = 0
        target = models_dir / MT_DIR
        for name, size in MT_FILES:
            urls = [f"{base}/{MT_REPO}/resolve/main/{name}" for base in HF_MIRRORS]

            def _cb(d: int, t: int, n: str, _offset=base_done) -> None:
                report(key, _offset + min(d, size or d), total, n)

            _download_file(urls, target / name, size, _cb, stop, workers)
            base_done += size or 0
    elif key == "mt_fast":
        total = sum(FAST_MT_SIZE.values()) * len(FAST_MT)
        base_done = 0
        for dirname, repo in FAST_MT.items():
            target = models_dir / dirname
            for fname in FAST_MT_FILES:
                size = FAST_MT_SIZE.get(fname)
                urls = [f"{base}/{repo}/resolve/main/{fname}" for base in HF_MIRRORS]

                def _cb(d: int, t: int, n: str, _offset=base_done, _size=size) -> None:
                    report(key, _offset + min(d, _size or d), total, n)

                _download_file(urls, target / fname, size, _cb, stop, workers)
                base_done += size or 0


def model_ready(key: str, models_dir: Path) -> bool:
    """按文件判断模型是否已下载完整。"""
    if key == "ocr":
        try:
            import rapidocr_onnxruntime  # noqa: F401

            return True
        except Exception:  # noqa: BLE001
            return False
    if key == "asr":
        d = models_dir / ASR_ARCHIVE
        return (d / "tokens.txt").exists() and any(d.glob("*.onnx"))
    if key == "tts":
        return (models_dir / TTS_ARCHIVE / "model.onnx").exists()
    if key == "mt":
        d = models_dir / MT_DIR
        return (d / "model.bin").exists() and (d / "tokenizer.json").exists()
    if key == "mt_fast":
        return all(
            (models_dir / n / "model.bin").exists()
            and (models_dir / n / "source.spm").exists()
            for n in FAST_MT
        )
    return False


def installed_bytes(key: str, models_dir: Path) -> int:
    """已下载体积（用于显示进度条初值）。"""
    spec = SPEC_BY_KEY.get(key)
    if spec is None or spec.bundled:
        return 0
    if key == "asr":
        return _dir_size(models_dir / ASR_ARCHIVE)
    if key == "tts":
        return _dir_size(models_dir / TTS_ARCHIVE)
    if key == "mt":
        return _dir_size(models_dir / MT_DIR)
    if key == "mt_fast":
        return sum(_dir_size(models_dir / n) for n in FAST_MT)
    return 0


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def clean_partials(models_dir: Path) -> int:
    """删除未完成的下载残留，返回释放的字节数。

    包括 ``*.part`` 断点文件、``*.parts`` 多线分块目录和 ``*.merging`` 合并临时文件。
    """
    freed = 0
    for p in list(models_dir.rglob("*.part")) + list(models_dir.rglob("*.merging")):
        try:
            freed += p.stat().st_size
            p.unlink()
        except OSError:
            pass
    for p in list(models_dir.rglob("*.parts")):
        if not p.is_dir():
            continue
        try:
            freed += _dir_size(p)
        except OSError:
            pass
        shutil.rmtree(p, ignore_errors=True)
    return freed


__all__ = [
    "MODEL_SPECS",
    "ModelSpec",
    "SPEC_BY_KEY",
    "clean_partials",
    "default_models_dir",
    "download_model",
    "human_size",
    "installed_bytes",
    "model_ready",
]
