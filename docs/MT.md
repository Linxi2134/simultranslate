# MT 引擎（NLLB-200-distilled-600M，CTranslate2 int8）

纯 CPU 离线翻译。模型目录 `%LOCALAPPDATA%\SimulTranslate\models\nllb-200-distilled-600M-ct2-int8`
（`app.config.MT_DIR`，可用 `SIMULTRANS_MODELS` 覆盖；**必须纯 ASCII 路径**）。
缺失时运行 `.venv\Scripts\python.exe tools\fetch_models.py --mt`。

## 1. 文件与接口

| 文件 | 内容 |
| --- | --- |
| `app/engine/lang.py` | 语言短码表、NLLB 码映射、显示名、归一化、语言检测 |
| `app/engine/mt.py` | `Translator`（懒加载 / 线程安全 / 长文本切分 / LRU 缓存） |
| `tests/test_mt.py` | 16 个 unittest，打印译文、延迟、RSS |

```python
from app.engine.mt import Translator
from app.engine import lang

tr = Translator()                       # 只存配置，无 IO；控制器启动时创建一次即可
tr.is_ready                             # False（未加载）；load() 成功后才 True
tr.models_present                       # 模型文件是否齐全（不加载）
tr.load()                               # 幂等、线程安全；文件缺失抛 FileNotFoundError（中文提示）
tr.warmup()                             # 可选：双向各跑一句，避免首句承担初始化

tr.translate("这个方案的风险主要在于工期太紧。", "zh", "en")
tr.translate("Could you share your screen?", "auto", "zh")   # auto 自动检测
tr.translate_many(["你好。", "谢谢大家。"], "zh", "en")       # 一次 CT2 调用，批内可混语言
tr.close()                              # 释放模型，可再次 load()
```

`lang` 侧：

```python
lang.SUPPORTED        # ['auto','zh','en','ja','ko','fr','de','es','ru','pt','it','ar','yue','vi','th','id','tr','hi','nl','pl','uk']
lang.TARGET_LANGS     # 去掉 auto，给目标语言下拉框用
lang.display_name("zh")      # '中文（简体）'；未知码原样返回，UI 不会崩
lang.display_name_en("zh")   # 'Chinese (Simplified)'
lang.nllb_code("zh")         # 'zho_Hans'；auto / 未知码抛 ValueError
lang.normalize("zh-CN")      # 'zh'；支持 zh_hans / chinese / 中文 / eng_Latn 等别名
lang.detect_lang(text)       # 'zh' | 'en' | 'ja' | 'ko' | 'ru' | 'th' | 'ar' | 'hi'（等价于 detect_lang_ext）
lang.detect_lang_ext(text)   # 按脚本判定：汉字/假名/谚文/拉丁/西里尔/泰/阿拉伯/天城文 → 同上八个短码
```

`auto` 源语言一律走 `detect_lang()`：它按脚本判出受支持的短码（都在 `NLLB_CODES` 里），
日/韩/俄/泰/阿/印地语不会被再当成中文或英文塞进翻译器。判定不了的（纯数字、标点、
未知脚本）落到 `en`。

翻译器额外暴露（非 ARCH 契约，方便 UI/测试）：`stats`（调用数/片段数/缓存命中/批次数）、
`clear_cache()`、`models_present`、可调属性 `max_chunk_tokens`、`max_decoding_length`、
`repetition_penalty`、`no_repeat_ngram_size`、`cache_capacity`。

## 2. 实现要点（踩坑记录）

1. **源端必须手工补 `</s>`**（最重要）。模型 `config.json` 是
   `add_source_bos=false / add_source_eos=false`，CTranslate2 不会自动加；
   漏了源端 EOS，NLLB 直接退化成重复乱码：
   `我们今天讨论新版本的上线时间。` → `We are today today today today we are today today…`。
   引擎里源端固定拼成 `[nllb_src] + tokens + ["</s>"]`。
