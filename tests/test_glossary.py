"""术语表模块自测：文件解析、单次替换、语言过滤、全局快照与 HybridTranslator 接入。

全部为纯 Python / 本地替身，不加载真实模型、不访问网络。
用法（项目根目录）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_glossary -v
"""
from __future__ import annotations

import codecs
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine import glossary  # noqa: E402
from app.engine.glossary import (  # noqa: E402
    Glossary,
    apply_glossary,
    configure,
    get_glossary,
    load_glossary,
    reset_glossary,
    set_glossary,
)
from app.engine.mt_hybrid import HybridTranslator  # noqa: E402


class TempDirCase(unittest.TestCase):
    """每个用例独立临时目录，并在前后清空全局术语表（避免污染其它测试模块）。"""

    def setUp(self) -> None:
        reset_glossary()
        self.addCleanup(reset_glossary)
        self._tmp = tempfile.TemporaryDirectory(prefix="simul-glossary-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def write(self, name: str, content: str | bytes, encoding: str = "utf-8") -> Path:
        path = self.tmp / name
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            with open(path, "w", encoding=encoding, newline="") as handle:
                handle.write(content)
        return path


# =========================================================================== 文件解析
class LoadGlossaryTest(TempDirCase):
    def test_tsv_comments_blank_and_trim(self) -> None:
        path = self.write(
            "terms.tsv",
            "# 开头是注释\n"
            "\n"
            "AI\t人工智能\n"
            "  GPU \t 显卡 \n"
            "CPU\t处理器\tzh\n"
            "   # 缩进的注释也忽略\n",
        )
        entries = load_glossary(path)
        self.assertEqual(entries[:2], [("AI", "人工智能"), ("GPU", "显卡")])
        self.assertEqual(entries[2], ("CPU", "处理器", "zh"))
        self.assertEqual(len(entries), 3)

    def test_utf8_bom_is_accepted(self) -> None:
        path = self.write("bom.tsv", codecs.BOM_UTF8 + "AI\t人工智能\n".encode("utf-8"))
        self.assertEqual(load_glossary(path), [("AI", "人工智能")])

    def test_csv_quoted_fields(self) -> None:
        path = self.write(
            "terms.csv",
            '"Hello, world","你好，世界"\n'
            "AI,人工智能\n"
            '"他说""你好""",台词\n'
            "GPU,显卡,zh,\n",
        )
        self.assertEqual(
            load_glossary(path),
            [
                ("Hello, world", "你好，世界"),
                ("AI", "人工智能"),
                ('他说"你好"', "台词"),
                ("GPU", "显卡", "zh"),
            ],
        )

    def test_empty_source_is_skipped(self) -> None:
        path = self.write("skip.csv", " ,人工智能\nAI,人工智能\n\t显卡\n")
        self.assertEqual(load_glossary(path), [("AI", "人工智能")])

    def test_tab_line_with_extra_columns_and_language_filter(self) -> None:
        path = self.write("extra.tsv", "GPU\t显卡\ten\t备注\t更多\nCPU\t处理器\t\t\n")
        self.assertEqual(
            load_glossary(path),
            [("GPU", "显卡", "en"), ("CPU", "处理器")],
        )

    def test_bad_text_line_has_line_number(self) -> None:
        path = self.write("bad.tsv", "AI\t人工智能\n没有分隔符的一行\n")
        with self.assertRaises(ValueError) as ctx:
            load_glossary(path)
        self.assertIn("第 2 行", str(ctx.exception))

    def test_empty_file_and_comment_only_file(self) -> None:
        self.assertEqual(load_glossary(self.write("empty.tsv", "")), [])
        self.assertEqual(load_glossary(self.write("comments.tsv", "# 只有注释\n\n")), [])

    def test_missing_file_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_glossary(self.tmp / "missing.tsv")

    def test_json_list_of_pairs(self) -> None:
        path = self.write(
            "pairs.json",
            json.dumps([["AI", "人工智能"], ["CPU", "处理器", "en,zh"]], ensure_ascii=False),
        )
        self.assertEqual(
            load_glossary(path),
            [("AI", "人工智能"), ("CPU", "处理器", "en,zh")],
        )

    def test_json_list_of_objects(self) -> None:
        path = self.write(
            "objects.json",
            json.dumps(
                [
                    {"src": "AI", "tgt": "人工智能"},
                    {"src": "GPU", "tgt": "显卡", "lang": "en, zh"},
                    {"src": "  ", "tgt": "被跳过"},
                ],
                ensure_ascii=False,
            ),
        )
        self.assertEqual(
            load_glossary(path),
            [("AI", "人工智能"), ("GPU", "显卡", "en,zh")],
        )

    def test_json_mapping_and_bom(self) -> None:
        body = json.dumps({" AI ": " 人工智能 ", "CPU": "处理器"}, ensure_ascii=False)
        path = self.write("map.json", codecs.BOM_UTF8 + body.encode("utf-8"))
        self.assertEqual(load_glossary(path), [("AI", "人工智能"), ("CPU", "处理器")])

    def test_json_without_suffix_is_sniffed(self) -> None:
        path = self.write("terms.dat", '{"AI": "人工智能"}')
        self.assertEqual(load_glossary(path), [("AI", "人工智能")])

    def test_bracket_text_that_is_not_json_falls_back_to_text(self) -> None:
        path = self.write("bracket.tsv", "[AI]\t人工智能\n")
        self.assertEqual(load_glossary(path), [("[AI]", "人工智能")])

    def test_invalid_json_raises_value_error(self) -> None:
        path = self.write("bad.json", '{"AI": "人工智能",')
        with self.assertRaises(ValueError) as ctx:
            load_glossary(path)
        self.assertIn("JSON", str(ctx.exception))

    def test_invalid_json_shapes_raise(self) -> None:
        with self.assertRaises(ValueError):
            load_glossary(self.write("shape1.json", '"just a string"'))
        with self.assertRaises(ValueError) as ctx:
            load_glossary(self.write("shape2.json", '[["AI"]]'))
        self.assertIn("第 1 项", str(ctx.exception))
        with self.assertRaises(ValueError):
            load_glossary(self.write("shape3.json", '[{"src": "AI"}]'))

    def test_load_accepts_str_path(self) -> None:
        path = self.write("str.tsv", "AI\t人工智能\n")
        self.assertEqual(load_glossary(str(path)), [("AI", "人工智能")])


# =========================================================================== 替换语义
class GlossaryApplyTest(unittest.TestCase):
    def test_basic_and_longest_first(self) -> None:
        g = Glossary([("AI", "人工智能"), ("AIGC", "生成式人工智能"), ("GPU", "显卡")])
        self.assertEqual(
            g.apply("AIGC 与 AI，还有 GPU 和 AI"),
            "生成式人工智能 与 人工智能，还有 显卡 和 人工智能",
        )
        self.assertEqual(len(g), 3)
        self.assertEqual(
            g.entries,
            (("AI", "人工智能"), ("AIGC", "生成式人工智能"), ("GPU", "显卡")),
        )
        self.assertTrue(isinstance(g.entries, tuple))

    def test_longest_first_across_overlapping_sources(self) -> None:
        g = Glossary([("人工", "人类"), ("人工智能", "AI")])
        self.assertEqual(g.apply("人工智能和人工"), "AI和人类")

    def test_single_pass_does_not_chain(self) -> None:
        g = Glossary([("AI", "人工智能"), ("人工智能", "AGI")])
        self.assertEqual(g.apply("AI"), "人工智能")  # 不会继续变成 AGI
        self.assertEqual(g.apply("人工智能"), "AGI")
        self.assertEqual(g.apply("AI 和 人工智能"), "人工智能 和 AGI")

    def test_case_sensitive_by_default(self) -> None:
        g = Glossary([("ai", "人工智能")])
        self.assertEqual(g.apply("ai AI Ai"), "人工智能 AI Ai")

    def test_case_insensitive(self) -> None:
        g = Glossary([("api", "API")], case_sensitive=False)
        self.assertEqual(g.apply("Api api API"), "API API API")
        self.assertEqual(g.apply("API 与 Api"), "API 与 API")

    def test_case_insensitive_longest_first(self) -> None:
        g = Glossary([("ai", "人工智能"), ("AIGC", "生成式人工智能")], case_sensitive=False)
        self.assertEqual(g.apply("aigc 和 Ai"), "生成式人工智能 和 人工智能")

    def test_regex_metacharacters_are_literal(self) -> None:
        g = Glossary(
            [
                ("C++", "C加加"),
                ("a.b", "甲"),
                ("x(y)", "乙"),
                ("[ok]", "丙"),
                ("a|b", "丁"),
            ]
        )
        self.assertEqual(
            g.apply("C++ a.b aXb x(y) [ok] a|b"),
            "C加加 甲 aXb 乙 丙 丁",
        )

    def test_replacement_target_is_literal(self) -> None:
        g = Glossary([("A", r"\1 \g<0>")])
        self.assertEqual(g.apply("A"), r"\1 \g<0>")

    def test_trim_and_skip_empty_source(self) -> None:
        g = Glossary([("", "x"), ("   ", "y"), (" AI ", " 人工智能 ")])
        self.assertEqual(g.entries, (("AI", "人工智能"),))
        self.assertEqual(len(g), 1)
        self.assertEqual(g.apply("AI"), "人工智能")

    def test_duplicate_source_last_wins(self) -> None:
        g = Glossary([("AI", "甲"), ("AI", "乙"), ("GPU", "显卡")])
        self.assertEqual(len(g), 2)
        self.assertEqual(g.apply("AI GPU"), "乙 显卡")

    def test_empty_target_removes_term(self) -> None:
        g = Glossary([("嗯", "")])
        self.assertEqual(g.apply("嗯好的"), "好的")

    def test_empty_glossary_and_empty_text(self) -> None:
        g = Glossary()
        self.assertEqual(len(g), 0)
        self.assertFalse(g)
        self.assertEqual(g.apply("原样返回"), "原样返回")
        self.assertEqual(Glossary([("a", "b")]).apply(""), "")
        self.assertEqual(Glossary([("a", "b")]).apply("a"), "b")

    def test_repr_does_not_leak_content(self) -> None:
        g = Glossary([("AI", "人工智能")])
        self.assertIn("1", repr(g))
        self.assertNotIn("人工智能", repr(g))

    def test_language_filter(self) -> None:
        g = Glossary(
            [
                ("AI", "人工智能"),
                ("AI", "AI技术", "zh"),
                ("CPU", "处理器", "en,zh"),
                ("GPU", "显卡", "fr"),
            ]
        )
        self.assertEqual(len(g), 4)
        self.assertEqual(g.apply("AI CPU GPU", "zh"), "AI技术 处理器 GPU")
        self.assertEqual(g.apply("AI CPU GPU", "en"), "人工智能 处理器 GPU")
        self.assertEqual(g.apply("AI CPU GPU", "zh-CN"), "AI技术 处理器 GPU")
        self.assertEqual(g.apply("AI CPU GPU", "zh_Hans"), "AI技术 处理器 GPU")
        self.assertEqual(g.apply("AI CPU GPU", "fr"), "人工智能 CPU 显卡")
        self.assertEqual(g.apply("AI CPU GPU", "de"), "人工智能 CPU GPU")
        self.assertEqual(g.apply("AI CPU GPU"), "人工智能 CPU GPU")
        self.assertEqual(g.apply("AI CPU GPU", "auto"), "人工智能 CPU GPU")

    def test_language_filter_roundtrip_through_entries(self) -> None:
        g = Glossary([("AI", "人工智能"), ("AI", "AI技术", "zh")])
        again = Glossary(g.entries)
        self.assertEqual(again.apply("AI", "zh"), "AI技术")
        self.assertEqual(again.apply("AI", "en"), "人工智能")

    def test_language_filter_is_case_insensitive(self) -> None:
        g = Glossary([("api", "接口", "ZH")], case_sensitive=False)
        self.assertEqual(g.apply("API", "zh-cn"), "接口")
        self.assertEqual(g.apply("API", "en"), "API")

    def test_wildcard_language_filter_means_all(self) -> None:
        g = Glossary([("AI", "人工智能", "*")])
        self.assertEqual(g.entries, (("AI", "人工智能"),))
        self.assertEqual(g.apply("AI", "en"), "人工智能")

    def test_mapping_entries_supported(self) -> None:
        g = Glossary({"AI": "人工智能", "GPU": "显卡"})
        self.assertEqual(g.apply("AI GPU"), "人工智能 显卡")


# =========================================================================== 全局快照
class GlobalGlossaryTest(unittest.TestCase):
    def setUp(self) -> None:
        reset_glossary()
        self.addCleanup(reset_glossary)

    def test_default_is_empty(self) -> None:
        self.assertEqual(len(get_glossary()), 0)
        self.assertEqual(apply_glossary("AI"), "AI")

    def test_set_get_reset(self) -> None:
        set_glossary([("AI", "人工智能")])
        self.assertEqual(get_glossary().apply("AI"), "人工智能")
        self.assertEqual(apply_glossary("AI"), "人工智能")
        set_glossary(None)
        self.assertEqual(apply_glossary("AI"), "AI")
        set_glossary((("GPU", "显卡"),))
        self.assertEqual(apply_glossary("GPU"), "显卡")
        reset_glossary()
        self.assertEqual(apply_glossary("GPU"), "GPU")

    def test_set_glossary_accepts_generator(self) -> None:
        set_glossary((src, tgt) for src, tgt in [("AI", "人工智能")])
        self.assertEqual(apply_glossary("AI"), "人工智能")

    def test_apply_glossary_passes_lang(self) -> None:
        set_glossary([("AI", "人工智能", "zh"), ("AI", "AI technology", "en")])
        self.assertEqual(apply_glossary("AI", "zh"), "人工智能")
        self.assertEqual(apply_glossary("AI", "en"), "AI technology")
        self.assertEqual(apply_glossary("AI"), "AI")

    def test_apply_glossary_never_raises(self) -> None:
        set_glossary([("AI", "人工智能")])
        self.assertEqual(apply_glossary(""), "")
        self.assertEqual(apply_glossary("   "), "   ")
        self.assertIsNone(apply_glossary(None))  # type: ignore[arg-type]
        self.assertEqual(apply_glossary(123), 123)  # type: ignore[arg-type]
        with mock.patch.object(glossary, "get_glossary", side_effect=RuntimeError("boom")):
            self.assertEqual(apply_glossary("AI"), "AI")
        with mock.patch.object(glossary, "get_glossary", return_value=None):
            self.assertEqual(apply_glossary("AI"), "AI")

    def test_old_snapshot_is_stable_after_swap(self) -> None:
        set_glossary([("AI", "人工智能")])
        first = get_glossary()
        set_glossary([("AI", "AGI")])
        self.assertEqual(first.apply("AI"), "人工智能")
        self.assertEqual(get_glossary().apply("AI"), "AGI")
        self.assertEqual(apply_glossary("AI"), "AGI")

    def test_concurrent_apply_and_replace_is_consistent(self) -> None:
        options = {
            "人工智能 和 人工智能",
            "AI技术 和 AI技术",
        }
        stop = threading.Event()
        errors: list[BaseException] = []

        def writer() -> None:
            try:
                for i in range(400):
                    if i % 2:
                        set_glossary([("AI", "人工智能")])
                    else:
                        set_glossary([("AI", "AI技术")])
            except BaseException as exc:  # noqa: BLE001 - 线程里收集后主线程断言
                errors.append(exc)
            finally:
                stop.set()

        def reader() -> None:
            try:
                while not stop.is_set():
                    out = apply_glossary("AI 和 AI")
                    if out not in options:
                        errors.append(AssertionError(f"混入了半新半旧的快照: {out!r}"))
                        return
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=writer, daemon=True)]
        threads += [threading.Thread(target=reader, daemon=True) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertFalse(any(t.is_alive() for t in threads), "线程未在 10s 内结束")
        self.assertEqual(errors, [])


# =========================================================================== configure
class ConfigureTest(TempDirCase):
    def test_disabled_clears_and_reports(self) -> None:
        valid = self.write("terms.tsv", "AI\t人工智能\n")
        set_glossary([("AI", "人工智能")])
        self.assertEqual(configure(False, valid), (True, "术语表已停用"))
        self.assertEqual(apply_glossary("AI"), "AI")
        # 即使路径不存在，停用也直接成功（不会去读文件）
        set_glossary([("AI", "人工智能")])
        self.assertEqual(configure(False, self.tmp / "nope.tsv"), (True, "术语表已停用"))
        self.assertEqual(len(get_glossary()), 0)

    def test_empty_path_reports_not_configured(self) -> None:
        for empty in (None, "", "   "):
            set_glossary([("AI", "人工智能")])
            self.assertEqual(configure(True, empty), (True, "未配置术语表"))
            self.assertEqual(apply_glossary("AI"), "AI")

    def test_success_loads_and_reports_count(self) -> None:
        path = self.write("terms.tsv", "AI\t人工智能\nCPU\t处理器\n")
        self.assertEqual(configure(True, path), (True, "已加载术语表 2 条"))
        self.assertEqual(len(get_glossary()), 2)
        self.assertEqual(apply_glossary("AI 和 CPU"), "人工智能 和 处理器")

    def test_success_with_bom_and_str_path(self) -> None:
        path = self.write("bom.csv", codecs.BOM_UTF8 + "AI,人工智能\n".encode("utf-8"))
        self.assertEqual(configure(True, str(path)), (True, "已加载术语表 1 条"))
        self.assertEqual(apply_glossary("AI"), "人工智能")

    def test_duplicate_entries_count_once_and_last_wins(self) -> None:
        path = self.write("dup.tsv", "AI\t甲\nAI\t乙\nGPU\t显卡\n")
        self.assertEqual(configure(True, path), (True, "已加载术语表 2 条"))
        self.assertEqual(apply_glossary("AI"), "乙")

    def test_three_column_language_filter_via_configure(self) -> None:
        path = self.write(
            "lang.tsv",
            "AI\t人工智能\tzh\nAI\tAI技术\ten\nCPU\t处理器\tzh,en\n",
        )
        self.assertEqual(configure(True, path), (True, "已加载术语表 3 条"))
        self.assertEqual(apply_glossary("AI", "zh"), "人工智能")
        self.assertEqual(apply_glossary("AI", "en"), "AI技术")
        self.assertEqual(apply_glossary("AI"), "AI")
        self.assertEqual(apply_glossary("CPU", "zh"), "处理器")
        self.assertEqual(apply_glossary("CPU", "fr"), "CPU")

    def test_missing_file_resets_previous_glossary(self) -> None:
        set_glossary([("AI", "人工智能")])
        ok, message = configure(True, self.tmp / "nope.tsv")
        self.assertFalse(ok)
        self.assertIn("不存在", message)
        self.assertIn("术语表", message)
        self.assertEqual(apply_glossary("AI"), "AI")
        self.assertEqual(len(get_glossary()), 0)

    def test_invalid_utf8_reports_encoding(self) -> None:
        path = self.write("gbk.tsv", b"AI\t\xff\xfe\n")
        set_glossary([("AI", "人工智能")])
        ok, message = configure(True, path)
        self.assertFalse(ok)
        self.assertIn("UTF-8", message)
        self.assertEqual(apply_glossary("AI"), "AI")

    def test_invalid_json_reports_format(self) -> None:
        path = self.write("bad.json", '{"AI": "人工智能",')
        ok, message = configure(True, path)
        self.assertFalse(ok)
        self.assertIn("术语表格式无效", message)
        self.assertIn("JSON", message)

    def test_invalid_line_reports_line_number(self) -> None:
        path = self.write("bad.tsv", "AI\t人工智能\n没有分隔符\n")
        ok, message = configure(True, path)
        self.assertFalse(ok)
        self.assertIn("第 2 行", message)
        self.assertEqual(len(get_glossary()), 0)

    def test_directory_path_is_rejected(self) -> None:
        ok, message = configure(True, self.tmp)
        self.assertFalse(ok)
        self.assertIn("不是文件", message)

    def test_configure_never_raises_on_weird_path(self) -> None:
        ok, message = configure(True, object())  # type: ignore[arg-type]
        self.assertFalse(ok)
        self.assertIsInstance(message, str)
        self.assertEqual(len(get_glossary()), 0)

    def test_failed_reload_clears_old_glossary_then_valid_reload_works(self) -> None:
        set_glossary([("旧词", "旧译")])
        ok, _ = configure(True, self.write("bad.tsv", "只有一列\n"))
        self.assertFalse(ok)
        self.assertEqual(apply_glossary("旧词"), "旧词")
        good = self.write("good.tsv", "新词\t新译\n")
        self.assertEqual(configure(True, good), (True, "已加载术语表 1 条"))
        self.assertEqual(apply_glossary("新词"), "新译")


# =========================================================================== HybridTranslator 接入
class _StubNllb:
    """最小 NLLB 替身：记录调用并返回固定译文。"""

    def __init__(self, output: str = "NLLB:AI", models_present: bool = True) -> None:
        self.output = output
        self.models_present = models_present
        self.calls: list[tuple[str, str, str]] = []

    def load(self) -> None:
        pass

    def translate(self, text: str, src: str, tgt: str) -> str:
        self.calls.append((text, src, tgt))
        return self.output


class _StubFast:
    """最小 Opus-MT 替身：可指定单条/批量输出，或模拟失败。"""

    def __init__(
        self,
        *,
        single: str = "FAST:AI",
        batch: str | None = None,
        fail: bool = False,
    ) -> None:
        self.single = single
        self.batch = batch
        self.fail = fail
        self.calls = 0

    def supports(self, src: str, tgt: str) -> bool:
        return True

    def translate(self, text: str, src: str, tgt: str) -> str:
        self.calls += 1
        if self.fail:
            raise RuntimeError("fast boom")
        return self.single

    def translate_many(self, texts: list[str], src: str, tgt: str) -> list[str]:
        self.calls += 1
        if self.fail:
            raise RuntimeError("fast boom")
        return [self.batch if self.batch is not None else self.single for _ in texts]


class HybridGlossaryTest(TempDirCase):
    @staticmethod
    def _hybrid() -> HybridTranslator:
        # 只构造对象、不 load；下面用替身替换引擎，不碰真实模型。
        return HybridTranslator(mode="bili")

    def _bili(self, translate=None, translate_many=None) -> HybridTranslator:
        h = self._hybrid()
        h._bili_loaded = True
        single = translate or (lambda text, src, tgt: f"译[{text}]")
        h.bili.translate = single
        if translate_many is None:
            # 与真实 BiliTranslator 一致：空/纯空白条目不请求，直接返回空串。
            def translate_many(texts, src, tgt):
                return ["" if not (t or "").strip() else single(t, src, tgt) for t in texts]

        h.bili.translate_many = translate_many
        return h

    def test_empty_glossary_does_not_touch_engine_output(self) -> None:
        raw = "  raw lower-case engine output, no mark  "
        h = self._bili(translate=lambda text, src, tgt: raw)
        self.assertEqual(h.translate("hello", "en", "zh"), raw)
        self.assertEqual(h.translate_many(["hello", "again"], "en", "zh"), [raw, raw])

    def test_empty_glossary_same_language_passthrough(self) -> None:
        h = self._hybrid()
        self.assertEqual(h.translate("  你好  ", "zh", "zh"), "你好")

    def test_bili_translate_and_many_apply_glossary(self) -> None:
        h = self._bili()
        set_glossary([("AI", "人工智能"), ("GPU", "显卡")])
        self.assertEqual(h.translate("AI and GPU", "en", "zh"), "译[人工智能 and 显卡]")
        self.assertEqual(
            h.translate_many(["AI", "GPU", "CPU"], "en", "zh"),
            ["译[人工智能]", "译[显卡]", "译[CPU]"],
        )

    def test_bili_results_are_replaced_in_single_pass(self) -> None:
        h = self._bili()
        set_glossary([("AI", "人工智能"), ("人工智能", "AGI")])
        self.assertEqual(h.translate("AI", "en", "zh"), "译[人工智能]")
        self.assertEqual(h.translate_many(["AI"], "en", "zh"), ["译[人工智能]"])

    def test_target_language_is_passed_to_glossary(self) -> None:
        set_glossary([("AI", "人工智能", "zh"), ("AI", "AI technology", "en")])
        h = self._bili()
        self.assertEqual(h.translate("AI", "en", "zh"), "译[人工智能]")
        self.assertEqual(h.translate_many(["AI"], "en", "zh"), ["译[人工智能]"])
        self.assertEqual(h.translate("AI", "zh", "en"), "译[AI technology]")

    def test_fast_engine_output_gets_glossary(self) -> None:
        h = self._hybrid()
        h.fast = _StubFast(single="FAST:AI")
        h._fast_loaded = True
        h.nllb = _StubNllb("NLLB:AI")
        h._nllb_loaded = True
        set_glossary([("AI", "人工智能")])
        self.assertEqual(h.translate("AI", "en", "zh"), "FAST:人工智能")

    def test_fast_failure_fallback_gets_glossary_once(self) -> None:
        h = self._hybrid()
        h.fast = _StubFast(fail=True)
        h._fast_loaded = True
        h.nllb = _StubNllb("NLLB:AI")
        h._nllb_loaded = True
        set_glossary([("AI", "人工智能"), ("人工智能", "AGI")])
        self.assertEqual(h.translate("AI", "en", "zh"), "NLLB:人工智能")
        self.assertIn("Opus-MT 翻译失败", h.fallback_reason)
        self.assertEqual(len(h.nllb.calls), 1)

    def test_fast_batch_and_degenerate_retranslate_apply_glossary_once(self) -> None:
        h = self._hybrid()
        stub = _StubFast(single="重译:AI", batch="常设常设常设AI")
        h.fast = stub
        h._fast_loaded = True
        h.nllb = _StubNllb("NLLB:AI")
        h._nllb_loaded = True
        set_glossary([("AI", "人工智能"), ("人工智能", "AGI")])
        self.assertEqual(h.translate_many(["AI"], "en", "zh"), ["重译:人工智能"])
        self.assertEqual(stub.calls, 2)  # 批量一次 + 退化条目单独重译一次

    def test_fast_batch_normal_applies_glossary(self) -> None:
        h = self._hybrid()
        h.fast = _StubFast(single="FAST:AI", batch="FAST:AI")
        h._fast_loaded = True
        h.nllb = _StubNllb("NLLB:AI")
        h._nllb_loaded = True
        set_glossary([("AI", "人工智能"), ("人工智能", "AGI")])
        self.assertEqual(h.translate_many(["AI", "AI"], "en", "zh"), ["FAST:人工智能"] * 2)

    def test_quality_path_translate_and_many_apply_glossary_once(self) -> None:
        h = self._hybrid()
        h.nllb = _StubNllb("Q:AI")
        h._nllb_loaded = True
        set_glossary([("AI", "人工智能"), ("人工智能", "AGI")])
        self.assertEqual(h.translate("AI", "en", "zh"), "Q:人工智能")
        self.assertEqual(h.translate_many(["AI"], "en", "zh"), ["Q:人工智能"])

    def test_bili_partial_failure_nllb_fill_gets_glossary(self) -> None:
        def batch(texts, src, tgt):
            return ["译[AI]" if t == "AI" else "" for t in texts]

        h = self._bili(translate_many=batch)
        h.nllb = _StubNllb("NLLB:GPU")
        h._nllb_loaded = True
        set_glossary([("AI", "人工智能"), ("GPU", "显卡")])
        self.assertEqual(
            h.translate_many(["AI", "GPU"], "en", "zh"),
            ["译[人工智能]", "NLLB:显卡"],
        )
        self.assertIn("已回退 NLLB", h.fallback_reason)

    def test_bili_total_failure_falls_back_to_nllb_with_glossary(self) -> None:
        def failing_translate(text, src, tgt):
            raise RuntimeError("online down")

        h = self._bili(translate=failing_translate)
        h.nllb = _StubNllb("NLLB:AI")
        h._nllb_loaded = True
        set_glossary([("AI", "人工智能"), ("人工智能", "AGI")])
        self.assertEqual(h.translate("AI", "en", "zh"), "NLLB:人工智能")
        self.assertIn("在线翻译失败", h.fallback_reason)

    def test_same_language_passthrough_also_applies_glossary(self) -> None:
        h = self._hybrid()
        set_glossary([("AI", "人工智能")])
        self.assertEqual(h.translate("AI", "zh", "zh"), "人工智能")

    def test_empty_text_returns_empty(self) -> None:
        h = self._bili()
        set_glossary([("AI", "人工智能")])
        self.assertEqual(h.translate("   ", "en", "zh"), "")
        self.assertEqual(h.translate_many([], "en", "zh"), [])
        self.assertEqual(h.translate_many(["", "  "], "en", "zh"), ["", ""])


class ImportFallbackTest(TempDirCase):
    def test_glossary_import_error_falls_back_to_identity(self) -> None:
        """glossary 模块缺失时，mt_hybrid 仍可导入且 apply_glossary 退化为恒等。"""
        code = "\n".join(
            [
                "import importlib.abc, sys",
                "class Block(importlib.abc.MetaPathFinder):",
                "    def find_spec(self, fullname, path, target=None):",
                "        if fullname == 'app.engine.glossary':",
                "            raise ImportError('blocked')",
                "sys.meta_path.insert(0, Block())",
                "from app.engine import mt_hybrid",
                "assert 'app.engine.glossary' not in sys.modules",
                "assert mt_hybrid.apply_glossary('AI', 'zh') == 'AI'",
                "print('fallback-ok')",
            ]
        )
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", code],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fallback-ok", result.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
