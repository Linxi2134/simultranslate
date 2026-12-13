"""屏幕截图与区域工具：物理像素坐标（mss 直接可用）+ dpr 换算。

关键约定
--------
* :class:`app.models.ScreenRegion` 的 ``left/top/width/height`` 一律是 **虚拟桌面的物理像素**
  （mss 的坐标系），``dpr`` 是该屏的物理/逻辑缩放比，仅用于 Qt 逻辑坐标换算。
* :func:`grab` 返回 ``np.uint8`` RGB 数组 ``(h, w, 3)``，物理像素，与
  :class:`app.engine.ocr.OcrEngine` 的输入约定一致。
* mss 实例 **不跨线程共享**：内部用 ``threading.local()`` 每线程一个。
* Windows 坐标相关 API 在 DPI 不感知的进程里会返回"逻辑化"的假坐标，所以模块导入时
  尽量把进程切成 per-monitor DPI aware；:func:`ensure_dpi_awareness` 可显式调用
  （最好在 QApplication 创建之前）。
"""
from __future__ import annotations

import ctypes
import sys
import threading
from typing import Any

import numpy as np

from app.models import ScreenRegion

__all__ = [
    "grab",
    "screens",
    "virtual_screen",
    "primary_screen",
    "ensure_dpi_awareness",
    "region_from_logical_rect",
    "screen_scale",
    "close_thread_grabber",
]

_IS_WIN = sys.platform == "win32"
_user32 = ctypes.WinDLL("user32", use_last_error=True) if _IS_WIN else None
_shcore = None
if _IS_WIN:
    try:
        _shcore = ctypes.WinDLL("shcore", use_last_error=True)
    except OSError:  # pragma: no cover - 老系统没有 shcore.dll
        _shcore = None

_MDT_EFFECTIVE_DPI = 0
_MONITORINFOF_PRIMARY = 1
_tls = threading.local()


# --------------------------------------------------------------------------------------
# DPI 感知
# --------------------------------------------------------------------------------------
def ensure_dpi_awareness() -> bool:
    """尽量把当前进程设为 per-monitor DPI aware。

    返回 True 表示已是 per-monitor 感知（此时 Win32/mss 的坐标才是真物理像素）。
    进程已经创建过窗口/设置过感知级别时系统会拒绝，函数静默返回当前状态。
    """
    if not _IS_WIN:
        return False
    try:
        # PER_MONITOR_AWARE_V2 = -4
        ctx = ctypes.c_void_p(-4)
        if _user32.SetProcessDpiAwarenessContext(ctx):
            return True
    except Exception:
        pass
    try:
        if _shcore is not None and _shcore.SetProcessDpiAwareness(2) == 0:
            return True
    except Exception:
        pass
    try:
        if _user32.SetProcessDPIAware():
            return True
    except Exception:
        pass
    return _is_per_monitor_aware()


def _is_per_monitor_aware() -> bool:
    if not _IS_WIN:
        return False
    try:
        value = ctypes.c_int(0)
        if _shcore is not None and _shcore.GetProcessDpiAwareness(None, ctypes.byref(value)) == 0:
            return value.value >= 2  # 2 = PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        pass
    return False


# --------------------------------------------------------------------------------------
# Win32 显示器枚举（物理像素 + 每个屏的 dpi）
# --------------------------------------------------------------------------------------
class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", ctypes.c_ulong),
        ("szDevice", ctypes.c_wchar * 32),
    ]


_MONITORENUMPROC = (
    ctypes.WINFUNCTYPE(
        ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.POINTER(_RECT), ctypes.c_double
    )
    if _IS_WIN
    else None
)


