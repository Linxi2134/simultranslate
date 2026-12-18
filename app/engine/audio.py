"""音频采集：系统声音（WASAPI loopback）/ 麦克风 / WAV 文件 / 窗口声音。

契约（docs/ARCH.md）::

    def list_devices(include_loopback: bool = True) -> list[AudioDeviceInfo]
    def default_loopback() -> AudioDeviceInfo | None
    class AudioSource:            # 抽象
        def start(self) -> None; def stop(self) -> None
        def read(self, timeout: float = 0.2) -> np.ndarray | None  # float32 mono 16k
    class LoopbackSource(AudioSource): __init__(device=None, block_ms: int = 100)
    class MicSource(AudioSource):      __init__(device=None, block_ms: int = 100)
    class WavFileSource(AudioSource):  __init__(path: str, realtime: bool = True, block_ms: int = 100)
    class WindowAudioSource(AudioSource):  # 见 window_audio.py；按窗口/进程抓声音
        __init__(hwnd: int = 0, pid: int = 0, title: str = "", block_ms: int = 100,
                 allow_fallback: bool = True)

实现要点：
- 后台采集线程 + ``queue.Queue`` 缓冲，``read()`` 非阻塞（超时返回 None；
  采集线程因异常退出后抛 ``RuntimeError``，不会静默空转），
  一次取走队列里所有已到达的块并拼接，避免落后累积。
- soundcard 的 WASAPI 客户端带 AUTOCONVERTPCM | SRC_DEFAULT_QUALITY 标志，
  所以 ``recorder(samplerate=16000)`` 由系统重采样到 16k；万一设备拒绝 16k，
  则退回原生采样率（48k/44.1k）再用 numpy 线性插值降采样。
- 立体声一律取均值转单声道。
"""
from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

import numpy as np

from app.config import AUDIO_SAMPLE_RATE
from app.models import AudioDeviceInfo

SAMPLE_RATE = AUDIO_SAMPLE_RATE  # 16000
_QUEUE_BLOCKS = 64  # 最多缓冲 64 块（100ms/块 → 6.4s）
_READ_ERROR_RETRIES = 3  # 连续读失败多少次才认定设备真的不可用
_READ_RETRY_WAIT = 0.05  # 瞬时读错误后的重试间隔（秒）

__all__ = [
    "SAMPLE_RATE",
    "list_devices",
    "default_loopback",
    "default_microphone",
    "find_device",
    "create_source",
    "to_mono",
    "resample_linear",
    "collect",
    "AudioSource",
    "LoopbackSource",
    "MicSource",
    "WavFileSource",
    "WindowAudioSource",  # noqa: F822 - 由模块级 __getattr__ 懒导出（避免与 window_audio 循环导入）
]


# ---------------------------------------------------------------- 工具函数
def _sc():
    try:
        import soundcard as sc  # noqa: PLC0415 - 延迟导入，未装时给出可读错误
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"soundcard 不可用: {exc}") from exc
    return sc


def to_mono(samples) -> np.ndarray:
    """任意 (N,) / (N,C) 转 float32 mono 一维（立体声取均值）。"""
    arr = np.asarray(samples)
    if arr.ndim > 1:
        arr = arr.reshape(arr.shape[0], -1).mean(axis=1)
    if arr.dtype != np.float32:
        arr = arr.astype(np.float32)
    return np.ascontiguousarray(arr, dtype=np.float32)


def resample_linear(samples, src_rate: int, dst_rate: int) -> np.ndarray:
    """numpy 线性插值重采样（单声道 float32）。"""
    x = to_mono(samples)
    if x.size == 0 or src_rate == dst_rate:
        return x
    n_dst = int(round(x.size * float(dst_rate) / float(src_rate)))
    if n_dst <= 0:
        return np.zeros(0, dtype=np.float32)
    if n_dst == 1:
        return x[:1].copy()
    src_idx = np.linspace(0.0, x.size - 1.0, n_dst, dtype=np.float64)
    return np.interp(src_idx, np.arange(x.size, dtype=np.float64), x).astype(np.float32)


def _default_ids(sc) -> tuple[str | None, str | None]:
    spk = mic = None
    try:
        spk = sc.default_speaker().id
    except Exception:  # noqa: BLE001 - 无输出设备
        pass
    try:
        mic = sc.default_microphone().id
    except Exception:  # noqa: BLE001
        pass
    return spk, mic


