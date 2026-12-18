"""UI 冒烟测试：构造假控制器，启动主窗口 / 字幕窗 / 屏幕面板并截图。

用法（在 D:\\翻译 下）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 tests\\smoke_ui.py
    .venv\\Scripts\\python.exe -X utf8 tests\\smoke_ui.py --offscreen

截图保存到 ``docs/shots/``：main.png / subtitle.png / screen_panel.png /
desktop.png（真实桌面全屏，仅非 offscreen）/ screen_page.png / settings_page.png。
返回码 0 表示全部 UI 构造与截图成功。

加 ``--docs``（需配合 ``--theme light`` 或 ``--theme dark``）改为生成 README 用的
``docs/img`` 截图：设备名、显卡型号和带用户名的路径会换成通用写法，不抓真实桌面；
浅色写全套（含「模型与存储」卡片的 model_status.png 裁图），深色只写 theme_dark.png。
"""
from __future__ import annotations

import argparse
import os
import shutil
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
        help="截图使用的主题：system / light / dark，或 theme.THEME_CHOICES 里的任一主题 id"
        "（如 shiliu、ziluolan、dongfang、contrast_light、contrast_dark 等）",
    )
    ap.add_argument(
        "--docs",
        action="store_true",
        help="生成 README 用的 docs/img 截图（必须配合 --theme light|dark）："
        "隐去设备名、显卡型号和带用户名的路径，不抓真实桌面；"
        "浅色写全套，深色只写 theme_dark.png",
    )
    args = ap.parse_args()
    if args.docs and args.theme not in ("light", "dark"):
        ap.error("--docs 必须同时指定 --theme light 或 --theme dark")
    return args


