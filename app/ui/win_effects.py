"""Windows 原生窗口效果：Mica 材质、圆角、沉浸式深色标题栏。

全部走 ``ctypes`` 调 DWM，失败时静默返回 False，调用方退回纯色背景。
只在 Windows 上有效；其它平台所有函数都返回 False。

参考：
- ``DWMWA_USE_IMMERSIVE_DARK_MODE`` = 20（Win10 2004+ / Win11）
- ``DWMWA_WINDOW_CORNER_PREFERENCE`` = 33（Win11）
- ``DWMWA_SYSTEMBACKDROP_TYPE`` = 38（Win11 22621+；2 = Mica, 3 = Acrylic）
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_SYSTEMBACKDROP_TYPE = 38

DWMWCP_DEFAULT = 0
DWMWCP_ROUND = 2
DWMWCP_ROUNDSMALL = 3

DWMSBT_AUTO = 0
DWMSBT_NONE = 1
DWMSBT_MAINWINDOW = 2  # Mica
DWMSBT_TRANSIENTWINDOW = 3  # Acrylic
DWMSBT_TABBEDWINDOW = 4  # Mica Alt

_IS_WINDOWS = sys.platform == "win32"


def windows_build() -> int:
    """当前 Windows build（22000 = Win11 21H2）。"""
    if not _IS_WINDOWS:
        return 0
    try:
        class _OsVersionInfo(ctypes.Structure):
            _fields_ = [
                ("dwOSVersionInfoSize", wintypes.DWORD),
                ("dwMajorVersion", wintypes.DWORD),
                ("dwMinorVersion", wintypes.DWORD),
                ("dwBuildNumber", wintypes.DWORD),
                ("dwPlatformId", wintypes.DWORD),
                ("szCSDVersion", wintypes.WCHAR * 128),
            ]

        info = _OsVersionInfo()
        info.dwOSVersionInfoSize = ctypes.sizeof(_OsVersionInfo)
        ctypes.windll.ntdll.RtlGetVersion(ctypes.byref(info))
        return int(info.dwBuildNumber)
    except Exception:  # noqa: BLE001
        try:
            return int(sys.getwindowsversion().build)
        except Exception:  # noqa: BLE001
            return 0


BUILD = windows_build()

MICA_SUPPORTED = _IS_WINDOWS and BUILD >= 22621
ROUND_SUPPORTED = _IS_WINDOWS and BUILD >= 22000


def _dwm_set(hwnd: int, attr: int, value: int, size: int | None = None) -> bool:
    if not _IS_WINDOWS or not hwnd:
        return False
    try:
        buf = ctypes.c_int(value)
        res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(attr),
            ctypes.byref(buf),
            ctypes.sizeof(buf) if size is None else size,
        )
        return res == 0
    except Exception:  # noqa: BLE001
        return False


def set_dark_mode(hwnd: int, dark: bool) -> bool:
    """标题栏深色模式（影响 DWM 绘制的边框/阴影）。"""
    return _dwm_set(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if dark else 0)


def set_rounded(hwnd: int, small: bool = False) -> bool:
    """Win11 圆角（默认 8px；small 为 4px）。"""
    if not ROUND_SUPPORTED:
        return False
    return _dwm_set(
        hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUNDSMALL if small else DWMWCP_ROUND
    )


def extend_frame(hwnd: int) -> bool:
    """把 DWM 边框延伸到客户区，Mica 才能透出来。"""
    if not _IS_WINDOWS or not hwnd:
        return False
    try:
        class _Margins(ctypes.Structure):
            _fields_ = [
                ("cxLeftWidth", ctypes.c_int),
                ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int),
                ("cyBottomHeight", ctypes.c_int),
            ]

        margins = _Margins(-1, -1, -1, -1)
        res = ctypes.windll.dwmapi.DwmExtendFrameIntoClientArea(
            wintypes.HWND(hwnd), ctypes.byref(margins)
        )
        return res == 0
    except Exception:  # noqa: BLE001
        return False


def set_backdrop(hwnd: int, kind: str = "mica") -> bool:
    """设置系统背景材质：``mica`` / ``acrylic`` / ``tabbed`` / ``none``。

    返回 False 表示系统不支持（调用方应使用纯色背景）。
    """
    if not MICA_SUPPORTED:
        return False
    mapping = {
        "mica": DWMSBT_MAINWINDOW,
        "acrylic": DWMSBT_TRANSIENTWINDOW,
        "tabbed": DWMSBT_TABBEDWINDOW,
        "none": DWMSBT_NONE,
    }
    value = mapping.get(kind, DWMSBT_MAINWINDOW)
    if not _dwm_set(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, value):
        return False
    extend_frame(hwnd)
    return True


def system_uses_light_theme() -> bool:
    """读注册表判断系统应用主题；读不到默认浅色。"""
    if not _IS_WINDOWS:
        return True
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as key:
            value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            return bool(value)
    except Exception:  # noqa: BLE001
        return True


def hwnd_of(widget) -> int:
    """取 Qt 窗口的原生句柄（失败返回 0）。"""
    try:
        return int(widget.winId())
    except Exception:  # noqa: BLE001
        return 0


def polish_window(widget, dark: bool, backdrop: bool = True) -> dict[str, bool]:
    """对顶层窗口一次性套用：深色标题栏 + 圆角 + Mica。

    返回各项是否成功，便于日志与降级判断。
    """
    hwnd = hwnd_of(widget)
    if not hwnd:
        return {"hwnd": False, "dark": False, "round": False, "backdrop": False}
    return {
        "hwnd": True,
        "dark": set_dark_mode(hwnd, dark),
        "round": set_rounded(hwnd),
        "backdrop": set_backdrop(hwnd, "mica") if backdrop else False,
    }


__all__ = [
    "BUILD",
    "MICA_SUPPORTED",
    "ROUND_SUPPORTED",
    "hwnd_of",
    "polish_window",
    "set_backdrop",
    "set_dark_mode",
    "set_rounded",
    "system_uses_light_theme",
    "windows_build",
]
