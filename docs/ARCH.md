# 架构与接口契约

目标：Windows 桌面应用「同传小译」，纯本地、CPU 推理、0.xB 小模型：
- 实时同声传译：系统声音/麦克风 → 流式 ASR → 增量切分 → 翻译 → 双语字幕（可选语音朗读）
- 屏幕小范围翻译：框选屏幕区域 → 周期截图 → OCR → 翻译 → 悬浮面板（可覆盖原文）
- 模型：ASR = sherpa-onnx streaming Zipformer 中英双语（约 0.1B 量级）；MT = NLLB-200-distilled-600M CTranslate2 int8（0.6B）；OCR = PP-OCRv4 mobile（~10MB）；TTS = MeloTTS zh_en（可选）

## 运行环境
- 项目根：任意可写目录（建议纯 ASCII 路径；代码可放任意位置）
- venv：`.venv\Scripts\python.exe`（Python 3.12），依赖见 `requirements.txt`
- **模型目录必须是纯 ASCII 路径**：`%LOCALAPPDATA%\SimulTranslate\models`（由 `app.config.MODELS_DIR` 解析，环境变量 `SIMULTRANS_MODELS` 可覆盖）。不要把模型放到项目目录内。
- 无独显也可用；有 GPU 时 NVIDIA 走 CUDA，AMD/Intel 的 OCR 走 DirectML（见 `app/engine/gpu.py`）。CPU 推理优先 int8。
- 显示：任意分辨率；WASAPI loopback 可用（`soundcard`）。

## 目录结构 / 写权限划分（开发期）
```
app/config.py           配置、路径、模型状态
app/models.py           共享数据类
app/controllers/*.py    控制器（Qt 信号，串联 pipeline 与 UI）
app/engine/mt.py        NLLB 翻译
app/engine/lang.py      语言码映射
app/engine/asr.py       流式识别封装
app/engine/audio.py     音频采集（loopback/mic/wav）
app/engine/segmenter.py 增量切分（提交片段）
app/engine/tts.py       可选 TTS
app/engine/echo.py      B站 Index-Echo S2TT/S2ST 客户端与播放器
app/engine/mt_bili.py   B站 Index-Translate 文本翻译
app/update.py           自动更新（检查/下载/替换脚本）
app/update_patch.py     增量补丁清单解析校验 / 解压树校验 / 删除列表
app/engine/ocr.py       OCR
app/engine/screen.py    截图/区域
app/engine/live_pipeline.py    同传流水线
app/engine/screen_pipeline.py  屏幕翻译流水线
app/engine/window_capture.py   窗口枚举 / 客户区矩形 / PrintWindow 抓图（纯 ctypes）
app/engine/window_audio.py     窗口声音：proc-tap 进程回环 + pycaw 端点回退
app/engine/live_captions.py    Windows 11 实时字幕（Live Captions）UIA 读取 + 滚动全文稳定断句
app/engine/glossary.py         术语表解析与最长优先替换
app/engine/punctuation.py      整句标点恢复（中/英，规则法）
app/session_store.py           会话历史模型与原子 JSON 存储
app/exporters.py               SRT / TXT / Markdown / JSON 导出
app/diagnostics.py             诊断信息收集与 zip 导出（用户名脱敏）
app/single_instance.py         单实例（QSharedMemory + QLocalServer）
app/whats_new.py               「更新后显示更新日志」状态（update_notes.json）与 CHANGELOG 提取
app/i18n.py                    英文翻译（EN_MESSAGES 511 条 + 42 动态模板）、apply_language walker、system_language
app/main.py                    入口（日志轮转 / CLI / 单实例 / 首次向导调度）
app/ui/main_window.py   主窗口
app/ui/subtitle_window.py 同传字幕悬浮窗
app/ui/screen_panel.py  屏幕翻译悬浮面板
app/ui/region_picker.py 框选
app/ui/reader_window.py 整页阅读窗口
app/ui/overlay_window.py 段落覆盖层
app/ui/hotkeys.py       全局热键
app/ui/theme.py         Fluent 设计令牌 + 全局 QSS
app/ui/win_effects.py   DWM 原生窗口效果（圆角 / 深色标题栏 / Mica）
app/ui/drag.py          空白处拖动窗口（QScrollArea 会吞按下事件）
app/ui/first_run.py     首次使用向导（3 步 QDialog）
app/ui/splash.py        启动加载动画（自绘 QSplashScreen，绕过 1s 阻塞）
app/ui/model_downloader.py 模型下载的 Qt 线程封装
app/engine/model_download.py 模型下载/解压/校验（带进度与断点续传）
tools/fetch_models.py   模型下载
tools/release.py        构建 → 正斜杠 zip → sha256 → gh release（--skip-build/--no-publish/--dry-run）
tools/build_installer.py  Inno Setup 构建 setup.exe（可选代码签名）
tools/make_icon.py      生成国风双气泡图标 assets/app.ico / app.png
tools/make_patch.py     按旧版 zip + 当前构建生成文件级增量补丁（含清单/sha256）
tools/make_demo_gif.py  用真实 SubtitleWindow 逐帧合成 README 演示 GIF
installer/SimulTranslate.iss  安装脚本（每用户目录、可选桌面图标、卸载项）
tests/                  各模块自测
docs/                   架构与性能报告
```

## 关键数据类（app/models.py）
```python
@dataclass
class OcrLine:      text: str; box: tuple[int,int,int,int]; score: float
@dataclass
class TranslatedLine: src: str; dst: str; box: tuple[int,int,int,int]; y: int; height: int
@dataclass
class AudioDeviceInfo: id: str; name: str; is_loopback: bool; is_default: bool; channels: int
@dataclass
class ScreenRegion: left:int; top:int; width:int; height:int; dpr:float=1.0; screen_name:str=""
                    # 物理像素坐标（mss 截图用）；logical_rect() 返回 Qt 逻辑坐标
@dataclass
class LiveConfig:  source:str="loopback"; device_id:str=""; file_path:str="";
                   src_lang:str="auto"; tgt_lang:str="zh"; tts:bool=False
@dataclass
class ScreenConfig: region:ScreenRegion|None=None; interval_s:float=1.2;
                    src_lang:str="auto"; tgt_lang:str="zh"; cover:bool=False
                    window_hwnd:int=0; window_title:str=""; ocr_lang:str="auto"   # v1.8.0：窗口捕捉 / OCR 语言
```

## v1.8.0 新增数据与配置
- `LiveConfig.pause_on_silence: bool = True`、`LiveConfig.punctuation: bool = True`。
- `ScreenConfig.window_hwnd: int = 0`、`window_title: str = ""`、`ocr_lang: str = "auto"`（auto / off / 已安装的 Windows OCR 标签）。
- `AppSettings`：`region_presets: list[dict]`（`{name, region:{...}}`）、`glossary_path`、`glossary_enabled`、`history_enabled`、`history_keep`（0..200，0=不自动清理）、`first_run_done`、`reduce_motion`、`hotkey_banner_dismissed`。
- 历史目录：`app.config.CONFIG_DIR / "history"`（`%APPDATA%\SimulTranslate\history`），一 session 一个 `<id>.json`（`schema` / `id` / `mode` / `started_at` / `ended_at` / `entries`）。

## v1.9.0 新增数据与配置
- `LiveConfig` / `LiveSettings`：`audio_window_hwnd`、`audio_window_pid`、`audio_window_title`；`LiveConfig.source` 新增取值 `"window"`（`loopback | mic | file | window`）。
- `AppSettings.update_channel: str = "stable"`（`stable | beta`）、`AppSettings.language: str = "system"`（`system | zh | en`，v1.10.0 起默认跟随系统，重启生效；旧配置 `zh`/`en` 保留）。
- v1.12.0：`LiveConfig.asr_engine` / `LiveSettings.asr_engine: str = "auto"`（`auto | live_captions | local`；`ASR_ENGINES` 常量）。
- `app.config.ALLOWED_THEMES`：`system/light/dark` + 9 套国风 + `contrast_light/contrast_dark` + 兼容旧 `blue/white`；`theme.THEMES` 才是真正调色板。
- 更新日志状态：`%APPDATA%\SimulTranslate\update_notes.json`：`{schema:1, last_version, pending:{version, notes, published_at, source, recorded_at}}`（原子写；`pending` 为 null 表示无）。`app.whats_new.consume_whats_new(VERSION, first_run=启动时快照)` 返回 `{version, notes, title}` 或 None。
- 主题：`theme.THEME_CHOICES` 14 项、`theme.HIGH_CONTRAST_KEYS = {"contrast_light","contrast_dark"}`；高对比度在基础 QSS 后追加实色描边层 `_high_contrast_qss`；传统色主按钮用 `grad_from→grad_to` 的极轻渐变；`Theme` 新增字段 `grad_from / grad_to / card`（旧主题取相同值，QSS 不变）。

## 引擎接口

### MT（app/engine/mt.py）
```python
class Translator:
    def __init__(self, model_dir: Path | None = None, threads: int = 4,
                 compute_type: str = "int8", beam_size: int = 2, max_batch: int = 4)
    is_ready: bool          # 模型已加载
    models_present: bool    # 模型文件存在
    def load(self) -> None  # 懒加载；线程安全
    def warmup(self) -> None
    def translate(self, text: str, src_lang: str, tgt_lang: str) -> str
    def translate_many(self, texts: list[str], src_lang: str, tgt_lang: str) -> list[str]
    def close(self) -> None
```
- 短码 `zh/en/ja/ko/ru/th/ar/hi…`；`auto` 源语言用 `detect_lang()`，它直接返回 `detect_lang_ext()` 的判定结果（`zh/en/ja/ko/ru/th/ar/hi`，均在 `NLLB_CODES` 内）。过去 `detect_lang()` 只返回 `zh|en`，日语/韩语/俄语等会被当作中文或英文送进翻译器。
- NLLB 语言码映射在 `app/engine/lang.py`：`SUPPORTED`, `nllb_code(code)`, `display_name(code)`。
- 用 `tokenizers.Tokenizer.from_file(model_dir/"tokenizer.json")`，源端前置源语言 token 并补 `</s>`，`target_prefix=[[tgt_token]]`；`ctranslate2.Translator(..., compute_type="int8")`。