def list_devices(include_loopback: bool = True) -> list[AudioDeviceInfo]:
    """列出录音设备；loopback（系统声音）在前，默认设备优先。"""
    sc = _sc()
    spk_id, mic_id = _default_ids(sc)
    out: list[AudioDeviceInfo] = []
    if include_loopback:
        for spk in sc.all_speakers():
            try:
                ch = int(getattr(spk, "channels", 1) or 1)
            except Exception:  # noqa: BLE001
                ch = 1
            out.append(
                AudioDeviceInfo(
                    id=str(spk.id),
                    name=str(spk.name),
                    is_loopback=True,
                    is_default=(spk.id == spk_id),
                    channels=ch,
                )
            )
    for mic in sc.all_microphones(include_loopback=False):
        try:
            ch = int(getattr(mic, "channels", 1) or 1)
        except Exception:  # noqa: BLE001
            ch = 1
        out.append(
            AudioDeviceInfo(
                id=str(mic.id),
                name=str(mic.name),
                is_loopback=False,
                is_default=(mic.id == mic_id),
                channels=ch,
            )
        )
    # 稳定的排序：默认设备、loopback 优先，其余保持枚举顺序
    order = {(False, True): 0, (True, True): 1, (False, False): 2, (True, False): 3}
    indexed = list(enumerate(out))
    indexed.sort(key=lambda p: (order[(p[1].is_loopback, p[1].is_default)], p[0]))
    return [d for _, d in indexed]


def default_loopback() -> AudioDeviceInfo | None:
    """默认扬声器对应的 loopback 设备；没有默认扬声器时取第一个 loopback。"""
    devices = [d for d in list_devices(include_loopback=True) if d.is_loopback]
    if not devices:
        return None
    for d in devices:
        if d.is_default:
            return d
    return devices[0]


def default_microphone() -> AudioDeviceInfo | None:
    devices = [d for d in list_devices(include_loopback=False) if not d.is_loopback]
    for d in devices:
        if d.is_default:
            return d
    return devices[0] if devices else None


def find_device(device_id: str, include_loopback: bool = True) -> AudioDeviceInfo | None:
    """按 id 找设备；找不到返回 None。空 id 表示默认。"""
    if not device_id:
        return None
    for d in list_devices(include_loopback=include_loopback):
        if d.id == device_id:
            return d
    # 兜底：id 合法但不枚举列表里（例如枚举结果被筛选过）
    sc = _sc()
    try:
        mic = sc.get_microphone(str(device_id), include_loopback=include_loopback)
    except Exception:  # noqa: BLE001
        return None
    if mic is None:
        return None
    return AudioDeviceInfo(
        id=str(mic.id),
        name=str(mic.name),
        is_loopback=bool(getattr(mic, "isloopback", False)),
        is_default=False,
        channels=int(getattr(mic, "channels", 1) or 1),
    )


