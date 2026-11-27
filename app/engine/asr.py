"""流式语音识别封装（sherpa-onnx streaming Zipformer 中英双语 int8）。

契约（docs/ARCH.md）::

    class StreamingASR:
        def __init__(self, model_dir: Path | None = None, num_threads: int = 2)
        is_ready: bool
        def load(self) -> None
        def new_stream(self) -> "AsrStream"
    class AsrStream:
        def accept(self, samples: np.ndarray) -> None   # float32 mono 16kHz, [-1,1]
        def decode(self) -> str                          # 解码所有就绪帧，返回当前全文
        def text(self) -> str
        def is_endpoint(self) -> bool
        def reset(self) -> None

模型目录默认 app.config.ASR_DIR（纯 ASCII 路径）。优先使用 ``*int8*.onnx``
（encoder/decoder/joiner 各自 glob），没有则退回 fp32。

端点检测参数按契约：rule1=2.0s（尾部静音）、rule2=1.0s（有结果时的尾部静音）、
rule3=15.0s（长句强制断点）。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import numpy as np

from app.config import ASR_DIR, AUDIO_SAMPLE_RATE

SAMPLE_RATE = AUDIO_SAMPLE_RATE  # 16000
FEATURE_DIM = 80

__all__ = ["StreamingASR", "AsrStream", "SAMPLE_RATE", "resolve_model_files", "MODEL_FILES_HINT"]

# 期望的模型文件名（下载包 sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20）
MODEL_FILES_HINT = (
    "encoder-epoch-99-avg-1*.onnx / decoder-epoch-99-avg-1*.onnx / "
    "joiner-epoch-99-avg-1*.onnx / tokens.txt"
)


def _pick(model_dir: Path, kind: str) -> str | None:
    """按 ``kind``（encoder/decoder/joiner）挑一个 onnx 文件，int8 优先。"""
    patterns = (
        f"{kind}*.int8.onnx",
        f"*{kind}*int8*.onnx",
        f"{kind}*.onnx",
        f"*{kind}*.onnx",
    )
    for pat in patterns:
        hits = sorted(p for p in model_dir.glob(pat) if p.is_file())
        if hits:
            return str(hits[0])
    return None


def resolve_model_files(model_dir: Path | None = None) -> dict[str, str] | None:
    """解析模型文件；返回 ``{tokens, encoder, decoder, joiner}`` 或 None（不完整）。"""
    d = Path(model_dir) if model_dir is not None else ASR_DIR
    try:
        if not d.is_dir():
            return None
    except OSError:  # 路径不可访问（权限/设备名异常）
        return None
    tokens = d / "tokens.txt"
    if not tokens.is_file():
        return None
    files = {"tokens": str(tokens)}
    for kind in ("encoder", "decoder", "joiner"):
        path = _pick(d, kind)
        if path is None:
            return None
        files[kind] = path
    return files


class StreamingASR:
    """流式识别器（懒加载，可多线程调用；识别器线程安全，stream 各自独立）。"""

    def __init__(
        self,
        model_dir: Path | None = None,
        num_threads: int = 2,
        endpoint_rule1: float = 1.6,
        endpoint_rule2: float = 0.7,
        endpoint_rule3: float = 12.0,
        provider: str | None = None,
    ) -> None:
        self.model_dir: Path = Path(model_dir) if model_dir is not None else ASR_DIR
        self.num_threads: int = max(1, int(num_threads))
        self.provider = provider
        # 端点判定：rule2 决定「有识别结果后停顿多久算一句结束」。1.0s 太保守，
        # 0.7s 能明显缩短「说完→出字幕」的延迟，同时基本不误切。
        self.endpoint_rule1 = float(endpoint_rule1)
        self.endpoint_rule2 = float(endpoint_rule2)
        self.endpoint_rule3 = float(endpoint_rule3)
        self._files: dict[str, str] | None = resolve_model_files(self.model_dir)
        self._rec = None
        self._failed = False
        self._lock = threading.RLock()
        self.load_time: float = 0.0
        self.last_error: str | None = None

    # ------------------------------------------------------------------ 状态
    @property
    def is_ready(self) -> bool:
        """模型文件存在（或已加载）即可识别；load() 内部懒加载。加载失败后返回 False。"""
        if self._rec is not None:
            return True
        return self._files is not None and not self._failed

    @property
    def loaded(self) -> bool:
        return self._rec is not None

    @property
    def model_files(self) -> dict[str, str] | None:
        return dict(self._files) if self._files else None

    @property
    def using_int8(self) -> bool:
        if not self._files:
            return False
        return all("int8" in Path(self._files[k]).name for k in ("encoder", "decoder", "joiner"))

    def describe(self) -> str:
        if not self._files:
            return f"ASR 模型缺失: {self.model_dir}（需要 {MODEL_FILES_HINT}）"
        names = ", ".join(Path(self._files[k]).name for k in ("encoder", "decoder", "joiner"))
        return f"ASR: {names} (threads={self.num_threads}, {'已加载' if self.loaded else '未加载'})"

    # ------------------------------------------------------------------ 加载
    def load(self) -> None:
        """创建 OnlineRecognizer（可重复调用；线程安全）。模型缺失抛 RuntimeError。"""
        with self._lock:
            if self._rec is not None:
                return
            if self._files is None:
                self._failed = True
                msg = f"ASR 模型未就绪: {self.model_dir}（需要 {MODEL_FILES_HINT}）"
                self.last_error = msg
                raise RuntimeError(msg)
            try:
                import sherpa_onnx
            except Exception as exc:  # noqa: BLE001 - 依赖缺失时给出可读信息
                self._failed = True
                self.last_error = f"导入 sherpa_onnx 失败: {exc}"
                raise RuntimeError(self.last_error) from exc

            t0 = time.perf_counter()
            provider = self.provider
            if provider is None:
                try:
                    from app.engine import gpu

                    provider = "cuda" if gpu.cuda_enabled() else "cpu"
                except Exception:  # noqa: BLE001
                    provider = "cpu"
            try:
                rec = sherpa_onnx.OnlineRecognizer.from_transducer(
                    tokens=self._files["tokens"],
                    encoder=self._files["encoder"],
                    decoder=self._files["decoder"],
                    joiner=self._files["joiner"],
                    num_threads=self.num_threads,
                    sample_rate=SAMPLE_RATE,
                    feature_dim=FEATURE_DIM,
                    enable_endpoint_detection=True,
                    rule1_min_trailing_silence=self.endpoint_rule1,
                    rule2_min_trailing_silence=self.endpoint_rule2,
                    rule3_min_utterance_length=self.endpoint_rule3,
                    decoding_method="greedy_search",
                    provider=provider,
                )
            except Exception as exc:  # noqa: BLE001
                if provider != "cpu":
                    rec = sherpa_onnx.OnlineRecognizer.from_transducer(
                        tokens=self._files["tokens"],
                        encoder=self._files["encoder"],
                        decoder=self._files["decoder"],
                        joiner=self._files["joiner"],
                        num_threads=self.num_threads,
                        sample_rate=SAMPLE_RATE,
                        feature_dim=FEATURE_DIM,
                        enable_endpoint_detection=True,
                        rule1_min_trailing_silence=self.endpoint_rule1,
                        rule2_min_trailing_silence=self.endpoint_rule2,
                        rule3_min_utterance_length=self.endpoint_rule3,
                        decoding_method="greedy_search",
                        provider="cpu",
                    )
                else:
                    self._failed = True
                    self.last_error = f"ASR 模型加载失败: {exc}"
                    raise RuntimeError(self.last_error) from exc
            self.load_time = time.perf_counter() - t0
            self._rec = rec
            self._failed = False
            self.last_error = None

    def new_stream(self) -> "AsrStream":
        """新建一条流；未加载时先 load()。"""
        if self._rec is None:
            self.load()
        assert self._rec is not None
        return AsrStream(self, self._rec.create_stream())

    def close(self) -> None:
        with self._lock:
            self._rec = None

    # 便于 with 使用
    def __enter__(self) -> "StreamingASR":
        self.load()
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class AsrStream:
    """一条识别流：accept() 喂 16k float32 mono，decode() 取当前全文。"""

    def __init__(self, owner: StreamingASR, stream) -> None:
        self._owner = owner
        self._rec = owner._rec
        self._stream = stream
        self._lock = threading.RLock()
        self._text: str = ""
        self._accepted: int = 0      # 当前句已接受的采样点数（reset() 清零）
        self._total_accepted: int = 0  # 累计接受（跨 reset，用于 RTF）
        self._decode_time: float = 0.0
        self._steps: int = 0
        self._finished = False

    # ------------------------------------------------------------------ 喂数据
    def accept(self, samples: np.ndarray) -> None:
        """喂入 float32 mono 16kHz 采样（自动处理 int16/立体声）；空数组忽略。"""
        if samples is None:
            return
        arr = np.asarray(samples)
        if arr.size == 0:
            return
        if arr.ndim > 1:
            arr = arr.reshape(arr.shape[0], -1).mean(axis=1)
        if arr.dtype != np.float32:
            if arr.dtype == np.int16:
                arr = arr.astype(np.float32) / 32768.0
            else:
                arr = arr.astype(np.float32)
        arr = np.ascontiguousarray(arr, dtype=np.float32)
        with self._lock:
            if self._finished:
                raise RuntimeError("流已 finish()，请 reset() 或新建流")
            self._stream.accept_waveform(SAMPLE_RATE, arr)
            n = int(arr.size)
            self._accepted += n
            self._total_accepted += n

    # ------------------------------------------------------------------ 解码
    def decode(self) -> str:
        """解码全部就绪帧，返回当前全文（无新帧时直接返回上次结果）。"""
        with self._lock:
            t0 = time.perf_counter()
            steps = 0
            while self._rec.is_ready(self._stream):
                self._rec.decode_stream(self._stream)
                steps += 1
                if steps > 200_000:  # 防御：异常情况下不死循环
                    break
            self._decode_time += time.perf_counter() - t0
            self._steps += steps
            if steps or not self._text:
                text = self._rec.get_result(self._stream)
                if text is not None:
                    self._text = text
            return self._text

    def text(self) -> str:
        return self._text

    def is_endpoint(self) -> bool:
        with self._lock:
            return bool(self._rec.is_endpoint(self._stream))

    def reset(self) -> None:
        """端点后复位（清空上下文与文本缓存），可继续识别下一句。"""
        with self._lock:
            self._rec.reset(self._stream)
            self._text = ""
            self._accepted = 0
            self._finished = False

    def finish(self) -> str:
        """声明音频结束（冲刷尾部帧）并返回最终全文。此后再 accept 需先 reset()。"""
        with self._lock:
            if not self._finished:
                self._stream.input_finished()
                self._finished = True
            t0 = time.perf_counter()
            steps = 0
            while self._rec.is_ready(self._stream):
                self._rec.decode_stream(self._stream)
                steps += 1
                if steps > 200_000:
                    break
            self._decode_time += time.perf_counter() - t0
            self._steps += steps
            text = self._rec.get_result(self._stream)
            if text is not None:
                self._text = text
            return self._text

    # ------------------------------------------------------------------ 统计
    @property
    def duration(self) -> float:
        """当前句已接受音频的时长（秒）。"""
        return self._accepted / SAMPLE_RATE

    @property
    def total_duration(self) -> float:
        """跨 reset 累计的音频时长（秒）。"""
        return self._total_accepted / SAMPLE_RATE

    @property
    def decode_time(self) -> float:
        return self._decode_time

    @property
    def steps(self) -> int:
        return self._steps

    @property
    def rtf(self) -> float:
        """RTF = 累计解码耗时 / 累计音频时长。"""
        d = self._total_accepted / SAMPLE_RATE
        return self._decode_time / d if d > 0 else 0.0

    def __repr__(self) -> str:
        return (
            f"AsrStream(dur={self.duration:.2f}s, total={self.total_duration:.2f}s, "
            f"steps={self._steps}, decode={self._decode_time:.3f}s, text={self._text!r})"
        )
