# 第三方组件与模型许可

本项目**代码**采用 [MIT License](LICENSE)。模型不随仓库分发，由 `tools/fetch_models.py`
在用户机器上下载，各自遵循其原始许可；使用/分发模型前请自行确认。

## 模型

| 模型 | 用途 | 许可 | 来源 |
|---|---|---|---|
| NLLB-200-distilled-600M | 默认翻译（200 语种） | **CC-BY-NC-4.0（禁止商业使用）** | [facebook/nllb-200-distilled-600M](https://huggingface.co/facebook/nllb-200-distilled-600M) |
| Opus-MT en↔zh | 快速翻译（可选） | CC-BY-4.0 | [Helsinki-NLP/opus-mt-en-zh](https://huggingface.co/Helsinki-NLP/opus-mt-en-zh)、[Helsinki-NLP/opus-mt-zh-en](https://huggingface.co/Helsinki-NLP/opus-mt-zh-en) |
| sherpa-onnx streaming Zipformer bilingual zh-en | 流式语音识别 | Apache-2.0（模型卡） | [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) |
| MeloTTS vits-zh_en | 语音朗读（可选） | MIT | [myshell-ai/MeloTTS](https://github.com/myshell-ai/MeloTTS) |
| PP-OCRv4 mobile（RapidOCR 分发） | 屏幕 OCR | Apache-2.0 | [PaddlePaddle/PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) |
| B站 Index-Translate-2B（在线接口） | 可选高精度翻译 | Apache-2.0（模型）；接口按官方条款 | [bilibili/Index-Translate](https://github.com/bilibili/Index-Translate) |
| B站 Index-Echo-S2TT/S2ST（在线接口） | 可选语音直译/语音译语音 | Apache-2.0（模型）；接口按官方条款 | [bilibili/Index-Translate](https://github.com/bilibili/Index-Translate) |

> ⚠️ **NLLB-200 是 CC-BY-NC-4.0，仅限非商业用途。** 如需商业使用，请把默认翻译模型
> 换成 Apache-2.0/MIT 许可的模型（例如 Opus-MT 或其它可商用模型），并在设置中切换。

> **在线引擎说明**：Index-Translate 默认不启用，只有用户在「翻译引擎」里手动选择时才会
> 把待翻译文本发送到 `index-translate.bilibili.com`；Index-Echo（S2TT/S2ST）只上传当前
> 句的音频片段，不上传完整录音或截图。该服务由 B站提供，可用性、限流与隐私政策以其
> 官方说明为准。

## 主要依赖

| 依赖 | 许可 |
|---|---|
| PySide6 / Qt for Python | LGPL-3.0（动态链接使用） |
| CTranslate2 | MIT |
| sherpa-onnx | Apache-2.0 |
| onnxruntime | MIT |
| RapidOCR / rapidocr-onnxruntime | Apache-2.0 |
| NumPy | BSD-3-Clause |
| Pillow | HPND |
| soundcard | BSD-3-Clause |
| soundfile | BSD-3-Clause |
| mss | MIT |
| tokenizers | Apache-2.0 |
| sentencepiece | Apache-2.0 |
| winocr | MIT |
| OpenCV (opencv-python) | Apache-2.0 |
| pyttsx3（可选，生成演示音频） | MPL-2.0 |
| proc-tap（窗口声音：WASAPI 进程回环，仅 Windows） | MIT |
| pycaw（窗口声音回退：定位进程的播放设备，仅 Windows） | MIT |
| psutil（进程信息，随 pycaw/窗口声音使用） | BSD-3-Clause |
| comtypes（pycaw 的 COM 封装） | MIT |
| uiautomation（读取 Windows 11 实时字幕的无障碍文字，可选语音识别后端） | Apache-2.0 |

完整依赖版本见 `requirements.txt`。各依赖的完整许可文本以其发行包/仓库为准。
