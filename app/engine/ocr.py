"""OCR 引擎：RapidOCR（PP-OCRv4 mobile，det + rec，离线 onnx）封装。

坐标约定
--------
输入是 **RGB** ``np.uint8`` 数组 ``(h, w, 3)``，与 :func:`app.engine.screen.grab` 的输出一致；
输出 :class:`app.models.OcrLine` 的 ``box`` 是相对该图的像素矩形 ``(x1, y1, x2, y2)``。
RapidOCR 内部按 BGR 处理（onnx 模型是 BGR 训练的），所以这里显式把 RGB → BGR 再喂进去；
ndarray 传入时 RapidOCR 不会做通道转换（见 rapidocr_onnxruntime/utils/load_image.py）。

性能要点（实测：1920x1080 / 6C12T CPU，800x200 深色底中英混排）
--------------------------------------------------------------
* RapidOCR 默认 ``Det.limit_type="min"``、``limit_side_len=736``：对 800x200 这种宽条会把
  短边放大 3.7 倍（→ 2944x736），单次约 **1.0s**，且对 12px 字没有精度收益。
* 本模块改用 ``limit_type="max"`` + ``limit_side_len=1280``：不对小图做上采样，只对超大图
  降采样，同样样例下约 **0.15~0.25s**，12~16px 小字识别结果一致（见 tests/test_ocr.py）。
* ``use_cls=False``（不做 180° 方向分类）：屏幕文本基本都是水平的，省 ~30%~50% 时间。

线程安全：RapidOCR 实例内部会改写 ``postprocess_op`` 参数，不是线程安全的；
:class:`OcrEngine` 用一把锁串行化 ``recognize``，可被多个线程共享（截图线程 + UI 线程）。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import numpy as np

from app.models import OcrLine

__all__ = ["OcrEngine", "merge_boxes_into_lines", "installed_windows_ocr_langs"]


# --------------------------------------------------------------------------------------
# 文本拼接规则：中文不加空格，英文单词之间加空格
# --------------------------------------------------------------------------------------
def _is_ascii_word(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "%$#@&+=-")


def _needs_space(left: str, right: str) -> bool:
    """判断两段 OCR 文本拼接时是否需要空格。

    只有两侧都是 ASCII 词字符时才补空格（``Screen`` + ``Translation`` → ``Screen Translation``）；
    任一侧是中文/全角标点就不加（中文不加空格）。
    """
    if not left or not right:
        return False
    if left[-1].isspace() or right[0].isspace():
        return False
    return _is_ascii_word(left[-1]) and _is_ascii_word(right[0])


def _join_texts(parts: list[str]) -> str:
    out = ""
    for part in parts:
        if not part:
            continue
        if not out:
            out = part
        elif _needs_space(out, part):
            out = out.rstrip() + " " + part.lstrip()
        else:
            out = out + part
    return out.strip()


# --------------------------------------------------------------------------------------
# 行聚类
# --------------------------------------------------------------------------------------
@dataclass
class _Entry:
    text: str
    box: tuple[int, int, int, int]
    score: float

    @property
    def x1(self) -> int:
        return self.box[0]

    @property
    def y1(self) -> int:
        return self.box[1]

    @property
    def y2(self) -> int:
        return self.box[3]

    @property
    def height(self) -> int:
        return max(1, self.box[3] - self.box[1])


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    iw = min(ax2, bx2) - max(ax1, bx1)
    ih = min(ay2, by2) - max(ay1, by1)
    if iw <= 0 or ih <= 0:
        return 0.0
    inter = iw * ih
    area_a = max(0, ax2 - ax1) * max(0, ay2 - ay1)
    area_b = max(0, bx2 - bx1) * max(0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _v_overlap_ratio(a1: int, a2: int, b1: int, b2: int) -> float:
    """竖直方向重叠比例，分母取两者中较矮的高度。"""
    overlap = min(a2, b2) - max(a1, b1)
    if overlap <= 0:
        return 0.0
    span = max(1, min(a2 - a1, b2 - b1))
    return overlap / span


def merge_boxes_into_lines(
    entries: list[_Entry],
    y_overlap: float = 0.5,
) -> list[OcrLine]:
    """把同一视觉行的 box 合并成:class:`OcrLine`（y 重叠 > y_overlap 视为同一行）。

    - 行内按 x 排序后拼接文本（中文不加空格）
    - 行的 box 取并集，score 取行内最大值
    - 结果按行从上到下排序
    """
    if not entries:
        return []

    # 按 y 从上到下扫描，逐行聚成"行组"。行组的竖直参照取该组首个 box，避免长行越并越宽后
    # 把相邻两行链式并成一行。
    rows: list[dict] = []
    for e in sorted(entries, key=lambda it: (it.y1, it.x1)):
        for row in rows:
            if _v_overlap_ratio(row["ref_y1"], row["ref_y2"], e.y1, e.y2) > y_overlap:
                row["items"].append(e)
                break
        else:
            rows.append({"ref_y1": e.y1, "ref_y2": e.y2, "items": [e]})

    lines: list[OcrLine] = []
    for row in rows:
        items: list[_Entry] = sorted(row["items"], key=lambda it: it.x1)
        text = _join_texts([it.text for it in items])
        if not text:
            continue
        x1 = min(it.box[0] for it in items)
        y1 = min(it.box[1] for it in items)
        x2 = max(it.box[2] for it in items)
        y2 = max(it.box[3] for it in items)
        lines.append(
            OcrLine(text=text, box=(x1, y1, x2, y2), score=max(it.score for it in items))
        )

    lines.sort(key=lambda ln: (ln.box[1], ln.box[0]))
    return lines


# --------------------------------------------------------------------------------------
# 引擎
# --------------------------------------------------------------------------------------
# --------------------------------------------------------------------------------------
# Windows 自带 OCR（可选）：默认英文/拉丁文本保留空格，约 30~80ms；也可指定已安装语言
# --------------------------------------------------------------------------------------
_WIN_LOCK = threading.Lock()
_WIN_STATE = {"checked": False, "lang": None, "error": ""}
#: 已安装 Windows OCR 语言列表的缓存；None 表示尚未探测
_WIN_LANGS_CACHE: list[str] | None = None
_WIN_LANGS_LOCK = threading.Lock()
#: 关闭 Windows OCR 路径的语言偏好（不区分大小写）
_WIN_OFF_VALUES = ("off", "none", "rapid", "rapidocr")


def installed_windows_ocr_langs(refresh: bool = False) -> list[str]:
    """本机已安装的 Windows OCR 语言标签；没有 winrt / 非 Windows / 调用失败返回 ``[]``。

    结果去重（大小写不敏感，保留系统给出的写法），en-US 优先，其余按标签排序；
    列表经模块级缓存，``refresh=True`` 强制重新探测。
    """
    global _WIN_LANGS_CACHE
    if not refresh and _WIN_LANGS_CACHE is not None:
        return list(_WIN_LANGS_CACHE)
    with _WIN_LANGS_LOCK:
        if not refresh and _WIN_LANGS_CACHE is not None:
            return list(_WIN_LANGS_CACHE)
        tags: list[str] = []
        try:
            from winrt.windows.media.ocr import OcrEngine as WinOcr

            seen: set[str] = set()
            for item in WinOcr.available_recognizer_languages:
                tag = str(getattr(item, "language_tag", "") or "").strip()
                if not tag or tag.lower() in seen:
                    continue
                seen.add(tag.lower())
                tags.append(tag)
            tags.sort(key=lambda t: (0 if t.lower() == "en-us" else 1, t.lower(), t))
        except Exception:  # noqa: BLE001 - 没有 Windows OCR 时安静返回空列表
            tags = []
        _WIN_LANGS_CACHE = tags
        return list(tags)


def _normalize_windows_lang(value: str | None) -> str:
    """规范化 OCR 语言偏好：None / 空白 → ``auto``，其余去首尾空白。"""
    return (str(value) if value is not None else "").strip() or "auto"


def _pick_auto_windows_lang(langs: list[str]) -> str | None:
    """auto 选择规则：en-US → en-GB → 第一个 en* 标签；都没有英文引擎返回 None。"""
    for cand in ("en-US", "en-GB"):
        if cand in langs:
            return cand
    for tag in langs:
        if str(tag).lower().startswith("en"):
            return str(tag)
    return None


def _auto_windows_lang() -> str | None:
    """auto 偏好的 Windows OCR 语言；沿用 ``_WIN_STATE`` 缓存（测试可重置/替换该字典）。"""
    if _WIN_STATE["checked"]:
        return _WIN_STATE["lang"]
    with _WIN_LOCK:
        if _WIN_STATE["checked"]:
            return _WIN_STATE["lang"]
        _WIN_STATE["checked"] = True
        try:
            _WIN_STATE["lang"] = _pick_auto_windows_lang(installed_windows_ocr_langs())
            _WIN_STATE["error"] = ""
        except Exception as exc:  # noqa: BLE001 - 没有 Windows OCR 时安静回退
            _WIN_STATE["error"] = str(exc)
            _WIN_STATE["lang"] = None
        return _WIN_STATE["lang"]


def _resolve_windows_lang(preferred: str = "auto") -> str | None:
    """把语言偏好解析为实际使用的 Windows OCR 标签；None 表示不用 Windows OCR。

    - ``off`` / ``none`` / ``rapid`` / ``rapidocr``（不区分大小写）→ None（只用 RapidOCR）
    - ``auto`` → en-US / en-GB / 第一个 en* 标签
    - 其它标签 → 已安装则使用（大小写不敏感，返回系统标签写法）；未安装回退 auto 逻辑
    """
    pref = _normalize_windows_lang(preferred)
    low = pref.lower()
    if low in _WIN_OFF_VALUES:
        return None
    if low != "auto":
        for tag in installed_windows_ocr_langs():
            if str(tag).lower() == low:
                return str(tag)
    return _auto_windows_lang()


def _windows_ocr_lang(preferred: str = "auto") -> str | None:
    """Windows OCR 语言解析；无参数调用保持旧的 auto 行为。

    auto 结果沿用 ``_WIN_STATE`` 缓存；显式标签每次从已缓存的已安装列表里查（开销可忽略），
    因此安装列表变化（或测试 monkeypatch）后立即生效，不会读到旧的解析结果。
    """
    pref = _normalize_windows_lang(preferred)
    low = pref.lower()
    if low in _WIN_OFF_VALUES:
        return None
    if low == "auto":
        return _auto_windows_lang()
    return _resolve_windows_lang(pref)


def _reset_windows_lang_cache() -> None:
    """清空 Windows OCR 语言探测缓存（测试用；语言列表刷新后也可调用）。"""
    global _WIN_LANGS_CACHE
    with _WIN_LANGS_LOCK:
        _WIN_LANGS_CACHE = None
    with _WIN_LOCK:
        _WIN_STATE.update({"checked": False, "lang": None, "error": ""})


def _windows_any_text(lang: str | None) -> bool:
    """已解析语言为非英文时，Windows OCR 对任意文本生效（用户明确选了该语言）。

    auto 只会解析出 en* 标签，因此这里为 True 一定来自用户显式选择的非英文语言。
    """
    return bool(lang) and not str(lang).lower().startswith("en")


def _windows_covers_rapid(rapid_text: str, win_text: str) -> bool:
    """auto / 英文模式下是否用 Windows OCR 结果替换 RapidOCR 结果（不能漏掉太多内容）。"""
    rapid_letters = sum(1 for ch in rapid_text if ch.isalpha())
    win_letters = sum(1 for ch in win_text if ch.isalpha())
    return win_letters >= max(4, int(rapid_letters * 0.8))


def _windows_latin_lines(
    img_rgb: np.ndarray, lang: str | None = None
) -> list[OcrLine] | None:
    """用 Windows OCR 识别文本；``lang`` 为语言标签（缺省按 auto 选择）；不可用时返回 None。"""
    tag = _normalize_windows_lang(lang)
    if tag.lower() in _WIN_OFF_VALUES:
        return None
    if tag.lower() == "auto":
        tag = _windows_ocr_lang("auto") or ""
    if not tag:
        return None
    try:
        import winocr
        from PIL import Image

        with _WIN_LOCK:
            res = winocr.recognize_pil_sync(Image.fromarray(img_rgb), tag)
    except Exception:  # noqa: BLE001
        return None
    lines: list[OcrLine] = []
    for ln in (res or {}).get("lines") or []:
        text = str(ln.get("text") or "").strip()
        if not text:
            continue
        boxes = []
        for wd in ln.get("words") or []:
            r = wd.get("bounding_rect") or {}
            if not r:
                continue
            x, y = float(r.get("x", 0)), float(r.get("y", 0))
            w, h = float(r.get("width", 0)), float(r.get("height", 0))
            boxes.append((x, y, x + w, y + h))
        if not boxes:
            r = ln.get("bounding_rect") or {}
            if not r:
                continue
            x, y = float(r.get("x", 0)), float(r.get("y", 0))
            w, h = float(r.get("width", 0)), float(r.get("height", 0))
            boxes.append((x, y, x + w, y + h))
        x1 = min(b[0] for b in boxes)
        y1 = min(b[1] for b in boxes)
        x2 = max(b[2] for b in boxes)
        y2 = max(b[3] for b in boxes)
        lines.append(
            OcrLine(text=text, box=(int(x1), int(y1), int(x2), int(y2)), score=1.0)
        )
    lines.sort(key=lambda ln: (ln.box[1], ln.box[0]))
    return lines or None


class OcrEngine:
    """RapidOCR 封装：``recognize(img_rgb) -> list[OcrLine]``。

    首次调用才加载 onnx 模型（约 0.25s），之后复用；可用 :meth:`warmup` 提前加载。
    参数
    ----
    min_score : float
        识别置信度阈值，低于该值的 box 丢弃（同时下发给 RapidOCR 内部过滤）。
    det_limit_side_len : int
        Det 模型输入的 **最长边** 上限；超过则等比缩小。默认 1280：
        ≤1280 的区域（绝大多数框选区域）原样送入，速度最快且小字不丢。
    det_limit_type : str
        ``"max"``（默认，只缩小不放大）或 ``"min"``（RapidOCR 原始行为，会把短边放大到
        limit_side_len，慢 3~5 倍）。
    num_threads : int | None
        传给 onnxruntime 的 intra/inter 线程数；None 表示交给库默认（用满物理核）。
    max_upscale : float
        对超小区域（最长边 < 640）的可选上采样倍数，默认 1.0 关闭（不额外增加延迟）。
    windows_latin : bool
        是否允许 Windows 自带 OCR 参与（False 时完全不用，始终 RapidOCR）。
    windows_lang : str
        Windows OCR 语言偏好：``"auto"``（默认，英文/拉丁文本优先用 en-US/en-GB）；
        ``"off"`` / ``"none"`` / ``"rapid"`` / ``"rapidocr"`` 只用 RapidOCR；
        其它为 BCP-47 标签（如 ``"ja-JP"``、``"ko-KR"``、``"zh-Hans"``），已安装时
        允许对任意文本走 Windows OCR，未安装回退 ``auto``。
    """

    def __init__(
        self,
        min_score: float = 0.5,
        *,
        det_limit_side_len: int = 1280,
        det_limit_type: str = "max",
        num_threads: int | None = None,
        use_cls: bool = False,
        max_upscale: float = 1.0,
        upscale_below: int = 640,
        merge_y_overlap: float = 0.5,
        word_spacing: bool = False,
        windows_latin: bool = True,
        windows_lang: str = "auto",
        use_gpu: bool = True,
    ) -> None:
        self.min_score = float(min_score)
        self.det_limit_side_len = int(det_limit_side_len)
        self.det_limit_type = str(det_limit_type)
        self.num_threads = num_threads
        self.use_cls = bool(use_cls)
        self.max_upscale = float(max_upscale)
        self.upscale_below = int(upscale_below)
        self.merge_y_overlap = float(merge_y_overlap)
        # Windows 自带 OCR（en-US）保留英文空格且只要 ~30ms；纯拉丁文本优先用它，
        # 中文/混排仍用 RapidOCR（Windows zh-Hans 引擎会把汉字拆碎）。
        self.windows_latin = bool(windows_latin)
        self.windows_lang = _normalize_windows_lang(windows_lang)
        self.use_gpu = bool(use_gpu)
        self._prefer_windows = False
        self.last_backend = "rapidocr"
        # 经验：rapidocr_onnxruntime 1.4.4 的 return_word_box 在宽行/混排时会把
        # 行尾字符截掉（"...latenc"），因此默认关闭；仅作实验开关保留。
        self.word_spacing = bool(word_spacing)

        self._ocr = None
        self._lock = threading.RLock()
        self.last_elapse: list[float] = []
        self.last_ms: float = 0.0

    # -- 生命周期 ----------------------------------------------------------------
    @property
    def is_ready(self) -> bool:
        return self._ocr is not None

    def _ensure(self):
        if self._ocr is not None:
            return self._ocr
        with self._lock:
            if self._ocr is not None:
                return self._ocr
            from rapidocr_onnxruntime import RapidOCR  # 延迟导入：≈250ms

            kwargs: dict = {"text_score": self.min_score}
            if self.num_threads:
                kwargs["intra_op_num_threads"] = int(self.num_threads)
                kwargs["inter_op_num_threads"] = 1
            if self.det_limit_side_len:
                kwargs["det_limit_side_len"] = self.det_limit_side_len
            if self.det_limit_type:
                kwargs["det_limit_type"] = self.det_limit_type
            gpu_kwargs: dict = {}
            if self.use_gpu:
                try:
                    from app.engine import gpu

                    if gpu.dml_enabled():
                        gpu_kwargs = {"det_use_dml": True, "rec_use_dml": True}
                except Exception:  # noqa: BLE001
                    gpu_kwargs = {}
            if gpu_kwargs:
                try:
                    self._ocr = RapidOCR(**kwargs, **gpu_kwargs)
                    self._gpu_ocr = True
                    self.last_backend = "rapidocr+dml"
                    return self._ocr
                except Exception as exc:  # noqa: BLE001 - DML 不可用时回退 CPU
                    print(f"[OCR] DirectML 初始化失败，回退 CPU：{exc}")
            self._ocr = RapidOCR(**kwargs)
            self._gpu_ocr = False
            return self._ocr

    def warmup(self) -> None:
        """加载模型并跑一次空转，避免首次真实截图时多付 200~400ms。"""
        img = np.full((64, 256, 3), 255, dtype=np.uint8)
        img[24:40, 16:240] = 0
        try:
            self.recognize(img)
        except Exception:
            # warmup 失败不应阻断启动，真正的错误留给第一次 recognize
            pass

    def close(self) -> None:
        with self._lock:
            self._ocr = None

    # -- 识别 --------------------------------------------------------------------
    def recognize(self, img_rgb: np.ndarray) -> list[OcrLine]:
        """识别整张图，返回按行从上到下的 OcrLine 列表。"""
        arr, scale = self._prepare(img_rgb)
        h, w = arr.shape[:2]
        if h < 4 or w < 4:
            self.last_elapse, self.last_ms = [], 0.0
            return []

        bgr = np.ascontiguousarray(arr[:, :, ::-1])  # RGB → BGR

        # Windows OCR 语言：windows_latin=False 或 windows_lang=off 时完全不启用；
        # auto / en* 仍只对拉丁文本启用；明确选择已安装的非英文标签时对任意文本优先走
        # Windows OCR（用户主动选择，识别不到文本再退回 RapidOCR）。
        win_lang = _windows_ocr_lang(self.windows_lang) if self.windows_latin else None
        win_any_text = _windows_any_text(win_lang)

        win_lines = None
        tried_win = False
        if win_any_text:
            tried_win = True
            win_lines = _windows_latin_lines(img_rgb, win_lang)
            if win_lines:
                self.last_backend = "windows"
                self.last_ms = 0.0
                return win_lines

        # 上一帧是纯英文（Windows OCR）：直接走 Windows OCR，省掉 RapidOCR 的 ~50ms
        if self.windows_latin and self._prefer_windows and win_lang and not win_any_text:
            tried_win = True
            win_lines = _windows_latin_lines(img_rgb, win_lang)
            if win_lines:
                win_text = "".join(l.text for l in win_lines)
                if not any("\u3400" <= ch <= "\u9fff" for ch in win_text) and sum(
                    1 for ch in win_text if ch.isalpha()
                ) >= 4:
                    self.last_backend = "windows"
                    self.last_ms = 0.0
                    return win_lines
            self._prefer_windows = False

        t0 = time.perf_counter()
        with self._lock:
            engine = self._ensure()
            result, elapse = engine(
                bgr,
                use_det=True,
                use_cls=self.use_cls,
                use_rec=True,
                return_word_box=self.word_spacing,
            )
        self.last_ms = (time.perf_counter() - t0) * 1000.0
        self.last_elapse = list(elapse or [])

        entries = self._to_entries(result, w, h, scale)
        rapid_lines = merge_boxes_into_lines(entries, self.merge_y_overlap)
        self.last_backend = "rapidocr+dml" if getattr(self, "_gpu_ocr", False) else "rapidocr"

        rapid_text = "".join(l.text for l in rapid_lines)
        rapid_cjk = sum(1 for ch in rapid_text if "\u3400" <= ch <= "\u9fff")
        if self.windows_latin and win_lang and not win_any_text and rapid_cjk == 0:
            if win_lines is None and not tried_win:
                win_lines = _windows_latin_lines(img_rgb, win_lang)
            if win_lines:
                win_text = "".join(l.text for l in win_lines)
                # 只有「RapidOCR 没识别出中文」且「Windows OCR 没漏内容」时才替换
                if _windows_covers_rapid(rapid_text, win_text):
                    self.last_backend = "windows"
                    self._prefer_windows = True
                    return win_lines
        self._prefer_windows = False
        return rapid_lines

    # -- 内部工具 ----------------------------------------------------------------
    def _prepare(self, img_rgb: np.ndarray) -> tuple[np.ndarray, float]:
        if not isinstance(img_rgb, np.ndarray):
            raise TypeError(f"img 必须是 np.ndarray，收到 {type(img_rgb)!r}")
        arr = img_rgb
        if arr.ndim == 2:
            arr = np.stack([arr] * 3, axis=-1)
        elif arr.ndim == 3 and arr.shape[2] == 4:
            arr = arr[:, :, :3]
        elif arr.ndim != 3 or arr.shape[2] != 3:
            raise ValueError(f"不支持的图像形状: {arr.shape}")
        if arr.dtype != np.uint8:
            arr = np.clip(arr, 0, 255).astype(np.uint8)

        scale = 1.0
        if self.max_upscale > 1.0:
            h, w = arr.shape[:2]
            longest = max(h, w)
            if longest < self.upscale_below:
                scale = min(self.max_upscale, self.upscale_below / max(1, longest))
                if scale > 1.01:
                    import cv2

                    arr = cv2.resize(
                        arr,
                        None,
                        fx=scale,
                        fy=scale,
                        interpolation=cv2.INTER_CUBIC,
                    )
                else:
                    scale = 1.0
        return arr, scale

    def _to_entries(
        self, result, width: int, height: int, scale: float
    ) -> list[_Entry]:
        if not result:
            return []
        entries: list[_Entry] = []
        for item in result:
            try:
                box, text, score = item[0], item[1], item[2]
            except (TypeError, IndexError):
                continue
            # return_word_box=True 时 item = [box, text, score, word_boxes, word_texts, word_scores]
            if len(item) >= 5 and isinstance(item[4], (list, tuple)) and item[4]:
                joined = "".join(str(w) for w in item[4])
                if joined.strip():
                    text = joined
            if not text or not str(text).strip():
                continue
            try:
                score = float(score)
            except (TypeError, ValueError):
                score = 1.0
            if score < self.min_score:
                continue
            rect = _box_to_rect(box, width, height, scale)
            if rect is None:
                continue
            entries.append(_Entry(str(text).strip(), rect, score))

        # 同一处文字被重复检测（IoU 很高）时只留置信度高的一条
        if len(entries) > 1:
            entries.sort(key=lambda e: e.score, reverse=True)
            kept: list[_Entry] = []
            for e in entries:
                if any(_iou(e.box, k.box) >= 0.75 for k in kept):
                    continue
                kept.append(e)
            entries = kept
        return entries


def _box_to_rect(
    box, width: int, height: int, scale: float = 1.0
) -> tuple[int, int, int, int] | None:
    """4 点多边形 → 外接矩形（已除以预处理倍数并裁剪到图像范围）。"""
    try:
        pts = np.asarray(box, dtype=np.float32).reshape(-1, 2)
    except Exception:
        return None
    if pts.shape[0] < 2:
        return None
    xs = pts[:, 0] / scale
    ys = pts[:, 1] / scale
    x1 = int(round(float(xs.min())))
    y1 = int(round(float(ys.min())))
    x2 = int(round(float(xs.max())))
    y2 = int(round(float(ys.max())))
    x1 = max(0, min(x1, width - 1))
    y1 = max(0, min(y1, height - 1))
    x2 = max(x1 + 1, min(x2, width))
    y2 = max(y1 + 1, min(y2, height))
    if x2 - x1 < 2 or y2 - y1 < 2:
        return None
    return (x1, y1, x2, y2)
