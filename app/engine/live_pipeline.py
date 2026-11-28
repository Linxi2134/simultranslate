"""实时同传流水线：音频采集 → 流式 ASR → 增量切分 → 翻译 →（可选）朗读。

设计为纯 Python 线程模型，不依赖 Qt；事件通过回调抛出，由控制器转成 Qt 信号。
"""
from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from app.config import ASR_DIR, AUDIO_SAMPLE_RATE, TTS_DIR
from app.models import LiveConfig


class LiveEvents(Protocol):
    def partial(self, seg_id: int, text: str) -> None: ...
    def committed(self, seg_id: int, text: str) -> None: ...
    def translated(self, seg_id: int, src: str, dst: str, latency: float) -> None: ...
    def refined(self, utt_id: int, seg_ids: list[int], src: str, dst: str, latency: float) -> None: ...
    def status(self, message: str) -> None: ...
    def error(self, message: str) -> None: ...
    def stats(self, data: dict) -> None: ...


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

    def __init__(
        self,
        cfg: LiveConfig,
        events: LiveEvents,
        asr=None,
        translator=None,
        speaker=None,
        segmenter=None,
        source=None,
    ) -> None:
        self.cfg = cfg
        self.events = events
        self._asr = asr
        self._translator = translator
        self._speaker = speaker
        self._segmenter = segmenter
        self._source = source
        self._stop = threading.Event()
        self._audio_q: queue.Queue[np.ndarray | None] = queue.Queue(maxsize=200)
        self._mt_q: queue.Queue[tuple] = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._stats = _Stats()
        self._next_id = 1
        self._utt_id = 1
        self._utt_items: list[tuple[int, str]] = []
        self._asr_seconds = 0.0
        self._lock = threading.Lock()
        # TTS 朗读会把译文播到扬声器，loopback 会把它再录进来形成回环；
        # 朗读期间丢弃采集，恢复后重置识别流。
        self._tts_active = False
        self._resync_needed = False
        self._tts_dropped_s = 0.0

    # ------------------------------------------------------------------ 生命周期
    @property
    def running(self) -> bool:
        return self._threads and not self._stop.is_set()

    def stats(self) -> dict:
        return self._stats.as_dict(self._asr_seconds)

    def start(self) -> None:
        if self._threads:
            return
        self._stop.clear()
        self._setup()
        self._threads = [
            threading.Thread(target=self._capture_loop, name="live-capture", daemon=True),
            threading.Thread(target=self._run_loop, name="live-asr", daemon=True),
            threading.Thread(target=self._mt_loop, name="live-mt", daemon=True),
        ]
        for t in self._threads:
            t.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        try:
            self._audio_q.put_nowait(None)
        except queue.Full:
            pass
        try:
            self._mt_q.put_nowait((-1, "", 0.0, None))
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
        if self._speaker is not None:
            try:
                self._speaker.stop()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ 初始化
    def _setup(self) -> None:
        e = self.events
        from app.engine import model_cache

        if self._translator is None:
            self._translator = model_cache.get_translator(self.cfg.mt_mode)
        if self._asr is None:
            self._asr = model_cache.get_asr(self.cfg.num_threads)
        if self._segmenter is None:
            from app.engine.segmenter import LiveSegmenter

            self._segmenter = LiveSegmenter()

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
        if not getattr(self._asr, "is_ready", False):
            try:
                self._asr.load()
            except Exception as exc:  # noqa: BLE001
                e.error(f"识别模型加载失败：{exc}")
                raise
        if self.cfg.tts and self._speaker is None:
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
        self._source.start()
        e.status("同传已开始")

    def _make_source(self):
        from app.engine import audio

        cfg = self.cfg
        if cfg.source == "file":
            return audio.WavFileSource(cfg.file_path, realtime=True)
        if cfg.source == "mic":
            dev = None
            if cfg.device_id:
                dev = audio.find_device(cfg.device_id)
            return audio.MicSource(dev)
        dev = audio.find_device(cfg.device_id) if cfg.device_id else audio.default_loopback()
        return audio.LoopbackSource(dev)

    # ------------------------------------------------------------------ 线程
    def _tts_playing(self) -> bool:
        spk = self._speaker
        if spk is None:
            return False
        try:
            return bool(getattr(spk, "playing", False))
        except Exception:  # noqa: BLE001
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
            if self._tts_active:  # 朗读中：丢弃，防止回环
                self._tts_dropped_s += len(chunk) / AUDIO_SAMPLE_RATE
                continue
            with self._lock:
                self._stats.audio_seconds += len(chunk) / AUDIO_SAMPLE_RATE
            try:
                self._audio_q.put(chunk, timeout=0.5)
            except queue.Full:
                pass

    def _run_loop(self) -> None:
        stream = self._asr.new_stream()
        seg_id = 1
        last_text = ""
        seg = self._segmenter
        seg.reset()
        self._utt_items = []
        last_stats = 0.0
        idle_since = time.monotonic()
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
            try:
                chunk = self._audio_q.get(timeout=0.15)
            except queue.Empty:
                chunk = False  # 超时：仍推进稳定性切分
            if chunk is None:  # 音频结束
                rest = seg.flush(time.monotonic())
                if rest:
                    self._submit(seg_id, rest)
                self._finish_utterance()
                self.events.status("音频已结束")
                self._stop.set()
                break
            if isinstance(chunk, np.ndarray) and chunk.size:
                t0 = time.perf_counter()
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
        # 收尾
        try:
            self._mt_q.put((-1, "", 0.0))
        except queue.Full:
            pass

    def _submit(self, seg_id: int, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self._stats.segments += 1
        self._utt_items.append((seg_id, text))
        self.events.committed(seg_id, text)
        try:
            self._mt_q.put((seg_id, text, time.perf_counter(), None), timeout=0.5)
        except queue.Full:
            pass

    def _finish_utterance(self) -> None:
        """整句结束：把本句所有片段拼起来，交给同一 MT 线程做一次精修翻译。"""
        items = self._utt_items
        self._utt_items = []
        if not getattr(self.cfg, "refine", True):
            self._utt_id += 1
            return
        if len(items) >= 2:
            full = self._join_texts([t for _, t in items])
            try:
                self._mt_q.put(
                    (-2, full, time.perf_counter(), (self._utt_id, [i for i, _ in items])),
                    timeout=0.5,
                )
            except queue.Full:
                pass
        self._utt_id += 1

    @staticmethod
    def _join_texts(texts: list[str]) -> str:
        joined = "".join(texts)
        cjk = sum(1 for ch in joined if "\u3400" <= ch <= "\u9fff")
        sep = "" if cjk > len(joined) * 0.3 else " "
        return sep.join(texts)

    def _mt_loop(self) -> None:
        while not self._stop.is_set():
            try:
                seg_id, text, t_commit, meta = self._mt_q.get(timeout=0.3)
            except queue.Empty:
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
            if self._speaker is not None and dst:
                try:
                    self._speaker.say(dst, self.cfg.tgt_lang)
                except Exception:  # noqa: BLE001
                    pass
            _ = t0
