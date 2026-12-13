"""B站 Index-Echo 语音翻译客户端：S2TT（语音→字幕）与 S2ST（语音→语音）。

公开接口（https://index-translate.bilibili.com）是**异步任务**：

1. ``POST /api/echo/s2tt`` 或 ``/api/echo/s2st``，multipart 上传 ``file`` +
   ``model`` + ``target_lang``（可选 ``source_lang``），返回 ``{"job_id": ...}``。
2. ``GET /api/echo/result?job_id=...`` 轮询，状态 ``working``/``done``。
   - S2TT 的 ``echo.text`` 是译文、``echo.zh`` 是原文转写、``echo.segs`` 带时间戳。
   - S2ST 的 ``echo.audio_b64`` 是目标语 WAV（base64），``echo.sr`` 是采样率。

在线服务不可用时由 LivePipeline 回退本地 NLLB / 本地 TTS。
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger(__name__)

__all__ = [
    "EchoClient",
    "EchoDubResult",
    "EchoError",
    "EchoPlayer",
    "EchoTextResult",
    "audio_to_wav",
    "decode_wav",
]

DEFAULT_BASE = os.environ.get("SIMULTRANS_ECHO_API", "https://index-translate.bilibili.com")
USER_AGENT = "SimulTranslate/1.4 (+https://github.com/Linxi2134/simultranslate)"

S2TT_MODELS = {"2b": "Index-Echo-S2TT-2B", "9b": "Index-Echo-S2TT-9B"}
S2ST_MODELS = {"2b": "Index-Echo-S2ST-2B", "9b": "Index-Echo-S2ST-9B"}
S2TT_TARGETS = {"en", "zh", "ja", "es", "ko", "ar", "pt"}
S2ST_TARGETS = {"en", "zh", "ja", "es", "ko"}

_READ_BLOCK = 256 * 1024


def _norm(text: str) -> str:
    """去掉空白/标点后比较，识别“只转写未翻译”的返回。"""
    return "".join(ch for ch in text.lower() if ch.isalnum())


def _looks_translated(text: str, target: str) -> bool:
    """粗判译文是否真的变成目标语言（防止接口原样返回转写）。

    比例只在字母之间算（标点、数字不计），且 1 个目标文字就算通过，
    否则 "好。"、"3月"、"OK" 这类短译文会被误判为未翻译。
    """
    if not text:
        return False
    n = max(1, sum(1 for ch in text if ch.isalpha()))
    if target in ("zh", "ja"):
        cjk = sum(1 for ch in text if "\u3400" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff")
        return cjk >= max(1, int(n * 0.1))
    if target == "ko":
        return sum(1 for ch in text if "\uac00" <= ch <= "\ud7af") >= max(1, int(n * 0.1))
    if target == "ar":
        return sum(1 for ch in text if "\u0600" <= ch <= "\u06ff") >= max(1, int(n * 0.1))
    latin = sum(1 for ch in text if "a" <= ch.lower() <= "z")
    return latin >= max(1, int(n * 0.2))


class EchoError(RuntimeError):
    pass


@dataclass
class EchoTextResult:
    text: str
    src_text: str = ""
    segments: list[dict] = field(default_factory=list)
    duration: float = 0.0
    model: str = ""


@dataclass
class EchoDubResult:
    wav_bytes: bytes
    sample_rate: int = 24000
    text: str = ""
    src_text: str = ""
    duration: float = 0.0
    model: str = ""


def audio_to_wav(samples: np.ndarray, sample_rate: int = 16000) -> bytes:
    """float32/int16 单声道 -> 16bit PCM WAV 字节。"""
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    arr = np.clip(arr, -1.0, 1.0)
    pcm = (arr * 32767.0).astype(np.int16).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(pcm)
    return buf.getvalue()


def decode_wav(data: bytes) -> tuple[np.ndarray, int]:
    """WAV 字节 -> (float32 单声道, 采样率)。

    优先用 soundfile（24/32bit PCM、浮点 WAV 都能读）；导入不了时退回标准库
    ``wave``（只支持 8/16bit PCM）。
    """
    try:
        import soundfile as sf
    except Exception:  # noqa: BLE001 - 没装 soundfile / 缺原生库时走 wave
        sf = None
    if sf is not None:
        arr, sr = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)
        return arr.mean(axis=1), int(sr)
    with wave.open(io.BytesIO(data), "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        width = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    if width == 2:
        arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    elif width == 1:
        arr = (np.frombuffer(frames, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise EchoError(f"不支持的 WAV 位深：{width * 8}bit")
    if ch > 1:
        arr = arr.reshape(-1, ch).mean(axis=1)
    return arr, sr


class EchoClient:
    """Index-Echo 异步任务客户端（线程安全，无第三方依赖）。"""

    def __init__(
        self,
        base_url: str = "",
        timeout: float = 90.0,
        poll_interval: float = 0.35,
        poll_timeout: float = 60.0,
    ) -> None:
        self.base_url = (base_url or DEFAULT_BASE).rstrip("/")
        self.timeout = max(5.0, float(timeout))
        self.poll_interval = max(0.1, float(poll_interval))
        self.poll_timeout = max(5.0, float(poll_timeout))
        self.last_error = ""
        self._consecutive_failures = 0
        self._fail_until = 0.0

    # ------------------------------------------------------------------ 对外
    def translate(
        self,
        wav_bytes: bytes,
        target_lang: str,
        source_lang: str = "auto",
        model: str = "2b",
    ) -> EchoTextResult:
        """S2TT：语音 -> 译文文本（带原文转写与时间戳）。"""
        tgt = self._check_lang(target_lang, S2TT_TARGETS, "S2TT")
        full = S2TT_MODELS.get(model.lower(), S2TT_MODELS["2b"])
        echo = self._run("s2tt", wav_bytes, full, tgt, source_lang)
        text = str(echo.get("text") or "").strip()
        src_text = str(echo.get("zh") or "").strip()
        if not text:
            raise EchoError("S2TT 返回空译文")
        # 当前公开接口对英文源→中/日/西会原样返回转写（未翻译），直接判为不支持，
        # 让上层回退本地 NLLB 精修，避免把英文原句当译文显示。
        if text and src_text and _norm(text) == _norm(src_text):
            raise EchoError("S2TT 当前方向未翻译（公开接口主要支持中文语音→英/日/西/韩）")
        if not _looks_translated(text, tgt):
            raise EchoError(f"S2TT 返回内容不是目标语言 {tgt}（该方向可能未开放）")
        return EchoTextResult(
            text=text,
            src_text=src_text,
            segments=list(echo.get("segs") or []),
            duration=float(echo.get("dur") or 0.0),
            model=str(echo.get("served_model") or full),
        )

    def dub(
        self,
        wav_bytes: bytes,
        target_lang: str,
        source_lang: str = "auto",
        model: str = "2b",
    ) -> EchoDubResult:
        """S2ST：语音 -> 目标语语音（保留说话人音色）。"""
        tgt = self._check_lang(target_lang, S2ST_TARGETS, "S2ST")
        full = S2ST_MODELS.get(model.lower(), S2ST_MODELS["2b"])
        echo = self._run("s2st", wav_bytes, full, tgt, source_lang)
        raw = str(echo.get("audio_b64") or "")
        if not raw:
            raise EchoError("S2ST 返回空音频")
        try:
            data = base64.b64decode(raw)
        except Exception as exc:  # noqa: BLE001
            raise EchoError(f"S2ST 音频解码失败：{exc}") from exc
        sr = int(echo.get("sr") or 0)
        if sr <= 0:
            try:
                _, sr = decode_wav(data)
            except Exception:  # noqa: BLE001
                sr = 24000
        return EchoDubResult(
            wav_bytes=data,
            sample_rate=sr,
            text=str(echo.get("text") or "").strip(),
            src_text=str(echo.get("zh") or "").strip(),
            duration=float(echo.get("dur") or 0.0),
            model=str(echo.get("served_model") or full),
        )

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _check_lang(code: str, supported: set[str], name: str) -> str:
        tgt = (code or "").strip().lower()
        if tgt == "auto" or not tgt:
            raise EchoError(f"{name} 必须指定目标语言")
        if tgt not in supported:
            raise EchoError(f"{name} 暂不支持 {tgt}（支持：{', '.join(sorted(supported))}）")
        return tgt

    def _run(
        self, endpoint: str, wav_bytes: bytes, model: str, target: str, source: str
    ) -> dict:
        if time.monotonic() < self._fail_until:
            raise EchoError("Echo 服务暂时不可用（冷却中），本轮使用本地回退")
        try:
            job_id = self._submit(endpoint, wav_bytes, model, target, source)
            deadline = time.monotonic() + self.poll_timeout
            while time.monotonic() < deadline:
                payload = self._get_result(job_id)
                status = str(payload.get("status") or "").lower()
                if status in ("done", "succeeded", "success"):
                    echo = payload.get("echo") or {}
                    if not isinstance(echo, dict) or not echo.get("ok", True):
                        raise EchoError(f"Echo 任务失败：{str(echo)[:200]}")
                    self._consecutive_failures = 0
                    self._fail_until = 0.0
                    return echo
                if status in ("failed", "error", "cancelled"):
                    raise EchoError(f"Echo 任务失败：{payload.get('error') or status}")
                time.sleep(self.poll_interval)
            raise EchoError("Echo 任务超时")
        except Exception as exc:
            self.last_error = str(exc)
            self._consecutive_failures += 1
            if self._consecutive_failures >= 2:
                self._fail_until = time.monotonic() + 20.0
            raise

    def _submit(
        self, endpoint: str, wav_bytes: bytes, model: str, target: str, source: str
    ) -> str:
        if not wav_bytes:
            raise EchoError("音频为空")
        boundary = "----simul" + uuid.uuid4().hex
        body = bytearray()
        fields = {
            "model": model,
            "target_lang": target,
        }
        src = (source or "").strip().lower()
        if src and src != "auto":
            fields["source_lang"] = src
        for key, value in fields.items():
            body += (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
            f"Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8")
        body += wav_bytes + b"\r\n"
        body += f"--{boundary}--\r\n".encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/echo/{endpoint}",
            data=bytes(body),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise EchoError(f"Echo 上传失败 HTTP {exc.code}：{detail}") from exc
        except Exception as exc:  # noqa: BLE001
            raise EchoError(f"Echo 上传失败：{exc}") from exc
        job_id = str(payload.get("job_id") or "")
        if not job_id or not payload.get("ok", True):
            raise EchoError(f"Echo 上传响应异常：{payload}")
        return job_id

    def _get_result(self, job_id: str) -> dict:
        req = urllib.request.Request(
            f"{self.base_url}/api/echo/result?job_id={job_id}",
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:  # noqa: BLE001
            raise EchoError(f"Echo 查询结果失败：{exc}") from exc


class EchoPlayer:
    """用 soundcard 播放 S2ST 返回的 WAV（不阻塞流水线线程）。"""

    def __init__(self) -> None:
        self._playing = False
        self._stop = threading.Event()
        self.last_error = ""

    @property
    def playing(self) -> bool:
        return self._playing

    def stop(self) -> None:
        self._stop.set()

    def play_wav(self, wav_bytes: bytes) -> bool:
        try:
            samples, sr = decode_wav(wav_bytes)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"S2ST 音频解析失败：{exc}"
            return False
        if samples.size == 0:
            return False
        try:
            import soundcard as sc

            speaker = sc.default_speaker()
            block = max(1, int(sr * 0.05))
            self._playing = True
            self._stop.clear()
            with speaker.player(samplerate=sr) as player:
                for i in range(0, samples.size, block):
                    if self._stop.is_set():
                        break
                    player.play(samples[i : i + block])
            return True
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"S2ST 播放失败：{exc}"
            return False
        finally:
            self._playing = False
