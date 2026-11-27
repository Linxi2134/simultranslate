"""Win32 全局热键（ctypes RegisterHotKey + Qt 原生事件过滤器）。

只依赖 Windows API 与 PySide6，无额外依赖。用法::

    hk = Hotkeys()
    hk.toggle_live.connect(window.toggle_live)
    hk.register()                       # 线程级热键（hwnd 省略）
    hk.register(int(window.winId()))    # 或绑定到窗口句柄
    hk.reload({"toggle_live": "Ctrl+Alt+L", ...})
    hk.unregister()

注册失败（被其它程序占用、语法错误、非 Windows 平台）不会抛异常，只写日志。
"""
from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, Signal

log = logging.getLogger("app.ui.hotkeys")

# --- Win32 常量 -------------------------------------------------------------
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "meta": MOD_WIN,
    "super": MOD_WIN,
}

_NAMED_KEYS = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "minus": 0xBD,
    "plus": 0xBB,
    "comma": 0xBC,
    "period": 0xBE,
}

#: 默认热键（与 app.config.HotkeySettings 默认值一致）
DEFAULT_MAPPING: dict[str, str] = {
    "toggle_live": "Ctrl+Alt+L",
    "select_region": "Ctrl+Alt+S",
    "screen_once": "Ctrl+Alt+T",
    "toggle_subtitle": "Ctrl+Alt+H",
    "toggle_panel": "Ctrl+Alt+P",
    "quit": "Ctrl+Alt+Q",
}

ACTION_LABELS = {
    "toggle_live": "开始/停止同传",
    "select_region": "框选屏幕区域",
    "screen_once": "屏幕翻译一次",
    "toggle_subtitle": "显示/隐藏字幕",
    "toggle_panel": "显示/隐藏屏幕面板",
    "quit": "退出程序",
}


def vk_for_key(token: str) -> int | None:
    """把单个按键名转成虚拟键码；不支持返回 None。"""
    t = token.strip()
    if not t:
        return None
    low = t.lower()
    if low in _NAMED_KEYS:
        return _NAMED_KEYS[low]
    if len(t) == 1:
        ch = t.upper()
        if "A" <= ch <= "Z":
            return ord(ch)
        if "0" <= ch <= "9":
            return ord(ch)
        return None
    if low.startswith("f") and low[1:].isdigit():
        n = int(low[1:])
        if 1 <= n <= 24:
            return 0x70 + (n - 1)
    return None


def parse_hotkey(spec: str) -> tuple[int, int]:
    """``"Ctrl+Alt+S"`` → ``(MOD_CONTROL|MOD_ALT, 0x53)``。

    至少需要一个修饰键（避免劫持普通键）；无法解析抛 ValueError。
    """
    if not spec or not isinstance(spec, str):
        raise ValueError("热键为空")
    raw = spec.replace(" ", "")
    parts = [p for p in raw.split("+") if p]
    if len(parts) < 2:
        raise ValueError(f"热键需包含修饰键: {spec!r}")
    mods = 0
    vk: int | None = None
    for part in parts:
        low = part.lower()
        if low in _MODIFIERS:
            mods |= _MODIFIERS[low]
            continue
        if vk is not None:
            raise ValueError(f"热键含多个主键: {spec!r}")
        vk = vk_for_key(part)
        if vk is None:
            raise ValueError(f"无法识别的按键: {part!r}")
    if vk is None:
        raise ValueError(f"缺少主键: {spec!r}")
    if mods == 0:
        raise ValueError(f"缺少修饰键: {spec!r}")
    return mods, vk


