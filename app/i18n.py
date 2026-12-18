"""英文界面静态文案（实验性）。

把主窗口 / 首次使用向导上的 **静态** 文案用一张「中文原文 → 英文」精确匹配表
翻成英文；运行期动态设置的状态 / 进度文案由 :func:`tr_dynamic` 处理（先精确匹配同一张表，
再套一小批有序模板）。日志与部分消息框正文仍然保持中文（见 README 的实验性说明）。

用法::

    from app.i18n import apply_language, tr
    from app.i18n import tr_dynamic

    apply_language(self, self.settings.language)   # 构建完界面后调用一次
    label.setText(tr("检查更新", self.settings.language))
    status.setText(tr_dynamic(f"识别中：{text}", self.settings.language))

设计取舍：

- 只做 中文 → 英文 的单向精确匹配。未收录的文案原样保留；绝不改 objectName、
  信号或布局，也不翻译用户数据（设备名、窗口标题、历史记录等）。
- 模块顶层不导入 PySide6，``import app.i18n`` 在没有 Qt 的 CI 里也能用；
  ``apply_language`` 被调用时才延迟导入 Qt 控件类型。
- 再次应用英文时文本已经是英文，不在中文表里，因此天然幂等（第二次返回 0）。
- 英文界面目前不反向翻译回中文：切回中文需要重启（配置本身也注明重启生效）。
"""
from __future__ import annotations

import re
from typing import Any

__all__ = [
    "LANGUAGES",
    "DEFAULT_LANGUAGE",
    "EN_MESSAGES",
    "system_language",
    "normalize_language",
    "tr",
    "tr_dynamic",
    "apply_language",
]

#: 设置页「界面语言」下拉可用的选项（值是中文自称，英文界面下由本模块翻译）
LANGUAGES: list[tuple[str, str]] = [("system", "跟随系统"), ("zh", "中文"), ("en", "English")]
DEFAULT_LANGUAGE = "system"

#: 向导热键速览里「热键被占用」的后缀（main_window._hotkey_lines_for_wizard 拼在行尾）
HOTKEY_BUSY_SUFFIX = "（当前被占用，需改键）"

#: 形如 ``Ctrl+Alt+L    开始/停止同传`` 的一行热键说明：组合键 + 2 个以上空白 + 说明
_HOTKEY_LINE_RE = re.compile(r"^([A-Za-z0-9+]+)(\s{2,})(.+)$")

