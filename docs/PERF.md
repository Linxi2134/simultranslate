# 性能实测（CPU-only）

测试时间：2026-11-28   平台：AMD Ryzen 5 5600（6C/12T）/ 16GB 内存 / 无独立显卡
系统：Windows 11，Python 3.12，全部 int8 推理

## 翻译引擎（可切换）

### 默认（同传与屏幕翻译）：NLLB-200-distilled-600M int8（6 线程，beam=2）

| 场景 | p50 | p95 | 均值 |
|---|---|---|---|
| 同传片段 10~12 字（zh→en，实测 7 段） | — | — | **302 ms**（p95 401 ms） |
| 英文→中文 10~25 词 | **413 ms** | 524 ms | 425 ms |
| 中文→英文 10~30 字 | **503 ms** | 736 ms | 510 ms |
| 10 句批量 | — | — | 219 ms/句 |

- 模型加载 1.5 s；长文本按句切块，带 LRU 缓存。
- 译文更准确，适合正式会议与文档；其它语言（日/韩/法…）都走该引擎。

### 可选快速模式（低配 CPU）：Opus-MT int8，≈0.08B

| 方向 | p50 | p95 |
|---|---|---|
| 英文→中文 | **38 ms** | 54 ms |
| 中文→英文 | **51 ms** | 71 ms |

- 加载 0.5 s，两方向共 152 MB，CPU 占用约为 NLLB 的 1/5。
- 代价：片段译文更直译，专有名词/习语容易出错（如 "ordinary laptop" 会偶发乱码）。

### 可选的在线高精度模式：B站 Index-Translate（需联网）

同一句英→中（"Today we are discussing real-time speech translation on ordinary laptops."，含网络）：

| 模型 | 单句延迟 | 说明 |
|---|---|---|
| Index-Translate-2B | **262 ms** | 快，适合同传片段 |
| Index-Translate-9B | **367 ms** | 均衡，表达更完整 |
| Index-Translate-35B-A3B | **785 ms** | 预览版，质量优先，适合屏幕/整句 |

其他实测：

| 场景 | 延迟 |
|---|---|
| 单句英→中（短句） | **186 ms**（2B） |
| 单句英→中（20 词左右） | 295 ms |
| 单句中→英 | 295 ms |
| 同传 9 段（tests 内实测，含网络） | 平均 **241 ms**，最快 171 ms |
| 屏幕翻译 3 行并发 | 全批 **298 ms** |
| 句末整句精修（5 段合并） | 489 ms |

- 文本质量明显好于 NLLB-600M：片段与整句都更符合中文口语，整句精修结果可直接作为最终字幕。
- 延迟完全取决于网络；断网/超时自动回退本地 NLLB，连续失败后冷却 20 s，避免拖慢同传。
- 不占用本地内存与模型磁盘；默认不启用。

### B站 Index-Echo 语音译文字 / 语音译语音（需联网）

| 场景 | 音频时长 | 返回耗时 |
|---|---|---|
| S2TT 2B 中文→英文 | 4 s | **2.5 s** |
| S2TT 2B 中文→英文 | 17 s | **5.2 s**（服务端生成 5.2s） |
| S2ST 2B 中文→英文 | 4 s | **4.1 s** |
| S2ST 2B 中文→英文 | 4 s | 返回 3.3 s 目标语音 |

- S2TT 输出带时间戳的原文 + 译文；同传中按「句末整句」调用，最终字幕替换片段字幕。
- S2ST 输出保留音色的目标语 WAV；播放期间流水线暂停采集，避免回环。
- 公开接口目前主要支持中文语音源；英文源 S2TT 会回退本地精修，S2ST 跳过。

## 流式识别（Zipformer 中英双语 int8，2 线程）

- 加载 1.4 s；15.6 s 音频解码 0.88 s，**RTF = 0.056**
- 端点判定：尾部静音 **0.7 s**（可由 `StreamingASR(endpoint_rule2=...)` 调整）
- 首字延迟约 0.5~0.7 s

## 屏幕翻译单次刷新（860×300 区域）

| 步骤 | 快速模式 | 默认（NLLB） |
|---|---|---|
| 截图（mss） | 10~15 ms | 10~15 ms |
| OCR（纯英文：Windows OCR，稳定后） | **约 12 ms** | 约 12 ms |
| OCR（中英混排：RapidOCR + DirectML） | **约 90 ms**（CPU 156 ms） | 约 90 ms |
| OCR（中文/混排，纯 CPU 回退） | 140~160 ms | 140~160 ms |
| 段落翻译（1~3 段） | 40~80 ms | 400~700 ms |
| **单次刷新总耗时** | **≈0.1~0.2 s** | **≈0.5~0.8 s** |

默认刷新间隔 1.0 s；同一段落的多行会合并后整段翻译（上下文更完整）。
本机 AMD RX 7650 GRE 的 DirectML 只用于 OCR；翻译仍走 CPU（CTranslate2 不支持 AMD）。

## 端到端（tests/test_e2e.py，17.2 s 中文语音 → 英文字幕）

- 默认引擎：7 段字幕，翻译延迟（提交→译文）**平均 302 ms，p95 401 ms**
- 快速模式：平均 39 ms，p95 60 ms
- 连续讲话每 1.5~2.5 s 出一次字幕（每片约 10~12 字）
- 听感延迟 ≈ 端点静音 0.7 s + 翻译 0.3 s + 渲染，**约 1.0~1.1 s**（快速模式约 0.8~0.9 s）

## 内存占用（工作集）

| 已加载 | 内存 |
|---|---|
| 默认（NLLB + ASR + OCR + TTS） | **约 1.5 GB** |
| 仅快速模式（Opus + ASR + OCR） | 约 0.55 GB |

启动时后台预热默认引擎；若同时使用快速引擎，会额外加载 152 MB。

## GPU 实测（AMD Radeon RX 7650 GRE）

| 项目 | CPU | DirectML |
|---|---|---|
| PP-OCRv4 det+rec（900×180 中英混排） | 156 ms | **90 ms** |
| Windows OCR 纯英文（稳定后） | 12 ms | 12 ms |
| NLLB int8 ONNX 单步解码 | 45 ms | **221 ms**（算子回退，不可用） |

结论：AMD 卡上仅 OCR 走 GPU；CTranslate2 无 AMD 后端，翻译保留 CPU。NVIDIA 平台会自动启用 CUDA（`ctranslate2` device=cuda / sherpa provider=cuda）。

## 复现

```bat
.venv\Scripts\python.exe -X utf8 tests\bench.py
.venv\Scripts\python.exe -X utf8 tests\test_e2e.py
.venv\Scripts\python.exe -X utf8 tests\test_mt_fast.py
.venv\Scripts\python.exe -X utf8 tests\test_screen_e2e.py
```

## 同传整句精修

- 片段翻译照常实时上屏（约 0.3s/段）；检测到句末停顿后，把该句所有片段拼成完整句子再用 NLLB 重译，并用最终译文替换片段字幕。
- 实测整句精修耗时：中文 4 段一句约 1.7s（含等待前面片段翻译完成），英文 5 段一句约 2.1s；最终字幕明显更连贯（例：「We're going to talk about AI applications in real-time translation, which are all running locally.」）。
- 可在同传页关闭「句末整句精修」以降低 CPU 占用；关闭后保留片段直译结果。
