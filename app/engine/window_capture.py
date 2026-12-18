"""指定窗口捕捉：枚举顶层窗口、取客户区矩形、PrintWindow 抓图。

与 :mod:`app.engine.screen` 的 mss 截屏不同，这里用 Win32 ``PrintWindow`` 直接把某个
顶层窗口渲染到内存位图，因此：

* 不需要先"框选区域"，窗口移动/缩放/被其它窗口遮挡也能持续捕捉；
* 浮窗（翻译面板）压在目标窗口上不会出现在位图里（PrintWindow 只画目标窗口自己）；
* 少数独占渲染 / GPU 合成窗口（部分 Chrome、视频播放器）PrintWindow 会得到全黑，
  此时回退到屏幕 BitBlt（会被遮挡影响），再不行返回 ``None`` 让上层提示改用框选区域。

坐标约定
--------
* ``WindowInfo.rect`` / :func:`window_rect` 返回的 :class:`ScreenRegion` 均为 **物理像素**
  （调用方需在启动时 :func:`app.engine.screen.ensure_dpi_awareness`）。
* ``window_rect`` 默认返回 **客户区**（ClientToScreen + GetClientRect）；``include_frame=True``
  返回 DWM 扩展边框（含标题栏/边框，不含 Win10/11 的透明缩放边）。
* :func:`capture_window` 返回 ``np.uint8`` RGB ``(h, w, 3)``，默认已裁剪到客户区，像素坐标
  与 ``window_rect(hwnd)`` 一一对应；``include_frame=True`` 时裁剪到 DWM 扩展边框，
  与 ``window_rect(hwnd, include_frame=True)`` 对应。裁剪几何异常时退回整窗位图。

非 Windows 平台所有函数安全返回 ``[]`` / ``None`` / ``False``，模块可在 Linux CI 导入。
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
from dataclasses import dataclass

import numpy as np

from app.models import ScreenRegion

__all__ = [
    "WindowInfo",
    "list_windows",
    "window_rect",
    "window_title",
    "is_window",
    "capture_window",
    "installed_ocr_languages",
]

_IS_WIN = sys.platform == "win32"

# Win32 常量
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_PW_RENDERFULLCONTENT = 2
_DIB_RGB_COLORS = 0
_BI_RGB = 0
_SRCCOPY = 0x00CC0020
_CAPTUREBLT = 0x40000000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

_user32 = None
_gdi32 = None
_dwmapi = None
_kernel32 = None
_get_window_long = None
_ENUM_PROC = None
_RECT = None
_POINT = None
_BITMAPINFOHEADER = None
_wintypes = None


if _IS_WIN:  # pragma: no cover - 仅 Windows 可执行
    from ctypes import wintypes

    _wintypes = wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    try:
        _dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    except OSError:  # 极老系统没有 dwmapi.dll
        _dwmapi = None
    try:
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except OSError:
        _kernel32 = None

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", ctypes.c_long),
            ("biHeight", ctypes.c_long),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", ctypes.c_long),
            ("biYPelsPerMeter", ctypes.c_long),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    _ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    # 显式声明 argtypes/restype：64 位下 HWND 是 64 位指针，不声明会被截断成 c_int
    _user32.EnumWindows.argtypes = [_ENUM_PROC, wintypes.LPARAM]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _user32.GetClientRect.restype = wintypes.BOOL
    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(_POINT)]
    _user32.ClientToScreen.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetWindowDC.argtypes = [wintypes.HWND]
    _user32.GetWindowDC.restype = wintypes.HDC
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _user32.PrintWindow.restype = wintypes.BOOL
    try:
        _user32.GetDpiForWindow.argtypes = [wintypes.HWND]
        _user32.GetDpiForWindow.restype = wintypes.UINT
    except AttributeError:  # Win10 1607 之前没有
        pass

    _get_window_long = getattr(_user32, "GetWindowLongPtrW", None) or getattr(
        _user32, "GetWindowLongW", None
    )
    if _get_window_long is not None:
        _get_window_long.argtypes = [wintypes.HWND, ctypes.c_int]
        _get_window_long.restype = ctypes.c_ssize_t

    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    _gdi32.BitBlt.restype = wintypes.BOOL

    if _dwmapi is not None:
        _dwmapi.DwmGetWindowAttribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        _dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

    if _kernel32 is not None:
        _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        _kernel32.OpenProcess.restype = wintypes.HANDLE
        _kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        _kernel32.CloseHandle.restype = wintypes.BOOL


# --------------------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class WindowInfo:
    """一个可捕捉的顶层窗口。

    ``rect`` 是 **客户区** 的物理像素矩形 ``(left, top, width, height)``；
    最小化窗口没有可用的屏幕矩形，``rect`` 为 ``(0, 0, 0, 0)`` 且 ``minimized=True``。
    """

    hwnd: int
    title: str
    rect: tuple[int, int, int, int]
    pid: int = 0
    process: str = ""
    minimized: bool = False


# --------------------------------------------------------------------------------------
# 内部工具
# --------------------------------------------------------------------------------------
def _to_hwnd(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _read_title(hwnd: int) -> str:
    length = int(_user32.GetWindowTextLengthW(hwnd))
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    n = int(_user32.GetWindowTextW(hwnd, buf, length + 1))
    return buf.value[:n] if n > 0 else buf.value


def _is_cloaked(hwnd: int) -> bool:
    """UWP 应用的隐藏宿主窗口、其它虚拟桌面上的窗口：DWM 标记为 cloaked。"""
    if _dwmapi is None:
        return False
    try:
        cloaked = _wintypes.DWORD(0)
        hr = _dwmapi.DwmGetWindowAttribute(
            hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return hr == 0 and int(cloaked.value) != 0
    except Exception:
        return False


def _extended_frame(hwnd: int) -> tuple[int, int, int, int] | None:
    """DWM 扩展边框（可见的窗口外框，物理像素）→ (left, top, width, height)。"""
    if _dwmapi is None:
        return None
    try:
        rc = _RECT()
        hr = _dwmapi.DwmGetWindowAttribute(
            hwnd,
            _DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(rc),
            ctypes.sizeof(rc),
        )
        if hr != 0:
            return None
        w = int(rc.right - rc.left)
        h = int(rc.bottom - rc.top)
        if w <= 0 or h <= 0:
            return None
        return (int(rc.left), int(rc.top), w, h)
    except Exception:
        return None


def _get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    """GetWindowRect → (left, top, right, bottom)。"""
    try:
        rc = _RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return None
        return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
    except Exception:
        return None


def _get_client_area(hwnd: int) -> tuple[int, int, int, int] | None:
    """客户区屏幕矩形（ClientToScreen + GetClientRect）→ (left, top, width, height)。"""
    try:
        rc = _RECT()
        if not _user32.GetClientRect(hwnd, ctypes.byref(rc)):
            return None
        w = int(rc.right - rc.left)
        h = int(rc.bottom - rc.top)
        if w <= 0 or h <= 0:
            return None
        pt = _POINT(0, 0)
        if not _user32.ClientToScreen(hwnd, ctypes.byref(pt)):
            return None
        return (int(pt.x), int(pt.y), w, h)
    except Exception:
        return None


def _dpr_and_screen(
    hwnd: int, left: int, top: int, width: int, height: int
) -> tuple[float, str]:
    """窗口所在显示器的 dpr 与设备名（与 app.engine.screen.screens() 同源）。

    取不到显示器信息时退回 ``GetDpiForWindow / 96``，再不行 ``1.0``。
    """
    try:
        from app.engine import screen as _screen

        cx = left + width / 2.0
        cy = top + height / 2.0
        for s in _screen.screens():
            if s.left <= cx < s.left + s.width and s.top <= cy < s.top + s.height:
                return float(s.dpr or 1.0), str(s.screen_name or "")
    except Exception:
        pass
    try:
        dpi = int(_user32.GetDpiForWindow(hwnd))
        if dpi > 0:
            return round(dpi / 96.0, 4), ""
    except Exception:
        pass
    return 1.0, ""


def _pid_of(hwnd: int) -> int:
    try:
        pid = _wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def _process_name(pid: int) -> str:
    """进程可执行文件名（如 ``chrome.exe``）；取不到（权限/已退出）返回 ""。"""
    if _kernel32 is None or pid <= 0:
        return ""
    handle = None
    try:
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return ""
        size = _wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        path = buf.value[: int(size.value)] if size.value else buf.value
        return os.path.basename(path)
    except Exception:
        return ""
    finally:
        if handle:
            try:
                _kernel32.CloseHandle(handle)
            except Exception:
                pass


# --------------------------------------------------------------------------------------
# 公共 API：枚举 / 查询
# --------------------------------------------------------------------------------------
def is_window(hwnd: int) -> bool:
    """``hwnd`` 是否仍是有效窗口（窗口关闭后为 False）。"""
    if not _IS_WIN:
        return False
    h = _to_hwnd(hwnd)
    if h <= 0:
        return False
    try:
        return bool(_user32.IsWindow(h))
    except Exception:
        return False


def window_title(hwnd: int) -> str | None:
    """窗口标题；``hwnd`` 无效/窗口已关闭返回 ``None``（有效但无标题返回 ""）。"""
    if not _IS_WIN:
        return None
    h = _to_hwnd(hwnd)
    if h <= 0 or not is_window(h):
        return None
    try:
        return _read_title(h)
    except Exception:
        return None


def list_windows(
    include_minimized: bool = False, exclude_pids: set[int] | None = None
) -> list[WindowInfo]:
    """枚举当前桌面上的顶层窗口（z-order，最上层在前）。

    * 跳过：不可见、无标题、DWM cloaked、工具窗口（WS_EX_TOOLWINDOW）、客户区为 0。
    * ``include_minimized=False``（默认）不列最小化窗口；为 True 时也列出（保持 z-order，
      ``minimized=True``、``rect=(0,0,0,0)``——最小化窗口没有可用的屏幕矩形）。
    * ``exclude_pids`` 里的进程（一般是本程序自己）不列。
    """
    if not _IS_WIN:
        return []
    try:
        excluded = {int(p) for p in (exclude_pids or set())}
    except (TypeError, ValueError):
        excluded = set()
    found: list[tuple[int, WindowInfo]] = []  # (z-order 序号, 窗口)

    def _callback(hwnd, _lparam):  # noqa: ANN001
        try:
            h = _to_hwnd(hwnd)
            if h <= 0:
                return 1
            if not _user32.IsWindowVisible(h):
                return 1
            if _is_cloaked(h):
                return 1
            if _get_window_long is not None:
                exstyle = int(_get_window_long(h, _GWL_EXSTYLE))
                if exstyle & _WS_EX_TOOLWINDOW:
                    return 1
            title = _read_title(h).strip()
            if not title:
                return 1
            pid = _pid_of(h)
            if pid and pid in excluded:
                return 1
            minimized = bool(_user32.IsIconic(h))
            if minimized:
                if not include_minimized:
                    return 1
                rect = (0, 0, 0, 0)
            else:
                area = _get_client_area(h)
                if area is None:  # 零尺寸
                    return 1
                rect = area
            found.append(
                (
                    len(found),
                    WindowInfo(
                        hwnd=h,
                        title=title,
                        rect=rect,
                        pid=pid,
                        process=_process_name(pid) if pid else "",
                        minimized=minimized,
                    ),
                )
            )
        except Exception:
            pass
        return 1

    try:
        _user32.EnumWindows(_ENUM_PROC(_callback), 0)
    except Exception:
        pass
    # EnumWindows 本身就是 z-order（最上层在前）；标题作为同 z 序的次级排序键。
    found.sort(key=lambda pair: (pair[0], pair[1].title))
    return [info for _, info in found]


def window_rect(hwnd: int, include_frame: bool = False) -> ScreenRegion | None:
    """窗口的屏幕矩形（物理像素）。

    默认返回 **客户区**（OCR 图像左上角 = 客户区左上角）；``include_frame=True`` 返回
    DWM 扩展边框（含标题栏与边框）。最小化 / 已关闭 / 零尺寸 / 无效句柄 → ``None``。
    """
    if not _IS_WIN:
        return None
    h = _to_hwnd(hwnd)
    if h <= 0 or not is_window(h):
        return None
    try:
        if _user32.IsIconic(h):
            return None
        if include_frame:
            frame = _extended_frame(h)
            if frame is not None:
                left, top, width, height = frame
            else:
                wr = _get_window_rect(h)
                if wr is None:
                    return None
                left, top = wr[0], wr[1]
                width, height = wr[2] - wr[0], wr[3] - wr[1]
        else:
            area = _get_client_area(h)
            if area is None:
                return None
            left, top, width, height = area
        if width <= 0 or height <= 0:
            return None
        dpr, name = _dpr_and_screen(h, left, top, width, height)
        return ScreenRegion(int(left), int(top), int(width), int(height), dpr, name)
    except Exception:
        return None


# --------------------------------------------------------------------------------------
# 抓图
# --------------------------------------------------------------------------------------
_tls = threading.local()


def _set_capture_source(source: str) -> None:
    try:
        _tls.capture_source = source
    except Exception:
        pass


def _last_capture_source() -> str:
    """内部用：本线程最近一次 :func:`capture_window` 的取图来源。

    ``"printwindow"`` = 窗口自渲染（不含浮窗）；``"screen"`` = 屏幕 BitBlt 回退
    （可能拍到压在窗口上的浮窗）；失败/未调用为 ""。pipeline 用它决定是否要按
    ``exclude_rects`` 涂黑浮窗区域。
    """
    try:
        return str(getattr(_tls, "capture_source", "") or "")
    except Exception:
        return ""


def _looks_black(img: np.ndarray) -> bool:
    """近乎全黑：PrintWindow 对 GPU 合成窗口常返回全 0 位图。

    只判"几乎没有亮于 8/255 的像素"（阈值极低）：深色主题窗口里只要有一点文字就会
    超过阈值，不会被误判；而全 0 的 PrintWindow 结果一定命中。
    """
    try:
        sub = img[::4, ::4]
        if sub.size == 0:
            return True
        if int(sub.max()) <= 8:
            return True
        return float((sub > 8).mean()) < 0.00005
    except Exception:
        return False


def _dib_to_rgb(bits: int, width: int, height: int) -> np.ndarray | None:
    """32 位 top-down BGRA DIB → RGB ``uint8`` ``(h, w, 3)``。"""
    try:
        count = int(width) * int(height) * 4
        raw = np.ctypeslib.as_array(
            ctypes.cast(bits, ctypes.POINTER(ctypes.c_ubyte)), shape=(count,)
        )
        bgra = raw.reshape(int(height), int(width), 4)
        return bgra[:, :, 2::-1].copy()  # B,G,R,A → R,G,B
    except Exception:
        return None


def _capture_full_window(
    hwnd: int, left: int, top: int, width: int, height: int
) -> tuple[np.ndarray | None, str]:
    """把整窗（含边框）抓到 32 位 DIB：先 PrintWindow，全黑再屏幕 BitBlt 回退。

    返回 ``(整窗 RGB 图, 来源)``；都失败返回 ``(None, "")``。
    """
    screen_dc = None
    window_dc = None
    memdc = None
    hbmp = None
    old_obj = None
    try:
        screen_dc = _user32.GetDC(None)
        if not screen_dc:
            return None, ""
        memdc = _gdi32.CreateCompatibleDC(screen_dc)
        if not memdc:
            return None, ""
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = int(width)
        bmi.biHeight = -int(height)  # 负值 = top-down，行序与 numpy 一致
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = _BI_RGB
        bits = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(
            memdc, ctypes.byref(bmi), _DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not hbmp or not bits.value:
            return None, ""
        old_obj = _gdi32.SelectObject(memdc, hbmp)

        # 1) PrintWindow：窗口自己渲染自己，不受遮挡/浮窗影响
        try:
            _user32.PrintWindow(hwnd, memdc, _PW_RENDERFULLCONTENT)
        except Exception:
            pass
        img = _dib_to_rgb(bits.value, width, height)
        if img is not None and not _looks_black(img):
            return img, "printwindow"

        # 2) 回退：从屏幕 BitBlt 整窗区域（CAPTUREBLT 把分层窗口也拍进去）
        try:
            window_dc = _user32.GetWindowDC(hwnd)
        except Exception:
            window_dc = None
        try:
            if window_dc:
                _gdi32.BitBlt(
                    memdc, 0, 0, int(width), int(height), window_dc, 0, 0,
                    _SRCCOPY | _CAPTUREBLT,
                )
            else:
                _gdi32.BitBlt(
                    memdc, 0, 0, int(width), int(height), screen_dc, int(left), int(top),
                    _SRCCOPY | _CAPTUREBLT,
                )
        except Exception:
            pass
        img = _dib_to_rgb(bits.value, width, height)
        if img is not None and not _looks_black(img):
            return img, "screen"
        return None, ""
    except Exception:
        return None, ""
    finally:
        try:
            if old_obj and memdc:
                _gdi32.SelectObject(memdc, old_obj)
        except Exception:
            pass
        try:
            if hbmp:
                _gdi32.DeleteObject(hbmp)
        except Exception:
            pass
        try:
            if memdc:
                _gdi32.DeleteDC(memdc)
        except Exception:
            pass
        try:
            if window_dc:
                _user32.ReleaseDC(hwnd, window_dc)
        except Exception:
            pass
        try:
            if screen_dc:
                _user32.ReleaseDC(None, screen_dc)
        except Exception:
            pass


def _crop_geometry(
    hwnd: int,
    win_left: int,
    win_top: int,
    win_w: int,
    win_h: int,
    include_frame: bool,
) -> tuple[int, int, int, int] | None:
    """整窗位图里目标区域的位置（相对整窗左上角）；无效返回 None（调用方用整图）。"""
    try:
        if include_frame:
            frame = _extended_frame(hwnd)
            if frame is None:
                return None
            x, y = frame[0] - win_left, frame[1] - win_top
            w, h = frame[2], frame[3]
        else:
            area = _get_client_area(hwnd)
            if area is None:
                return None
            x, y = area[0] - win_left, area[1] - win_top
            w, h = area[2], area[3]
        if x < 0 or y < 0 or w <= 0 or h <= 0:
            return None
        if x + w > win_w or y + h > win_h:
            return None
        return (int(x), int(y), int(w), int(h))
    except Exception:
        return None


def _apply_crop(
    img: np.ndarray, crop: tuple[int, int, int, int] | None
) -> np.ndarray:
    if not crop:
        return img
    x, y, w, h = crop
    try:
        sub = img[y : y + h, x : x + w]
        if sub.shape[0] != h or sub.shape[1] != w:
            return img
        return np.ascontiguousarray(sub)
    except Exception:
        return img


def capture_window(hwnd: int, include_frame: bool = False) -> np.ndarray | None:
    """捕捉指定顶层窗口，返回 RGB ``uint8`` ``(h, w, 3)``；失败返回 ``None``。

    默认裁剪到客户区（与 :func:`window_rect` 默认值对齐）；``include_frame=True`` 时
    裁剪到 DWM 扩展边框。窗口最小化 / 已关闭 / 句柄无效 / 抓到的画面近乎全黑
    （PrintWindow 与屏幕 BitBlt 都失败）时返回 ``None``，不抛异常。
    """
    if not _IS_WIN:
        return None
    h = _to_hwnd(hwnd)
    _set_capture_source("")
    if h <= 0 or not is_window(h):
        return None
    try:
        if _user32.IsIconic(h):
            return None
        wr = _get_window_rect(h)
        if wr is None:
            return None
        win_left, win_top, win_right, win_bottom = wr
        win_w, win_h = win_right - win_left, win_bottom - win_top
        if win_w <= 0 or win_h <= 0:
            return None
        full, source = _capture_full_window(h, win_left, win_top, win_w, win_h)
        if full is None:
            return None
        crop = _crop_geometry(h, win_left, win_top, win_w, win_h, include_frame)
        img = _apply_crop(full, crop)
        if _looks_black(img):
            return None
        _set_capture_source(source)
        return img
    except Exception:
        return None


# --------------------------------------------------------------------------------------
# OCR 语言列表（直接复用 OCR 模块的实现）
# --------------------------------------------------------------------------------------
def installed_ocr_languages() -> list[str]:
    """本机可用的 Windows OCR 语言标签；没有 winrt / 调用失败返回 ``[]``。"""
    try:
        from app.engine.ocr import installed_windows_ocr_langs

        langs = installed_windows_ocr_langs()
        if not langs:
            return []
        return [str(tag) for tag in langs]
    except Exception:
        return []
