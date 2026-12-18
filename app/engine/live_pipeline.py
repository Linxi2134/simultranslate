"""实时同传流水线：音频采集 → 流式 ASR → 增量切分 → 翻译 →（可选）朗读。

设计为纯 Python 线程模型，不依赖 Qt；事件通过回调抛出，由控制器转成 Qt 信号。
"""
from __future__ import annotations

import math
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from app.config import ASR_DIR, AUDIO_SAMPLE_RATE, TTS_DIR
from app.engine.live_captions import (
    LiveCaptionsError,
    LiveCaptionsReader,
    LiveCaptionsStream,
    live_captions_available,
    wlc_language_matches,
)
from app.models import LiveConfig

try:  # 可选能力：补标点模块缺失/导入失败时原样返回（不阻塞同传）
    from app.engine.punctuation import restore_punctuation
except Exception:  # noqa: BLE001

    def restore_punctuation(text: str, lang: str = "auto") -> str:  # type: ignore[no-redef]
        return text


# ------------------------------------------------------------------ 输入电平
# 输入电平：块 RMS → dBFS → 0..1（-60 dB 及以下 = 0，0 dBFS 及以上 = 1）。
LEVEL_MIN_DB = -60.0
LEVEL_MAX_DB = 0.0
LEVEL_EMIT_INTERVAL = 1.0 / 12.0  # 最多约 12 次/秒
LEVEL_ATTACK = 0.7  # 快起：上升时新值的权重
LEVEL_RELEASE = 0.18  # 慢落：回落时新值的权重

# 静音自动暂停：连续 SILENCE_PAUSE_S 秒 RMS < SILENCE_RMS_THRESHOLD 后停止喂 ASR。
# 恢复条件（滞回，避免在阈值边界反复抖动）：
#   * 每块 RMS 达到恢复阈值（= max(恢复下限, 静音阈值 × 滞回倍数)）；
#   * 且连续 SILENCE_RESUME_BLOCKS 块都达到（单个爆音/点击不算），确认后重置识别流，
#     并把候选块与本块一起补喂 ASR（恢复开头的声音不丢）；
#   * 恢复后 SILENCE_REPAUSE_HOLD_S 秒内不累计静音、不暂停；之后需重新连续静音
#     SILENCE_PAUSE_S 秒才会再次暂停。
# 恢复下限取 0.004（≈ -48 dBFS）：旧值 0.01（-40 dBFS）对麦克风增益低 / 回放音量低的
# 安静音源太高，暂停后永远达不到 → "识别不到语音"。本机实测（每 100ms 块 RMS）：
#   * 无音频进程的 proc-tap 数字静音 = 0；麦克风底噪峰值约 0.001；
#   * 安静人声约 0.006–0.008；默认 loopback 回放音乐约 0.0038–0.033；
#   * 窗口直采（proc-tap）同一首音乐仅 0.0022–0.0069：安静段落整段 0.005 一次都达不到，
#     故下限取 0.004（= 静音阈值的 1.33 倍）。
# 下限只比静音阈值高一点，靠下面的连续多块确认 + 恢复保护期防抖，而不是靠高阈值。
SILENCE_RMS_THRESHOLD = 0.003  # ≈ -50.5 dBFS：低于它才算静音
SILENCE_RESUME_RMS = 0.004  # ≈ -48.0 dBFS：恢复阈值下限（必须 > 静音阈值）
SILENCE_RESUME_RATIO = 1.33  # 恢复阈值 = max(下限, 静音阈值 × 本倍数)：阈值调高时仍保留滞回
SILENCE_RESUME_BLOCKS = 2  # 暂停后需连续多少块达到恢复阈值才恢复（100ms/块 → 约 0.2s）
SILENCE_REPAUSE_HOLD_S = 3.0  # 恢复后的保护期（秒）：期间不累计静音、不暂停
SILENCE_PAUSE_S = 6.0
SILENCE_PAUSED_STATUS = "静音中，已暂停识别（省 CPU）"
SILENCE_RESUMED_STATUS = "检测到声音，恢复识别"

# 启动后约 NO_SOUND_HINT_S 秒内始终没有任何达到静音阈值的声音（选错设备/窗口、静音、
# 音量被调到 0 等）：发一次提示，不重复刷屏。文件音源（可能是正常静音片段）不提示。
NO_SOUND_HINT_S = 8.0
NO_SOUND_HINT_STATUS = (
    "没有检测到声音：请确认正在播放音频，并在「设备」里选择正确的输出设备；"
    "也可在音源里选择「窗口声音」并选中正在播放的窗口"
)
NO_SOUND_WINDOW_HINT_STATUS = (
    "没有检测到声音：请确认所选窗口正在播放声音；"
    "若该软件输出到别的扬声器，可重新选择窗口，或改用「系统声音」并选择对应设备"
)

# ------------------------------------------------------------------ Windows 实时字幕（WLC）
# asr_engine：auto（Win11 且可用时优先 WLC）| live_captions（强制 WLC）| local（本地流式 ASR）。
# WLC 模式不采集音频、不加载本地 ASR/TTS：识别由 Windows 实时字幕完成，这里只读它的滚动文字。
WLC_STABLE_S = 1.2  # 完整句保持不变多久才算 final（等 WLC 晚到的标点/大小写修订）
WLC_IDLE_FLUSH_S = 2.4  # 无标点半句静置多久后强制 final
WLC_POLL_S = 0.12  # 轮询实时字幕全文的间隔
WLC_NO_TEXT_HINT_S = 8.0  # 启动后多久没读到任何新字幕文字就提示一次
WLC_STATS_INTERVAL_S = 1.0  # 统计事件发送间隔（秒）
WLC_MAX_READ_ERRORS = 8  # 连续读取失败多少次后放弃（偶发 UIA 元素重建不算）
WLC_MODE_STATUS = "语音识别：Windows 实时字幕（语言需与源语言一致）"
WLC_STARTED_STATUS = "同传已开始（Windows 实时字幕）"
WLC_NO_TEXT_HINT_STATUS = (
    "没有收到 Windows 实时字幕文字：请确认已在 Windows 实时字幕设置中选择与「源语言」一致的语言、"
    "正在播放音频，且已启用实时字幕"
)
WLC_FILE_ERROR = "Windows 实时字幕不能识别音频文件；请改用本地流式 ASR"
WLC_UNAVAILABLE_ERROR = (
    "Windows 实时字幕不可用：需要 Windows 11 22H2 及以上并已安装 uiautomation 依赖；"
    "可把「语音识别」改选「本地流式 ASR」"
)
WLC_FALLBACK_STATUS = "Windows 实时字幕不可用，回退本地流式 ASR：{reason}"
WLC_TTS_IGNORED_STATUS = "Windows 实时字幕模式不采集音频，语音朗读不生效"
WLC_S2TT_IGNORED_STATUS = "Windows 实时字幕模式不采集音频，B站语音直译不生效"
WLC_S2ST_IGNORED_STATUS = "Windows 实时字幕模式不采集音频，语音译语音不生效"
WLC_LANGUAGE_MISMATCH_STATUS = (
    "Windows 实时字幕当前语言为「{language}」，请确认它与源语言一致"
    "（实时字幕设置 → 更改语言）"
)
WLC_NO_TEXT_HINT_LANG_STATUS = (
    "没有收到 Windows 实时字幕文字（当前实时字幕语言：{language}）："
    "请确认它与源语言一致（实时字幕设置 → 更改语言）、正在播放音频，且已启用实时字幕"
)