# ---------------------------------------------------------------------------
# 翻译表：中文原文（与控件文字逐字一致）→ 英文
# 分组顺序：产品与导航 / 同传页 / 屏幕翻译页 / 模型页 / 设置页 / 表格与历史 /
#          提示条与更新 / 首次使用向导 / 下拉选项（语言、主题、预设、热键、模型）
# ---------------------------------------------------------------------------
EN_MESSAGES: dict[str, str] = {
    # ---- 产品名、标题栏、导航、底部状态 ----
    "同传小译": "SimulTranslate",
    "同传小译 · 本地实时同传": "SimulTranslate · Local Live Interpreting",
    " · 本地实时同传": " · Local Live Interpreting",
    "同传": "Live Interpreting",
    "同传中": "Interpreting",
    "同传 + 屏幕翻译": "Live + Screen",
    "同声传译": "Live Interpreting",
    "屏幕翻译": "Screen Translation",
    "屏幕翻译中": "Screen Translating",
    "模型": "Models",
    "设置": "Settings",
    "外观": "Appearance",
    # 设置页新增「界面语言」一行时可直接复用（lead 接线用；英文界面下中文选项显示为 Chinese）
    "界面语言": "Interface Language",
    "语言": "Language",
    "简体中文": "Chinese (Simplified)",
    "界面语言（重启后生效）": "Interface Language (restart to apply)",
    "重启后生效": "Takes effect after restart",
    "重启后生效。": "Takes effect after restart.",
    "更改后需重启生效": "Restart to apply changes",
    "更改后需重启程序": "Restart the app to apply changes",
    "更改界面语言后需重启程序才能生效。": "Restart the app for the new interface language to take effect.",
    "切换后重启程序生效。English 覆盖主窗口 / 首次使用向导的静态界面；动态状态、日志与部分弹窗提示仍为中文（实验性）": (
        "Restart the app to apply. English covers the static interface of the main window and the setup wizard; "
        "dynamic status, logs, and some dialog prompts remain Chinese (experimental)."
    ),
    "空闲": "Idle",
    "就绪": "Ready",
    "运行中": "Running",
    "已停止": "Stopped",
    "实时识别并翻译系统声音/麦克风": "Recognize and translate system audio or microphone in real time",
    "框选屏幕区域，OCR + 翻译悬浮显示": "Select a screen region; OCR and show the translation in a floating panel",
    "本地模型状态与下载进度": "Local model status and download progress",
    "字幕样式、全局热键、模型目录": "Subtitle style, global hotkeys, and model folder",
    "模型 ?": "Models ?",
    "本地模型准备状态": "Local model readiness",
    " 模型状态": " Model status",
    "延迟  —": "Latency  —",
    "延迟  ": "Latency  ",
    "日志": "Log",
    "运行日志": "Run Log",
    "显示/隐藏运行日志": "Show or hide the run log",
    "切换外观主题": "Switch appearance theme",
    "外观：跟随系统 / 浅色 / 深色 / 国风配色 / 高对比度": "Appearance: System / Light / Dark / Chinese palettes / High contrast",
    "最小化": "Minimize",
    "最大化": "Maximize",
    "最大化或还原": "Maximize or restore",
    "关闭": "Close",
    "关闭窗口": "Close window",
    "Ctrl+Alt+S 框选\nCtrl+Alt+L 同传": "Ctrl+Alt+S  Select region\nCtrl+Alt+L  Live interpreting",
    "全局热键\nL 同传 · S 框选\nT 单次 · P 面板\nH 字幕 · Q 退出": (
        "Global hotkeys\nL  Interpreting · S  Region\nT  Once · P  Panel\nH  Subtitles · Q  Quit"
    ),
    # ---- 同传页 ----
    "Windows 实时字幕 / 本地流式 ASR → 翻译 → 双语字幕；识别与翻译默认全在本机。": (
        "Windows Live Captions / local streaming ASR → translation → bilingual subtitles; recognition and "
        "translation stay on this device by default."
    ),
    "音源与语言": "Audio Source & Language",
    "选择采集来源、语言对与翻译引擎；点开始即生效。": (
        "Choose the audio source, language pair, and translation engine; changes take effect when you press Start."
    ),
    "音源": "Audio Source",
    "设备": "Device",
    "选择文件…": "Choose File…",
    "采集设备；完整名称见下拉列表": "Capture device; see the dropdown for full names",
    "刷新": "Refresh",
    "重新列出有标题的窗口": "List windows with titles again",
    "源语言": "Source Language",
    "目标语言": "Target Language",
    "翻译引擎": "Translation Engine",
    "高质量：NLLB-600M（本地推荐，约 0.3s/句）": "High quality: NLLB-600M (local, recommended, ~0.3 s/sentence)",
    "在线·快：B站 Index-Translate-2B（约 0.2~0.4s）": "Online · Fast: Bilibili Index-Translate-2B (~0.2–0.4 s)",
    "在线·均衡：B站 Index-Translate-9B（约 0.4~0.7s）": "Online · Balanced: Bilibili Index-Translate-9B (~0.4–0.7 s)",
    "在线·预览：B站 Index-Translate-35B-A3B（较慢，质量最高）": (
        "Online · Preview: Bilibili Index-Translate-35B-A3B (slower, highest quality)"
    ),
    "快速：Opus-MT（本地，省 CPU，片段译文较粗）": "Fast: Opus-MT (local, low CPU, rougher partial translations)",
    "语音朗读译文（TTS）": "Read Translations Aloud (TTS)",
    "译文转成语音播放（MeloTTS，本地）": "Play translations as speech (MeloTTS, local)",
    "句末整句精修": "Refine Full Sentences at the End",
    "句末用整句重新翻译，更准，约 +0.3~1s 延迟": (
        "Re-translate the whole sentence at the end for better accuracy; adds about 0.3–1 s of latency"
    ),
    "语音识别": "Speech Recognition",
    "自动（优先 Windows 实时字幕）": "Auto (prefer Windows Live Captions)",
    "Windows 实时字幕（推荐，Win11）": "Windows Live Captions (recommended, Win11)",
    "本地流式 ASR（sherpa-onnx）": "Local streaming ASR (sherpa-onnx)",
    "Windows 实时字幕是 Win11 自带的语音识别：准确率高、带标点和大小写，需先在 Windows 里启用「实时字幕」并把语言设为与上方「源语言」一致。它按实时字幕自己的设置收听（默认系统声音，可在实时字幕设置里勾选麦克风），本页「音源 / 设备」、输入电平与语音朗读不生效。选「本地流式 ASR」则仍用 sherpa-onnx 与所选音源。": (
        "Windows Live Captions is the built-in speech recognition in Windows 11: accurate, with punctuation and "
        "capitalization. Enable Live Captions in Windows first and set its language to match the Source language above. "
        "It listens according to Live Captions' own settings (system audio by default; microphone can be enabled in its "
        "settings); the audio source/device, input level and TTS on this page do not apply. Choose Local streaming ASR to keep using "
        "sherpa-onnx with the selected audio source."
    ),
    "先在实时字幕设置里选与「源语言」一致的语言（Win+Ctrl+L）；音频由实时字幕决定（默认系统声音），本页音源 / 设备、电平与朗读不生效。": (
        "In Live Captions settings, choose the same language as the Source language (Win+Ctrl+L); audio is controlled "
        "by Live Captions (system audio by default), so the audio source/device, input level and TTS on this page do not "
        "apply."
    ),
    "Windows 实时字幕不可用（需要 Windows 11 22H2 及以上）；自动模式将使用本地流式 ASR。": (
        "Windows Live Captions is unavailable (requires Windows 11 22H2 or later); Auto mode will use local streaming ASR."
    ),
    "Windows 实时字幕不可用（需要 Windows 11 22H2 及以上）；请改选「本地流式 ASR」。": (
        "Windows Live Captions is unavailable (requires Windows 11 22H2 or later); please choose Local streaming ASR."
    ),
    "Windows 实时字幕不能识别音频文件；请改选「本地流式 ASR」。": (
        "Windows Live Captions cannot transcribe audio files; please choose Local streaming ASR."
    ),
    "音频文件使用本地流式 ASR（Windows 实时字幕只收听系统声音 / 麦克风）。": (
        "Audio files use local streaming ASR (Windows Live Captions only listens to system audio / microphone)."
    ),
    "语音识别：Windows 实时字幕（语言需与源语言一致）": (
        "Speech recognition: Windows Live Captions (language must match the source language)"
    ),
    "同传已开始（Windows 实时字幕）": "Interpreting started (Windows Live Captions)",
    "没有收到 Windows 实时字幕文字：请确认已在 Windows 实时字幕设置中选择与「源语言」一致的语言、正在播放音频，且已启用实时字幕": (
        "No text received from Windows Live Captions: make sure its language matches the Source language, audio is "
        "playing, and Live Captions is enabled"
    ),
    "Windows 实时字幕不能识别音频文件；请改用本地流式 ASR": (
        "Windows Live Captions cannot transcribe audio files; please use local streaming ASR"
    ),
    "Windows 实时字幕不可用：需要 Windows 11 22H2 及以上并已安装 uiautomation 依赖；可把「语音识别」改选「本地流式 ASR」": (
        "Windows Live Captions is unavailable: it requires Windows 11 22H2 or later and the uiautomation dependency; "
        "change Speech Recognition to Local streaming ASR"
    ),
    "Windows 实时字幕模式不采集音频，语音朗读不生效": (
        "Windows Live Captions mode does not capture audio; text-to-speech is disabled"
    ),
    "Windows 实时字幕模式不采集音频，B站语音直译不生效": (
        "Windows Live Captions mode does not capture audio; Bilibili S2TT is disabled"
    ),
    "Windows 实时字幕模式不采集音频，语音译语音不生效": (
        "Windows Live Captions mode does not capture audio; speech-to-speech is disabled"
    ),
    "Windows 实时字幕正在等待下载/设置语言文件：请先按 Win+Ctrl+L 打开实时字幕，在「设置 → 更改语言」里选好语言并等待下载完成，再开始同传；也可以把「语音识别」改选「本地流式 ASR」": (
        "Windows Live Captions is waiting for language files to download/be set up: press Win+Ctrl+L to open Live "
        "Captions, choose a language in Settings → Change language, wait for the download to finish, then start "
        "interpreting; or change Speech Recognition to Local streaming ASR"
    ),
    "语音译文字": "Speech → Text",
    "本地流式：ASR + 本地翻译（默认，全离线）": "Local streaming: ASR + local translation (default, fully offline)",
    "B站 S2TT-2B：语音直译字幕（在线，快）": "Bilibili S2TT-2B: speech-to-text subtitles (online, fast)",
    "B站 S2TT-9B：语音直译字幕（在线，均衡）": "Bilibili S2TT-9B: speech-to-text subtitles (online, balanced)",
    "句末把整句音频发给 B站 Index-Echo，最终字幕用 S2TT 译文替换；片段仍由本地 ASR/MT 实时显示。公开接口目前主要支持中文语音→英/日/西/韩等，英文→中文会自动回退本地整句精修。": (
        "At sentence end, the full audio is sent to Bilibili Index-Echo and the final subtitle is replaced with "
        "the S2TT translation; partial text is still shown live by local ASR/MT. The public API currently targets "
        "mainly Chinese speech → English/Japanese/Spanish/Korean, etc.; English → Chinese automatically falls back "
        "to local full-sentence refinement."
    ),
    "语音译语音": "Speech → Speech",
    "关闭（字幕模式）": "Off (subtitle mode)",
    "B站 S2ST-2B：语音译语音（在线，实验）": "Bilibili S2ST-2B: speech-to-speech (online, experimental)",
    "B站 S2ST-9B：语音译语音（在线，较慢）": "Bilibili S2ST-9B: speech-to-speech (online, slower)",
    "句末上传整句音频，播放保留音色的目标语语音；公开接口目前主要支持中文语音→英/日/西/韩，其他方向会跳过。播放期间会暂停采集以避免回环。": (
        "At sentence end, the sentence audio is uploaded and target-language speech is played with the original "
        "voice; the public API currently supports mainly Chinese speech → English/Japanese/Spanish/Korean, and "
        "other directions are skipped. Capture is paused during playback to avoid feedback."
    ),
    "控制": "Controls",
    "一键开始/停止；指标随字幕实时刷新。": "One click to start or stop; metrics refresh live with the subtitles.",
    "输入电平": "Input Level",
    "音频输入电平": "Audio input level",
    "开始同传": "Start Interpreting",
    "停止": "Stop",
    "运行时长": "Elapsed Time",
    "已翻译句数": "Sentences Translated",
    "平均延迟": "Average Latency",
    "显示字幕窗": "Show Subtitles",
    "隐藏字幕窗": "Hide Subtitles",
    "移动字幕": "Move Subtitles",
    "开启后字幕窗可拖动/滚轮缩放；完成后取消勾选恢复点击穿透": (
        "When enabled, subtitles can be dragged and resized with the mouse wheel; uncheck to restore click-through"
    ),
    "最近字幕": "Recent Subtitles",
    "原文灰 · 译文亮 · 新内容置顶": "Source in grey · translation highlighted · newest first",
    "等待字幕：点击“开始同传”后这里实时出现双语字幕": (
        "Waiting for subtitles: click “Start Interpreting” to see bilingual subtitles here in real time"
    ),
    "时间": "Time",
    "原文": "Source",
    "译文": "Translation",
    "延迟": "Latency",
    # ---- 屏幕翻译页 ----
    "框选屏幕上的字幕/文字区域，周期截图 OCR 后用悬浮面板显示译文，可覆盖原文。": (
        "Select a subtitle or text region on screen; it is captured and OCRed at an interval, and the translation "
        "is shown in a floating panel that can cover the original text."
    ),
    "区域与识别": "Region & Recognition",
    "先框选区域，再按间隔截图识别。": "Select a region first, then capture and recognize it at a fixed interval.",
    "框选区域": "Select Region",
    "尚未选择区域": "No region selected",
    "选择已保存的区域预设；保存后下次启动也能用": (
        "Choose a saved region preset; saved presets persist across restarts"
    ),
    "保存当前": "Save Current",
    "把当前选区存为一个可复用的区域预设": "Save the current selection as a reusable region preset",
    "删除": "Delete",
    "删除当前选中的区域预设": "Delete the selected region preset",
    "捕捉窗口": "Capture Window",
    "选择要翻译的窗口：持续捕捉该窗口的客户区并跟随其移动/缩放；选第一项则回到框选区域模式": (
        "Choose the window to translate: continuously capture its client area and follow it as it moves or resizes; "
        "choose the first item to go back to region selection"
    ),
    "选择要翻译的窗口，持续捕捉并跟随其移动/缩放；第一项为按框选区域（默认）": (
        "Choose the window to translate: continuously capture its client area and follow it as it moves or resizes; "
        "the first item selects a screen region (default)"
    ),
    "重新列出当前打开的窗口": "List currently open windows again",
    "整页翻译（阅读模式）": "Translate Full Page (Reader Mode)",
    "抓取当前选区，按段落翻译成可滚动文章（不占用悬浮面板）": (
        "Capture the current region and translate it paragraph by paragraph into a scrollable article "
        "(does not use the floating panel)"
    ),
    "覆盖原文（沉浸式）": "Cover Original (Immersive)",
    "把译文直接画在每个原文段落上，只遮住文字块；覆盖层是纯渲染层，鼠标穿透，点击/滚动仍作用于原窗口。再点一次可重新识别并覆盖。": (
        "Draw the translation directly over each source paragraph, covering only the text blocks. The overlay is "
        "render-only and click-through: clicks and scrolling go to the original window. Click again to re-recognize "
        "and cover."
    ),
    "高质量：NLLB-600M（本地推荐）": "High quality: NLLB-600M (local, recommended)",
    "在线·快：B站 Index-Translate-2B": "Online · Fast: Bilibili Index-Translate-2B",
    "在线·均衡：B站 Index-Translate-9B": "Online · Balanced: Bilibili Index-Translate-9B",
    "在线·预览：B站 Index-Translate-35B-A3B": "Online · Preview: Bilibili Index-Translate-35B-A3B",
    "快速：Opus-MT（更省 CPU）": "Fast: Opus-MT (lower CPU)",
    "刷新间隔": "Refresh Interval",
    " 秒": " s",
    "OCR 语言": "OCR Language",
    "自动：英文文本优先用 Windows 自带 OCR（保留空格、更快），中文/混排用 RapidOCR。仅 RapidOCR：始终用中英混合模型。其余为已安装的 Windows OCR 语言；下次开始生效。": (
        "Auto: Windows OCR is preferred for English text (keeps spaces, faster); RapidOCR is used for Chinese or "
        "mixed text. RapidOCR only: always use the Chinese/English model. Other entries are installed Windows OCR "
        "languages. Takes effect on the next start."
    ),
    "显示与控制": "Display & Controls",
    "面板可覆盖原文；也可选择同时显示识别原文。": (
        "The panel can cover the original text, or also show the recognized source text."
    ),
    "显示悬浮面板": "Show Floating Panel",
    "隐藏悬浮面板": "Hide Floating Panel",
    "显示 / 隐藏屏幕翻译的悬浮结果面板": "Show or hide the floating screen translation panel",
    "隐藏覆盖层": "Hide Overlay",
    "隐藏纯渲染覆盖层（覆盖层鼠标穿透，不能用右键/Esc 关闭）；隐藏后可再点「覆盖原文（沉浸式）」重新生成": (
        "Hide the render-only overlay (it is click-through, so right-click/Esc cannot close it); after hiding, "
        "click Cover Original (Immersive) again to regenerate"
    ),
    "覆盖层已隐藏": "Overlay hidden",
    "面板覆盖原文（整块不透明）": "Panel covers original text (opaque)",
    "面板覆盖整个选区显示译文；覆盖时为纯渲染层（鼠标穿透，点击/滚动仍作用于原窗口）。用主窗口「隐藏悬浮面板」或取消勾选退出覆盖": (
        "The panel covers the whole selected region with the translation; in cover mode it is a render-only, "
        "click-through layer (clicks and scrolling go to the original window). Use Hide Floating Panel in the "
        "main window or uncheck this option to leave cover mode"
    ),
    "面板显示识别原文": "Panel shows recognized source text",
    "持续覆盖（随屏幕刷新）": "Continuous Overlay (refreshes with the screen)",
    "用覆盖层代替悬浮面板，按刷新间隔自动更新；覆盖层纯显示、鼠标穿透（点击/滚动仍作用于原窗口）": (
        "Use an overlay instead of the floating panel, updated automatically at the refresh interval; the overlay "
        "is render-only and click-through (clicks and scrolling go to the original window)"
    ),
    "开始": "Start",
    "最近 OCR 结果": "Recent OCR Results",
    "按行显示识别原文与译文": "Show recognized source and translation line by line",
    "等待识别：框选区域并开始后这里显示 OCR 原文与译文": (
        "Waiting for recognition: select a region and press Start to see OCR source text and translations here"
    ),
    "自动（英文优先用 Windows OCR）": "Auto (Windows OCR preferred for English)",
    "仅 RapidOCR（中英混合）": "RapidOCR only (Chinese + English)",
    "框选区域（默认）": "Selected region (default)",
    "选择要抓取声音的窗口…": "Choose a window to capture audio from…",
    "选择区域预设…": "Choose a region preset…",
    "暂无区域预设": "No saved region presets",
    "未命名": "Untitled",
    "正在生成覆盖层…": "Generating overlay…",
    "请先框选屏幕区域": "Select a screen region first",
    "区域框选模块未就绪": "Region selection is not available yet",
    "未检测到可覆盖的文字": "No text found to cover",
    # ---- 模型页 ----
    "本地模型的准备状态与下载进度；全部就绪后同传与屏幕翻译都能离线运行。": (
        "Readiness and download progress of local models; once everything is ready, live interpreting and screen "
        "translation can run offline."
    ),
    "存储位置": "Storage Location",
    "模型必须放在纯 ASCII 路径下，下载后自动解压到此处。": (
        "Models must be stored on an ASCII-only path; downloads are extracted here automatically."
    ),
    "打开目录": "Open Folder",
    "更改目录…": "Change Folder…",
    "把模型放到其它磁盘（必须是纯 ASCII 路径）": "Store models on another drive (path must be ASCII-only)",
    "重新检测": "Recheck",
    "清理未完成": "Clean Up Incomplete",
    "删除 .part 临时文件与损坏的压缩包": "Delete .part temporary files and damaged archives",
    "下载全部缺失": "Download All Missing",
    "全部已就绪": "All Ready",
    "取消": "Cancel",
    "多线下载": "Parallel Downloads",
    "同一个文件用几个连接并发下载；1 = 单线。受服务器是否支持 Range 与带宽限制": (
        "Number of concurrent connections per file; 1 = single connection. Limited by server Range support and bandwidth"
    ),
    "连接越多越快，但会占用更多带宽": "More connections can be faster but use more bandwidth",
    "模型列表": "Model List",
    "状态实时刷新": "Status updates live",
    "下载源：GitHub Releases / HuggingFace（失败自动切 hf-mirror）；支持断点续传与多线下载，可随时关闭窗口。": (
        "Download sources: GitHub Releases / HuggingFace (falls back to hf-mirror on failure); resumable and "
        "multi-connection downloads; you can close the window at any time."
    ),
    "下载": "Download",
    "检测中": "Checking",
    "下载中": "Downloading",
    "随程序提供": "Bundled",
    "已加载": "Loaded",
    "加载中": "Loading",
    "在线": "Online",
    "已下载": "Downloaded",
    "未下载": "Not Downloaded",
    "已就绪": "Ready",
    "连接中": "Connecting",
    "已取消": "Cancelled",
    "正在下载，可继续使用其它功能…": "Downloading; you can keep using other features…",
    "正在取消…": "Cancelling…",
    "下载结束，已重新检测模型状态。": "Download finished; model status was checked again.",
    "没有需要清理的临时文件": "No temporary files to clean up",
    "语音识别 ASR": "Speech Recognition (ASR)",
    "sherpa-onnx Zipformer 中英双语流式识别": "sherpa-onnx Zipformer bilingual Chinese/English streaming recognition",
    "翻译 NLLB-600M": "Translation NLLB-600M",
    "CTranslate2 int8，质量优先（默认引擎）": "CTranslate2 int8, quality first (default engine)",
    "快速翻译 Opus-MT": "Fast Translation Opus-MT",
    "中英双向 CTranslate2 int8，省 CPU": "Bidirectional Chinese/English CTranslate2 int8, low CPU",
    "语音合成 TTS": "Speech Synthesis (TTS)",
    "MeloTTS 中英混读，语音朗读译文用": "MeloTTS mixed Chinese/English reading for spoken translations",
    "文字识别 OCR": "Text Recognition (OCR)",
    "RapidOCR / Windows OCR，随程序提供": "RapidOCR / Windows OCR, bundled with the app",
    # ---- 设置页：外观 ----
    "字幕外观、全局热键与模型目录；保存后立即生效。": (
        "Subtitle appearance, global hotkeys, and model folder; changes take effect after saving."
    ),
    "主题即点即换；界面预设同时调整字幕与面板的字号、透明度。": (
        "Themes apply instantly; interface presets also adjust subtitle and panel font size and opacity."
    ),
    "界面主题": "Interface Theme",
    "界面预设": "Interface Preset",
    "减少界面动画（字幕窗直接显隐，不做淡出）": "Reduce UI animations (show/hide subtitles instantly, no fade)",
    "对动画敏感或远程桌面场景可开启；不影响功能": (
        "Useful for motion sensitivity or remote desktop; does not affect functionality"
    ),
    # 界面主题（theme.THEME_CHOICES）
    "跟随系统": "Follow System",
    "浅色": "Light",
    "深色": "Dark",
    "石榴裙 · 暖纸": "Pomegranate · Warm Paper",
    "雪青 · 紫罗兰": "Snow Lilac · Violet",
    "浅云 · 东方既白": "Pale Cloud · Dawn Blue",
    "竹青 · 新绿": "Bamboo Green",
    "鹅黄 · 春晓": "Goose Yellow · Spring Dawn",
    "靛青 · 月白": "Indigo · Moon White",
    "黛色 · 墨紫": "Ink Violet",
    "鸦青 · 琥珀": "Crow Blue · Amber",
    "松花 · 墨绿": "Pine Flower · Ink Green",
    "高对比度 · 亮": "High Contrast · Light",
    "高对比度 · 暗": "High Contrast · Dark",
    # 界面预设（app.config.UI_PRESET_LABELS）
    "标准（默认）": "Standard (Default)",
    "大字幕": "Large Subtitles",
    "极简（仅译文）": "Minimal (Translation Only)",
    "影院（大屏/投影）": "Cinema (Large Screen / Projector)",
    # ---- 设置页：字幕与屏幕 ----
    "字幕与屏幕": "Subtitles & Screen",
    "字幕窗字号/位置/行数；改动可先预览再保存。": (
        "Subtitle font size, position, and line count; preview changes before saving."
    ),
    "字号": "Font Size",
    "不透明度": "Opacity",
    "位置": "Position",
    "最大行数": "Max Lines",
    "空闲自动隐藏": "Auto-hide When Idle",
    "空闲多少秒后隐藏字幕窗；0 表示不隐藏": (
        "Seconds of inactivity before hiding subtitles; 0 means never hide"
    ),
    "预览字幕样式": "Preview Subtitle Style",
    "字幕显示原文": "Show Source Text in Subtitles",
    "字幕窗点击穿透（关闭后可拖动定位）": "Click-through Subtitles (turn off to drag into position)",
    "底部": "Bottom",
    "居中": "Center",
    "顶部": "Top",
    "自定义（拖动）": "Custom (Drag)",
    # ---- 设置页：识别、术语与记录 ----
    "识别、术语与记录": "Recognition, Glossary & History",
    "静音暂停、整句标点、术语表与历史记录；保存后生效。": (
        "Silence pause, sentence punctuation, glossary, and history; changes take effect after saving."
    ),
    "整句字幕自动补标点（流式识别本身不输出标点）": (
        "Add punctuation to final sentences (streaming recognition outputs none)"
    ),
    "只对最终整句生效，片段字幕保持原样；已有标点不会重复加": (
        "Applies only to final sentences; partial subtitles are unchanged, and existing punctuation is not duplicated"
    ),
    "长时间静音自动暂停识别（有声音时自动恢复）": (
        "Pause recognition during long silence (resume automatically when audio returns)"
    ),
    "静音约 6 秒后暂停识别以省 CPU；恢复时重建断句，不会把两句话粘在一起": (
        "Pauses recognition after about 6 seconds of silence to save CPU; sentence segmentation restarts on resume "
        "so utterances are not merged"
    ),
    "术语表文件": "Glossary File",
    "选择 TSV / CSV / JSON 术语表（原文<TAB>译文）…": "Choose a TSV / CSV / JSON glossary (source<TAB>translation)…",
    "浏览…": "Browse…",
    "启用术语表（翻译完成后按术语表替换）": "Enable glossary (apply replacements after translation)",
    "术语表是一列「原文<TAB>译文」或 CSV/JSON；译文输出后按最长优先替换，如 AI→人工智能、SimulTranslate→同传小译": (
        "A glossary is a list of “source<TAB>translation” entries or a CSV/JSON file; translations are replaced "
        "longest-match first, e.g. AI→Artificial Intelligence, LLM→Large Language Model."
    ),
    "未配置": "Not Configured",
    "未配置术语表": "No glossary configured",
    "会话结束后自动保存到历史记录": "Save sessions to history automatically",
    "最多保留": "Keep at Most",
    " 份": " entries",
    "0 = 不自动清理（历史会一直累积）": "0 = no automatic cleanup (history keeps growing)",
    # ---- 设置页：热键 ----
    "热键": "Hotkeys",
    "格式如 Ctrl+Alt+S；支持 A-Z / 0-9 / F1-F12，需重新注册或重启生效。": (
        "Format: Ctrl+Alt+S; supports A-Z / 0-9 / F1-F12. Re-register or restart to apply."
    ),
    "点击输入框后直接按下组合键": "Click a field and press the key combination",
    "恢复默认": "Restore Defaults",
    "重新注册热键": "Re-register Hotkeys",
    "开始/停止同传": "Start/stop interpreting",
    "框选屏幕区域": "Select screen region",
    "屏幕翻译一次": "Translate screen once",
    "显示/隐藏字幕": "Show/hide subtitles",
    "显示/隐藏面板": "Show/hide panel",
    "退出程序": "Quit app",
    # 托盘菜单（QSystemTrayIcon 的 QMenu 不在主窗口子控件树里，lead 可对 tray.menu() 再调一次
    # apply_language，或直接用 tr() 设置这些动作文字）
    "显示主窗口": "Show Main Window",
    "开始 / 停止同传": "Start / Stop Interpreting",
    "开始 / 停止屏幕翻译": "Start / Stop Screen Translation",
    "显示/隐藏悬浮面板": "Show/hide floating panel",
    "退出": "Quit",
    "热键未绑定（由主程序注册）": "Hotkey not bound (registered by the main app)",
    "热键由主程序注册；保存后下次启动生效": (
        "Hotkeys are registered by the main app; saved changes take effect on the next launch"
    ),
    "（当前被占用，需改键）": " (in use — rebind)",
    # ---- 设置页：模型与存储 ----
    "模型与存储": "Models & Storage",
    "模型必须放在纯 ASCII 路径下。": "Models must be stored on an ASCII-only path.",
    "后台预热": "Warm Up in Background",
    "GPU：未检测": "GPU: Not detected",
    "打开模型目录": "Open Model Folder",
    "关闭窗口时最小化到托盘": "Minimize to Tray When Closing",
    "仅在系统托盘可用时显示": "Shown only when the system tray is available",
    # ---- 设置页：关于与更新 ----
    "关于与更新": "About & Updates",
    "从 GitHub Releases 检查新版本；自动替换仅支持 EXE 版。": (
        "Check GitHub Releases for new versions; automatic replacement is available in the EXE build only."
    ),
    "当前版本 v": "Current version v",
    "检查更新": "Check for Updates",
    "打开发布页": "Open Releases Page",
    "更新通道": "Update Channel",
    "稳定版（推荐）": "Stable (Recommended)",
    "测试版（含预发布）": "Beta (incl. Pre-releases)",
    "稳定版只提示正式版本；测试版会同时收到 GitHub 上的预发布版本，可能不稳定": (
        "Stable only notifies about official releases; Beta also receives GitHub pre-releases, which may be unstable"
    ),
    "查看更新日志": "View Changelog",
    "查看随程序附带的 CHANGELOG.md": "View the bundled CHANGELOG.md",
    "启动时自动检查更新": "Check for Updates on Startup",
    "仅检查版本，不会自动下载；发现新版本后询问": (
        "Only checks the version and does not download automatically; prompts when a new version is found"
    ),
    "发现新版本后自动下载并安装": "Automatically Download and Install New Versions",
    "勾选后不再弹窗确认：下载完成后退出、替换文件并自动重启（仅 EXE）": (
        "When checked, no confirmation dialog: exit after downloading, replace files, and restart automatically (EXE only)"
    ),
    "许可与第三方声明": "Licenses & Third-Party Notices",
    "导出诊断信息": "Export Diagnostics",
    "日志尾部、模型状态、显卡与版本信息；不含录音和字幕内容": (
        "Log tail, model status, GPU, and version info; no audio or subtitle content"
    ),
    "首次使用向导": "Setup Wizard",
    "重新查看音源选择、模型检查与热键速览的 3 步引导": (
        "Revisit the 3-step guide to audio source, model check, and hotkey overview"
    ),
    "保存配置": "Save Settings",
    "配置已保存": "Settings saved",
    # ---- 表格工具条、导出菜单、历史记录 ----
    "导出 ▾": "Export ▾",
    "把当前记录导出为 SRT / TXT / Markdown / JSON": "Export the current record as SRT / TXT / Markdown / JSON",
    "复制": "Copy",
    "复制全部原文+译文到剪贴板": "Copy all source text and translations to the clipboard",
    "历史…": "History…",
    "查看以前保存的同传 / 屏幕翻译记录": "View saved interpreting and screen translation sessions",
    "导出 SRT 字幕…": "Export SRT Subtitles…",
    "导出纯文本…": "Export Plain Text…",
    "导出 Markdown…": "Export Markdown…",
    "导出 JSON…": "Export JSON…",
    "复制全部": "Copy All",
    "还没有可导出的内容。": "Nothing to export yet.",
    "同传记录": "Interpreting Record",
    "屏幕翻译记录": "Screen Translation Record",
    "导出记录": "Export Record",
    "还没有可复制的记录": "No records to copy yet",
    "历史记录": "History",
    "选择一条历史会话查看内容": "Select a history session to view its contents",
    "导出选中…": "Export Selected…",
    "删除选中": "Delete Selected",
    "打开历史目录": "Open History Folder",
    "还没有历史记录（开始同传或屏幕翻译后自动保存）": (
        "No history yet (sessions are saved automatically after interpreting or screen translation)"
    ),
    "删除历史": "Delete History",
    "导出会话": "Export Session",
    "导出失败": "Export Failed",
    # ---- 顶部提示条、更新流程、杂项对话框 ----
    "立即更新": "Update Now",
    "稍后": "Later",
    "先收起提示，下次检查到新版本还会再提醒": (
        "Dismiss this notice; you will be reminded again on the next check"
    ),
    "忽略此版本": "Skip This Version",
    "不再提示这个版本（之后的新版本仍会提醒）": (
        "Do not show this version again (newer versions will still be announced)"
    ),
    "去设置改键": "Change Hotkeys in Settings",
    "知道了": "Got It",
    "本次不再提醒；下次启动若仍有冲突会再次提示": (
        "Do not remind me this time; the conflict will be shown again on the next launch if it persists"
    ),
    "正在检查更新…": "Checking for updates…",
    "发现新版本": "New Version Available",
    "自动更新": "Automatic Update",
    "更新": "Update",
    "下载并安装": "Download and Install",
    "正在下载更新…": "Downloading update…",
    "更新已就绪": "Update Ready",
    "继续使用": "Continue",
    "更新日志": "Changelog",
    "模型下载失败": "Model Download Failed",
    "模型状态已重新检测": "Model status refreshed",
    "已开始后台预热模型…": "Model warm-up started in the background…",
    "更改模型目录": "Change Model Folder",
    "移动模型": "Move Models",
    "移动并切换": "Move and Switch",
    "只切换目录": "Switch Folder Only",
    "目录不可用": "Folder Unavailable",
    "目录不可写": "Folder Not Writable",
    "部分文件未移动": "Some Files Not Moved",
    "正在移动模型…": "Moving models…",
    "打开所在文件夹": "Open Containing Folder",
    "确定": "OK",
    "保存区域预设": "Save Region Preset",
    "整页翻译": "Full-Page Translation",
    "覆盖原文": "Cover Original",
    "请先框选一块文章区域。": "Select an article region first.",
    "请先框选一块区域，再保存为预设。": "Select a region before saving it as a preset.",
    "请先选择音频文件": "Select an audio file first",
    "请先选择要抓取声音的窗口": "Select a window to capture audio from first",
    "请先下载缺少的必需模型": "Download the missing required models first",
    "控制器未就绪（预览模式）": "Controller not ready (preview mode)",
    "控制器未就绪（独立预览模式）": "Controller not ready (standalone preview mode)",
    "控制器未就绪：无法开始（预览模式）": "Controller not ready: cannot start (preview mode)",
    "默认系统声音": "Default system audio",
    "默认麦克风": "Default microphone",
    "默认系统声音（自动）": "Default system audio (automatic)",
    "默认麦克风（自动）": "Default microphone (automatic)",
    "选择要抓取声音的窗口：只捕获该窗口所在进程播放的声音（浏览器/播放器/会议软件）；若系统不支持进程回环，自动回退到该窗口所在的播放设备": (
        "Choose a window to capture audio from: only audio played by that window's process is captured "
        "(browser, player, meeting app); if process loopback is unsupported, audio falls back to the playback "
        "device of that window"
    ),
    # ---- 首次使用向导 ----
    "欢迎使用 同传小译": "Welcome to SimulTranslate",
    "三步完成首次设置，之后随时可以在「设置」页调整。": (
        "Complete setup in three steps; you can change these settings anytime on the Settings page."
    ),
    "① 选择音源": "① Choose Audio Source",
    "② 检查模型": "② Check Models",
    "③ 开始使用": "③ Get Started",
    "Ctrl+Alt+L  开始/停止同传": "Ctrl+Alt+L  Start/stop interpreting",
    "Ctrl+Alt+S  框选屏幕区域": "Ctrl+Alt+S  Select screen region",
    "Ctrl+Alt+T  屏幕翻译一次": "Ctrl+Alt+T  Translate screen once",
    "Ctrl+Alt+H  显示/隐藏字幕": "Ctrl+Alt+H  Show/hide subtitles",
    "Ctrl+Alt+P  显示/隐藏悬浮面板": "Ctrl+Alt+P  Show/hide floating panel",
    "Ctrl+Alt+Q  退出程序": "Ctrl+Alt+Q  Quit app",
    "系统声音（默认）": "System Audio (Default)",
    "抓取电脑正在播放的声音，适合网课、会议、视频。": (
        "Capture what your computer is playing—great for online classes, meetings, and videos."
    ),
    "收录麦克风里的说话声，适合面对面交流、线下讲座。": (
        "Capture speech from the microphone—great for face-to-face talks and in-person lectures."
    ),
    "导入本地录音或视频文件，适合复盘会议、整理课程。": (
        "Import a local recording or video file—great for reviewing meetings and organizing lectures."
    ),
    "ASR 语音识别": "ASR Speech Recognition",
    "MT 翻译": "MT Translation",
    "快译 Opus-MT（可选）": "Fast MT Opus-MT (Optional)",
    "OCR 文字识别": "OCR Text Recognition",
    "TTS 语音朗读（可选）": "TTS Read Aloud (Optional)",
    "随时可在「设置」页改键。": "You can change hotkeys anytime on the Settings page.",
    "字幕窗默认点击穿透，需拖动时点「移动字幕」。": (
        "The subtitle window is click-through by default; click “Move Subtitles” when you need to drag it."
    ),
    "隐私：本地推理，音频与文本只在本机处理，不会上传。": (
        "Privacy: inference runs locally; audio and text are processed only on this computer and are never uploaded."
    ),
    "去下载模型": "Download Models",
    "全部就绪": "All Ready",
    "可选模型未就绪，不影响基本使用": "Optional models are not ready; basic use is unaffected",
    "跳过引导": "Skip Setup",
    "先不设置，直接进入主界面；之后随时可在「设置」页调整": (
        "Skip setup and go straight to the main window; you can change these settings anytime on the Settings page"
    ),
    "上一步": "Back",
    "下一步": "Next",
    "完成": "Finish",
    "关闭引导并立即开始同声传译": "Close setup and start interpreting immediately",
    "完成引导，进入主界面": "Finish setup and enter the main window",
    "三种音源，按场景选择": "Three audio sources—choose what fits your scenario",
    "隐私保护": "Privacy Protection",
    "本地推理，不上传音频：语音识别、翻译与朗读全部在本机完成，音频与文本不会离开这台电脑。": (
        "Local inference, no audio uploads: speech recognition, translation, and read-aloud all run on this computer; "
        "audio and text never leave it."
    ),
    "开始后可在「同传」页随时切换音源与语言，不必一次选对。": (
        "After you start, you can switch audio source and languages anytime on the Live Interpreting page—no need "
        "to get it right the first time."
    ),
    "以下是同传与屏幕翻译需要的本地模型。缺少必需模型时请先下载；可选模型不影响基本使用。": (
        "These are the local models needed for live interpreting and screen translation. Download any missing "
        "required models first; optional models do not affect basic use."
    ),
    "模型清单": "Model List",
    "前往主窗口的模型页下载缺少的模型": "Go to the Models page in the main window to download missing models",
    "快捷键速览": "Hotkey Overview",
    "小贴士": "Tips",
    # ---- 下拉选项：语言名称（app.engine.lang） ----
    "自动检测": "Auto Detect",
    "中文": "Chinese",
    "中文（简体）": "Chinese (Simplified)",
    "英语": "English",
    "英文": "English",
    "日语": "Japanese",
    "韩语": "Korean",
    "法语": "French",
    "德语": "German",
    "西班牙语": "Spanish",
    "俄语": "Russian",
    "葡萄牙语": "Portuguese",
    "意大利语": "Italian",
    "阿拉伯语": "Arabic",
    "粤语": "Cantonese",
    "越南语": "Vietnamese",
    "泰语": "Thai",
    "印尼语": "Indonesian",
    "土耳其语": "Turkish",
    "印地语": "Hindi",
    "荷兰语": "Dutch",
    "波兰语": "Polish",
    "乌克兰语": "Ukrainian",
    # 内置回退语言表（main_window.FALLBACK_LANGS）里的原文写法
    "日本語": "Japanese",
    "한국어": "Korean",
    "Français": "French",
    "Deutsch": "German",
    "Español": "Spanish",
    "Русский": "Russian",
    # ---- 下拉选项：模型名、音源名、下载线程 ----
    "快译": "Fast MT",
    "系统声音": "System Audio",
    "麦克风": "Microphone",
    "窗口声音": "Window Audio",
    "音频窗口": "Audio Window",
    "音频文件": "Audio File",
    "1 线程": "1 thread",
    "2 线程": "2 threads",
    "4 线程": "4 threads",
    "6 线程": "6 threads",
    "8 线程": "8 threads",
    "12 线程": "12 threads",
    # ---- 运行期状态 / 进度文案（tr_dynamic 先在这张表里做精确匹配） ----
    "运行中…": "Running…",
    "同传已开始": "Interpreting started",
    "同传已停止": "Interpreting stopped",
    "正在加载同传模型…": "Loading interpreting models…",
    "正在加载翻译/识别模型…": "Loading translation and recognition models…",
    "正在加载屏幕翻译模型…": "Loading screen translation models…",
    "屏幕翻译已停止": "Screen translation stopped",
    "静音中，已暂停识别（省 CPU）": "Muted — recognition paused (saves CPU)",
    "检测到声音，恢复识别": "Sound detected — recognition resumed",
    "音频已结束": "Audio ended",
    "已关闭静音自动暂停，恢复识别": "Auto-pause on silence disabled — recognition resumed",
    "长时间无音频输入": "No audio input for a long time",
    "已是最新版本": "Already up to date",
    "未检测到文本": "No text detected",
    "持续覆盖已开启": "Continuous overlay is on",
    "持续覆盖：点“开始”后生效": "Continuous overlay: takes effect after you press Start",
    "正在识别并翻译…": "Recognizing and translating…",
    "日志 ▾": "Log ▾",
    "配置已保存；界面语言将在重启程序后生效": "Settings saved; restart the app to apply the new interface language",
    "已选择 B站 S2ST，语音由 S2ST 生成；本地 TTS 已停用": (
        "Bilibili S2ST selected: speech is generated by S2ST; local TTS is disabled"
    ),
    # 模型 chip：中文缩写「快译」需要换成英文名（ASR / MT / OCR / TTS 本来就是英文）
    "快译 ✓": "Fast MT ✓",
    "快译 在线": "Fast MT Online",
    "快译 已下载": "Fast MT Downloaded",
    "快译 …": "Fast MT …",
    "快译 !": "Fast MT !",
    "快译 ✕": "Fast MT ✕",
    # 模型 chip / 提示里的状态说明（model_cache 的 detail）
    "已下载，未加载": "Downloaded, not loaded",
    "未找到模型文件": "Model file not found",
    "在线引擎": "Online engine",
    "新版本已下载。程序现在退出，随后会自动替换文件并重新启动。\n（模型与配置保存在 %LOCALAPPDATA% / %APPDATA%，不会丢失）": (
        "The new version has been downloaded. The app will now quit, replace its files, and restart automatically.\n"
        "(Models and settings are kept in %LOCALAPPDATA% / %APPDATA% and will not be lost)"
    ),
    # 管线运行期状态里不带变量的常见提示
    "没有检测到声音：请确认正在播放音频，并在「设备」里选择正确的输出设备；也可在音源里选择「窗口声音」并选中正在播放的窗口": (
        "No sound detected: make sure audio is playing and pick the correct output device under Device; "
        "you can also choose Window Audio as the source and select the window that is playing."
    ),
    "没有检测到声音：请确认所选窗口正在播放声音；若该软件输出到别的扬声器，可重新选择窗口，或改用「系统声音」并选择对应设备": (
        "No sound detected: make sure the selected window is playing audio. If that app outputs to another speaker, "
        "select the window again or switch to System Audio and choose the matching device."
    ),
    "语音朗读模型缺失，已跳过朗读": "TTS model is missing; read-aloud was skipped",
    "目标窗口已最小化或已关闭": "The target window is minimized or closed",
    "S2TT 不支持当前目标语言，将回退本地整句精修": (
        "S2TT does not support the selected target language; falling back to local whole-sentence refinement"
    ),
    "S2ST 不支持当前目标语言，语音译语音将跳过": (
        "S2ST does not support the selected target language; speech-to-speech will be skipped"
    ),
    "S2ST 公开接口目前仅支持中文语音源，非中文源已跳过": (
        "The public S2ST API currently supports Chinese speech sources only; a non-Chinese source was skipped"
    ),
}


