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
app/engine/ocr.py       OCR
app/engine/screen.py    截图/区域
app/engine/live_pipeline.py    同传流水线
app/engine/screen_pipeline.py  屏幕翻译流水线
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
app/ui/model_downloader.py 模型下载的 Qt 线程封装
app/engine/model_download.py 模型下载/解压/校验（带进度与断点续传）
tools/fetch_models.py   模型下载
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
```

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

## UI 接口（Qt）

### app/controllers/live_controller.py
```python
class LiveController(QObject):
    partial = Signal(int, str)
    committed = Signal(int, str)
    translated = Signal(int, str, str, float)   # seg_id, 原文, 译文, 延迟秒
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
    def start(self, cfg: ScreenConfig); def stop()
    def translate_once(self, region: ScreenRegion | None = None)
    def update_region(self, region); def set_interval(self, s)
    def update_config(self, cfg: ScreenConfig)  # 运行中原地换 cfg：region/interval_s/src/tgt 下一轮生效；mt_mode 下次 start() 才生效
```
- 两个控制器都保证「同一时刻只有一个管线在跑」：`start()` 用代次 + 锁识别被取代的启动线程并补停孤儿管线；`stop()` 之后 watcher 线程把 UI 归位（音频播完 / 采集失败 / 区域失效时也会自动回到「已停止」）。
- 屏幕控制器：周期循环在跑时 `translate_once()` 只调用 `ScreenPipeline.request_refresh()`（不并发再跑一遍）；单次翻译之后管线保留（复用已加载模型），下次 `start()` 重启循环。
### app/ui/*
- `MainWindow(live_controller, screen_controller, settings)`：主控制面板（四套主题）；内部创建字幕窗/悬浮面板并 `bind_controllers()`；信号 `start_live/stop_live/select_region/start_screen/stop_screen`；`bind_hotkeys(hotkeys)`；`set_model_status()`、`log()`、`set_region()`（默认自动开始屏幕翻译）。
- `SubtitleWindow`：`set_partial/add_line/clear/apply_style/toggle/show_/hide_/set_click_through`；无边框、置顶、点击穿透、双语、空闲淡出。
- `ScreenPanel`：`set_lines/show_at_region/set_cover/set_style/close_panel`。
- `RegionPicker`：`start()`，信号 `selected(ScreenRegion)` / `cancelled`。
- `Hotkeys`：`register(hwnd)` / `reload(mapping)`，信号 `toggle_live/select_region/screen_once/toggle_subtitle/toggle_panel/quit`。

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

18. **面板拖动/位置记忆**：ScreenPanel 支持普通/覆盖两种模式按住拖动、双击复位、右键菜单；moved/geometryChanged 信号同步到 MainWindow，位置存 ScreenSettings.panel_pos。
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
34. **沉浸式覆盖层**：`OverlayWindow` 拿到选区 + `TranslatedLine.box` + `ScreenPipeline.last_image`，在每个段落框处采样背景色、绘制同色块和自适应字号译文；窗口无边框置顶，右键刷新/隐藏、Esc 关闭。只覆盖文字块，保留页面其它内容。
35. **持续覆盖**：屏幕翻译页「持续覆盖（随屏幕刷新）」复用周期 `ScreenPipeline`，每条 `lines` 信号更新 `OverlayWindow`；覆盖层 `WA_TransparentForMouseEvents` 鼠标穿透，`SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` 将自己从截图排除，页面可滚动且不会翻译自己。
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
