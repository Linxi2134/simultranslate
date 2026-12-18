"""Windows 实时字幕（Windows Live Captions）读取与断句（v1.12.0）。

参考 SakiRinn/LiveCaptions-Translator 的做法：不自己跑一个弱 ASR，而是让 Win11 自带的
「实时字幕」做语音识别，再用 UI Automation 读它的字幕文字：

- 窗口类 ``LiveCaptionsDesktopWindow``，文字元素 ``CaptionsTextBlock``（AutomationId）。
- 实时字幕的 ``Name`` 是一段**滚动**文本（约 500~700 字），新内容从尾部追加，旧内容从
  开头裁掉；它还会在 1~2 秒内修订断句/大小写/标点（例如把 ``... laptop the system runs.``
  改成 ``... laptop. The system runs ...``）。
- LiveCaptions-Translator 用 ``SW_MINIMIZE`` + ``WS_EX_TOOLWINDOW`` 把实时字幕窗口藏起来，
  字幕仍会更新。我们也这么做，并在停止时恢复（如果它本来是最小化/隐藏的则保持原状）。

本模块分两层：

* :class:`LiveCaptionsReader` —— 只负责 Windows / UI Automation 的启动、读取、隐藏、恢复。
  导入本模块不会导入 ``uiautomation``；非 Windows / 缺依赖时 ``live_captions_available()``
  返回 False，其余类可以正常 import（测试可只测断句器）。
* :class:`LiveCaptionsStream` —— 纯 Python 断句状态机：把滚动全文切成
  ``("partial", text)`` / ``("final", text)`` 事件。处理滚动裁头残片、晚到修订（稳定窗口）、
  无标点长停顿（idle flush）、中文标点/换行等。可以注入时间，便于单元测试。

线程：``LiveCaptionsReader.start()`` 与 ``read_text()`` 必须在**同一个工作线程**调用
（uiautomation/COM 的线程要求；start() 里会调用
``uiautomation.InitializeUIAutomationInCurrentThread()``）。``stop()`` 只用 Win32 ctypes
恢复窗口，可从其它线程调用。
"""
from __future__ import annotations

import os
import re
import sys
import time
from typing import Callable, Iterable

__all__ = [
    "LiveCaptionsError",
    "LiveCaptionsReader",
    "LiveCaptionsStream",
    "live_captions_available",
    "parse_ready_language",
    "split_sentences",
    "wlc_language_matches",
]

_EXE_PATH = r"C:\Windows\System32\LiveCaptions.exe"
_WINDOW_CLASS = "LiveCaptionsDesktopWindow"
_CAPTION_AID = "CaptionsTextBlock"

_WS_EX_TOOLWINDOW = 0x00000080
_GWL_EXSTYLE = -20
_SW_MINIMIZE = 6
_SW_RESTORE = 9


class LiveCaptionsError(RuntimeError):
    """Windows 实时字幕不可用/启动失败/读取失败（中文消息可直接展示给用户）。"""


def live_captions_available() -> bool:
    """当前系统是否具备用 Windows 实时字幕做识别的条件（不实际启动它）。"""
    if sys.platform != "win32":
        return False
    try:
        if not os.path.isfile(_EXE_PATH):
            return False
        build = int(getattr(sys, "getwindowsversion", lambda: None)().build)  # type: ignore[union-attr]
        if build < 22621:  # Windows 11 22H2
            return False
        import importlib.util

        return importlib.util.find_spec("uiautomation") is not None
    except Exception:  # noqa: BLE001 - 探测永远不抛
        return False


#: WLC「就绪」提示里解析出的语言名（本地化显示名）→ 是否与应用源语言一致时用的关键字。
#: Windows 实时字幕界面按 Windows 显示语言本地化，所以中英文 UI 的关键字都要认。
_WLC_SOURCE_HINTS: dict[str, tuple[str, ...]] = {
    "en": ("英语", "English"),
    "zh": ("中文", "Chinese"),
    "yue": ("中文", "Chinese"),
    "ja": ("日语", "Japanese", "日本語"),
    "ko": ("朝鲜语", "韩语", "Korean", "한국어"),
    "fr": ("法语", "French", "Français"),
    "de": ("德语", "German", "Deutsch"),
    "it": ("意大利语", "Italian", "Italiano"),
}

_READY_LANG_RES = (
    re.compile(r"在\s*(.+?)\s*中显示实时字幕"),
    re.compile(r"caption(?:s)?\s+in\s+(.+?)(?:[.。]|$)", re.IGNORECASE),
)


