"""全局配置与路径解析。

模型必须放在纯 ASCII 路径下（部分 C++ 推理库在 Windows 上无法正确处理中文路径）：
默认 %LOCALAPPDATA%\\SimulTranslate\\models，可用环境变量 SIMULTRANS_MODELS 覆盖。
用户配置存于 %APPDATA%\\SimulTranslate\\config.json。
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_NAME = "SimulTranslate"
APP_NAME_CN = "同传小译"
VERSION = "1.12.1"

#: 允许的界面主题 id（真正调色板在 app.ui.theme；这里只做配置校验，避免导入 Qt）
ALLOWED_THEMES = frozenset({
    "system", "light", "dark", "blue", "white",
    # 国风配色（v1.8.x）
    "shiliu", "ziluolan", "dongfang", "zhuqing", "ehuang", "indigo",
    "dai", "yaqing", "songhua",
    # 高对比度
    "contrast_light", "contrast_dark",
})

ASR_MODEL_NAME = "sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20"
MT_MODEL_NAME = "nllb-200-distilled-600M-ct2-int8"
TTS_MODEL_NAME = "vits-melo-tts-zh_en"
FAST_MT_MODEL_NAMES = ("opus-mt-en-zh-ct2-int8", "opus-mt-zh-en-ct2-int8")

#: 翻译引擎模式（同传/屏幕翻译共用）
#: quality=NLLB 本地；fast=Opus 本地；bili* = B站在线（2B/9B/35B-A3B）
MT_MODES = ("fast", "quality", "bili", "bili-2b", "bili-9b", "bili-35b")

#: 语音直译（S2TT）模式；local=本地 ASR+MT，s2tt-* = B站 Index-Echo
SPEECH_ENGINES = ("local", "s2tt-2b", "s2tt-9b")

#: 语音识别来源：auto=Windows 11 实时字幕可用时优先它；live_captions=强制 Windows 实时字幕；local=本地 sherpa-onnx
ASR_ENGINES = ("auto", "live_captions", "local")

#: 语音译语音（S2ST）模型；""=关闭
S2ST_MODELS = ("", "2b", "9b")


def _local_appdata() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if base:
        return Path(base)
    return Path.home() / "AppData" / "Local"


def _roaming_appdata() -> Path:
    base = os.environ.get("APPDATA")
    if base:
        return Path(base)
    return Path.home() / "AppData" / "Roaming"


def resolve_models_dir() -> Path:
    env = os.environ.get("SIMULTRANS_MODELS")
    if env:
        return Path(env)
    return _local_appdata() / APP_NAME / "models"


MODELS_DIR: Path = resolve_models_dir()
ASR_DIR: Path = MODELS_DIR / ASR_MODEL_NAME
MT_DIR: Path = MODELS_DIR / MT_MODEL_NAME
TTS_DIR: Path = MODELS_DIR / TTS_MODEL_NAME
FAST_MT_DIRS: tuple[Path, ...] = tuple(MODELS_DIR / n for n in FAST_MT_MODEL_NAMES)


def set_models_dir(path: str | Path | None) -> Path:
    """切换模型目录（运行时全局生效，同时写回环境变量供子进程/工具使用）。

    ``None`` 或空串表示恢复默认目录。返回最终使用的路径。
    """
    global MODELS_DIR, ASR_DIR, MT_DIR, TTS_DIR, FAST_MT_DIRS
    if path in (None, ""):
        os.environ.pop("SIMULTRANS_MODELS", None)
        p = resolve_models_dir()
    else:
        p = Path(path).expanduser()
        os.environ["SIMULTRANS_MODELS"] = str(p)
    MODELS_DIR = p
    ASR_DIR = p / ASR_MODEL_NAME
    MT_DIR = p / MT_MODEL_NAME
    TTS_DIR = p / TTS_MODEL_NAME
    FAST_MT_DIRS = tuple(p / n for n in FAST_MT_MODEL_NAMES)
    return p


def models_dir_is_ascii(path: str | Path) -> bool:
    try:
        str(path).encode("ascii")
        return True
    except UnicodeEncodeError:
        return False

CONFIG_DIR: Path = _roaming_appdata() / APP_NAME
CONFIG_PATH: Path = CONFIG_DIR / "config.json"
LOG_DIR: Path = CONFIG_DIR / "logs"

AUDIO_SAMPLE_RATE = 16000


@dataclass
class LiveSettings:
    source: str = "loopback"  # loopback | mic | file | window
    device_id: str = ""
    file_path: str = ""
    src_lang: str = "auto"
    tgt_lang: str = "zh"
    tts: bool = False
    refine: bool = True  # 句末整句重译（更准，延迟略增）
    speech_engine: str = "local"  # local | s2tt-2b | s2tt-9b
    asr_engine: str = "auto"       # auto | live_captions | local（auto: Win11 优先 Windows 实时字幕）
    s2st_model: str = ""          # "" | 2b | 9b（语音译语音）
    pause_on_silence: bool = True   # 静音自动暂停识别（省 CPU），有声音自动恢复
    punctuation: bool = True        # 为整句字幕补标点
    audio_window_hwnd: int = 0      # 窗口声音：要捕捉声音的窗口
    audio_window_pid: int = 0
    audio_window_title: str = ""


@dataclass
class SubtitleSettings:
    font_size: int = 32
    opacity: float = 0.82
    position: str = "bottom"  # bottom | center | top | custom
    show_original: bool = True
    max_lines: int = 3
    idle_hide_s: float = 12.0
    width: int = 1100
    click_through: bool = True
    pos: list[int] | None = None  # 拖动后的自定义位置 [x, y]（逻辑像素）


@dataclass
class ScreenSettings:
    interval_s: float = 1.0
    src_lang: str = "auto"
    tgt_lang: str = "zh"
    cover: bool = False
    font_size: int = 20
    opacity: float = 0.95
    show_original: bool = False
    panel_pos: list[int] | None = None  # 用户拖动的面板位置 [x, y]（逻辑像素）
    panel_size: list[int] | None = None  # 用户拖动缩放的面板尺寸 [w, h]
    window_hwnd: int = 0          # 上次捕捉的窗口（0 = 框选区域）
    window_title: str = ""        # 窗口标题（窗口关闭后用于提示）
    ocr_lang: str = "auto"        # auto | off（只用 RapidOCR）| Windows OCR 语言标签


@dataclass
class HotkeySettings:
    toggle_live: str = "Ctrl+Alt+L"
    select_region: str = "Ctrl+Alt+S"
    screen_once: str = "Ctrl+Alt+T"
    toggle_subtitle: str = "Ctrl+Alt+H"
    toggle_panel: str = "Ctrl+Alt+P"
    quit: str = "Ctrl+Alt+Q"


@dataclass
class AppSettings:
    live: LiveSettings = field(default_factory=LiveSettings)
    subtitle: SubtitleSettings = field(default_factory=SubtitleSettings)
    screen: ScreenSettings = field(default_factory=ScreenSettings)
    hotkeys: HotkeySettings = field(default_factory=HotkeySettings)
    live_mt_mode: str = "quality"   # quality | fast | bili(-2b/-9b/-35b)
    screen_mt_mode: str = "quality"  # quality | fast | bili(-2b/-9b/-35b)
    theme: str = "system"           # system | light | dark | 国风配色 | 高对比度（见 ALLOWED_THEMES）
    models_dir: str = ""            # 自定义模型目录；空 = 默认 %LOCALAPPDATA%\\SimulTranslate\\models
    download_threads: int = 6       # 多线下载并发连接数（1 = 单线）
    auto_update: bool = True        # 启动时检查 GitHub Releases（仅 EXE）
    auto_install_update: bool = False  # 发现新版本后自动下载安装（仅 EXE）
    skipped_version: str = ""       # 用户选择「忽略此版本」的版本号
    ui_preset: str = "standard"
    last_region: dict | None = None
    region_presets: list[dict] = field(default_factory=list)  # [{name, region:{...}}]
    glossary_path: str = ""         # 术语表文件（TSV/CSV/JSON），空 = 未配置
    glossary_enabled: bool = True
    history_enabled: bool = True    # 会话结束后保存到历史记录
    history_keep: int = 20          # 最多保留的历史会话数
    first_run_done: bool = False    # 首次运行向导是否已完成（或用户选择跳过）
    reduce_motion: bool = False     # 减少界面动画
    hotkey_banner_dismissed: bool = False  # 用户已关掉启动时的热键冲突提醒条
    update_channel: str = "stable"  # stable | beta（beta 会收到预发布版本）
    language: str = "system"        # system | zh | en（界面语言；默认跟随系统，重启后生效）

    def save(self, path: Path | None = None) -> None:
        p = path or CONFIG_PATH
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @classmethod
    def load(cls, path: Path | None = None) -> "AppSettings":
        p = path or CONFIG_PATH
        cfg = cls()
        if not p.exists():
            return cfg
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - 配置损坏时回退默认值
            return cfg
        for key, sub in (
            ("live", cfg.live),
            ("subtitle", cfg.subtitle),
            ("screen", cfg.screen),
            ("hotkeys", cfg.hotkeys),
        ):
            raw = data.get(key) or {}
            valid = {f.name for f in fields(sub)}
            for k, v in raw.items():
                if k in valid and v is not None:
                    setattr(sub, k, v)
        cfg.last_region = data.get("last_region")
        if data.get("theme") in ALLOWED_THEMES:
            cfg.theme = data["theme"]
        if isinstance(data.get("auto_update"), bool):
            cfg.auto_update = data["auto_update"]
        if isinstance(data.get("auto_install_update"), bool):
            cfg.auto_install_update = data["auto_install_update"]
        if isinstance(data.get("skipped_version"), str):
            cfg.skipped_version = data["skipped_version"]
        if isinstance(data.get("models_dir"), str):
            cfg.models_dir = data["models_dir"]
        if isinstance(data.get("download_threads"), int):
            cfg.download_threads = max(1, min(16, data["download_threads"]))
        if data.get("ui_preset") in UI_PRESETS:
            cfg.ui_preset = data["ui_preset"]
        if isinstance(data.get("region_presets"), list):
            cfg.region_presets = [
                p for p in data["region_presets"]
                if isinstance(p, dict) and isinstance(p.get("region"), dict)
            ]
        if isinstance(data.get("glossary_path"), str):
            cfg.glossary_path = data["glossary_path"]
        if isinstance(data.get("glossary_enabled"), bool):
            cfg.glossary_enabled = data["glossary_enabled"]
        if isinstance(data.get("history_enabled"), bool):
            cfg.history_enabled = data["history_enabled"]
        if isinstance(data.get("history_keep"), int):
            cfg.history_keep = max(0, min(200, data["history_keep"]))
        if isinstance(data.get("first_run_done"), bool):
            cfg.first_run_done = data["first_run_done"]
        if isinstance(data.get("reduce_motion"), bool):
            cfg.reduce_motion = data["reduce_motion"]
        if isinstance(data.get("hotkey_banner_dismissed"), bool):
            cfg.hotkey_banner_dismissed = data["hotkey_banner_dismissed"]
        if data.get("update_channel") in ("stable", "beta"):
            cfg.update_channel = data["update_channel"]
        if data.get("language") in ("system", "zh", "en"):
            cfg.language = data["language"]
        for key, attr in (("live_mt_mode", "live_mt_mode"), ("screen_mt_mode", "screen_mt_mode")):
            if data.get(key) in MT_MODES:
                setattr(cfg, attr, data[key])
        # 兼容旧配置的单一 mt_mode
        if data.get("mt_mode") in MT_MODES:
            cfg.live_mt_mode = data["mt_mode"]
            cfg.screen_mt_mode = data["mt_mode"]
        if cfg.live.speech_engine not in SPEECH_ENGINES:
            cfg.live.speech_engine = "local"
        if str(getattr(cfg.live, "asr_engine", "auto") or "auto") not in ASR_ENGINES:
            cfg.live.asr_engine = "auto"
        if cfg.live.s2st_model not in S2ST_MODELS:
            cfg.live.s2st_model = ""
        return cfg


UI_PRESETS: dict[str, dict] = {
    "standard": {
        "sub_font": 32, "sub_opacity": 0.82, "sub_width": 1100, "sub_lines": 3,
        "sub_show_original": True, "sub_pos": "bottom",
        "screen_font": 20, "screen_opacity": 0.95, "screen_show_original": False,
    },
    "large": {
        "sub_font": 42, "sub_opacity": 0.90, "sub_width": 1320, "sub_lines": 2,
        "sub_show_original": True, "sub_pos": "bottom",
        "screen_font": 24, "screen_opacity": 0.95, "screen_show_original": False,
    },
    "minimal": {
        "sub_font": 30, "sub_opacity": 0.88, "sub_width": 900, "sub_lines": 2,
        "sub_show_original": False, "sub_pos": "bottom",
        "screen_font": 22, "screen_opacity": 0.95, "screen_show_original": False,
    },
    "cinema": {
        "sub_font": 46, "sub_opacity": 0.92, "sub_width": 1480, "sub_lines": 2,
        "sub_show_original": False, "sub_pos": "bottom",
        "screen_font": 20, "screen_opacity": 0.95, "screen_show_original": False,
    },
}

UI_PRESET_LABELS = [
    ("standard", "标准（默认）"),
    ("large", "大字幕"),
    ("minimal", "极简（仅译文）"),
    ("cinema", "影院（大屏/投影）"),
]


def model_status() -> dict[str, bool]:
    """返回各模型是否就绪，UI 用。"""
    ocr_ok = False
    try:
        import rapidocr_onnxruntime  # noqa: F401

        ocr_ok = True
    except Exception:  # noqa: BLE001
        pass
    return {
        "asr": (ASR_DIR / "tokens.txt").exists() and any(ASR_DIR.glob("*.onnx")),
        "mt": (MT_DIR / "model.bin").exists() and (MT_DIR / "tokenizer.json").exists(),
        "mt_fast": any(
            (d / "model.bin").exists() and (d / "source.spm").exists() for d in FAST_MT_DIRS
        ),
        "tts": (TTS_DIR / "model.onnx").exists(),
        "ocr": ocr_ok,
    }


def ensure_dirs() -> None:
    for d in (MODELS_DIR, CONFIG_DIR, LOG_DIR):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except Exception:  # noqa: BLE001
            pass