### ASR（app/engine/asr.py）
```python
class StreamingASR:
    def __init__(self, model_dir: Path | None = None, num_threads: int = 2)
    is_ready: bool
    def load(self) -> None
    def new_stream(self) -> "AsrStream"
class AsrStream:
    def accept(self, samples: np.ndarray) -> None   # float32 mono 16kHz
    def decode(self) -> str
    def text(self) -> str
    def is_endpoint(self) -> bool
    def reset(self) -> None
    def finish(self) -> str
```
`OnlineRecognizer.from_transducer(...)`，int8 优先；端点：rule1=2.0s、rule2=1.0s、rule3=15.0s。

### 音频（app/engine/audio.py）
```python
def list_devices(include_loopback=True) -> list[AudioDeviceInfo]
def default_loopback() -> AudioDeviceInfo | None
def find_device(device_id) -> AudioDeviceInfo | None
class AudioSource:  start()/stop()/read(timeout=0.2) -> np.ndarray|None   # 采集线程异常退出后 read() 抛 RuntimeError
class LoopbackSource(device=None, block_ms=100)
class MicSource(device=None, block_ms=100)
class WavFileSource(path, realtime=True, block_ms=100)   # .finished 属性表示结束
```
- soundcard 采集线程 + 队列；16k 单声道 float32；设备原生采样率非 16k 时 numpy 线性重采样。

### 切分（app/engine/segmenter.py）
```python
class LiveSegmenter:
    def __init__(self, min_commit_chars=4, max_chars=80, stability_ms=700,
                 min_chunk_chars=10, min_chunk_words=4, cjk_backoff=2)
    def update(self, partial: str, now: float, endpoint: bool) -> list[str]
    def flush(self, now: float) -> str
    def reset(self) -> None
```
策略：端点全提交；标点切分；**局部一致性**（相邻 partial 公共前缀 - 2 字/1 词，累计 ≥10 字/4 词即提交）；稳定 ≥700ms；超 `max_chars` 强制切。已提交内容不重复。

### TTS（app/engine/tts.py，可选）
```python
class Speaker:
    is_ready: bool
    def load(self) -> None
    def synthesize(self, text, lang="zh", speed=None) -> (samples, sr)
    def say(self, text: str, lang: str = "zh") -> bool   # 异步队列
    def stop(self) -> None
    def wait(self, timeout=5.0) -> bool
    playing: bool
```
sherpa-onnx `OfflineTts` + `vits-melo-tts-zh_en`，soundcard 播放到默认扬声器；模型缺失降级为不朗读。

### OCR / 截图（app/engine/ocr.py、screen.py）
```python
class OcrEngine:
    def __init__(self, min_score=0.5, *, det_limit_side_len=1280, det_limit_type="max",
                 num_threads=None, use_cls=False, word_spacing=False, ...)
    def recognize(self, img_rgb: np.ndarray) -> list[OcrLine]
def grab(region: ScreenRegion) -> np.ndarray          # RGB uint8
def screens() -> list[ScreenRegion]                    # 物理像素 + dpr + screen_name
def virtual_screen() -> ScreenRegion
def region_from_logical_rect(x, y, w, h) -> ScreenRegion
def ensure_dpi_awareness() -> bool
```
- OCR 用 RapidOCR，输入 BGR；行聚类、置信度过滤。
- 截图用 mss（每线程实例）；DPI 感知必须在 QApplication 之前声明。
- `OcrEngine(..., windows_lang="auto")`：`auto` 保持原行为（仅拉丁文本用 Windows OCR）；`off` / `none` / `rapid` 强制 RapidOCR；显式标签（如 `ja`、`zh-Hans-CN`）需已安装，命中后非英文标签可对任意文本走 Windows OCR，未安装标签回退 auto。缓存键包含语言（`model_cache.get_ocr(min_score, num_threads, windows_lang="auto")`），换语言会替换共享 OCR 单例。`installed_windows_ocr_langs(refresh=False)` 返回已安装标签（`en-US` 置顶）。

### 窗口捕捉（app/engine/window_capture.py，v1.8.0，纯 ctypes）
```python
@dataclass WindowInfo: hwnd:int; title:str; rect:tuple[int,int,int,int]; pid:int; process:str; minimized:bool
def list_windows(include_minimized=False, exclude_pids=None) -> list[WindowInfo]
def window_rect(hwnd:int, include_frame:bool=False) -> ScreenRegion | None   # 默认客户区，物理像素
def window_title(hwnd:int) -> str | None
def is_window(hwnd:int) -> bool
def capture_window(hwnd:int, include_frame:bool=False) -> np.ndarray | None  # RGB；PrintWindow → 屏幕 BitBlt 回退；失败返回 None
def installed_ocr_languages() -> list[str]
```
- PrintWindow(PW_RENDERFULLCONTENT) 抓客户区 → 黑图检测 → `GetWindowDC/BitBlt(CAPTUREBLT)` 屏幕回退；线程局部 `_last_capture_source()` 区分，只有屏幕回退才按 `exclude_rects` 涂黑（PrintWindow 图不会被浮窗遮挡影响）。
- `ScreenPipeline` 在 `cfg.window_hwnd != 0` 时每轮 `window_rect` + `capture_window`，不调用 UI grabber；窗口最小化/关闭/抓图失败 → 发中文 `status` 并返回 `[]`（不报 error、循环继续）；客户区变化时通过可选事件 `events.region(region)` 通知。

### 窗口声音（app/engine/window_audio.py，v1.9.0）
```python
class WindowAudioSource(AudioSource):
    def __init__(self, hwnd: int = 0, pid: int = 0, title: str = "", block_ms: int = 100, allow_fallback: bool = True)
    # 属性：capture_mode ∈ {"process","endpoint","loopback",""}；fallback_note（中文）；target_pid/target_name
def window_pid(hwnd: int) -> int
def process_name(pid: int) -> str
def locate_process_endpoint(pid: int, process_name: str = "", *, _sessions=None) -> str | None
def proctap_available() -> bool
```
- 采集链：`proc-tap`（WASAPI 进程回环，Win10 20H1+）→ `pycaw` 列出活跃音频会话（State==1，先精确 pid 再同名进程），取 `Identifier.split("|")[0]`（与 soundcard speaker id 相同）→ 用 `LoopbackSource(device=该扬声器)`；再不行回退默认 `LoopbackSource`。`capture_mode` 标明实际路径，启动状态会带 `fallback_note`。
- 数据流：proc-tap 回调给 48 kHz / 2ch / float32 的 10 ms 块（`callback(pcm, num_frames)`，`num_frames` 实测为 -1，不要依赖它）→ 有界队列 → 采集线程按字节长度算帧数 → 立体声取均值 → 48k→16k 用 3 抽头盒式平均（抗混叠）→ 按 `block_ms` 凑整块 `_push`。若 proc-tap 返回非原生格式且缺 scipy 会构造失败 → 自动走回退链。
- `audio.create_source("window", audio_window_hwnd=…, audio_window_pid=…, audio_window_title=…)`；`LivePipeline._make_source` 在 `cfg.source == "window"` 时使用（`getattr` 缺字段安全）；`LiveConfig.audio_window_*` 由 UI 写入。
- 静音门控（v1.9.0 调参）：`SILENCE_RMS_THRESHOLD=0.003` 不变，`SILENCE_RESUME_RMS=0.004`（≈-48 dBFS）、`SILENCE_RESUME_RATIO=1.33`（有效恢复阈值 `max(下限, 阈值×1.33)`）、`SILENCE_RESUME_BLOCKS=2`（连续 2 块确认）、`SILENCE_REPAUSE_HOLD_S=3.0`（恢复后保护期）；`_SilenceGate` 用 `loud_run` / `resume_pending` 暂存候选块，确认恢复时先 `stream.reset()` 再补喂候选块与本块，单块爆音不恢复。`pause_on_silence=False` 行为不变。
- 无声音提示：`NO_SOUND_HINT_S=8.0`；运行 ≥8s 且峰值 RMS 始终 < 静音阈值 → 发一次 `NO_SOUND_HINT_STATUS`（系统/麦克风）或 `NO_SOUND_WINDOW_HINT_STATUS`（窗口），`file` 音源永不提示；与暂停开关无关。

### 术语表（app/engine/glossary.py）
```python
def load_glossary(path) -> list[tuple]            # TSV/CSV/JSON；条目可为 (src,tgt) 或 (src,tgt,"zh,en")
class Glossary(entries=(), *, case_sensitive=True): .apply(text, lang="") -> str
def set_glossary(entries); def reset_glossary(); def get_glossary() -> Glossary
def apply_glossary(text:str, lang:str="") -> str  # 永不抛出；空/非字符串原样返回
def configure(enabled:bool, path=None) -> tuple[bool,str]   # UI 调用；错误时清空旧词表并返回原因
```
- 语义：对**译文**替换；最长源词优先、单遍扫描不连锁；第 3 列是目标语言过滤（逗号分隔，`*` 通配，`zh-CN`→`zh`）；线程安全快照。`HybridTranslator.translate/translate_many` 在最终出口只应用一次（同语言直通也适用），模型缓存共享的翻译器一处接入即覆盖同传与屏幕翻译。

### 标点恢复（app/engine/punctuation.py）
```python
def restore_punctuation(text:str, lang:str="auto") -> str   # 幂等，不抛异常
```
- 中文：保守地在 19 个常见连接词前补「，」（句首/已有标点/过短分句/防误拆词不处理），句末按疑问语气词与疑问词补「？」否则「。」；上限约束防重复累积。
- 英文：首字母大写 + 句末 `.` / `？`（已有标点保持）；其他语言（ja/ko/fr 等）原样返回。只应用于最终整句（committed / refined / MT 输入），partial 不改。