# ---------------------------------------------------------------- 采集基类
class AudioSource:
    """音频源基类：start() 起后台线程，read() 取最新块（float32 mono 16k）。"""

    def __init__(self, block_ms: int = 100) -> None:
        self.block_ms: int = max(10, int(block_ms))
        self.sample_rate: int = SAMPLE_RATE
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=_QUEUE_BLOCKS)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._error: str | None = None
        self.blocks = 0  # 已产出块数
        self.frames = 0  # 已产出采样点数
        self.dropped = 0  # 队列溢出丢弃块数

    # -- 生命周期 ------------------------------------------------------
    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def error(self) -> str | None:
        return self._error

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        self._stop.set()
        th = self._thread
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=2.0)
        self._thread = None
        self._running = False
        self._drain()

    def close(self) -> None:
        self.stop()

    def __enter__(self) -> "AudioSource":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    # -- 内部：线程管理 -------------------------------------------------
    def _spawn(self, target) -> None:
        if self._running:
            return
        self._stop.clear()
        self._error = None
        self._drain()
        self._thread = threading.Thread(target=self._guarded, args=(target,), daemon=True)
        self._thread.name = f"{type(self).__name__}-capture"
        self._running = True
        self._thread.start()

    def _guarded(self, target) -> None:
        try:
            target()
        except Exception as exc:  # noqa: BLE001 - 线程内异常不能静默吞掉
            self._error = f"{type(exc).__name__}: {exc}"
        finally:
            self._running = False

    def _drain(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def _push(self, block: np.ndarray, block_on_full: bool = False) -> None:
        if block is None or block.size == 0:
            return
        try:
            self._queue.put_nowait(block)
        except queue.Full:
            if block_on_full:
                try:
                    self._queue.put(block, timeout=1.0)
                    return
                except queue.Full:
                    pass
            try:  # 丢最旧的块，保证采集线程不停
                self._queue.get_nowait()
                self.dropped += 1
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(block)
            except queue.Full:
                self.dropped += 1
                return
        self.blocks += 1
        self.frames += int(block.size)

    # -- 取数据 --------------------------------------------------------
    def read(self, timeout: float = 0.2) -> np.ndarray | None:
        """取一块（以及队列里已到达的后续块）；超时且无数据返回 None。

        采集线程因异常退出（设备拔出 / WASAPI 报错）后，队列已空、源不再运行且
        留有错误信息时抛 ``RuntimeError``，避免调用方在"永远没有数据"的状态下
        空转。从未 ``start()``、正常播完（WavFileSource）或 ``stop()`` 之后仍返回
        None。
        """
        try:
            first = self._queue.get(timeout=max(0.0, float(timeout)))
        except queue.Empty:
            if self._error is not None and not self._running and self._thread is not None:
                raise RuntimeError(self._error) from None
            return None
        chunks = [first]
        for _ in range(31):
            try:
                chunks.append(self._queue.get_nowait())
            except queue.Empty:
                break
        if len(chunks) == 1:
            return first
        return np.concatenate(chunks)

    def read_all(self, timeout: float = 0.2) -> np.ndarray:
        """读一次并保证返回数组（无数据时返回空数组）。"""
        got = self.read(timeout)
        return got if got is not None else np.zeros(0, dtype=np.float32)

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(running={self._running}, blocks={self.blocks}, "
            f"frames={self.frames}, dropped={self.dropped})"
        )


class _DeviceSource(AudioSource):
    """基于 soundcard 的设备采集（loopback / 麦克风共用的录音线程）。"""

    is_loopback_required = False

    def __init__(
        self,
        device: AudioDeviceInfo | None = None,
        block_ms: int = 100,
        allow_fallback: bool = True,
    ) -> None:
        super().__init__(block_ms=block_ms)
        self.device: AudioDeviceInfo | None = device          # 实际使用的设备
        self.requested_device: AudioDeviceInfo | None = device  # 首选设备
        self.allow_fallback = bool(allow_fallback)
        self.fallback_note: str = ""
        self.recorder_rate: int = SAMPLE_RATE

    # 子类实现：默认设备 + 打开方式
    def _resolve_device(self) -> AudioDeviceInfo | None:
        raise NotImplementedError

    def _open_mic(self, sc, device: AudioDeviceInfo):
        raise NotImplementedError

    def start(self) -> None:
        if self.device is None:
            self.device = self._resolve_device()
        if self.requested_device is None:
            self.requested_device = self.device
        if self.device is None:
            kind = "系统声音(loopback)" if self.is_loopback_required else "麦克风"
            raise RuntimeError(f"没有可用的{kind}设备")
        if self.device.is_loopback != self.is_loopback_required:
            raise RuntimeError(
                f"设备类型不匹配: {self.device.name} (is_loopback={self.device.is_loopback})"
            )
        self._spawn(self._capture_loop)

    def _candidates(self) -> list[AudioDeviceInfo]:
        """首选设备 + （可回退时）同类型其他设备。"""
        first = self.device
        out: list[AudioDeviceInfo] = [first] if first is not None else []
        if not self.allow_fallback:
            return out
        try:
            others = [
                d
                for d in list_devices(include_loopback=self.is_loopback_required)
                if d.is_loopback == self.is_loopback_required and (first is None or d.id != first.id)
            ]
        except Exception:  # noqa: BLE001
            others = []
        return out + others

    def _open(self, mic):
        """优先 16k；失败则退回常见原生采样率，由 numpy 降采样。"""
        block16 = max(1, int(SAMPLE_RATE * self.block_ms / 1000))
        first_err: Exception | None = None
        try:
            return mic.recorder(samplerate=SAMPLE_RATE, blocksize=block16), SAMPLE_RATE, block16
        except Exception as exc:  # noqa: BLE001
            first_err = exc
        for rate in (48000, 44100):
            try:
                blk = max(1, int(rate * self.block_ms / 1000))
                return mic.recorder(samplerate=rate, blocksize=blk), rate, blk
            except Exception:  # noqa: BLE001
                continue
        raise RuntimeError(f"{type(first_err).__name__}: {first_err}") from first_err

    def _capture_loop(self) -> None:
        sc = _sc()
        errors: list[str] = []
        for cand in self._candidates():
            try:
                mic = self._open_mic(sc, cand)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{cand.name}: 找不到设备 ({exc})")
                continue
            if mic is None:
                errors.append(f"{cand.name}: 找不到设备")
                continue
            try:
                rec, rate, blocksize = self._open(mic)
            except Exception as exc:  # noqa: BLE001
                # 常见坑：某些 USB/蓝牙耳麦的 WASAPI 混音格式不是 float32，
                # soundcard 会直接抛 AssertionError（消息为空）。回退其它设备。
                errors.append(f"{cand.name}: 打不开 ({exc})")
                continue
            if self.device is not None and cand.id != self.device.id:
                self.fallback_note = f"设备 {self.device.name} 打不开，改用 {cand.name}"
            self.device = cand
            self.recorder_rate = rate
            need_resample = rate != SAMPLE_RATE
            with rec:
                read_errors = 0
                while not self._stop.is_set():
                    try:
                        data = rec.record(numframes=blocksize)
                    except Exception as exc:  # noqa: BLE001
                        if self._stop.is_set():
                            break
                        read_errors += 1
                        if read_errors <= _READ_ERROR_RETRIES:
                            # 驱动抖动/设备切换造成的瞬时读错误：稍等重试，别直接中断整条同传
                            self._stop.wait(_READ_RETRY_WAIT)
                            continue
                        raise RuntimeError(f"录音失败({cand.name}): {exc}") from exc
                    read_errors = 0
                    if data is None:  # 个别后端异常时会返回 None：跳过，不写入空块
                        continue
                    mono = to_mono(data)
                    if need_resample:
                        mono = resample_linear(mono, rate, SAMPLE_RATE)
                    self._push(mono)
            return
        kind = "系统声音(loopback)" if self.is_loopback_required else "麦克风"
        raise RuntimeError(f"没有可用的{kind}设备: " + "; ".join(errors or ["未枚举到设备"]))


class LoopbackSource(_DeviceSource):
    """系统声音采集（WASAPI loopback，默认扬声器）。"""

    is_loopback_required = True

    def __init__(
        self,
        device: AudioDeviceInfo | None = None,
        block_ms: int = 100,
        allow_fallback: bool = True,
    ) -> None:
        super().__init__(device=device, block_ms=block_ms, allow_fallback=allow_fallback)
        if self.device is None:
            self.device = default_loopback()

    def _resolve_device(self) -> AudioDeviceInfo | None:
        return default_loopback()

    def _open_mic(self, sc, device: AudioDeviceInfo):
        return sc.get_microphone(str(device.id), include_loopback=True)


class MicSource(_DeviceSource):
    """麦克风采集（默认录音设备，打不开时回退到其它麦克风）。"""

    is_loopback_required = False

    def __init__(
        self,
        device: AudioDeviceInfo | None = None,
        block_ms: int = 100,
        allow_fallback: bool = True,
    ) -> None:
        super().__init__(device=device, block_ms=block_ms, allow_fallback=allow_fallback)
        if self.device is None:
            self.device = default_microphone()

    def _resolve_device(self) -> AudioDeviceInfo | None:
        return default_microphone()

    def _open_mic(self, sc, device: AudioDeviceInfo):
        return sc.get_microphone(str(device.id), include_loopback=False)


class WavFileSource(AudioSource):
    """WAV 文件作为音源（16k 单声道，其他格式自动转换）。

    realtime=True 时按实时节奏产出（模拟直播）；False 时尽快产出全部块。
    """

    def __init__(self, path: str, realtime: bool = True, block_ms: int = 100) -> None:
        super().__init__(block_ms=block_ms)
        self.path = str(path)
        self.realtime = bool(realtime)
        self.src_rate: int = 0
        self.src_channels: int = 1
        self._data: np.ndarray | None = None
        self._pos = 0
        self._finished = False

    # -- 载入 ----------------------------------------------------------
    def _load(self) -> np.ndarray:
        if self._data is not None:
            return self._data
        path = Path(self.path)
        if not path.is_file():
            raise RuntimeError(f"音频文件不存在: {self.path}")
        try:
            import soundfile as sf
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"soundfile 不可用: {exc}") from exc
        data, sr = sf.read(str(path), dtype="float32", always_2d=False)
        self.src_rate = int(sr)
        self.src_channels = 1 if np.asarray(data).ndim == 1 else int(np.asarray(data).shape[1])
        mono = to_mono(data)
        self._data = resample_linear(mono, self.src_rate, SAMPLE_RATE) if self.src_rate != SAMPLE_RATE else mono
        return self._data

    @property
    def duration(self) -> float:
        data = self._load()
        return data.size / float(SAMPLE_RATE)

    @property
    def position(self) -> float:
        return self._pos / float(SAMPLE_RATE)

    @property
    def finished(self) -> bool:
        return self._finished

    # -- 生命周期 ------------------------------------------------------
    def start(self) -> None:
        data = self._load()  # 同步载入，duration 立即可用
        self._pos = 0
        self._finished = data.size == 0
        self._spawn(self._play_loop)

    def _play_loop(self) -> None:
        data = self._data if self._data is not None else self._load()
        n = max(1, int(SAMPLE_RATE * self.block_ms / 1000))
        t0 = time.perf_counter()
        fed = 0
        while not self._stop.is_set() and self._pos < data.size:
            if self.realtime:
                target = t0 + fed / float(SAMPLE_RATE)
                delay = target - time.perf_counter()
                if delay > 0:
                    if self._stop.wait(delay):
                        break
            block = data[self._pos : self._pos + n]
            self._pos += block.size
            fed += block.size
            # 非实时模式下允许阻塞入队，避免整段音频被丢块
            self._push(block, block_on_full=not self.realtime)
        self._finished = True


