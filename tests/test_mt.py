"""MT 引擎测试（unittest，直接打印译文与延迟）。

运行（在项目根目录）::

    $env:PYTHONIOENCODING="utf-8"
    & ".venv\\Scripts\\python.exe" -X utf8 tests\\test_mt.py -v

覆盖：zh->en 10 句、en->zh 10 句、ja->zh 3 句、ko->zh 2 句、auto 检测、
长文本（>400 字，验证不丢句子）、缓存命中、重复 load 幂等、空串、并发、
模型缺失时的报错。断言只做"脚本/非空/延迟量级"级别的把关，**译文是否通顺
必须人眼看打印结果**。
"""
from __future__ import annotations

import ctypes
import statistics
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine import lang  # noqa: E402
from app.engine.mt import Translator  # noqa: E402

# ------------------------------------------------------------------ 语料

ZH_SENTENCES = [
    "这个方案的风险主要在于工期太紧。",
    "不好意思，刚才网络有点卡，我再说一遍。",
    "这个接口的并发上限是每秒两百次，超过就会限流。",
    "会议纪要我会在今天下班前发到群里。",
    "请把屏幕共享打开，我们看一下日志。",
    "他说话太快了，字幕跟不太上。",
    "我们下周开始灰度发布，先放百分之一的流量。",
    "翻译模型现在跑在 CPU 上，单句延迟两百毫秒左右。",
    "这个问题需要产品和技术一起确认一下优先级。",
    "先停一下，我确认一下需求再继续。",
]

EN_SENTENCES = [
    "The meeting has been moved to Friday afternoon.",
    "Could you share your screen with everyone?",
    "Please make sure the microphone is connected before you start.",
    "We need to roll back the deployment because of the new bug.",
    "The latency is still around two hundred milliseconds.",
    "Let me walk you through the design of the new pipeline.",
    "I think we should postpone this decision until next sprint.",
    "The translation quality improved a lot after quantization.",
    "Can you hear me clearly now?",
    "Our goal is to keep the end-to-end delay under two seconds.",
]

JA_SENTENCES = [
    "会議は午後3時から始まります。",
    "この機能は来月リリースされる予定です。",
    "資料を先に送ってください。",
]

KO_SENTENCES = [
    "회의 자료를 먼저 보내 주세요.",
    "다음 주에 배포할 예정입니다.",
]

# > 400 字符，12 句，用来验证长文本切块后**不丢句子**
LONG_ZH = (
    "今天我们先回顾一下上个季度的整体情况。营收同比增长了百分之二十三，主要来自海外市场。"
    "但是成本也在上升，尤其是服务器和带宽的费用。接下来我们会重点优化推理链路，把延迟降下来。"
    "技术团队已经完成了模型的量化工作，单句延迟从四百毫秒降到了两百毫秒左右。"
    "产品方面，下个月会上线屏幕翻译功能，支持框选区域实时翻译。"
    "市场团队计划在展会期间做一次公开演示，需要提前准备演示脚本和备用设备。"
    "客户端这边还需要一个稳定的接口，保证断网之后能自动重连。"
    "如果模型加载失败，界面要给出明确的提示，并且支持一键重试。"
    "日志要保留最近三天的内容，方便我们排查线上的问题。"
    "另外请把打包脚本整理一份文档，新同事照着做就能跑起来。"
    "顺便提醒一下，下周一是假期，周会提前到周四下午三点。" 
    "如果大家对排期还有异议，现在可以提出来一起讨论。"
    "没有其他问题的话，我们就按这个计划继续推进。"
    "时间控制在半小时以内，尽量不占用大家太多时间。"
    "最后请各位把本周的风险点整理成清单，周五之前发到项目群里。谢谢大家，散会。"
)
# 长文本里必须出现的语义关键词（英文译文），用来抓"整句被丢掉"的 bug
LONG_ZH_KEYWORDS = ["23", "bandwidth", "quant", "screen", "exhibition", "Friday"]

# ------------------------------------------------------------------ 工具