def _tr_downloading_hint(match: re.Match[str]) -> str:
    """模型页「下载中：{标题} {百分比}% · {已下} / {总量} {备注}」→ 英文。

    标题复用 EN_MESSAGES 里已有的模型名；备注里的并发数 / 合并 / 已存在也一并换掉，
    速度等本来就是英文的备注保持原样。
    """
    title, pct, rest = match.group("title"), match.group("pct"), match.group("rest")
    title = EN_MESSAGES.get(title, title)
    rest = re.sub(r"(\d+) 线并发$", r"\1 parallel connections", rest)
    for zh, en in (("正在合并分块…", "Merging chunks…"), ("已存在", "Already present")):
        if rest.endswith(zh):
            rest = rest[: -len(zh)] + en
            break
    return f"Downloading: {title} {pct}% · {rest}"


def _tr_region_info(match: re.Match[str]) -> str:
    """屏幕选区信息：「[跟随窗口：标题 · ]位置 x, y · 尺寸 w×h · DPR n[ · 屏幕]」→ 英文。"""
    text = match.group(0)
    text = re.sub(r"^跟随窗口：", "Follow window: ", text)
    text = re.sub(
        r"位置 (-?\d+), (-?\d+) · 尺寸 (\d+)×(\d+) · DPR ([0-9.]+)",
        r"Position \1, \2 · Size \3×\4 · DPR \5",
        text,
    )
    return text


