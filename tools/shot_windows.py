"""开发用：渲染阅读窗 / 覆盖层 / 字幕窗 / 屏幕面板的静态截图。

用法（在 D:\\翻译 下）::

    .venv\\Scripts\\python.exe -X utf8 tools\\shot_windows.py --theme light
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PARAS = [
    ("The Last Bookshop on Alder Street", "奥尔德街上的最后一家书店"),
    (
        "The rain fell in steady, grey sheets, turning the cobblestones of Alder Street "
        "into a slick, mirrored surface. It was the kind of rain that made people hurry, "
        "heads down, umbrellas blooming like temporary black flowers. But one person was "
        "not hurrying.",
        "雨以稳定而灰暗的幕布般落下，将奥尔德街的鹅卵石路面变成光滑如镜的表面。"
        "这种雨让人们匆忙赶路，低着头，雨伞像临时的黑色花朵般绽放。但有一人并未匆忙。",
    ),
    (
        "Elias Thorne stood under the small awning of his bookshop, The Paper Lantern, "
        "and watched the world blur past.",
        "埃利亚斯·索恩站在他的书店“纸灯笼”的小遮阳篷下，看着世界从眼前模糊掠过。",
    ),
    (
        "Inside, the shop smelled of dust, glue, and the particular sweetness of old paper. "
        "Three thousand books lined the walls, and not one of them had been sold this week.",
        "店里弥漫着灰尘、胶水和旧纸特有的甜味。三千本书排在墙边，这周一本也没卖出去。",
    ),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--theme", default="light", help="theme.THEME_CHOICES 里的任一主题 id（system/light/dark/国风/高对比度）")
    ap.add_argument("--out", default="docs/shots")
    args = ap.parse_args()

    from PIL import Image
    from PySide6.QtWidgets import QApplication

    from app.models import TranslatedLine
    from app.ui import theme
    from app.ui.reader_window import ReaderWindow
    from app.ui.screen_panel import ScreenPanel
    from app.ui.subtitle_window import SubtitleWindow

    app = QApplication(sys.argv[:1])
    theme.apply(app, args.theme)
    out_dir = ROOT / args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    def grab(widget, name: str) -> None:
        app.processEvents()
        widget.repaint()
        app.processEvents()
        pix = widget.grab()
        pix.save(str(out_dir / name))
        print(f"saved {name} {pix.width()}x{pix.height()}")

    reader = ReaderWindow()
    lines = [
        TranslatedLine(src=s, dst=d, box=(0, i * 40, 700, i * 40 + 32), y=i * 40, height=32)
        for i, (s, d) in enumerate(PARAS)
    ]
    reader.set_paragraphs(lines, "已翻译 4 段 · 点击「重新识别」可刷新")
    reader.resize(780, 840)
    grab(reader, "reader.png")

    sub = SubtitleWindow()
    sub.apply_style(font_size=30, opacity=0.92, position="bottom", show_original=True,
                    max_lines=3, idle_hide_s=0.0)
    sub.clear()
    for s, d in PARAS[1:3]:
        sub.add_line(s, d)
    sub.resize(1100, 210)
    grab(sub, "subtitle.png")

    panel = ScreenPanel()
    panel.set_style(font_size=18, opacity=0.96, show_original=True)
    panel.set_lines(
        [
            TranslatedLine(src=s, dst=d, box=(0, i * 34, 620, i * 34 + 28), y=i * 34, height=28)
            for i, (s, d) in enumerate(
                [
                    ("System audio is captured through WASAPI loopback.", "系统声音通过 WASAPI 环回采集。"),
                    ("OCR reads the selected region every 1.2 seconds.", "OCR 每 1.2 秒读取一次框选区域。"),
                    ("The floating panel can cover the original text.", "悬浮面板可以直接覆盖原文。"),
                ]
            )
        ]
    )
    panel.resize(660, 200)
    grab(panel, "screen_panel.png")

    # 用 PIL 拼一张对比图（可选）
    if (out_dir / "reader.png").exists():
        img = Image.open(out_dir / "reader.png")
        print("reader size", img.size)
    app.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
