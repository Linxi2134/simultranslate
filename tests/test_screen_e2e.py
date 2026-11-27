"""屏幕翻译端到端测试：真实窗口 → 截图 → OCR → 翻译 → 行结果。

用法：.venv\\Scripts\\python.exe -X utf8 tests\\test_screen_e2e.py
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QRect, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QFont, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from app.engine.screen_pipeline import ScreenPipeline  # noqa: E402
from app.models import ScreenConfig, ScreenRegion  # noqa: E402

TEXT = (
    "Real-time speech translation needs low latency.\n"
    "Small models can run on a laptop without GPU.\n"
    "The panel should appear next to this window."
)
REGION = ScreenRegion(80, 90, 860, 250, dpr=1.0, screen_name="test")


class Events:
    """ScreenPipeline 事件协议（属性名不能与方法同名）。"""

    def __init__(self) -> None:
        self.items: list = []
        self.errors: list[str] = []
        self.statuses: list[str] = []
        self.done = threading.Event()

    def lines(self, items) -> None:
        self.items = list(items)
        self.done.set()

    def status(self, msg: str) -> None:
        self.statuses.append(msg)

    def error(self, msg: str) -> None:
        self.errors.append(msg)


class DemoWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("English content window")
        self.setGeometry(REGION.left, REGION.top, REGION.width, REGION.height)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setStyleSheet("background:#101318;")

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setPen(QColor("#f5f7fa"))
        f = QFont("Segoe UI", 20)
        f.setBold(True)
        p.setFont(f)
        p.drawText(
            QRect(24, 20, self.width() - 48, self.height() - 40),
            Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignTop,
            TEXT,
        )
        p.end()


def main() -> int:
    app = QApplication([])
    win = DemoWindow()
    win.show()
    events = Events()
    cfg = ScreenConfig(region=REGION, src_lang="en", tgt_lang="zh")
    pipe = ScreenPipeline(cfg, events)
    state = {"done": False}

    def work() -> None:
        try:
            pipe.translate_once(REGION)
        except Exception as exc:  # noqa: BLE001
            events.error(f"流水线异常：{exc}")
        state["done"] = True

    def check() -> None:
        if not state["done"]:
            return
        print("status:", events.statuses)
        print("errors:", events.errors)
        print(f"识别 {len(events.items)} 行：")
        for line in events.items:
            print(f"  [{line.box}] {line.src}  ->  {line.dst}")
        out = ROOT / "docs" / "shots-lead"
        out.mkdir(parents=True, exist_ok=True)
        win.grab().save(str(out / "screen_e2e_window.png"))
        pipe.stop()
        ok = bool(events.items) and all(line.dst for line in events.items) and not events.errors
        print("PASS" if ok else "FAIL")
        app.exit(0 if ok else 1)

    QTimer.singleShot(700, lambda: threading.Thread(target=work, daemon=True).start())
    timer = QTimer()
    timer.timeout.connect(check)
    timer.start(200)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
