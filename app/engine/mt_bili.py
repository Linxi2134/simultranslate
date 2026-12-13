"""B站 Index-Translate 在线翻译引擎（可选，需联网）。

背景
----
B站 Index LLM 团队 2026-09 开源的 Index-Translate 系列（Apache-2.0），
2B/9B 文本模型对中文、字幕口语、社区表达的翻译质量明显好于 NLLB-600M。
官方提供免费 OpenAI 兼容接口，本模块只依赖标准库 urllib，无需额外依赖。

取舍
----
- **不是离线引擎**：文本会发送到 ``index-translate.bilibili.com``。默认不启用，
  用户在“翻译引擎”里显式选择“在线：B站 Index-Translate”才使用。
- 单句实测约 0.35~0.5s（2B，含网络），适合句末精修与屏幕翻译；断网/超时由
  :class:`~app.engine.mt_hybrid.HybridTranslator` 自动回退本地 NLLB。
- 模型标识可用环境变量 ``SIMULTRANS_BILI_MODEL`` 覆盖（如 Index-Translate-9B）。

接口::

    tr = BiliTranslator()
    tr.translate("Welcome to the show.", "en", "zh")
    tr.translate_many(["你好", "谢谢"], "zh", "en")
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from app.engine.lang import detect_lang_ext, display_name_en, normalize

log = logging.getLogger(__name__)

__all__ = ["BiliTranslator", "DEFAULT_URL", "DEFAULT_MODEL"]

DEFAULT_URL = "https://index-translate.bilibili.com/v1/chat/completions"
DEFAULT_MODEL = "Index-Translate-2B"

_SYSTEM_PROMPT = (
    "You are a professional subtitle translator. Translate faithfully and naturally, "
    "keep names and numbers, and output only the translation without any notes or quotes."
)

_MAX_CACHE = 256


class BiliTranslator:
    """Index-Translate OpenAI 兼容接口的轻量封装（线程安全、带缓存）。"""

    def __init__(
        self,
        model: str = "",
        url: str = "",
        timeout: float = 20.0,
        max_workers: int = 3,
    ) -> None:
        self.model = model or os.environ.get("SIMULTRANS_BILI_MODEL") or DEFAULT_MODEL
        self.url = url or os.environ.get("SIMULTRANS_BILI_URL") or DEFAULT_URL
        self.timeout = max(3.0, float(timeout))
        self.max_workers = max(1, int(max_workers))
        self._cache: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._lock = threading.Lock()
        self._stats = {"calls": 0, "failures": 0, "cache_hits": 0}
        self.last_error = ""
        self._consecutive_failures = 0
        self._fail_until = 0.0  # 连续失败后的冷却截止时间（monotonic）

    # ------------------------------------------------------------------ 状态
    @property
    def models_present(self) -> bool:
        """在线引擎不依赖本地模型文件。"""
        return True

    @property
    def is_ready(self) -> bool:
        return True  # 无本地加载步骤

    @property
    def stats(self) -> dict[str, int]:
        with self._lock:
            return dict(self._stats)

    def load(self) -> None:
        """占位：在线引擎无需加载；保留接口与本地引擎一致。"""

    def warmup(self) -> None:
        """不做网络预热，避免启动时阻塞或产生无谓请求。"""

    def close(self) -> None:
        with self._lock:
            self._cache.clear()

    # ------------------------------------------------------------------ 翻译
    def translate(self, text: str, src_lang: str, tgt_lang: str) -> str:
        """翻译单条；失败时抛 ``RuntimeError``（批量接口则用空串占位）。"""
        out = self.translate_many([text], src_lang, tgt_lang)[0]
        if not out and (text or "").strip():
            raise RuntimeError(self.last_error or "在线翻译返回空内容")
        return out

    def translate_many(self, texts: list[str], src_lang: str, tgt_lang: str) -> list[str]:
        """批量翻译，返回与输入等长的列表。

        单条请求失败不抛异常：该条返回 ``""``，原因记在 ``last_error``，已完成的
        结果照常保留，由调用方（如 :class:`~app.engine.mt_hybrid.HybridTranslator`）
        只对空结果做本地回退。
        """
        if isinstance(texts, str):
            texts = [texts]
        texts = list(texts or [])
        if not texts:
            return []
        tgt = normalize(tgt_lang)
        src_req = normalize(src_lang)
        results = [""] * len(texts)
        jobs: list[tuple[int, str, str]] = []
        for i, raw in enumerate(texts):
            text = (raw or "").strip()
            if not text:
                continue
            src = detect_lang_ext(text) if src_req == "auto" else src_req
            if src == tgt:
                results[i] = text
                continue
            cached = self._cache_get((text, src, tgt))
            if cached is not None:
                results[i] = cached
                continue
            jobs.append((i, text, src))
        if not jobs:
            return results

        errors: list[str] = []
        if len(jobs) == 1:
            i, text, src = jobs[0]
            out, err = self._try_request(text, src, tgt)
            results[i] = out
            if err:
                errors.append(err)
            self._cache_put((text, src, tgt), out)
        else:
            # 屏幕翻译一次多行：并发请求，保持输入顺序
            workers = min(self.max_workers, len(jobs))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="bili-mt") as pool:
                futures = [pool.submit(self._try_request, text, src, tgt) for _, text, src in jobs]
                for (i, text, src), fut in zip(jobs, futures):
                    out, err = fut.result()
                    results[i] = out
                    if err:
                        errors.append(err)
                    self._cache_put((text, src, tgt), out)
        if errors:
            # 并发请求里成功的条目会清空 last_error，这里按输入顺序补回失败原因
            with self._lock:
                self.last_error = errors[-1]
        return results

    # ------------------------------------------------------------------ 内部
    def _try_request(self, text: str, src: str, tgt: str) -> tuple[str, str]:
        """请求单条，返回 ``(译文, 失败原因)``；失败不抛异常，用空串占位。"""
        try:
            return self._request(text, src, tgt), ""
        except Exception as exc:  # noqa: BLE001 - 单条失败不拖累整批，由调用方回退
            return "", str(exc)

    def _request(self, text: str, src: str, tgt: str) -> str:
        now = time.monotonic()
        if now < self._fail_until:
            raise RuntimeError("在线翻译暂时不可用（冷却中），本轮使用本地引擎")
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"Translate the following {display_name_en(src) or src} text into "
                        f"{display_name_en(tgt) or tgt}:\n\n{text}"
                    ),
                },
            ],
            "temperature": 0.2,
            "max_tokens": 4096,
            "stream": False,
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_exc: Exception | None = None
        for attempt in range(2):
            req = urllib.request.Request(
                self.url,
                data=data,
                headers={
                    "Content-Type": "application/json; charset=utf-8",
                    "Accept": "application/json",
                    "User-Agent": "SimulTranslate/1.2 (+https://github.com/Linxi2134/simultranslate)",
                },
                method="POST",
            )
            try:
                with self._lock:
                    self._stats["calls"] += 1
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    body = resp.read().decode("utf-8", errors="replace")
                content = self._parse(body)
                if not content:
                    raise RuntimeError("在线翻译返回空内容")
                self.last_error = ""
                self._consecutive_failures = 0
                self._fail_until = 0.0
                return content
            except Exception as exc:  # noqa: BLE001 - 统一重试/上报
                last_exc = exc
                with self._lock:
                    self._stats["failures"] += 1
                if attempt == 0:
                    time.sleep(0.35)
                    continue
        self.last_error = str(last_exc)
        self._consecutive_failures += 1
        if self._consecutive_failures >= 2:
            # 断网/服务不可用时不要每句都等超时：冷却 20s 直接走本地回退
            self._fail_until = time.monotonic() + 20.0
        raise RuntimeError(f"Index-Translate 请求失败：{last_exc}") from last_exc

    @staticmethod
    def _parse(body: str) -> str:
        data = json.loads(body)
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"在线翻译响应异常：{body[:200]}")
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):  # 少数兼容实现返回分段
            content = "".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in content
            )
        text = str(content or "").strip()
        # 去掉模型偶尔加的前后缀
        for prefix in ("译文：", "译文:", "翻译：", "翻译:", "Translation:", "translation:"):
            if text.startswith(prefix):
                text = text[len(prefix) :].strip()
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'“”":
            # 只有整段被同一种引号包住才去掉；内部还含这个引号（如 '"Hello" world "'）时原样保留
            if text[0] not in text[1:-1]:
                text = text[1:-1].strip()
        return text

    def _cache_get(self, key: tuple[str, str, str]) -> str | None:
        with self._lock:
            value = self._cache.get(key)
            if value is not None:
                self._cache.move_to_end(key)
                self._stats["cache_hits"] += 1
            return value

    def _cache_put(self, key: tuple[str, str, str], value: str) -> None:
        if not value:
            return
        with self._lock:
            self._cache[key] = value
            self._cache.move_to_end(key)
            while len(self._cache) > _MAX_CACHE:
                self._cache.popitem(last=False)

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