def _tr_hotkey_banner(match: re.Match[str]) -> str:
    """热键注册失败横幅：数量 + 动作名列表（动作名复用 EN_MESSAGES）→ 英文。"""
    names = "、".join(
        EN_MESSAGES.get(part, part) for part in match.group("names").split("、")
    )
    return (
        f"{match.group('n')} global hotkeys failed to register (they may be in use by another app): "
        f"{names}. Go to Settings → Hotkeys to choose another key combination and register again."
    )


#: 运行期动态文案的模板：按顺序尝试，命中即返回。每条都是「中文原文 → 英文」的正向替换，
#: 输出里不再含中文模板关键字，因此再次调用天然幂等；未命中的文案原样返回。
#: 替换值可以是 ``str.format`` 模板（``{0}`` 对应正则分组）或 ``callable(match) -> str``。
_DYNAMIC_RULES: list[tuple[re.Pattern[str], Any]] = [
    (re.compile(r"^同传已开始（(?P<note>.+)）$"), lambda m: f"Interpreting started ({m.group('note')})"),
    (re.compile(r"^识别中：(?P<tail>.+)$", re.S), lambda m: f"Recognizing: {m.group('tail')}"),
    (re.compile(r"^覆盖层失败：(?P<msg>.+)$", re.S), lambda m: f"Overlay failed: {m.group('msg')}"),
    (re.compile(r"^抓取失败：(?P<msg>.+)$", re.S), lambda m: f"Capture failed: {m.group('msg')}"),
    (re.compile(r"^翻译失败：(?P<msg>.+)$", re.S), lambda m: f"Translation failed: {m.group('msg')}"),
    (re.compile(r"^错误：(?P<msg>.+)$", re.S), lambda m: f"Error: {m.group('msg')}"),
    (re.compile(r"^覆盖层已显示（(?P<n>\d+) 段）$"), lambda m: f"Overlay shown ({m.group('n')} segments)"),
    (
        re.compile(r"^已翻译 (?P<n>\d+) 段 · 点击「重新识别」可刷新$"),
        lambda m: f"Translated {m.group('n')} paragraphs · click Re-recognize to refresh",
    ),
    (re.compile(r"^模型准备中 (?P<ok>\d+)/5$"), lambda m: f"Preparing models {m.group('ok')}/5"),
    (re.compile(r"^模型 (?P<ok>\d+)/5 · 缺 (?P<miss>\d+)$"), lambda m: f"Models {m.group('ok')}/5 · {m.group('miss')} missing"),
    (re.compile(r"^模型 (?P<ok>\d+)/5（可选缺）$"), lambda m: f"Models {m.group('ok')}/5 (optional missing)"),
    (re.compile(r"^模型 (?P<ok>\d+)/5$"), lambda m: f"Models {m.group('ok')}/5"),
    (re.compile(r"^已注册 (?P<n>\d+) 个热键$"), lambda m: f"{m.group('n')} hotkeys registered"),
    (re.compile(r"^已注册 (?P<ok>\d+)/(?P<total>\d+)；未注册：(?P<fail>.+)$"), lambda m: f"{m.group('ok')}/{m.group('total')} hotkeys registered; not registered: {m.group('fail')}"),
    (re.compile(r"^已注册 (?P<ok>\d+)/(?P<total>\d+)$"), lambda m: f"{m.group('ok')}/{m.group('total')} hotkeys registered"),
    (re.compile(r"^延迟  (?P<ms>\d+) ms$"), lambda m: f"Latency  {m.group('ms')} ms"),
    (re.compile(r"^下载全部缺失（(?P<n>\d+)）$"), lambda m: f"Download All Missing ({m.group('n')})"),
    (re.compile(r"^当前版本 v(?P<ver>.+)$"), lambda m: f"Current version v{m.group('ver')}"),
    (re.compile(r"^已忽略 v(?P<ver>.+?)，下次可在设置页手动检查$"), lambda m: f"Ignored v{m.group('ver')}; you can check again manually in Settings"),
    (re.compile(r"^发现新版本 v(?P<ver>.+?)，正在自动下载安装…$"), lambda m: f"New version v{m.group('ver')} found; downloading and installing automatically…"),
    (
        re.compile(
            r"^发现新版本 v(?P<ver>.+?)（当前 v(?P<cur>.+?)）。\n\n"
            r"源码运行模式不支持自动替换，请到发布页下载新版 EXE。$"
        ),
        lambda m: (
            f"New version v{m.group('ver')} available (current v{m.group('cur')}).\n\n"
            "Runs from source cannot self-update; download the new EXE from the releases page."
        ),
    ),
    (re.compile(r"^发现新版本 v(?P<ver>.+?)（当前 v(?P<cur>.+?)）$"), lambda m: f"New version v{m.group('ver')} available (current v{m.group('cur')})"),
    (re.compile(r"^发现新版本 v(?P<ver>.+)$"), lambda m: f"New version v{m.group('ver')} available"),
    (re.compile(r"^正在下载更新… (?P<pct>\d+)%$"), lambda m: f"Downloading update… {m.group('pct')}%"),
    (re.compile(r"^已清理 (?P<size>.+) 临时文件$"), lambda m: f"Cleaned up {m.group('size')} of temporary files"),
    (re.compile(r"^共 (?P<n>\d+) 条历史$"), lambda m: f"{m.group('n')} history sessions"),
    (re.compile(r"^保存失败：(?P<msg>.+)$", re.S), lambda m: f"Save failed: {m.group('msg')}"),
    (re.compile(r"^检查更新失败：(?P<msg>.+)$", re.S), lambda m: f"Update check failed: {m.group('msg')}"),
    (re.compile(r"^当前已是最新版本 v(?P<ver>.+?)。$"), lambda m: f"You are running the latest version v{m.group('ver')}."),
    (re.compile(r"^语音朗读不可用：(?P<why>.+)$", re.S), lambda m: f"Text-to-speech is unavailable: {m.group('why')}"),
    (re.compile(r"^翻译引擎：(?P<eng>.+)$"), lambda m: f"Translation engine: {m.group('eng')}"),
    (re.compile(r"^屏幕翻译已就绪（(?P<eng>.+)）$"), lambda m: f"Screen translation ready ({m.group('eng')})"),
    (re.compile(r"^S2TT 失败，回退本地整句精修：(?P<why>.+)$", re.S), lambda m: f"S2TT failed; falling back to local whole-sentence refinement: {m.group('why')}"),
    (re.compile(r"^S2ST 不支持 (?P<tgt>.+?)，已跳过语音译语音$"), lambda m: f"S2ST does not support {m.group('tgt')}; speech-to-speech was skipped"),
    (re.compile(r"^S2ST 失败（字幕不受影响）：(?P<why>.+)$", re.S), lambda m: f"S2ST failed (subtitles are unaffected): {m.group('why')}"),
    (re.compile(r"^正在下载更新…$"), lambda m: "Downloading update…"),
    # 模型 chip：ASR / MT / OCR / TTS 本来就不含中文，「快译」的几种组合已在 EN_MESSAGES 精确收录
    (re.compile(r"^(?P<name>ASR|MT|OCR|TTS) 在线$"), lambda m: f"{m.group('name')} Online"),
    (re.compile(r"^(?P<name>ASR|MT|OCR|TTS) 已下载$"), lambda m: f"{m.group('name')} Downloaded"),
    (
        re.compile(r"^(?P<name>ASR|MT|OCR|TTS|快译)：(?P<detail>.+)$", re.S),
        lambda m: f"{EN_MESSAGES.get(m.group('name'), m.group('name'))}: {EN_MESSAGES.get(m.group('detail'), m.group('detail'))}",
    ),
    (
        re.compile(r"^下载中：(?P<title>.+?) (?P<pct>\d+)% · (?P<rest>.+)$", re.S),
        _tr_downloading_hint,
    ),
    (
        re.compile(
            r"^(?:跟随窗口：.+ · )?位置 -?\d+, -?\d+ · 尺寸 \d+×\d+ · DPR [0-9.]+(?: · .+)?$"
        ),
        _tr_region_info,
    ),
    (
        re.compile(
            r"^有 (?P<n>\d+) 个全局热键没有注册成功（可能被其它程序占用）：(?P<names>.+?)。"
            r"可到「设置 → 热键」换一组组合键后重新注册。$"
        ),
        _tr_hotkey_banner,
    ),
    (
        re.compile(r"^Windows 实时字幕不可用，回退本地流式 ASR：(?P<reason>.+)$", re.S),
        lambda m: f"Windows Live Captions unavailable; falling back to local streaming ASR: {m.group('reason')}",
    ),
    (
        re.compile(
            r"^Windows 实时字幕当前语言为「(?P<language>.+)」，请确认它与源语言一致"
            r"（实时字幕设置 → 更改语言）$"
        ),
        lambda m: (
            f"Windows Live Captions is using {m.group('language')}; make sure it matches the Source language "
            "(Live Captions settings → Change language)"
        ),
    ),
    (
        re.compile(
            r"^没有收到 Windows 实时字幕文字（当前实时字幕语言：(?P<language>.+)）："
            r"请确认它与源语言一致（实时字幕设置 → 更改语言）、正在播放音频，且已启用实时字幕$"
        ),
        lambda m: (
            f"No text received from Windows Live Captions (current Live Captions language: {m.group('language')}): "
            "make sure it matches the Source language (Live Captions settings → Change language), audio is playing, "
            "and Live Captions is enabled"
        ),
    ),
]