def _rms_amplitude(block) -> float:
    """一块音频的 RMS 幅值（float32，约 -1..1）；空块/非法值返回 0。"""
    arr = np.asarray(block, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(np.square(arr, dtype=np.float64))))
    return rms if math.isfinite(rms) else 0.0


def _rms_level(block) -> float:
    """RMS → dBFS → 0..1 电平：-60 dB 及以下为 0，0 dBFS 及以上为 1。"""
    rms = _rms_amplitude(block)
    if rms <= 0.0:
        return 0.0
    db = 20.0 * math.log10(rms)
    span = LEVEL_MAX_DB - LEVEL_MIN_DB
    return float(min(1.0, max(0.0, (db - LEVEL_MIN_DB) / span)))


def _smooth_level(
    prev: float,
    target: float,
    attack: float = LEVEL_ATTACK,
    release: float = LEVEL_RELEASE,
) -> float:
    """快起慢落的一阶平滑（prev/target 均在 0..1）。"""
    prev = min(1.0, max(0.0, float(prev)))
    target = min(1.0, max(0.0, float(target)))
    gain = attack if target >= prev else release
    return prev + (target - prev) * gain


class _LevelTracker:
    """逐块 RMS → 限频的 0..1 电平（快起慢落，发送间隔 ≥ interval 秒）。"""

    def __init__(
        self,
        interval: float = LEVEL_EMIT_INTERVAL,
        attack: float = LEVEL_ATTACK,
        release: float = LEVEL_RELEASE,
    ) -> None:
        self.interval = float(interval)
        self.attack = float(attack)
        self.release = float(release)
        self.value = 0.0
        self._peak = 0.0
        self._last_emit: float | None = None

    def reset(self) -> None:
        self.value = 0.0
        self._peak = 0.0
        self._last_emit = None

    def feed(self, block, now: float) -> float | None:
        """喂一块音频；到达发送窗口返回应显示的电平，否则返回 None。"""
        self._peak = max(self._peak, _rms_level(block))
        if self._last_emit is not None and (now - self._last_emit) < self.interval:
            return None
        target = self._peak
        self.value = _smooth_level(self.value, target, self.attack, self.release)
        self._peak = 0.0
        self._last_emit = now
        return self.value


class _SilenceGate:
    """静音自动暂停状态机（纯逻辑，不碰线程/音频）。

    ``feed(rms, now)`` 返回本块触发的动作：
      - ``"pause"``：连续静音达到 ``pause_s`` 秒（一次暂停只返回一次）；
      - ``"resume"``：暂停后连续 ``resume_blocks`` 块 RMS 达到 ``resume``（一次恢复只返回一次）；
      - ``None``：状态不变。

    未暂停时 RMS < threshold 才开始累计静音时长；一旦有声音（≥ threshold）就清零，
    保证只有"连续"静音才会暂停。暂停后处于 [threshold, resume) 的弱声不会恢复。

    滞回：``resume`` 是有效恢复阈值，由 ``configure`` 按
    ``max(resume 下限, threshold × resume_ratio)`` 推导，始终高于静音阈值。

    防抖：
      * 恢复需连续 ``resume_blocks`` 块达到恢复阈值（默认 2 块，约 0.2s）；未确认前
        ``loud_run`` 记录已连续达到阈值的块数，调用方可用它暂存候选块，确认后一并补喂；
      * 恢复后 ``hold_s`` 秒内不累计静音、不暂停（``hold_until`` 记录截止时刻）；
        保护期结束后需重新连续静音 ``pause_s`` 秒才会再次暂停。
    """

    def __init__(
        self,
        threshold: float = SILENCE_RMS_THRESHOLD,
        resume: float = SILENCE_RESUME_RMS,
        pause_s: float = SILENCE_PAUSE_S,
        resume_blocks: int = SILENCE_RESUME_BLOCKS,
        hold_s: float = SILENCE_REPAUSE_HOLD_S,
        resume_ratio: float = SILENCE_RESUME_RATIO,
    ) -> None:
        self.threshold = 0.0
        self.resume = 0.0
        self.pause_s = 0.0
        self.resume_blocks = 1
        self.hold_s = 0.0
        self.resume_ratio = 1.0
        self.paused = False
        self.silent_since: float | None = None
        self.loud_run = 0  # 暂停后连续达到恢复阈值的块数（未确认恢复前）
        self.hold_until: float | None = None  # 恢复保护期截止时刻（None = 无保护期）
        self.configure(
            threshold=threshold,
            resume=resume,
            pause_s=pause_s,
            resume_blocks=resume_blocks,
            hold_s=hold_s,
            resume_ratio=resume_ratio,
        )

    def configure(
        self,
        *,
        threshold: float | None = None,
        resume: float | None = None,
        pause_s: float | None = None,
        resume_blocks: int | None = None,
        hold_s: float | None = None,
        resume_ratio: float | None = None,
    ) -> None:
        """更新可调参数（None = 保持当前值）；恢复阈值按滞回公式重新推导。"""
        if threshold is not None:
            self.threshold = max(0.0, float(threshold))
        if resume is not None:
            self._resume_floor = max(0.0, float(resume))
        if pause_s is not None:
            self.pause_s = max(0.0, float(pause_s))
        if resume_blocks is not None:
            self.resume_blocks = max(1, int(resume_blocks))
        if hold_s is not None:
            self.hold_s = max(0.0, float(hold_s))
        if resume_ratio is not None:
            self.resume_ratio = max(1.0, float(resume_ratio))
        self.resume = round(max(self._resume_floor, self.threshold * self.resume_ratio), 6)

    def reset(self) -> None:
        self.paused = False
        self.silent_since = None
        self.loud_run = 0
        self.hold_until = None

    def feed(self, rms: float, now: float) -> str | None:
        rms = float(rms)
        now = float(now)
        if not math.isfinite(rms):
            rms = 0.0
        if self.paused:
            if rms >= self.resume:
                self.loud_run += 1
                if self.loud_run >= self.resume_blocks:
                    # 连续足够多块达到恢复阈值：恢复，并进入防抖保护期
                    self.paused = False
                    self.silent_since = None
                    self.loud_run = 0
                    self.hold_until = (now + self.hold_s) if self.hold_s > 0.0 else None
                    return "resume"
            else:
                self.loud_run = 0  # 中间夹了弱块：连续计数清零
            return None
        if self.hold_until is not None:
            if now < self.hold_until:
                # 恢复保护期：不累计静音，避免刚恢复又被判静音
                self.silent_since = None
                return None
            self.hold_until = None
        if rms < self.threshold:
            if self.silent_since is None:
                self.silent_since = now
            if now - self.silent_since >= self.pause_s:
                self.paused = True
                self.silent_since = None
                self.loud_run = 0
                return "pause"
        else:
            self.silent_since = None
        return None


class LiveEvents(Protocol):
    def partial(self, seg_id: int, text: str) -> None: ...
    def committed(self, seg_id: int, text: str) -> None: ...
    def translated(self, seg_id: int, src: str, dst: str, latency: float) -> None: ...
    def refined(self, utt_id: int, seg_ids: list[int], src: str, dst: str, latency: float) -> None: ...
    def status(self, message: str) -> None: ...
    def error(self, message: str) -> None: ...
    def stats(self, data: dict) -> None: ...
    def level(self, value: float) -> None: ...


