"""开发用：把主窗口显示在真实桌面上并用 mss 截图（用于验证 Mica 材质）。

用法（在 D:\\翻译 下）::

    .venv\\Scripts\\python.exe -X utf8 tools\\shot_window.py --out docs/shots/live.png

与 ``tests/smoke_ui.py`` 的 ``win.grab()`` 不同，这里抓的是窗口在合成器里的
真实像素，能看到 DWM 的 Mica 背景、圆角与阴影。
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="docs/shots/live.png")
    ap.add_argument("--theme", default="system", help="theme.THEME_CHOICES 里的任一主题 id（system/light/dark/国风/高对比度）")
    ap.add_argument("--page", type=int, default=0)
    ap.add_argument("--wait", type=float, default=1.2)
    ap.add_argument("--warm", action="store_true", help="先开一次让 Mica 生效再截图")
    args = ap.parse_args()

    from PySide6.QtWidgets import QApplication

    from app.config import AppSettings
    from app.ui import theme
    from app.ui.main_window import MainWindow

    app = QApplication(sys.argv[:1])
    theme.apply(app, args.theme)

    settings = AppSettings()
    settings.theme = args.theme
    win = MainWindow(None, None, settings)
    win._save_on_close = False
    win._switch_page(args.page)
    win.show()
    win.raise_()
    win.activateWindow()
    app.processEvents()

    end = time.time() + args.wait
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)
    if args.warm:
        # 二次 show 让 DWM 重新合成一次，Mica 在部分驱动上需要
        win.hide()
        win.show()
        app.processEvents()
        time.sleep(0.6)

    geo = win.frameGeometry()
    margin = 60
    shot = {
        "left": geo.x() - margin,
        "top": geo.y() - margin,
        "width": geo.width() + margin * 2,
        "height": geo.height() + margin * 2,
    }
    from app.ui import theme as th
    from app.ui import win_effects

    print(f"native: mica={th.is_mica()} build={win_effects.BUILD} "
          f"mica_supported={win_effects.MICA_SUPPORTED}")
    print("backdrop:", win_effects.set_backdrop(win_effects.hwnd_of(win), "mica"))
    import mss
    from PIL import Image

    with mss.mss() as sct:
        raw = sct.grab(shot)
    img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    print(f"saved {out} {img.size} geom={shot}")
    app.quit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
