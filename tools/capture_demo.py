"""演示录制：外部截屏（不依赖 Qt），用于生成截图/动图。

用法：
    .venv\\Scripts\\python.exe -X utf8 tools\\capture_demo.py --seconds 20 --fps 2 --gif docs/img/demo.gif
可选：--crop x,y,w,h（只截字幕区域），--out 单张截图。
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

import mss
from PIL import Image


def grab(monitor: dict, crop: tuple[int, int, int, int] | None) -> Image.Image:
    with mss.mss() as sct:
        shot = sct.grab(monitor)
    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    if crop:
        x, y, w, h = crop
        img = img.crop((x, y, x + w, y + h))
    return img


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=0.0)
    ap.add_argument("--fps", type=float, default=2.0)
    ap.add_argument("--out", default="docs/shots/demo_screen.png")
    ap.add_argument("--gif", default="")
    ap.add_argument("--crop", default="")
    ap.add_argument("--scale", type=float, default=0.5)
    args = ap.parse_args()

    root = Path(__file__).resolve().parents[1]
    out = root / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    crop = None
    if args.crop:
        crop = tuple(int(v) for v in args.crop.split(","))  # type: ignore[assignment]
    with mss.mss() as sct:
        monitor = dict(sct.monitors[1])
    if crop:
        monitor = {"left": crop[0], "top": crop[1], "width": crop[2], "height": crop[3]}

    frames: list[Image.Image] = []
    if args.seconds <= 0:
        img = grab(monitor, None)
        img.save(out)
        print(f"saved {out} {img.size}")
        return 0

    interval = 1.0 / max(args.fps, 0.5)
    n = int(args.seconds * args.fps)
    t0 = time.time()
    for i in range(n):
        img = grab(monitor, None)
        frames.append(img)
        if i % max(1, int(args.fps)) == 0:
            img.save(out.parent / f"frame_{i:03d}.png")
        time.sleep(max(0.0, t0 + (i + 1) * interval - time.time()))
    print(f"captured {len(frames)} frames in {time.time() - t0:.1f}s")

    if args.gif and frames:
        w = int(frames[0].width * args.scale)
        h = int(frames[0].height * args.scale)
        small = [f.resize((w, h), Image.LANCZOS).convert("P", palette=Image.Palette.ADAPTIVE) for f in frames]
        gif = root / args.gif
        gif.parent.mkdir(parents=True, exist_ok=True)
        small[0].save(gif, save_all=True, append_images=small[1:], duration=int(1000 / args.fps), loop=0)
        print(f"saved {gif} {w}x{h}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