ARGS = _parse_args()
if ARGS.offscreen:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QObject, QRect, QTimer, Signal  # noqa: E402
from PySide6.QtGui import QGuiApplication  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.config import AppSettings, model_status  # noqa: E402
from app.models import (  # noqa: E402
    AudioDeviceInfo,
    LiveConfig,
    ScreenConfig,
    ScreenRegion,
    TranslatedLine,
)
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
    level = Signal(float)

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
        # 截图（尤其 --docs 的 README 图）不要带键盘焦点环；真实界面里焦点环是刻意保留的
        if getattr(ARGS, "docs", False):
            focus = app.focusWidget()
            if focus is not None:
                focus.clearFocus()
        app.processEvents()
    pix = widget.grab()
    if pix.isNull():
        raise RuntimeError(f"截图失败（pixmap 为空）：{path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return bool(pix.save(str(path)))


def capture_crop(
    window, widget, path: Path, margin: int = 12, within=None
) -> bool:
    """截取 ``window`` 里 ``widget`` 的矩形（四周留 ``margin`` 像素），1:1 不缩放。

    ``within`` 给出一个容器（如滚动区的 viewport）：裁剪区域必须完整落在它里面，
    否则说明控件被滚动区裁掉了一部分，直接报错而不是存一张缺角的图。
    """
    window.repaint()
    app = QApplication.instance()
    if app is not None:
        app.processEvents()
    pix = window.grab()
    if pix.isNull():
        raise RuntimeError(f"截图失败（pixmap 为空）：{path.name}")
    tl = widget.mapTo(window, widget.rect().topLeft())
    rect = QRect(
        tl.x() - margin,
        tl.y() - margin,
        widget.width() + 2 * margin,
        widget.height() + 2 * margin,
    )
    if not window.rect().contains(rect):
        raise RuntimeError(f"裁剪区域超出窗口：{path.name}")
    if within is not None:
        wt = within.mapTo(window, within.rect().topLeft())
        if not QRect(wt, within.size()).contains(rect):
            raise RuntimeError(f"控件没有完整显示在容器里：{path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    return bool(pix.copy(rect).save(str(path)))


# --docs 用的通用文案：README 截图不能带出截图机器的设备名、显卡型号和用户名
DEMO_DEVICES = [
    AudioDeviceInfo(
        id="demo-loopback", name="扬声器（示例设备）", is_loopback=True, is_default=True
    ),
    AudioDeviceInfo(
        id="demo-mic", name="麦克风（示例设备）", is_loopback=False, is_default=True
    ),
]
DEMO_MODELS_PATH = "%LOCALAPPDATA%\\SimulTranslate\\models"
DEMO_GPU_TEXT = "GPU：DirectML 可用（OCR 加速）"

#: --docs 浅色：shots 里的文件名 -> docs/img 里要写的文件名（README 多处引用同一张图）
DOCS_LIGHT = {
    "main.png": ("main.png", "theme_light.png", "live_speech.png"),
    "subtitle.png": ("subtitle.png", "live_translate.png"),
    "screen_page.png": ("screen_page.png", "screen_translate.png"),
    "models_page.png": ("models_page.png",),
    "screen_panel.png": ("screen_panel.png",),
    "update_banner.png": ("update_banner.png",),
    "settings_bottom.png": ("settings_update.png",),
    "model_status.png": ("model_status.png",),
}
#: --docs 深色：只换主题对比图
DOCS_DARK = {"main.png": ("theme_dark.png",)}


def _sanitize_for_docs(win: MainWindow) -> None:
    """把界面上的本机信息换成通用文案（只在 --docs 时调用）。"""
    # 替换实例方法而不是只填一次：之后任何一次重新枚举都只会拿到示例设备
    win._load_devices = lambda: list(DEMO_DEVICES)  # type: ignore[method-assign]
    win._fill_devices()
    win.model_dir_label.setText(DEMO_MODELS_PATH)
    win.model_path_label.setText(DEMO_MODELS_PATH)
    win.gpu_label.setText(DEMO_GPU_TEXT)


def _check_docs_privacy(win: MainWindow) -> None:
    """--docs 截图前的最后一道检查：路径、设备名、显卡型号都必须是通用文案。"""
    home = str(Path.home()).lower()
    for text in (win.model_dir_label.text(), win.model_path_label.text()):
        if home in text.lower() or "\\users\\" in text.lower():
            raise RuntimeError(f"截图里会带出本机路径：{text}")
    if win.gpu_label.text() != DEMO_GPU_TEXT:
        raise RuntimeError(f"截图里会带出显卡型号：{win.gpu_label.text()}")
    allowed = {dev.label() for dev in DEMO_DEVICES}
    for i in range(win.cb_device.count()):
        if win.cb_device.itemText(i) not in allowed:
            raise RuntimeError(f"截图里会带出真实设备名：{win.cb_device.itemText(i)}")


def _publish_docs(shots_dir: Path) -> None:
    """把 --shots 里的截图按 README 的引用关系复制进 docs/img。"""
    docs_dir = ROOT / "docs" / "img"
    table = DOCS_LIGHT if ARGS.theme == "light" else DOCS_DARK
    for src, names in table.items():
        for name in names:
            shutil.copyfile(shots_dir / src, docs_dir / name)
            print(f"[文档] docs/img/{name}  <- {src}")


def main() -> int:
    shots_dir = Path(ARGS.shots)
    shots_dir.mkdir(parents=True, exist_ok=True)

    app = QApplication(sys.argv[:1])
    theme.apply(app, ARGS.theme)
    print(f"[UI] Python {sys.version.split()[0]} / Qt {QGuiApplication.platformName()}")

    settings = AppSettings()
    # CI 冒烟固定中文界面（与 runner 系统语言无关）；本机 --docs 截图展示默认「跟随系统」
    settings.language = "system" if ARGS.docs else "zh"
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

    if ARGS.docs:
        _sanitize_for_docs(win)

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
            live.level.emit(0.62)  # 输入电平条要有可见填充（README 截图别只剩空轨道）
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
            if ARGS.docs:
                _check_docs_privacy(win)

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
                if ARGS.docs and ARGS.theme == "light":
                    # 「模型与存储」整卡：README 的「本地模型准备状态」用
                    shots.append(("model_status.png", shots_dir / "model_status.png"))
                    capture_crop(
                        win,
                        win._model_labels["asr"].parent(),
                        shots_dir / "model_status.png",
                        within=area.viewport(),
                    )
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

            # 6) 真实桌面全屏（证明置顶覆盖；offscreen / --docs 跳过）
            if not ARGS.offscreen and not ARGS.docs:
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
            if ARGS.docs:
                _publish_docs(shots_dir)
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
