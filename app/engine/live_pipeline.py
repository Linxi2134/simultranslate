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
        self._setup()
        # 上一次 stop() 留在队列里的哨兵/残余任务不能带到新一轮（否则 MT 线程一启动就退出）
        self._drain(self._mt_q)
        self._drain(self._echo_q)
        self._threads = [
            threading.Thread(target=self._capture_loop, name="live-capture", daemon=True),
            threading.Thread(target=self._run_loop, name="live-asr", daemon=True),
            threading.Thread(target=self._mt_loop, name="live-mt", daemon=True),
            threading.Thread(target=self._echo_loop, name="live-echo", daemon=True),
        ]
        self._run_thread = self._threads[1]  # live-asr：_mt_loop 用它判断收尾是否结束
        for t in self._threads:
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
        if self._speaker is not None:
            try:
                self._speaker.stop()
            except Exception:  # noqa: BLE001
                pass
        if self._echo_player is not None:
            self._echo_player.stop()

    @staticmethod
    def _drain(q: queue.Queue) -> None:
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                return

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

    def _run_loop_body(self) -> None:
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
                if self._stop.is_set():
                    break  # 显式停止：交给下面统一的收尾
                chunk = False  # 超时：仍推进稳定性切分
            if chunk is None:  # 音频结束
                rest = seg.flush(time.monotonic())
                if rest:
                    self._submit(seg_id, rest)
                self._finish_utterance()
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
        self.events.refined(
            utt_id,
            list(ids),
            result.src_text or full,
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
            if self._speaker is not None and dst and not getattr(self.cfg, "s2st_model", ""):
                try:
                    self._speaker.say(dst, self.cfg.tgt_lang)
                except Exception:  # noqa: BLE001
                    pass
            _ = t0