def tr_dynamic(text: str, lang: str | None = None) -> str:
    """翻译运行期动态生成的界面文案（状态、进度、计数、版本提示等）。

    与 :func:`tr` 的区别：先查 EN_MESSAGES 精确匹配，未命中再按 ``_DYNAMIC_RULES`` 的
    有序模板替换带变量的文案。仅在解析后语言为 ``en`` 时生效；中文、未知语言、空串、
    未收录文案一律原样返回。幂等（英文结果不会再命中中文模板），任何怪输入都不抛异常。
    """
    if not isinstance(text, str) or not text:
        return text
    if lang is None or (isinstance(lang, str) and not lang.strip()):
        return text
    try:
        if normalize_language(lang) != "en":
            return text
        exact = EN_MESSAGES.get(text)
        if exact is not None:
            return exact
        for pattern, replacement in _DYNAMIC_RULES:
            match = pattern.match(text)
            if match is None:
                continue
            try:
                return replacement(match) if callable(replacement) else replacement.format(*match.groups())
            except Exception:  # noqa: BLE001 - 单条模板失败就试下一条
                continue
        return text
    except Exception:  # noqa: BLE001 - 翻译永远不能成为崩溃源
        return text


def system_language() -> str:
    """系统界面语言 → ``"en"`` / ``"zh"``（默认设置「跟随系统」用）。

    Windows 用 ``GetUserDefaultUILanguage`` 的主语言 ID 判断（英语 0x09 → en，其余 → zh）；
    非 Windows / 调用失败时退回 ``locale`` 与 ``LANG`` 环境变量，最后兜底中文。
    不会抛异常。
    """
    try:
        import sys

        if sys.platform == "win32":
            import ctypes

            langid = int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
            primary = langid & 0x3FF
            return "en" if primary == 0x09 else "zh"
    except Exception:  # noqa: BLE001 - 取不到系统语言时走兜底
        pass
    try:
        import locale
        import os

        loc = ""
        try:
            loc = str(locale.getlocale()[0] or "")
        except Exception:  # noqa: BLE001
            loc = ""
        if not loc:
            loc = os.environ.get("LANG", "") or os.environ.get("LC_ALL", "") or ""
        return "en" if loc.strip().lower().replace("_", "-").startswith("en") else "zh"
    except Exception:  # noqa: BLE001
        return "zh"


