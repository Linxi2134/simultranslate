"""生成 README 的实时字幕演示 GIF（docs/img/demo_live.gif）。

用真实的 ``SubtitleWindow``（当前 Fluent 深色主题）逐帧模拟一次中英同传：
“正在识别”的 partial 逐词长出来 → 整句提交成双语字幕 → 三句字幕依次堆叠。
外层再合成一张 1280×600 的深色渐变底图（应用图标、标题、离线徽标、底部进度条），
让 README 第一屏的演示图跟上 v1.7.2 的 Fluent UI 改版。

用法（在仓库根目录）::

    .venv\\Scripts\\python.exe -X utf8 tools\\make_demo_gif.py
    .venv\\Scripts\\python.exe -X utf8 tools\\make_demo_gif.py --out docs\\img\\demo_live.gif
    .venv\\Scripts\\python.exe -X utf8 tools\\make_demo_gif.py --frames-dir %TEMP%\\demo_gif_frames

只依赖 Pillow、PySide6 与仓库内的 app 模块；不需要模型、不联网、不读写用户设置。
控件用 ``WA_DontShowOnScreen`` 离屏渲染（真实 Windows 平台、真实字体，但不会弹窗），
``QT_QPA_PLATFORM=offscreen`` 也能跑通（那种平台没有 Windows 字体，字形仅供调试）。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageChops, ImageDraw, ImageFilter  # noqa: E402
from PySide6.QtCore import QPointF, QRect, QRectF, Qt  # noqa: E402
from PySide6.QtGui import (  # noqa: E402
    QColor,
    QFont,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication  # noqa: E402

# ---------------------------------------------------------------------------
# 画面常量
# ---------------------------------------------------------------------------
W, H = 1280, 600
CARD_W = 1100  # SubtitleWindow 的逻辑宽度（与最终画面一致）
CARD_BOTTOM = 514  # 字幕卡底边贴在画布的 y 坐标（卡片随内容向上长）
MARGIN_X = 56  # 页眉左右留白
ICON = ROOT / "assets" / "app.png"

#: 三句公开的演示台词（与 tests/smoke_ui.py 的 LIVE_SAMPLES 同源，均为通用示例）。
#: 每条 = (英文原文, 中文译文, [“正在识别”时逐词出现的原文前缀] …)
LINES = [
    (
        "Welcome back to the show, everyone.",
        "欢迎大家回到本期节目。",
        [
            "Welcome",
            "Welcome back",
            "Welcome back to the",
            "Welcome back to the show,",
            "Welcome back to the show, everyone.",
        ],
    ),
    (
        "Today we are talking about on-device speech translation.",
        "今天我们聊的是端侧语音翻译。",
        [
            "Today",
            "Today we are",
            "Today we are talking",
            "Today we are talking about",
            "Today we are talking about on-device",
            "Today we are talking about on-device speech",
            "Today we are talking about on-device speech translation.",
        ],
    ),
    (
        "Everything runs locally on your CPU.",
        "全部推理都在本机 CPU 上完成。",
        [
            "Everything",
            "Everything runs",
            "Everything runs locally",
            "Everything runs locally on your",
            "Everything runs locally on your CPU.",
        ],
    ),
]

#: 各状态的停留毫秒数：开场等待 → 每句的 partial 逐词 + 提交，最后一句兼作结尾停留。
INTRO_MS = 360
PARTIAL_MS = [
    [160, 170, 180, 210, 320],
    [150, 170, 180, 190, 210, 220, 380],
    [160, 170, 190, 200, 340],
]
COMMIT_MS = [440, 460, 1500]  # 最后一条 1.5 s = 终帧停留

# 配色（Fluent 深色主题的近似值；字幕卡本身由真实 theme 渲染，不在这里改色）
C_TEXT = "#F4F7FB"
C_TEXT_SOFT = "#C6D3E4"
C_MUTED = "#8A9AB4"
C_CAPTION = "#8393AC"
C_ACCENT = "#60CDFF"
C_SUCCESS = "#6CCB5F"

STYLE_OPACITY = 0.95
GIF_COLORS = 256

#: 色表里必须保住的“小面积强调色”（离线徽标的绿点 / 淡绿文字 / 绿边）。
#: 这类颜色只有几十到几百个像素，按像素数聚类的 MEDIANCUT 会把它们当噪声丢掉，
#: 所以量化后把这几个颜色显式塞进未使用的调色板槽位。
_ANCHOR_COLORS = ((108, 203, 95), (201, 235, 203), (57, 107, 92), (49, 93, 93))


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _qimage_to_pil(image: QImage) -> Image.Image:
    """QImage → PIL RGBA（走内存，不落盘）。"""
    image = image.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = image.width(), image.height()
    ptr = image.constBits()
    data = bytes(ptr)
    pil = Image.frombuffer("RGBA", (w, h), data, "raw", "RGBA", image.bytesPerLine(), 1)
    return pil.copy()


def _pixmap_to_pil(pixmap: QPixmap) -> Image.Image:
    return _qimage_to_pil(pixmap.toImage())


def _font(
    px: int,
    weight: QFont.Weight = QFont.Weight.Normal,
    letter_spacing: float = 0.0,
    family: str | None = None,
) -> QFont:
    f = QFont(family or _ui_font_family())
    f.setPixelSize(px)
    f.setWeight(weight)
    if letter_spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, letter_spacing)
    return f


def _ui_font_family() -> str:
    from app.ui import theme

    return theme.font_family()


def _text(
    p: QPainter,
    x: float,
    y: float,
    text: str,
    font: QFont,
    color: str,
    align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
) -> float:
    """在竖向居中的矩形里画一行字，返回字宽。"""
    fm = QFontMetricsF(font)
    tw = fm.horizontalAdvance(text)
    p.setFont(font)
    p.setPen(QColor(color))
    rect = QRectF(x, y, tw + 8, 30)
    p.drawText(rect, int(align | Qt.AlignmentFlag.AlignVCenter), text)
    return tw


# ---------------------------------------------------------------------------
# 背景（静态部分）：深色渐变 + 柔光 + 点阵 + 页眉 + 说明小字
# ---------------------------------------------------------------------------
def _radial(p: QPainter, cx: float, cy: float, radius: float, r: int, g: int, b: int, alpha: int) -> None:
    grad = QRadialGradient(QPointF(cx, cy), radius)
    core = QColor(r, g, b, alpha)
    edge = QColor(r, g, b, 0)
    grad.setColorAt(0.0, core)
    grad.setColorAt(0.55, QColor(r, g, b, int(alpha * 0.42)))
    grad.setColorAt(1.0, edge)
    p.fillRect(QRectF(0, 0, W, H), grad)


def _build_background() -> Image.Image:
    from app.ui import theme

    img = QImage(W, H, QImage.Format.Format_RGBA8888)
    img.fill(QColor("#0B101C"))
    p = QPainter(img)
    p.setRenderHints(
        QPainter.RenderHint.Antialiasing
        | QPainter.RenderHint.TextAntialiasing
        | QPainter.RenderHint.SmoothPixmapTransform
    )

    # 主渐变：左上近黑蓝 → 右下墨蓝
    grad = QLinearGradient(0, 0, W, H)
    grad.setColorAt(0.0, QColor("#0A0F1B"))
    grad.setColorAt(0.50, QColor("#101A2D"))
    grad.setColorAt(1.0, QColor("#1C2A47"))
    p.fillRect(QRectF(0, 0, W, H), grad)

    # 柔光：右上冷蓝、左下靛紫、底部字幕区一圈淡青
    _radial(p, 1030, -40, 560, 56, 136, 255, 58)
    _radial(p, 70, 660, 560, 112, 78, 236, 42)
    _radial(p, 640, 470, 560, 44, 162, 220, 26)

    # 细点阵：给大面积暗部一点质感（间距大、对比低，不抢字幕）
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(255, 255, 255, 9))
    for y in range(26, H - 10, 34):
        for x in range(26, W - 10, 34):
            p.drawEllipse(QPointF(x, y), 1.05, 1.05)

    # 右上角几圈很淡的信号弧线（“实时”的视觉暗示）
    for rr, aa in ((250, 24), (318, 15), (386, 8)):
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(96, 205, 255, aa), 1.0))
        p.drawEllipse(QPointF(1148, -24), float(rr), float(rr))
    # ---- 页眉：图标 + 标题 + 副标题 + 在线/离线徽标 ----
    icon = QPixmap(str(ICON))
    if not icon.isNull():
        p.drawPixmap(QRectF(MARGIN_X, 36, 28, 28), icon, QRectF(icon.rect()))
    else:  # 图标缺失时退而求其次：画一个主色圆角小方块
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(C_ACCENT))
        p.drawRoundedRect(QRectF(MARGIN_X, 36, 28, 28), 7, 7)

    title_y = 32
    x = MARGIN_X + 28 + 12
    title_font = _font(25, QFont.Weight.DemiBold, 0.3)
    name_font = _font(25, QFont.Weight.DemiBold, 0.3)
    x += _text(p, x, title_y, "同传小译", name_font, C_TEXT)
    sep_font = _font(22, QFont.Weight.Normal, 0.0)
    x += _text(p, x + 2, title_y + 1, " · ", sep_font, "#5E6F8A")
    x += _text(p, x, title_y, "实时同传", title_font, C_TEXT_SOFT)

    _text(
        p,
        MARGIN_X + 40,
        64,
        "悬浮双语字幕 · 覆盖任意窗口 · 不抢焦点",
        _font(13, QFont.Weight.Normal, 0.35),
        C_MUTED,
    )

    # 徽标：绿色圆点 + 「本地离线 · 实时字幕」，右对齐到 MARGIN_X
    chip_font = _font(13, QFont.Weight.Medium, 0.2)
    chip_text = "本地离线 · 实时字幕"
    chip_tw = QFontMetricsF(chip_font).horizontalAdvance(chip_text)
    dot_d, dot_gap, pad_x, chip_h = 7.0, 9.0, 16.0, 32.0
    chip_w = pad_x * 2 + dot_d + dot_gap + chip_tw
    chip_x = W - MARGIN_X - chip_w
    chip_y = 50 - chip_h / 2
    p.setPen(QPen(QColor(108, 203, 95, 88), 1.0))
    p.setBrush(QColor(108, 203, 95, 20))
    p.drawRoundedRect(QRectF(chip_x + 0.5, chip_y + 0.5, chip_w - 1, chip_h - 1), chip_h / 2, chip_h / 2)
    dot_cx, dot_cy = chip_x + pad_x + dot_d / 2, 50.0
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(108, 203, 95, 54))
    p.drawEllipse(QPointF(dot_cx, dot_cy), 6.5, 6.5)
    p.setBrush(QColor(C_SUCCESS))
    p.drawEllipse(QPointF(dot_cx, dot_cy), 3.4, 3.4)
    p.setFont(chip_font)
    p.setPen(QColor("#C9EBCB"))
    p.drawText(
        QRectF(dot_cx + dot_d / 2 + dot_gap, chip_y, chip_tw + 6, chip_h),
        int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
        chip_text,
    )

    # 页眉下的一条渐隐发丝线
    hair = QLinearGradient(MARGIN_X, 0, W - MARGIN_X, 0)
    hair.setColorAt(0.0, QColor(255, 255, 255, 34))
    hair.setColorAt(0.65, QColor(255, 255, 255, 14))
    hair.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.fillRect(QRectF(MARGIN_X, 101, W - MARGIN_X * 2, 1), hair)

    # 底部小字：示例字幕声明（放在进度条下方，弱化处理）
    cap_font = _font(12, QFont.Weight.Normal, 0.5)
    cap = "示例字幕 · 非真实会议内容"
    p.setFont(cap_font)
    p.setPen(QColor(C_CAPTION))
    p.drawText(QRectF(0, 559, W, 26), int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter), cap)

    p.end()
    return _qimage_to_pil(img)


# ---------------------------------------------------------------------------
# 真实 SubtitleWindow 抓帧
# ---------------------------------------------------------------------------
class _VirtualScreen:
    """给抓帧用的固定“屏幕”尺寸。

    SubtitleWindow 会按当前屏幕可用宽度限制卡片宽度：真实桌面 1920 宽没问题，
    offscreen 平台默认只有 800 宽，会把 1100 的卡片压成 736。这里统一提供
    1920×1200 的虚拟屏幕，真实平台与 offscreen 抓到的卡片尺寸就一致了。
    """

    @staticmethod
    def availableGeometry() -> QRect:
        return QRect(0, 0, 1920, 1200)


def _pump(app: QApplication, rounds: int = 8) -> None:
    """把 QTimer.singleShot(0) 的延迟重排和布局都跑干净。"""
    for _ in range(rounds):
        app.processEvents()


def _capture_grab(sub, app: QApplication) -> Image.Image:
    _pump(app)
    pm = sub.grab()
    if pm.isNull():
        raise RuntimeError("SubtitleWindow.grab() 返回空图")
    pil = _pixmap_to_pil(pm)
    if pil.width != CARD_W:
        raise RuntimeError(f"字幕卡宽 {pil.width}，预期 {CARD_W}；请确认没有被屏幕尺寸限制")
    return pil


def _capture_states() -> list[tuple[str, Image.Image, int]]:
    """按时间顺序生成 (状态名, 字幕卡 RGBA, 停留毫秒)。"""
    from app.ui import theme
    from app.ui.subtitle_window import SubtitleWindow

    app = QApplication.instance() or QApplication(sys.argv[:1])
    theme.apply(app, "dark")

    sub = SubtitleWindow()
    # 不真正显示到桌面：控件仍按 visible 状态完成布局/绘制，grab() 照常可用。
    sub.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    # 固定虚拟屏幕（见 _VirtualScreen 注释），并让真实桌面上的弹窗位置无关紧要。
    sub._screen = lambda: _VirtualScreen()  # noqa: SLF001 - 仅用于离屏抓帧
    sub.apply_style(
        font_size=32,
        opacity=STYLE_OPACITY,
        position="bottom",
        show_original=True,
        max_lines=3,
        idle_hide_s=0.0,
        width=CARD_W,
    )
    sub.show_()
    _pump(app)

    states: list[tuple[str, Image.Image, int]] = []

    states.append(("等待语音", _capture_grab(sub, app), INTRO_MS))

    for si, (src, dst, partials) in enumerate(LINES):
        for pi, prefix in enumerate(partials):
            sub.set_partial(prefix)
            states.append((f"S{si + 1} 识别「{prefix}」", _capture_grab(sub, app), PARTIAL_MS[si][pi]))
        sub.add_line(src, dst)
        sub.set_partial("")
        states.append((f"S{si + 1} 提交", _capture_grab(sub, app), COMMIT_MS[si]))

    sub.hide_()
    _pump(app, 2)
    sub.deleteLater()
    _pump(app, 2)
    return states


# ---------------------------------------------------------------------------
# 合成：阴影 / 柔光 → 贴字幕卡 → 底部进度条
# ---------------------------------------------------------------------------
def _card_shadow_glow(alpha: Image.Image) -> tuple[Image.Image, Image.Image, int]:
    """由字幕卡 alpha 生成 (柔光层, 投影层, 外扩 pad)，偏移量在合成时再加。"""
    pad = 72
    canvas = Image.new("L", (alpha.width + pad * 2, alpha.height + pad * 2), 0)
    canvas.paste(alpha, (pad, pad))
    # 柔光：大半径模糊 + 冷蓝色；投影：中等模糊 + 近黑
    glow = canvas.filter(ImageFilter.GaussianBlur(28)).point(lambda a: int(a * 0.30))
    glow_layer = Image.new("RGBA", glow.size, (56, 150, 255, 0))
    glow_layer.putalpha(glow)
    shadow = ImageChops.lighter(
        canvas.filter(ImageFilter.GaussianBlur(18)).point(lambda a: int(a * 0.78)),
        canvas.filter(ImageFilter.GaussianBlur(5)).point(lambda a: int(a * 0.48)),
    )
    shadow_layer = Image.new("RGBA", shadow.size, (2, 5, 13, 0))
    shadow_layer.putalpha(shadow)
    return glow_layer, shadow_layer, pad


def _compose_frame(bg: Image.Image, grab: Image.Image, progress: float, shadow_cache: dict) -> Image.Image:
    base = bg.copy()
    x = (W - grab.width) // 2
    y = CARD_BOTTOM - grab.height

    # 让抓到的卡片也带上真实窗口的 windowOpacity（grab 本身不含窗口透明度）
    alpha = grab.getchannel("A")
    if STYLE_OPACITY < 0.999:
        alpha = alpha.point(lambda a: int(a * STYLE_OPACITY))
        grab = grab.copy()
        grab.putalpha(alpha)

    key = (grab.width, grab.height)
    if key not in shadow_cache:
        shadow_cache[key] = _card_shadow_glow(grab.getchannel("A"))
    glow_layer, shadow_layer, pad = shadow_cache[key]
    # 先铺冷色柔光（略向外扩），再压两层黑影，最后贴卡片
    base.alpha_composite(glow_layer, (x - pad, y - pad))
    base.alpha_composite(shadow_layer, (x - pad, y + 8 - pad))
    base.alpha_composite(grab, (x, y))

    # 先转 RGB 再画半透明进度条：ImageDraw 在 RGBA 图上不会做 alpha 混合，
    # 在 RGB 图上传 "RGBA" 模式才会把轨道色正确混进背景。
    out = base.convert("RGB")
    _draw_timeline(out, progress)
    return out


def _draw_timeline(frame: Image.Image, progress: float) -> None:
    """底部细进度条：轨道 + 已播放段 + 发光圆点（无文字，纯装饰）。"""
    d = ImageDraw.Draw(frame, "RGBA")
    x0, x1, y = 88, W - 88, 547
    d.rounded_rectangle((x0, y, x1, y + 4), radius=2, fill=(255, 255, 255, 20))
    progress = max(0.0, min(1.0, progress))
    end = x0 + int(round((x1 - x0) * progress))
    if end > x0 + 3:
        d.rounded_rectangle((x0, y, end, y + 4), radius=2, fill=(116, 213, 255, 235))
    cy = y + 2.0
    for r, a in ((9.0, 22), (5.5, 52), (3.2, 255)):
        d.ellipse((end - r, cy - r, end + r, cy + r), fill=(126, 224, 255, a))
    d.ellipse((end - 1.5, cy - 1.5, end + 1.5, cy + 1.5), fill=(240, 251, 255, 255))


# ---------------------------------------------------------------------------
# 量化 + 存 GIF
# ---------------------------------------------------------------------------
def _to_gif_frames(frames: list[Image.Image], colors: int) -> list[Image.Image]:
    """用一张由代表帧拼成的样本图求全局调色板，再统一映射，避免逐帧闪色。"""
    n = len(frames)
    picks = sorted({round(i * (n - 1) / 5) for i in range(6)} | {0, n - 1})
    sheet = Image.new("RGB", (W, H * len(picks)))
    for k, i in enumerate(picks):
        sheet.paste(frames[i].convert("RGB"), (0, k * H))
    # 用全分辨率样本 + MEDIANCUT：渐变和抗锯齿文字的过渡最平滑（MAXCOVERAGE 会把
    # 暗部渐变切成一块块色带）。少量强调色随后单独塞进色表，见 _seed_palette。
    pal = sheet.quantize(colors=colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    pal = _seed_palette(pal, sheet)
    # 背景渐变用 Floyd–Steinberg 抖动消除色带，但图标 / 标题 / 字幕卡 / 页脚这些
    # 有文字和细线的地方不抖动（抖动会把 28px 图标和抗锯齿字边打毛）。用一张矩形
    # 蒙版把“不抖动”的索引图盖回去：两种量化共用同一张调色板，索引可以直接拼。
    clean_mask = Image.new("L", (W, H), 0)  # 255 → 用不抖动版本，0 → 用抖动版本
    md = ImageDraw.Draw(clean_mask)
    md.rectangle((0, 0, W, 105), fill=255)  # 页眉（图标、标题、徽标）
    md.rectangle((0, 534, W, H), fill=255)  # 进度条 + 说明小字
    quant: list[Image.Image] = []
    for f in frames:
        rgb = f.convert("RGB")
        q_clean = rgb.quantize(palette=pal, dither=Image.Dither.NONE)
        q_dither = rgb.quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG)
        quant.append(Image.composite(q_clean, q_dither, clean_mask))
    return quant


def _seed_palette(pal: Image.Image, sheet: Image.Image) -> Image.Image:
    """把 _ANCHOR_COLORS 里的强调色写进调色板最冷门的槽位。"""
    flat = list(pal.getpalette() or [])
    if len(flat) < 768:
        flat += [0] * (768 - len(flat))
    flat = flat[:768]
    entries = [tuple(flat[i * 3 : i * 3 + 3]) for i in range(256)]

    def dist2(a, b):
        return sum((x - y) ** 2 for x, y in zip(a, b))

    try:
        mapped = sheet.quantize(palette=pal, dither=Image.Dither.NONE)
        hist = list(mapped.histogram())[:256]
    except Exception:  # noqa: BLE001 - 统计失败就不替换，退化为普通 MEDIANCUT
        return pal

    replaced: set[int] = set()
    for anchor in _ANCHOR_COLORS:
        if min(dist2(anchor, e) for e in entries) <= 16**2:
            continue
        # 只动样本里几乎没被用到的槽位，避免影响大面积渐变
        j = min((k for k in range(256) if k not in replaced), key=lambda k: hist[k])
        if hist[j] > 8000:
            break
        entries[j] = anchor
        replaced.add(j)
        hist[j] = 10**9

    pal.putpalette([c for e in entries for c in e])
    return pal


def _save_gif(path: Path, gif_frames: list[Image.Image], durations: list[int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    first, *rest = gif_frames
    # disposal=1：每帧是一个完整画布，Pillow 只把变化区域作为差分帧写出，
    # 不透明帧逐帧覆盖，不会有半透明残影/拖尾。
    first.save(
        path,
        format="GIF",
        save_all=True,
        append_images=rest,
        duration=durations,
        loop=0,
        optimize=True,
        disposal=1,
    )


def _verify_gif(path: Path, expected_durations: list[int]) -> str:
    """重新打开 GIF：逐帧真正解码一遍，并核对帧数 / 时长 / 尺寸。"""
    with Image.open(path) as im:
        n = getattr(im, "n_frames", 1)
        size = im.size
        total = 0
        durs: list[int] = []
        for i in range(n):
            im.seek(i)
            im.load()  # 真正解码这一帧，能发现截断或损坏
            durs.append(int(im.info.get("duration", 0)))
            total += int(im.info.get("duration", 0))
        assert size == (W, H), f"GIF 尺寸 {size}，预期 {(W, H)}"
        assert n == len(expected_durations), f"GIF 帧数 {n}，预期 {len(expected_durations)}"
        # Pillow 保存时会把相同帧合并时长，或把时长按 10ms 取整
        assert abs(total - sum(expected_durations)) <= max(30, n * 10), (
            f"GIF 总时长 {total}ms，预期 {sum(expected_durations)}ms"
        )
        assert all(d > 0 for d in durs), f"存在零时长帧：{durs}"
    return f"GIF 校验通过：{size[0]}×{size[1]}，{n} 帧，{total} ms，{path.stat().st_size / 1024:.0f} KB"


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="生成 docs/img/demo_live.gif（实时字幕演示）")
    ap.add_argument(
        "--out",
        default=str(ROOT / "docs" / "img" / "demo_live.gif"),
        help="输出 GIF 路径（默认 docs/img/demo_live.gif）",
    )
    ap.add_argument("--frames-dir", default=None, help="把合成的每一帧 PNG 也导出到这个目录，便于逐帧检查")
    ap.add_argument(
        "--colors", type=int, default=GIF_COLORS, help=f"GIF 全局调色板颜色数（默认 {GIF_COLORS}，上限 256）"
    )
    args = ap.parse_args(argv)

    # 固定 1x 比例：grab 出来的像素 = 逻辑尺寸，避免高 DPI 机器上抓成 1.25 倍。
    os.environ.setdefault("QT_SCALE_FACTOR", "1")

    t0 = time.perf_counter()

    states = _capture_states()
    durations = [ms for _, _, ms in states]
    total_ms = sum(durations)

    bg = _build_background()
    shadow_cache: dict = {}
    frames: list[Image.Image] = []
    elapsed = 0
    for _label, grab, ms in states:
        elapsed += ms
        progress = elapsed / total_ms
        frames.append(_compose_frame(bg, grab, progress, shadow_cache))

    if args.frames_dir:
        fd = Path(args.frames_dir)
        fd.mkdir(parents=True, exist_ok=True)
        for i, (lab, _, ms) in enumerate(states):
            frames[i].save(fd / f"frame_{i:02d}_{ms:04d}ms.png")
        print(f"帧 PNG 已导出到 {fd}（{len(frames)} 张）")

    out = Path(args.out).expanduser().resolve()
    colors = max(32, min(256, int(args.colors)))
    gif_frames = _to_gif_frames(frames, colors)
    _save_gif(out, gif_frames, durations)
    message = _verify_gif(out, durations)

    print(f"字幕卡状态：{len(states)} 个；字幕卡宽度：{CARD_W}px；画布：{W}×{H}；总时长：{total_ms} ms")
    for i, (lab, grab, ms) in enumerate(states):
        print(f"  [{i:02d}] {ms:4d} ms  {grab.width}×{grab.height}  {lab}")
    print(message)
    print(f"输出：{out}")
    print(f"耗时：{time.perf_counter() - t0:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