def create_source(
    source: str,
    device_id: str = "",
    file_path: str = "",
    block_ms: int = 100,
    *,
    audio_window_hwnd: int = 0,
    audio_window_pid: int = 0,
    audio_window_title: str = "",
    allow_fallback: bool = True,
) -> AudioSource:
    """按 LiveConfig.source 造音源：loopback | mic | file | window。

    ``window`` 的附加参数均为关键字参数（旧调用方只传前四个位置参数，不受影响）：
    ``audio_window_hwnd`` / ``audio_window_pid`` 指定要抓声音的窗口或进程，
    ``audio_window_title`` 仅用于日志，``allow_fallback=False`` 时禁止回退到扬声器。
    """
    kind = (source or "loopback").lower()
    if kind == "file":
        if not file_path:
            raise RuntimeError("file 音源需要提供 file_path")
        return WavFileSource(file_path, realtime=True, block_ms=block_ms)
    if kind == "window":
        # 懒导入：audio ↔ window_audio 不形成模块级循环依赖
        from app.engine.window_audio import WindowAudioSource

        return WindowAudioSource(
            hwnd=audio_window_hwnd,
            pid=audio_window_pid,
            title=audio_window_title,
            block_ms=block_ms,
            allow_fallback=allow_fallback,
        )
    # 只按对应类型找设备；保存的 id 失效时传 None，让构造器回退默认设备
    device = find_device(device_id, include_loopback=(kind != "mic")) if device_id else None
    if kind == "mic":
        return MicSource(device=device, block_ms=block_ms)
    if kind == "loopback":
        return LoopbackSource(device=device, block_ms=block_ms)
    raise RuntimeError(f"未知音源类型: {source}")


def __getattr__(name: str):
    """懒导出 ``WindowAudioSource``：真正访问时才导入 window_audio。

    这样 ``audio.WindowAudioSource`` / ``from app.engine.audio import WindowAudioSource``
    与旧代码兼容，同时避免 audio ↔ window_audio 的模块级循环导入，且 numpy-only 环境
    不会因导入 audio 而多加载任何东西。
    """
    if name == "WindowAudioSource":
        from app.engine.window_audio import WindowAudioSource

        return WindowAudioSource
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def collect(src: AudioSource, seconds: float, timeout: float = 0.2) -> np.ndarray:
    """从已 start() 的音源连续采集 seconds 秒，返回拼接后的 float32 mono 16k。"""
    want = int(SAMPLE_RATE * max(0.0, float(seconds)))
    chunks: list[np.ndarray] = []
    got = 0
    deadline = time.perf_counter() + max(0.0, float(seconds)) + 2.0
    while got < want and time.perf_counter() < deadline:
        block = src.read(timeout=timeout)
        if block is None:
            continue
        chunks.append(block)
        got += block.size
    if not chunks:
        return np.zeros(0, dtype=np.float32)
    out = np.concatenate(chunks)
    return out[:want] if out.size > want else out
