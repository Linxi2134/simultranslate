"""可选 TTS：sherpa-onnx OfflineTts（vits-melo-tts-zh_en，中英混读）。

契约（docs/ARCH.md）::

    class Speaker:
        is_ready: bool
        def load(self) -> None
        def say(self, text: str, lang: str = "zh") -> None   # 异步队列，不阻塞
        def stop(self) -> None

- 模型缺失 → ``is_ready=False``，``say()`` 直接返回（调用方跳过即可）。
- ``say()`` 只入队；后台线程合成并通过 soundcard 播放到默认扬声器。每个工作线程
  有自己的停止事件：``stop()`` 之后旧线程即使还在合成里，也会带着"已停止"标记
  退出，不会和新线程抢着播放。
- 播放分段（默认 50ms/块），``stop()`` 能在毫秒级中断。

附加接口（测试/控制器可用）：``synthesize()``、``wait()``、``playing``、``error``。
"""
from __future__ import annotations

import queue
import threading
import time
from pathlib import Path

import numpy as np

from app.config import TTS_DIR

__all__ = ["Speaker", "resolve_tts_files"]

_PLAY_BLOCK_S = 0.05  # 播放分块，越小 stop() 越灵敏


def resolve_tts_files(model_dir: Path | None = None) -> dict[str, str] | None:
    """解析 TTS 模型文件；缺 model/tokens 时返回 None。

    ``models`` 为候选 onnx（逗号分隔，int8 优先），load() 会按序尝试——
    发布包里某个量化文件损坏时能自动退回 fp32。
    """
    d = Path(model_dir) if model_dir is not None else TTS_DIR
    try:
        if not d.is_dir():
            return None
    except OSError:
        return None
    preferred = [d / "model.int8.onnx", d / "model.onnx"]
    candidates = [str(p) for p in preferred if p.is_file()]
    if not candidates:
        candidates = [str(p) for p in sorted(d.glob("*.onnx")) if p.is_file()]
    if not candidates:
        return None
    tokens = d / "tokens.txt"
    if not tokens.is_file():
        return None
    files = {"model": candidates[0], "models": ",".join(candidates), "tokens": str(tokens)}
    lexicon = d / "lexicon.txt"
    if lexicon.is_file():
        files["lexicon"] = str(lexicon)
    if (d / "dict").is_dir():
        files["dict_dir"] = str(d / "dict")
    fsts = [p for p in ("date.fst", "number.fst", "phone.fst", "new_heteronym.fst") if (d / p).is_file()]
    if fsts:
        files["rule_fsts"] = ",".join(str(d / p) for p in fsts)
    return files


def _sc():
    try:
        import soundcard as sc  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"soundcard 不可用: {exc}") from exc
    return sc