class Hotkeys(QObject, QAbstractNativeEventFilter):
    """全局热键注册器；信号名与 ARCH 契约一致。"""

    toggle_live = Signal()
    select_region = Signal()
    screen_once = Signal()
    toggle_subtitle = Signal()
    toggle_panel = Signal()
    quit = Signal()
    #: 人类可读日志（主窗口日志区可直接连）
    log = Signal(str)

    def __init__(self, parent: QObject | None = None,
                 mapping: dict[str, str] | None = None) -> None:
        QObject.__init__(self, parent)
        QAbstractNativeEventFilter.__init__(self)
        self._mapping: dict[str, str] = dict(mapping or DEFAULT_MAPPING)
        self._hwnd: int = 0
        self._id_to_action: dict[int, str] = {}
        self._action_to_id: dict[str, int] = {}
        self._registered: dict[str, bool] = {}
        self._errors: dict[str, str] = {}
        self._filter_installed = False
        self._next_id = 1
        self._signals = {
            "toggle_live": self.toggle_live,
            "select_region": self.select_region,
            "screen_once": self.screen_once,
            "toggle_subtitle": self.toggle_subtitle,
            "toggle_panel": self.toggle_panel,
            "quit": self.quit,
        }
        self._user32 = None
        if sys.platform == "win32":
            try:
                self._user32 = ctypes.WinDLL("user32", use_last_error=True)
                self._user32.RegisterHotKey.argtypes = [
                    wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT
                ]
                self._user32.RegisterHotKey.restype = wintypes.BOOL
                self._user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
                self._user32.UnregisterHotKey.restype = wintypes.BOOL
            except Exception as exc:  # noqa: BLE001 - 非 Windows/受限环境
                log.warning("初始化 user32 失败: %s", exc)
                self._user32 = None

    # ------------------------------------------------------------ 属性
    @property
    def registered(self) -> dict[str, bool]:
        return dict(self._registered)

    @property
    def errors(self) -> dict[str, str]:
        return dict(self._errors)

    @property
    def mapping(self) -> dict[str, str]:
        return dict(self._mapping)

    @property
    def is_registered(self) -> bool:
        return bool(self._id_to_action)

    # ------------------------------------------------------------ 注册
    def register(self, hwnd: int | None = None) -> int:
        """注册全部热键，返回成功数量（失败项写入 errors 并打日志）。"""
        if self.is_registered:
            self.unregister()
        self._errors.clear()
        self._registered.clear()
        self._id_to_action.clear()
        self._action_to_id.clear()
        self._next_id = 1
        self._hwnd = int(hwnd or 0)

        if self._user32 is None:
            for action in self._mapping:
                self._registered[action] = False
                self._errors[action] = "当前平台不支持全局热键"
            self._tell("当前平台不支持全局热键（仅 Windows 可用）")
            return 0

        self._install_filter()
        ok_count = 0
        for action, spec in self._mapping.items():
            hid = self._next_id
            self._next_id += 1
            try:
                mods, vk = parse_hotkey(spec)
            except ValueError as exc:
                self._registered[action] = False
                self._errors[action] = str(exc)
                self._tell(f"热键解析失败 [{ACTION_LABELS.get(action, action)}] {spec}: {exc}")
                continue
            hwnd_arg = wintypes.HWND(self._hwnd) if self._hwnd else None
            ok = bool(self._user32.RegisterHotKey(hwnd_arg, hid, mods | MOD_NOREPEAT, vk))
            if ok:
                self._registered[action] = True
                self._id_to_action[hid] = action
                self._action_to_id[action] = hid
                ok_count += 1
                self._tell(
                    f"热键注册成功 [{ACTION_LABELS.get(action, action)}] {spec}"
                )
            else:
                err = ctypes.get_last_error()
                reason = self._explain_error(err)
                self._registered[action] = False
                self._errors[action] = f"{spec}: {reason}"
                self._tell(
                    f"热键注册失败 [{ACTION_LABELS.get(action, action)}] {spec}: {reason}"
                )
        log.info("全局热键注册 %d/%d", ok_count, len(self._mapping))
        return ok_count

    def unregister(self) -> None:
        if self._user32 is not None:
            hwnd_arg = wintypes.HWND(self._hwnd) if self._hwnd else None
            for action, hid in list(self._action_to_id.items()):
                try:
                    self._user32.UnregisterHotKey(hwnd_arg, hid)
                except Exception as exc:  # noqa: BLE001
                    log.debug("反注册热键 %s 失败: %s", action, exc)
        self._id_to_action.clear()
        self._action_to_id.clear()
        for action in list(self._registered):
            self._registered[action] = False
        if self._filter_installed:
            app = QCoreApplication.instance()
            if app is not None:
                try:
                    app.removeNativeEventFilter(self)
                except Exception as exc:  # noqa: BLE001
                    log.debug("移除原生事件过滤器失败: %s", exc)
            self._filter_installed = False

    def reload(self, mapping: dict[str, str]) -> int:
        """替换映射并重新注册（未注册状态下调用则直接注册）。"""
        new = dict(DEFAULT_MAPPING)
        new.update({k: v for k, v in (mapping or {}).items() if v})
        self._mapping = new
        return self.register(self._hwnd or None)

    # ------------------------------------------------------------ 原生事件
    def _install_filter(self) -> None:
        if self._filter_installed:
            return
        app = QCoreApplication.instance()
        if app is None:
            self._tell("全局热键：QApplication 尚未创建，已跳过事件过滤器安装")
            return
        try:
            app.installNativeEventFilter(self)
            self._filter_installed = True
        except Exception as exc:  # noqa: BLE001
            self._tell(f"安装原生事件过滤器失败: {exc}")

    def nativeEventFilter(self, eventType, message):  # noqa: N802 - Qt 命名
        try:
            if bytes(eventType) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    action = self._id_to_action.get(int(msg.wParam))
                    if action:
                        sig = self._signals.get(action)
                        if sig is not None:
                            sig.emit()
                            return True
        except Exception as exc:  # noqa: BLE001 - 事件过滤器内绝不抛出
            log.debug("WM_HOTKEY 处理失败: %s", exc)
        return False

    # ------------------------------------------------------------ 辅助
    def _tell(self, text: str) -> None:
        log.info(text)
        try:
            self.log.emit(text)
        except Exception:  # noqa: BLE001 - 无接收者/已销毁时忽略
            pass

    @staticmethod
    def _explain_error(err: int) -> str:
        if err == 1409:
            return "该组合已被其他程序占用"
        if err == 1400:
            return "无效的窗口句柄"
        if err == 5:
            return "权限不足（可能需要管理员）"
        return f"错误码 {err}"

    def describe(self) -> list[tuple[str, str, str, bool]]:
        """[(action, 说明, 热键, 是否成功)]，供设置页展示。"""
        out = []
        for action, spec in self._mapping.items():
            out.append(
                (
                    action,
                    ACTION_LABELS.get(action, action),
                    spec,
                    bool(self._registered.get(action)),
                )
            )
        return out


__all__ = [
    "Hotkeys",
    "parse_hotkey",
    "vk_for_key",
    "DEFAULT_MAPPING",
    "ACTION_LABELS",
    "MOD_ALT",
    "MOD_CONTROL",
    "MOD_SHIFT",
    "MOD_WIN",
    "WM_HOTKEY",
]