### 会话历史与导出（app/session_store.py、app/exporters.py）
```python
@dataclass TranscriptEntry: ts:float; src:str; dst:str; latency:float=0.0; kind:str="live"
@dataclass Session: id:str; mode:str; started_at:float; ended_at:float=0.0; entries:list; summary / duration
def history_dir() -> Path
class SessionStore(directory=None):
    save(session)->Path; list()->list[Session]; load(id)->Session|None; delete(id)->bool; prune(keep=20)->int; new_session(mode="live")
def to_srt(entries, *, bilingual=True, kind=None); to_txt(...); to_markdown(..., title="同传记录"); to_json(...)
def export_transcript(path, entries, fmt=None, *, kind=None, bilingual=True) -> Path   # 按后缀 .srt/.txt/.md/.json 路由
```
- 原子写（临时文件 + `os.replace`）；坏文件 `list()` 跳过、`load()` 返回 None；`prune` 只删可读会话。SRT 时间轴用本地墙上时钟，末条 +3s，单条 0.5–8s。
- 主窗口维护 `_live_entries` / `_screen_entries`（`kind="live"|"screen"`）：`translated` 追加、`refined` 移除被替换的片段条目再追加整句；屏幕行仅在内容变化时追加新增行。`runningChanged(True)` 新建 Session，`runningChanged(False)` / 关窗时保存并 `prune(history_keep)`。

## UI 接口（Qt）

### app/controllers/live_controller.py
```python
class LiveController(QObject):
    partial = Signal(int, str)
    committed = Signal(int, str)
    translated = Signal(int, str, str, float)   # seg_id, 原文, 译文, 延迟秒
    refined = Signal(int, list, str, str, float)   # utt_id, 被替换的 seg_id 列表, 原文, 译文, 延迟
    level = Signal(float)                         # 输入电平 0..1（-60dBFS→0，0dBFS→1，≤约 12Hz）
    status = Signal(str); error = Signal(str)
    runningChanged = Signal(bool); statsUpdated = Signal(dict)
    def start(self, cfg: LiveConfig); def stop(self); is_running; stats()
    def update_config(self, cfg: LiveConfig)   # 运行中原地换 cfg：src/tgt 语言与 refine 下一段生效；mt_mode/tts/speech_engine/s2st_model 下次 start() 才生效
```
### app/controllers/screen_controller.py
```python
class ScreenController(QObject):
    lines = Signal(list); status = Signal(str); error = Signal(str)
    runningChanged = Signal(bool)
    grabRequested = Signal(object)                 # UI 线程抓图请求（覆盖层/覆盖面板先隐藏）
    regionChanged = Signal(object)                 # 窗口模式：目标窗口客户区变化（ScreenRegion）
    def start(self, cfg: ScreenConfig); def stop()
    def translate_once(self, region: ScreenRegion | None = None)
    def update_region(self, region); def set_interval(self, s)
    def update_config(self, cfg: ScreenConfig)  # 运行中原地换 cfg：region/interval_s/src/tgt 下一轮生效；mt_mode 下次 start() 才生效
```
- 两个控制器都保证「同一时刻只有一个管线在跑」：`start()` 用代次 + 锁识别被取代的启动线程并补停孤儿管线；`stop()` 之后 watcher 线程把 UI 归位（音频播完 / 采集失败 / 区域失效时也会自动回到「已停止」）。
- 屏幕控制器：周期循环在跑时 `translate_once()` 只调用 `ScreenPipeline.request_refresh()`（不并发再跑一遍）；单次翻译之后管线保留（复用已加载模型），下次 `start()` 重启循环。
- `ScreenController.start()`：`window_hwnd != 0` 时允许 `region is None`；`update_config(cfg)` 替换整份 cfg（`window_hwnd` / `ocr_lang` 等随下一轮或下次 `start()` 生效）；`update_region()` 不会清除 `window_hwnd`（切回框选模式需 `update_config(window_hwnd=0)`）。
### app/ui/*
- `MainWindow(live_controller, screen_controller, settings)`：主控制面板（四套主题）；内部创建字幕窗/悬浮面板并 `bind_controllers()`；信号 `start_live/stop_live/select_region/start_screen/stop_screen`；`bind_hotkeys(hotkeys)`；`set_model_status()`、`log()`、`set_region(region, auto_start=True, quiet=False)`（默认自动开始屏幕翻译）。
- v1.8.0 新增主窗口钩子：`on_hotkeys_ready(hotkeys)`（`main.py` 用真实窗口句柄注册完热键后调用，刷新状态文字 + 热键冲突提醒条）、`maybe_show_first_run()`（`first_run_done=False` 时弹向导；`open_models_requested` → 切模型页；`finished_ok` → 标记完成并保存）、`_on_live_level(value)`（电平条）、`_on_screen_region(region)`（跟随窗口）、`_refresh_windows()` / `_on_window_selected()`（捕捉窗口下拉）、`_fill_ocr_languages()`（OCR 语言下拉）、`_refresh_region_presets()` / `_save_region_preset()`、`_export_entries()` / `_copy_entries()` / `_show_history()`、`_apply_glossary_settings()` / `_browse_glossary()`、`_show_licenses()`、`_export_diagnostics()`。所有新控制器信号都经 `getattr(..., None)` 容错，旧 fake/控制器缺信号不影响。
- 主窗口内部行为：`runningChanged(True/False)` 建立 / 结算会话历史；`translated` / `refined` / `screen.lines` 同步 `_live_entries` / `_screen_entries`；热键冲突时内容区顶部 `#WarnBanner` 列明未注册项（可关闭/去设置改键）；`reduce_motion` 传给 `SubtitleWindow.apply_style`，为真时空闲隐藏直接生效而不播淡出动画。
- `SubtitleWindow`：`set_partial/add_line/clear/apply_style/toggle/show_/hide_/set_click_through`；无边框、置顶、点击穿透、双语、空闲淡出。
- `ScreenPanel`：`set_lines/show_at_region/set_cover/set_style/close_panel`。
- `RegionPicker`：`start()`，信号 `selected(ScreenRegion)` / `cancelled`。
- `Hotkeys`：`register(hwnd)` / `reload(mapping)`，信号 `toggle_live/select_region/screen_once/toggle_subtitle/toggle_panel/quit`。

## 运行时、诊断与发布（v1.8.0）

### 启动与单实例（app/main.py、app/single_instance.py）
- 日志：`RotatingFileHandler(LOG_DIR / "app.log", maxBytes=5*1024*1024, backupCount=5, encoding="utf-8")`；控制台存在时另加 StreamHandler。
- CLI：`--diagnostics [PATH]` 在创建 `QApplication` 之前写出诊断 zip 并退出（默认 `%TEMP%\SimulTranslate-diagnostics-<时间>.zip`，成功打印路径、返回 0）；`--offscreen` 不启用单实例、不弹首次向导，2.5s 后自动退出。
- 单实例：`SingleInstance(app_name="SimulTranslate", *, shared_key=None, server_name=None)`，`try_acquire()` / `notify_existing(timeout_ms=800)` / `listen(callback)` / `release()`；`QSharedMemory`（`SimulTranslate.Instance.v1`）+ `QLocalServer`（`SimulTranslate.Instance.v1.sock`）。第二个实例 `notify_existing()` 发 `show` 后退出，主实例回调 → `win.on_external_show()`（否则 `_restore_from_tray()`）。`SIMULTRANS_ALLOW_MULTI=1/true/yes` 跳过；Qt 缺失时 `try_acquire()` 返回 True 不阻塞启动。
- 启动顺序：`QApplication` → `Application`（建窗、bind 控制器/热键）→ `hotkeys.register(hwnd)` → `win.on_hotkeys_ready(hk)` → `win.show()` → `QTimer.singleShot(400, win.maybe_show_first_run)`。

### 诊断（app/diagnostics.py）
```python
collect_diagnostics() -> dict      # version/app_name/platform/python/frozen/qt/models/models_dir/config_dir/log_file/gpu/磁盘/最近 ERROR 计数
format_diagnostics(data=None) -> str
tail_log(path=None, max_lines=200) -> str
write_diagnostics_zip(dest=None, *, log_lines=200) -> Path   # zip: diagnostics.txt + diagnostics.json + app.log.tail.txt
```
- 路径中的用户名段（`Users\<name>`）遮蔽为 `***`；不收集字幕 / 录音 / 设备 ID / 密钥 / config.json 全文；`app.log.tail.txt` 保留原始日志尾部（分享前请过目）。`MainWindow._export_diagnostics()` 调用无参 `write_diagnostics_zip()` 并提示路径。