2. **`tokenizer.json` 的后处理会多塞 `</s> <unk>`**，且开头会插一个占位。
   所以编码用 `tok.encode(text, add_special_tokens=False)`，特殊符号由引擎自己拼。
3. **语言 token 的 id 不能混用**：`tokenizers` 的 id 空间与模型
   `shared_vocabulary.txt` 之间在语言 token 区相差 1（tokenizer 少一个条目），
   例如 `zho_Hans` 在 tokenizer 里是 256200、在 CT2 词表里是 256201。
   **token 字符串两边完全一致**，因此全程只传字符串、不传 id；
   解码时再把字符串用 tokenizer 转回它自己的 id。
4. **目标语言**用 `target_prefix=[[nllb_tgt]]` 强制；返回的 hypothesis 第一项就是该
   prefix token，解码时要跳过。
5. **多句一起送会丢最后一句**：实测 4 句进、3 句出；400 token 的整段直接少结尾 3 句。
   NLLB 本身又按句对训练，所以切块策略是**一句一块**（超长句再按次级标点/字符硬切），
   整批一次性 `translate_batch` 提交，吞吐不受影响。见第 4 节长文本数据。
6. **缓存**：`(原文, 源, 目标)` → 译文，LRU（默认 512 条，带锁）。
   同传场景大量重复（稳定前缀、重复短句），命中率很高，命中耗时 ~0.02ms。
7. **线程安全**：`load()` 双检锁；CT2 调用串行化（`_gen_lock`）；
   `intra_threads=threads`、`inter_threads=1`。并发 6 线程测试通过。
8. **批量**：一次要翻很多块时自动把批大小放大到 8~32（`max_batch` 是交互场景的批大小）。
   427 字 / 19 块实测：batch=4 用 5.6s，batch=8 用 4.1s，batch=16 用 3.5s。
9. **后处理**：strip；中文/日文场景删除汉字、假名两侧多余空格（**不动英文单词间空格**，
   韩语不删因为韩语用空格分词）；`zh/yue` 目标把紧贴汉字的半角 `, . ? ! : ;` 转全角，
   数字之间的 `.` `,` 不动（`1.5`、`3,000` 安全）。
10. **模型缺失**：`is_ready=False` 不抛异常；`load()` 抛
    `FileNotFoundError`，消息里带缺失文件名、模型目录和 `tools/fetch_models.py --mt`。

## 3. 性能（Ryzen 5 5600 / 6C12T / 16GB，无 GPU，int8）

**注意**：本机同时跑着其他 agent 的测试和桌面程序，绝对值有 ±30% 抖动；
`min` 列接近"空闲地板"。语料：12 条 10~30 字中文 / 12 条 10~25 词英文，逐句冷缓存调 3 轮取分位数。

| 配置 | zh→en p50 / p95 / min | en→zh p50 / p95 / min |
| --- | --- | --- |
| threads=6, beam=2 | **648 / 883 / 453 ms** | **502 / 940 / 309 ms** |
| threads=4, beam=2 | 662 / 1093 / 502 ms | 572 / 771 / 416 ms |
| threads=6, beam=1 | 578 / 848 / 375 ms | 422 / 508 / 253 ms |

其他：

| 场景 | 耗时 |
| --- | --- |
| `translate_many` 5 句/次（batch 4+1） | 0.9~2.1 s（约 160~420 ms/句，比逐句串行快 1.5~2 倍） |
| 长文本 427 字 / 17 块 | 3.5~6.1 s（约 180~360 ms/块） |
| 进程 RSS（模型已加载） | **≈ 722~725 MB**（模型 622 MB int8 + tokenizer + Python） |
| `load()` | 0.8~2.4 s（受磁盘/争抢影响） |
| `warmup()`（双向各一句） | ≈ 0.4 s |
| 缓存命中 | ≈ 0.02 ms |

结论/建议：

