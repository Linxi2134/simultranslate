"""同传小译 SimulTranslate 应用入口。

组装：QApplication → 主题 → 控制器 → 主窗口（内含字幕窗/悬浮面板/托盘）
→ 全局热键 → 可选自动启动。
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback

from app.config import APP_NAME, APP_NAME_CN, LOG_DIR, VERSION, AppSettings, ensure_dirs, model_status

log = logging.getLogger(APP_NAME)


def _setup_logging() -> None:
    ensure_dirs()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if any(isinstance(h, logging.FileHandler) for h in root.handlers):
        return
    try:
        fh = logging.FileHandler(LOG_DIR / "app.log", encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
    except Exception:  # noqa: BLE001
        pass
    if sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    log.setLevel(logging.INFO)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog=APP_NAME, description=f"{APP_NAME_CN} {VERSION}")
    p.add_argument("--live", action="store_true", help="启动后立即开始实时同传")
    p.add_argument("--file", default="", help="用音频文件模拟系统声音（同传自测/演示）")
    p.add_argument("--screen", action="store_true", help="启动后立即开始屏幕翻译（用上次区域）")
    p.add_argument("--region", default="", help="屏幕区域 x,y,w,h（物理像素）")
    p.add_argument("--src", default="", help="源语言代码（如 zh/en/auto）")
    p.add_argument("--tgt", default="", help="目标语言代码（如 zh/en/ja）")
    p.add_argument("--source", default="", help="音源：loopback / mic / file")
    p.add_argument(
        "--mt-mode",
        default="",
        choices=["", "fast", "quality", "bili", "bili-2b", "bili-9b", "bili-35b"],
        help="翻译引擎",
    )
    p.add_argument("--hide-main", action="store_true", help="启动后隐藏主窗口（只留字幕/悬浮面板）")
    p.add_argument("--offscreen", action="store_true", help="无界面自检模式")
    return p.parse_args(argv)


class Application:
    def __init__(self, qapp, args: argparse.Namespace) -> None:
        self.qapp = qapp
        self.args = args
        self.settings: AppSettings = AppSettings.load()

        from app.controllers.live_controller import LiveController
        from app.controllers.screen_controller import ScreenController
        from app.ui.main_window import MainWindow
        from app.ui.theme import apply as apply_theme

        from app import config as app_config

        # 自定义模型目录必须在任何引擎加载前生效
        app_config.set_models_dir(self.settings.models_dir or None)
        app_config.ensure_dirs()
        apply_theme(qapp, self.settings.theme)
        try:
            from pathlib import Path
            import sys

            base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
            icon = base / "assets" / "app.ico"
            if icon.exists():
                from PySide6.QtGui import QIcon

                qapp.setWindowIcon(QIcon(str(icon)))
        except Exception:  # noqa: BLE001 - 图标缺失不影响启动
            pass
        self.live = LiveController()
        self.screen = ScreenController()

        self.win = MainWindow(self.live, self.screen, self.settings)
        self.win.set_model_status(model_status())

        from app.ui.hotkeys import Hotkeys

        self.hotkeys = Hotkeys(self.win)
        self.win.bind_hotkeys(self.hotkeys)
        qapp.aboutToQuit.connect(self.on_quit)

        self.win.log(f"{APP_NAME_CN} v{VERSION} 已启动")
        st = model_status()
        if not all(st.values()):
            missing = [k for k, v in st.items() if not v]
            self.win.log(
                f"模型未就绪：{', '.join(missing)}；请运行 tools/fetch_models.py --all "
                f"（或双击 下载模型.bat）"
            )
        if not st.get("mt_fast", False):
            self.win.log("未找到快速翻译模型（Opus-MT），将使用 NLLB；可用 tools/fetch_models.py --fast 下载")
        try:
            from app.engine import gpu

            self.win.log(gpu.summary())
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ 启动后
    def autostart(self) -> None:
        win = self.win
        if self.args.src:
            self.settings.live.src_lang = self.args.src
        if self.args.tgt:
            self.settings.live.tgt_lang = self.args.tgt
        if self.args.source:
            self.settings.live.source = self.args.source
        if self.args.mt_mode:
            self.settings.live_mt_mode = self.args.mt_mode
            self.settings.screen_mt_mode = self.args.mt_mode
        if self.args.src or self.args.tgt or self.args.source or self.args.mt_mode:
            win.apply_settings()
        if self.args.region:
            try:
                x, y, w, h = (int(v) for v in self.args.region.split(","))
                from app.models import ScreenRegion

                reg = ScreenRegion(x, y, w, h)
                win.set_region(reg)
                self.settings.last_region = reg.to_dict()
                if self.args.screen and not self.args.live and not self.args.file:
                    win._direct_start_screen()
            except Exception as exc:  # noqa: BLE001
                win.log(f"--region 参数错误：{exc}")
        if self.args.file:
            self.settings.live.source = "file"
            self.settings.live.file_path = self.args.file
            win.apply_settings()
            win.toggle_live()
        elif self.args.live:
            win.toggle_live()
        elif self.args.screen:
            win._direct_start_screen()

    def on_quit(self) -> None:
        try:
            self.win._save_settings()
        except Exception:  # noqa: BLE001
            pass
        for ctrl in (self.live, self.screen):
            try:
                ctrl.shutdown()
            except Exception:  # noqa: BLE001
                pass
        try:
            from app.engine import model_cache

            model_cache.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.hotkeys.unregister()
        except Exception:  # noqa: BLE001
            pass


def main(argv: list[str] | None = None) -> int:
    _setup_logging()
    args = parse_args(argv)

    # 必须在创建 QApplication 之前声明 DPI 感知，否则 Win32 坐标会被虚拟化
    try:
        from app.engine.screen import ensure_dpi_awareness

        ensure_dpi_awareness()
    except Exception:  # noqa: BLE001
        pass

    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import QApplication

    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME_CN)
    app.setOrganizationName(APP_NAME)
    app.setQuitOnLastWindowClosed(True)

    def excepthook(exc_type, exc, tb) -> None:
        msg = "".join(traceback.format_exception(exc_type, exc, tb))
        log.error("未捕获异常：%s", msg)
        try:
            from PySide6.QtWidgets import QMessageBox

            QMessageBox.critical(None, APP_NAME_CN, f"程序出现异常：\n{exc}")
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = excepthook

    obj = Application(app, args)
    if args.offscreen:
        QTimer.singleShot(2500, app.quit)
        return app.exec()

    obj.win.show()
    # 窗口显示后再用真实 HWND 注册全局热键（覆盖 bind_hotkeys 中的临时注册）
    try:
        obj.hotkeys.register(int(obj.win.winId()))
    except Exception as exc:  # noqa: BLE001
        obj.win.log(f"全局热键注册失败：{exc}")
    try:
        from app.engine import model_cache

        obj.win.log("正在后台预热模型（第一次开始会更快）…")
        model_cache.preload(obj.settings.live_mt_mode)
    except Exception as exc:  # noqa: BLE001
        obj.win.log(f"模型预热失败：{exc}")
    obj.autostart()
    if args.hide_main:
        obj.win.hide()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
