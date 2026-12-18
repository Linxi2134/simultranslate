"""共享数据类（引擎、控制器、UI 共用）。"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class OcrLine:
    text: str
    box: tuple[int, int, int, int]  # x1, y1, x2, y2（相对截图区域，物理像素）
    score: float = 1.0


@dataclass
class TranslatedLine:
    src: str
    dst: str
    box: tuple[int, int, int, int] = (0, 0, 0, 0)
    y: int = 0
    height: int = 0


@dataclass
class AudioDeviceInfo:
    id: str
    name: str
    is_loopback: bool = False
    is_default: bool = False
    channels: int = 1

    def label(self) -> str:
        tags = []
        if self.is_default:
            tags.append("默认")
        if self.is_loopback:
            tags.append("系统声音")
        else:
            tags.append("麦克风")
        return f"{self.name} [{'/'.join(tags)}]"


@dataclass
class ScreenRegion:
    """屏幕区域，坐标为物理像素（mss 直接使用）。"""

    left: int
    top: int
    width: int
    height: int
    dpr: float = 1.0
    screen_name: str = ""

    def logical_rect(self) -> tuple[float, float, float, float]:
        """Qt 逻辑坐标 (x, y, w, h)。"""
        d = self.dpr or 1.0
        return (self.left / d, self.top / d, self.width / d, self.height / d)

    def as_tuple(self) -> tuple[int, int, int, int]:
        return (self.left, self.top, self.width, self.height)

    def to_dict(self) -> dict:
        return {
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
            "dpr": self.dpr,
            "screen_name": self.screen_name,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ScreenRegion":
        return cls(
            int(d.get("left", 0)),
            int(d.get("top", 0)),
            int(d.get("width", 0)),
            int(d.get("height", 0)),
            float(d.get("dpr", 1.0) or 1.0),
            str(d.get("screen_name", "")),
        )

    @property
    def is_valid(self) -> bool:
        return self.width >= 8 and self.height >= 8


@dataclass
class LiveConfig:
    source: str = "loopback"  # loopback | mic | file | window（捕捉指定窗口进程的声音）
    device_id: str = ""
    file_path: str = ""
    src_lang: str = "auto"
    tgt_lang: str = "zh"
    tts: bool = False
    refine: bool = True
    num_threads: int = 2
    mt_mode: str = "quality"  # quality | fast | bili(-2b/-9b/-35b)
    speech_engine: str = "local"  # local | s2tt-2b | s2tt-9b
    asr_engine: str = "auto"  # auto | live_captions | local（auto: Win11 优先 Windows 实时字幕）
    s2st_model: str = ""          # "" | 2b | 9b
    pause_on_silence: bool = True  # 长时间静音时暂停识别（省 CPU），有声音自动恢复
    punctuation: bool = True       # 为流式识别的整句补标点（流式 ASR 本身不输出标点）
    audio_window_hwnd: int = 0      # source="window" 时要捕捉声音的窗口
    audio_window_pid: int = 0       # 该窗口的进程 ID（WASAPI 进程回环按 PID 捕获）
    audio_window_title: str = ""    # 仅用于界面显示与日志


@dataclass
class ScreenConfig:
    region: ScreenRegion | None = None
    interval_s: float = 1.0
    src_lang: str = "auto"
    tgt_lang: str = "zh"
    cover: bool = False
    min_score: float = 0.5
    mt_mode: str = "quality"  # quality | fast
    window_hwnd: int = 0        # 0 = 按 region 截图；非 0 = 持续捕捉该窗口（区域由窗口位置决定）
    window_title: str = ""      # 仅用于界面显示与日志
    ocr_lang: str = "auto"      # auto | off | Windows OCR 语言标签（如 ja-JP、ko-KR）


@dataclass
class LiveSegment:
    id: int
    src: str
    dst: str = ""
    latency: float = 0.0
    started_at: float = 0.0
    committed_at: float = 0.0
