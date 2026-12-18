# 同传小译 SimulTranslate

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![CI](https://github.com/Linxi2134/simultranslate/actions/workflows/ci.yml/badge.svg)](https://github.com/Linxi2134/simultranslate/actions/workflows/ci.yml)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D4.svg)](#系统要求)
[![Python](https://img.shields.io/badge/python-3.10--3.12-3776AB.svg)](#安装与启动)

> 纯本地、CPU 推理的 Windows 桌面软件：**实时同声传译** + **屏幕小范围翻译**，全部使用 0.xB 级小模型，无需联网、无独显也能跑。界面按 Windows 11 Fluent 设计语言重做，默认跟随系统浅色/深色，可选 B站 Index-Translate 在线高精度引擎。

GitHub: <https://github.com/Linxi2134/simultranslate>

![主界面](docs/img/main.png)

## 功能

### 1. 实时同声传译
- 采集 **系统声音**（WASAPI loopback，会议 / 视频 / 网课都能译）或 **麦克风**
- **语音识别（默认自动，Win11 优先 Windows 实时字幕）**：Win11 22H2+ 用系统自带的 **Windows 实时字幕**（Windows Live Captions）——准确率高、带标点与大小写、可离线；系统不可用或选择「本地流式 ASR」时用 sherpa-onnx Zipformer（中英双语，RTF≈0.06，可配合窗口声音/音频文件）。同传页「语音识别」可切换
- 局部一致性增量切分：连续讲话每 1.5~2.5 秒提交一段并立即翻译
- **五种翻译引擎可切换**：默认 NLLB-600M（片段约 0.3s/句，全离线）；低配机器可选 Opus-MT（40~70ms/句，省 CPU）；也可选 **B站 Index-Translate 在线接口**——2B（快）/ 9B（均衡）/ 35B-A3B（预览），中文表达与整句质量更好，需联网
- **句末整句精修**：边说边出片段字幕，停顿后自动用完整句子重译并替换，明显减少「半句直译」错误；可在同传页关闭
- **输入电平条 + 静音自动暂停**：同传页实时显示采集电平（-60 dBFS ~ 0 dBFS）；连续静音约 6 秒自动暂停识别以省 CPU，检测到声音自动恢复并重新断句；恢复阈值约 -48 dBFS 连续 2 块确认（低音量 / 安静语音也能恢复），恢复后 3 秒内不重复暂停；可在设置页关闭。运行 8 秒仍没有任何声音时会提示检查播放设备（系统声音）或所选窗口（窗口声音）
- **窗口声音（按窗口抓取音频）**：同传页「音源」可选「窗口声音」，在下拉里挑一个窗口（标题 + 进程，可刷新）→ 用 WASAPI 进程回环只抓该窗口所在进程的声音（浏览器 / 播放器 / 会议软件）；不支持进程回环时自动回退到该软件正在播放的扬声器端点，再回退默认扬声器，状态栏会写明回退原因。比「系统声音」更不容易抓错设备，也避免把其它软件的声音混进来；旧的「系统声音 / 麦克风 / 音频文件」保持可用
- **整句自动补标点**：流式识别本身不输出标点，最终整句会自动补上逗号 / 句号 / 问号，英文句首自动大写；片段字幕保持原样，已有标点不会重复；可在设置页关闭
- 屏幕底部悬浮**双语字幕**：原文灰色、译文高亮；点击穿透、始终置顶、空闲淡出
- 可选 **语音朗读**（MeloTTS 中英混读）
- 支持 中/英/日/韩/法/德/西/俄/葡/意/阿/粤/越/泰/印尼 等 16+ 语言（非中英方向自动用 NLLB）

![同传字幕](docs/img/live_translate.png)

![实时字幕演示（GIF）](docs/img/demo_live.gif)

### 2. 屏幕小范围翻译
- 快捷键框选任意屏幕区域（视频字幕、PDF、游戏、软件界面）
- **捕捉指定窗口**：「捕捉窗口」下拉选择任意已打开的窗口（显示标题与进程），持续捕捉该窗口的客户区，窗口移动 / 缩放自动跟随；PrintWindow 取图，字幕窗 / 面板遮挡不会影响识别；窗口最小化或关闭会给出状态提示
- 截图 → OCR → **按段落合并后翻译** → 悬浮面板贴边显示，默认 1 秒刷新
- **英文区域走 Windows 自带 OCR**：保留单词空格（RapidOCR 会吞空格），约 90~100ms；中文/混排自动用 RapidOCR
- **OCR 语言可选**：自动 / 仅 RapidOCR（中英混合）/ 已安装的 Windows OCR 语言（如 en-US、ja、zh-Hans-CN）；显式选择非英文语言时 Windows OCR 可处理任意文本，下次开始生效
- **区域预设**：把当前选区保存为命名预设，随时一键切换；重新框选或应用预设会自动退出窗口捕捉模式
- 默认使用 NLLB 高质量引擎，译文更准确；也可切到快速引擎降低 CPU 占用
- **整页阅读模式**：框选文章后一键抓取，按段落翻译成可滚动文章（仅译文/双语、调字号、复制、置顶、重新识别），比悬浮面板更适合长文
- **沉浸式覆盖层**：译文按 OCR 段落直接画在原文位置，只遮住文字块，页面图片/留白/其它控件仍可见；**纯渲染、鼠标穿透**（点击/滚动仍作用于原窗口）；隐藏/刷新用主窗口「隐藏覆盖层」/ 再点一次「覆盖原文」
- **持续覆盖**：勾选后按刷新间隔自动 OCR + 翻译 + 更新覆盖层；覆盖层纯显示、鼠标穿透（点击/滚动仍作用于原窗口）
- **面板覆盖模式**：整个选区一块不透明面板只显示译文，适合视频字幕；覆盖时同样是纯渲染层（鼠标穿透），用主窗口「隐藏悬浮面板」或取消勾选退出
- 原文/译文对照、字号/透明度可调、区域记忆
- **面板可拖动**（普通模式按住拖动、双击复位、右键菜单），位置自动记住；覆盖模式为纯渲染不拖动
- 面板/字幕压到选区上时会自动避让，不会把译文再翻译一遍

![屏幕翻译](docs/img/screen_translate.png)

### 3. 其它
- 全局热键：`Ctrl+Alt+S` 框选、`Ctrl+Alt+T` 立即翻译、`Ctrl+Alt+H` 字幕开关、`Ctrl+Alt+L` 同传开始/停止、`Ctrl+Alt+P` 面板开关、`Ctrl+Alt+Q` 退出
- **热键冲突提示**：启动或重新注册热键后若有组合键被占用，内容区顶部出现提醒条，列出未注册项并可一键跳到「设置 → 热键」改键
- **术语表**：支持 TSV / CSV / JSON，翻译完成后对译文按最长源词优先、单遍替换（可选第 3 列按目标语言过滤），如 `AI → 人工智能`；设置页「识别、术语与记录」启用并选择文件，示例见 `docs/glossary.example.tsv`；对同传与屏幕翻译同时生效
- **会话历史与导出**：同传 / 屏幕翻译的记录可导出 **SRT / TXT / Markdown / JSON** 或一键复制全部；会话结束后按设置自动保存历史（`%APPDATA%\SimulTranslate\history`，可设最多保留份数），「历史…」对话框可预览、导出、删除；导出、复制、历史入口在「最近字幕」「最近 OCR 结果」标题行右侧
- **首次使用向导**：首次启动三步引导——音源说明 → 模型就绪检查（可点「去下载模型」）→ 热键速览并可「开始同传」；跳过或完成后不再自动弹出，设置页「关于与更新 → 首次使用向导」可重看
- **单实例**：重复启动 EXE 时会唤起已运行的主窗口后退出；设 `SIMULTRANS_ALLOW_MULTI=1` 可临时多开（`--offscreen` 自检也不受限制）
- **日志轮转 + 诊断导出**：`app.log` 约 5 MB × 5 份自动轮转；「设置 → 关于与更新 → 导出诊断信息」生成 zip（版本、系统、Python/Qt、模型状态、GPU、磁盘、日志尾部，用户名路径脱敏，不含字幕/录音），也可命令行 `--diagnostics`
- **托盘菜单**：开始/停止同传、开始/停止屏幕翻译、屏幕翻译一次、显示/隐藏字幕与悬浮面板、显示主窗口、退出
- **减少界面动画**：设置页可关闭字幕窗空闲淡出动画，字幕到点直接隐藏（远程桌面 / 对动效敏感时使用）
- **键盘可达性**：Tab 焦点环（按钮 / 输入控件可见）、标题栏自绘按钮与输入电平条提供可访问名称
- **更新后显示更新日志**：更新并重启后首次启动弹出「更新内容 · vX」对话框（Markdown 排版）；同一版本只显示一次；设置页「查看更新日志」随时可看；全新安装首轮不弹
- **更新通道**：设置页可选「稳定版（推荐）/ 测试版（含预发布）」；stable 只提示正式版，beta 也接受预发布版（语义版本排序）
- **启动加载动画**：启动时先显示主题色 Splash（图标、版本、呼吸声波、不定进度条与状态行），主窗口就绪后淡出；`--offscreen` 不显示
- **英文界面（实验性）**：设置页「界面语言」默认 **跟随系统**（Windows 界面语言为英文 → English，其余 → 中文），也可手动选 中文 / English（重启生效）；451→492 条静态文案 + 42 条动态模板，运行时状态、按钮、模型 chip、更新/热键/延迟等也会随语言切换；日志、识别文本/设备名与少量弹窗仍为中文
- **安装程序**：Release 提供 `SimulTranslate-vX.Y.Z-setup.exe`（Inno Setup，每用户安装、可选桌面快捷方式、带卸载项，不含模型）；也可继续用绿色 zip
- 主窗口：模型准备状态、运行时长、已翻译句数、平均延迟、RTF、字幕表、日志、GPU 状态
- **界面**：Windows 11 Fluent 风格，Segoe UI Variable 字体、4px 栅格、浅色/深色/跟随系统三档；标题栏、导航、卡片、表格、复选框全部重做，主窗口、字幕窗、屏幕面板、阅读窗、覆盖层、框选遮罩共用一套设计语言
- **本地模型准备状态**：底部「模型 x/5」总览 + ASR/MT/快译/OCR/TTS 胶囊（已下载/加载中/就绪/缺失/在线）；设置页可看详情、重新检测、后台预热
- **模型页**：ASR / NLLB / Opus-MT / TTS / OCR 逐个显示当前状态（未下载 / 下载中 xx% / 已下载 / 已加载 / 在线 / 随程序提供）与磁盘占用，可直接在应用内下载，带实时进度条、断点续传与取消
- **自动更新**：发现新版本时弹窗提示（置顶）+ 内容区顶部常驻提示条，可「立即更新 / 稍后 / 忽略此版本」，忽略的版本不再打扰；可勾选「发现新版本后自动下载并安装」实现无人值守更新
- **B站语音译文字**：可选 S2TT-2B/9B，句末把整句音频发给 Index-Echo，最终字幕用语音直译结果替换；S2ST-2B/9B 可把整句语音译成目标语语音（保留音色）
- **界面预设**：设置页可一键切换「标准 / 大字幕 / 极简 / 影院」，调整字幕与面板字号、透明度、宽度
- 启动时后台预热模型，第一次点「开始」几乎无等待
- 配置持久化（`%APPDATA%\SimulTranslate\config.json`），最小化到托盘
- 默认全部离线、模型本地、无隐私上传；只有手动选择「B站 Index-Translate」在线引擎时才会把文本发到网络

![字幕窗](docs/img/subtitle.png)

### 界面

按 **Windows 11 Fluent** 设计语言重做（v1.7.2）。不是换配色，是整套视觉系统：

- **字体**：西文 Segoe UI Variable（Text / Display），中文微软雅黑 UI；标题 26px、正文 13px、说明 12px
- **配色**：浅色 `#F3F3F3` 底 + 白色卡片，深色 `#202020` 底 + `#2C2C2C` 卡片；单一强调色 `#0067C0`（深色 `#60CDFF`），只在主操作出现
- **控件**：4px 圆角、1px 描边、底边加深的 Fluent 按钮；输入框聚焦时下边框变强调色；复选框为实心强调色方块 + 白色勾
- **布局**：统一 4px 栅格，标签列固定宽度，一屏只有一个主按钮；去掉卡片套卡片的边框，改用底色分层
- **原生**：Win11 圆角窗口 + 深色标题栏（DWM），标题栏自带最小化/最大化/关闭

主题共 **14 档**：**跟随系统 / 浅色 / 深色**，9 套国风配色（石榴裙·暖纸、雪青·紫罗兰、浅云·东方既白、竹青·新绿、鹅黄·春晓、靛青·月白、黛色·墨紫、鸦青·琥珀、松花·墨绿），以及 **高对比度·亮 / 高对比度·暗**。标题栏右侧「◐」按钮或「设置 → 外观 → 界面主题」下拉即点即换，所有窗口一起换肤；配色来源与对比度见 [docs/theme-gallery.md](docs/theme-gallery.md)。

| 主题 | 适用场景 |
|---|---|
| 跟随系统（默认） | 跟随 Windows 的应用主题，白天夜晚自动一致 |
| 浅色 | 白天办公、明亮环境，和系统设置页同一套观感 |
| 深色 | 夜间、全屏看视频/会议，不刺眼 |
| 国风配色 | 喜欢传统色（石榴红、雪青紫、竹青绿…）的暖纸/墨色界面；9 套可选 |
| 高对比度 | 强光、低视力或远程桌面：纯白/纯黑底、实线描边、正文对比 21:1 |

![浅色主题](docs/img/theme_light.png)

![深色主题](docs/img/theme_dark.png)

### 在线高精度引擎（可选）

翻译引擎下拉里有三个 B站 Index-Translate 选项，走官方免费 OpenAI 兼容接口（2026-09 开源，Apache-2.0）：

| 选项 | 模型 | 实测单句 | 适合场景 |
|---|---|---|---|
| 在线·快 | Index-Translate-2B | **约 0.2~0.4s** | 同传片段、低延迟优先 |
| 在线·均衡 | Index-Translate-9B | **约 0.4~0.7s** | 默认在线档，表达更完整 |
| 在线·预览 | Index-Translate-35B-A3B | **约 0.8~1.2s** | 屏幕翻译/整句精修，质量优先 |

- 中文表达、整句连贯性、社区用语明显好于 NLLB-600M
- **需要联网**：只发送待翻译文本，不发送音频/截图；断网或接口异常会自动回退本地 NLLB（连续失败后冷却 20 秒，避免每句都等超时）
- 默认不启用，介意的用户保持「高质量：NLLB」即可全离线
- 环境变量 `SIMULTRANS_BILI_MODEL` 仍可强制覆盖模型名（一般不需要，界面已可选）

### B站语音译文字（S2TT）/ 语音译语音（S2ST）

同传页新增两个下拉：

- **语音译文字（S2TT）**：本地流式 / B站 S2TT-2B / S2TT-9B
  - 说话时仍由本地 ASR + 本地翻译实时出片段字幕；句末把整段音频发给 Index-Echo，用 S2TT 译文替换最终字幕
  - 实测 4 秒音频约 **2.5s** 返回；整句越长越慢（17 秒约 5~6s）
- **语音译语音（S2ST）**：关闭 / B站 S2ST-2B / S2ST-9B
  - 句末上传整段音频，返回保留说话人音色的目标语 WAV 并播放
  - 实测 4 秒音频约 **4s** 返回；播放期间暂停采集，避免把自己的译文再录进去
  - 选择 S2ST 后本地 TTS 自动停用，两者不会同时出声

> 公开接口目前主要支持**中文语音源**：S2TT 中文→英/日/西/韩等，S2ST 中文→英/日/西/韩。
> 英文源会直接回退本地整句精修（S2TT）或跳过（S2ST），不会把英文原句当译文显示。
> 需要联网，只上传当前句的音频片段；失败时不影响已有的本地字幕。

![语音译文字与语音译语音](docs/img/live_speech.png)

### 界面预设

设置页「界面预设」提供 4 套排版，一键切换后仍可手动微调：

| 预设 | 字幕字号 | 字幕宽度 | 原文 | 屏幕面板字号 |
|---|---|---|---|---|
| 标准 | 32 | 1100 | 显示 | 20 |
| 大字幕 | 42 | 1320 | 显示 | 24 |
| 极简 | 30 | 900 | 只显示译文 | 22 |
| 影院 | 46 | 1480 | 只显示译文 | 20 |

## GPU 加速

程序启动时自动检测 GPU，并在「设置 → 模型与目录」显示状态（也可在日志里看到）。

| 模块 | 本机（AMD RX 7650 GRE） | 说明 |
|---|---|---|
| 屏幕 OCR | ✅ **DirectML** | PP-OCRv4：中英混排 **156ms → 90ms**；纯英文走 Windows OCR，稳定后 **约 12ms/帧** |
| 翻译（NLLB/Opus） | ❌ 仍用 CPU | CTranslate2 只支持 NVIDIA CUDA；AMD 无可用后端 |
| 语音识别 | ❌ 仍用 CPU | sherpa-onnx 只支持 CUDA；当前 RTF 0.056 已足够 |
| 翻译/识别（NVIDIA） | ✅ 自动启用 CUDA | 代码已支持，`ctranslate2` / `sherpa-onnx` 检测到 CUDA 时自动切 GPU |

为什么 AMD 上翻译不能上 GPU：CTranslate2 没有 DirectML/ROCm 后端；实测用 ONNX Runtime DirectML 跑 int8 NLLB，算子大量回退到 CPU，比 CPU 慢 4~5 倍；fp32/fp16 ONNX 模型合计 3.7~7.4GB，做单步解码的收益也很有限。所以本机采用「OCR 上 GPU、翻译留在 CPU」的组合。

启用 / 关闭：
- 启用：双击 `安装GPU加速.bat`（安装 `onnxruntime-directml`），重启程序
- 关闭：设置环境变量 `SIMULTRANS_GPU=0`
- 没有安装 DirectML 时程序自动回退 CPU OCR，不影响使用

## 模型（0.xB 小模型，CPU 可跑）

| 环节 | 模型 | 参数量 | 磁盘 | 说明 |
|---|---|---|---|---|
| 语音识别 | sherpa-onnx streaming Zipformer bilingual zh-en (int8) | ~0.1B | ~190 MB | 真流式，中英混合，内置端点检测 |
| 翻译·默认 | NLLB-200-distilled-600M（CT2 int8） | **0.6B** | ~612 MB | 200 语种，同传片段约 0.3s/句 |
| 翻译·快速（可选） | Opus-MT zh↔en（CTranslate2 int8） | **~0.08B** | 152 MB | 中英双向，40~70ms/句，省 CPU |
| 翻译·在线（可选） | B站 Index-Translate 2B / 9B / 35B-A3B | 2B / 9B / 35B-A3B（云端） | 0 | 需联网，约 0.2~1.2s/句，质量更好 |
| 语音译文字（可选） | B站 Index-Echo-S2TT-2B / 9B | 2B / 9B（云端） | 0 | 中文语音→字幕，4s 音频约 2.5s |
| 语音译语音（可选） | B站 Index-Echo-S2ST-2B / 9B | 2B / 9B（云端） | 0 | 中文语音→目标语语音，4s 音频约 4s |
| OCR | PP-OCRv4 mobile（RapidOCR）+ Windows OCR | ~10M | ~16 MB | 中英混排 / 英文保留空格 |
| 语音合成 | MeloTTS vits-zh_en（可选） | ~0.05B | ~163 MB | 中英混读，RTF≈0.4 |

模型总计约 **1.1 GB**，全部放在 ASCII 路径 `%LOCALAPPDATA%\SimulTranslate\models`。
内存：默认引擎 + ASR + OCR + TTS 约 **1.5 GB**；只用快速引擎约 **0.55 GB**。

> ⚠️ 模型许可：NLLB-200 为 **CC-BY-NC-4.0（仅限非商业）**，Opus-MT 为 CC-BY-4.0。
> 商业使用请切换到可商用模型。完整清单见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 系统要求
- Windows 10/11 x64，4 核 CPU 以上，内存 8 GB 以上；无独显可用
- Python 3.10 ~ 3.12（推荐 3.12）
- 可选 GPU：NVIDIA 走 CUDA；AMD/Intel 的屏幕 OCR 走 DirectML

## 安装与启动

```bat
:: 0) 获取代码
git clone https://github.com/Linxi2134/simultranslate.git
cd simultranslate

:: 1) 安装依赖
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

:: 2) 下载模型（约 1.1 GB，支持断点续传与 hf-mirror 镜像回退）
.venv\Scripts\python.exe tools\fetch_models.py --all
::    只补快速翻译模型： tools\fetch_models.py --fast

:: 3) 启动
启动同传小译.bat
```

也可以双击 `安装依赖.bat` / `下载模型.bat`。首次启动会检查模型并后台预热。

### 直接运行 EXE（不需要 Python）

1. 从 [Releases](https://github.com/Linxi2134/simultranslate/releases) 下载 `SimulTranslate-v1.12.1-win64.zip`（发布页附同名 `.sha256`，可自行校验），或下载 `SimulTranslate-v1.12.1-setup.exe` 安装程序
2. 绿色包解压到任意目录，双击 `SimulTranslate.exe`；安装程序则按向导完成（默认装到 `%LOCALAPPDATA%\Programs\SimulTranslate`，可创建桌面快捷方式），开始菜单/桌面图标使用新图标
3. 首次运行若没有模型，会自动提示；打开侧栏「模型」页点「下载全部缺失」即可（也可先运行 `下载模型.bat`，或执行 `tools\fetch_models.py --all`）

EXE 只打包程序与 OCR 模型，不包含 1.1GB 翻译/识别模型（模型放在 `%LOCALAPPDATA%\SimulTranslate\models`，可复用）。
自行打包：双击 `打包EXE.bat`，产物在 `dist\SimulTranslate\`。
制作安装包：先打包 EXE，再运行 `.venv\Scripts\python.exe -X utf8 tools\build_installer.py`（需安装 Inno Setup；默认自动查找 `%LOCALAPPDATA%\Programs\Inno\ISCC.exe`），产物为 `dist\SimulTranslate-vX.Y.Z-setup.exe`。

### 自动更新（EXE 版）

「设置 → 关于与更新」可查看当前版本、手动「检查更新」，并勾选「启动时自动检查更新」。

- 发现新版本 → 弹窗提示（窗口置顶，全屏下也能看到）+ 内容区顶部出现「发现新版本 vX」提示条
- 提示条上可直接「立即更新」「稍后」或「忽略此版本」；忽略后该版本不再提示，可在设置页手动检查
- 点「下载并安装」→ 下载完成后程序退出 → 临时脚本等待进程结束、覆盖程序文件 → 自动重新启动
- 勾选「发现新版本后自动下载并安装」后不再弹窗确认，启动时静默完成下载、替换与重启
- 只替换程序文件；模型（`%LOCALAPPDATA%`）与配置（`%APPDATA%`）保留
- 从 GitHub Releases 读取版本，结果缓存 6 小时；源码运行模式只提示并打开发布页，不会替换开发目录
- **更新后显示更新日志**：下载更新时记录版本与 Release 说明；重启到新版本后首次启动显示「更新内容」；没有记录时回退到随包的 `CHANGELOG.md` 小节
- **更新通道**：「设置 → 关于与更新 → 更新通道」可选稳定版 / 测试版；测试版也接受 GitHub 预发布版本
- **文件级增量更新（v1.10.0 起）**：Release 会附 `SimulTranslate-vX-from-vY-patch.zip`（只含变更/新增文件 + 根目录 `patch-manifest.json` + 同名 `.sha256`）。客户端按当前版本精确匹配补丁 → 优先下载并校验补丁 → 覆盖后按清单删除旧文件 → 重启；补丁下载/校验/解压任一步失败都会自动回退完整包。**v1.9.0 老客户端没有补丁代码，会走完整包**；从 v1.10.0 起的下一次更新开始自动走增量。绿色包/安装程序的完整下载仍在；另有整包缓存复用（`%TEMP%\SimulTranslate-update-cache`，同一版本 SHA-256 一致时重试不再重下）
- **代码签名**：v1.10.0 起官方产物（`SimulTranslate.exe` 与 `setup.exe`）使用项目**自签名**代码签名证书（`CN=Linxi2134 SimulTranslate (self-signed)`，RSA 3072 / SHA-256 + RFC 3161 时间戳）；公钥证书随 Release 上传为 `SimulTranslate-code-signing.cer`，愿意信任的用户可导入「受信任的根证书颁发机构」后验证。**它不是受信任 CA 证书，SmartScreen 仍可能提示未知发布者**；要彻底消除，请购买受信任证书后设置 `SIMUL_SIGN_PFX` / `SIMUL_SIGN_PASSWORD` 重签（`signtool` 会自动在 Windows Kits 里查找，也可用 `SIMUL_SIGNTOOL` 指定）
- 只支持打包后的 onedir EXE；请尽量把程序放在用户可写目录（如 `D:\Apps\SimulTranslate`），不要放 `Program Files`

![自动更新](docs/img/settings_update.png)

### 模型页（状态 + 下载）

侧栏「模型」页把 5 个本地模型列成一张表，每个都带当前状态、体积和操作：

| 状态 | 含义 |
|---|---|
| `未下载` | 缺少模型文件，点右侧「下载」即可 |
| `下载中 42%` | 正在下载，行内进度条实时走；可点「取消」 |
| `已下载` | 文件齐全，尚未加载 |
| `加载中` | 正在后台预热 |
| `已加载` | 已进内存，可直接使用 |
| `在线` | 用 B站在线引擎，不占本地模型 |
| `随程序提供` | OCR 这类打包在程序里的模型 |

- 顶部「下载全部缺失（n）」一次补齐；「打开目录」「更改目录…」「重新检测」「清理未完成」分别打开模型目录、切换存储位置、重新扫描、删除 `.part` 残留
- **模型目录可改**：任意磁盘都行，但必须是纯 ASCII 路径；切换时可选择把现有模型一起移动过去（大文件会显示逐项进度），提示重启后翻译/识别生效
- **多线下载**：同一个文件开多个连接并发下载（1/2/4/6/8/12 线程可调，默认 6），服务器不支持 Range 或文件小于 4MB 时自动退回单线
- 支持断点续传：关掉程序再下也会接着传；下载源 GitHub Releases（ASR/TTS）+ HuggingFace（NLLB/Opus-MT），失败自动切 `hf-mirror`
- 状态每秒刷新，下载完成后自动重新检测

![模型页](docs/img/models_page.png)

![更新提示](docs/img/update_banner.png)

### 本地模型准备状态

底部状态栏最左侧是「模型 x/5」总览（鼠标悬停可看每个模型的详情）；「设置 → 模型与存储」与「模型」页都能看到逐项状态。

![模型准备状态](docs/img/model_status.png)

### 命令行（调试/演示）
```bat
.venv\Scripts\python.exe -X utf8 -m app.main                     :: 正常启动
.venv\Scripts\python.exe -X utf8 -m app.main --live --tgt zh      :: 启动即开始同传
.venv\Scripts\python.exe -X utf8 -m app.main --file assets\demo_en.wav --src en --tgt zh
.venv\Scripts\python.exe -X utf8 -m app.main --region 40,110,860,300 --screen --src en --tgt zh --hide-main
.venv\Scripts\python.exe -X utf8 -m app.main --offscreen          :: 无界面自检
.venv\Scripts\python.exe -X utf8 -m app.main --diagnostics        :: 写出诊断 zip 到 %TEMP% 并退出（可跟路径）
```
`--mt-mode fast|quality|bili|bili-2b|bili-9b|bili-35b` 可强制覆盖两个页面的翻译引擎。
`--diagnostics [PATH]` 不需要界面与模型，直接收集版本 / 模型状态 / 日志尾部并打包，方便反馈问题。

## 使用

### 实时同传
1. 「同传」页选择音源：**系统声音**（默认）、**麦克风**、**窗口声音**或 **音频文件**
2. 选择源语言（`自动检测` 可判中英）与目标语言
3. 翻译引擎默认「高质量：NLLB」；CPU 较弱可选「快速：Opus-MT」（延迟 -0.25s）；网络稳定且想要更好的中文表达可选「在线·快 / 均衡 / 预览」三档 B站 Index-Translate（需联网）
4. 点「开始同传」或按 `Ctrl+Alt+L`；底部出现双语字幕
5. 需要语音朗读时勾选「语音朗读」
6. 要调整字幕位置/大小：点「移动字幕」→ 按住拖动；**Ctrl+滚轮缩放字号**；拖右下角调宽度；双击恢复默认位置；再点一次「移动字幕」恢复点击穿透
7. 字幕位置、宽度、字号会保存到配置

> loopback 会采集系统全部声音（含音乐、提示音）。正式会议建议关闭其它音频源；启用朗读时程序会在朗读期间暂停采集，避免回环。

#### 语音识别：Windows 实时字幕（Win11 推荐，默认「自动」）

同传页「语音识别」三种选择：

- **自动（默认）**：Win11 22H2+ 且系统有实时字幕时用 Windows 实时字幕；否则回退本地流式 ASR。音频文件始终用本地 ASR。
- **Windows 实时字幕**：用 Win11 自带的「实时字幕」做语音识别，本项目只负责读它的字幕文字，再交给本应用自己的翻译引擎（NLLB / Opus-MT / B站）翻译。首次需在 Windows 里启用实时字幕（按 `Win + Ctrl + L`，按提示同意并下载语言）；**在 Windows 实时字幕的设置里把语言设为与同传页「源语言」一致**（英文内容选英语，中文内容选中文），否则识别会不对。它按自己的音频设置收听：默认系统声音，可在实时字幕设置里勾选「包含麦克风」；**本页音源 / 设备、输入电平、静音自动暂停与语音朗读在此模式下不生效**（实时字幕接管音频）。停止同传会恢复实时字幕窗口。
- **本地流式 ASR**：原来的 sherpa-onnx（需 ASR 模型），按本页音源（系统声音 / 麦克风 / 窗口声音 / 音频文件）与静音暂停等设置工作；适合「只抓某个窗口」、音频文件、Win10 或不想用系统实时字幕的场景。

> 实时字幕读的是滚动字幕全文（约 500~700 字），程序按句末标点切句、等约 1.2 秒确认标点不再被修订后才送去翻译（WLC 会晚到改标点/大小写）；没有标点的长停顿会先翻再只补新增部分。实时字幕不经过本进程的网络，Win11 内置识别在本机完成。

> **首次/换语言**：Windows 实时字幕启动后若停在「选择语言 → 继续」页，程序会自动点「继续」；若停在下载/设置语言页，程序**不会擅自下载**，会报错提示你先按 `Win+Ctrl+L` → 设置 → 更改语言 → 选语言 → 「是，继续」并等下载完成（`自动` 模式此时回退本地 ASR）。实时字幕当前语言与「源语言」不一致时，状态会直接写出实际语言（如「Windows 实时字幕当前语言为『英语(美国)』」），8 秒无文字提示也会带上当前语言。语言包是否可用取决于 Windows 已安装的语音识别语言（本机当前有英语/简体中文，无日语）。

#### 窗口声音（只抓某个软件的声音）

1. 音源选「窗口声音」，下方「设备」位置会变成「音频窗口」下拉（标题 + 进程），点「刷新」可重新枚举
2. 选一个窗口（如浏览器 / 播放器 / 会议软件）→ 点「开始同传」；程序用 WASAPI 进程回环只抓这个窗口所在进程的音频
3. 如果该软件/系统不支持进程回环，会自动回退：先找该进程正在使用的扬声器（`pycaw` 音频会话 → 端点），再回退默认扬声器；状态栏「同传已开始（…）」会写出回退原因
4. 运行中不能改音源/窗口；停止后重新选择。运行 8 秒没听到任何声音时，状态栏会提示检查窗口是否在播放 / 是否输出到了别的扬声器

> 回退到扬声器端点时，会同时带上同一扬声器上其它软件的声音（系统只能按设备混音）。要尽量隔离，优先让进程回环生效（Win10 20H1+）。「系统声音」仍可在「设备」里手动选非默认输出设备。

### 屏幕翻译
1. 按 `Ctrl+Alt+S` 或点「框选区域」，拖住字幕/文档区域松开，自动开始翻译
2. 译文悬浮在选区旁边；**按住面板可拖动位置**（普通模式可拖，双击恢复贴边或对齐选区，右键菜单可跟随选区/关闭；覆盖模式为纯渲染不可拖）；**Ctrl+滚轮缩放字号**；拖右下角调整面板大小；位置和尺寸会记住
3. 可开启「覆盖原文」、调刷新间隔（默认 1.0s）与字号；翻译引擎默认 NLLB，可改 Opus-MT 降低 CPU 占用
4. `Ctrl+Alt+T` 立即翻译一次；`Ctrl+Alt+P` 显示/隐藏面板

#### 捕捉指定窗口（跟随窗口）

1. 「屏幕翻译 → 捕捉窗口」下拉里选择一个窗口（显示「标题（进程）」，点「刷新」重新枚举）
2. 点「开始」；程序用 PrintWindow 直接抓取该窗口客户区，不依赖屏幕上它是否被遮挡，窗口移动 / 缩放后自动把新矩形同步给面板、覆盖层与选区状态
3. 不想跟随时把下拉拨回「框选区域（默认）」，或直接框选 / 应用区域预设
4. 窗口最小化、关闭或改为独占渲染时会显示中文状态提示（不会崩、也不会每轮报错）；某些全屏游戏 PrintWindow 全黑，程序会回退到屏幕截图

> 窗口模式下 OCR 语言与翻译引擎同样在「开始」时生效；「OCR 语言」选「仅 RapidOCR」可强制走中英混合模型。

> 普通模式下，面板/字幕窗如果压在选区上，截图时会先把它们涂黑再 OCR，不会出现「翻译自己」。
> 「覆盖原文」模式每秒会先把面板隐藏约 50ms 再截图（读取下面的原文），随后恢复显示；画面可能有轻微闪烁。

![屏幕面板](docs/img/screen_panel.png)

### 整页翻译（阅读模式）

长文章不要用悬浮面板，点「屏幕翻译 → 整页翻译（阅读模式）」：

1. 先框选文章区域
2. 点按钮，程序抓取一次、OCR 分段、逐段翻译
3. 独立窗口按原文顺序显示：
   - 「双语 / 仅译文」切换
   - A− / A+ 调字号
   - 复制译文、置顶、重新识别、关闭
4. 阅读窗口不会覆盖/遮挡选区，滚动阅读完整文章；原窗口可继续操作

![整页阅读](docs/img/reader.png)

> 整页翻译是抓取一次的快照；文章滚动/翻页后点「重新识别」刷新。需要实时小范围翻译时仍用「开始」或「屏幕翻译一次」。

### 覆盖原文（沉浸式）

点「屏幕翻译 → 覆盖原文（沉浸式）」或阅读窗口里的「覆盖原文」：

1. 程序按 OCR 段落框出每段文字
2. 从原截图边缘采样背景色，用同色块盖住原文
3. 把译文按字号自适应画进对应段落框，标题自动加粗

交互（**纯渲染，不接收鼠标/键盘、不抢焦点**）：
- 覆盖层只负责显示：鼠标点击、拖动、滚轮都落到下面的原窗口，可以照常操作网页/文档
- **隐藏**：覆盖层显示后，屏幕翻译页「显示与控制」状态行会出现「隐藏覆盖层」按钮（持续覆盖时点它会停止屏幕翻译；没显示覆盖层时按钮隐藏）
- **重新识别并覆盖**：再点一次「覆盖原文（沉浸式）」；阅读窗口里的「覆盖原文」也是纯渲染
- 覆盖层固定在选区位置，不随网页滚动；页面滚动后点「覆盖原文（沉浸式）」刷新，或先「隐藏覆盖层」再重开
- Windows 上覆盖层/覆盖面板使用 `WindowTransparentForInput`（`WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_LAYERED`），不会激活窗口或抢走输入焦点

![覆盖层](docs/img/overlay.png)

> 背景采样适合纯色/浅纹理页面；复杂渐变、图片背景上的文字块可能出现色差。需要完整阅读长文时优先用「整页翻译（阅读模式）」。

#### 持续覆盖（随屏幕刷新）

1. 框选区域
2. 勾选「持续覆盖（随屏幕刷新）」→ 点「开始」
3. 每隔「刷新间隔」重新截图/OCR/翻译，覆盖层自动更新；页面滚动后译文会跟着新内容刷新
4. 覆盖层纯显示、鼠标穿透，可以正常滚动/点击原页面；停止时取消勾选、点「停止」，或点覆盖层显示后出现的「隐藏覆盖层」

实现上会用 Windows `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` 把覆盖层从自己的截图中排除，因此不会把译文再 OCR/翻译一遍；不支持该 API 的系统会退化为抓图时短暂隐藏覆盖层。

> 持续覆盖是逐帧重新识别，CPU 占用比一次性覆盖高；刷新间隔建议 1~2 秒。

### 术语表、历史记录与导出

- **术语表**：设置 →「识别、术语与记录」→ 术语表文件（浏览选择 TSV / CSV / JSON）→ 勾选启用 → 保存。格式：每行 `原文<TAB>译文[<TAB>目标语言]`，`#` 开头为注释；术语在翻译完成后对**译文**替换，最长优先、单遍不连锁；同样适用于同传与屏幕翻译。仓库附带 [docs/glossary.example.tsv](docs/glossary.example.tsv)
- **级别与静音**：同页可开关「整句字幕自动补标点」与「长时间静音自动暂停识别」；运行中改开关下一句 / 下一块立即生效
- **导出**：「最近字幕」「最近 OCR 结果」标题行右侧「导出 ▾」可选 SRT（本地时间轴）/ TXT / Markdown / JSON，「复制」把当前全部记录复制到剪贴板
- **历史**：会话结束（停止同传 / 屏幕翻译或退出程序）时若有内容且开启了「会话结束后自动保存到历史记录」，会写入 `%APPDATA%\SimulTranslate\history\<时间>-<模式>.json`；「历史…」可预览、导出、删除、打开历史目录；「最多保留 N 份」= 0 表示不自动清理

## 性能实测（本机 Ryzen 5 5600 / 16GB / 无独显）

| 指标 | 结果 |
|---|---|
| 流式识别 RTF | **0.056** |
| 翻译·默认（NLLB，同传片段） | 平均 **302 ms**，p95 401 ms |
| 翻译·快速（Opus，可选） | p50 **38~51 ms**，p95 54~71 ms |
| 翻译·在线（B站 2B，同传片段） | 平均 **241 ms**（实测 9 段；取决于网络） |
| 端到端（提交→译文，默认） | 平均 **302 ms**；听感延迟约 **1.0~1.1 s** |
| 听感延迟（快速模式） | 约 **0.8~0.9 s**（含 0.7s 端点判定） |
| 屏幕翻译单次刷新 | 默认 **0.55~0.9 s** / 快速 **0.15~0.25 s** |
| 内存（默认引擎） | 约 **1.5 GB**；仅快速引擎约 **0.55 GB** |

完整数据见 [docs/PERF.md](docs/PERF.md)。

## 架构

```
Win11 默认「自动」：Windows 实时字幕(Live Captions) ─► UIA 读 CaptionsTextBlock 滚动全文
                                          ─► 稳定断句(1.2s) ─────────────────────────┐
                                                                                       ▼
系统声音 / 麦克风 ─► WASAPI 采集(16k) ─► 流式 ASR(Zipformer int8)
                                              │ partial / endpoint(0.7s)
                                              ▼
                                  局部一致性增量切分（10~12 字/片）
                                              │ 提交片段（或上面的实时字幕整句）
                                              ▼
                     HybridTranslator（默认 NLLB-600M；可选 Opus-MT / B站在线，失败回退 NLLB）
                                              │
                        ┌─────────────────────┴──────────────┐
                        ▼                                    ▼
               双语字幕悬浮窗(置顶/穿透)               MeloTTS 语音朗读

屏幕区域 ─► mss 截图 ─► OCR(Windows英文/RapidOCR中文) ─► 段落合并
         ─► HybridTranslator(默认 NLLB) ─► 悬浮面板 / 覆盖原文
```

设计要点与接口见 [docs/ARCH.md](docs/ARCH.md)，NLLB 踩坑记录见 [docs/MT.md](docs/MT.md)。

## 目录结构
```
app/
  main.py                 入口（窗口/热键/DPI/模型预热/命令行）
  config.py               配置、路径、模型状态
  models.py               共享数据类
  session_store.py        会话历史（原子 JSON 存储、清理）
  exporters.py            SRT / TXT / Markdown / JSON 导出
  single_instance.py      单实例（QSharedMemory + QLocalServer）
  diagnostics.py          诊断信息收集与 zip 导出（路径脱敏）
  whats_new.py            「更新后显示更新日志」状态与 CHANGELOG 提取
  i18n.py                 界面英文翻译（511 条 + 42 动态模板）、控件 walker、系统语言探测
  update.py               检查更新 / 下载校验 / 完整包与增量补丁安装
  update_patch.py         增量补丁清单解析校验、解压树校验、删除列表
  engine/
    asr.py                流式识别（端点 0.7s 可调）
    live_captions.py      Windows 11 实时字幕（Live Captions）UIA 读取 + 滚动全文稳定断句
    audio.py              采集（loopback / 麦克风 / wav / 窗口声音）
    window_audio.py       按窗口/进程抓音频（proc-tap 进程回环 + pycaw 端点回退）
    segmenter.py          增量切分（局部一致性）
    mt.py                 NLLB-600M 高质量翻译
    mt_fast.py            Opus-MT 快速翻译
    mt_bili.py            B站 Index-Translate 在线翻译（可选，需联网）
    mt_hybrid.py          翻译引擎路由（fast/quality/bili + 语言回退）
    model_cache.py        ASR/MT/OCR/TTS 单例与后台预热
    lang.py               语言码与自动检测
    glossary.py           术语表加载 / 最长优先替换
    punctuation.py        整句标点恢复（中 / 英）
    window_capture.py     窗口枚举、客户区矩形、PrintWindow 抓图
    tts.py                语音合成（可选）
    ocr.py                OCR（RapidOCR + Windows OCR，行聚类）
    screen.py             截图 / 多屏 / DPI
    live_pipeline.py      同传流水线
    screen_pipeline.py    屏幕翻译流水线（段落合并、去噪）
  controllers/            Qt 控制器
  ui/                     主窗口、字幕窗、屏幕面板、框选、热键、主题（theme.py）
  ui/first_run.py         首次使用向导（3 步）
  ui/splash.py            启动加载动画（自绘 QSplashScreen）
installer/SimulTranslate.iss  Inno Setup 安装脚本（每用户安装）
tools/
  fetch_models.py         模型下载 / 校验（--all / --fast）
  fetch_fast_mt.py        只下载 Opus-MT
  make_demo_audio.py      生成演示音频
  demo_screen_window.py   屏幕翻译演示窗口
  release.py              打包 → 正斜杠 zip → sha256 → 可选发布 GitHub Release
  build_installer.py      用 Inno Setup 生成 setup.exe（可选代码签名）
  make_icon.py            生成 assets/app.ico / app.png（国风双气泡图标）
  make_patch.py           按上一版 zip 与当前构建生成文件级增量补丁 + sha256
  make_demo_gif.py        用真实 SubtitleWindow 逐帧合成 README 演示 GIF
  play_wav.py / capture_demo.py
tests/                    模块自测、端到端、性能基准、UI 冒烟（unittest）
docs/                     架构、性能、模型踩坑、截图、术语表示例、主题画廊（theme-gallery.md）
CHANGELOG.md              版本变更记录
SECURITY.md               安全问题报告方式
pyproject.toml            ruff 静态检查配置
.github/workflows/ci.yml  CI：lint / 单元测试 / 离屏 UI 冒烟
```

## 已知限制
- Opus-MT 更直译，专有名词/习语不如 NLLB；需要更高质量时切「高质量」引擎。
- 本地流式 ASR（sherpa-onnx）不输出标点/大小写，字幕按短语切分；默认开启「句末整句精修」，最终译文以整句重译为准，片段译文可能短暂不完整。中文/嘈杂环境准确率明显不如 Windows 实时字幕——Win11 建议保持默认「自动」。
- **Windows 实时字幕**需要 Win11 22H2+、已启用实时字幕并下载对应语言；其语言必须与「源语言」一致（需在 Windows 实时字幕设置里改，程序不代改）。它按自己的设置收听（默认系统声音，可选麦克风），不遵循本页的窗口声音/音频文件/设备；该模式下输入电平、静音暂停、语音朗读、B站语音直译/语音译语音不生效。实时字幕窗口会被临时最小化，停止同传后恢复；若程序异常退出，可按 Win+Ctrl+L 或从开始菜单重新打开实时字幕。
- Windows 实时字幕的中文识别效果取决于 Windows 语言包；没有对应语言包时请改用本地流式 ASR。实时字幕的滚动缓冲有长度上限，极长连续讲话的句首可能被裁掉；程序会丢弃裁头残片，不会翻译半句。
- 关闭「句末整句精修」可降低 CPU 占用，但片段直译错误会保留。
- OCR 对极小字号/艺术字仍有误差；自动模式下 Windows OCR 只用于纯英文区域（显式选择其他 OCR 语言时例外）。
- 术语表是纯子串替换（无词边界），`AI` 也会命中 `OPENAI` 这类更长单词；需要整词精确替换时请把术语写全。
- 标点恢复是规则法（基于连接词 / 疑问语气词等），可能对部分间接疑问句或口语语气词判断不准；它只补缺失的逗号与句末标点，不改写已有标点。
- 英文界面为**实验性**：静态文案 + 常用动态文案（运行状态、按钮、模型 chip、更新/热键/延迟等）已覆盖；日志、识别文本/窗口标题/设备名，以及历史/阅读器窗口与少量不常用弹窗仍是中文；英文模式下个别引擎状态会中英混排。
- 增量更新是**文件级**补丁（只下载改动文件），不是二进制差分；v1.9.0 客户端没有补丁代码，首次升到 v1.10.0 仍下载完整包；补丁失败会自动回退完整包。**从 v1.10.0 起的下一次更新**才会自动使用补丁；本次附带的 `v1.10.0-from-v1.9.0-patch.zip` 仅用于验证。
- 官方构建使用**自签名证书**（非受信任 CA），Windows SmartScreen 仍可能提示未知发布者；可导入 Release 里的 `.cer` 信任后验证签名，或用 `.sha256` 自行校验。
- 窗口声音走 WASAPI 进程回环（Win10 20H1+）：个别受保护 / 独占音频的软件可能只抓到静音，此时会自动回退到该软件的播放设备或默认扬声器（状态会提示）；回退到设备时可能混入同设备的其他软件声音。
- 窗口捕捉依赖 PrintWindow / 屏幕回退，个别独占全屏或受保护窗口可能抓不到（会给出提示，可改用框选区域）。
- 朗读 RTF≈0.4，长段朗读会滞后于字幕。
- 全局热键可能被其它软件占用（设置页可改键）。
- B站在线引擎依赖网络与第三方接口，可能限流或变更；离线场景请用 NLLB/Opus。
- B站语音译文字/语音译语音公开接口目前以中文语音源为主，英文源会回退本地；单句越长返回越慢。
- 自动更新只支持发布版 EXE；源码/绿色版目录需可写，Program Files 下需管理员权限。
- 安装程序默认每用户安装，不写 Program Files、不需要管理员权限；卸载在「设置 → 应用」或开始菜单里。
- 模型目录需保持 ASCII 路径（默认已是）。

## 开发自测
```bat
.venv\Scripts\python.exe -X utf8 tests\test_mt.py           :: NLLB 质量/延迟
.venv\Scripts\python.exe -X utf8 tests\test_mt_fast.py      :: Opus-MT 快速引擎
.venv\Scripts\python.exe -X utf8 tests\test_mt_bili.py      :: B站在线引擎（本地假接口）
.venv\Scripts\python.exe -X utf8 tests\test_update.py       :: 自动更新（本地假 Release）
.venv\Scripts\python.exe -X utf8 tests\test_echo.py         :: S2TT/S2ST 客户端（本地假接口）
.venv\Scripts\python.exe -X utf8 tests\test_asr.py          :: 流式识别
.venv\Scripts\python.exe -X utf8 tests\test_segmenter.py    :: 切分策略
.venv\Scripts\python.exe -X utf8 tests\test_audio.py        :: 采集（含 loopback）
.venv\Scripts\python.exe -X utf8 tests\test_loopback_e2e.py :: 系统声音→识别
.venv\Scripts\python.exe -X utf8 tests\test_ocr.py          :: OCR
.venv\Scripts\python.exe -X utf8 tests\test_screen.py       :: 截图/坐标/DPI
.venv\Scripts\python.exe -X utf8 tests\test_tts.py          :: 语音合成
.venv\Scripts\python.exe -X utf8 tests\test_e2e.py          :: 同传端到端
.venv\Scripts\python.exe -X utf8 tests\test_screen_e2e.py   :: 屏幕翻译端到端
.venv\Scripts\python.exe -X utf8 tests\smoke_ui.py          :: 界面冒烟
.venv\Scripts\python.exe -X utf8 tests\smoke_ui.py --docs --theme light   :: 重新生成 README 脱敏截图
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_window_capture tests.test_live_silence
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_glossary tests.test_punctuation
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_session_store tests.test_single_instance tests.test_diagnostics
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_ocr_lang tests.test_first_run
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_window_audio tests.test_theme_palettes tests.test_i18n
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_splash tests.test_update   :: 启动画面 / 更新通道 / 更新日志
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_click_through            :: 覆盖原文纯渲染 / 鼠标穿透（本机 Windows 含真实点击）
.venv\Scripts\python.exe -X utf8 -m unittest tests.test_live_captions tests.test_live_captions_pipeline   :: Windows 实时字幕断句 / 管线接入（默认不启动实时字幕）
.venv\Scripts\ruff.exe check app tools tests                    :: 静态检查（ruff）
.venv\Scripts\python.exe -X utf8 tools\release.py --help        :: 发布脚本
.venv\Scripts\python.exe -X utf8 tools\build_installer.py        :: Inno Setup 安装包（先有 dist\SimulTranslate）
.venv\Scripts\python.exe -X utf8 tools\make_patch.py --from-zip dist\SimulTranslate-v1.9.0-win64.zip  :: 生成到当前版本的增量补丁
.venv\Scripts\python.exe -X utf8 tools\make_demo_gif.py          :: 重新生成 docs\img\demo_live.gif
.venv\Scripts\python.exe -X utf8 tests\smoke_ui.py --no-hotkeys --theme shiliu   :: 新主题截图（任意主题 id）
.venv\Scripts\python.exe -X utf8 tests\bench.py             :: 性能基准
```
CI（GitHub Actions，Windows）分三个常驻 job：ruff 静态检查、纯 numpy 单元测试、离屏 UI 冒烟；`workflow_dispatch` 时额外打包 EXE + 安装包（不发布）。详见 `.github/workflows/ci.yml`。变更记录见 [CHANGELOG.md](CHANGELOG.md)，安全问题请按 [SECURITY.md](SECURITY.md) 私下报告。

## 贡献
欢迎 Issue / PR，开发与提交约定见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 许可
- 代码：[MIT License](LICENSE)
- 第三方模型与依赖：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- 使用 NLLB-200 模型需遵守 CC-BY-NC-4.0（非商业）；商业场景请更换翻译模型

如果这个项目对你有帮助，欢迎 Star ⭐
