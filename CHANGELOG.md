# 更新日志（CHANGELOG）

同传小译 / SimulTranslate 的版本记录。本项目遵循[语义化版本](https://semver.org/lang/zh-CN/)：
每次推送递增版本号（修复 → 修订号，新功能 → 次版本号，不兼容变更 → 主版本号）；
版本号以 `app/config.py` 中的 `VERSION` 为准，发布时与 Git 标签 `vX.Y.Z` 保持一致。

## [1.12.1] - 2026-12-19

### 修复：Windows 实时字幕停在引导页导致不出字；启动动画完整展示

v1.12.0 实际使用反馈：「开启动画不完整」「实时字幕好像没用」。排查定位并修复：

- **实时字幕「没用」的根因是引导页**：Windows 实时字幕启动后或点过「设置 → 更改语言」后会停在
  `SelectionReadyToCaptionTextBlock` + `SpeechModelDropDown` + `ContinueButton`（「继续」）的语言选择页，
  不点「继续」就不会开始识别（v1.12.0 只是把它最小化隐藏并读空的 `CaptionsTextBlock`，所以 8 秒后提示
  「没有收到 Windows 实时字幕文字」）。`LiveCaptionsReader.start()` 现在会自动处理引导页：
  - 发现 `ContinueButton`：用实时字幕**当前选中**的语言点「继续」，等它进入 Ready/出字幕状态；
  - 发现 `DownloadButton` / `DownloadProgressText` / `SettingUpLiveCaptionsTextBlock` /
    `CancelInstallButton` 等下载/设置语言页：**不擅自下载**，抛可操作的 `LiveCaptionsError`
    （提示 Win+Ctrl+L → 设置 → 更改语言 → 等待下载；或改选本地流式 ASR）。`auto` 模式下等同启动失败，
    自动回退本地流式 ASR；显式 `live_captions` 直接报错。
  - 就绪页 `ReadyToCaptionTextBlock` 解析并记录当前语言显示名（如「英语(美国)」/「English (United States)」）。
- **语言不一致不再静默**：新增 `wlc_language_matches()` / `parse_ready_language()`。`LivePipeline` 启动后若
  实时字幕当前语言与源语言不一致，立即发状态
  `Windows 实时字幕当前语言为「英语(美国)」，请确认它与源语言一致（实时字幕设置 → 更改语言）`；
  8 秒无文字提示也带上当前语言名（`没有收到 Windows 实时字幕文字（当前实时字幕语言：…）`）。
  即使引导页已点「继续」，如本机只装了英语识别语言包而源语言是日语，也会明确说明原因。
- **启动动画完整**：`app/ui/splash.py` 新增 `SPLASH_MIN_SHOW_S = 1.7`；`app/main.py` 在显示主窗口前用
  `processEvents` 等够一个滑动条往返周期（1.7 s），Splash 至少完整播一轮再淡出；此前主窗口可能提前盖住
  淡出中的 Splash。用户手动关闭 Splash 则立即结束等待；失败不影响启动。
- **测试**：`tests.test_live_captions` 新增 7 项（假 UIA 树：Ready 语言解析、Continue 自动点击后读取语言、
  下载/设置页报错含 Win+Ctrl+L、无提示不抛、`parse_ready_language` 中英文、`wlc_language_matches` 中英日韩/不支持语种/auto）；
  `tests.test_live_captions_pipeline` 新增 1 项（英语实时字幕 + 日语源语言 → 立刻提示当前语言，无文字提示带语言名）；
  i18n 510 → 511 条 + 2 条动态模板（当前语言提示、带语言的无文字提示、下载错误）。CI 仍为纯 numpy。

> 本机提示：Windows 语音识别当前只装了英语(美国)与简体中文(中国大陆)（注册表 `Speech_OneCore` 识别引擎），
> **日语未安装**。要用日语实时字幕：Win+Ctrl+L → 设置 → 更改语言 → 日语(日本) → 「是，继续」下载语言文件，
> 等下载完成；不想下载/源语言不受实时字幕支持时，把「语音识别」改选「本地流式 ASR」。
> 设好语言后，启动同传会自动点「继续」进入识别；语言不一致时主窗口状态会直接写出实际语言。

## [1.12.0] - 2026-12-19

### 语音识别大改：默认用 Windows 11 实时字幕（参考 LiveCaptions-Translator）

用户反馈本地 sherpa-onnx 流式 ASR「几乎不可用」。本轮参考 [SakiRinn/LiveCaptions-Translator](https://github.com/SakiRinn/LiveCaptions-Translator) 的做法：不再只靠那个弱流式模型，而是让 Win11 自带的 **Windows 实时字幕（Live Captions）** 做语音识别，本项目读它的文字再交给自己的翻译引擎。

- **新模块 `app/engine/live_captions.py`**：
  - `LiveCaptionsReader`：查找（或启动）`LiveCaptions.exe` → UI Automation 读 `LiveCaptionsDesktopWindow` 里的 `CaptionsTextBlock`；启动后用 `SW_MINIMIZE + WS_EX_TOOLWINDOW` 隐藏实时字幕窗口（字幕仍继续更新，LiveCaptions-Translator 同款做法）；停止恢复窗口（原来就是最小化/隐藏的保持原状）；不杀进程、不额外联网。工作线程内 `InitializeUIAutomationInCurrentThread()`；`stop()` 仅 ctypes，可从其它线程调用。`live_captions_available()` 检查 Win11 22H2+、`LiveCaptions.exe`、`uiautomation` 依赖。
  - `LiveCaptionsStream`（纯 Python、可注入时间）：把滚动全文快照切成 `partial` / 稳定完整句。处理：~500–700 字滚动缓冲裁头（开头残片按后缀丢弃，不翻半句）；**1.2 s 稳定窗口**再发 final（WLC 会晚到改标点/大小写/断句——例如 `… laptop the system runs.` 1.3 s 后改成 `… laptop. The system runs …`，实测稳定窗口后只发正确两句）；无标点半句静置 2.4 s 或超 220 字强制 flush；flush 后 WLC 补标点/续写只发新增后缀，不重复翻前缀；`reset(baseline)` 按顺序消耗旧字幕但**不会**把之后新说的相同句子永久压掉；中英文标点/换行/引号。
- **`LivePipeline` 接入**：
  - `LiveConfig` / `LiveSettings` 新增 `asr_engine`：`auto`（默认）| `live_captions` | `local`。`auto`：Win11 实时字幕可用、音源不是音频文件且未注入本地 ASR 时用 WLC，否则走原本地路径；`live_captions` 强制 WLC；`local` 原样。
  - WLC 模式**不建音频源、不加载本地 ASR、不起采集线程、不加载 TTS**；只起 `live-asr`（读实时字幕）+ `live-mt` + `live-echo` 线程。翻译仍走原 `_submit` / `_finish_utterance` / `_mt_loop`，`refine` / 翻译引擎 / 字幕 / 会话历史 / 导出均照常。
  - 该模式下语音朗读、B站语音直译（S2TT）、语音译语音（S2ST）不生效（无音频/避免回环），启动时会给出状态并在界面把相关控件置灰。WLC 会自带标点，`_apply_punctuation` 在 WLC 模式跳过。
  - **auto 运行期回退**：`reader.start()` 抛 `LiveCaptionsError` 时，状态提示「Windows 实时字幕不可用，回退本地流式 ASR：…」，就地加载本地 ASR/音源并继续（显式 `live_captions` 不静默回退，直接报错）。
  - 8 s 没读到任何新字幕 → 一次性提示检查实时字幕语言/是否在播放/是否已启用；停止时把未完成 partial 强制 flush 成 final（显式停止时该尾句的翻译与本地模式一样尽力而为）。
  - 真实端到端（本机）：`LivePipeline(asr_engine="live_captions", src_lang=en)` + 播放 `assets/demo_en.wav` → WLC 识别 4 句（含大小写/标点）→ NLLB 翻 4 句成功、0 错误；从说完到出译文约 2 s（含 1.2 s 稳定窗口），翻译 0.38–0.81 s。
- **同传页 UI**：新增「语音识别」下拉：`自动（优先 Windows 实时字幕）` / `Windows 实时字幕（推荐，Win11）` / `本地流式 ASR（sherpa-onnx）`；下方两行动态提示（详情在 tooltip）：实时字幕语言需与「源语言」一致（Win+Ctrl+L 可打开）、音频由实时字幕自己决定（默认系统声音）、本页音源/设备/电平/朗读不生效；不可用、音频文件、自动回退各有说明。WLC 计划时 TTS / 语音译文字 / 语音译语音控件置灰（选回本地即恢复）；同时加强浅/深色主题下 `QComboBox`/`QCheckBox` 禁用态对比（文字 alpha 0.38 + 更淡底色/边框），此前禁用几乎看不出。页面副标题更新为「Windows 实时字幕 / 本地流式 ASR → 翻译 → 双语字幕」；默认窗口 `1180×820 → 1180×900` 以容纳新增行 + 两行提示并保持「最近字幕」4 条与卡片底边在首屏完整可见（README 截图已重生成）。WLC 模式下不再因「未选窗口/文件」阻止开始（音频由实时字幕接管）。
- **依赖 / 打包**：新增 `uiautomation>=2.0.29`（Apache-2.0，Windows only；仅依赖 comtypes）；`SimulTranslate.spec` `collect_all('uiautomation')`；README / THIRD_PARTY_NOTICES / requirements.lock 同步。
- **测试**：`tests/test_live_captions.py` 25 项（真实录制 109 个 WLC 快照回放 + 稳定/修订/裁头/idle flush/基线/重复/中文/超长/异常输入；真实 reader 往返默认 skip、`SIMUL_TEST_WLC=1` 本机通过）；`tests/test_live_captions_pipeline.py` 10 项（WLC 路径、线程数、不加载 ASR/TTS、不 `say`、stop flush、无文字提示、模式矩阵、auto 回退本地、显式失败不回退等）；与 `test_live_silence`/`test_window_audio` 合并 106 项 OK。CI 的 numpy-only `test` job 增加这两个模块。

> 说明：首次用实时字幕需在 Windows 里启用（`Win+Ctrl+L`）并按提示下载语言；**实时字幕的识别语言要在 Windows 实时字幕设置里改成与「源语言」一致**（程序不代改 Windows 设置）。它按自己的音频设置收听（默认系统声音，可在实时字幕设置里勾麦克风），不遵循本页的窗口声音/音频文件/设备；要只抓某窗口或用音频文件请把「语音识别」切到「本地流式 ASR」。Win10 / 没有实时字幕时「自动」回退本地 sherpa-onnx。

## [1.11.0] - 2026-12-18

### 覆盖原文的屏幕翻译：只渲染，鼠标仍点原窗口

按用户要求，把「覆盖原文」的屏幕翻译改成**纯显示层**：译文照常画在原文上，但鼠标点击、拖动、滚轮都落到下面的原窗口，覆盖层不抢焦点。

- **沉浸式覆盖层（OverlayWindow）**：始终使用 `Qt.WindowTransparentForInput | WindowDoesNotAcceptFocus`（Windows 上为 `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_LAYERED`）+ `WA_ShowWithoutActivating` / `WA_TransparentForMouseEvents`；不再按文字块设 mask、不再 `activateWindow()/setFocus()`，右键菜单与 Esc 处理移除。**一次性覆盖与持续覆盖现在都是真·鼠标穿透**——此前「持续覆盖」只设了 Qt 属性，在 Windows 顶层窗口上没有 `WS_EX_TRANSPARENT`，实际并不能穿透；一次性覆盖更是会接住点击/焦点。
- **面板覆盖原文（整块不透明）**：`ScreenPanel.set_render_only(True)` 在 cover 模式切到同样的透明输入样式（退出覆盖时恢复交互并清除 `WS_EX_TRANSPARENT`）；覆盖时隐藏标题/「原文」/关闭按钮，不再是可点击的交互层。
- **新的隐藏/刷新出口**：屏幕翻译页「显示与控制」新增 **「隐藏覆盖层」** 按钮（覆盖层可见时才出现/可用，平时隐藏；持续覆盖时点它会停止屏幕翻译）。覆盖层不再响应右键/Esc；再点一次「覆盖原文（沉浸式）」可重新识别并覆盖。面板覆盖用主窗口「隐藏悬浮面板」或取消勾选退出。
- 新增 `OverlayWindow.visibilityChanged(bool)`，主窗口借此联动按钮；`set_click_through()` 保留为兼容旧调用（始终为穿透）；`_update_mask()` 现在只清 mask。
- **真实输入验证**：新增 `tests/test_click_through.py`（10 项）——Windows 交互式桌面下用 `SetCursorPos` + 真实 `mouse_event` 先点压在目标窗口上方的覆盖层/覆盖面板，断言下层窗口收到点击且成为前台、`WindowFromPoint` 命中下层窗口、显示覆盖层前后原窗口焦点不变、exstyle 带 `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE`、退出覆盖后 transparent 位清除；offscreen/CI 下真实输入与 exstyle 用例自动 skip（其余 flags/主窗口联动仍跑）。`tests.test_click_through` 已加入 CI `ui-smoke` job。
- 文档：README 覆盖原文交互说明由「右键刷新 / Esc 关闭」改为纯渲染 + 主窗口控制；ARCH/README/CONTRIBUTING 更新；i18n 488 → 492 条（新增「隐藏覆盖层」「覆盖层已隐藏」及新 tooltip）。

## [1.10.0] - 2026-12-18

补齐上一版标注为「未做 / 实验性 / 部分」的项目：演示 GIF 换新、界面语言默认跟随系统、英文动态文案、文件级增量更新、自签名代码签名。

### 界面与语言
- **界面语言默认跟随系统**：设置页「界面语言」改为 **跟随系统（默认）/ 中文 / English**（重启生效）。`system_language()` 用 Windows `GetUserDefaultUILanguage` 判断（英文系统 → English，其余 → 中文），非 Windows/调用失败退回 `locale` 与 `LANG`；旧配置里已手选的中文/English 继续保留；`system` / `auto` / 空值走系统语言。`tests/smoke_ui.py` 截图固定中文，与 CI runner 的系统语言解耦。
- **英文界面动态文案补齐**：`EN_MESSAGES` 451 → 488 条，并新增 `tr_dynamic()`（精确匹配 + 42 条有序正则模板）。主窗口 84 处运行时 `setText` 改走它：同传/屏幕的运行状态、开始/停止按钮、标题状态、识别中、错误、静音暂停/恢复、无声音提示、模型状态 chip 与汇总/提示、下载进度、更新提示、热键状态与横幅、延迟、导航提示、版本标签、区域信息等。中文默认行为逐字节不变。仍为中文：日志、用户/引擎数据（识别文本、窗口标题、设备名）、历史/阅读器窗口与少量不常用弹窗。
- **README 演示 GIF 重制**：`docs/img/demo_live.gif` 换成用真实 `SubtitleWindow` 逐帧合成的 Fluent 深色演示（1280×600，21 帧，6.36 s，683 KB）：新图标页眉、真实圆角字幕卡三句渐进、底部进度条与「示例字幕 · 非真实会议内容」；无用户名/设备/路径。可运行 `tools/make_demo_gif.py` 重生成。

### 更新
- **文件级增量更新**：新增 `app/update_patch.py` 与 `tools/make_patch.py`。Release 额外发布 `SimulTranslate-v{TO}-from-v{FROM}-patch.zip`（只含变更/新增文件 + 强制包含的 `SimulTranslate.exe` + 根 `patch-manifest.json`，并附 `.sha256`）。客户端 `check_for_update` 按精确版本匹配补丁资产（beta 预发布版本同样支持）；`install_update` 优先下载并校验补丁（用补丁自己的 `.sha256`，绝不复用完整包哈希）→ 校验清单与解压树 → `robocopy` 覆盖后按删除清单删除旧文件 → 重启。补丁下载/校验/解压/清单任一步失败自动清理并回退完整包；没有补丁字段时完全是旧流程。删除清单由纯 ASCII 批处理读取 UTF-8 列表，支持中文、空格与 `&` 文件名。实测新增 18 个用例（`tests.test_update` 52 → 70，全部通过）。本次已生成并附上 `SimulTranslate-v1.10.0-from-v1.9.0-patch.zip`；**v1.9.0 客户端还没有补丁代码，会走完整包**，自动消费补丁从已含本代码的 v1.10.0 起的下一次更新开始。

### 签名
- **自签名代码签名**：生成项目自签名代码签名证书（`CN=Linxi2134 SimulTranslate (self-signed)`，RSA 3072 / SHA-256），用 `signtool.exe` + RFC 3161 时间戳为 `SimulTranslate.exe` 与安装程序 `setup.exe` 做了 Authenticode 签名；公钥证书随 Release 上传为 `SimulTranslate-code-signing.cer`，愿意信任的用户可把它导入「受信任的根证书颁发机构」后校验签名。**这是自签名证书，不是受信任 CA 证书**，SmartScreen 仍可能提示未知发布者；要彻底消除需购买受信任证书后设置 `SIMUL_SIGN_PFX`/`SIMUL_SIGN_PASSWORD` 重签。
- `tools/release.py` 查找 signtool 时自动搜索 Windows Kits 的 x64 目录（不再要求它在 PATH 中）；私钥 PFX 与口令保存在本机 `%LOCALAPPDATA%\SimulTranslate-signing\`，**不进入仓库/Release**；只有公开 `.cer` 随 Release 发布。`tools/build_installer.py` 对 setup.exe 同样签名。

### 工程 / 文档
- 测试：`tests.test_update` 70 项（新增 18 项覆盖补丁生成、清单安全、资产匹配、缓存、增量安装、删除列表、回退完整包等）；`tests.test_i18n` 49 项（新增动态模板、系统语言、主窗动态文案英文/中文默认）。
- 修复 Qt 测试卫生：英文界面 MainWindow 测试清理时显式处理 `DeferredDelete`，避免后续主题测试 `setStyleSheet` 被残留窗口拖慢/卡住。
- 文档：README / ARCH / CONTRIBUTING / SECURITY 同步语言默认、增量补丁、自签名与演示 GIF 说明；目录树加新模块；README 资产名更新为 v1.10.0。

## [1.9.0] - 2026-12-18

补齐上一版未做的项目，并解决「语音翻译有时候不生效（识别不到语音）」。

### 新增功能
- **窗口声音（按窗口抓取音频）**：同传页「音源」新增「窗口声音」，在「音频窗口」下拉里选一个打开的窗口（标题 + 进程，可刷新）。用 Windows WASAPI 进程回环（`proc-tap`）只捕获该窗口所在进程播放的声音；进程回环不可用时自动回退到该进程正在使用的扬声器端点（`pycaw` 会话→端点映射），再回退默认扬声器；启动状态会写明回退原因。窗口列表、已选窗口关闭后的提示、配置持久化与「设备」行按音源切换均已完成。
- **识别不到语音的修复与提示**：静音自动暂停的恢复阈值从 0.01（≈-40 dBFS）降到 0.004（≈-48 dBFS，带相对阈值），并要求连续 2 块确认；恢复后 3 秒保护期防乒乓；确认恢复时把候选声音块补喂 ASR，不丢句首。新增 8 秒无声音提示（区分系统声音 / 窗口声音），提示检查播放设备或改用窗口声音；`pause_on_silence=False` 时也会提示。此前安静的语音或低音量回环在暂停后再也无法恢复，是「有时识别不到语音」的主要原因。
- **国风配色 + 高对比度主题（共 14 套可选）**：沿用图中建议的石榴裙/明月珰、雪青/紫罗兰、浅云/东方既白，另加竹青·新绿、鹅黄·春晓、靛青·月白、黛色·墨紫、鸦青·琥珀、松花·墨绿，以及 **高对比度·亮 / 高对比度·暗**。全部通过 WCAG 对比度校验（正文 ≥12.9:1；高对比度正文 21:1、on-primary ≥10:1、muted ≥10.4:1、边框 ≥3:1），高对比度有实色描边加强层；设置页下拉与标题栏主题菜单自动列出全部 14 项，`docs/theme-gallery.md` 为配色索引。
- **更新后显示更新日志**：启动时发现版本变化（自动更新记录的待展示说明，或上次运行版本与当前不同）弹出「更新内容 · vX」对话框（`QTextBrowser` 渲染 Markdown）；同一版本只显示一次；全新安装首轮不弹；状态存 `%APPDATA%\SimulTranslate\update_notes.json`（原子写、坏文件容忍）；设置页「查看更新日志」可看随包的 `CHANGELOG.md`（已打入 EXE）。
- **更新通道**：设置页「更新通道」稳定版 / 测试版（beta）。stable 只收正式版；beta 同时收预发布版并按语义版本排序（`beta.1 < beta.2 < beta.10 < rc.1 < 正式`）；缓存按通道隔离，未知值回退 stable。另加 **已校验完整包复用**：重试同一版本且 SHA-256 一致时不再重复下载 195 MB 整包（是缓存复用，不是二进制差分）。
- **启动加载动画**：启动先显示自绘 Splash（主题色圆角卡片、新 App 图标、标题与版本胶囊、呼吸声波、不定进度光条、状态行），主窗口显示后约 180 ms 淡出；规避了 `QSplashScreen` 自带 1 秒阻塞；启动前先套用户保存的主题（深色/国风用户第一帧即正确配色）；`--offscreen` 不显示。
- **新应用图标**：靛青→青绿渐变 + 双对话气泡（深靛青气泡白 A、月白气泡「译」）；16/20/24 px 使用纯色底简化版、32–256 px 使用完整双气泡，共 9 个尺寸 ICO + 512 px PNG；标题栏 Logo 与托盘图标改用新图标，`tools/make_icon.py` 可重建。
- **英文界面（实验性）**：设置页新增「界面语言」中文 / English（重启生效）。主窗口、首次使用向导、主题菜单、托盘等静态文案共 451 条英文翻译（含 14 个主题名、3 步向导、热键动作）；动态状态、模型状态、日志与部分消息框仍为中文（README 已注明）。
- **安装器**：新增 `installer/SimulTranslate.iss` 与 `tools/build_installer.py`，产出 `SimulTranslate-vX.Y.Z-setup.exe`（默认每用户目录 `%LOCALAPPDATA%\Programs\SimulTranslate`，可选桌面快捷方式，带卸载项；不包含模型），同 Release 上传并附 `.sha256`；CI 手动打包 job 也会构建安装包。
- **代码签名支持**：`tools/release.py` / `tools/build_installer.py` 在提供 `SIMUL_SIGN_PFX`、`SIMUL_SIGN_PASSWORD`（可选 `SIMUL_SIGNTOOL`、`SIMUL_SIGN_TS`）时调用 `signtool` 做 Authenticode 签名；未配置证书时跳过并提示。**官方构建目前未签名**（没有受信任证书）。

### 工程 / 文档
- CI：numpy-only 测试新增 `test_theme_palettes`、`test_window_audio`、`test_i18n`；`ui-smoke` 增加 `test_first_run` / `test_splash` / `test_i18n`；手动打包 job 增加 Inno Setup 安装器构建与产物上传。
- `requirements.txt` 增加 `proc-tap`、`pycaw`、`psutil`（均仅 Windows）；`SimulTranslate.spec` 收集 proc-tap 原生扩展与 pycaw/comtypes/psutil，并把 `CHANGELOG.md` 打入包。
- 文档：README / ARCH / CONTRIBUTING / SECURITY 更新，新增 `docs/theme-gallery.md`；README 截图按新图标与新设置项重新生成。

## [1.8.0] - 2026-12-18

功能版本：新增窗口捕捉、术语表、整句补标点、会话历史与导出、首次使用向导、单实例 / 日志轮转 / 诊断导出，并补齐发布工程。

### 新增功能
- **捕捉指定窗口**：屏幕翻译页新增「捕捉窗口」下拉（标题 + 进程，可刷新），持续捕捉目标窗口客户区并自动跟随窗口移动 / 缩放；PrintWindow 取图（浮窗遮挡不影响），全屏独占等抓不到时回退屏幕 BitBlt；窗口最小化 / 关闭时给出中文状态提示，不报错。重新框选或应用区域预设自动切回框选模式。
- **音频电平与静音暂停**：同传页实时显示输入电平条（-60 dBFS ~ 0 dBFS 映射，约 12 次/秒）；连续静音约 6 秒自动暂停向 ASR 喂数据（省 CPU），检测到声音后重建断句并恢复；静音暂停可关闭，运行中切换下一块生效。
- **整句自动补标点**：最终整句（committed / 整句精修 / MT 输入 / S2TT）按中英规则补逗号与句号 / 问号，英文句首大写；幂等、不改写已有标点、不处理 partial；可在设置页关闭。
- **术语表**：支持 TSV / CSV / JSON，译文输出后按最长源词优先、单遍不连锁替换，可选第 3 列按目标语言过滤；同传与屏幕翻译共用（`HybridTranslator` 统一出口）；设置页启用 / 选择文件并显示加载状态；仓库附 `docs/glossary.example.tsv`。
- **会话历史与导出**：会话结束自动保存历史（`%APPDATA%\SimulTranslate\history`，默认最多 20 份，可调 / 可关，原子写且容忍坏文件）；「导出 ▾」支持 SRT / TXT / Markdown / JSON 与复制全部；「历史…」对话框可预览、导出、删除、打开目录。
- **首次使用向导**：首次启动 3 步引导——音源说明 → 模型就绪检查（缺必需模型可「去下载模型」）→ 热键速览 / 开始同传；完成、跳过或关闭都只记一次；设置页「首次使用向导」可重看。
- **区域预设**：把当前选区存为命名预设，下拉一键应用；可删除，随配置持久化。
- **OCR 语言可选**：自动（英文优先 Windows OCR）/ 仅 RapidOCR（中英混合）/ 已安装的 Windows OCR 语言（本机实测 en-US、ja、zh-Hans-CN）；显式选择非英文标签时可对任意文本走 Windows OCR，未安装标签回退自动；OCR 缓存键含语言，换语言重建引擎；下次开始生效。
- **热键冲突提醒条**：启动 / 重新注册后若有全局热键未注册，顶部提醒条列出并可一键跳「设置 → 热键」聚焦首个冲突项；可「知道了」本次不再提醒（改键后重新提示）。
- **托盘菜单**：显示主窗口、开始 / 停止同传、开始 / 停止屏幕翻译、屏幕翻译一次、字幕与面板显隐、退出。
- **诊断与日志**：`app.log` 改为 5 MB × 5 份轮转；设置页「导出诊断信息」或命令行 `--diagnostics [PATH]` 生成 zip（版本、系统、Python / Qt、模型状态、GPU、磁盘、日志尾部；用户名路径脱敏；不含字幕 / 录音 / 配置全文）。
- **单实例**：重复启动时通知已运行实例还原主窗口后退出（QSharedMemory + QLocalServer）；`SIMULTRANS_ALLOW_MULTI=1` 可多开，`--offscreen` 不受限。
- **减少界面动画**：设置页可关字幕窗空闲淡出，到点直接隐藏。
- **键盘可达性**：按钮 / 输入控件 Tab 焦点环、复选框焦点着色；标题栏自绘按钮与输入电平条设可访问名称。
- **设置页新增**：许可与第三方声明对话框（读随包的 `LICENSE` 与 `THIRD_PARTY_NOTICES.md`）、导出诊断信息、首次使用向导入口。

### 修复与改进
- 录音设备瞬时读错误不再直接终止采集：重试 3 次，仍失败才报错；`record()` 返回 `None` 时安全跳过。
- 麦克风设备选择限定 `include_loopback=False`，找不到或类型不符时回退默认设备，不再误选回环设备。
- 窗口模式按 PrintWindow 抓图时不涂黑任何浮窗矩形；仅当走了屏幕 BitBlt 回退才按 `exclude_rects` 避让。
- `ScreenPipeline._setup` 调用 `get_ocr(..., windows_lang=...)` 不兼容时回退旧两参签名（兼容旧 `model_cache`）。
- 更新包校验收紧：Release 有同名 `<zip>.sha256` 资产或 `ReleaseInfo.sha256` 时，下载后核对 SHA-256，不匹配 / 无法读取则报错并删除坏包；没有校验资产时保持旧行为。
- 尺寸框 / 窗口列等新控件加入后重新核对屏幕页、设置页排版与表格最小高度（冒烟含 1180×820 与日志卡展开）。

### 工程与发布
- 新增 `pyproject.toml`（ruff，`E9`/`F` 等规则当前全绿）与 `.pre-commit-config.yaml`；`.github/workflows/ci.yml` 改为 lint + numpy-only 单元测试 + 离屏 UI 冒烟三 job，`workflow_dispatch` 额外打包（不发布）。
- 新增 `tools/release.py`：PyInstaller 构建 → 正斜杠 zip（顶层 `SimulTranslate/`）→ 写 `<zip>.sha256` → 可选 `gh release create/upload`（`--skip-build` / `--no-publish` / `--dry-run` / `--notes`）。
- 新增 `SECURITY.md`、`.github/ISSUE_TEMPLATE/{bug_report,feature_request}.md`、`.github/pull_request_template.md`、`requirements.lock`、`CHANGELOG.md`、`docs/glossary.example.tsv`；README / ARCH / CONTRIBUTING 同步更新并重生成脱敏截图。

## [1.7.5] - 2026-12-13

引擎与控制器缺陷修复，界面细节优化。

## [1.7.4] - 2026-12-05

模型目录可自定义；模型下载支持多线并发与断点续传。

## [1.7.3] - 2026-12-05

新增应用图标、页面拖动、模型页下载进度与更新提示。

## [1.7.2] - 2026-12-05

界面整体重做，采用 Windows 11 Fluent 风格。

## [1.7.1] - 2026-11-28

持续覆盖模式随屏幕刷新；鼠标穿透，截图自动排除自身窗口。

## [1.7.0] - 2026-11-28

沉浸式覆盖层：按段落覆盖原文，保留页面其它内容。

## [1.6.0] - 2026-11-28

整页翻译阅读模式：段落化、双语对照、字号调整、复制、置顶与重新识别。

## [1.5.0] - 2026-11-28

本地模型准备状态显示：状态栏总览、设置页详情与预热。

## [1.4.0] - 2026-11-28

自动下载安装开关；接入 B 站 S2TT/S2ST 语音译文字与语音译语音。