def normalize_language(value: Any) -> str:
    """把配置里的语言值规整成 ``"zh"`` / ``"en"``。

    接受 ``"en"`` / ``"EN"`` / ``"en-US"`` / ``"en_US"`` 等写法 → en；``zh*`` → zh；
    ``"system"`` / ``"auto"`` / 空值 → 跟随系统界面语言（:func:`system_language`）；
    其它未知值按中文处理（与旧版一致）。
    """
    try:
        code = str(value or "").strip().lower().replace("_", "-")
    except Exception:  # noqa: BLE001 - 任何怪值都不该把界面弄崩
        return "zh"
    if code in ("", "system", "auto", "default", "follow", "follow-system"):
        try:
            return system_language()
        except Exception:  # noqa: BLE001
            return "zh"
    if code == "en" or code.startswith("en-"):
        return "en"
    if code == "zh" or code.startswith("zh-"):
        return "zh"
    return "zh"


def tr(text: str, lang: str | None = None) -> str:
    """按语言翻译一段静态文案；中文 / 未知语言 / 未收录文案都原样返回。

    ``lang`` 为 ``None`` 或空串时按中文处理（直接返回原文）。只做精确匹配，不抛异常。
    """
    if not isinstance(text, str) or not text:
        return text
    if lang is None or (isinstance(lang, str) and not lang.strip()):
        return text
    try:
        if normalize_language(lang) != "en":
            return text
        return EN_MESSAGES.get(text, text)
    except Exception:  # noqa: BLE001 - 翻译永远不能成为崩溃源
        return text


