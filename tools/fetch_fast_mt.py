"""下载 Opus-MT 快速翻译模型（CT2 int8，约 76MB/方向）。

用法：.venv\\Scripts\\python.exe -X utf8 tools\\fetch_fast_mt.py
模型目录：%LOCALAPPDATA%\\SimulTranslate\\models\\opus-mt-{en-zh,zh-en}-ct2-int8
"""
from __future__ import annotations

import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import MODELS_DIR  # noqa: E402

MIRRORS = [
    "https://hf-mirror.com",
    "https://huggingface.co",
]
REPOS = {
    "opus-mt-en-zh-ct2-int8": "Zoowr/opus-mt-en-zh-ct2-int8",
    "opus-mt-zh-en-ct2-int8": "jiangzhuo9357/opus-mt-zh-en-ct2",
}
FILES = ["model.bin", "config.json", "shared_vocabulary.json", "source.spm", "target.spm"]
EXPECT = {"model.bin": 79_567_635}


def download(name: str, repo: str) -> None:
    d = MODELS_DIR / name
    d.mkdir(parents=True, exist_ok=True)
    for f in FILES:
        dst = d / f
        if dst.exists() and (f not in EXPECT or dst.stat().st_size == EXPECT[f]):
            print(f"  [skip] {name}/{f}")
            continue
        part = dst.with_suffix(dst.suffix + ".part")
        for base in MIRRORS:
            url = f"{base}/{repo}/resolve/main/{f}"
            try:
                print(f"  下载 {url}")
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as out:
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                part.replace(dst)
                break
            except Exception as exc:  # noqa: BLE001
                print(f"  [失败] {exc}")
                time.sleep(1)
        else:
            raise RuntimeError(f"下载失败: {name}/{f}")
    print(f"完成: {d}")


def main() -> int:
    for name, repo in REPOS.items():
        print(f"[{name}]")
        download(name, repo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
