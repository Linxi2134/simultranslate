"""UI 冒烟测试：构造假控制器，启动主窗口 / 字幕窗 / 屏幕面板并截图。

用法（在 D:\\翻译 下）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 tests\\smoke_ui.py
    .venv\\Scripts\\python.exe -X utf8 tests\\smoke_ui.py --offscreen

截图保存到 ``docs/shots/``：main.png / subtitle.png / screen_panel.png /
desktop.png（真实桌面全屏，仅非 offscreen）/ screen_page.png / settings_page.png。
返回码 0 表示全部 UI 构造与截图成功。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="同传小译 UI 冒烟测试")
    ap.add_argument(
        "--offscreen",
        action="store_true",
        help="使用 QT_QPA_PLATFORM=offscreen 验证无显示环境",
    )
    ap.add_argument(
        "--shots",
        default=str(ROOT / "docs" / "shots"),
        help="截图输出目录",
    )
    ap.add_argument(
        "--quit-ms",
        type=int,
        default=900,
        help="自动退出延时（毫秒）",
    )
    ap.add_argument(
        "--no-hotkeys",
        action="store_true",
        help="跳过全局热键注册（热键被其它实例占用时用）",
    )
    ap.add_argument(
        "--theme",
        default="system",
        choices=["system", "light", "dark"],
        help="截图使用的主题",
    )
    return ap.parse_args()


ARGS = _parse_args()
if ARGS.offscreen:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QObject, QTimer, Signal  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.config import AppSettings, model_status  # noqa: E402
from app.models import LiveConfig, ScreenConfig, ScreenRegion, TranslatedLine  # noqa: E402
from app.ui import theme  # noqa: E402
from app.ui.hotkeys import DEFAULT_MAPPING, Hotkeys, parse_hotkey  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.screen_panel import ScreenPanel  # noqa: E402
from app.ui.subtitle_window import SubtitleWindow  # noqa: E402

FAILURES: list[str] = []
FAILED_STEPS: list[str] = []


def fail(step: str, exc: BaseException) -> None:
    FAILED_STEPS.append(step)
    FAILURES.append(f"{step}: {exc}")
    print(f"[FAIL] {step}: {exc}", file=sys.stderr)
    traceback.print_exc()


# --------------------------------------------------------------------------
# 假控制器（API 与 ARCH 契约一致）
# --------------------------------------------------------------------------
class FakeLiveController(QObject):
    partial = Signal(int, str)
    committed = Signal(int, str)
    translated = Signal(int, str, str, float)
    status = Signal(str)
    error = Signal(str)
    runningChanged = Signal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._running = False
        self.rtf = 0.19
        self.stats = {"rtf": 0.19, "segments": 0}
        self.last_cfg: LiveConfig | None = None
        self.start_calls = 0
        self.stop_calls = 0

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self, cfg: LiveConfig) -> None:
        self.start_calls += 1
        self.last_cfg = cfg
        self._running = True
        self.runningChanged.emit(True)
        self.status.emit("同传已启动（假控制器）")

    def stop(self) -> None:
        self.stop_calls += 1
        self._running = False
        self.runningChanged.emit(False)
        self.status.emit("同传已停止（假控制器）")


class FakeScreenController(QObject):
    lines = Signal(list)
    status = Signal(str)
    error = Signal(str)
    runningChanged = Signal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._running = False
        self.last_cfg: ScreenConfig | None = None
        self.start_calls = 0
        self.once_calls = 0

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self, cfg: ScreenConfig) -> None:
        self.start_calls += 1
        self.last_cfg = cfg
        self._running = True
        self.runningChanged.emit(True)
        self.status.emit("屏幕翻译已启动（假控制器）")

    def stop(self) -> None:
        self._running = False
        self.runningChanged.emit(False)
        self.status.emit("屏幕翻译已停止（假控制器）")

    def translate_once(self, region: ScreenRegion) -> None:
        self.once_calls += 1


LIVE_SAMPLES = [
    ("Welcome back to the show, everyone.", "欢迎大家回到本期节目。", 0.19),
    ("Today we are talking about on-device speech translation.", "今天我们聊的是端侧语音翻译。", 0.23),
    ("Everything runs locally on your CPU.", "全部推理都在本机 CPU 上完成。", 0.21),
    ("No audio or text ever leaves this computer.", "音频和文本都不会离开这台电脑。", 0.18),
    ("Let's take a look at the live subtitles now.", "现在我们来看看实时字幕效果。", 0.24),
    ("The latency stays under a quarter of a second.", "延迟稳定保持在四分之一秒以内。", 0.20),
]

SCREEN_SAMPLES = [
    ("System audio is captured through WASAPI loopback.", "系统声音通过 WASAPI 环回采集。", (0, 0, 620, 30)),
    ("OCR reads the selected region every 1.2 seconds.", "OCR 每 1.2 秒读取一次框选区域。", (0, 40, 640, 70)),
    ("The floating panel can cover the original text.", "悬浮面板可以直接覆盖原文。", (0, 80, 600, 110)),
]


def capture(widget, path: Path) -> bool:
    """渲染并保存控件截图。"""
    widget.repaint()
    app = QApplication.instance()
    if app is not None:
        app.processEvents()
    pix = widget.grab()
    if pix.isNull():
        raise RuntimeError(f"截图失败（pixmap 为空）：{path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return bool(pix.save(str(path)))


def main() -> int:
    shots_dir = Path(ARGS.shots)
    shots_dir.mkdir(parents=True, exist_ok=True)

    app = QApplication(sys.argv[:1])
    theme.apply(app, ARGS.theme)
    print(f"[UI] Python {sys.version.split()[0]} / Qt {QGuiApplication.platformName()}")

    settings = AppSettings()
    settings.theme = ARGS.theme
    settings.subtitle.position = "bottom"
    settings.subtitle.max_lines = 3
    settings.subtitle.idle_hide_s = 0.0  # 截图期间不淡出
    settings.screen.cover = False
    settings.screen.show_original = True
    # 服务端配置目录可能不可写，这里只构造内存配置，不落盘

    live = FakeLiveController()
    screen = FakeScreenController()

    try:
        win = MainWindow(live, screen, settings)
    except Exception as exc:  # noqa: BLE001
        fail("创建 MainWindow", exc)
        return 1
    win._save_on_close = False  # 冒烟测试不写真实用户配置

    win.show()
    app.processEvents()

    # ---- 全局热键：注册 + 日志（失败不崩溃；--no-hotkeys 可跳过） ----
    hk = Hotkeys()
    hwnd = 0
    if not ARGS.offscreen:
        try:
            hwnd = int(win.winId())
        except Exception:  # noqa: BLE001
            hwnd = 0
    if ARGS.no_hotkeys:
        print("[热键] 已跳过（--no-hotkeys）")
    else:
        try:
            win.bind_hotkeys(hk)
            ok = sum(1 for v in hk.registered.values() if v)
            print(f"[热键] 注册 {ok}/{len(hk.registered)}：")
            for action, label, spec, state in hk.describe():
                print(f"        {'✓' if state else '✗'} {label:<12} {spec}")
            if hk.errors:
                print("[热键] 未注册原因：" + "；".join(hk.errors.values()))
            if ok == 0:
                FAILURES.append("热键一个都没注册成功")
        except Exception as exc:  # noqa: BLE001
            fail("热键注册", exc)

    # 逐页截图前的示例数据
    def feed_data() -> None:
        try:
            live.runningChanged.emit(True)
            live.partial.emit(7, "今天我们来聊一聊本地实时翻译的实现思路")
            for i, (src, dst, lat) in enumerate(LIVE_SAMPLES[:4]):
                live.translated.emit(i + 1, src, dst, lat)
            live.status.emit("流式识别中 · MT int8 已加载")
            if win.lbl_runtime is not None:
                win._live_started_at = time.monotonic() - 137
                win._update_metrics()

            region = ScreenRegion(1080, 430, 660, 240, 1.0, "DISPLAY1")
            win.set_region(region)
            screen.runningChanged.emit(True)
            screen.lines.emit(
                [
                    TranslatedLine(src=s, dst=d, box=b, y=b[1], height=b[3] - b[1])
                    for s, d, b in SCREEN_SAMPLES
                ]
            )
            screen.status.emit("识别中 · 3 行")
        except Exception as exc:  # noqa: BLE001
            fail("推送示例数据", exc)

    def do_captures() -> None:
        shots: list[tuple[str, Path]] = []
        try:
            # 1) 主窗口（同传页）
            win._switch_page(0)
            app.processEvents()
            shots.append(("main.png", shots_dir / "main.png"))
            capture(win, shots_dir / "main.png")

            # 2) 字幕窗（独立抓取，内容与主窗口一致）
            sub = win.subtitle
            sub.apply_style(
                font_size=settings.subtitle.font_size,
                opacity=settings.subtitle.opacity,
                position="bottom",
                show_original=True,
                max_lines=3,
                idle_hide_s=0.0,
            )
            sub.clear()
            for src, dst, _ in LIVE_SAMPLES[:3]:
                sub.add_line(src, dst)
            sub.set_partial("今天我们聊的是端侧语音翻译")
            sub.show_()
            app.processEvents()
            shots.append(("subtitle.png", shots_dir / "subtitle.png"))
            capture(sub, shots_dir / "subtitle.png")

            # 3) 屏幕翻译悬浮面板（贴合选区）
            panel = win.panel
            panel.set_style(font_size=20, opacity=0.94, show_original=True)
            panel.set_lines(
                [
                    TranslatedLine(src=s, dst=d, box=b, y=b[1], height=b[3] - b[1])
                    for s, d, b in SCREEN_SAMPLES
                ]
            )
            panel.show_at_region(win._region, cover=False)
            app.processEvents()
            shots.append(("screen_panel.png", shots_dir / "screen_panel.png"))
            capture(panel, shots_dir / "screen_panel.png")

            # 4) 屏幕翻译页
            win._switch_page(1)
            app.processEvents()
            shots.append(("screen_page.png", shots_dir / "screen_page.png"))
            capture(win, shots_dir / "screen_page.png")

            # 4b) 模型页
            win._switch_page(2)
            app.processEvents()
            shots.append(("models_page.png", shots_dir / "models_page.png"))
            capture(win, shots_dir / "models_page.png")

            # 5) 设置页
            win._switch_page(3)
            app.processEvents()
            shots.append(("settings_page.png", shots_dir / "settings_page.png"))
            capture(win, shots_dir / "settings_page.png")

            # 5b) 设置页底部（模型目录 + 保存）
            area = win.stack.widget(3)
            bar = area.verticalScrollBar() if hasattr(area, "verticalScrollBar") else None
            if bar is not None:
                bar.setValue(bar.maximum())
                app.processEvents()
                shots.append(("settings_bottom.png", shots_dir / "settings_bottom.png"))
                capture(win, shots_dir / "settings_bottom.png")
                bar.setValue(0)

            # 5b2) 更新提示条
            class _FakeRelease:
                version = "9.9.9"
                notes = "演示用版本"

            win._show_update_banner(_FakeRelease())
            app.processEvents()
            shots.append(("update_banner.png", shots_dir / "update_banner.png"))
            capture(win, shots_dir / "update_banner.png")
            win.update_banner.setVisible(False)

            # 5c) 同传页 + 日志面板打开
            win._switch_page(0)
            win._btn_log.setChecked(True)
            app.processEvents()
            shots.append(("main_log.png", shots_dir / "main_log.png"))
            capture(win, shots_dir / "main_log.png")
            win._btn_log.setChecked(False)
            app.processEvents()

            # 6) 真实桌面全屏（证明置顶覆盖；offscreen 跳过）
            if not ARGS.offscreen:
                win._switch_page(0)
                win.raise_()
                win.activateWindow()
                app.processEvents()
                scr = QGuiApplication.primaryScreen()
                if scr is not None:
                    pix = scr.grabWindow(0)
                    if not pix.isNull():
                        pix.save(str(shots_dir / "desktop.png"))
                        shots.append(("desktop.png", shots_dir / "desktop.png"))

            win._switch_page(0)
            app.processEvents()
            for name, path in shots:
                size = path.stat().st_size if path.exists() else 0
                if size <= 0:
                    raise RuntimeError(f"截图为空：{name}")
                print(f"[截图] {name:<16} {path}  ({size / 1024:.1f} KB)")
        except Exception as exc:  # noqa: BLE001
            fail("截图", exc)

    def check_api() -> None:
        from PySide6.QtCore import Qt

        try:
            assert isinstance(win.subtitle, SubtitleWindow)
            assert isinstance(win.panel, ScreenPanel)
            assert win.subtitle.click_through is True, "字幕窗默认应点击穿透"
            flags = win.subtitle.windowFlags()
            assert flags & Qt.WindowType.WindowStaysOnTopHint, "字幕窗应置顶"
            assert flags & Qt.WindowType.WindowTransparentForInput, "字幕窗应点击穿透"
            assert flags & Qt.WindowType.FramelessWindowHint, "字幕窗应无边框"
            assert win.panel.isVisible(), "屏幕面板应贴合选区显示"
            assert win.stack.count() == 4, "应有 4 个页面"
            assert win._region is not None
            assert win.live_table.rowCount() >= 4, "字幕表应有示例数据"
            assert win.screen_table.rowCount() == 3
            for spec in DEFAULT_MAPPING.values():
                parse_hotkey(spec)
            print(
                "[校验] API/MainWindow/SubtitleWindow/ScreenPanel 正常；"
                f"页面数={win.stack.count()} 字幕行={win.live_table.rowCount()} "
                f"OCR 行={win.screen_table.rowCount()} 字幕穿透={win.subtitle.click_through}"
            )
        except Exception as exc:  # noqa: BLE001
            fail("API 校验", exc)

    def finish() -> None:
        try:
            hk.unregister()
        except Exception:  # noqa: BLE001
            pass
        try:
            win.subtitle.hide_()
            win.panel.close_panel()
            win.close()
        except Exception:  # noqa: BLE001
            pass
        app.quit()

    QTimer.singleShot(60, feed_data)
    QTimer.singleShot(240, check_api)
    QTimer.singleShot(360, do_captures)
    QTimer.singleShot(max(400, ARGS.quit_ms), finish)

    code = app.exec()

    print("\n[结果] 截图目录：" + str(shots_dir))
    print(f"[结果] 模型状态：{model_status()}")
    print(f"[结果] 字体：{getattr(app, '_simul_theme_font', '?')}")
    if FAILURES:
        print("[结果] 失败：", file=sys.stderr)
        for f in FAILURES:
            print("  - " + f, file=sys.stderr)
        return 1
    print("[结果] UI 冒烟测试通过（返回码 0）")
    return 0 if code == 0 else int(code)


if __name__ == "__main__":
    sys.exit(main())
