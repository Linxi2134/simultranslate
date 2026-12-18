"""OCR 语言选项测试：Windows OCR 语言列表 / 语言解析 / 识别门控 / model_cache 缓存键。

运行（在 D:\\翻译 下）：
    $env:PYTHONIOENCODING="utf-8"; .venv\\Scripts\\python.exe -m unittest tests.test_ocr_lang -v

不依赖 winrt / rapidocr / onnx 模型：Windows API 用假模块或 monkeypatch，RapidOCR 用桩替身。
"""
from __future__ import annotations

import contextlib
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine import model_cache, ocr  # noqa: E402
from app.models import OcrLine  # noqa: E402

_HAS_RAPIDOCR = importlib.util.find_spec("rapidocr_onnxruntime") is not None

#: 让 ``import winrt...`` 直接失败的假 sys.modules 条目（模拟未安装 winrt / 非 Windows）
_WINRT_BLOCKED = {
    "winrt": None,
    "winrt.windows": None,
    "winrt.windows.media": None,
    "winrt.windows.media.ocr": None,
}


def _fake_winrt_modules(langs: list[str]) -> dict[str, types.ModuleType]:
    """构造假的 winrt.windows.media.ocr 模块（不依赖真实 winrt）。"""

    class _FakeLang:
        def __init__(self, tag: str) -> None:
            self.language_tag = tag

    class _FakeWinOcr:
        available_recognizer_languages = [_FakeLang(tag) for tag in langs]

    modules = {
        name: types.ModuleType(name)
        for name in (
            "winrt",
            "winrt.windows",
            "winrt.windows.media",
            "winrt.windows.media.ocr",
        )
    }
    setattr(modules["winrt.windows.media.ocr"], "OcrEngine", _FakeWinOcr)
    return modules


@contextlib.contextmanager
def _fake_winrt(langs: list[str]):
    with mock.patch.dict(sys.modules, _fake_winrt_modules(langs)):
        yield


class TestInstalledWindowsOcrLangs(unittest.TestCase):
    """``installed_windows_ocr_langs``：列表、去重、排序、缓存与异常兜底。"""

    def setUp(self) -> None:
        ocr._reset_windows_lang_cache()

    def tearDown(self) -> None:
        ocr._reset_windows_lang_cache()

    def test_returns_list_and_never_raises(self) -> None:
        first = ocr.installed_windows_ocr_langs(refresh=True)
        self.assertIsInstance(first, list)
        for tag in first:
            self.assertIsInstance(tag, str)
            self.assertTrue(tag)
        # 返回副本：调用方修改列表不会污染缓存
        second = ocr.installed_windows_ocr_langs()
        self.assertEqual(second, first)
        first.append("mutated")
        self.assertEqual(ocr.installed_windows_ocr_langs(), second)

    def test_winrt_missing_returns_empty_list(self) -> None:
        with mock.patch.dict(sys.modules, _WINRT_BLOCKED):
            self.assertEqual(ocr.installed_windows_ocr_langs(refresh=True), [])
            self.assertEqual(ocr.installed_windows_ocr_langs(), [])

    def test_dedupes_sorts_en_us_first_and_preserves_case(self) -> None:
        with _fake_winrt(["ZH-Hans-CN", "en-US", "ja", "en-US", "JA", "zh-hans-cn"]):
            langs = ocr.installed_windows_ocr_langs(refresh=True)
        # 去重（大小写不敏感，保留首次出现的写法）；en-US 置顶，其余按标签排序
        self.assertEqual(langs, ["en-US", "ja", "ZH-Hans-CN"])

    def test_refresh_bypasses_cache(self) -> None:
        modules = _fake_winrt_modules(["ja"])
        with mock.patch.dict(sys.modules, modules):
            self.assertEqual(ocr.installed_windows_ocr_langs(refresh=True), ["ja"])
            win_ocr = getattr(modules["winrt.windows.media.ocr"], "OcrEngine")
            win_ocr.available_recognizer_languages = [
                types.SimpleNamespace(language_tag="ko")
            ]
            self.assertEqual(
                ocr.installed_windows_ocr_langs(), ["ja"], "未 refresh 应命中缓存"
            )
            self.assertEqual(ocr.installed_windows_ocr_langs(refresh=True), ["ko"])