### 更新日志 / 更新通道 / 启动画面 / 英文界面 / 图标（v1.9.0）
- **更新通道**：`check_for_update(..., channel="stable"|"beta")`（未知值回退 stable）；stable 跳过 `draft` 与 `prerelease`，beta 跳过 draft 并同时接受预发布与正式版，按 `version_key` 语义版本排序（`beta.1<beta.2<beta.10<rc.1<正式`）。API 改为 `/releases?per_page=20`（仍兼容旧的 `/releases/latest` 单对象）；缓存记录 `{checked_at, channel, release}`，通道不同不命中。`UpdateManager.check(manual, channel=…)` 透传。
- **更新日志（app/whats_new.py）**：`record_pending_release(version, notes, published_at="", source="release")`（下载更新时由主窗口调用）、`consume_whats_new(current_version, *, first_run=False)`（启动时调用）。规则：pending.version == 当前 → 返回 pending notes 并清 pending；否则 last_version 非空且不同 → 取随包 CHANGELOG 当前小节；无 last_version 且 `first_run=False` → 视为老用户升级，同样回退 CHANGELOG；全新安装 `first_run=True` → 不弹只记版本。`first_run` 必须用启动时快照 `MainWindow._first_run_at_start`（向导会把 first_run_done 置 True）。`main._schedule_whats_new` 在窗口显示后 1800ms 调 `win.maybe_show_whats_new()`；首次向导关闭后也会再调；向导可见时延后。
- **更新包复用**：`download_asset(..., reuse_verified=True)` 在 `dest` 已存在且全部期望 SHA-256 一致时跳过整包下载；`install_update(..., download_cache_dir=…)` 把 zip 缓存到 `%TEMP%\SimulTranslate-update-cache`（`UpdateManager._install_worker` 已传），清理其它版本旧包。无二进制差分。
- **启动画面（app/ui/splash.py）**：`SplashScreen(app_name, version, *, logo=None)`，`start()` / `set_status(text)` / `set_progress(0..1|None)` / `finish_with(window)` / `finish()`，自绘 440×248 圆角卡片 + 声波 + 不定进度条，随 `theme.theme()` 实时取色，`event(Show)` 绕过 `QSplashScreen` 自带 1s 阻塞。`main()` 在 `Application(...)` 之前创建并 `start()`，并先 `theme.apply(app, AppSettings.load().theme)`；`obj.win.show()` 后 `splash.finish_with(obj.win)`；`--offscreen` 不创建。
- **英文界面（app/i18n.py）**：v1.9.0 引入静态翻译；v1.10.0 起 `LANGUAGES=[("system","跟随系统"),("zh","中文"),("en","English")]`、`DEFAULT_LANGUAGE="system"`。`system_language()` 读 Windows `GetUserDefaultUILanguage`（primary 0x09 → en，其余 → zh），失败退回 `locale`/`LANG`；`normalize_language("system"/"auto"/空/null)` → 系统语言，`en*`→en，`zh*`→zh，其它未知值→zh。`tr(text, lang)` 保持精确匹配、`lang` 为空时原样返回；`apply_language(root, lang) -> int` 遍历 QWidget（QLabel/按钮 text、placeholder、tooltip、accessibleName、windowTitle、QComboBox 选项 blockSignals、表头、Tab、GroupBox、SpinBox 前后缀、QMenu actions、多行 QLabel 按行匹配；逐控件容错、幂等、zh no-op）。`EN_MESSAGES` 492 条 + `tr_dynamic(text, lang)`（先精确匹配，再无副作用地按 42 条有序正则模板翻译常见动态文案；zh/未知原样）。`MainWindow._apply_language_now()` 在 `_build_ui` 末尾、`__init__` 模型状态刷新后、`apply_settings` 末尾调用；`_tr_dynamic()` 在 84 处运行时 setText/状态/提示/模型 chip/更新/热键/延迟等调用；向导创建后 `apply_language(wiz, lang)`，托盘菜单创建后同样。日志、识别文本/窗口标题/设备名、历史/阅读器窗口与少量不常用弹窗仍中文。`tests/smoke_ui.py` 固定 `settings.language="zh"` 使截图与 CI runner 系统语言解耦。
- **新图标**：`tools/make_icon.py` 生成 `assets/app.png`（512）与 `assets/app.ico`（16/20/24/32/40/48/64/128/256；≤24 用纯色底简化版，其余完整双气泡）；标题栏 `_logo` 用 `app.png` 26px  pixmap，托盘用 `QIcon(app.ico)`（失败回退自绘）；`SimulTranslate.spec` 的 `icon=` 引用新 ico。`--preview` 可生成候选预览到 `%TEMP%`。
- **安装程序**：`installer/SimulTranslate.iss`（Inno Setup，`AppId` 固定，`PrivilegesRequired=lowest`，`DefaultDirName={autopf}\SimulTranslate` 即每用户，`OutputBaseFilename=SimulTranslate-v{#MyAppVersion}-setup`，可选桌面图标，卸载项）；`tools/build_installer.py` 读 `VERSION` 并调用 `ISCC /DMyAppVersion=…`，输出到 `dist/` 并写 `.sha256`，找不到 ISCC 时提示安装 / `--iscc`。
- **代码签名**：`tools/release.py::sign_if_configured(path)`：`SIMUL_SIGN_PFX` + `SIMUL_SIGN_PASSWORD`（可选 `SIMUL_SIGNTOOL` / `SIMUL_SIGN_TS`）→ `signtool sign /fd SHA256 /tr … /td SHA256 /f … /p …`；`_find_signtool()` 依次查 `SIMUL_SIGNTOOL` → PATH → `Windows Kits\10|11\bin\<ver>\x64\signtool.exe`。`release.py` 在打包 zip 前签 `dist/SimulTranslate/SimulTranslate.exe`，`build_installer.py` 在生成 setup 后调用同一函数签 setup.exe；未配置时跳过。**v1.10.0 官方产物已用项目自签名证书（CN=Linxi2134 SimulTranslate (self-signed)，RSA 3072/SHA-256，RFC3161 时间戳）签名**；PFX 与口令只在 `%LOCALAPPDATA%\SimulTranslate-signing\`（不进仓库），公钥 `.cer` 随 Release 提供；非受信任 CA，SmartScreen 仍可能提示未知发布者。

### v1.10.0：增量更新 / 语言默认 / 演示 GIF
- **增量补丁资产**：`SimulTranslate-v{TO}-from-v{FROM}-patch.zip`，zip 布局 = `SimulTranslate/<仅变更或新增文件，强制含 SimulTranslate.exe>` + 根 `patch-manifest.json`；`files`（相对 SimulTranslate/ 根）必含 `SimulTranslate.exe`，`deletions` 为旧版存在、新版缺失的文件；`schema=1`、`from_version`、`to_version`、`created_at`、`stats`。另有 `<patch>.sha256`。`tools/make_patch.py --from-zip OLD.zip [--from-version FROM --to-version TO --out --dry-run --allow-empty]` 比较旧 zip 与新构建的 sha256，生成补丁与 `.sha256`；旧的 `--from-dir` 也可用。
- **客户端补丁流程**：`ReleaseInfo` 新字段 `patch_name/url/size/sha256_url/sha256/from_version/to_version`（默认空，缓存 to_dict/from_dict 往返；旧缓存兼容）。`_find_patch_asset()` 精确匹配 `^SimulTranslate-v{remote}-from-v{current}-patch\\.zip$`（忽略大小写，版本号先 normalize 去前导 v）；`check_for_update` 在当前版本等于 from 时附加字段，读取 `<patch>.sha256` 为 `patch_sha256_url`；缓存命中但 from 失配时清空补丁字段。`install_update` 仅当 `patch_from_version==VERSION` 且 to 与 info.version 一致时尝试补丁：用独立补丁哈希（绝不复用完整包哈希）经 `download_asset` 下载到缓存/临时 → `extract_zip` → `validate_extracted_patch`（清单元数据、路径安全、实际文件集合完全一致、exe 存在）→ `write_delete_list` → `_launch_batch(delete_list=…)`。任一步失败 → 清补丁临时物/坏缓存 → 自动回退原完整包流程（进度可能重来）。无补丁字段即旧流程（无任何行为变化）。缓存区分 `*-patch.zip` 与 `*-win64.zip`，成功后不删完整包缓存。
- **替换脚本**：`_UPDATER_BAT` 仍是纯 ASCII；新增 `SIMUL_UPD_DELETE` 环境变量（UTF-8 列表，反斜杠相对路径）。robocopy 覆盖后且 `RC<8` 时才逐个 `if exist ... del`，再按 `SIMUL_UPD_RELAUNCH` 重启；`RC>=8` 保留临时目录/日志且不重启。删除列表不存在时行为同旧版。`write_updater_batch()` / `_launch_batch(delete_list=None)` 向后兼容。
- **语言默认**：`AppSettings.language` 默认 `system`；`tests.test_i18n` 覆盖 `system_language` 探测、`normalize(system/auto/空)`、`tr_dynamic` 模板（~55 例）、真实 MainWindow 英文/中文动态文案。Qt 测试清理窗口时显式 `sendPostedEvents(DeferredDelete)` + `processEvents`（避免后续 `theme.apply` 的 `setStyleSheet` 被残留窗口拖慢/卡住）。
- **演示 GIF**：`tools/make_demo_gif.py` 用真实 `SubtitleWindow`（深色主题、1100 px、3 行双语）+ 1280×600 深色渐变画布 + 新图标页眉 + 进度条，逐帧合成 21 帧 6.36 s（683 KB）的 `docs/img/demo_live.gif`；示例字幕取 `tests/smoke_ui.py` 的 LIVE_SAMPLES，不含任何真实用户数据。

### v1.11.0：覆盖原文纯渲染（鼠标穿透）
- **OverlayWindow**：构造时即带 `Qt.WindowType.WindowTransparentForInput | WindowDoesNotAcceptFocus`，并设 `WA_TranslucentBackground / WA_NoSystemBackground / WA_ShowWithoutActivating / WA_TransparentForMouseEvents`、`focusPolicy=NoFocus`。Windows 上扩展样式为 `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_LAYERED`（`WindowTransparentForInput` 由 Qt 设置；实测旧 `WA_TransparentForMouseEvents` 单独使用在顶层窗口不会产生 `WS_EX_TRANSPARENT`）。`set_content()` 不再 `activateWindow()/setFocus()`，不设文字块 mask（`clearMask()`）；右键菜单、Esc 处理、`QMenu` 依赖已删除。`set_click_through(on)` 保留但恒为穿透；`_update_mask()` 只清 mask。新增 `visibilityChanged = Signal(bool)`（showEvent/hideEvent 发）。
- **ScreenPanel cover**：`_render_only` / `set_render_only(on)`；`set_cover(True)` 时调用 `set_render_only(True)`，`setWindowFlag(Qt.WindowType.WindowTransparentForInput, True)`（可见时 `show()` 复现），并在 `_fit_and_place` 的 cover 分支隐藏 `_btn_close`；`set_cover(False)` 恢复 `WindowTransparentForInput=False`、显示关闭按钮，可交互。`WindowDoesNotAcceptFocus` 原本就在初始 flags 中。
- **MainWindow**：`OverlayWindow.visibilityChanged` → `_on_overlay_visibility_changed` 联动新增的 `btn_overlay_hide`（「隐藏覆盖层」：初始隐藏；屏幕翻译页状态行，`btn_panel` 右侧；覆盖层可见时才 `setVisible(True)/setEnabled(True)`，隐藏时再次隐藏——避免出现看不出禁用态的孤立按钮）；`hide_overlay()`：持续覆盖时 `_direct_stop_screen()`（同时清除 overlay），否则 `overlay.clear()`、`_overlay_pending=False`、`screen_status="覆盖层已隐藏"`。`_on_overlay_translate` 仍是重新生成入口；`_on_reader_overlay` 的覆盖层同样纯渲染。`btn_overlay` / `cb_screen_cover` / `cb_continuous` 的 tooltip 明确「纯渲染、鼠标穿透」。
- **测试**：`tests/test_click_through.py` 10 项（`OverlayClickThroughTests` 5：始终 render-only/flags/mask/焦点、visibility 信号、QTest 右键/Esc 不再控制、Windows exstyle、真实鼠标点击穿透 + 焦点验证；`CoverPanelClickThroughTests` 3：cover 切换与恢复、exstyle、真实点击穿透；`MainWindowOverlayButtonTests` 2：隐藏按钮联动、cover 复选框 → render_only）。真实输入用 `SetCursorPos + mouse_event` 并在 finally 还原光标；offscreen（CI `ui-smoke` 设 `QT_QPA_PLATFORM=offscreen`）时 exstyle/真输入 4 项自动 skip，其余 6 项运行。`tests.test_click_through` 已加入 CI `ui-smoke`。

### v1.12.1：实时字幕启动引导页 / 语言提示 / 启动动画完整
- **用户反馈根因**：Win11 实时字幕启动后或点过「设置 → 更改语言」会停在 `SelectionReadyToCaptionTextBlock` + `SpeechModelDropDown` + `ContinueButton` 的语言选择页；不点「继续」不会识别。v1.12.0 的 reader 只读 `CaptionsTextBlock`（此时不存在 → `""`）并最小化窗口，8s 后提示「没有收到…」。
- `LiveCaptionsReader._ensure_captions_ready()`（`start()` 在 `_win`/`_hwnd` 就绪后、`_read_no_raise()`/隐藏前调用，超时 4s，异常不阻塞）：每 0.15s 扫窗口树（`_find_aid`，同 `_find_caption` 的 GetChildren 遍历）：① `DownloadButton` / `CancelInstallButton` / `SettingUpLiveCaptionsTextBlock` / `DownloadProgressText` / `DownloadDeferredTextBlock` / `ExitDownloadDeferredButton` 任一存在 → 抛 `LiveCaptionsError`（中文说明 Win+Ctrl+L → 设置 → 更改语言 → 等下载，或改选本地 ASR；不自动下载/关闭 WLC）；② `ContinueButton` → `GetInvokePattern().Invoke()` 点「继续」，等 0.45s 重扫；③ `ReadyToCaptionTextBlock` → `parse_ready_language(name)` 存在 `reader.language_name` 并返回；④ `CaptionsTextBlock` 非空 → 已出字，返回。
- `parse_ready_language()`：中文 `在\s*(.+?)\s*中显示实时字幕`、英文 `caption(?:s)? in (.+?)(?:[.。]|$)` → "英语(美国)" / "English (United States)"；解析不了 ""。`wlc_language_matches(language_name, source)`：源 ""/auto 或语言名未知 → True（不误报）；`_WLC_SOURCE_HINTS` 支持 en/zh/yue/ja/ko/fr/de/it 的中英日文关键字；其余 source → False（实时字幕无此语言）。`LiveCaptionsReader.stop()` 清空 `language_name`。
- **`LivePipeline`**：`_run_live_captions_body` 在 `reader.start()` 后取 `reader.language_name`；若 `wlc_language_matches` 为 False → `events.status(WLC_LANGUAGE_MISMATCH_STATUS.format(language=...))`（`Windows 实时字幕当前语言为「…」，请确认它与源语言一致（实时字幕设置 → 更改语言）`）。`_read_live_captions_loop(reader, baseline, language="")` 的 8s 无文字提示：有 language → `WLC_NO_TEXT_HINT_LANG_STATUS.format(language=...)`（带当前语言），否则旧提示。下载页 `start()` 抛的 `LiveCaptionsError` 走原有 auto 回退（`WLC_FALLBACK_STATUS(reason=…)` → 本地）或显式报错。新增常量：`WLC_LANGUAGE_MISMATCH_STATUS`、`WLC_NO_TEXT_HINT_LANG_STATUS`。
- **i18n**：510 → 511 条（下载/设置语言错误）+ 2 条动态模板（当前语言不一致、带语言的无文字提示）。`tests.test_live_captions` 新增 7 个假 UIA 树测试（Ready 解析、Continue 自动点击、下载页报错、无提示、parse、matches）；`tests.test_live_captions_pipeline` 新增 1 个（英语 WLC + 日语源 → 提示 & 带语言 hint）；`Events.hint_evt` 改按「没有收到 Windows 实时字幕文字」子串触发。
- **启动动画**：`app/ui/splash.py` `SPLASH_MIN_SHOW_S = 1.7`（= 滑动条 SWEEP_PERIOD_S 一个周期）；`app/main.py` 记 `splash_shown_at`，在 `obj.win.show()` 之前 `while remain>0: app.processEvents(); time.sleep(min(0.02, remain))`（只等事件循环，Splash 定时动画继续；`not splash.isVisible()` 早退；异常只记日志）。保证启动再快也完整播一轮再显示主窗口/淡出 180ms；同时避免主窗口先于 Splash 淡出时盖住它。

### v1.12.0：Windows 11 实时字幕作为默认 ASR（参考 LiveCaptions-Translator）
- **来源**：本地 sherpa-onnx 流式 Zipformer 中文识别差、无标点/大小写；改为默认优先 Win11 自带 Windows Live Captions。参考 SakiRinn/LiveCaptions-Translator：`LiveCaptions.exe` → `LiveCaptionsDesktopWindow` → UIA `CaptionsTextBlock`（`Name` 是滚动全文）；启动后用 `SW_MINIMIZE(6)` + `WS_EX_TOOLWINDOW(0x80)` 隐藏窗口，字幕继续更新；停止清除 TOOLWINDOW 并按启动前状态恢复。不杀进程；若原本已最小化/隐藏则保持。
- **`app/engine/live_captions.py`**（新）：`LiveCaptionsError`、`live_captions_available()`（win32 + build≥22621 + `C:\Windows\System32\LiveCaptions.exe` + `importlib.util.find_spec("uiautomation")`）、`LiveCaptionsReader(start_timeout=15.0, poll_wait_s=0.12)`（`start() -> baseline_text` 启动/复用窗口、读基线、隐藏；`read_text() -> str` 递归 `GetChildren` 找 AutomationId=CaptionsTextBlock 的缓存控件，不阻塞；`stop(restore=True)` 只做 ctypes 恢复；`restore_window()`；`.started/.hwnd`；UIA 初始化 `auto.InitializeUIAutomationInCurrentThread()`，start/read 必须在同一线程）、`LiveCaptionsStream(stable_s=1.2, idle_flush_s=2.4, max_partial_chars=220)`（`reset(initial_text)` / `update(full_text, now) -> [("final", text),...,("partial", text)]`）。
- **断句算法（纯 Python）**：`_normalize` 处理 `\r\n`、多空白、换行→空格、CJK 间去空格；`split_sentences` 按 `。！？…` 与带空白/中文后继的 `.!?` 切句（保留闭引号，避开 3.5 / 2.0 小数）。`LiveCaptionsStream`：`reset(baseline)` 把初始完整句按顺序列为 `_baseline`（逐句消耗；之后同样句子仍可发）；每轮把当前完整句与 baseline/`_emitted`/`_first_seen` 对齐（滚出缓冲的 emitted 会被清理）；**若当前第一句是最近 final / 当前 partial / 基线句子的严格后缀（≥8 字）→ 判为滚动裁头残片丢弃**；新完整句需连续 `stable_s=1.2s` 未变才 `("final", s)`；句子改写 / 断句变化 → 旧 pending key 消失、新 key 重新计时；`idle_flush`：partial 自上次变化起 ≥2.4s 或长度≥220 → `("final", partial)` 并记 `_idle_flushed`，之后 WLC 补标点或续写的完整句只发前缀之后的新增后缀（纯标点则吞掉），partial 显示也只显示后缀；`full_text` 空 → reset（同一句之后可再次发）；同一快照重复调用无事件。
- **`LivePipeline`**：新增可选 `captions=None`（测试注入 fake reader）与类属性 `WLC_STABLE_S=1.2 / WLC_IDLE_FLUSH_S=2.4 / WLC_POLL_S=0.12 / WLC_NO_TEXT_HINT_S=8.0 / WLC_STATS_INTERVAL_S=1.0 / WLC_MAX_READ_ERRORS=8`。`_asr_engine_kind()` / `_resolve_asr_mode()`：local；live_captions；auto（`_asr is None` + `source!="file"` + `live_captions_available()` → live_captions，否则 local；任何显式注入 `self._asr` 视为本地）。`_setup()`：WLC 先 `_validate_live_captions()`（file→`WLC_FILE_ERROR`；显式 live_captions 且不可用→`WLC_UNAVAILABLE_ERROR`）→ 只加载 translator → `_announce_live_captions()`（`WLC_MODE_STATUS` + 忽略的能力提示 + `WLC_STARTED_STATUS`）→ 返回；本地路径抽取为 `_start_local_backend()`（保持原状态顺序）。`start()` 在 WLC 模式只建 `[live-asr, live-mt, live-echo]`、`_run_thread=live-asr`（`start()` 用线程列表快照遍历以支持回退时追加 capture 线程）。`_run_live_captions_body()` 在 worker 线程 `reader.start()` → `LiveCaptionsStream.reset(baseline)` → 每 0.12s `read_text`/`stream.update` → final：`partial("")` + `_submit(seg,text)` + `seg+=1`，一批有 final 后 `_finish_utterance()`；partial：`events.partial(seg,text)`；每 1s stats；8s 无新文字发一次 `WLC_NO_TEXT_HINT_STATUS`；连续读失败 8 次→`LiveCaptionsError`；stop 时 `stream.update(last, now+max(stable,idle)+0.1)` flush tail。WLC 模式 `_apply_punctuation` 跳过、`_mt_loop` 不 `speaker.say`、`_finish_utterance` 空音频（S2TT→本地 refine；S2ST 跳过）。`stop()` join 后 `reader.stop(restore=True)`（worker finally 也调，幂等）。auto 且 `reader.start()` 抛 `LiveCaptionsError` → `WLC_FALLBACK_STATUS`、reader.stop、`_asr_mode="local"`、worker 里 `_start_local_backend()` 并追加 capture 线程后 `_run_loop_body()`；显式 live_captions 不回退（`识别失败：…`）。
- **UI（main_window）**：同传页「语音识别」下拉 `cb_asr`（auto / live_captions / local）插在「目标语言」与「翻译引擎」之间（后续行号 +2）；`lbl_asr_note` 动态提示（实时字幕语言/音频来源/不生效项；不可用/文件/自动回退各有文案；`_asr_wlc_planned` / `_update_asr_note` / `_apply_asr_engine_ui` / `_on_asr_engine_changed`）；WLC 计划时 `cb_tts` / `cb_speech` / `cb_s2st` 置灰（选回本地恢复），`cb_asr` 运行中禁用；`current_live_config` 带 `asr_engine`，`apply_settings`/`_save_settings` 读写；`_direct_start_live` 在 WLC 模式跳过文件/窗口音源校验。i18n `EN_MESSAGES` 492 → 510（新 UI 文案 + WLC 动态状态；`tr_dynamic` 增加 WLC 回退模板）。
- **测试**：`tests/test_live_captions.py`（25，skip 1 真机）：split/真实 109 快照夹具 `tests/data/wlc_demo_snapshots.json`（stable=1.0/1.2/1.4 都只出 3 句正确译文，无重复/残片/假句）、稳定窗口、修订、滚动裁头、idle flush 前后缀、中文、基线、重复、超长、异常输入；`tests/test_live_captions_pipeline.py`（10）：WLC happy path（不加载 ASR/TTS、不起 capture、不 say、同线程 reader、3 线程）、stop flush、无文字提示、模式矩阵、auto+available/不可用/file、显式 file 错、显式不可用、显式启动失败不回退、auto 回退本地（capture 线程加入）、stats/level、punctuation 跳过。CI `test` job 增加这两个模块（纯 numpy 可跑；默认不启 WLC）。真实本机：worker 线程 reader start 1.4s、33 快照/16s、`SIMUL_TEST_WLC=1` roundtrip 0.19s；`LivePipeline` 真实播放 demo_en：4 句识别 + 4 句翻译、0 error。

### 首次使用向导（app/ui/first_run.py）
```python
class FirstRunWizard(QDialog):
    open_models_requested = Signal(); start_live_requested = Signal(); finished_ok = Signal(bool)
    def __init__(parent=None, model_status: dict[str,bool] | None = None, hotkey_lines: list[str] | None = None)
    def current_step(); def go_to(step); def accept(); def skip()