- **默认 `beam_size=2` 保留**。beam=1 只快 12~15%（zh→en p50 648→578ms），
  但 zh→en 明显掉质量（见第 5 节，12 句里 3 句明显错译）。单句 <400ms 的目标在
  纯 CPU 上要靠"凑 batch"或换更小模型，不是靠 beam=1。
- **`threads=6` 比 4 好**（p95 zh→en 1093→883ms，批量 2103→1747ms，几乎是白送）。
  `Translator()` 的构造默认值仍是 ARCH 约定的 4，控制器里显式 `Translator(threads=6)` 即可。
- 同传流水线里**攒 2~4 个已提交片段一次 `translate_many`** 比逐句翻译快得多，
  端到端延迟反而更低。
- 与 ASR（num_threads=2）同跑时 6+2=8 线程，12 逻辑核够用。

## 4. 质量评估（人眼检查）

会议/技术类句子基本可用；口语化、专有说法、中文数字是明显短板（NLLB-600M distilled 的
上限，调 beam / repetition_penalty 都改不掉，已验证 1/2/4/5 beam 与 rp 1.0/1.05/1.2、
nrng 0/3/4 组合）。

zh→en 好例子：

| 原文 | 译文 |
| --- | --- |
| 请把屏幕共享打开，我们看一下日志。 | Please turn on the screen sharing and let's look at the log. |
| 翻译模型现在跑在 CPU 上，单句延迟两百毫秒左右。 | The translation model is now running on the CPU, with a single sentence delay of about two hundred milliseconds. |
| 会议纪要我会在今天下班前发到群里。 | The meeting minutes I will send to the group before work today. |

en→zh 好例子：

| 原文 | 译文 |
| --- | --- |
| Our goal is to keep the end-to-end delay under two seconds. | 我们的目标是将端到端延迟保持在2秒以下。 |
| The meeting has been moved to Friday afternoon. | 会议已被推迟到星期五下午。 |
| The translation quality improved a lot after quantization. | 在量化后，翻译质量得到了很大的改善。 |

已知坏例子（**不要当 bug 修**，是模型能力上限）：

| 原文 | 译文 | 问题 |
| --- | --- | --- |
| 这个方案的风险主要在于工期太紧。 | The risk of this scheme is mainly due to the overcrowding. | "工期太紧" → overcrowding（beam=4 才对） |
| 不好意思，刚才网络有点卡，我再说一遍。 | …the network just got a bit of a card… | "卡" 直译成 card |
| 我们下周开始灰度发布，先放百分之一的流量。 | …we're putting **100 percent** of the traffic first. | 百分之一 → 100 percent（数字错） |
| 先停一下，我确认一下需求再继续。 | I'm going to confirm that the demand continues. | 丢"先停一下"，需求 → demand |
| 辛苦了。 | It's hard. | 寒暄语无能 |
| 早上好，各位。 | Good morning, people. | people 生硬 |
| If everything goes well, we will start the beta at the end of March and collect feedback for two weeks. | 如果一切顺利，我们将在3月底开始beta, | **早停**：输出到逗号就结束（换 beam/length_penalty 都复现） |

最后一条是偶发的"提前 EOS"，概率低（测试语料 60+ 句里 1 句）。要彻底解决得换更大模型或
在应用层做"译文被截断"检测重试，当前不做。

## 5. 测试

```powershell
$env:PYTHONIOENCODING="utf-8"
& ".venv\Scripts\python.exe" -X utf8 tests\test_mt.py -v
```

16 个用例：语言表/归一化/检测、zh→en 10 句、en→zh 10 句、ja→zh 3 句、ko→zh 2 句、
auto 检测（含批内混语言）、长文本 427 字不丢内容（关键词校验）、缓存命中、重复 load 幂等、
空串/`translate_many([])`/源=目标、模型缺失报错、6 线程并发、批量与逐句一致性、
延迟量级。结束时打印 avg/p50/p95 与进程 RSS。