def parse_ready_language(text: str) -> str:
    """从句末的「ReadyToCaptionTextBlock」文案解析实时字幕当前语言显示名（解析不了返回 ""）。

    中文界面：``已准备好在 英语(美国) 中显示实时字幕`` → ``英语(美国)``；
    英文界面：``Ready to caption in English (United States)`` → ``English (United States)``。
    """
    s = str(text or "").strip()
    for rx in _READY_LANG_RES:
        m = rx.search(s)
        if m:
            name = m.group(1).strip().strip("：: ")
            if name:
                return name
    return ""


def wlc_language_matches(language_name: str, source: str) -> bool:
    """实时字幕当前语言名与应用的源语言短码是否一致（语言名未知或源为 auto 时不做判断 → True）。"""
    src = str(source or "").strip().lower()
    name = str(language_name or "").strip().casefold()
    if not name or not src or src == "auto":
        return True
    hints = _WLC_SOURCE_HINTS.get(src)
    if not hints:
        return False
    return any(h.casefold() in name for h in hints)


# ============================================================================
# UI Automation：启动/读取/隐藏 Windows 实时字幕
# ============================================================================


def _get_exstyle(hwnd: int) -> int:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    getter = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
    getter.restype = ctypes.c_longlong
    getter.argtypes = [wintypes.HWND, ctypes.c_int]
    return int(getter(int(hwnd), _GWL_EXSTYLE))


def _set_exstyle(hwnd: int, style: int) -> None:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    setter = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
    setter.restype = ctypes.c_longlong
    setter.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_longlong]
    setter(int(hwnd), _GWL_EXSTYLE, ctypes.c_longlong(style))


