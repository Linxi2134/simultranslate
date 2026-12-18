"""窗口声音采集：按窗口所属进程抓声音（proc-tap），失败时回退到扬声器 loopback。

背景：系统声音（WASAPI loopback）只能抓默认扬声器；目标软件把声音播到别的输出
设备时，默认 loopback 录到的只有静音。``WindowAudioSource`` 先用 proc-tap 的进程
回环（Windows 10 20H1+）直接抓「该进程」的音频；进程直采不可用时按以下顺序回退：

1. ``endpoint``：用 pycaw 找到目标进程当前活跃的音频会话，取会话 Identifier 中
   ``|`` 之前的端点 id（与 soundcard 的 speaker id 相同），再用 ``LoopbackSource``
   抓那个扬声器（会混入该扬声器上其他软件的声音）；
2. ``loopback``：直接抓默认扬声器的系统声音。

proc-tap 对 Windows 的承诺：回调数据恒为 48 kHz / 立体声 / float32 小端 PCM
（原生格式不是 float32 时它内部用 scipy 转码；本机原生即该格式，无需 scipy）。
本模块把回调字节混成单声道并用 3 抽头滑动平均抗混叠降到 16 kHz，按 ``block_ms``
凑块后交给基类队列，``read()`` 契约与其它音源一致。

pycaw / psutil / proctap 全部懒加载：numpy-only 的 CI 里本模块照常可导入，可用
假会话 / 假采集器单测，不需要声卡、Qt 或真实窗口。
"""
from __future__ import annotations

import importlib.util
import logging
import queue
import sys
from typing import Any

import numpy as np

from app.engine import audio as audio_mod
from app.engine.audio import SAMPLE_RATE, AudioSource
from app.models import AudioDeviceInfo

logger = logging.getLogger(__name__)

__all__ = [
    "WindowAudioSource",
    "window_pid",
    "process_name",
    "locate_process_endpoint",
    "proctap_available",
]

# proc-tap（Windows 后端）向回调承诺的标准格式
PROCTAP_SAMPLE_RATE = 48000
PROCTAP_CHANNELS = 2
_RAW_QUEUE_CHUNKS = 256  # 回调 → 采集线程原始块队列上限（10ms/块 ≈ 2.5s，防止内存无界）
_ACTIVE_SESSION_STATE = 1  # IAudioSessionState：1 = Active（0=Inactive，2=Expired）

# 测试可注入的替身：默认 None 表示运行时从 proctap.core 懒加载真正的 ProcessAudioCapture。
ProcessAudioCapture: Any = None


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# ------------------------------------------------------------------ 窗口 / 进程
def window_pid(hwnd: int) -> int:
    """窗口句柄 → 所属进程 PID；hwnd 无效 / 非 Windows / 查询失败一律返回 0（不抛异常）。

    正常路径用 ``window_capture.list_windows``（公开接口，UI 的窗口列表也来自它）按
    hwnd 匹配；窗口被枚举条件过滤（无标题、工具窗口等）时退回 Win32
    ``GetWindowThreadProcessId``（先试 window_capture 的封装，再直接 ctypes）。
    """
    h = _as_int(hwnd, 0)
    if h <= 0 or sys.platform != "win32":
        return 0
    try:
        from app.engine import window_capture
    except Exception:  # noqa: BLE001 - 窗口模块缺失时仍尝试直接调 Win32
        window_capture = None
    if window_capture is not None:
        try:
            check = getattr(window_capture, "is_window", None)
            if callable(check) and not check(h):
                return 0
        except Exception:  # noqa: BLE001
            pass
        try:
            for info in window_capture.list_windows(include_minimized=True):
                if _as_int(getattr(info, "hwnd", 0), 0) == h:
                    pid = _as_int(getattr(info, "pid", 0), 0)
                    if pid > 0:
                        return pid
        except Exception:  # noqa: BLE001
            pass
        pid_of = getattr(window_capture, "_pid_of", None)
        if callable(pid_of):
            try:
                pid = _as_int(pid_of(h), 0)
                if pid > 0:
                    return pid
            except Exception:  # noqa: BLE001
                pass
    try:
        import ctypes

        pid = ctypes.c_ulong(0)
        ctypes.windll.user32.GetWindowThreadProcessId(ctypes.c_void_p(h), ctypes.byref(pid))
        return int(pid.value)
    except Exception:  # noqa: BLE001
        return 0


