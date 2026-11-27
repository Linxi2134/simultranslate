"""演示用：在屏幕上显示一段英文（供屏幕翻译/截图演示）。

用法：.venv\\Scripts\\python.exe -X utf8 tools\\demo_screen_window.py [--pos x,y,w,h]
"""
from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QFont, QPainter
from PySide6.QtWidgets import QApplication, QWidget

TEXT = (
    "Real-time speech translation runs fully offline.\n"
    "A small 0.6B model handles 200 languages on CPU.\n"
    "OCR reads the selected screen region every second.\n"
    "The floating panel shows the translation in place."
)


class DemoWindow(QWidget):
    def __init__(self, rect: tuple[int, int, int, int]) -> None:
        super().__init__()
        self.setWindowTitle("English article (demo)")
        self.setGeometry(*rect)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setStyleSheet("background:#0e1116;")

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setPen(QColor("#eef2f8"))
        f = QFont("Segoe UI", 19)
        p.setFont(f)
        p.drawText(
            QRect(28, 24, self.width() - 56, self.height() - 48),
            Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignTop,
            TEXT,
        )
        p.end()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pos", default="60,120,880,300")
    args = ap.parse_args()
    rect = tuple(int(v) for v in args.pos.split(","))
    app = QApplication(sys.argv[:1])
    win = DemoWindow(rect)  # type: ignore[arg-type]
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