class LiveCaptionsReader:
    """启动/复用 Windows 实时字幕，隐藏其窗口，并按快照读取 ``CaptionsTextBlock`` 的全文。

    用法（同一线程）::

        reader = LiveCaptionsReader()
        baseline = reader.start()       # 可能启动 LiveCaptions.exe；返回当前旧字幕全文（可能 ""）
        while ...:
            text = reader.read_text()   # 很快；没有字幕/元素时返回 ""
        reader.stop(restore=True)       # 恢复窗口（不杀进程）
    """

    def __init__(self, *, start_timeout: float = 15.0, poll_wait_s: float = 0.12) -> None:
        self.start_timeout = float(start_timeout)
        self.poll_wait_s = float(poll_wait_s)
        self._auto = None
        self._win = None
        self._caption = None
        self._hwnd = 0
        self._started = False
        self._hidden = False
        self._was_iconic = False
        self._was_visible = False
        self._orig_ex = 0
        self._opened_by_us = False
        #: 启动时从「已准备好…」/「更改语言」里看到的实时字幕当前语言（本地化显示名，可能 ""）
        self.language_name = ""

    @property
    def started(self) -> bool:
        return self._started

    @property
    def hwnd(self) -> int:
        return self._hwnd

    # ---------------------------------------------------------------- 启动
    def start(self) -> str:
        """确保实时字幕在运行，读取一份基线全文（旧字幕，调用方应忽略它），然后隐藏窗口。"""
        if self._started:
            try:
                return self.read_text()
            except Exception:  # noqa: BLE001
                return ""
        if sys.platform != "win32":
            raise LiveCaptionsError("Windows 实时字幕仅在 Windows 11 22H2 及以上可用")
        try:
            import uiautomation as auto
        except Exception as exc:  # noqa: BLE001
            raise LiveCaptionsError(
                "缺少 uiautomation 依赖，无法读取 Windows 实时字幕；请重新安装依赖，"
                "或把「语音识别」改选「本地流式 ASR」"
            ) from exc
        try:
            auto.InitializeUIAutomationInCurrentThread()
        except Exception:  # noqa: BLE001
            pass
        self._auto = auto

        win = self._find_window(auto)
        if win is None:
            if not os.path.isfile(_EXE_PATH):
                raise LiveCaptionsError(
                    "没有找到 Windows 实时字幕（需要 Windows 11 22H2 及以上）"
                )
            try:
                import subprocess

                subprocess.Popen([_EXE_PATH])
                self._opened_by_us = True
            except Exception as exc:  # noqa: BLE001
                raise LiveCaptionsError(
                    f"无法启动 Windows 实时字幕：{exc}；请按 Win+Ctrl+L 手动打开一次"
                ) from exc
            deadline = time.monotonic() + max(3.0, self.start_timeout)
            while time.monotonic() < deadline:
                time.sleep(0.2)
                win = self._find_window(auto)
                if win is not None:
                    break
            if win is None:
                raise LiveCaptionsError(
                    "Windows 实时字幕没有启动成功：请先在 Windows 设置 → 辅助功能 → 字幕 中"
                    "启用「实时字幕」（首次需同意并下载语言），或按 Win+Ctrl+L 打开一次"
                )
        self._win = win
        try:
            self._hwnd = int(win.NativeWindowHandle)
        except Exception as exc:  # noqa: BLE001
            raise LiveCaptionsError(f"无法获取 Windows 实时字幕窗口：{exc}") from exc

        # 实时字幕首次启动 / 用户点过「更改语言」后会停在语言选择页（ContinueButton），
        # 不点「继续」它不会开始识别（v1.12.0 的「好像没用」根因）。这里自动处理引导页；
        # 若停在下语言文件/设置页，不擅自下载，抛可操作的错误由 auto 回退或显式模式报错。
        self.language_name = ""
        try:
            self._ensure_captions_ready()
        except LiveCaptionsError:
            raise
        except Exception:  # noqa: BLE001 - 引导页处理失败不能阻止启动
            pass

        baseline = self._read_no_raise()
        self._hide_window()
        self._started = True
        return baseline

    @staticmethod
    def _find_window(auto):
        for _ in range(2):
            try:
                win = auto.WindowControl(searchDepth=1, ClassName=_WINDOW_CLASS)
                if win.Exists(0):
                    return win
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.05)
        return None

    # ---------------------------------------------------------------- 读取
    def _find_aid(self, aid: str):
        """在实时字幕窗口树里按 AutomationId 找控件（不阻塞等待）。"""
        win = self._win
        if win is None:
            return None
        try:
            stack: list[tuple[object, int]] = [(win, 0)]
            seen = 0
            while stack and seen < 160:
                node, depth = stack.pop()
                if depth > 7:
                    continue
                try:
                    children = node.GetChildren()
                except Exception:  # noqa: BLE001
                    continue
                for child in children:
                    seen += 1
                    try:
                        if child.AutomationId == aid:
                            return child
                    except Exception:  # noqa: BLE001
                        pass
                    stack.append((child, depth + 1))
        except Exception:  # noqa: BLE001
            return None
        return None

    def _ensure_captions_ready(self) -> None:
        """处理实时字幕启动时的引导页（语言选择 → 继续；下载语言 → 明确报错）。

        - 语言选择页（``SelectionReadyToCaptionTextBlock`` + ``SpeechModelDropDown`` +
          ``ContinueButton``）：用实时字幕当前选中的语言点「继续」。
        - 下载/设置语言页（``DownloadButton``/``CancelInstallButton``/
          ``SettingUpLiveCaptionsTextBlock``/``DownloadProgressText`` 等）：不擅自下载，
          抛 :class:`LiveCaptionsError`，提示用户去实时字幕里完成语言设置。
        - 就绪页（``ReadyToCaptionTextBlock``）：解析并记录当前语言显示名。
        """
        prompt_aids = (
            "DownloadButton",
            "CancelInstallButton",
            "SettingUpLiveCaptionsTextBlock",
            "DownloadProgressText",
            "DownloadDeferredTextBlock",
            "ExitDownloadDeferredButton",
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            for aid in prompt_aids:
                if self._find_aid(aid) is not None:
                    raise LiveCaptionsError(
                        "Windows 实时字幕正在等待下载/设置语言文件：请先按 Win+Ctrl+L 打开实时字幕，"
                        "在「设置 → 更改语言」里选好语言并等待下载完成，再开始同传；"
                        "也可以把「语音识别」改选「本地流式 ASR」"
                    )
            cont = self._find_aid("ContinueButton")
            if cont is not None:
                try:
                    pattern = cont.GetInvokePattern()
                    if pattern is not None:
                        pattern.Invoke()
                except Exception:  # noqa: BLE001 - 元素正在切页
                    pass
                time.sleep(0.45)
                continue
            ready = self._find_aid("ReadyToCaptionTextBlock")
            if ready is not None:
                # 选了未安装的语言时，点「继续」后会先短暂显示 Ready，再切到下载语言页——
                # 所以 Ready 必须稳定存在一会儿、且没有下载/继续按钮，才能认为真的就绪。
                time.sleep(0.75)
                for aid in prompt_aids:
                    if self._find_aid(aid) is not None:
                        raise LiveCaptionsError(
                            "Windows 实时字幕正在等待下载/设置语言文件：请先按 Win+Ctrl+L 打开实时字幕，"
                            "在「设置 → 更改语言」里选好语言并等待下载完成，再开始同传；"
                            "也可以把「语音识别」改选「本地流式 ASR」"
                        )
                if self._find_aid("ContinueButton") is not None:
                    continue
                ready2 = self._find_aid("ReadyToCaptionTextBlock")
                if ready2 is not None:
                    try:
                        self.language_name = parse_ready_language(ready2.Name)
                    except Exception:  # noqa: BLE001
                        self.language_name = ""
                    return
                continue
            cap = self._find_aid(_CAPTION_AID)
            if cap is not None:
                # CaptionsTextBlock 已出现（哪怕暂时为空）说明实时字幕已进入聆听状态，
                # 不在引导页；不要干等 5s 超时。
                return
            time.sleep(0.15)

    def _find_caption(self):
        """在窗口树里按 AutomationId 找 CaptionsTextBlock（不阻塞等待）。"""
        return self._find_aid(_CAPTION_AID)

    def _read_no_raise(self) -> str:
        try:
            return self.read_text()
        except Exception:  # noqa: BLE001
            return ""

    def read_text(self) -> str:
        """读取当前字幕全文（滚动缓冲）；没有字幕/元素暂时不在时返回 ""。不抛异常。"""
        if self._win is None:
            return ""
        for attempt in range(2):
            cap = self._caption
            try:
                if cap is None:
                    cap = self._find_caption()
                    if cap is None:
                        return ""
                    self._caption = cap
                return str(cap.Name or "")
            except Exception:  # noqa: BLE001 - 元素被重建/窗口关闭：重扫一次
                self._caption = None
                if attempt == 0:
                    time.sleep(0.03)
        return ""

    # ---------------------------------------------------------------- 隐藏/恢复
    def _hide_window(self) -> None:
        if not self._hwnd:
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            self._orig_ex = _get_exstyle(self._hwnd)
            self._was_iconic = bool(user32.IsIconic(self._hwnd))
            self._was_visible = bool(user32.IsWindowVisible(self._hwnd))
            _set_exstyle(self._hwnd, self._orig_ex | _WS_EX_TOOLWINDOW)
            user32.ShowWindow(self._hwnd, _SW_MINIMIZE)
            self._hidden = True
        except Exception:  # noqa: BLE001
            self._hidden = False

    def _restore_window(self, *, force: bool = False) -> None:
        if not self._hidden or not self._hwnd:
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            ex = _get_exstyle(self._hwnd)
            _set_exstyle(self._hwnd, ex & ~_WS_EX_TOOLWINDOW)
            # 原来就是最小化/隐藏的：只撤销 TOOLWINDOW，不强行弹出来
            if force or (self._was_visible and not self._was_iconic):
                user32.ShowWindow(self._hwnd, _SW_RESTORE)
            self._hidden = False
        except Exception:  # noqa: BLE001
            pass

    def restore_window(self) -> None:
        """把被我们隐藏的实时字幕窗口恢复（不停止 reader 的读取状态）。"""
        self._restore_window(force=True)

    def stop(self, *, restore: bool = True) -> None:
        """结束读取；默认把窗口恢复原状。不杀 LiveCaptions，不访问 UIA（可从任意线程调）。"""
        if restore:
            self._restore_window(force=False)
        else:
            self._hidden = False
        self._started = False
        self._win = None
        self._caption = None
        self._hwnd = 0
        self._auto = None
        self.language_name = ""


# ============================================================================
# 断句状态机（纯 Python）
# ============================================================================

_CJK_EOS = "。！？…"
_ASCII_EOS = ".!?"
_CLOSERS = "\"'”’»)]}）】」』"
_EOS_ALL = _CJK_EOS + _ASCII_EOS
_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def _normalize(text: str) -> str:
    """换行/多空白规整；中文之间不留空格，英文之间保留一个空格。"""
    if not isinstance(text, str):
        return ""
    s = text.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").replace("\u202f", " ")
    s = re.sub(r"[ \t\f\v]+", " ", s)
    s = re.sub(r"\s*\n\s*", " ", s)
    # 中文（含中文标点）之间被 WLC 的换行/空白隔开的，合成无空格
    s = re.sub(
        r"(?<=[\u3400-\u9fff\uf900-\ufaff。！？，、；：]) (?=[\u3400-\u9fff\uf900-\ufaff。！？，、；：])",
        "",
        s,
    )
    return s.strip()


def split_sentences(text: str) -> tuple[list[str], str]:
    """把规整后的全文切成 ``(完整句子列表, 尾部未完成)``（尽量保留原标点）。"""
    text = _normalize(text)
    if not text:
        return [], ""
    out: list[str] = []
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in _CJK_EOS:
            j = i + 1
            while j < n and text[j] in _EOS_ALL:
                j += 1
            while j < n and text[j] in _CLOSERS:
                j += 1
            if j >= n or text[j].isspace() or _CJK_RE.match(text[j]):
                seg = text[start:j].strip()
                if seg:
                    out.append(seg)
                while j < n and text[j].isspace():
                    j += 1
                start = j
                i = j
                continue
            i += 1
            continue
        if ch in _ASCII_EOS:
            j = i + 1
            while j < n and text[j] in _EOS_ALL:
                j += 1
            k = j
            while k < n and text[k] in _CLOSERS:
                k += 1
            nxt = text[k] if k < n else ""
            if k >= n or nxt.isspace() or _CJK_RE.match(nxt):
                seg = text[start:k].strip()
                if seg:
                    out.append(seg)
                while k < n and text[k].isspace():
                    k += 1
                start = k
                i = k
                continue
            i += 1
            continue
        i += 1
    tail = text[start:].strip()
    return out, tail


def _key(text: str) -> str:
    return " ".join((text or "").split()).casefold()


class LiveCaptionsStream:
    """把 WLC 的滚动全文快照切成 ``partial`` / ``final`` 事件（纯状态机）。

    ``update(full_text, now)`` 返回事件列表（按发生顺序）：``("final", text)`` 可送去翻译；
    ``("partial", text)`` 是当前未完成句。要点：

    - **稳定窗口** ``stable_s``：一个完整句要连续保持 unchanged 这么久才 final，避免
      WLC 晚到的标点/大小写/断句修订被当成两个句子重复翻译。
    - **滚动残片**：缓冲区从左边裁掉后，开头可能是上句的尾巴（比如 ``he system runs...``）；
      若它是最近 final / 当前 partial / 基线句子的后缀，就丢弃不翻。
    - **idle flush**：partial 超过 ``idle_flush_s`` 不变（或超过 ``max_partial_chars``）时，
      先把它当 final 送翻；之后 WLC 若补上标点/续写同一个句子，只翻“新增的后缀”，
      不把已翻过的前缀重复送翻。
    - ``reset(initial_text)`` 把初始快照（旧字幕）按顺序视为基线，不翻旧句；新说的同样
      的句子仍会翻（基线逐句消耗，而不是按文本永久去重）。
    - 同一滚动缓冲里已发过的句子不会重复发；句子滚出缓冲后，再次说同样的句子仍可再发。
    """

    def __init__(
        self,
        *,
        stable_s: float = 1.2,
        idle_flush_s: float = 2.4,
        max_partial_chars: int = 220,
    ) -> None:
        self.stable_s = max(0.0, float(stable_s))
        self.idle_flush_s = max(0.1, float(idle_flush_s))
        self.max_partial_chars = max(20, int(max_partial_chars))
        self._baseline: list[str] = []
        self._baseline_texts: list[str] = []
        self._emitted: set[str] = set()
        self._first_seen: dict[str, float] = {}
        self._last_partial = ""
        self._partial_text = ""
        self._partial_since = 0.0
        self._idle_flushed = ""
        self._recent_finals: list[str] = []
        self._prev_raw = ""
        self.reset("")

    # ---------------------------------------------------------------- 状态
    def reset(self, initial_text: str = "") -> None:
        raw = _normalize(initial_text)
        complete, partial = split_sentences(raw)
        self._baseline = [_key(s) for s in complete]
        self._baseline_texts = list(complete)
        self._emitted = set()
        self._first_seen = {}
        self._last_partial = ""
        self._partial_text = partial
        self._partial_since = 0.0
        self._idle_flushed = ""
        self._recent_finals = []
        self._prev_raw = raw

    # ---------------------------------------------------------------- 工具
    def _recent_texts(self) -> list[str]:
        out = list(self._recent_finals[-6:])
        out.extend(self._baseline_texts[-3:])
        if self._last_partial:
            out.append(self._last_partial)
        if self._partial_text:
            out.append(self._partial_text)
        return out

    def _looks_like_fragment(self, sentence: str) -> bool:
        """句首残片判断：完整句是某个最近句子/partial 的严格后缀。"""
        k = sentence.casefold()
        if len(k) < 8:
            return False
        for other in self._recent_texts():
            o = other.casefold().strip()
            if len(k) < len(o) and o.endswith(k):
                return True
        return False

    @staticmethod
    def _strip_leading_noise(text: str) -> str:
        return text.strip().lstrip(" ,，;；:：")

    # ---------------------------------------------------------------- 主更新
    def update(self, full_text: str, now: float) -> list[tuple[str, str]]:
        now = float(now)
        raw = _normalize(full_text)
        events: list[tuple[str, str]] = []

        if not raw:
            had_partial = bool(self._last_partial or self._partial_text)
            if self._prev_raw or had_partial:
                self.reset("")
                if had_partial:
                    events.append(("partial", ""))
            self._prev_raw = raw
            return events

        complete, partial = split_sentences(raw)
        keys = [_key(s) for s in complete]
        cur_set = set(keys)

        # 1) 基线消耗：开头的完整句按顺序匹配基线（旧字幕），不翻
        candidates: list[tuple[str, str]] = []
        bi = 0
        for k, s in zip(keys, complete):
            if bi < len(self._baseline):
                try:
                    idx = self._baseline.index(k, bi)
                except ValueError:
                    idx = -1
                if idx >= 0:
                    bi = idx + 1
                    continue
            candidates.append((k, s))

        # 2) 清理：滚出缓冲的 emitted / 未稳定句不再保留
        self._emitted &= cur_set
        for k in list(self._first_seen):
            if k not in cur_set:
                del self._first_seen[k]

        # 3) 句首残片（滚动裁头）丢弃
        if candidates:
            k0, s0 = candidates[0]
            if (
                k0 not in self._emitted
                and k0 not in self._first_seen
                and self._looks_like_fragment(s0)
            ):
                self._emitted.add(k0)
                candidates = candidates[1:]

        # 4) 稳定窗口 → final
        for k, s in candidates:
            if k in self._emitted:
                continue
            first = self._first_seen.get(k)
            if first is None:
                self._first_seen[k] = now
                first = now
            if now - first < self.stable_s:
                continue
            # 若此前 idle flush 已翻过这句的前缀，只发新增后缀
            emit_text = s
            emit_key = k
            prefix_used = False
            if self._idle_flushed and s.casefold().startswith(self._idle_flushed.casefold()):
                rest = self._strip_leading_noise(s[len(self._idle_flushed) :])
                prefix_used = True
                if not rest or all(ch in _EOS_ALL + ",，;；:：" for ch in rest):
                    rest = ""
                emit_text = rest
                emit_key = _key(rest) if rest else ""
            self._emitted.add(k)
            self._first_seen.pop(k, None)
            if prefix_used:
                self._idle_flushed = ""
            if emit_text:
                if emit_key:
                    self._emitted.add(emit_key)
                events.append(("final", emit_text))
                self._recent_finals.append(s)
                if len(self._recent_finals) > 12:
                    del self._recent_finals[:-12]

        # 5) partial（含 idle flush 后的剩余部分）
        base_partial = partial.strip()
        eff_partial = base_partial
        if self._idle_flushed:
            pref_cf = self._idle_flushed.casefold()
            if base_partial.casefold().startswith(pref_cf):
                eff_partial = self._strip_leading_noise(
                    base_partial[len(self._idle_flushed) :]
                )
            elif any(s.casefold().startswith(pref_cf) for s in complete):
                # 已 idle flush 的那句刚变成完整句（还在等稳定），先保留前缀，
                # 等 final 阶段只发新增的后缀；其余尾句照常显示。
                eff_partial = base_partial
            else:
                self._idle_flushed = ""

        if eff_partial != self._partial_text or eff_partial != self._last_partial:
            if eff_partial != self._last_partial:
                events.append(("partial", eff_partial))
                self._last_partial = eff_partial
                self._partial_since = now
        self._partial_text = eff_partial

        # idle flush / 超长 partial 强制 final（之后只翻新增部分）
        if eff_partial and (
            now - self._partial_since >= self.idle_flush_s
            or len(eff_partial) >= self.max_partial_chars
        ):
            combined = (self._idle_flushed + " " + eff_partial).strip() if self._idle_flushed else eff_partial
            self._idle_flushed = combined
            events.append(("final", eff_partial))
            self._recent_finals.append(combined)
            if len(self._recent_finals) > 12:
                del self._recent_finals[:-12]
            self._last_partial = ""
            self._partial_text = ""
            self._partial_since = now
            events.append(("partial", ""))

        self._prev_raw = raw
        return events


__all__ += []