class Speaker:
    """异步语音朗读器（单例使用；多路请各建实例，但扬声器是共享的）。"""

    def __init__(
        self,
        model_dir: Path | None = None,
        num_threads: int = 2,
        sid: int = 0,
        speed: float = 1.0,
        speaker_name: str = "",
    ) -> None:
        self.model_dir: Path = Path(model_dir) if model_dir is not None else TTS_DIR
        self.num_threads = max(1, int(num_threads))
        self.sid = int(sid)
        self.speed = float(speed)
        self.speaker_name = speaker_name  # 空 = 默认扬声器
        self._files = resolve_tts_files(self.model_dir)
        self._tts = None
        self._failed = False
        self._lock = threading.RLock()
        self._state_lock = threading.RLock()  # worker / 停止事件 / _playing（不与模型加载共用锁）
        self._queue: queue.Queue[str | None] = queue.Queue(maxsize=32)
        self._stop = threading.Event()  # 当前工作线程的停止事件（随线程创建/替换）
        self._worker: threading.Thread | None = None
        self._say_count = 0
        self._speak_time = 0.0   # 累计合成耗时
        self._audio_time = 0.0   # 累计合成音频时长
        self._playing = False
        self.last_error: str | None = None
        self.load_time = 0.0
        self.model_used: str = ""
        self._bad_models: list[str] = []

    # ------------------------------------------------------------------ 状态
    @property
    def is_ready(self) -> bool:
        if self._tts is not None:
            return True
        return self._files is not None and not self._failed

    @property
    def loaded(self) -> bool:
        return self._tts is not None

    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def error(self) -> str | None:
        return self.last_error

    @property
    def sample_rate(self) -> int:
        with self._lock:
            if self._tts is not None:
                try:
                    return int(self._tts.sample_rate)
                except Exception:  # noqa: BLE001
                    pass
        return 44100

    @property
    def stats(self) -> dict:
        return {
            "say": self._say_count,
            "synth_s": round(self._speak_time, 3),
            "audio_s": round(self._audio_time, 3),
            "rtf": round(self._speak_time / self._audio_time, 4) if self._audio_time else 0.0,
            "queue": self._queue.qsize(),
        }

    def describe(self) -> str:
        if not self._files:
            return f"TTS 模型缺失: {self.model_dir}"
        if self.model_used:
            name = Path(self.model_used).name
        else:
            cands = [m for m in self._files.get("models", self._files["model"]).split(",") if m]
            usable = [m for m in cands if m not in self._bad_models]
            name = Path(usable[0]).name if usable else "无可用模型"
        bad = f"，损坏: {len(self._bad_models)}" if self._bad_models and not self.loaded else ""
        return f"TTS: {name}{bad} ({'已加载' if self.loaded else '未加载'})"

    # ------------------------------------------------------------------ 加载
    def load(self) -> None:
        """创建 OfflineTts（可重复调用）。模型缺失抛 RuntimeError。"""
        with self._lock:
            if self._tts is not None:
                return
            if self._files is None:
                self._failed = True
                msg = f"TTS 模型未就绪: {self.model_dir}"
                self.last_error = msg
                raise RuntimeError(msg)
            try:
                import sherpa_onnx
            except Exception as exc:  # noqa: BLE001
                self._failed = True
                self.last_error = f"导入 sherpa_onnx 失败: {exc}"
                raise RuntimeError(self.last_error) from exc

            t0 = time.perf_counter()
            rule_fsts = self._files.get("rule_fsts", "")
            fst_variants = [rule_fsts, ""] if rule_fsts else [""]
            models = [m for m in self._files.get("models", self._files["model"]).split(",") if m]
            attempts = [(m, f) for m in models for f in fst_variants]
            last_exc: Exception | None = None
            for model_path, fsts in attempts:
                try:
                    vits = sherpa_onnx.OfflineTtsVitsModelConfig(
                        model=model_path,
                        lexicon=self._files.get("lexicon", ""),
                        tokens=self._files["tokens"],
                        data_dir="",
                        dict_dir=self._files.get("dict_dir", ""),
                    )
                    model_cfg = sherpa_onnx.OfflineTtsModelConfig(
                        vits=vits,
                        num_threads=self.num_threads,
                        debug=False,
                        provider="cpu",
                    )
                    cfg = sherpa_onnx.OfflineTtsConfig(
                        model=model_cfg, rule_fsts=fsts, max_num_sentences=1
                    )
                    self._tts = sherpa_onnx.OfflineTts(cfg)
                    self.model_used = model_path
                    break
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    self._tts = None
                    if model_path not in self._bad_models:
                        self._bad_models.append(model_path)
            if self._tts is None:
                self._failed = True
                self.last_error = f"TTS 模型加载失败: {last_exc}"
                raise RuntimeError(self.last_error) from last_exc
            self.load_time = time.perf_counter() - t0
            self._failed = False
            self.last_error = None

    # ------------------------------------------------------------------ 合成
    def synthesize(self, text: str, lang: str = "zh", speed: float | None = None):
        """同步合成，返回 ``(np.float32 mono, sample_rate)``。"""
        text = (text or "").strip()
        if not text:
            return np.zeros(0, dtype=np.float32), self.sample_rate
        if self._tts is None:
            self.load()
        assert self._tts is not None
        t0 = time.perf_counter()
        audio = self._tts.generate(text, sid=self.sid, speed=self.speed if speed is None else float(speed))
        dt = time.perf_counter() - t0
        samples = np.asarray(audio.samples, dtype=np.float32)
        sr = int(audio.sample_rate)
        with self._lock:
            self._speak_time += dt
            self._audio_time += samples.size / float(sr or 1)
        if samples.size == 0:
            raise RuntimeError("TTS 合成结果为空")
        return samples, sr

    # ------------------------------------------------------------------ 朗读
    def say(self, text: str, lang: str = "zh") -> bool:
        """异步朗读（入队后立即返回）。模型不可用时直接返回 False。"""
        text = (text or "").strip()
        if not text:
            return False
        if not self.is_ready:
            return False
        with self._state_lock:
            self._ensure_worker()
            try:
                self._queue.put_nowait(text)
            except queue.Full:
                return False
            self._say_count += 1
            return True

    def _ensure_worker(self) -> None:
        with self._state_lock:
            if self._worker is not None and self._worker.is_alive():
                return
            # 每个 worker 一个全新的 Event：stop() 置位的是旧 worker 的事件，
            # 旧 worker（即使 join 超时、还卡在合成里）带着"已停止"标记退出，
            # 不会再播放过期的音频
            self._stop = threading.Event()
            self._worker = threading.Thread(
                target=self._run, args=(self._stop,), name="Speaker-worker", daemon=True
            )
            self._worker.start()

    def _run(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                text = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if text is None:
                break
            if stop.is_set():
                break
            try:
                samples, sr = self.synthesize(text)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"TTS 合成失败: {exc}"
                continue
            if stop.is_set():
                break
            try:
                self._play(samples, sr, stop)
            except Exception as exc:  # noqa: BLE001
                self.last_error = f"TTS 播放失败: {exc}"

    def _play(self, samples: np.ndarray, sample_rate: int, stop: threading.Event) -> None:
        # 与 stop() 在同一把锁下判定：已被停止/已被新 worker 取代的线程绝不置 _playing，
        # 也就不会播放过期的音频
        with self._state_lock:
            if stop.is_set() or self._worker is not threading.current_thread():
                return
            self._playing = True
        try:
            self._play_open(samples, sample_rate, stop)
        finally:
            # 只清自己的标志：stop() 之后可能已有新 worker 在播放，旧 worker 不能盖掉它
            with self._state_lock:
                if self._worker is threading.current_thread():
                    self._playing = False

    def _play_open(self, samples: np.ndarray, sample_rate: int, stop: threading.Event) -> None:
        sc = _sc()
        spk = sc.default_speaker() if not self.speaker_name else sc.get_speaker(self.speaker_name)
        block = max(1, int(sample_rate * _PLAY_BLOCK_S))
        with spk.player(samplerate=sample_rate) as player:
            for i in range(0, samples.size, block):
                if stop.is_set():
                    break
                player.play(samples[i : i + block])

    def stop(self) -> None:
        """停止朗读并清空队列（立即返回）。"""
        with self._state_lock:
            stop = self._stop
            worker = self._worker
            self._worker = None
            self._playing = False
            stop.set()  # 只置位旧 worker 的事件，且永不清除
            while True:  # 在同一把锁里清队列：say() 不会往已停止的 worker 队列里补文本
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=1.5)

    def wait(self, timeout: float = 5.0) -> bool:
        """等待队列清空且播放结束（测试用）；返回是否在超时前完成。"""
        end = time.perf_counter() + max(0.0, float(timeout))
        while time.perf_counter() < end:
            if self._queue.empty() and not self._playing:
                return True
            time.sleep(0.02)
        return self._queue.empty() and not self._playing

    def close(self) -> None:
        self.stop()
        with self._lock:
            self._tts = None

    def __enter__(self) -> "Speaker":
        self.load()
        return self

    def __exit__(self, *exc) -> None:
        self.close()