def process_name(pid: int) -> str:
    """PID → 可执行文件名（如 ``cloudmusic.exe``）；已退出 / 取不到返回 ""。"""
    pid = _as_int(pid, 0)
    if pid <= 0:
        return ""
    try:
        import psutil

        return str(psutil.Process(pid).name() or "")
    except Exception:  # noqa: BLE001 - psutil 缺失或进程已退出：退回 Win32 查询
        pass
    try:
        from app.engine import window_capture

        getter = getattr(window_capture, "_process_name", None)
        if callable(getter):
            return str(getter(pid) or "")
    except Exception:  # noqa: BLE001
        pass
    return ""


def proctap_available() -> bool:
    """proc-tap（含 Windows 原生扩展）是否可导入；非 Windows / 未安装 / 探测异常均 False。"""
    if sys.platform != "win32":
        return False
    try:
        if importlib.util.find_spec("proctap") is None:
            return False
        # 只找扩展的 spec，不真正导入后端（避免触发它的 scipy 检测日志与 COM 初始化）
        return importlib.util.find_spec("proctap._native") is not None
    except Exception:  # noqa: BLE001 - 半安装 / 包损坏等一律当不可用
        return False


# ------------------------------------------------------------------ 进程 → 扬声器端点
def _session_speaker_id(identifier: Any) -> str:
    """会话 Identifier → 扬声器端点 id（``|`` 之前的部分）；格式不对返回 ""。"""
    if not isinstance(identifier, str):
        return ""
    return identifier.split("|", 1)[0].strip()


def _read_session(session: Any) -> tuple[int, str, int, str] | None:
    """读取一个音频会话：``(pid, 进程名, 状态, 扬声器端点 id)``；字段异常返回 None。"""
    try:
        proc = getattr(session, "Process", None)
        pid = 0
        name = ""
        if proc is not None:
            pid = _as_int(getattr(proc, "pid", 0), 0)
            if pid <= 0:
                pid = _as_int(getattr(session, "ProcessId", 0), 0)
            try:
                name = str(proc.name() or "")
            except Exception:  # noqa: BLE001 - 进程已退出取不到名字，不影响 pid 匹配
                name = ""
        else:
            pid = _as_int(getattr(session, "ProcessId", 0), 0)
        state = _as_int(getattr(session, "State", -1), -1)
        speaker = _session_speaker_id(getattr(session, "Identifier", None))
        return pid, name, state, speaker
    except Exception:  # noqa: BLE001 - 单个坏会话不能拖垮整个定位
        return None


def _live_sessions() -> list[Any] | None:
    """枚举本机所有渲染端点上的音频会话（pycaw；不可用/COM 失败返回 None）。

    只在调用线程里懒加载 pycaw/comtypes，不缓存 COM 对象。先遍历全部渲染端点
    （这样软件把声音播到非默认扬声器时也能定位到），拿不到时退回 pycaw 默认端点
    的 ``GetAllSessions()``。
    """
    try:
        from pycaw.utils import AudioSession, AudioUtilities
    except Exception as exc:  # noqa: BLE001 - 未安装 pycaw / comtypes 在该线程初始化失败
        logger.info("pycaw 不可用，跳过按进程定位扬声器: %s", exc)
        return None
    sessions: list[Any] = []
    try:
        from pycaw.api.audiopolicy import IAudioSessionControl2
        from pycaw.constants import EDataFlow

        devices = AudioUtilities.GetAllDevices(data_flow=EDataFlow.eRender.value)
        for dev in devices or []:
            try:
                enumerator = dev.AudioSessionManager.GetSessionEnumerator()
                for i in range(int(enumerator.GetCount())):
                    ctl = enumerator.GetSession(i)
                    if ctl is None:
                        continue
                    ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                    if ctl2 is not None:
                        sessions.append(AudioSession(ctl2))
            except Exception:  # noqa: BLE001 - 未插入/未激活端点会抛 COMError：跳过该端点
                continue
    except Exception as exc:  # noqa: BLE001 - 枚举端点失败：下面退回默认端点
        logger.info("枚举渲染端点失败，改用默认端点会话: %s", exc)
    if sessions:
        return sessions
    try:
        return list(AudioUtilities.GetAllSessions())
    except Exception as exc:  # noqa: BLE001
        logger.info("读取默认端点音频会话失败: %s", exc)
        return None