class TestOcrEngineLanguageOptions(unittest.TestCase):
    """OcrEngine 构造参数：默认值不变，windows_lang 仅关键字传入。"""

    def test_defaults_unchanged(self) -> None:
        engine = ocr.OcrEngine()
        self.assertEqual(engine.windows_lang, "auto")
        self.assertTrue(engine.windows_latin)
        self.assertEqual(engine.min_score, 0.5)
        self.assertEqual(engine.last_backend, "rapidocr")
        self.assertFalse(engine.is_ready, "构造 OcrEngine 不应加载模型")

    def test_windows_lang_stored_and_normalized(self) -> None:
        self.assertEqual(ocr.OcrEngine(windows_lang="off").windows_lang, "off")
        self.assertEqual(ocr.OcrEngine(windows_lang="  ja-JP ").windows_lang, "ja-JP")
        self.assertEqual(ocr.OcrEngine(windows_lang="").windows_lang, "auto")
        self.assertEqual(ocr.OcrEngine(windows_lang=None).windows_lang, "auto")  # type: ignore[arg-type]

    def test_windows_lang_is_keyword_only(self) -> None:
        with self.assertRaises(TypeError):
            ocr.OcrEngine(0.5, "off")  # type: ignore[misc]

    def test_existing_caller_signature_still_works(self) -> None:
        engine = ocr.OcrEngine(min_score=0.6, num_threads=4)
        self.assertEqual(engine.windows_lang, "auto")
        self.assertEqual(engine.min_score, 0.6)
        self.assertEqual(engine.num_threads, 4)


_INSTALLED = ["ja-JP", "en-US"]


class TestWindowsLangResolution(unittest.TestCase):
    """``_resolve_windows_lang`` / ``_windows_ocr_lang``：auto / off / 指定标签 / 回退。"""

    def setUp(self) -> None:
        ocr._reset_windows_lang_cache()
        self._installed = mock.patch.object(
            ocr,
            "installed_windows_ocr_langs",
            side_effect=lambda refresh=False: list(_INSTALLED),
        )
        self._installed.start()

    def tearDown(self) -> None:
        self._installed.stop()
        ocr._reset_windows_lang_cache()

    def test_off_aliases_disable_windows(self) -> None:
        for value in ("off", "none", "rapid", "rapidocr", "OFF", "RapidOCR", "  None  "):
            with self.subTest(value=value):
                self.assertIsNone(ocr._resolve_windows_lang(value))
                self.assertIsNone(ocr._windows_ocr_lang(value))

    def test_auto_prefers_en_us(self) -> None:
        self.assertEqual(ocr._resolve_windows_lang("auto"), "en-US")
        self.assertEqual(ocr._windows_ocr_lang("auto"), "en-US")
        # 无参数调用保持向后兼容（旧代码的 auto 语义）
        self.assertEqual(ocr._windows_ocr_lang(), "en-US")

    def test_explicit_installed_tag_used(self) -> None:
        self.assertEqual(ocr._resolve_windows_lang("ja-JP"), "ja-JP")
        self.assertEqual(ocr._windows_ocr_lang("ja-JP"), "ja-JP")
        # 标签比较大小写不敏感，返回已安装列表里的写法
        self.assertEqual(ocr._resolve_windows_lang("ja-jp"), "ja-JP")
        self.assertEqual(ocr._windows_ocr_lang("JA-JP"), "ja-JP")

    def test_unknown_tag_falls_back_to_auto(self) -> None:
        self.assertEqual(ocr._resolve_windows_lang("ko-KR"), "en-US")
        self.assertEqual(ocr._windows_ocr_lang("ko-KR"), "en-US")

    def test_auto_picks_en_gb_then_first_en_then_none(self) -> None:
        for langs, expected in (
            (["ja-JP", "en-GB", "en-AU"], "en-GB"),
            (["ja-JP", "en-AU", "en"], "en-AU"),
            (["ja-JP", "zh-Hans"], None),
            ([], None),
        ):
            with self.subTest(langs=langs):
                ocr._reset_windows_lang_cache()
                with mock.patch.object(
                    ocr, "installed_windows_ocr_langs", return_value=list(langs)
                ):
                    self.assertEqual(ocr._windows_ocr_lang("auto"), expected)

    def test_win_state_checked_is_respected(self) -> None:
        with mock.patch.object(
            ocr, "_WIN_STATE", {"checked": True, "lang": "xx-XX", "error": ""}
        ):
            self.assertEqual(ocr._windows_ocr_lang("auto"), "xx-XX")
            # 显式语言不受 auto 的 _WIN_STATE 影响，仍按已安装列表解析
            self.assertEqual(ocr._windows_ocr_lang("ja-JP"), "ja-JP")

    def test_explicit_tag_follows_installed_list(self) -> None:
        self.assertEqual(ocr._windows_ocr_lang("ja-JP"), "ja-JP")
        with mock.patch.object(ocr, "installed_windows_ocr_langs", return_value=["en-US"]):
            self.assertEqual(
                ocr._windows_ocr_lang("ja-JP"), "en-US", "未安装标签应立即回退 auto"
            )

    def test_auto_resolution_cached_until_reset(self) -> None:
        self.assertEqual(ocr._windows_ocr_lang("auto"), "en-US")
        with mock.patch.object(ocr, "installed_windows_ocr_langs", return_value=["ja-JP"]):
            self.assertEqual(ocr._windows_ocr_lang("auto"), "en-US", "auto 沿用 _WIN_STATE 缓存")
            ocr._reset_windows_lang_cache()
            self.assertIsNone(ocr._windows_ocr_lang("auto"), "重置后按新安装列表重新探测")

    def test_windows_latin_lines_off_returns_none(self) -> None:
        img = np.zeros((16, 32, 3), dtype=np.uint8)
        self.assertIsNone(ocr._windows_latin_lines(img, "off"))
        self.assertIsNone(ocr._windows_latin_lines(img, "none"))