def _dpi_for_monitor(hmonitor: int) -> float:
    if _shcore is not None:
        try:
            dx = ctypes.c_uint(96)
            dy = ctypes.c_uint(96)
            if _shcore.GetDpiForMonitor(hmonitor, _MDT_EFFECTIVE_DPI, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                if dx.value > 0:
                    return round(dx.value / 96.0, 4)
        except Exception:
            pass
    if _user32 is not None:
        try:
            dpi = _user32.GetDpiForWindow(_user32.GetDesktopWindow())
            if dpi and dpi > 0:
                return round(dpi / 96.0, 4)
        except Exception:
            pass
    return 1.0


def _win_monitors() -> list[dict[str, Any]]:
    """``EnumDisplayMonitors`` → 每屏 {left, top, width, height, dpr, name, is_primary}。"""
    if not _IS_WIN:
        return []
    found: list[dict[str, Any]] = []

    def _cb(hmonitor, hdc, lprc, data):  # noqa: ANN001
        info = _MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
        if not _user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            return 1
        rc = info.rcMonitor
        name = (info.szDevice or "").strip()
        found.append(
            {
                "left": int(rc.left),
                "top": int(rc.top),
                "width": int(rc.right - rc.left),
                "height": int(rc.bottom - rc.top),
                "dpr": _dpi_for_monitor(hmonitor),
                "name": name,
                "is_primary": bool(info.dwFlags & _MONITORINFOF_PRIMARY),
            }
        )
        return 1

    try:
        _user32.EnumDisplayMonitors(0, None, _MONITORENUMPROC(_cb), 0)
    except Exception:
        return found
    return found


# --------------------------------------------------------------------------------------
# mss 截图器（每线程独立）
# --------------------------------------------------------------------------------------
def _mss_module():
    import mss

    return mss


def _thread_grabber():
    """当前线程的 mss 实例（mss 的 GDI 句柄不能跨线程用）。"""
    grabber = getattr(_tls, "grabber", None)
    if grabber is None:
        mss = _mss_module()
        factory = getattr(mss, "MSS", None) or mss.mss  # mss>=10 弃用 mss.mss()
        grabber = factory()
        _tls.grabber = grabber
    return grabber


def close_thread_grabber() -> None:
    """释放当前线程的 mss 实例。"""
    grabber = getattr(_tls, "grabber", None)
    if grabber is not None:
        try:
            grabber.close()
        except Exception:
            pass
        _tls.grabber = None


def _mss_monitors() -> list[dict[str, Any]]:
    try:
        grabber = _thread_grabber()
        raw = list(grabber.monitors)
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    # monitors[0] 是所有屏的并集，1..n 才是单屏
    for mon in raw[1:]:
        out.append(
            {
                "left": int(mon["left"]),
                "top": int(mon["top"]),
                "width": int(mon["width"]),
                "height": int(mon["height"]),
                "dpr": 1.0,
                "name": str(mon.get("name") or ""),
                "is_primary": bool(mon.get("is_primary")),
            }
        )
    return out


# --------------------------------------------------------------------------------------
# 公共 API
# --------------------------------------------------------------------------------------
def screens() -> list[ScreenRegion]:
    """每个物理屏幕一个 ScreenRegion（物理像素 + dpr + screen_name），主屏排第一。"""
    monitors = _win_monitors()
    if monitors:
        # Win32 的 dpr 可信；顺序：主屏优先，其余按 (left, top)
        monitors.sort(key=lambda m: (0 if m["is_primary"] else 1, m["left"], m["top"]))
        return [
            ScreenRegion(
                left=m["left"],
                top=m["top"],
                width=m["width"],
                height=m["height"],
                dpr=float(m["dpr"]) or 1.0,
                screen_name=m["name"] or f"monitor{m['left']}x{m['top']}",
            )
            for m in monitors
        ]

    fallback = _mss_monitors()
    if fallback:
        return [
            ScreenRegion(
                left=m["left"],
                top=m["top"],
                width=m["width"],
                height=m["height"],
                dpr=1.0,  # Win32 不可用时退化为逻辑=物理；Qt 路径见 _qt_screens_as_regions
                screen_name=m["name"] or f"monitor{idx}",
            )
            for idx, m in enumerate(fallback)
        ]

    return _qt_screens_as_regions()


def primary_screen() -> ScreenRegion:
    """主屏（``screens()`` 已把主屏排第一，多屏时这点很重要）。"""
    monitors = _win_monitors()
    for m in monitors:
        if m["is_primary"]:
            return ScreenRegion(
                m["left"], m["top"], m["width"], m["height"],
                float(m["dpr"]) or 1.0, m["name"] or "monitor",
            )
    all_screens = screens()
    if not all_screens:
        raise RuntimeError("没有可用的显示器")
    return all_screens[0]


def virtual_screen() -> ScreenRegion:
    """所有屏合并成的虚拟桌面矩形（物理像素）。dpr 取主屏。"""
    if _IS_WIN:
        try:
            x = _user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
            y = _user32.GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
            w = _user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
            h = _user32.GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
            if w > 0 and h > 0:
                dpr = _primary_dpr()
                return ScreenRegion(x, y, w, h, dpr, "virtual")
        except Exception:
            pass
    all_screens = screens()
    if not all_screens:
        raise RuntimeError("没有可用的显示器")
    left = min(s.left for s in all_screens)
    top = min(s.top for s in all_screens)
    right = max(s.left + s.width for s in all_screens)
    bottom = max(s.top + s.height for s in all_screens)
    return ScreenRegion(left, top, right - left, bottom - top, all_screens[0].dpr, "virtual")


def _primary_dpr() -> float:
    monitors = _win_monitors()
    for m in monitors:
        if m["is_primary"]:
            return float(m["dpr"]) or 1.0
    return monitors[0]["dpr"] if monitors else 1.0


def grab(region: ScreenRegion) -> np.ndarray:
    """截取物理像素区域，返回 RGB ``uint8`` ``(h, w, 3)``。

    尺寸为 0 抛 ValueError；完全取不到（例如整块在虚拟桌面外）抛 RuntimeError。
    部分越界时 mss 会把越界部分填黑但 **不改变尺寸**，返回数组尺寸恒等于 region，
    因此 OCR 得到的 box 加上 ``region.left/top`` 就是虚拟桌面的物理坐标。
    """
    if not isinstance(region, ScreenRegion):
        raise TypeError(f"region 必须是 ScreenRegion，收到 {type(region)!r}")
    width = int(region.width)
    height = int(region.height)
    if width <= 0 or height <= 0:
        raise ValueError(f"区域尺寸非法: {width}x{height}")

    bbox = {
        "left": int(region.left),
        "top": int(region.top),
        "width": width,
        "height": height,
    }
    grabber = _thread_grabber()
    try:
        shot = grabber.grab(bbox)
    except Exception as exc:  # mss.ScreenShotError 等
        raise RuntimeError(f"截图失败 region={region.as_tuple()}: {exc}") from exc

    raw = shot.rgb  # bytes, RGB 顺序
    arr = np.frombuffer(raw, dtype=np.uint8).reshape(shot.height, shot.width, 3)
    if shot.width != width or shot.height != height:
        # 理论上不会发生；发生了就说明越界裁剪，交给调用方判断
        raise RuntimeError(
            f"截图尺寸不符: 期望 {width}x{height}，实际 {shot.width}x{shot.height}"
        )
    return np.array(arr, dtype=np.uint8, copy=True)


# --------------------------------------------------------------------------------------
# Qt 逻辑坐标 ↔ 物理像素
# --------------------------------------------------------------------------------------
def _qt_screens():
    """(QScreen 列表) —— 没有 Qt / 没有 QGuiApplication 时返回 []。"""
    try:
        from PySide6.QtGui import QGuiApplication
    except Exception:
        return []
    app = QGuiApplication.instance()
    if app is None:
        return []
    try:
        return list(app.screens())
    except Exception:
        return []


def _match_monitor(qscreen, monitors: list[dict[str, Any]]) -> dict[str, Any] | None:
    """把 QScreen 和 Win32 显示器配对。

    两块尺寸相同的显示器时只按尺寸打分会把副屏的 QScreen 配到主屏（区域就会
    从错误的屏幕截图），所以先按**布局顺序**配对：Qt 屏按 ``geometry().x()/y()``
    排序、Win32 显示器按 ``(left, top)`` 排序，数量相等且该候选的尺寸误差在
    容忍度内就直接采用；否则退回按尺寸误差最小的候选。
    """
    if not monitors:
        return None
    try:
        geo = qscreen.geometry()
        qt_dpr = float(qscreen.devicePixelRatio() or 1.0)
    except Exception:
        return None

    def _size_err(m: dict[str, Any]) -> float:
        return abs(geo.width() * m["dpr"] - m["width"]) + abs(geo.height() * m["dpr"] - m["height"])

    def _tolerance() -> float:
        # 尺寸误差容忍：±8px 以内认为是同一块屏
        return 8 + 2 * max(1.0, qt_dpr)

    # 1) 布局顺序配对（能区分尺寸相同的多个屏）
    qt_screens = _qt_screens()
    try:
        qt_sorted = sorted(qt_screens, key=lambda s: (s.geometry().x(), s.geometry().y()))
        idx = qt_sorted.index(qscreen)
    except Exception:
        qt_sorted, idx = [], -1
    if idx >= 0 and len(qt_sorted) == len(monitors):
        mon = sorted(monitors, key=lambda m: (m["left"], m["top"]))[idx]
        if _size_err(mon) <= _tolerance():
            return mon

    # 2) 退路：按尺寸误差打分
    best: tuple[float, dict[str, Any]] | None = None
    for m in monitors:
        score = _size_err(m)
        if best is None or score < best[0]:
            best = (score, m)
    if best is None:
        return None
    if best[0] <= _tolerance():
        return best[1]
    # 退路：按数量一致时用顺序配对（Qt 与 mss/Win32 的顺序通常一致）
    if len(qt_screens) == len(monitors):
        try:
            return monitors[qt_screens.index(qscreen)]
        except ValueError:
            return None
    return None


def screen_scale(qscreen=None) -> float:
    """某个 QScreen（默认主屏）的逻辑 → 物理缩放比（≈ dpr）。

    用 `物理宽 / 逻辑宽` 计算而不是直接用 dpr：Windows 的 125%/150% 等缩放下
    Qt 逻辑尺寸可能做过取整，这个比值与实际像素映射更吻合。
    """
    if qscreen is None:
        qt = _qt_screens()
        if not qt:
            return 1.0
        from PySide6.QtGui import QGuiApplication

        qscreen = QGuiApplication.primaryScreen() or qt[0]
    monitors = _win_monitors()
    mon = _match_monitor(qscreen, monitors)
    if mon is None:
        try:
            return float(qscreen.devicePixelRatio() or 1.0)
        except Exception:
            return 1.0
    try:
        geo = qscreen.geometry()
    except Exception:
        return float(mon["dpr"]) or 1.0
    if geo.width() > 0 and geo.height() > 0:
        sx = mon["width"] / geo.width()
        sy = mon["height"] / geo.height()
        return float((sx + sy) / 2.0)
    return float(mon["dpr"]) or 1.0


def region_from_logical_rect(
    x: float, y: float, w: float, h: float, qscreen=None
) -> ScreenRegion | None:
    """Qt **逻辑**坐标矩形 → 物理像素 :class:`ScreenRegion`。

    逐屏换算：先选与矩形相交面积最大的 QScreen（未指定时），再用该屏自己的
    ``物理矩形 / 逻辑矩形`` 做 平移+缩放（屏幕原点不能简单乘 dpr），最后裁剪到该屏范围。
    """
    rect = _normalize_rect(x, y, w, h)
    if rect is None:
        return None
    rx, ry, rw, rh = rect

    qt = _qt_screens()
    target = qscreen if qscreen is not None else _best_qscreen(rx, ry, rw, rh, qt)
    if target is None:
        # 没有 Qt 时退回：把逻辑坐标当物理坐标（dpr=1 的环境等价）
        return ScreenRegion(int(round(rx)), int(round(ry)), int(round(rw)), int(round(rh)), 1.0, "")

    monitors = _win_monitors()
    mon = _match_monitor(target, monitors)
    try:
        geo = target.geometry()
        name = target.name()
    except Exception:
        geo, name = None, ""
    if mon is None or geo is None:
        scale = float(getattr(target, "devicePixelRatio", lambda: 1.0)() or 1.0)
        return ScreenRegion(
            int(round(rx * scale)),
            int(round(ry * scale)),
            max(1, int(round(rw * scale))),
            max(1, int(round(rh * scale))),
            scale,
            name,
        )

    scale_x = mon["width"] / geo.width() if geo.width() else (mon["dpr"] or 1.0)
    scale_y = mon["height"] / geo.height() if geo.height() else (mon["dpr"] or 1.0)

    phys_x = mon["left"] + (rx - geo.x()) * scale_x
    phys_y = mon["top"] + (ry - geo.y()) * scale_y
    phys_w = rw * scale_x
    phys_h = rh * scale_y

    # 裁剪到该屏的物理范围（跨屏框选时以所在屏为准）
    x1 = max(mon["left"], min(phys_x, mon["left"] + mon["width"]))
    y1 = max(mon["top"], min(phys_y, mon["top"] + mon["height"]))
    x2 = max(mon["left"], min(phys_x + phys_w, mon["left"] + mon["width"]))
    y2 = max(mon["top"], min(phys_y + phys_h, mon["top"] + mon["height"]))
    left = int(round(x1))
    top = int(round(y1))
    width = int(round(x2)) - left
    height = int(round(y2)) - top
    if width <= 0 or height <= 0:
        return None
    dpr = float(mon["dpr"]) or scale_x
    return ScreenRegion(left, top, width, height, dpr, mon["name"] or name)


def _normalize_rect(x: float, y: float, w: float, h: float):
    try:
        x = float(x)
        y = float(y)
        w = float(w)
        h = float(h)
    except (TypeError, ValueError):
        return None
    if w < 0:
        x, w = x + w, -w
    if h < 0:
        y, h = y + h, -h
    if w <= 0 or h <= 0:
        return None
    return (x, y, w, h)


def _best_qscreen(x: float, y: float, w: float, h: float, qt_screens):
    if not qt_screens:
        return None
    best = None
    for qs in qt_screens:
        try:
            geo = qs.geometry()
        except Exception:
            continue
        ix1 = max(x, geo.x())
        iy1 = max(y, geo.y())
        ix2 = min(x + w, geo.x() + geo.width())
        iy2 = min(y + h, geo.y() + geo.height())
        area = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
        if area > 0:
            if best is None or area > best[0]:
                best = (area, qs)
    if best is not None:
        return best[1]
    # 矩形完全落在所有屏之外：取中心最近的屏
    cx, cy = x + w / 2.0, y + h / 2.0
    nearest = None
    for qs in qt_screens:
        try:
            geo = qs.geometry()
        except Exception:
            continue
        dx = cx - (geo.x() + geo.width() / 2.0)
        dy = cy - (geo.y() + geo.height() / 2.0)
        dist = dx * dx + dy * dy
        if nearest is None or dist < nearest[0]:
            nearest = (dist, qs)
    return nearest[1] if nearest else None


def _qt_screens_as_regions() -> list[ScreenRegion]:
    out: list[ScreenRegion] = []
    qt = _qt_screens()
    for qs in qt:
        try:
            geo = qs.geometry()
        except Exception:
            continue
        scale = screen_scale(qs)
        out.append(
            ScreenRegion(
                int(round(geo.x() * scale)),
                int(round(geo.y() * scale)),
                int(round(geo.width() * scale)),
                int(round(geo.height() * scale)),
                scale,
                qs.name(),
            )
        )
    return out


# 模块导入时尝试一次（必须在 QApplication 之前才有机会生效）
try:  # pragma: no cover - 环境相关
    ensure_dpi_awareness()
except Exception:
    pass