```
- 3 步：① 音源说明（系统声音 / 麦克风 / 音频文件 + 本地隐私）② 模型就绪检查（必需 asr/mt/ocr，可选 mt_fast/tts；缺必需模型时可「去下载模型」）③ 热键速览 + 「开始同传」/「完成」/「跳过引导」。Esc 等同跳过；`finished_ok` 只发一次。

### 工程与发布
- `pyproject.toml`：[tool.ruff] 配置（E9/F 等能在现有代码上通过的规则）；CI `.github/workflows/ci.yml` 三 job：`lint`（ruff）、`test`（只装 numpy 的 unittest 集合）、`ui-smoke`（numpy + PySide6-Essentials，`QT_QPA_PLATFORM=offscreen` 跑 `tests/smoke_ui.py --no-hotkeys --offscreen`）。
- `tools/release.py`：读 `app/config.py` 的 `VERSION` → PyInstaller（`SimulTranslate.spec`）→ 用 `zipfile` 写正斜杠条目、顶层 `SimulTranslate/` 的 `dist/SimulTranslate-vX.Y.Z-win64.zip` → 写出 `<zip>.sha256` → 可选 `gh release create/upload`（`--skip-build` / `--no-publish` / `--dry-run` / `--notes FILE`）。
- `app/update.py`：`ReleaseInfo.sha256` / `sha256_url`；Release 存在同名 `<zip>.sha256` 资产时 `download_asset()` 下载后核对（失败抛错并删除坏包，不删除旧版本），缺失则保持旧行为。
- `SimulTranslate.spec` 的 datas 增加 `LICENSE`、`THIRD_PARTY_NOTICES.md`、`docs/glossary.example.tsv`（供「许可与第三方声明」离线读取）。
- `CHANGELOG.md`、`SECURITY.md`、`.pre-commit-config.yaml`、`.github/ISSUE_TEMPLATE/*`、`.github/pull_request_template.md`、`requirements.lock`。

## 性能与验收（实测见 docs/PERF.md）
- ASR RTF 0.056；MT 单句 p50 405~511 ms；端到端提交→译文平均 338 ms。
- 连续讲话每 1.5~2.5 s 出字幕；全部模型内存约 1.3 GB。

---

## 附录：最终实现与初版契约的差异

1. **切分器**新增局部一致性（local agreement），参数 `min_chunk_chars=10, min_chunk_words=4, cjk_backoff=2`。
2. **Translator.is_ready 语义**：= “模型已加载”；`models_present` 才是“文件存在”。
3. **NLLB 关键实现细节**：源端需手工追加 `</s>`；编码用 `add_special_tokens=False`；只传 token 字符串不传 id；长文本按句切块；`translate_many` 批量 + LRU 缓存。
4. **延迟计时**：`time.monotonic()` 在 Windows 上分辨率约 15.6 ms，会导致同语种路径延迟为 0；已改用 `time.perf_counter()`。
5. **TTS 回环保护**：朗读期间采集线程丢弃音频并在恢复时重置 ASR 流，避免把译文录回形成循环。
6. **DPI**：`ensure_dpi_awareness()` 必须在创建 `QApplication` 之前调用（已放在 `app/main.py` 开头）。
7. **OCR**：`det_limit_type="max"` 避免小区域被放大 3~5 倍；`return_word_box` 在 1.4.4 宽行上会截断行尾，默认关闭。
8. **主窗口**：`MainWindow` 内部已创建字幕窗/悬浮面板并 `bind_controllers()`；`app/main.py` 只负责控制器、热键、自动启动与退出清理。
9. **屏幕翻译**：一次 OCR 的所有行用 `translate_many` 批量翻译；画面哈希不变时跳过 OCR/翻译。
10. **日志/配置**：`%APPDATA%\SimulTranslate\logs\app.log`、`%APPDATA%\SimulTranslate\config.json`。

11. **快速翻译引擎**：新增 app/engine/mt_fast.py（Opus-MT zh↔en，CT2 int8，源端需补 </s>）与 app/engine/mt_hybrid.py 路由（fast/quality + 非中英语言回退 NLLB）。同传与屏幕翻译默认均为 quality（NLLB），可在界面切换 fast（Opus-MT）。
12. **模型单例缓存**：app/engine/model_cache.py 统一管理 ASR/MT/OCR/TTS，同传与屏幕翻译共享实例；启动时后台 preload() 预热。
13. **端点判定**：StreamingASR(endpoint_rule1=1.6, endpoint_rule2=0.7, endpoint_rule3=12.0)，把「说完→出字幕」从 ~1.4s 压到 ~0.8s。
14. **屏幕 OCR 双后端**：纯英文区域优先 Windows OCR（en-US，保留空格，~90ms），中文/混排用 RapidOCR；OcrEngine.last_backend 可查。OCR 结果先按段落合并（垂直相邻 + 水平重叠）再整段翻译，并过滤窗口控件符号等噪声。
15. **UI 引擎选择**：同传页「翻译引擎」默认快速，屏幕页默认高质量；设置随 AppSettings.live_mt_mode / screen_mt_mode 持久化。

16. **GPU**：app/engine/gpu.py 探测 DirectML/CUDA。AMD/Intel 下 OCR 走 DirectML（RapidOCR det_use_dml/rec_use_dml，实测 156→90ms）；CTranslate2/sherpa-onnx 无 AMD 后端，翻译/识别保持 CPU；NVIDIA 平台自动 device=cuda / provider=cuda。SIMULTRANS_GPU=0 可关闭。
17. **屏幕 OCR 自适应**：纯英文区域第一次走 Windows OCR，之后直接走 Windows OCR（稳定后约 12ms/帧），中文/混排走 RapidOCR+DirectML。

18. **面板拖动/位置记忆**：ScreenPanel 普通模式按住拖动、双击复位、右键菜单（v1.11.0 起覆盖模式为纯渲染、鼠标穿透，不可拖，用主窗口「隐藏悬浮面板」或取消勾选退出）；moved/geometryChanged 信号同步到 MainWindow，位置存 ScreenSettings.panel_pos。
19. **避免屏幕翻译「翻译自己」**：普通模式把面板/字幕窗与选区的交集矩形在截图后涂黑（ScreenPipeline.exclude_rects）；覆盖模式在抓图前临时隐藏面板（UI 线程同步抓图，约 50ms）再恢复，OCR 才能读到下面的原文；不会把面板自己的译文再翻译一遍。

20. **字幕窗拖动/缩放**：SubtitleWindow 在关闭点击穿透后可拖动（双击复位、右下角调宽度、Ctrl+滚轮调字号）；位置/宽度/字号存入 SubtitleSettings，position=custom 时按保存坐标摆放。主界面「移动字幕」按钮切换点击穿透。
21. **屏幕面板缩放**：ScreenPanel 右下角拖拽改宽高（manual_size），Ctrl+滚轮调字号；尺寸/位置/字号分别存 ScreenSettings.panel_size / panel_pos / font_size。

22. **句末整句精修**：LivePipeline 按 utterance 累积已提交片段；endpoint 时把整句放入同一 MT 队列（标记 -2），在片段译文之后输出 `refined(utt_id, seg_ids, src, dst, latency)`；UI 用整句译文替换对应片段行/字幕。LiveConfig.refine 可关闭。
23. **界面预设**：config.UI_PRESETS 定义 standard/large/minimal/cinema 四套字号/透明度/宽度/原文开关；设置页切换后写回 AppSettings 并重新应用。
24. **EXE 打包**：SimulTranslate.spec + 打包EXE.bat（PyInstaller onedir），只打包代码与 RapidOCR 模型，识别/翻译模型仍放 %LOCALAPPDATA%。
25. **主题系统（v1.7.2 已重做，见第 36 条）**：app/ui/theme.py 定义 light/dark 两套 `Theme` 调色板，`build_qss(theme)` 生成全局 QSS；`theme.apply(app, key)` 同步模块级大写常量、刷新 QPalette/QSS，并通知 `on_changed` 回调；标题栏 4 个圆点与设置页 `cb_theme` 双向同步，主题存 `AppSettings.theme`。字幕窗/屏幕面板/框选遮罩在回调里重套内联样式。
26. **B站 Index-Translate 在线引擎**：app/engine/mt_bili.py 封装官方 OpenAI 兼容接口；`HybridTranslator` 支持 `bili-2b / bili-9b / bili-35b` 三档（`BILI_MODELS` 映射），失败自动回退本地 NLLB，连续失败冷却 20s；UI 引擎项与底部「MT 在线」胶囊联动。
27. **主窗口视觉重构**：标题栏 Logo/主题点、左侧图标导航、页头 Eyebrow、卡片化分区、2×2 指标格、胶囊模型状态；`_set_theme()` 统一切换并刷新导航图标、表格行前景色与日志。
28. **自动更新**：app/update.py 检查 GitHub Releases（6h 缓存、只认 `-win64.zip`、zip slip 校验、只放行 GitHub 官方域名的 HTTPS 下载）；app/ui/update_manager.py 用后台线程发信号（`_busy` 加锁）；下载完成后生成 `%TEMP%\SimulTranslate-update-*.bat`，等待 EXE 退出→robocopy 覆盖→自动重启。脚本本身是纯 ASCII，五个路径/开关经环境变量 `SIMUL_UPD_*` 传入（命令行里只有脚本名，工作目录为脚本所在目录），中文路径、空格与 `&` 都不会被 cmd 拆开；robocopy 失败（退出码 ≥ 8）时保留临时目录供手动重试。源码模式只提示不替换。
29. **更新配置**：`AppSettings.auto_update` 控制启动检查；`auto_install_update` 控制是否无人值守安装；`MT_MODES` 统一同传/屏幕/命令行/配置校验的引擎取值。
30. **Index-Echo 语音直译**：app/engine/echo.py 走异步任务（POST 上传→GET `/api/echo/result` 轮询）。LivePipeline 在采集线程缓存整句音频，句末交给 S2TT 替换最终字幕；S2ST 在独立线程请求并播放，播放期间暂停采集防回环。英文源/不支持方向自动回退本地精修或跳过。
31. **在线语音配置**：`LiveSettings.speech_engine`（local/s2tt-2b/s2tt-9b）与 `s2st_model`（""/2b/9b）持久化；UI 选择 S2ST 时自动停用本地 TTS。
32. **模型准备状态**：`model_cache` 维护 missing/available/loading/ready/online/error 状态机；`preload()` 更新 MT/ASR，`refresh_states()` 按文件是否存在刷新；主窗口每秒轮询，底部显示「模型 x/5」+ 各模型胶囊，设置页提供详情、重新检测、后台预热。
33. **整页阅读模式**：ScreenPipeline 的段落翻译结果（`TranslatedLine` 列表）传给 `ReaderWindow`，按原文顺序渲染为可滚动文章；支持双语/仅译文、字号、复制、置顶、重新识别。入口是屏幕翻译页「整页翻译（阅读模式）」，使用 `translate_once` 一次性抓取，不与周期面板冲突。
34. **沉浸式覆盖层**：`OverlayWindow` 拿到选区 + `TranslatedLine.box` + `ScreenPipeline.last_image`，在每个段落框处采样背景色、绘制同色块和自适应字号译文；窗口无边框置顶。只覆盖文字块，保留页面其它内容。（v1.11.0 起改为纯渲染、鼠标穿透，不再接右键/Esc，见 v1.11.0 小节）
35. **持续覆盖**：屏幕翻译页「持续覆盖（随屏幕刷新）」复用周期 `ScreenPipeline`，每条 `lines` 信号更新 `OverlayWindow`；覆盖层纯渲染、鼠标穿透（v1.11.0 起真正设置 `WS_EX_TRANSPARENT` + `WS_EX_NOACTIVATE`；旧版仅 WA 属性在顶层窗口不生效），`SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` 将自己从截图排除，页面可滚动且不会翻译自己。
36. **Fluent 界面重做**：`theme.py` 改为 Windows 11 Fluent 令牌（`#F3F3F3`/`#202020` 底色、白色/`#2C2C2C` 卡片、单一强调色 `#0067C0`/`#60CDFF`），字号走 px 阶梯（13 / 14 / 22 / 26），QSS 只写结构与颜色；`theme.apply(app, "system" | "light" | "dark")` 支持跟随系统（读注册表 `AppsUseLightTheme`）。`win_effects.py` 用 ctypes 调 DWM：`DWMWA_USE_IMMERSIVE_DARK_MODE` 深色标题栏、`DWMWA_WINDOW_CORNER_PREFERENCE` 圆角，Mica 接口保留但默认关闭（壁纸细节会透过半透明导航）。标题栏改为 48px 自定义栏（图标按钮 + 主题菜单 + 最小化/最大化/关闭），`_ThemeDot` 四色圆点已删除。
37. **窗口拖动**：`QScrollArea` 会吃掉鼠标按下事件，导致正文/卡片/页面空白处拖不动窗口。`app/ui/drag.py` 的 `DragArea` 事件过滤器装在各页 `viewport()` 上，只在落点不是按钮/输入框/表格/可选中文字时接管，移动超过 4px 才 `move()`，松开时回调保存面板位置。主窗三页 + 阅读窗 + 屏幕面板都装了。
38. **模型页**：侧栏新增「模型」页（第 3 个 tab）。`app/engine/model_download.py` 定义 `MODEL_SPECS`（asr/mt/mt_fast/tts/ocr）并实现下载（GitHub Releases + HuggingFace/hf-mirror、`.part` 断点续传、tar.bz2 解压、大小校验、取消）。`app/ui/model_downloader.py` 用线程 + 信号把进度送回 UI；页面每行显示状态徽标、体积、行内 `QProgressBar` 与下载按钮，顶部可「下载全部缺失」。状态每秒由 `model_cache` 刷新。
39. **更新提示**：`_on_update_available` 同时弹置顶 `QMessageBox`（立即更新 / 稍后 / 忽略此版本）与内容区顶部常驻 `#UpdateBanner`；忽略的版本写入 `AppSettings.skipped_version`，之后自动检查不再提示（手动检查仍会提示）。运行期每 4 小时复查一次。
40. **应用图标**：`assets/app.ico`（多尺寸 16~256，蓝底白「译」），PyInstaller `EXE(icon=...)` 写入 exe 资源，运行时 `qapp.setWindowIcon()` 从 `_MEIPASS/assets` 读取。
41. **模型目录可切换**：`AppSettings.models_dir` 持久化；`app.config.set_models_dir()` 更新 `MODELS_DIR/ASR_DIR/MT_DIR/TTS_DIR/FAST_MT_DIRS` 并写回 `SIMULTRANS_MODELS`，启动时在加载任何引擎前调用。模型页「更改目录…」校验纯 ASCII 与可写性，可选把现有模型 `shutil.move` 过去（QProgressDialog 逐项进度），切换后 `model_cache.refresh_states()` 并提示重启生效。`mt_fast` 改为运行时读 `config.MODELS_DIR`。
42. **多线下载**：`model_download._download_multipart()` 先用 `Range: bytes=0-0` 探测总大小与 206 支持，再按 4MB/块切成 N 段（最多线程数），每段独立写 `partNN` 文件、各自断点续传，全部完成后顺序合并为最终文件；进度按聚合字节回调。服务器不支持 Range、文件 < 4MB 或已有单线 `.part` 时自动退回单线程。线程数在模型页可选（1~12，默认 6），存 `AppSettings.download_threads`。

43. **无边框窗口缩放**：`MainWindow` 给原生 HWND 挂 `WNDPROC`（`SetWindowLongPtrW`），在 `WM_NCHITTEST` 里对四边/四角 6px 范围返回 `HTLEFT`…`HTBOTTOMRIGHT`，之前只有状态栏的 `QSizeGrip` 能拖。退出时在 `closeEvent` 里换回原窗口过程；非 Windows 或挂钩失败时静默退回 `QSizeGrip`。
44. **运行中改配置**：同传页的源/目标语言、「句末整句精修」和屏幕页的间隔、目标语言在运行中可改，改完通过 `update_config()` 原地替换管线 cfg（下一段/下一轮生效），不必停止再开始；音源、设备、引擎等需要重建管线/翻译器的选项仍然只在启动前可改。
45. **表格与日志**：结果表行高用 `ResizeToContents`（固定 32px 会把换行后的长句裁掉下半截），表头与单元格统一左对齐，空表占位提示铺满 viewport；日志面板改为卡片（标题 + 关闭按钮），左右与当前页卡片对齐，出现纵向滚动条时同步让出右边距。
46. **字幕窗高度**：每条字幕的标签高度按实际文本区宽度显式定死（`heightForWidth`），窗口高度由这些高度累加得到，再在布局结算后自检一次是否仍有标签被压矮（只量已经按目标宽度排好版的标签，布局未结算时不会把窗口撑到几倍高）；空闲淡出动画被新内容打断时立即停止并恢复不透明度，不会出现「有字但整窗透明」。
47. **字幕按墨迹居中**：字幕行用 `_CenterLabel`，逐行按墨迹的左右缘居中，而不是按字宽（advance）居中——行尾的全角句号/逗号只占左半格，按 advance 居中时中文行会比同一窗口里的英文行偏左约半个字。
48. **控件自绘**：下拉箭头、数字框上下箭头、标题栏的最小化/最大化/还原/关闭/主题图标都在 `paintEvent` 里用 `QPainter` 画。QSS 的 `::up-arrow` 图片在 Windows 原生样式下不渲染（框角只剩半截默认三角），用字体字形的标题栏按钮笔画粗细也不一致。
49. **悬浮面板高度**：`_natural_height()` 的表头高度取整行的 `sizeHint`（关闭按钮在 QSS 里固定 30px），不是标题文字的高度；少算的这 8px 会让滚动区比内容矮一截，最后一行被面板下边缘切掉。
50. **状态行**：圆点 + `_StatusLabel`（单行，放不下右侧省略，完整内容进 tooltip）放进同一个内层布局整体垂直居中；同一行的「显示悬浮面板」按钮比文字高也不会把圆点和文字上下拉开。

51. **窗口捕捉（v1.8.0）**：屏幕页「捕捉窗口」下拉 + 刷新；选择后写 `ScreenSettings.window_hwnd/window_title` 并以 `update_config` 即时生效（`_push_screen_config`），`regionChanged` 回传客户区并走 `set_region(quiet=True)` 同步面板/覆盖层/`_region`；框选或应用区域预设会调用 `_clear_window_mode()`。`window_rect(include_frame=True)` 与 `capture_window(include_frame=True)` 按 DWM 扩展边框对齐；窗口关闭/最小化只发中文 status，不报 error。
52. **音频电平 + 静音暂停**：`LivePipeline` 每块算 RMS dBFS（-60..0 → 0..1，平滑后 ≤12Hz 发 `events.level`，停止时补发 0）；`_SilenceGate` 连续 6s 低于 0.003（≈-50.5dBFS）→ flush/提交收尾 + reset 流 + 停喂 ASR + status「静音中，已暂停识别（省 CPU）」；RMS≥0.01 时 reset 并恢复 +「检测到声音，恢复识别」。常量 `SILENCE_RMS_THRESHOLD / SILENCE_RESUME_RMS / SILENCE_PAUSE_S` 可 patch；`LiveConfig.pause_on_silence=False` 完全保持旧行为；运行中关闭立即恢复。同传页新增 `_LevelMeter`（0.88 以上琥珀色）。
53. **整句补标点**：`LivePipeline._submit` 在 strip 后按 `cfg.punctuation` 调 `restore_punctuation(text, cfg.src_lang)`；committed / MT 输入 / 精修整句 / S2TT 一致，partial 不改；异常或空结果回退原文。`update_config` 替换 cfg 后下一句生效。
54. **术语表**：`HybridTranslator` 出口统一 `apply_glossary(dst, tgt)`（bili / fast / 退化重译 / NLLB / 逐条回退各路径只在最终列表上应用一次，退化分支改走 `_translate_raw` 防二次替换）；模块缺失时退化为恒等。设置页新卡「识别、术语与记录」：启用、路径、浏览、状态文字（`ChipOk`/`Hint`），`apply_settings` 与 `_save_settings` 都会调用 `glossary.configure`。
55. **会话历史 / 导出**：`SessionStore` 原子 JSON、损坏容忍；`exporters` 的 SRT/TXT/MD/JSON 统一走 `export_transcript(path, entries, fmt, kind=...)`。主窗口在标题行嵌「导出 ▾ / 复制 / 历史…」（`_make_list_tools` 作为 `_make_card(header_tools=...)`），不额外占表格高度；`_HistoryDialog` 左侧列表右侧预览，支持导出/删除/打开目录。
56. **快捷键冲突提醒**：`_build_warn_banner()`（`#WarnBanner` 警示色）+ `_failed_hotkey_actions()`（读 `hotkeys.describe()` 中 ok=False 的项）；`on_hotkeys_ready()` / `_update_hotkey_status()` 刷新；`hotkey_banner_dismissed` 持久化，用户改键/重新注册时重置；「去设置改键」跳转并聚焦第一个未注册动作的输入框。
57. **设置页新增**：外观卡「减少界面动画」；「识别、术语与记录」卡（标点、静音暂停、术语表、历史开关与保留份数）；关于卡「许可与第三方声明」「导出诊断信息」「首次使用向导」。`_show_licenses` 读 `_MEIPASS`（frozen）或仓库根的 `LICENSE` + `THIRD_PARTY_NOTICES.md`。
58. **托盘菜单**：显示主窗口、开始/停止同传、开始/停止屏幕翻译、显示/隐藏字幕、显示/隐藏悬浮面板、屏幕翻译一次、退出。
59. **主题无障碍**：QSS 增补 `QPushButton:focus` / `#GhostBtn:focus` 等焦点环、`#WarnBanner`；标题栏 `_WinBtn` 与 `_LevelMeter` 设 `setAccessibleName`。
60. **区域预设**：屏幕页 combo + 「保存当前」「删除」；预设存 `AppSettings.region_presets`（`{name, region}`），选择即 `set_region(auto_start=True)` 并清窗口模式；保存/删除即写配置。
61. **OcrEngine 语言**：`windows_lang` 支持 auto/off/已安装标签；`_windows_any_text(lang)` 对非英文标签放开任意文本，[`_windows_covers_rapid`] 保留字母覆盖规则；`model_cache.get_ocr` 按语言换单例（关旧引擎再建）。UI「OCR 语言」下拉由 `installed_ocr_languages()` 动态填充（本机为 en-US / ja / zh-Hans-CN），下次 `start()` 生效。
62. **单实例/日志/诊断/首次向导/工程**：见上文「运行时、诊断与发布（v1.8.0）」；`--diagnostics`、`--offscreen` 与 `SIMULTRANS_ALLOW_MULTI` 的行为均在其中。

63. **窗口声音（v1.9.0）**：`WindowAudioSource` 以 `proc-tap` 的 WASAPI 进程回环为主，失败回退 `pycaw` 端点 → 默认 loopback；`LivePipeline._make_source` 处理 `cfg.source == "window"`；`create_source` 关键字扩展 `audio_window_hwnd/pid/title`；启动状态在 `fallback_note` 非空时追加说明。
64. **静音门控修复（v1.9.0）**：恢复阈值 0.004 + 相对阈值 1.33、连续 2 块确认、恢复后 3s 保护期、候选块补喂；`NO_SOUND_HINT_S=8.0` 无声音提示（窗口/系统两版文案）。实测安静音乐每 100ms 块 RMS 0.0022–0.0044，旧阈值 0.01 永远不恢复；新阈值 0.004 可恢复。
65. **主题（v1.9.0）**：14 项 `THEME_CHOICES`（system/light/dark + shiliu/ziluolan/dongfang/zhuqing/ehuang/indigo/dai/yaqing/songhua + contrast_light/contrast_dark）；`theme.apply` 白名单改为任意 `THEMES` 成员；`HIGH_CONTRAST_KEYS`；`_high_contrast_qss` 实色描边覆盖；`Theme.grad_from/grad_to/card` 字段；`ALLOWED_THEMES` 同步。`docs/theme-gallery.md` 记录配色与对比度；`tests/test_theme_palettes.py` 19 项。
66. **更新后显示日志 / 通道（v1.9.0）**：`app/whats_new.py`、`check_for_update(channel=)`、`version_key` 预发布排序、缓存带 channel、`download_asset(reuse_verified=)`、`install_update(download_cache_dir=)`；`MainWindow.maybe_show_whats_new()`（`QTextBrowser.setMarkdown` 显示 `_show_update_notes`）、`_start_update_install` 记录 pending、`settings.update_channel` 下拉、`_show_changelog` 看随包 CHANGELOG（已加入 spec datas）。`tests/test_update.py` 52 项。
67. **Splash / 图标 / 语言 / 安装器（v1.9.0）**：见上文对应小节；`app/main.py` 启动顺序改为 QApplication → 预套主题 → Splash → 单实例/Application → win.show → finish_with；`--offscreen` 不显示 Splash、不调度更新日志；图标/标题栏/托盘用新资产。
68. **增量更新（v1.10.0）**：`app/update.py` 补丁资产识别 + `install_update` 补丁优先/失败回退；`app/update_patch.py` 清单校验与删除列表；`tools/make_patch.py` 生成 `SimulTranslate-vX-from-vY-patch.zip`。`ReleaseInfo` 新字段 `patch_name/patch_url/patch_size/patch_sha256_url/patch_sha256/patch_from_version/patch_to_version`（默认空）。旧客户端（≤1.9.0）不识别补丁，仍走完整包；从含本代码的 v1.10.0 起的下一次更新自动增量。`tests/test_update.py` 70 项。
69. **语言默认跟随系统 + 动态英文（v1.10.0）**：`app/i18n.py` `LANGUAGES=[system,zh,en]`、`DEFAULT_LANGUAGE="system"`、`system_language()`、`normalize_language("system")`、`tr_dynamic()`；`EN_MESSAGES` 492 条 + 42 模板；`MainWindow._tr_dynamic()` 84 处调用（状态/按钮/标题/chip/更新/热键/延迟等）；`tests/test_i18n.py` 49 项。`tests/smoke_ui.py` 固定 `settings.language="zh"`。
70. **自签名与演示 GIF（v1.10.0）**：自签名证书 RSA3072/SHA256（`CN=Linxi2134 SimulTranslate (self-signed)`），PFX/口令在本机 `%LOCALAPPDATA%\SimulTranslate-signing\`（不入库），公钥 `.cer` 随 Release；`release.py::_find_signtool()` 搜 Windows Kits；已签 exe/setup.exe 并带 RFC3161 时间戳。`tools/make_demo_gif.py` 生成 `docs/img/demo_live.gif`（1280×600、21 帧、6.36s、683 KB），用真实 SubtitleWindow + 示例字幕。

71. **覆盖原文纯渲染（v1.11.0）**：`OverlayWindow` 恒为 `WindowTransparentForInput | WindowDoesNotAcceptFocus`（`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_LAYERED`），去掉 mask / 右键 / Esc / 抢焦点；`ScreenPanel.set_render_only()` 让「面板覆盖原文」同样鼠标穿透（退出 cover 恢复）；主窗口新增 `btn_overlay_hide` / `hide_overlay()` 与 `OverlayWindow.visibilityChanged` 联动；`tests/test_click_through.py` 10 项含真实鼠标穿透验证。

72. **Windows 实时字幕默认 ASR（v1.12.0）**：`app/engine/live_captions.py`（`LiveCaptionsReader` UIA 读 CaptionsTextBlock / 隐藏恢复；`LiveCaptionsStream` 滚动全文稳定断句）→ `LivePipeline` `asr_engine auto/live_captions/local`（WLC 只起 asr/mt/echo 线程，不加载本地 ASR/TTS，auto 失败回退本地）→ 同传页 `cb_asr` 下拉 + 提示；新依赖 `uiautomation`（Apache-2.0，Windows only）；测试 `tests/test_live_captions.py` + `tests/test_live_captions_pipeline.py`。

73. **实时字幕引导页 / 语言提示 / 启动动画（v1.12.1）**：`LiveCaptionsReader._ensure_captions_ready()` 自动点语言选择页的 ContinueButton；下载/设置语言页抛 LiveCaptionsError（auto 回退本地，显式报错）；`parse_ready_language()`/`wlc_language_matches()` 解析并比较实时字幕当前语言 → `LivePipeline` 状态提示实际语言、无文字提示带语言名；`app/ui/splash.py` `SPLASH_MIN_SHOW_S=1.7` + `app/main.py` 显示主窗口前等够一个动画周期。测试：`tests.test_live_captions` +7、`tests.test_live_captions_pipeline` +1；i18n 511。