def apply_language(root: Any, lang: str) -> int:
    """递归把 ``root`` 及其子控件上的静态中文文案换成英文，返回改动的文本条数。

    - 中文（以及任何非 ``en`` 的值）直接 no-op 返回 0：默认界面本来就是中文，不做反向翻译。
    - 只改文字属性：QLabel / 按钮类（含 QCheckBox、QRadioButton、QToolButton）的 text，
      QLineEdit / QPlainTextEdit / QTextEdit 的 placeholderText，所有控件的 toolTip 与
      accessibleName，顶层窗口的 windowTitle，QComboBox 的选项文字（blockSignals，
      不改变 currentIndex），QTableWidget 的列头，QTabWidget 的页签，QGroupBox 的标题，
      QSpinBox / QDoubleSpinBox 的 prefix/suffix，以及 QMenu 的 action 文字。
    - 多行 QLabel（首次向导的热键速览）按行翻译：整段先精确匹配，否则逐行精确匹配，
      并识别 ``组合键 + 空白 + 热键动作名`` 的行（设置里的实际热键可能与默认值不同）。
    - 每个控件单独 try/except：某一个控件的怪异实现不会影响其它文案，也绝不抛异常。
    - 幂等：第一次应用后文本已是英文，第二次再调用返回 0。
    - 需要 Qt 时只在函数内部导入 ``PySide6.QtWidgets``；缺少 PySide6 时安全返回 0。
    """
    if root is None or normalize_language(lang) != "en":
        return 0

    try:  # 延迟导入：让 ``import app.i18n`` 在无 Qt 的 numpy-only CI 里也能工作
        from PySide6.QtWidgets import (
            QAbstractButton,
            QAbstractSpinBox,
            QComboBox,
            QGroupBox,
            QLabel,
            QLineEdit,
            QMenu,
            QPlainTextEdit,
            QTabWidget,
            QTableWidget,
            QTextEdit,
            QWidget,
        )
    except Exception:  # noqa: BLE001 - 没有 PySide6 就没什么可改的
        return 0

    messages = EN_MESSAGES

    def swap(getter, setter) -> int:
        """读取一个文本属性，命中翻译表就写回；返回 1 表示改动了一条文案。"""
        try:
            text = getter()
            if not isinstance(text, str) or not text:
                return 0
            replacement = messages.get(text)
            if replacement is None or replacement == text:
                return 0
            setter(replacement)
            return 1
        except Exception:  # noqa: BLE001 - 单个控件失败不拖累整棵树
            return 0

    def translate_line(line: str) -> str:
        """翻译多行文本的一行：先整行精确匹配，再识别「组合键 + 空白 + 动作名」的热键行。"""
        replacement = messages.get(line)
        if replacement is not None:
            return replacement
        match = _HOTKEY_LINE_RE.match(line)
        if match is None:
            return line
        head, spacing, tail = match.groups()
        suffix = ""
        if tail.endswith(HOTKEY_BUSY_SUFFIX):
            tail = tail[: -len(HOTKEY_BUSY_SUFFIX)]
            suffix = messages.get(HOTKEY_BUSY_SUFFIX, HOTKEY_BUSY_SUFFIX)
        translated_tail = messages.get(tail)
        if translated_tail is None:
            return line
        return f"{head}{spacing}{translated_tail}{suffix}"

    def swap_multiline(getter, setter) -> int:
        """QLabel 的多行长文案（如热键速览）：逐行翻译，没命中任何一行的部分保持原样。"""
        try:
            text = getter()
            if not isinstance(text, str) or "\n" not in text:
                return 0
            translated = "\n".join(translate_line(part) for part in text.split("\n"))
            if translated == text:
                return 0
            setter(translated)
            return 1
        except Exception:  # noqa: BLE001
            return 0

    def translate_widget(widget) -> int:
        count = 0

        # 标签与按钮类文字（QPushButton / QCheckBox / QRadioButton / QToolButton 都是 QAbstractButton）
        if isinstance(widget, (QLabel, QAbstractButton)):
            hit = swap(widget.text, widget.setText)
            count += hit
            if not hit and isinstance(widget, QLabel):  # 多行标签（首次向导热键速览）逐行翻译
                count += swap_multiline(widget.text, widget.setText)

        # 输入类控件的占位提示（QPlainTextEdit 的 placeholderText 为 Qt 5.2+，带 hasattr 守卫）
        if isinstance(widget, (QLineEdit, QPlainTextEdit, QTextEdit)):
            if hasattr(widget, "placeholderText") and hasattr(widget, "setPlaceholderText"):
                count += swap(widget.placeholderText, widget.setPlaceholderText)

        # 所有控件（含纯容器）的 toolTip / 无障碍名称；只精确匹配，未收录的多行文案原样保留
        count += swap(widget.toolTip, widget.setToolTip)
        count += swap(widget.accessibleName, widget.setAccessibleName)

        # 窗口标题：只处理顶层窗口，避免把父窗口标题写到普通子控件上
        try:
            if widget.isWindow():
                count += swap(widget.windowTitle, widget.setWindowTitle)
        except Exception:  # noqa: BLE001
            pass

        # QComboBox：逐项翻译选项文字；blockSignals 保证 currentIndex / 业务信号不受影响
        if isinstance(widget, QComboBox):
            was_blocked: bool | None = None
            try:
                was_blocked = bool(widget.blockSignals(True))
                for index in range(widget.count()):
                    text = widget.itemText(index)
                    replacement = messages.get(text)
                    if replacement is not None and replacement != text:
                        widget.setItemText(index, replacement)
                        count += 1
            except Exception:  # noqa: BLE001
                pass
            finally:
                if was_blocked is not None:
                    try:
                        widget.blockSignals(was_blocked)
                    except Exception:  # noqa: BLE001
                        pass
            try:  # 可编辑下拉框的输入框占位提示
                editor = widget.lineEdit()
                if editor is not None and hasattr(editor, "placeholderText"):
                    count += swap(editor.placeholderText, editor.setPlaceholderText)
            except Exception:  # noqa: BLE001
                pass

        # QTableWidget：只动列头文字，不碰单元格里的用户数据
        if isinstance(widget, QTableWidget):
            try:
                for column in range(widget.columnCount()):
                    item = widget.horizontalHeaderItem(column)
                    if item is not None:
                        count += swap(item.text, item.setText)
            except Exception:  # noqa: BLE001
                pass

        # QTabWidget：页签文字
        if isinstance(widget, QTabWidget):
            try:
                for index in range(widget.count()):
                    text = widget.tabText(index)
                    replacement = messages.get(text)
                    if replacement is not None and replacement != text:
                        widget.setTabText(index, replacement)
                        count += 1
            except Exception:  # noqa: BLE001
                pass

        # QGroupBox：标题
        if isinstance(widget, QGroupBox):
            count += swap(widget.title, widget.setTitle)

        # QSpinBox / QDoubleSpinBox：后缀（秒 / 份）与前缀
        if isinstance(widget, QAbstractSpinBox):
            count += swap(widget.suffix, widget.setSuffix)
            count += swap(widget.prefix, widget.setPrefix)

        # QMenu：动作文字（标题栏里的主题菜单等）；不碰子菜单递归，交给同一轮遍历处理
        if isinstance(widget, QMenu):
            try:
                for action in widget.actions():
                    if action.isSeparator():
                        continue
                    count += swap(action.text, action.setText)
            except Exception:  # noqa: BLE001
                pass

        return count

    widgets: list[Any] = [root]
    try:
        widgets.extend(root.findChildren(QWidget))
    except Exception:  # noqa: BLE001 - 非 QWidget 或以怪方式实现的对象
        pass

    changed = 0
    for widget in widgets:
        try:
            changed += translate_widget(widget)
        except Exception:  # noqa: BLE001 - 永不因单个控件崩溃
            continue
    return changed