@dataclass
class _Stats:
    started_at: float = field(default_factory=time.monotonic)
    audio_seconds: float = 0.0
    segments: int = 0
    latencies: list[float] = field(default_factory=list)

    def as_dict(self, asr_seconds: float = 0.0) -> dict:
        lats = sorted(self.latencies)
        elapsed = max(time.monotonic() - self.started_at, 1e-6)
        return {
            "running_s": round(elapsed, 1),
            "audio_s": round(self.audio_seconds, 1),
            "segments": self.segments,
            "avg_latency": round(sum(lats) / len(lats), 3) if lats else 0.0,
            "p95_latency": round(lats[min(len(lats) - 1, int(len(lats) * 0.95))], 3)
            if lats
            else 0.0,
            "rtf": round(asr_seconds / max(self.audio_seconds, 1e-6), 3),
        }


class LivePipeline:
    """同传主流水线。start() 非阻塞；stop() 幂等。"""

    # 静音自动暂停的可调参数：测试/调参可用 setattr 覆盖实例或类属性
    SILENCE_RMS_THRESHOLD = SILENCE_RMS_THRESHOLD
    SILENCE_RESUME_RMS = SILENCE_RESUME_RMS
    SILENCE_RESUME_RATIO = SILENCE_RESUME_RATIO
    SILENCE_RESUME_BLOCKS = SILENCE_RESUME_BLOCKS
    SILENCE_REPAUSE_HOLD_S = SILENCE_REPAUSE_HOLD_S
    SILENCE_PAUSE_S = SILENCE_PAUSE_S
    NO_SOUND_HINT_S = NO_SOUND_HINT_S
    # Windows 实时字幕（WLC）可调参数：测试/调参可用 setattr 覆盖实例或类属性
    WLC_STABLE_S = WLC_STABLE_S
    WLC_IDLE_FLUSH_S = WLC_IDLE_FLUSH_S
    WLC_POLL_S = WLC_POLL_S
    WLC_NO_TEXT_HINT_S = WLC_NO_TEXT_HINT_S
    WLC_STATS_INTERVAL_S = WLC_STATS_INTERVAL_S
    WLC_MAX_READ_ERRORS = WLC_MAX_READ_ERRORS

    def __init__(
        self,
        cfg: LiveConfig,
        events: LiveEvents,
        asr=None,
        translator=None,
        speaker=None,
        segmenter=None,
        source=None,
        captions=None,
    ) -> None:
        self.cfg = cfg
        self.events = events
        self._asr = asr
        self._translator = translator
        self._speaker = speaker
        self._segmenter = segmenter
        self._source = source
        # WLC reader 可注入（测试替身）；start()/read_text() 由识别线程调用，stop() 线程安全
        self._captions_reader = captions
        self._asr_mode = "local"  # local | live_captions：_setup() 按 cfg.asr_engine 解析
        self._captions_mode_active = False  # 本轮是否已进入 WLC 模式（stop 时据此恢复窗口）
        self._captions_can_fallback = False  # 仅 auto 选中的 WLC 在启动失败时回退本地
        self._stop = threading.Event()
        self._audio_q: queue.Queue[np.ndarray | None] = queue.Queue(maxsize=200)
        self._mt_q: queue.Queue[tuple] = queue.Queue()
        self._echo_q: queue.Queue[tuple] = queue.Queue(maxsize=8)
        self._threads: list[threading.Thread] = []
        self._run_thread: threading.Thread | None = None
        self._stats = _Stats()
        self._next_id = 1
        self._utt_id = 1
        self._utt_items: list[tuple[int, str]] = []
        self._utt_audio: list[np.ndarray] = []
        self._utt_audio_samples = 0
        self._audio_lock = threading.Lock()
        self._asr_seconds = 0.0
        self._lock = threading.Lock()
        self._echo_client = None
        self._echo_player = None
        self._s2tt_warned = False
        self._s2st_warned = False
        self._s2st_lock = threading.Lock()
        # TTS 朗读会把译文播到扬声器，loopback 会把它再录进来形成回环；
        # 朗读期间丢弃采集，恢复后重置识别流。
        self._tts_active = False
        self._resync_needed = False
        self._tts_dropped_s = 0.0
        # 输入电平（capture 线程算，限频发给可选 events.level）+ 静音暂停状态机
        self._level_tracker = _LevelTracker()
        self._level_last = 0.0
        self._silence_gate = _SilenceGate(
            threshold=self.SILENCE_RMS_THRESHOLD,
            resume=self.SILENCE_RESUME_RMS,
            pause_s=self.SILENCE_PAUSE_S,
            resume_blocks=self.SILENCE_RESUME_BLOCKS,
            hold_s=self.SILENCE_REPAUSE_HOLD_S,
            resume_ratio=self.SILENCE_RESUME_RATIO,
        )

    # ------------------------------------------------------------------ 生命周期
    @property
    def running(self) -> bool:
        """是否还有工作线程在跑（_stop 置位后线程收尾期间仍为 True）。"""
        return bool(self._threads) and any(t.is_alive() for t in self._threads)

    def stats(self) -> dict:
        return self._stats.as_dict(self._asr_seconds)

    def start(self) -> None:
        if self._threads:
            return
        self._stop.clear()
        self._level_tracker.reset()
        self._level_last = 0.0
        self._setup()
        # 上一次 stop() 留在队列里的哨兵/残余任务不能带到新一轮（否则 MT 线程一启动就退出）
        self._drain(self._mt_q)
        self._drain(self._echo_q)
        threads: list[threading.Thread] = []
        if self._asr_mode != "live_captions":
            # 本地模式才需要采集线程；WLC 模式只读实时字幕文字，不创建音源/采集线程
            threads.append(
                threading.Thread(target=self._capture_loop, name="live-capture", daemon=True)
            )
        run_thread = threading.Thread(target=self._run_loop, name="live-asr", daemon=True)
        threads.append(run_thread)
        threads.append(threading.Thread(target=self._mt_loop, name="live-mt", daemon=True))
        threads.append(threading.Thread(target=self._echo_loop, name="live-echo", daemon=True))
        self._threads = threads
        self._run_thread = run_thread  # live-asr：_mt_loop 用它判断收尾是否结束
        # 注意用快照启动：auto 回退本地时识别线程会往 self._threads 追加采集线程并自行启动它，
        # 若这里直接遍历同一个列表，可能把已被回退分支启动的采集线程再 start 一次。
        for t in list(threads):
            t.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        try:
            self._audio_q.put_nowait(None)
        except queue.Full:
            pass
        # 显式停止：先丢掉排队中的待翻译/待直译任务再放哨兵，线程立即退出
        self._drain(self._mt_q)
        self._drain(self._echo_q)
        try:
            self._mt_q.put_nowait((-1, "", 0.0, None))
        except queue.Full:
            pass
        try:
            self._echo_q.put_nowait(("-1", 0, [], None, ""))
        except queue.Full:
            pass
        if self._source is not None:
            try:
                self._source.stop()
            except Exception:  # noqa: BLE001
                pass
        for t in self._threads:
            t.join(timeout=timeout)
        self._threads = []
        # 线程已退出再恢复实时字幕窗口（reader.stop 只用 Win32 ctypes，不碰 UIA，可在本线程调）
        if self._captions_mode_active and self._captions_reader is not None:
            try:
                self._captions_reader.stop(restore=True)
            except Exception:  # noqa: BLE001 - 恢复窗口失败不能影响停止流程
                pass
        if self._speaker is not None:
            try:
                self._speaker.stop()
            except Exception:  # noqa: BLE001
                pass
        if self._echo_player is not None:
            self._echo_player.stop()
        # 采集线程已退出：兜底把电平归零（_run_loop 收尾通常已发过，这里幂等）
        self._level_to_zero()

    @staticmethod
    def _drain(q: queue.Queue) -> None:
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                return

    # ------------------------------------------------------------------ 输入电平
    def _emit_level(self, value: float) -> None:
        """把 0..1 电平发给可选 events.level；旧事件对象没有该方法时静默跳过。"""
        self._level_last = float(value)
        cb = getattr(self.events, "level", None)
        if not callable(cb):
            return
        try:
            cb(self._level_last)
        except Exception:  # noqa: BLE001 - 可选回调失败不能拖垮采集线程
            pass

    def _report_level(self, chunk: np.ndarray) -> None:
        """capture 线程每读到一块就更新电平；发送频率由 _LevelTracker 限制。"""
        value = self._level_tracker.feed(chunk, time.monotonic())
        if value is not None:
            self._emit_level(value)

    def _level_to_zero(self) -> None:
        """停止/结束时把电平归零（当前显示值非 0 才发一次）。"""
        self._level_tracker.reset()
        if self._level_last != 0.0:
            self._emit_level(0.0)
        self._level_last = 0.0

    # ------------------------------------------------------------------ 断句补标点
    def _apply_punctuation(self, text: str) -> str:
        """按 cfg.punctuation 给“最终整句”补标点；模块缺失/异常时原样返回。"""
        if not text or not getattr(self.cfg, "punctuation", True):
            return text
        if getattr(self, "_asr_mode", "local") == "live_captions":
            # Windows 实时字幕本来就带标点/大小写，再补标点可能改坏原句
            return text
        try:
            out = restore_punctuation(text, getattr(self.cfg, "src_lang", "auto"))
        except Exception:  # noqa: BLE001 - 可选能力，失败不能影响字幕
            return text
        return out if isinstance(out, str) and out.strip() else text

    def _sync_silence_gate(self, gate: _SilenceGate) -> None:
        """每次判定前同步可调参数（允许运行中/测试里 setattr 调参）。"""
        gate.configure(
            threshold=float(getattr(self, "SILENCE_RMS_THRESHOLD", SILENCE_RMS_THRESHOLD)),
            resume=float(getattr(self, "SILENCE_RESUME_RMS", SILENCE_RESUME_RMS)),
            pause_s=float(getattr(self, "SILENCE_PAUSE_S", SILENCE_PAUSE_S)),
            resume_blocks=int(getattr(self, "SILENCE_RESUME_BLOCKS", SILENCE_RESUME_BLOCKS)),
            hold_s=float(getattr(self, "SILENCE_REPAUSE_HOLD_S", SILENCE_REPAUSE_HOLD_S)),
            resume_ratio=float(getattr(self, "SILENCE_RESUME_RATIO", SILENCE_RESUME_RATIO)),
        )

    # ------------------------------------------------------------------ 无声音提示
    def _no_sound_hint_due(self, peak_rms: float, elapsed: float) -> bool:
        """启动后持续没有达到静音阈值的声音、且已运行 NO_SOUND_HINT_S 秒：该提示一次。"""
        if getattr(self.cfg, "source", "") == "file":
            return False  # 文件音源可能是正常的静音片段/静音演示文件，不提示
        threshold = float(getattr(self, "SILENCE_RMS_THRESHOLD", SILENCE_RMS_THRESHOLD))
        min_s = float(getattr(self, "NO_SOUND_HINT_S", NO_SOUND_HINT_S))
        return float(elapsed) >= min_s and float(peak_rms) < threshold

    def _no_sound_hint_text(self) -> str:
        """按当前音源类型选择提示文案（窗口音源提示重选窗口/换系统声音）。"""
        if getattr(self.cfg, "source", "") == "window":
            return NO_SOUND_WINDOW_HINT_STATUS
        return NO_SOUND_HINT_STATUS

    # ------------------------------------------------------------------ 识别后端选择
    def _asr_engine_kind(self) -> str:
        """配置的 asr_engine 规整值：auto | live_captions | local（未知值按 auto）。"""
        raw = str(getattr(self.cfg, "asr_engine", "auto") or "auto").strip().lower()
        return raw if raw in ("auto", "live_captions", "local") else "auto"

    def _resolve_asr_mode(self) -> str:
        """本次运行用哪种识别后端：``"live_captions"`` 或 ``"local"``。

        - ``local``：始终本地流式 ASR；
        - ``live_captions``：强制 Windows 实时字幕（文件音源/系统不可用在 _setup 报错）；
        - ``auto``：仅当没有显式注入本地 ASR（``self._asr is None``）、音源不是文件且系统可用时
          才用 Windows 实时字幕；否则走原来的本地路径。
        """
        kind = self._asr_engine_kind()
        if kind == "local":
            return "local"
        if kind == "live_captions":
            return "live_captions"
        if self._asr is not None:
            return "local"  # 测试/调用方显式给了 ASR：按本地识别处理
        if getattr(self.cfg, "source", "") == "file":
            return "local"
        if live_captions_available():
            return "live_captions"
        return "local"

    # ------------------------------------------------------------------ 初始化
    def _setup(self) -> None:
        e = self.events
        from app.engine import model_cache

        mode = self._resolve_asr_mode()
        self._asr_mode = mode
        self._captions_mode_active = False
        self._captions_can_fallback = False
        if mode == "live_captions":
            self._validate_live_captions()
            self._captions_mode_active = True
            # 只有 auto 选中的 WLC 才允许运行期回退本地；显式 live_captions 失败直接报错
            self._captions_can_fallback = self._asr_engine_kind() == "auto"
        if self._translator is None:
            self._translator = model_cache.get_translator(self.cfg.mt_mode)
        e.status("正在加载翻译/识别模型…")
        if not getattr(self._translator, "is_ready", False):
            try:
                self._translator.load()
            except Exception as exc:  # noqa: BLE001
                e.error(f"翻译模型加载失败：{exc}")
                raise
        eng = getattr(self._translator, "engine_name", "")
        if eng:
            e.status(f"翻译引擎：{eng}")
        if self._captions_mode_active:
            # WLC 模式：不加载本地 ASR / TTS，不建 Echo 客户端，不创建也不启动音源
            self._announce_live_captions()
            return
        self._start_local_backend()

    def _validate_live_captions(self) -> None:
        """WLC 启动前校验：文件音源 / 显式选择但系统不可用 → 报错并中止（不加载模型）。"""
        e = self.events
        if getattr(self.cfg, "source", "") == "file":
            e.error(WLC_FILE_ERROR)
            raise LiveCaptionsError(WLC_FILE_ERROR)
        if (
            self._asr_engine_kind() == "live_captions"
            and self._captions_reader is None
            and not live_captions_available()
        ):
            e.error(WLC_UNAVAILABLE_ERROR)
            raise LiveCaptionsError(WLC_UNAVAILABLE_ERROR)

    def _announce_live_captions(self) -> None:
        """WLC 模式的启动状态（说明被忽略的在线语音能力；保留『同传已开始』前缀）。"""
        e = self.events
        e.status(WLC_MODE_STATUS)
        if getattr(self.cfg, "speech_engine", "local") != "local":
            e.status(WLC_S2TT_IGNORED_STATUS)
        if getattr(self.cfg, "s2st_model", ""):
            e.status(WLC_S2ST_IGNORED_STATUS)
        if getattr(self.cfg, "tts", False):
            e.status(WLC_TTS_IGNORED_STATUS)
        e.status(WLC_STARTED_STATUS)

    def _start_local_backend(self) -> None:
        """加载本地流式 ASR + 可选语音能力 + 音源并启动采集。

        本地模式在 ``_setup`` 里调用；auto 模式下 Windows 实时字幕启动失败时，也在识别线程里
        复用这里切回本地流式 ASR。
        """
        e = self.events
        from app.engine import model_cache

        if self._asr is None:
            self._asr = model_cache.get_asr(self.cfg.num_threads)
        if self._segmenter is None:
            from app.engine.segmenter import LiveSegmenter

            self._segmenter = LiveSegmenter()
        if not getattr(self._asr, "is_ready", False):
            try:
                self._asr.load()
            except Exception as exc:  # noqa: BLE001
                e.error(f"识别模型加载失败：{exc}")
                raise

        speech = getattr(self.cfg, "speech_engine", "local")
        s2st = getattr(self.cfg, "s2st_model", "")
        if speech != "local" or s2st:
            from app.engine.echo import EchoClient

            if self._echo_client is None:
                self._echo_client = EchoClient()
            if s2st and self._echo_player is None:
                from app.engine.echo import EchoPlayer

                self._echo_player = EchoPlayer()
        if speech != "local":
            size = "9B" if speech.endswith("9b") else "2B"
            e.status(f"语音直译：B站 Index-Echo-S2TT-{size}（在线，最终字幕）")
            if self.cfg.tgt_lang.lower() not in {"en", "zh", "ja", "es", "ko", "ar", "pt"}:
                e.status("S2TT 不支持当前目标语言，将回退本地整句精修")
        if s2st:
            size = "9B" if str(s2st).lower() == "9b" else "2B"
            e.status(f"语音译语音：B站 Index-Echo-S2ST-{size}（在线，实验）")
            if self.cfg.tgt_lang.lower() not in {"en", "zh", "ja", "es", "ko"}:
                e.status("S2ST 不支持当前目标语言，语音译语音将跳过")

        if self.cfg.tts and not s2st and self._speaker is None:
            try:
                speaker = model_cache.get_tts()
                if speaker.is_ready:
                    speaker.load()
                    self._speaker = speaker
                else:
                    e.status("语音朗读模型缺失，已跳过朗读")
            except Exception as exc:  # noqa: BLE001
                e.status(f"语音朗读不可用：{exc}")

        if self._source is None:
            self._source = self._make_source()
        # 清空在“加载模型/启动音源”期间可能积压的音频，保证首句完整
        with self._audio_lock:
            self._utt_audio = []
            self._utt_audio_samples = 0
        self._source.start()
        # 窗口声音回退到扬声器时带上原因（保留"同传已开始"前缀，旧逻辑据此判断已开始）
        note = str(getattr(self._source, "fallback_note", "") or "").strip()
        e.status(f"同传已开始（{note}）" if note else "同传已开始")

    def _make_source(self):
        from app.engine import audio

        cfg = self.cfg
        if cfg.source == "file":
            return audio.WavFileSource(cfg.file_path, realtime=True)
        if cfg.source == "window":
            # 窗口声音：优先按 HWND/PID 直采该进程；字段可能来自旧配置（缺失按 0 处理）
            return audio.create_source(
                "window",
                audio_window_hwnd=getattr(cfg, "audio_window_hwnd", 0),
                audio_window_pid=getattr(cfg, "audio_window_pid", 0),
                audio_window_title=getattr(cfg, "audio_window_title", ""),
            )
        dev = None
        if cfg.device_id:
            # 保存的设备可能已拔掉/改名：找不到（或枚举异常）就回退默认设备
            try:
                dev = audio.find_device(
                    cfg.device_id, include_loopback=(cfg.source != "mic")
                )
            except Exception:  # noqa: BLE001 - 设备枚举失败时仍尝试默认设备
                dev = None
        if cfg.source == "mic":
            if dev is not None and dev.is_loopback:
                dev = None
            return audio.MicSource(dev)
        if dev is not None and not dev.is_loopback:
            dev = None
        return audio.LoopbackSource(dev)

    # ------------------------------------------------------------------ 线程
    def _tts_playing(self) -> bool:
        spk = self._speaker
        if spk is not None:
            try:
                if bool(getattr(spk, "playing", False)):
                    return True
            except Exception:  # noqa: BLE001
                pass
        player = self._echo_player
        if player is not None:
            try:
                return bool(player.playing)
            except Exception:  # noqa: BLE001
                return False
        return False

    def _capture_loop(self) -> None:
        src = self._source
        while not self._stop.is_set():
            # 朗读期间丢弃输入，避免把自己的译文录回去（同传回环）
            playing = self._tts_playing()
            if playing != self._tts_active:
                self._tts_active = playing
                self._resync_needed = True
            try:
                chunk = src.read(timeout=0.25)
            except Exception as exc:  # noqa: BLE001
                self.events.error(f"音频采集失败：{exc}")
                self._stop.set()
                break
            if chunk is None:
                if getattr(src, "finished", False):
                    try:
                        self._audio_q.put_nowait(None)
                    except queue.Full:
                        pass
                    break
                continue
            chunk = np.asarray(chunk, dtype=np.float32).reshape(-1)
            # 输入电平：直接用刚读到的块计算，和音源类型无关（loopback/mic/file 都走这里）；
            # 朗读期被丢弃的块也照常计入，保证界面电平条不冻结。
            self._report_level(chunk)
            if self._tts_active:  # 朗读中：丢弃，防止回环
                self._tts_dropped_s += len(chunk) / AUDIO_SAMPLE_RATE
                continue
            with self._lock:
                self._stats.audio_seconds += len(chunk) / AUDIO_SAMPLE_RATE
            with self._audio_lock:
                self._utt_audio.append(chunk)
                self._utt_audio_samples += len(chunk)
                # 长句兜底：最多保留 30 秒，避免内存无上限增长
                limit = AUDIO_SAMPLE_RATE * 30
                while self._utt_audio_samples > limit and len(self._utt_audio) > 1:
                    drop = self._utt_audio.pop(0)
                    self._utt_audio_samples -= len(drop)
            try:
                self._audio_q.put(chunk, timeout=0.5)
            except queue.Full:
                pass

    def _run_loop(self) -> None:
        """ASR 主循环入口：任何未预期的异常都要让整条流水线停下。

        否则识别线程静默退出后，采集/翻译/直译线程还在空转，``running`` 永远是
        True，界面停在"同传中"却没有字幕。
        """
        try:
            if getattr(self, "_asr_mode", "local") == "live_captions":
                self._run_live_captions_body()
            else:
                self._run_loop_body()
        except Exception as exc:  # noqa: BLE001 - 线程内异常不能静默吞掉
            if not self._stop.is_set():
                self.events.error(f"识别失败：{exc}")
                self._stop.set()
        finally:
            # 收尾（音频自然结束、采集失败、显式停止、识别异常都走这里）
            if not self._stop.is_set():
                self.events.status("音频已结束")
                self._stop.set()
            # 直译线程也要收尾：采集失败 / 识别异常时没人放哨兵，线程会一直空转
            try:
                self._echo_q.put_nowait(("-1", 0, [], None, ""))
            except queue.Full:
                pass
            try:
                self._mt_q.put((-1, "", 0.0, None))
            except queue.Full:
                pass
            # 电平归零：音频播完/采集失败/显式停止都走这里，避免界面电平条停在旧值
            self._level_to_zero()

    def _run_loop_body(self) -> None:
        stream = self._asr.new_stream()
        seg_id = 1
        last_text = ""
        seg = self._segmenter
        seg.reset()
        self._utt_items = []
        last_stats = 0.0
        idle_since = time.monotonic()
        # 启动后一直没有声音（选错设备/窗口、静音等）：约 NO_SOUND_HINT_S 秒后提示一次
        hint_started = time.monotonic()
        peak_rms = 0.0
        hint_done = False
        gate = self._silence_gate
        gate.reset()
        resume_pending: list[np.ndarray] = []  # 恢复确认前暂存的候选块（确认后先补喂它们）
        while not self._stop.is_set():
            if self._resync_needed:  # 朗读开始/结束：断句并重置识别流
                self._resync_needed = False
                rest = seg.flush(time.monotonic())
                if rest:
                    self._submit(seg_id, rest)
                    seg_id += 1
                self._finish_utterance()
                stream.reset()
                seg.reset()
                last_text = ""
                self.events.partial(seg_id, "")
                resume_pending.clear()
                if gate.paused:
                    gate.loud_run = 0  # 朗读打断：候选恢复块作废，之后重新累计
                else:
                    gate.silent_since = None  # 朗读期间采集被丢弃，静音计时不跨朗读
            try:
                chunk = self._audio_q.get(timeout=0.15)
            except queue.Empty:
                if self._stop.is_set():
                    break  # 显式停止：交给下面统一的收尾
                chunk = False  # 超时：仍推进稳定性切分、无声音提示
            if chunk is None:  # 音频结束
                rest = seg.flush(time.monotonic())
                if rest:
                    self._submit(seg_id, rest)
                self._finish_utterance()
                break
            now = time.monotonic()
            audio_chunk = isinstance(chunk, np.ndarray) and chunk.size > 0
            action: str | None = None
            if audio_chunk:
                rms_now = _rms_amplitude(chunk)
                peak_rms = max(peak_rms, rms_now)
                if getattr(self.cfg, "pause_on_silence", True):
                    self._sync_silence_gate(gate)
                    action = gate.feed(rms_now, now)
                else:
                    # 运行中关闭了"静音自动暂停"：清计时并立刻恢复喂音频（仍先断开旧半句）
                    gate.silent_since = None
                    if gate.paused:
                        gate.reset()
                        resume_pending.clear()
                        stream.reset()
                        seg.reset()
                        last_text = ""
                        self.events.partial(seg_id, "")
                        self.events.status("已关闭静音自动暂停，恢复识别")
            if not hint_done and self._no_sound_hint_due(peak_rms, now - hint_started):
                hint_done = True
                self.events.status(self._no_sound_hint_text())
            if action == "pause":
                # 暂停前先把已解出的半句收尾；此后采集/队列照常运转，但不再喂 ASR。
                resume_pending.clear()
                rest = seg.flush(now)
                if rest:
                    self._submit(seg_id, rest)
                    seg_id += 1
                self._finish_utterance()
                stream.reset()
                seg.reset()
                last_text = ""
                self.events.partial(seg_id, "")
                self.events.status(SILENCE_PAUSED_STATUS)
                if now - last_stats >= 1.0:
                    last_stats = now
                    self.events.stats(self.stats())
                continue
            if action == "resume":
                # 暂停期间没有音频进 ASR；恢复前重置，避免跨静音间隔拼出半句。
                # 已确认的候选块（含本块）在下面和后续块一起补喂，恢复开头的声音不丢。
                stream.reset()
                seg.reset()
                last_text = ""
                self.events.partial(seg_id, "")
                self.events.status(SILENCE_RESUMED_STATUS)
            if gate.paused:
                # 暂停中（本块仍静音或未达恢复阈值 / 恢复未确认）：只排空队列、推进统计，不喂 ASR。
                # 达到恢复阈值但还没凑够连续块数的先暂存；其余块丢弃并清掉暂存。
                if audio_chunk:
                    if gate.loud_run > 0:
                        resume_pending.append(chunk)
                    else:
                        resume_pending.clear()
                if now - last_stats >= 1.0:
                    last_stats = now
                    self.events.stats(self.stats())
                continue
            if audio_chunk:
                t0 = time.perf_counter()
                if resume_pending:
                    for buffered in resume_pending:
                        stream.accept(buffered)
                    resume_pending.clear()
                stream.accept(chunk)
                text = stream.decode()
                self._asr_seconds += time.perf_counter() - t0
                idle_since = time.monotonic()
            else:
                text = stream.text()
                if time.monotonic() - idle_since > 30:
                    # 长时间无音频，释放资源
                    self.events.status("长时间无音频输入")
                    idle_since = time.monotonic()
            now = time.monotonic()
            if text != last_text:
                last_text = text
                self.events.partial(seg_id, text)
            endpoint = stream.is_endpoint()
            for piece in seg.update(text, now, endpoint=endpoint):
                self.events.partial(seg_id, "")
                self._submit(seg_id, piece)
                seg_id += 1
            if endpoint:
                rest = seg.flush(now)
                if rest:
                    self._submit(seg_id, rest)
                    seg_id += 1
                self._finish_utterance()
                stream.reset()
                seg.reset()
                last_text = ""
                self.events.partial(seg_id, "")
            if now - last_stats >= 1.0:
                last_stats = now
                self.events.stats(self.stats())

    # ------------------------------------------------------------------ Windows 实时字幕主循环
    def _handle_wlc_events(self, events, seg_id: int) -> tuple[int, bool]:
        """处理一批 LiveCaptionsStream 事件：final→清 partial、提交、换段；partial→发给当前段。

        返回 ``(新的 seg_id, 本批是否有 final)``；有 final 时调用 ``_finish_utterance()``
        （WLC 模式没有音频，语音直译/语音译语音在那里自然跳过）。
        """
        got_final = False
        for kind, text in events or ():
            if kind == "final":
                text = str(text or "").strip()
                if not text:
                    continue
                self.events.partial(seg_id, "")
                self._submit(seg_id, text)
                seg_id += 1
                got_final = True
            elif kind == "partial":
                self.events.partial(seg_id, str(text or ""))
        if got_final:
            self._finish_utterance()
        return seg_id, got_final

    def _stop_local_source_quietly(self) -> None:
        """回退本地后兜底停音源（stop() 可能早于音源创建，幂等）。"""
        src = self._source
        if src is not None:
            try:
                src.stop()
            except Exception:  # noqa: BLE001
                pass

    def _run_live_captions_body(self) -> None:
        """Windows 实时字幕识别主循环（在 live-asr 线程里运行）。

        reader.start()/read_text() 必须同线程（UIA 线程要求），所以启动放在这里而不是 _setup。
        auto 模式启动失败（LiveCaptionsError）时回退本地流式 ASR；显式 live_captions 直接报错。
        """
        if self._stop.is_set():
            return  # 线程还没轮到运行就已被 stop()：不要白启动一次实时字幕
        reader = self._captions_reader
        if reader is None:
            reader = LiveCaptionsReader()
            self._captions_reader = reader
        try:
            try:
                baseline = reader.start()
            except LiveCaptionsError as exc:
                if not (self._captions_can_fallback and not self._stop.is_set()):
                    raise
                self.events.status(WLC_FALLBACK_STATUS.format(reason=exc))
                # 先释放 WLC reader（恢复窗口；此时尚未进入读取循环，不会丢字幕）
                try:
                    reader.stop(restore=True)
                except Exception:  # noqa: BLE001
                    pass
                self._asr_mode = "local"
                self._captions_mode_active = False
                self._start_local_backend()
                if self._stop.is_set():
                    self._stop_local_source_quietly()
                    return
                # 回退后要像本地模式一样有采集线程（start() 当时按 WLC 没建）
                capture = threading.Thread(
                    target=self._capture_loop, name="live-capture", daemon=True
                )
                self._threads.append(capture)
                capture.start()
                try:
                    self._run_loop_body()
                finally:
                    if self._stop.is_set():
                        self._stop_local_source_quietly()
                return
            if self._stop.is_set():
                return
            language = str(getattr(reader, "language_name", "") or "")
            if language and not wlc_language_matches(language, getattr(self.cfg, "src_lang", "auto")):
                # 实时字幕语言与源语言不一致时不会/很难识别出文字：直接给出当前实际语言，
                # 别让用户只看到 8s 后的「没有收到文字」。
                self.events.status(WLC_LANGUAGE_MISMATCH_STATUS.format(language=language))
            self._read_live_captions_loop(
                reader, baseline if isinstance(baseline, str) else "", language
            )
        finally:
            # reader.stop 只用 Win32 ctypes（不访问 UIA），可在识别线程收尾；
            # stop() 里 join 之后也会再调一次（幂等），保证窗口恢复。
            try:
                reader.stop(restore=True)
            except Exception:  # noqa: BLE001 - 恢复窗口失败不能掩盖识别异常
                pass

    def _read_live_captions_loop(self, reader, baseline: str, language: str = "") -> None:
        """轮询实时字幕滚动全文 → LiveCaptionsStream 断句 → partial/final → 提交/翻译。"""
        stream = LiveCaptionsStream(
            stable_s=float(getattr(self, "WLC_STABLE_S", WLC_STABLE_S)),
            idle_flush_s=float(getattr(self, "WLC_IDLE_FLUSH_S", WLC_IDLE_FLUSH_S)),
        )
        stream.reset(baseline)
        base_norm = " ".join(baseline.split())
        seg_id = 1
        self._utt_items = []
        last_full = ""
        saw_text = False
        hint_done = False
        poll_s = max(0.005, float(getattr(self, "WLC_POLL_S", WLC_POLL_S)))
        hint_s = float(getattr(self, "WLC_NO_TEXT_HINT_S", WLC_NO_TEXT_HINT_S))
        stats_interval = max(
            0.05, float(getattr(self, "WLC_STATS_INTERVAL_S", WLC_STATS_INTERVAL_S))
        )
        max_read_errors = max(1, int(getattr(self, "WLC_MAX_READ_ERRORS", WLC_MAX_READ_ERRORS)))
        started_at = time.monotonic()
        last_stats = started_at
        read_errors = 0
        # WLC 模式没有音频电平可算：启动时发一次 0，避免界面残留上一轮的电平条
        self._emit_level(0.0)
        try:
            while not self._stop.is_set():
                now = time.monotonic()
                try:
                    full = reader.read_text()
                    read_errors = 0
                except Exception as exc:  # noqa: BLE001 - 注入的 reader 可能抛；连续失败才放弃
                    read_errors += 1
                    if read_errors >= max_read_errors:
                        raise LiveCaptionsError(f"读取 Windows 实时字幕失败：{exc}") from exc
                    self._stop.wait(poll_s)
                    continue
                if not isinstance(full, str):
                    full = ""
                # 基线旧字幕不算"收到新文字"：旧字幕一直挂着但没新内容时仍要提示
                if full.strip() and " ".join(full.split()) != base_norm:
                    saw_text = True
                if not hint_done and not saw_text and now - started_at >= hint_s:
                    hint_done = True
                    if language:
                        self.events.status(WLC_NO_TEXT_HINT_LANG_STATUS.format(language=language))
                    else:
                        self.events.status(WLC_NO_TEXT_HINT_STATUS)
                last_full = full
                events = stream.update(full, now)
                if events:
                    seg_id, _ = self._handle_wlc_events(events, seg_id)
                if now - last_stats >= stats_interval:
                    last_stats = now
                    self.events.stats(self.stats())
                self._stop.wait(poll_s)
            # 显式停止：把稳定窗口未满/空闲未收尾的最后一句强制收尾，尽量不丢尾句
            try:
                tail = stream.update(
                    last_full,
                    time.monotonic() + max(stream.stable_s, stream.idle_flush_s) + 0.1,
                )
                if tail:
                    self._handle_wlc_events(tail, seg_id)
            except Exception:  # noqa: BLE001 - 收尾失败不能拖垮停止流程
                pass
        finally:
            self._level_to_zero()

    def _submit(self, seg_id: int, text: str) -> None:
        text = text.strip()
        if not text:
            return
        # 只有最终提交的整句才补标点；partial 事件保持 ASR 原始文本。
        text = self._apply_punctuation(text)
        self._stats.segments += 1
        self._utt_items.append((seg_id, text))
        self.events.committed(seg_id, text)
        try:
            self._mt_q.put((seg_id, text, time.perf_counter(), None), timeout=0.5)
        except queue.Full:
            pass

    def _finish_utterance(self) -> None:
        """整句结束：本地精修，或把整句音频交给 B站 S2TT/S2ST。"""
        items = self._utt_items
        self._utt_items = []
        audio = self._take_utt_audio()
        utt_id = self._utt_id
        self._utt_id += 1
        if not items:
            return
        ids = [i for i, _ in items]
        full = self._join_texts([t for _, t in items])
        speech = getattr(self.cfg, "speech_engine", "local")
        s2st = getattr(self.cfg, "s2st_model", "")
        enough_audio = audio.size >= int(AUDIO_SAMPLE_RATE * 0.4)

        if speech != "local":
            if enough_audio:
                self._put_echo(("s2tt", utt_id, ids, audio, full))
            else:
                self._put_refine(utt_id, ids, full)
        elif getattr(self.cfg, "refine", True) and len(items) >= 2:
            self._put_refine(utt_id, ids, full)

        if s2st and enough_audio:
            # 语音译语音单独线程播放，避免阻塞下一条 S2TT 字幕
            threading.Thread(
                target=self._run_s2st,
                args=(audio, full),
                name="live-s2st",
                daemon=True,
            ).start()

    def _take_utt_audio(self) -> np.ndarray:
        with self._audio_lock:
            chunks = self._utt_audio
            self._utt_audio = []
            self._utt_audio_samples = 0
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks).astype(np.float32, copy=False)

    def _put_refine(self, utt_id: int, ids: list[int], full: str) -> None:
        try:
            self._mt_q.put((-2, full, time.perf_counter(), (utt_id, ids)), timeout=0.5)
        except queue.Full:
            pass

    def _put_echo(self, item: tuple) -> None:
        try:
            self._echo_q.put(item, timeout=0.5)
        except queue.Full:
            self.events.status("语音直译队列已满，本条回退本地精修")
            if item[0] == "s2tt":
                self._put_refine(item[1], item[2], item[4])

    @staticmethod
    def _join_texts(texts: list[str]) -> str:
        joined = "".join(texts)
        cjk = sum(1 for ch in joined if "\u3400" <= ch <= "\u9fff")
        sep = "" if cjk > len(joined) * 0.3 else " "
        return sep.join(texts)

    def _echo_loop(self) -> None:
        # 处理到 "-1" 哨兵为止：stop() / 收尾都会放哨兵，队列里已排队的任务先做完
        while True:
            try:
                kind, utt_id, ids, audio, full = self._echo_q.get(timeout=0.3)
            except queue.Empty:
                if self._stop.is_set() and self._echo_q.empty():
                    break  # 兜底：没有哨兵也退出，避免空转
                continue
            if kind == "-1":
                break
            if kind == "s2tt":
                self._run_s2tt(utt_id, ids, audio, full)

    def _run_s2tt(self, utt_id: int, ids: list[int], audio: np.ndarray, full: str) -> None:
        from app.engine.echo import audio_to_wav

        t0 = time.perf_counter()
        tgt = self.cfg.tgt_lang.lower()
        src_lang = self.cfg.src_lang
        if src_lang == "auto":
            from app.engine.lang import detect_lang

            src_lang = detect_lang(full)
        # 公开 S2TT 目前只做中文源→其他语言；非中文源（英文原样返回转写，日/韩/俄/泰/阿/印地
        # 的结果不可靠）直接走本地精修，省掉 5~7 秒的无效等待。
        if src_lang == tgt:
            self._local_refine(utt_id, ids, full, src_lang, t0)
            return
        if src_lang != "zh":
            if not self._s2tt_warned:
                self._s2tt_warned = True
                self.events.status("S2TT 暂不支持非中文源，已改用本地整句精修")
            self._local_refine(utt_id, ids, full, src_lang, t0)
            return
        model = "9b" if str(getattr(self.cfg, "speech_engine", "")).endswith("9b") else "2b"
        try:
            result = self._echo_client.translate(
                audio_to_wav(audio, AUDIO_SAMPLE_RATE),
                self.cfg.tgt_lang,
                self.cfg.src_lang,
                model=model,
            )
        except Exception as exc:  # noqa: BLE001
            self.events.status(f"S2TT 失败，回退本地整句精修：{exc}")
            self._local_refine(utt_id, ids, full, src_lang, t0)
            return
        latency = time.perf_counter() - t0
        # 在线 S2TT 返回的源文本替换已提交文本时，同样在显示/精修前补标点
        src_text = result.src_text or ""
        src_text = self._apply_punctuation(src_text) if src_text else full
        self.events.refined(
            utt_id,
            list(ids),
            src_text,
            result.text,
            latency,
        )

    def _local_refine(
        self, utt_id: int, ids: list[int], full: str, src_lang: str, t0: float
    ) -> None:
        """S2TT 不可用/不支持方向时，用本地翻译补一次整句精修。"""
        try:
            dst = self._translator.translate(full, src_lang, self.cfg.tgt_lang)
            self.events.refined(
                utt_id, list(ids), full, dst, time.perf_counter() - t0
            )
        except Exception as exc:  # noqa: BLE001
            self.events.error(f"S2TT 与本地精修均失败：{exc}")

    def _run_s2st(self, audio: np.ndarray, full: str) -> None:
        from app.engine.echo import S2ST_TARGETS, audio_to_wav

        with self._s2st_lock:
            self._run_s2st_locked(audio, full, S2ST_TARGETS, audio_to_wav)

    def _run_s2st_locked(self, audio, full, targets, audio_to_wav) -> None:
        tgt = self.cfg.tgt_lang.lower()
        if tgt not in targets:
            if not self._s2st_warned:
                self._s2st_warned = True
                self.events.status(f"S2ST 不支持 {tgt}，已跳过语音译语音")
            return
        src = self.cfg.src_lang
        if src == "auto":
            from app.engine.lang import detect_lang

            src = detect_lang(full)
        if src != "zh":
            if not self._s2st_warned:
                self._s2st_warned = True
                self.events.status("S2ST 公开接口目前仅支持中文语音源，非中文源已跳过")
            return
        if src == tgt:
            return
        model = "9b" if str(getattr(self.cfg, "s2st_model", "")).lower() == "9b" else "2b"
        try:
            result = self._echo_client.dub(
                audio_to_wav(audio, AUDIO_SAMPLE_RATE),
                tgt,
                self.cfg.src_lang,
                model=model,
            )
        except Exception as exc:  # noqa: BLE001
            self.events.status(f"S2ST 失败（字幕不受影响）：{exc}")
            return
        player = self._echo_player
        if player is not None:
            if not player.play_wav(result.wav_bytes):
                self.events.status(player.last_error or "S2ST 播放失败")
        _ = full

    def _mt_loop(self) -> None:
        # 处理到 -1 哨兵为止：音频自然结束时 _run_loop 会先把剩余片段 flush 进队列
        # 再放哨兵，这样最后几句不会丢。兜底：_stop 已置位、队列取空且 _run_loop
        # 已经退出（不会再有新的提交/哨兵）时退出，避免空转。
        run = self._run_thread
        while True:
            try:
                seg_id, text, t_commit, meta = self._mt_q.get(timeout=0.3)
            except queue.Empty:
                if (
                    self._stop.is_set()
                    and (run is None or not run.is_alive())
                    and self._mt_q.empty()
                ):
                    break
                continue
            if seg_id == -1:
                break
            t0 = time.perf_counter()
            try:
                src_lang = self.cfg.src_lang
                if src_lang == "auto":
                    from app.engine.lang import detect_lang

                    src_lang = detect_lang(text)
                dst = self._translator.translate(text, src_lang, self.cfg.tgt_lang)
            except Exception as exc:  # noqa: BLE001
                self.events.error(f"翻译失败：{exc}")
                continue
            latency = time.perf_counter() - t_commit
            if seg_id == -2:
                utt_id, ids = meta  # type: ignore[misc]
                self.events.refined(utt_id, list(ids), text, dst, latency)
                continue
            self._stats.latencies.append(latency)
            self.events.translated(seg_id, text, dst, latency)
            if (
                self._speaker is not None
                and dst
                and not getattr(self.cfg, "s2st_model", "")
                and getattr(self, "_asr_mode", "local") != "live_captions"
            ):
                # WLC 模式忽略朗读（cfg.tts 不生效）：即便注入了 speaker 也不播报
                try:
                    self._speaker.say(dst, self.cfg.tgt_lang)
                except Exception:  # noqa: BLE001
                    pass
            _ = t0