def locate_process_endpoint(
    pid: int,
    process_name: str = "",
    *,
    _sessions: Any = None,
) -> str | None:
    """找到目标进程正在使用的扬声器端点 id（可直接当 soundcard 的 loopback 设备 id）。

    只看**活跃**会话（``State == 1``）；Inactive（0）/ Expired（2）不参与匹配。
    优先级：pid 完全相同 → 进程名相同（忽略大小写与首尾空白）。同一进程在多个
    扬声器上都有活跃会话时取先枚举到的那个。无匹配 / pycaw 不可用返回 ``None``。

    ``_sessions`` 供测试传入假会话序列（每项需有 ``.Process``（含 ``.pid`` 与
    ``.name()``）、``.State``、``.Identifier``）；为 None 时才调用 ``_live_sessions()``。
    标识符形如 ``"{0.0.0.00000000}.{guid}|\\Device\\...``，``|`` 之前即扬声器端点 id。
    """
    target_pid = _as_int(pid, 0)
    target_name = str(process_name or "").strip().casefold()
    if _sessions is None:
        try:
            raw_sessions = _live_sessions()
        except Exception:  # noqa: BLE001 - COM/驱动异常一律当定位失败
            raw_sessions = None
    else:
        raw_sessions = _sessions
    if not raw_sessions:
        return None
    try:
        items = list(raw_sessions)
    except Exception:  # noqa: BLE001
        return None
    active: list[tuple[int, str, str]] = []
    for session in items:
        info = _read_session(session)
        if info is None:
            continue
        spid, name, state, speaker = info
        if state != _ACTIVE_SESSION_STATE or not speaker:
            continue
        active.append((spid, name.strip().casefold(), speaker))
    if target_pid > 0:
        for spid, _, speaker in active:
            if spid == target_pid:
                return speaker
    if target_name:
        for _, name, speaker in active:
            if name and name == target_name:
                return speaker
    return None


