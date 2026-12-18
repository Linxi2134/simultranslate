# -*- coding: utf-8 -*-
"""生成同传小译的应用图标（assets/app.ico + assets/app.png）。

设计：国风「朱印明月」——石榴红底、月白对话气泡、深红「译」字，
右上角一枚「A」小印呼应翻译。先 1024 像素绘制，再 Lanczos 缩到各尺寸。

用法::

    .venv\\Scripts\\python.exe -X utf8 tools\\make_icon.py            # 写 assets/app.png / app.ico
    .venv\\Scripts\\python.exe -X utf8 tools\\make_icon.py --preview  # 只写 %TEMP% 预览候选
"""
from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
SIZE = 1024

# 配色（取自传统色：石榴裙 / 明月珰；略提高红底亮度以适应小尺寸）
RED_TOP = (222, 82, 66)
RED_BOTTOM = (158, 40, 33)
MOON = (246, 242, 233)
SEAL_TEXT = (156, 40, 33)
BADGE_TEXT = (160, 42, 34)


def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    candidates = [
        name,
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simkai.ttf",
        r"C:\Windows\Fonts\Dengb.ttf",
    ]
    for path in candidates:
        try:
            p = Path(path)
            if p.is_absolute() and not p.exists():
                continue
            return ImageFont.truetype(str(p), size)
        except Exception:  # noqa: BLE001
            continue
    return ImageFont.load_default()


def _squircle_mask(size: int, radius_ratio: float = 0.228) -> Image.Image:
    mask = Image.new("L", (size * 2, size * 2), 0)
    d = ImageDraw.Draw(mask)
    r = int(size * 2 * radius_ratio)
    d.rounded_rectangle((0, 0, size * 2 - 1, size * 2 - 1), radius=r, fill=255)
    return mask.resize((size, size), Image.LANCZOS)


def _gradient(size: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    img = Image.new("RGB", (size, size), top)
    px = img.load()
    for y in range(size):
        t = y / max(1, size - 1)
        c = tuple(int(round(top[i] + (bottom[i] - top[i]) * t)) for i in range(3))
        for x in range(size):
            px[x, y] = c
    return img


def build_seal_icon(size: int = SIZE) -> Image.Image:
    """朱印明月：红底渐变 + 月白对话气泡 + 深红「译」+ A 小印。"""
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = _gradient(size, RED_TOP, RED_BOTTOM).convert("RGBA")
    mask = _squircle_mask(size)
    icon.paste(grad, (0, 0), mask)

    # 顶部柔和光晕（不抢主体）
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((-size * 0.25, -size * 0.45, size * 0.95, size * 0.55), fill=(255, 255, 255, 26))
    glow = glow.filter(ImageFilter.GaussianBlur(size * 0.06))
    icon = Image.alpha_composite(icon, _clip_rgba(glow, mask))

    # 月白对话气泡（圆 + 尾巴）
    bubble = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bd = ImageDraw.Draw(bubble)
    cx, cy, rad = size * 0.50, size * 0.475, size * 0.305
    # 阴影
    sh = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sh)
    sd.ellipse((cx - rad, cy - rad + size * 0.030, cx + rad, cy + rad + size * 0.030), fill=(40, 8, 6, 90))
    tail_shadow = [(size * 0.285, size * 0.70 + size * 0.03), (size * 0.30, size * 0.875 + size * 0.03), (size * 0.43, size * 0.755 + size * 0.03)]
    sd.polygon(tail_shadow, fill=(40, 8, 6, 90))
    sh = sh.filter(ImageFilter.GaussianBlur(size * 0.018))
    icon = Image.alpha_composite(icon, sh)
    # 尾巴（与圆同色，压在圆后面看不出来；先画尾巴再画圆）
    bd.polygon([(size * 0.285, size * 0.70), (size * 0.300, size * 0.875), (size * 0.43, size * 0.755)], fill=MOON)
    bd.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=MOON)
    icon = Image.alpha_composite(icon, bubble)

    # 「译」字
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    font = _font(r"C:\Windows\Fonts\simkai.ttf", int(size * 0.445))
    try:
        ld.text((cx, cy + size * 0.008), "译", font=font, fill=SEAL_TEXT + (255,), anchor="mm")
    except Exception:  # noqa: BLE001
        font = _font(r"C:\Windows\Fonts\msyhbd.ttc", int(size * 0.40))
        ld.text((cx, cy + size * 0.008), "译", font=font, fill=SEAL_TEXT + (255,), anchor="mm")
    icon = Image.alpha_composite(icon, layer)

    # 右上 A 小印
    badge = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bdd = ImageDraw.Draw(badge)
    bx, by, br = size * 0.775, size * 0.225, size * 0.093
    bdd.ellipse((bx - br, by - br, bx + br, by + br), fill=MOON)
    afont = _font(r"C:\Windows\Fonts\msyhbd.ttc", int(size * 0.118))
    bdd.text((bx, by + size * 0.006), "A", font=afont, fill=BADGE_TEXT + (255,), anchor="mm")
    icon = Image.alpha_composite(icon, badge)

    # 内侧细描边（月白 25%），小尺寸下给轮廓一点层次
    ring = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring)
    inset = int(size * 0.028)
    rr = int(size * 0.228)
    rd.rounded_rectangle(
        (inset, inset, size - 1 - inset, size - 1 - inset), radius=rr,
        outline=(255, 244, 228, 60), width=max(2, int(size * 0.010)),
    )
    icon = Image.alpha_composite(icon, _clip_rgba(ring, mask))
    return icon


