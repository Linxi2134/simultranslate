"""同传小译 SimulTranslate 应用入口。

组装：QApplication → 主题 → 控制器 → 主窗口（内含字幕窗/悬浮面板/托盘）
→ 全局热键 → 可选自动启动。

运行时基础设施：
- 日志轮转（RotatingFileHandler，约 5MB × 5 份历史）；
- 单实例保护（app.single_instance：已有实例时唤起其窗口后本进程退出）；
- 诊断导出（--diagnostics [PATH]，在创建 QApplication 之前完成并退出）。
"""
from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import sys
import time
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
        # 日志轮转：单文件约 5MB，最多保留 5 个历史文件（app.log.1 ~ app.log.5）
        fh = logging.handlers.RotatingFileHandler(
            LOG_DIR / "app.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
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
    p = argparse.ArgumentParser(
        prog=APP_NAME,
        description=f"{APP_NAME_CN} {VERSION}",
        epilog=(
            "环境变量：SIMULTRANS_ALLOW_MULTI=1（或 true/yes）跳过单实例保护，"
            "允许同时运行多个实例；--offscreen 自检模式同样不启用单实例保护。"
        ),
    )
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
    p.add_argument(
        "--diagnostics",
        nargs="?",
        const="",
        default=None,
        metavar="PATH",
        help="导出诊断信息 zip 到 PATH（省略 PATH 则写入系统临时目录）后退出，不启动界面",
    )
    p.add_argument("--offscreen", action="store_true", help="无界面自检模式")
    return p.parse_args(argv)


# --------------------------------------------------------------------------
# 运行时辅助：诊断导出 / 单实例唤起 / 热键通知 / 首次运行向导
# --------------------------------------------------------------------------
def _print_stdout(text: str) -> None:
    """向 stdout 打印一行；窗口化 EXE 中 sys.stdout 可能为 None，任何失败都静默。"""
    out = sys.stdout
    if out is None:
        return
    try:
        print(text, file=out, flush=True)
    except Exception:  # noqa: BLE001
        pass


def _export_diagnostics(dest: str = "") -> int:
    """``--diagnostics``：写出诊断 zip 并打印路径；成功返回 0，失败返回 1。

    不创建 QApplication，纯标准库路径即可工作（也适用于无控制台的窗口化 EXE）。
    """
    try:
        from app.diagnostics import write_diagnostics_zip

        text = dest.strip() if isinstance(dest, str) else ""
        zip_path = write_diagnostics_zip(text or None)
    except Exception as exc:  # noqa: BLE001
        log.error("诊断信息导出失败：%s", exc)
        try:
            if sys.stderr is not None:
                print(f"诊断信息导出失败：{exc}", file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001
            pass
        return 1
    log.info("诊断信息已导出：%s", zip_path)
    _print_stdout(str(zip_path))
    return 0


def _notify_hotkeys_ready(win, hotkeys) -> None:
    """热键注册后通知窗口（新版 UI 提供 on_hotkeys_ready；旧版/测试替身没有则跳过）。"""
    callback = getattr(win, "on_hotkeys_ready", None)
    if not callable(callback):
        return
    try:
        callback(hotkeys)
    except Exception:  # noqa: BLE001 - 热键提示失败不影响主流程
        log.exception("on_hotkeys_ready 回调失败")


def _schedule_first_run(win) -> None:
    """窗口显示后延迟调度首次运行向导；是否弹出由 UI 依据 settings.first_run_done 决定。"""
    callback = getattr(win, "maybe_show_first_run", None)
    if not callable(callback):
        return

    def _invoke() -> None:
        try:
            callback()
        except Exception:  # noqa: BLE001 - 向导异常不影响主流程
            log.exception("首次运行向导启动失败")

    try:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(400, _invoke)
    except Exception:  # noqa: BLE001
        log.exception("首次运行向导调度失败")


def _schedule_whats_new(win) -> None:
    """窗口显示后延迟检查「更新后显示更新日志」；是否显示由 app.whats_new 决定。"""
    callback = getattr(win, "maybe_show_whats_new", None)
    if not callable(callback):
        return

    def _invoke() -> None:
        try:
            callback()
        except Exception:  # noqa: BLE001 - 更新日志异常不影响主流程
            log.exception("更新日志显示失败")

    try:
        from PySide6.QtCore import QTimer

        QTimer.singleShot(1800, _invoke)
    except Exception:  # noqa: BLE001
        log.exception("更新日志调度失败")


def _show_window_from_other_instance(win) -> None:
    """另一个实例请求唤起时显示主窗口（优先 on_external_show，其次从托盘恢复）。"""
    if win is None:
        return
    handler = getattr(win, "on_external_show", None)
    if callable(handler):
        try:
            handler()
            return
        except Exception:  # noqa: BLE001 - 回退到通用显示逻辑
            log.exception("on_external_show 回调失败，改用默认唤起方式")
    try:
        restore = getattr(win, "_restore_from_tray", None)
        if callable(restore):
            restore()
        else:
            win.showNormal()
            win.raise_()
            win.activateWindow()
    except Exception:  # noqa: BLE001
        try:
            win.showNormal()
            win.raise_()
            win.activateWindow()
        except Exception:  # noqa: BLE001
            log.exception("唤起已有实例的主窗口失败")


class Application:
    def __init__(self, qapp, args: argparse.Namespace) -> None:
        self.qapp = qapp
        self.args = args
        self._instance = None  # 单实例守卫（由 main() 注入，退出时释放）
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
        # bind_hotkeys 已做一次临时注册（hwnd=0）：刷新一次热键状态（此时通常未注册成功）
        _notify_hotkeys_ready(self.win, self.hotkeys)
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
        try:
            inst = getattr(self, "_instance", None)
            if inst is not None:
                inst.release()
        except Exception:  # noqa: BLE001
            pass


def main(argv: list[str] | None = None) -> int:
    _setup_logging()
    args = parse_args(argv)

    # 诊断导出：必须在创建 QApplication / 任何界面相关工作之前完成并退出
    if args.diagnostics is not None:
        return _export_diagnostics(args.diagnostics)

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

    # ---- 单实例保护 -------------------------------------------------------
    # --offscreen 自检不启用（测试时正式实例可以同时开着）；环境变量
    # SIMULTRANS_ALLOW_MULTI=1/true/yes 显式允许多开。拿不到锁时通知已有实例
    # 显示窗口，本进程直接以 0 退出。
    allow_multi = os.environ.get("SIMULTRANS_ALLOW_MULTI", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    instance = None
    if not args.offscreen and not allow_multi:
        from app.single_instance import SingleInstance

        instance = SingleInstance(APP_NAME)
        try:
            acquired = instance.try_acquire()
        except Exception:  # noqa: BLE001 - 守卫自身异常绝不阻塞启动
            log.exception("单实例保护异常，跳过")
            acquired = True
        if not acquired:
            try:
                instance.notify_existing()
            except Exception:  # noqa: BLE001
                log.exception("通知已有实例失败")
            log.info("已有实例在运行，本进程退出")
            try:
                instance.release()
            except Exception:  # noqa: BLE001
                pass
            return 0

    # ---- 启动加载动画（Splash）-------------------------------------------
    # 在创建主窗口（读配置/建控件/导入引擎）之前先显示，窗口 shown 后淡出关闭。
    # --offscreen 不显示；任何失败都只记日志，不阻塞启动。
    splash = None
    splash_shown_at = 0.0
    if not args.offscreen:
        try:
            # 先按用户保存的主题套一次，深色/国风用户第一帧看到的就是正确配色；
            # Application 里再 apply 一次无副作用。
            from app.ui import theme as _theme

            _theme.apply(app, AppSettings.load().theme)
        except Exception:  # noqa: BLE001
            log.exception("启动画面主题预加载失败")
        try:
            from app.ui.splash import SplashScreen

            logo = None
            try:
                from pathlib import Path
                from PySide6.QtGui import QIcon

                icon_path = (
                    Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
                    / "assets" / "app.ico"
                )
                if icon_path.exists():
                    logo = QIcon(str(icon_path))
            except Exception:  # noqa: BLE001
                logo = None
            splash = SplashScreen(APP_NAME_CN, VERSION, logo=logo)
            splash.set_status("正在加载界面与模型…")
            splash.set_progress(None)
            splash.start()
            app.processEvents()
            splash_shown_at = time.monotonic()
        except Exception:  # noqa: BLE001
            log.exception("启动画面创建失败，继续正常启动")
            splash = None

    obj = Application(app, args)

    if instance is not None:
        obj._instance = instance
        holder: dict[str, Application] = {"app": obj}

        def _on_show_request() -> None:
            owner = holder.get("app")
            _show_window_from_other_instance(getattr(owner, "win", None))

        # 主实例启动唤起监听；第二个实例发来 "show" 时显示/恢复主窗口
        try:
            instance.listen(_on_show_request)
        except Exception:  # noqa: BLE001 - 唤起服务失败不影响启动
            log.exception("单实例唤起服务启动失败")
        try:
            app.aboutToQuit.connect(instance.release)
        except Exception:  # noqa: BLE001
            log.exception("注册单实例释放回调失败")

    if args.offscreen:
        QTimer.singleShot(2500, app.quit)
        return app.exec()

    # 主窗口不要盖住/打断还没播完的启动动画：至少完整展示一个滑动周期再显示主窗口并淡出。
    # 只在事件循环里等（processEvents + sleep），期间 Splash 的定时重绘继续走；用户手动关掉则直接结束。
    if splash is not None and splash_shown_at > 0.0:
        try:
            from app.ui.splash import SPLASH_MIN_SHOW_S

            while True:
                remain = float(SPLASH_MIN_SHOW_S) - (time.monotonic() - splash_shown_at)
                if remain <= 0 or not splash.isVisible():
                    break
                app.processEvents()
                time.sleep(min(0.02, remain))
        except Exception:  # noqa: BLE001 - 最短展示失败绝不能阻塞启动
            log.exception("启动画面最短展示等待失败")

    obj.win.show()
    if splash is not None:
        try:
            splash.finish_with(obj.win)
        except Exception:  # noqa: BLE001
            log.exception("关闭启动画面失败")
            try:
                splash.finish()
            except Exception:  # noqa: BLE001
                pass
    # 窗口显示后再用真实 HWND 注册全局热键（覆盖 bind_hotkeys 中的临时注册）
    try:
        obj.hotkeys.register(int(obj.win.winId()))
    except Exception as exc:  # noqa: BLE001
        obj.win.log(f"全局热键注册失败：{exc}")
    # 真实 HWND 注册成功或失败后都通知窗口刷新热键状态与冲突提醒
    _notify_hotkeys_ready(obj.win, obj.hotkeys)
    try:
        from app.engine import model_cache

        obj.win.log("正在后台预热模型（第一次开始会更快）…")
        model_cache.preload(obj.settings.live_mt_mode)
    except Exception as exc:  # noqa: BLE001
        obj.win.log(f"模型预热失败：{exc}")
    obj.autostart()
    if args.hide_main:
        obj.win.hide()
    # 首次运行向导：窗口显示后延迟调度（offscreen 已在上方提前返回，不弹任何对话框）
    _schedule_first_run(obj.win)
    _schedule_whats_new(obj.win)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