# ------------------------------------------------------------------ 48k 立体声 PCM → 16k 单声道
def _downmix_to_16k(samples, src_rate: int = PROCTAP_SAMPLE_RATE) -> np.ndarray:
    """单声道 float32 → 16 kHz：整数倍降采样用滑动平均抗混叠，其余走线性插值。"""
    mono = np.asarray(samples, dtype=np.float32).reshape(-1)
    if mono.size == 0:
        return np.zeros(0, dtype=np.float32)
    rate = _as_int(src_rate, 0)
    if rate <= 0 or rate == SAMPLE_RATE:
        return np.ascontiguousarray(mono, dtype=np.float32)
    factor = rate // SAMPLE_RATE
    if rate > SAMPLE_RATE and rate % SAMPLE_RATE == 0 and factor >= 2:
        # 例如 48k→16k：每 factor 个连续采样取均值（3 抽头盒式低通 + 抽取），
        # 比直接抽取/线性插值更不容易把 8 kHz 以上的分量混叠进语音频带。
        usable = (mono.size // factor) * factor
        if usable <= 0:
            return np.zeros(0, dtype=np.float32)
        return mono[:usable].reshape(-1, factor).mean(axis=1, dtype=np.float32)
    return audio_mod.resample_linear(mono, rate, SAMPLE_RATE)


def _decode_process_chunk(
    data,
    src_rate: int = PROCTAP_SAMPLE_RATE,
    channels: int = PROCTAP_CHANNELS,
) -> np.ndarray:
    """proc-tap 回调的一块原始 PCM（48k 立体声 float32 小端）→ 16k 单声道 float32。"""
    try:
        raw = np.frombuffer(data, dtype="<f4")
    except (TypeError, ValueError):
        return np.zeros(0, dtype=np.float32)
    if raw.size == 0:
        return np.zeros(0, dtype=np.float32)
    ch = max(1, _as_int(channels, 1))
    usable = (raw.size // ch) * ch
    if usable <= 0:
        return np.zeros(0, dtype=np.float32)
    frames = raw[:usable].reshape(-1, ch)
    mono = frames.mean(axis=1, dtype=np.float32) if ch > 1 else np.asarray(frames[:, 0], dtype=np.float32)
    return _downmix_to_16k(mono, src_rate)


def _load_process_capture():
    """加载 proc-tap 的 ``ProcessAudioCapture``（不可用时抛 ImportError 等原始异常）。"""
    from proctap.core import ProcessAudioCapture as cls

    return cls


def _close_capture(cap: Any) -> None:
    """安静地停掉/关闭 proc-tap 采集器（stop 与 close 都可能尚未执行或抛错）。"""
    for name in ("stop", "close"):
        fn = getattr(cap, name, None)
        if callable(fn):
            try:
                fn()
            except Exception:  # noqa: BLE001 - 清理失败不影响停用/回退
                logger.debug("关闭进程声音捕获时出错", exc_info=True)


# ------------------------------------------------------------------ 音源
class WindowAudioSource(AudioSource):
    """按窗口（或直接按进程）采集声音；proc-tap 不可用时按端点回退（见模块说明）。

    * ``hwnd`` 仅用于解析目标进程（显式 ``pid > 0`` 时优先用 ``pid``）；``title`` 只作日志用途。
    * ``capture_mode``：``"process"``（proc-tap 进程直采）、``"endpoint"``（回退到该
      软件正在使用的扬声器的系统声音）、``"loopback"``（回退到默认扬声器）、``""``（未启动）。
    * ``fallback_note``：发生回退时的中文说明；正常直采为空串。
    * ``allow_fallback=False`` 时不做任何回退：目标进程找不到 / proc-tap 不可用或启动
      失败都直接抛 ``RuntimeError("无法捕获窗口声音：…")``。
    """

    def __init__(
        self,
        hwnd: int = 0,
        pid: int = 0,
        title: str = "",
        block_ms: int = 100,
        allow_fallback: bool = True,
    ) -> None:
        super().__init__(block_ms=block_ms)
        self.hwnd: int = _as_int(hwnd, 0)
        self.pid: int = _as_int(pid, 0)
        self.title: str = str(title or "")
        self.allow_fallback: bool = bool(allow_fallback)
        self.target_pid: int = 0
        self.target_name: str = ""
        self.capture_mode: str = ""
        self.fallback_note: str = ""
        self._cap: Any = None
        self._delegate: AudioSource | None = None
        self._raw_q: queue.Queue[Any] | None = None

    def __repr__(self) -> str:
        return (
            f"WindowAudioSource(mode={self.capture_mode!r}, pid={self.target_pid}, "
            f"running={self._running}, blocks={self.blocks}, frames={self.frames}, "
            f"dropped={self.dropped})"
        )

    # -- 生命周期 ------------------------------------------------------
    def start(self) -> None:
        if self._running:
            return
        self._stop.clear()
        self._error = None
        self.capture_mode = ""
        self.fallback_note = ""
        self._cap = None
        self._delegate = None
        self._raw_q = None
        self.target_pid = self._resolve_target_pid()
        self.target_name = process_name(self.target_pid) if self.target_pid > 0 else ""
        reason = ""
        if self.target_pid <= 0:
            reason = "未找到窗口对应的进程（窗口可能已关闭）"
        else:
            cap, reason = self._try_start_process_capture(self.target_pid)
            if cap is not None:
                self._cap = cap
                self.capture_mode = "process"
                self._spawn(self._capture_loop)
                return
        if not self.allow_fallback:
            raise RuntimeError(f"无法捕获窗口声音：{reason or '未找到目标窗口对应的进程'}")
        self._start_fallback(reason or "进程声音捕获不可用")

    def stop(self) -> None:
        """快速停止：先停 proc-tap（其 stop 自带 ≤1s join）与回退音源，再收尾采集线程。"""
        self._stop.set()
        cap = self._cap
        self._cap = None
        if cap is not None:
            _close_capture(cap)
        delegate = self._delegate
        self._delegate = None
        if delegate is not None:
            try:
                delegate.stop()
            except Exception:  # noqa: BLE001
                pass
        super().stop()

    # -- 内部：解析目标 / 进程直采 ---------------------------------------
    def _resolve_target_pid(self) -> int:
        if self.pid > 0:
            return self.pid
        if self.hwnd > 0:
            return window_pid(self.hwnd)
        return 0

    def _try_start_process_capture(self, pid: int) -> tuple[Any | None, str]:
        """尝试启动 proc-tap；成功返回 ``(cap, "")``，失败返回 ``(None, 中文原因)``。"""
        factory = ProcessAudioCapture
        if factory is None:
            try:
                factory = _load_process_capture()
            except Exception as exc:  # noqa: BLE001 - 未安装 / 原生扩展导入失败 / 非 Windows
                return None, f"进程声音捕获组件 proc-tap 不可用（{exc}）"
        raw_q: queue.Queue[Any] = queue.Queue(maxsize=_RAW_QUEUE_CHUNKS)
        cap: Any = None
        try:
            self._raw_q = raw_q  # 回调可能在 start() 返回前就到达
            cap = factory(pid, on_data=self._on_process_data)
            cap.start()
            return cap, ""
        except Exception as exc:  # noqa: BLE001 - OSError / RuntimeError / ImportError 等
            logger.info("proc-tap 启动失败（pid=%s），尝试回退扬声器: %s", pid, exc)
            self._raw_q = None
            if cap is not None:
                _close_capture(cap)
            return None, f"进程声音捕获启动失败（{exc}）"

    def _on_process_data(self, data: Any, num_frames: int = -1) -> None:
        """proc-tap 回调（原生采集线程）：只把原始字节放进有界队列，重活交给采集线程。

        ``num_frames`` 目前恒为 -1，不能依赖；帧数由字节长度推算。
        """
        _ = num_frames
        if self._stop.is_set() or not data:
            return
        q = self._raw_q
        if q is None:
            return
        try:
            q.put_nowait(data if isinstance(data, (bytes, bytearray, memoryview)) else bytes(data))
        except queue.Full:
            self.dropped += 1
        except Exception:  # noqa: BLE001 - 回调里绝不能抛异常
            pass

    def _capture_loop(self) -> None:
        """采集线程：取回调原始块 → 48k 立体声混成 16k 单声道 → 按 block_ms 凑整块入队。"""
        raw_q = self._raw_q
        if raw_q is None:
            return
        need = max(1, int(SAMPLE_RATE * self.block_ms / 1000.0))
        pending = np.zeros(0, dtype=np.float32)
        while not self._stop.is_set():
            try:
                data = raw_q.get(timeout=0.1)
            except queue.Empty:
                continue
            if data is None:
                break
            pcm = _decode_process_chunk(data)
            if pcm.size == 0:
                continue
            pending = np.concatenate((pending, pcm)) if pending.size else pcm
            while pending.size >= need:
                self._push(pending[:need].copy())
                pending = pending[need:]

    # -- 内部：回退到扬声器 loopback --------------------------------------
    def _start_fallback(self, reason: str) -> None:
        """proc-tap 不可用：先试目标进程所在扬声器，再退回默认扬声器。"""
        # (a) 定位目标进程正在使用的扬声器端点 → 用 LoopbackSource 抓那个扬声器
        if self.target_pid > 0:
            speaker_id = None
            try:
                speaker_id = locate_process_endpoint(self.target_pid, self.target_name)
            except Exception as exc:  # noqa: BLE001 - pycaw/COM 任何异常都直接走下一级回退
                logger.info("按进程定位扬声器失败: %s", exc)
            if speaker_id:
                dev = AudioDeviceInfo(
                    id=speaker_id,
                    name="所选窗口的播放设备",
                    is_loopback=True,
                    is_default=False,
                    channels=2,
                )
                try:
                    delegate = audio_mod.LoopbackSource(
                        device=dev, block_ms=self.block_ms, allow_fallback=True
                    )
                    delegate.start()
                except Exception as exc:  # noqa: BLE001 - 指定端点打不开：继续回退默认扬声器
                    logger.info("按进程定位到的扬声器打不开，继续回退默认扬声器: %s", exc)
                    reason = f"{reason}；该软件所在扬声器打不开（{exc}）"
                else:
                    self._delegate = delegate
                    self.capture_mode = "endpoint"
                    self.fallback_note = (
                        f"{reason}；已改为采集该软件正在使用的扬声器声音"
                        "（会混入该扬声器上其他软件的声音）"
                    )
                    self._spawn(self._pump_delegate_loop)
                    return
        # (b) 默认扬声器 loopback（设备打不开时 LoopbackSource 自己还会再试其它扬声器）
        try:
            delegate = audio_mod.LoopbackSource(block_ms=self.block_ms)
            delegate.start()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"无法捕获窗口声音：{reason}；回退默认扬声器也失败：{exc}") from exc
        self._delegate = delegate
        self.capture_mode = "loopback"
        self.fallback_note = f"{reason}；已改用默认扬声器（系统声音）"
        self._spawn(self._pump_delegate_loop)

    def _pump_delegate_loop(self) -> None:
        """回退模式下的采集线程：把回退音源的块搬进自己的队列（统一 read/统计口径）。"""
        delegate = self._delegate
        if delegate is None:
            return
        while not self._stop.is_set():
            try:
                chunk = delegate.read(timeout=0.1)
            except Exception as exc:  # noqa: BLE001 - 回退音源的错误转成清晰中文
                if self._stop.is_set():
                    break
                raise RuntimeError(f"无法捕获窗口声音（回退扬声器采集失败）：{exc}") from exc
            if chunk is None:
                if getattr(delegate, "finished", False):
                    break
                continue
            self._push(np.asarray(chunk, dtype=np.float32).reshape(-1))