def build_bubbles_icon(size: int = SIZE, simplified: bool = False) -> Image.Image:
    """靛青→青绿渐变 + 月白气泡「译」+ 靛青气泡「A」。现代风格（默认主图标）。

    simplified=True 用于 16/24px：只保留月白气泡与「译」并放大，避免小尺寸糊成一团。
    """
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if simplified:
        # 小尺寸：纯深靛青底（无渐变、无 A），与 32px+ 的完整图标保持同一色系
        grad = Image.new("RGB", (size, size), (56, 78, 174)).convert("RGBA")
    else:
        grad = _gradient(size, (70, 82, 206), (24, 158, 166)).convert("RGBA")
    mask = _squircle_mask(size)
    icon.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(icon)
    if simplified:
        # 只保留一个放大的月白气泡 + 「译」
        d.rounded_rectangle((size * 0.125, size * 0.155, size * 0.875, size * 0.825), radius=int(size * 0.205), fill=MOON)
        d.polygon([(size * 0.245, size * 0.80), (size * 0.315, size * 0.925), (size * 0.435, size * 0.825)], fill=MOON)
        zf = _font(r"C:\Windows\Fonts\msyhbd.ttc", int(size * 0.475))
        d.text((size * 0.50, size * 0.492), "译", font=zf, fill=(66, 78, 190, 255), anchor="mm")
        return icon
    # 后气泡（右上，不透明深靛青 + 白 A）：与渐变背景拉开对比，小尺寸也能看清
    back_color = (56, 78, 174, 255)
    d.rounded_rectangle((size * 0.435, size * 0.145, size * 0.915, size * 0.585), radius=int(size * 0.155), fill=back_color)
    d.polygon([(size * 0.800, size * 0.555), (size * 0.885, size * 0.360), (size * 0.890, size * 0.575)], fill=back_color)
    # 细微内描边让气泡边缘更干净（小尺寸几乎不可见，不影响）
    d.rounded_rectangle((size * 0.435, size * 0.145, size * 0.915, size * 0.585), radius=int(size * 0.155),
                        outline=(255, 255, 255, 34), width=max(1, int(size * 0.008)))
    af = _font(r"C:\Windows\Fonts\msyhbd.ttc", int(size * 0.285))
    d.text((size * 0.690, size * 0.368), "A", font=af, fill=(255, 255, 255, 255), anchor="mm")
    # 前气泡（左下，月白；比上一版放大 6~8%）
    d.rounded_rectangle((size * 0.085, size * 0.385, size * 0.635, size * 0.885), radius=int(size * 0.170), fill=MOON)
    d.polygon([(size * 0.170, size * 0.84), (size * 0.265, size * 0.955), (size * 0.355, size * 0.885)], fill=MOON)
    zf = _font(r"C:\Windows\Fonts\msyhbd.ttc", int(size * 0.325))
    d.text((size * 0.365, size * 0.635), "译", font=zf, fill=(64, 76, 192, 255), anchor="mm")
    return icon