def _rapid_result(text: str):
    """构造 RapidOCR 风格的返回值：一条横排文本。"""
    return [[[[10, 8], [70, 8], [70, 24], [10, 24]], text, 0.95]]


class _FakeRapid:
    """RapidOCR 桩：只记录调用、返回固定结果，不加载任何模型。"""

    def __init__(self, text: str = "") -> None:
        self.result = _rapid_result(text) if text else None
        self.calls = 0

    def __call__(self, bgr, **kwargs):
        self.calls += 1
        return self.result, [0.01, 0.01, 0.01]


def _stub_engine(
    windows_lang: str, rapid: _FakeRapid, *, windows_latin: bool = True
) -> ocr.OcrEngine:
    """构造不加载模型的 OcrEngine，用 ``rapid`` 桩顶替 RapidOCR。"""
    engine = ocr.OcrEngine(windows_lang=windows_lang, windows_latin=windows_latin)
    engine._ensure = lambda: rapid  # type: ignore[method-assign]
    return engine


class TestWindowsOcrGating(unittest.TestCase):
    """识别门控：off / windows_latin=False / 非英文标签 / auto 与英文标签的拉丁限制。"""

    IMG = np.zeros((32, 80, 3), dtype=np.uint8)
    EN_LANGS = ["ja-JP", "en-US"]

    def setUp(self) -> None:
        ocr._reset_windows_lang_cache()

    def tearDown(self) -> None:
        ocr._reset_windows_lang_cache()

    def _installed(self, langs: list[str] | None = None):
        return mock.patch.object(
            ocr,
            "installed_windows_ocr_langs",
            side_effect=lambda refresh=False: list(langs if langs is not None else self.EN_LANGS),
        )

    # -- 纯规则 -----------------------------------------------------------------
    def test_windows_any_text_helper(self) -> None:
        self.assertTrue(ocr._windows_any_text("ja-JP"))
        self.assertTrue(ocr._windows_any_text("zh-Hans-CN"))
        self.assertFalse(ocr._windows_any_text("en-US"))
        self.assertFalse(ocr._windows_any_text("en-GB"))
        self.assertFalse(ocr._windows_any_text(None))
        self.assertFalse(ocr._windows_any_text(""))

    def test_windows_covers_rapid_rule(self) -> None:
        # auto/英文模式：Windows OCR 不能比 RapidOCR 少太多字母，且至少 4 个字母
        self.assertTrue(ocr._windows_covers_rapid("Hello world", "Hello world"))
        self.assertFalse(ocr._windows_covers_rapid("Hello world", "Hi"))
        self.assertFalse(ocr._windows_covers_rapid("test", "tex"))
        self.assertTrue(ocr._windows_covers_rapid("", "abcd"))

    # -- off / windows_latin=False ----------------------------------------------
    def test_off_skips_windows_and_uses_rapidocr(self) -> None:
        rapid = _FakeRapid("Hello world")
        engine = _stub_engine("off", rapid)
        with self._installed(), mock.patch.object(
            ocr, "_windows_latin_lines", side_effect=AssertionError("off 不应调用 Windows OCR")
        ):
            lines = engine.recognize(self.IMG)
        self.assertEqual([ln.text for ln in lines], ["Hello world"])
        self.assertEqual(rapid.calls, 1)
        self.assertEqual(engine.last_backend, "rapidocr")

    def test_windows_latin_false_skips_windows_even_for_explicit_tag(self) -> None:
        rapid = _FakeRapid("こんにちは")
        engine = _stub_engine("ja-JP", rapid, windows_latin=False)
        with self._installed(), mock.patch.object(
            ocr,
            "_windows_latin_lines",
            side_effect=AssertionError("windows_latin=False 不应调用 Windows OCR"),
        ):
            lines = engine.recognize(self.IMG)
        self.assertEqual(rapid.calls, 1)
        self.assertEqual([ln.text for ln in lines], ["こんにちは"])
        self.assertEqual(engine.last_backend, "rapidocr")

    # -- 显式非英文标签：任意文本走 Windows OCR ----------------------------------
    def test_explicit_non_english_uses_windows_for_any_text(self) -> None:
        rapid = _FakeRapid("这是中文，不应该走 RapidOCR")
        engine = _stub_engine("ja-JP", rapid)
        win_lines = [OcrLine(text="これは日本語です", box=(4, 4, 70, 20), score=1.0)]
        with self._installed(["ja-JP", "en-US"]), mock.patch.object(
            ocr, "_windows_latin_lines", return_value=win_lines
        ) as m_win:
            lines = engine.recognize(self.IMG)
        self.assertEqual(lines, win_lines)
        self.assertEqual(rapid.calls, 0, "用户明确选定日文时不应先跑 RapidOCR")
        self.assertEqual(engine.last_backend, "windows")
        self.assertEqual(engine.last_ms, 0.0)
        self.assertEqual(m_win.call_args.args[1], "ja-JP")

    def test_explicit_non_english_falls_back_to_rapidocr(self) -> None:
        rapid = _FakeRapid("これは日本語です")
        engine = _stub_engine("ja-JP", rapid)
        with self._installed(["ja-JP"]), mock.patch.object(
            ocr, "_windows_latin_lines", return_value=None
        ) as m_win:
            lines = engine.recognize(self.IMG)
        self.assertEqual([ln.text for ln in lines], ["これは日本語です"])
        self.assertEqual(rapid.calls, 1)
        self.assertEqual(m_win.call_count, 1)
        self.assertEqual(engine.last_backend, "rapidocr", "Windows OCR 无结果时应保留 RapidOCR")

    def test_uninstalled_tag_falls_back_to_auto_gating(self) -> None:
        rapid = _FakeRapid("Hello world")
        engine = _stub_engine("ko-KR", rapid)
        win_lines = [OcrLine(text="Hello world", box=(4, 4, 70, 20), score=1.0)]
        with self._installed(["ja-JP", "en-US"]), mock.patch.object(
            ocr, "_windows_latin_lines", return_value=win_lines
        ) as m_win:
            lines = engine.recognize(self.IMG)
        self.assertEqual(lines, win_lines)
        self.assertEqual(m_win.call_args.args[1], "en-US", "未安装标签应回退 auto（en-US）")
        self.assertEqual(engine.last_backend, "windows")

    # -- auto / 英文标签：保持原有的拉丁文本限制 --------------------------------
    def test_explicit_english_keeps_latin_gate(self) -> None:
        rapid = _FakeRapid("中文文本")
        engine = _stub_engine("en-US", rapid)
        win_lines = [OcrLine(text="中文文本", box=(4, 4, 70, 20), score=1.0)]
        with self._installed(["en-US"]), mock.patch.object(
            ocr, "_windows_latin_lines", return_value=win_lines
        ) as m_win:
            lines = engine.recognize(self.IMG)
        self.assertEqual([ln.text for ln in lines], ["中文文本"])
        self.assertEqual(rapid.calls, 1)
        self.assertEqual(m_win.call_count, 0, "英文/auto 模式下中文文本不应调用 Windows OCR")
        self.assertEqual(engine.last_backend, "rapidocr")

    def test_auto_latin_text_uses_windows_result(self) -> None:
        rapid = _FakeRapid("Hello world")
        engine = _stub_engine("auto", rapid)
        win_lines = [OcrLine(text="Hello world", box=(4, 4, 70, 20), score=1.0)]
        with self._installed(["en-US", "ja"]), mock.patch.object(
            ocr, "_windows_latin_lines", return_value=win_lines
        ) as m_win:
            lines = engine.recognize(self.IMG)
        self.assertEqual(lines, win_lines)
        self.assertEqual(rapid.calls, 1)
        self.assertEqual(m_win.call_count, 1, "auto 模式应在 RapidOCR 无中文后用 Windows OCR 复核")
        self.assertEqual(engine.last_backend, "windows")
        self.assertTrue(engine._prefer_windows)

    def test_auto_keeps_rapid_when_windows_drops_text(self) -> None:
        rapid = _FakeRapid("Hello world from OCR")
        engine = _stub_engine("auto", rapid)
        win_lines = [OcrLine(text="Hi", box=(4, 4, 20, 20), score=1.0)]
        with self._installed(["en-US"]), mock.patch.object(
            ocr, "_windows_latin_lines", return_value=win_lines
        ):
            lines = engine.recognize(self.IMG)
        self.assertEqual([ln.text for ln in lines], ["Hello world from OCR"])
        self.assertEqual(engine.last_backend, "rapidocr")
        self.assertFalse(engine._prefer_windows)

    def test_previous_frame_prefers_windows_fast_path(self) -> None:
        rapid = _FakeRapid("Hello world")
        engine = _stub_engine("auto", rapid)
        engine._prefer_windows = True
        win_lines = [OcrLine(text="Hello world", box=(4, 4, 70, 20), score=1.0)]
        with self._installed(["en-US"]), mock.patch.object(
            ocr, "_windows_latin_lines", return_value=win_lines
        ) as m_win:
            lines = engine.recognize(self.IMG)
        self.assertEqual(lines, win_lines)
        self.assertEqual(rapid.calls, 0, "上一帧纯英文时应跳过 RapidOCR")
        self.assertEqual(m_win.call_count, 1)
        self.assertEqual(engine.last_backend, "windows")
        self.assertTrue(engine._prefer_windows)


