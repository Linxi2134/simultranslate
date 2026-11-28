"""PyInstaller 入口：打包后从 exe 启动主程序。"""
from __future__ import annotations

import sys

from app.main import main

if __name__ == "__main__":
    raise SystemExit(main())