def build_cream_icon(size: int = SIZE) -> Image.Image:
    """月白底 + 石榴红对话气泡（反色候选）。"""
    icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = _gradient(size, (248, 244, 236), (228, 220, 208)).convert("RGBA")
    mask = _squircle_mask(size)
    icon.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(icon)
    red = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rd = ImageDraw.Draw(red)
    rd.rounded_rectangle((size * 0.15, size * 0.15, size * 0.85, size * 0.76), radius=int(size * 0.20), fill=RED_TOP + (255,))
    rd.polygon([(size * 0.30, size * 0.72), (size * 0.34, size * 0.90), (size * 0.47, size * 0.76)], fill=RED_TOP + (255,))
    icon = Image.alpha_composite(icon, red)
    d = ImageDraw.Draw(icon)
    zf = _font(r"C:\Windows\Fonts\msyhbd.ttc", int(size * 0.40))
    d.text((size * 0.50, size * 0.465), "译", font=zf, fill=(255, 248, 236, 255), anchor="mm")
    # 右上小 A 红圆
    d.ellipse((size * 0.735, size * 0.07, size * 0.925, size * 0.26), fill=RED_BOTTOM + (255,))
    af = _font(r"C:\Windows\Fonts\msyhbd.ttc", int(size * 0.105))
    d.text((size * 0.83, size * 0.167), "A", font=af, fill=MOON + (255,), anchor="mm")
    return icon


def _clip_rgba(layer: Image.Image, mask: Image.Image) -> Image.Image:
    alpha = layer.getchannel("A")
    # 用 L 模式 mask 相乘
    from PIL import ImageChops

    new_alpha = ImageChops.multiply(alpha, mask)
    out = layer.copy()
    out.putalpha(new_alpha)
    return out


def save_assets(master: Image.Image) -> None:
    ASSETS.mkdir(exist_ok=True)
    png = master.resize((512, 512), Image.LANCZOS)
    png.save(ASSETS / "app.png", "PNG")
    ico_sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    # 16/24px 用简化版（只有月白气泡+译），32px 起用完整双气泡
    entries: list[tuple[int, Image.Image]] = []
    for s in ico_sizes:
        if s <= 24:
            img = build_bubbles_icon(SIZE, simplified=True).resize((s, s), Image.LANCZOS)
        else:
            img = master.resize((s, s), Image.LANCZOS)
        entries.append((s, img))
    _write_ico(ASSETS / "app.ico", entries)
    print(f"written {ASSETS / 'app.png'} (512), {ASSETS / 'app.ico'} ({len(ico_sizes)} sizes)")


def _write_ico(path: Path, entries: list[tuple[int, Image.Image]]) -> None:
    """手写 ICO：每个尺寸可独立选择画面（16/24 用简化版），PNG 压缩条目（Vista+）。"""
    import io
    import struct

    blobs: list[tuple[int, bytes]] = []
    for size, img in entries:
        buf = io.BytesIO()
        img.convert("RGBA").save(buf, format="PNG")
        blobs.append((size, buf.getvalue()))
    out = io.BytesIO()
    out.write(struct.pack("<HHH", 0, 1, len(blobs)))
    offset = 6 + 16 * len(blobs)
    for size, blob in blobs:
        w = 0 if size >= 256 else size
        h = 0 if size >= 256 else size
        out.write(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(blob), offset))
        offset += len(blob)
    for _size, blob in blobs:
        out.write(blob)
    path.write_bytes(out.getvalue())


def main() -> int:
    ap = argparse.ArgumentParser(description="生成同传小译应用图标")
    ap.add_argument("--preview", action="store_true", help="只写 %TEMP% 候选预览，不改 assets")
    ap.add_argument("--only", choices=["seal", "bubbles", "cream"], default="bubbles", help="写入 assets 的候选（默认 bubbles）")
    args = ap.parse_args()
    builders = {"seal": build_seal_icon, "bubbles": build_bubbles_icon, "cream": build_cream_icon}
    if args.preview:
        out = Path(tempfile.gettempdir()) / "simul_icon_preview"
        out.mkdir(exist_ok=True)
        for name, fn in builders.items():
            img = fn()
            img.save(out / f"icon_{name}_512.png")
            img.resize((32, 32), Image.LANCZOS).save(out / f"icon_{name}_32.png")
        # 小尺寸拼图，检查 16/24/32/48 可辨识度
        sheet = Image.new("RGB", (4 * 72, 72), (245, 245, 245))
        for i, s in enumerate((16, 24, 32, 48)):
            small = builders[args.only]().resize((s, s), Image.LANCZOS)
            sheet.paste(small, (i * 72 + 12, 12), small)
        sheet.save(out / f"icon_{args.only}_sheet.png")
        print(out)
        return 0
    master = builders[args.only]()
    save_assets(master)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