@unittest.skipUnless(_HAS_RAPIDOCR, "需要 rapidocr_onnxruntime：仅构造 OcrEngine（不加载模型）")
class TestModelCacheOcrLang(unittest.TestCase):
    """model_cache.get_ocr：windows_lang 参与缓存键，默认调用行为不变。"""

    def setUp(self) -> None:
        model_cache.shutdown()

    def tearDown(self) -> None:
        model_cache.shutdown()

    def _get_ocr(self, *args, **kwargs):
        """调用 model_cache.get_ocr；依赖缺失导致 ImportError 时按环境跳过。"""
        try:
            return model_cache.get_ocr(*args, **kwargs)
        except ImportError as exc:  # pragma: no cover - 取决于运行环境
            self.skipTest(f"OCR 引擎依赖不可用：{exc}")

    def test_default_call_returns_auto_engine(self) -> None:
        engine = self._get_ocr()
        self.assertEqual(engine.windows_lang, "auto")
        self.assertIs(self._get_ocr(0.5, 4), engine)
        self.assertIs(self._get_ocr(0.5, 4, "auto"), engine)

    def test_language_is_part_of_cache_key(self) -> None:
        off_engine = self._get_ocr(0.5, 4, "off")
        self.assertEqual(off_engine.windows_lang, "off")
        self.assertIs(
            self._get_ocr(0.5, 4, "off"), off_engine, "同语言重复调用应复用同一引擎"
        )
        auto_engine = self._get_ocr(0.5, 4, "auto")
        self.assertEqual(auto_engine.windows_lang, "auto")
        self.assertIsNot(auto_engine, off_engine, "语言变化应换用对应语言的引擎")
        ja_engine = self._get_ocr(0.5, 4, "ja-JP")
        self.assertEqual(ja_engine.windows_lang, "ja-JP")
        self.assertIsNot(ja_engine, auto_engine)
        self.assertIs(self._get_ocr(0.5, 4, "ja-JP"), ja_engine)
        back = self._get_ocr(0.5, 4, "off")
        self.assertEqual(back.windows_lang, "off")
        self.assertIsNot(back, off_engine, "切回旧语言同样重建单例（不复用已关闭的旧对象）")

    def test_language_normalization(self) -> None:
        engine = self._get_ocr(0.5, 4, "  ")
        self.assertEqual(engine.windows_lang, "auto")
        tagged = self._get_ocr(0.5, 4, " ja-JP ")
        self.assertEqual(tagged.windows_lang, "ja-JP")
        self.assertIs(self._get_ocr(0.5, 4, "JA-jp"), tagged)

    def test_shutdown_clears_ocr_and_language(self) -> None:
        self._get_ocr(0.5, 4, "off")
        model_cache.shutdown()
        self.assertIsNone(model_cache._ocr)
        self.assertEqual(model_cache._ocr_lang, "auto")
        fresh = self._get_ocr(0.5, 4, "off")
        self.assertEqual(fresh.windows_lang, "off")


if __name__ == "__main__":
    unittest.main(verbosity=2)