def rss_mb() -> float:
    """当前进程工作集（Windows），非 Windows 返回 -1。"""
    if sys.platform != "win32":
        return -1.0

    class _PMC(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_ulong),
            ("PageFaultCount", ctypes.c_ulong),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    try:
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = ctypes.WinDLL("psapi")
        fn = psapi.GetProcessMemoryInfo
        # 必须显式声明 argtypes，否则默认 c_int 转换会让句柄失效、返回 0
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
        fn.restype = wintypes.BOOL
        counters = _PMC()
        counters.cb = ctypes.sizeof(_PMC)
        if not fn(k32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
            return -1.0
        return counters.WorkingSetSize / 1048576.0
    except Exception:  # noqa: BLE001
        return -1.0


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    if len(v) == 1:
        return v[0]
    k = (len(v) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def cjk_ratio(text: str) -> float:
    return lang.lang_ratio(text)[0]


def latin_ratio(text: str) -> float:
    return lang.lang_ratio(text)[1]


def kana_count(text: str) -> int:
    return sum(1 for ch in text if "\u3040" <= ch <= "\u30ff" or "\u31f0" <= ch <= "\u31ff")


class LatencyLog:
    """收集延迟，测试结束统一打印。"""

    def __init__(self) -> None:
        self.single_zh_en: list[float] = []
        self.single_en_zh: list[float] = []
        self.ja_ko: list[float] = []
        self.long: list[float] = []
        self.batch: list[float] = []

    def report(self) -> str:
        lines = ["", "=" * 72, "延迟汇总（毫秒，含本进程与其他 agent 抢 CPU 的噪声）"]
        for label, data in (
            ("zh->en 单句", self.single_zh_en),
            ("en->zh 单句", self.single_en_zh),
            ("ja/ko->zh 单句", self.ja_ko),
            (f"长文本({len(LONG_ZH)} 字, 逐句批量)", self.long),
            ("translate_many 批量(5 句/次)", self.batch),
        ):
            if not data:
                continue
            lines.append(
                f"  {label:28s} n={len(data):3d}  avg={statistics.mean(data):7.1f}"
                f"  p50={pct(data, 0.5):7.1f}  p95={pct(data, 0.95):7.1f}  max={max(data):7.1f}"
            )
        lines.append(f"  进程 RSS: {rss_mb():.0f} MB")
        lines.append("=" * 72)
        return "\n".join(lines)


LOG = LatencyLog()
_TRANSLATOR: Translator | None = None


def tearDownModule() -> None:
    print(LOG.report())
    if _TRANSLATOR is not None:
        _TRANSLATOR.close()


# ------------------------------------------------------------------ 语言表（无需模型）


class TestLangTables(unittest.TestCase):
    def test_supported_order_and_codes(self) -> None:
        self.assertEqual(lang.SUPPORTED[0], "auto")
        self.assertEqual(lang.SUPPORTED[:3], ["auto", "zh", "en"])
        self.assertNotIn("auto", lang.TARGET_LANGS)
        for code in lang.SUPPORTED:
            self.assertTrue(lang.display_name(code), code)
            self.assertTrue(lang.display_name_en(code), code)
            if code != "auto":
                self.assertTrue(lang.nllb_code(code).endswith(("Latn", "Cyrl", "Arab", "Hans", "Hant", "Jpan", "Hang", "Thai", "Deva")), code)
        self.assertEqual(lang.nllb_code("zh"), "zho_Hans")
        self.assertEqual(lang.nllb_code("en"), "eng_Latn")
        self.assertEqual(lang.nllb_code("ja"), "jpn_Jpan")
        self.assertEqual(lang.nllb_code("ko"), "kor_Hang")
        with self.assertRaises(ValueError):
            lang.nllb_code("auto")
        with self.assertRaises(ValueError):
            lang.nllb_code("xx")

    def test_normalize(self) -> None:
        self.assertEqual(lang.normalize("zh-CN"), "zh")
        self.assertEqual(lang.normalize("ZH_hans"), "zh")
        self.assertEqual(lang.normalize("chinese"), "zh")
        self.assertEqual(lang.normalize(""), "auto")
        self.assertEqual(lang.normalize("AUTO"), "auto")
        self.assertEqual(lang.normalize("eng_Latn"), "en")
        self.assertEqual(lang.normalize("ko-KR"), "ko")
        with self.assertRaises(ValueError):
            lang.normalize("klingon")

    def test_detect_lang(self) -> None:
        self.assertEqual(lang.detect_lang("今天下午三点开会。"), "zh")
        self.assertEqual(lang.detect_lang("Let's start the demo now."), "en")
        self.assertEqual(lang.detect_lang(""), "en")
        # 混合文本按占比
        self.assertEqual(lang.detect_lang("今天我们用 PyTorch 训练模型"), "zh")
        self.assertEqual(lang.detect_lang("we use 中文 sometimes"), "en")
        # 细粒度：日/韩不会被当成中文；detect_lang 现在直接返回细粒度短码
        self.assertEqual(lang.detect_lang_ext("会議は午後3時から始まります。"), "ja")
        self.assertEqual(lang.detect_lang_ext("회의는 3시에 시작합니다."), "ko")
        self.assertEqual(lang.detect_lang_ext("今天下午三点开会。"), "zh")
        self.assertEqual(lang.detect_lang("会議は午後3時から始まります。"), "ja")
        self.assertEqual(lang.detect_lang("회의는 3시에 시작합니다."), "ko")

    def test_detect_lang_scripts(self) -> None:
        """西里尔/泰/阿拉伯/天城文按脚本识别，不再一律当成英文。"""
        cases = [
            ("Привет, как дела?", "ru"),
            ("สวัสดีครับ สบายดีไหม", "th"),
            ("مرحبا كيف حالك", "ar"),
            ("नमस्ते कैसे हो", "hi"),
        ]
        for text, expect in cases:
            self.assertEqual(lang.detect_lang_ext(text), expect, text)
            self.assertEqual(lang.detect_lang(text), expect, text)
            self.assertIn(lang.detect_lang_ext(text), lang.NLLB_CODES)
        # 纯数字/符号仍是 en；未知脚本（希腊字母）没有短码，仍落到 en
        self.assertEqual(lang.detect_lang_ext("12345 !!!"), "en")
        self.assertEqual(lang.detect_lang_ext("Γειά σου"), "en")
        # 中文里夹少量西里尔字母仍是中文
        self.assertEqual(lang.detect_lang_ext("今天我们讨论 Привет 这个词"), "zh")


# ------------------------------------------------------------------ 翻译（需要模型）


class TestTranslator(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        global _TRANSLATOR
        _TRANSLATOR = Translator()
        if not _TRANSLATOR.models_present:
            raise unittest.SkipTest(f"MT 模型缺失: {_TRANSLATOR.model_dir}，先跑 tools/fetch_models.py --mt")
        print(f"\n[setup] 模型目录: {_TRANSLATOR.model_dir}")
        t0 = time.perf_counter()
        _TRANSLATOR.load()
        print(f"[setup] load() {(time.perf_counter() - t0) * 1000:.0f} ms, RSS={rss_mb():.0f} MB")
        t0 = time.perf_counter()
        _TRANSLATOR.warmup()
        print(f"[setup] warmup() {(time.perf_counter() - t0) * 1000:.0f} ms")

    @property
    def tr(self) -> Translator:
        assert _TRANSLATOR is not None
        return _TRANSLATOR

    def _timed(self, text: str, src: str, tgt: str) -> tuple[str, float]:
        t0 = time.perf_counter()
        out = self.tr.translate(text, src, tgt)
        return out, (time.perf_counter() - t0) * 1000.0

    # -------------------------------------------------- zh -> en

    def test_zh_to_en_10(self) -> None:
        print("\n---- zh -> en（10 句）----")
        for src in ZH_SENTENCES:
            out, ms = self._timed(src, "zh", "en")
            LOG.single_zh_en.append(ms)
            print(f"  [{ms:6.0f}ms] {src}\n            => {out}")
            self.assertTrue(out.strip(), f"空译文: {src}")
            self.assertNotEqual(out.strip(), src.strip())
            self.assertGreater(latin_ratio(out), 0.6, f"英文输出不像英文: {out}")
            self.assertLess(cjk_ratio(out), 0.25, f"英文输出仍有大量汉字: {out}")
            self.assertNotIn("<unk>", out)
            self.assertNotIn("▁", out)

    # -------------------------------------------------- en -> zh

    def test_en_to_zh_10(self) -> None:
        print("\n---- en -> zh（10 句）----")
        for src in EN_SENTENCES:
            out, ms = self._timed(src, "en", "zh")
            LOG.single_en_zh.append(ms)
            print(f"  [{ms:6.0f}ms] {src}\n            => {out}")
            self.assertTrue(out.strip(), f"空译文: {src}")
            self.assertGreater(cjk_ratio(out), 0.5, f"中文输出不像中文: {out}")
            self.assertLess(latin_ratio(out), 0.35, f"中文输出英文单词过多: {out}")
            # 中文场景不允许出现英文句点结尾
            self.assertFalse(out.strip().endswith("."), f"未转全角标点: {out}")

    # -------------------------------------------------- ja/ko -> zh

    def test_ja_to_zh_3(self) -> None:
        print("\n---- ja -> zh（3 句）----")
        for src in JA_SENTENCES:
            out, ms = self._timed(src, "ja", "zh")
            LOG.ja_ko.append(ms)
            print(f"  [{ms:6.0f}ms] {src}\n            => {out}")
            self.assertTrue(out.strip())
            self.assertGreater(cjk_ratio(out), 0.5, f"不像中文: {out}")
            self.assertEqual(kana_count(out), 0, f"译文残留日文假名: {out}")

    def test_ko_to_zh_2(self) -> None:
        print("\n---- ko -> zh（2 句）----")
        for src in KO_SENTENCES:
            out, ms = self._timed(src, "ko", "zh")
            LOG.ja_ko.append(ms)
            print(f"  [{ms:6.0f}ms] {src}\n            => {out}")
            self.assertTrue(out.strip())
            self.assertGreater(cjk_ratio(out), 0.5, f"不像中文: {out}")
            self.assertFalse(any("\uac00" <= ch <= "\ud7af" for ch in out), f"译文残留韩文: {out}")

    # -------------------------------------------------- auto 检测

    def test_auto_detect(self) -> None:
        print("\n---- auto 检测 ----")
        zh_src = "我们明天上午十点再对一下进度。"
        out_auto = self.tr.translate(zh_src, "auto", "en")
        self.tr.clear_cache()
        out_fixed = self.tr.translate(zh_src, "zh", "en")
        print(f"  auto  : {out_auto}\n  zh    : {out_fixed}")
        self.assertTrue(out_auto)
        self.assertEqual(out_auto, out_fixed, "auto 检测结果与显式 zh 不一致")

        en_src = "We will review the progress tomorrow morning."
        out_auto = self.tr.translate(en_src, "auto", "zh")
        self.tr.clear_cache()
        out_fixed = self.tr.translate(en_src, "en", "zh")
        print(f"  auto  : {out_auto}\n  en    : {out_fixed}")
        self.assertEqual(out_auto, out_fixed)

        # 批内混合语言
        mixed = self.tr.translate_many(["今天辛苦了。", "Good job today."], "auto", "zh")
        print(f"  混合批: {mixed}")
        self.assertGreater(cjk_ratio(mixed[0]), 0.5)
        self.assertGreater(cjk_ratio(mixed[1]), 0.5)

    # -------------------------------------------------- 长文本

    def test_long_text_not_truncated(self) -> None:
        print(f"\n---- 长文本（{len(LONG_ZH)} 字）----")
        self.assertGreater(len(LONG_ZH), 400, "测试语料应超过 400 字")
        chunks = self.tr._split_chunks(LONG_ZH)
        print(f"  切成 {len(chunks)} 块: {[len(c) for c in chunks]} 字")
        self.assertGreater(len(chunks), 3)

        out, ms = self._timed(LONG_ZH, "zh", "en")
        LOG.long.append(ms)
        print(f"  [{ms:.0f}ms] {out}")
        self.assertTrue(out)
        self.assertGreater(len(out), 200)
        low = out.lower()
        missing = [k for k in LONG_ZH_KEYWORDS if k.lower() not in low]
        self.assertFalse(missing, f"长文本译文丢了内容: {missing}\n{out}")
        self.assertGreater(latin_ratio(out), 0.7)
        self.assertLess(cjk_ratio(out), 0.2)

    # -------------------------------------------------- 缓存

    def test_cache_hit(self) -> None:
        text = "缓存测试：请把会议纪要发给我。"
        self.tr.clear_cache()
        before = self.tr.stats["cache_hits"]
        first, ms1 = self._timed(text, "zh", "en")
        second, ms2 = self._timed(text, "zh", "en")
        after = self.tr.stats["cache_hits"]
        print(f"\n---- 缓存 ----\n  首次 {ms1:.0f}ms: {first}\n  二次 {ms2:.2f}ms: {second}")
        self.assertEqual(first, second)
        self.assertEqual(after, before + 1)
        self.assertLess(ms2, 5.0, "缓存命中应远快于重新推理")

    # -------------------------------------------------- load 幂等 / 缺失 / 并发

    def test_load_idempotent(self) -> None:
        t0 = time.perf_counter()
        self.tr.load()
        self.tr.load()
        dt = (time.perf_counter() - t0) * 1000
        print(f"\n---- 重复 load 幂等 ----\n  两次 load() 共 {dt:.2f} ms")
        self.assertTrue(self.tr.is_ready)
        self.assertLess(dt, 50.0, "已加载时 load() 应立即返回")
        out = self.tr.translate("幂等性检查。", "zh", "en")
        self.assertTrue(out)

    def test_missing_model_raises(self) -> None:
        tr = Translator(model_dir=Path(ROOT) / "no-such-model-dir")
        self.assertFalse(tr.models_present)
        self.assertFalse(tr.is_ready)  # 未加载不抛异常
        with self.assertRaises(FileNotFoundError) as ctx:
            tr.load()
        msg = str(ctx.exception)
        print(f"\n---- 模型缺失 ----\n  {msg}")
        self.assertIn("fetch_models.py", msg)
        self.assertIn("--mt", msg)

    def test_empty_and_edge_inputs(self) -> None:
        self.assertEqual(self.tr.translate("", "zh", "en"), "")
        self.assertEqual(self.tr.translate("   \n\t ", "zh", "en"), "")
        self.assertEqual(self.tr.translate_many([], "zh", "en"), [])
        outs = self.tr.translate_many(["", "你好。", ""], "zh", "en")
        self.assertEqual(len(outs), 3)
        self.assertEqual(outs[0], "")
        self.assertEqual(outs[2], "")
        self.assertTrue(outs[1])
        # 源=目标 直接原样返回
        self.assertEqual(self.tr.translate("原样返回。", "zh", "zh"), "原样返回。")
        with self.assertRaises(ValueError):
            self.tr.translate("hi", "en", "auto")
        with self.assertRaises(ValueError):
            self.tr.translate("hi", "en", "klingon")

    def test_translate_many_batch(self) -> None:
        texts = ["请把日志发给我。", "这个功能什么时候上线？", "好的，我马上处理。", "会议改到下午三点。", "谢谢大家。"]
        t0 = time.perf_counter()
        outs = self.tr.translate_many(texts, "zh", "en")
        ms = (time.perf_counter() - t0) * 1000
        LOG.batch.append(ms)
        print(f"\n---- translate_many（5 句，{ms:.0f}ms）----")
        for a, b in zip(texts, outs):
            print(f"  {a} => {b}")
        self.assertEqual(len(outs), len(texts))
        for o in outs:
            self.assertTrue(o.strip())
            self.assertGreater(latin_ratio(o), 0.5)

        # 同样的批量调用必须走缓存、结果完全一致
        again = self.tr.translate_many(texts, "zh", "en")
        self.assertEqual(outs, again, "同一批重复调用结果不一致（缓存未生效）")

        # 批量与逐句结果允许措辞有差异（int8 + padding 会让 beam search 抖动），
        # 但都要通顺且非空——打印出来人眼比对
        self.tr.clear_cache()
        singles = [self.tr.translate(t, "zh", "en") for t in texts]
        self.tr.clear_cache()
        batch = self.tr.translate_many(texts, "zh", "en")
        for a, b in zip(singles, batch):
            self.assertTrue(b.strip())
            self.assertGreater(latin_ratio(b), 0.5)
        print(f"\n  逐句: {singles}\n  批量: {batch}")

    def test_thread_safety(self) -> None:
        texts = ZH_SENTENCES[:6]
        results: list[str] = [""] * len(texts)
        errors: list[BaseException] = []
        self.tr.clear_cache()

        def work(i: int) -> None:
            try:
                results[i] = self.tr.translate(texts[i], "zh", "en")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(i,)) for i in range(len(texts))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        print(f"\n---- 6 线程并发 ----\n  errors={errors}\n  {results[:2]}")
        self.assertFalse(errors)
        for r in results:
            self.assertTrue(r.strip())

    def test_single_sentence_latency(self) -> None:
        """延迟量级检查（真正数值看汇总表；这里只挡住"慢到不能用"）。"""
        self.tr.clear_cache()  # 必须冷启动，否则测到的是缓存命中
        lat: list[float] = []
        for text in EN_SENTENCES[:6]:
            _, ms = self._timed(text, "en", "zh")
            lat.append(ms)
        p95 = pct(lat, 0.95)
        print(f"\n---- 延迟量级 ----\n  p50={pct(lat, 0.5):.0f}ms p95={p95:.0f}ms  {[round(x) for x in lat]}")
        self.assertLess(p95, 3000.0, f"单句延迟过高: p95={p95:.0f}ms")


if __name__ == "__main__":
    print(f"Python {sys.version.split()[0]}  进程 RSS={rss_mb():.0f} MB")
    unittest.main(verbosity=2)
