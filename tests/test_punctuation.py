"""标点恢复模块自测：中文/英文/混合文本、连接词逗号、疑问句、幂等与“不炸”约束。

全部为纯规则用例（不需要模型 / 网络）。
用法（项目根目录）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 -m unittest tests.test_punctuation -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine.punctuation import (  # noqa: E402
    EN_QUESTION_WORDS,
    ZH_CONNECTIVES,
    ZH_QUESTION_PARTICLES,
    ZH_QUESTION_WORDS,
    restore_punctuation,
)

#: 所有会再次喂给函数做幂等检查的样本： (原文, lang)。
SAMPLES: list[tuple[str, str]] = [
    ("今天天气很好", "zh"),
    ("今天天气很好", "auto"),
    ("今天天气很好。", "zh"),
    ("今天天气很好！", "zh"),
    ("今天天气很好？", "zh"),
    ("今天天气很好.", "zh"),
    ("今天天气很好……", "zh"),
    ('他说：“今天天气很好”', "zh"),
    ('他说：“今天天气很好。”', "zh"),
    ('他说：“你吃饭了吗”', "zh"),
    ("（今天下雨）", "zh"),
    ("我觉得这个方案不错但是成本太高", "zh"),
    ("因为下雨所以我们取消了会议", "zh"),
    ("我不想去因为天气不好", "zh"),
    ("因为天气不好我们取消了会议", "zh"),
    ("但是我还是想去", "zh"),
    ("他不但聪明而且很努力", "zh"),
    ("但愿明天是个好天气", "zh"),
    ("我但愿如此", "zh"),
    ("这就是我之所以来的原因", "zh"),
    ("这不过是个开始", "zh"),
    ("与此同时我们还要关注成本", "zh"),
    ("这里还有另外一个人", "zh"),
    ("我想去但是他不去", "zh"),
    ("他去但是我不去", "zh"),
    ("你吃饭了吗", "zh"),
    ("你在做什么呢", "zh"),
    ("没什么", "zh"),
    ("你还好么", "zh"),
    ("这样可以嘛", "zh"),
    ("你为什么不去", "zh"),
    ("无论如何我们都要完成", "zh"),
    ("无论多少人都要来", "zh"),
    ("我们明天如果下雨就不去了", "zh"),
    ("虽然很累但是很开心", "zh"),
    ("这个方案不错尽管成本比较高", "zh"),
    ("因为下雨所以我们还去吗", "zh"),
    ("今天天气不错但是如果下雨我们就取消", "zh"),
    ("我觉得这个方案不错，但是成本太高", "zh"),
    ("虽然很累但是很开心。", "zh"),
    ("我想去但是他不去。", "zh"),
    ("你好，", "zh"),
    ("你好。", "zh"),
    ("你好。", "auto"),
    ("我们使用Python做实时翻译", "auto"),
    ("你知道怎么用Python吗", "zh"),
    ("OK我们开始吧", "auto"),
    ("hello你好", "auto"),
    ("我们用了Python但是速度很慢", "zh"),
    ("hello world", "auto"),
    ("hello world", "en"),
    ("how are you", "en"),
    ("what is this", "en"),
    ("What a nice day", "en"),
    ("Hello, world!", "en"),
    ("hello,", "en"),
    ("hello.", "en"),
    ("i am fine", "en"),
    ("hello world.", "en"),
    ("is this ok", "en"),
    ("please help me", "en"),
    ("hello WORLD from iPhone", "en"),
    ('"hello there"', "en"),
    ("“hello world”", "en"),
    ("3 ways to do it", "en"),
    ("whatever happens", "en"),
    ("WHAT IS THIS", "en"),
    ("Why", "en"),
    ("what an amazing view", "en"),
    ("hello.,", "en"),
    ("hello ...", "en"),
    ("  今天天气很好  ", "zh"),
    ("  你好。 ,", "zh"),
    ("hello;", "en"),
    ("hello:", "en"),
    ("这是真的吗？", "zh"),
    ("太好了！", "zh"),
    ("これはテストです", "ja"),
    ("これはテストです", "auto"),
    ("안녕하세요", "auto"),
    ("hello world", "ja"),
    ("hello world", "fr"),
    ("12345", "auto"),
    ("...", "auto"),
    ("", "auto"),
    ("   ", "en"),
]


class ChineseTerminalTest(unittest.TestCase):
    def test_01_plain_sentence_gets_period(self) -> None:
        self.assertEqual(restore_punctuation("今天天气很好", "zh"), "今天天气很好。")

    def test_02_auto_detects_chinese(self) -> None:
        self.assertEqual(restore_punctuation("今天天气很好"), "今天天气很好。")

    def test_03_language_tag_variants(self) -> None:
        for lang in ("zh", "zh-CN", "zh_Hans", "ZH", "zh-Hant-TW"):
            with self.subTest(lang=lang):
                self.assertEqual(restore_punctuation("今天天气很好", lang), "今天天气很好。")
        self.assertEqual(restore_punctuation("今天天气很好", None), "今天天气很好。")  # type: ignore[arg-type]

    def test_04_existing_terminal_marks_are_kept(self) -> None:
        for text in (
            "今天天气很好。",
            "今天天气很好！",
            "今天天气很好？",
            "今天天气很好!",
            "今天天气很好?",
            "今天天气很好.",
            "今天天气很好．",
            "今天天气很好……",
            "今天天气很好...",
        ):
            with self.subTest(text=text):
                self.assertEqual(restore_punctuation(text, "zh"), text)

    def test_05_closing_quote_with_and_without_terminal(self) -> None:
        self.assertEqual(
            restore_punctuation("他说：“今天天气很好”", "zh"),
            "他说：“今天天气很好。”",
        )
        self.assertEqual(
            restore_punctuation("他说：“今天天气很好。”", "zh"),
            "他说：“今天天气很好。”",
        )
        self.assertEqual(
            restore_punctuation("他说：“你吃饭了吗”", "zh"),
            "他说：“你吃饭了吗？”",
        )
        self.assertEqual(
            restore_punctuation('He said "hello"', "en"),
            'He said "hello."',
        )
        self.assertEqual(
            restore_punctuation('He said "hello."', "en"),
            'He said "hello."',
        )

    def test_06_parenthesized_sentence(self) -> None:
        self.assertEqual(restore_punctuation("（今天下雨）", "zh"), "（今天下雨。）")
        self.assertEqual(restore_punctuation("（今天下雨。）", "zh"), "（今天下雨。）")

    def test_07_question_particles(self) -> None:
        self.assertEqual(restore_punctuation("你吃饭了吗", "zh"), "你吃饭了吗？")
        self.assertEqual(restore_punctuation("你在做什么呢", "zh"), "你在做什么呢？")
        self.assertEqual(restore_punctuation("你还好么", "zh"), "你还好么？")
        self.assertEqual(restore_punctuation("这样可以嘛", "zh"), "这样可以嘛？")

    def test_08_question_words(self) -> None:
        samples = {
            "为什么": "你为什么不去",
            "怎么": "这是怎么回事",
            "怎样": "我们应该怎样做",
            "如何": "我们应该如何选择",
            "哪里": "洗手间在哪里",
            "哪儿": "你在哪儿",
            "哪个": "你要去哪个地方",
            "哪些": "哪些人参加",
            "谁": "谁来帮我",
            "什么时候": "什么时候出发",
            "几点": "会议几点开始",
            "多久": "还要多久",
            "是否": "这样做是否合适",
            "是不是": "你是不是学生",
            "能不能": "你能不能帮我",
            "可不可以": "可不可以便宜一点",
            "有没有": "有没有人",
            "多少": "这里有多少人",
            "要不要": "你要不要一起",
            "会不会": "明天会不会下雨",
            "对不对": "这样说对不对",
        }
        for word in ZH_QUESTION_WORDS:
            with self.subTest(word=word):
                self.assertIn(word, samples)
                out = restore_punctuation(samples[word], "zh")
                self.assertEqual(out, samples[word] + "？")

    def test_09_guarded_words_are_not_questions(self) -> None:
        self.assertEqual(restore_punctuation("无论如何我们都要完成", "zh"), "无论如何我们都要完成。")
        self.assertEqual(restore_punctuation("无论多少人都要来", "zh"), "无论多少人都要来。")
        self.assertEqual(restore_punctuation("没什么", "zh"), "没什么。")
        self.assertEqual(restore_punctuation("这么晚了他还没回来", "zh"), "这么晚了他还没回来。")
        self.assertEqual(
            restore_punctuation("这就是我之所以来的原因", "zh"),
            "这就是我之所以来的原因。",
        )

    def test_10_existing_terminal_is_not_converted(self) -> None:
        # 已有句末标点就保持原样，即使句中有疑问词也不改成问号。
        self.assertEqual(restore_punctuation("你为什么不去。", "zh"), "你为什么不去。")
        self.assertEqual(restore_punctuation("这是真的吗！", "zh"), "这是真的吗！")

    def test_11_statement_stays_period(self) -> None:
        for text in ("我已经知道了", "今天天气很好", "我明天去公司", "谢谢你的帮助"):
            with self.subTest(text=text):
                self.assertEqual(restore_punctuation(text, "zh"), text + "。")


class ChineseCommaTest(unittest.TestCase):
    def test_12_comma_before_but(self) -> None:
        self.assertEqual(
            restore_punctuation("我觉得这个方案不错但是成本太高", "zh"),
            "我觉得这个方案不错，但是成本太高。",
        )

    def test_13_comma_before_so_and_leading_because(self) -> None:
        self.assertEqual(
            restore_punctuation("因为下雨所以我们取消了会议", "zh"),
            "因为下雨，所以我们取消了会议。",
        )

    def test_14_comma_before_because_in_the_middle(self) -> None:
        self.assertEqual(
            restore_punctuation("我不想去因为天气不好", "zh"),
            "我不想去，因为天气不好。",
        )

    def test_15_leading_connectives_never_get_a_leading_comma(self) -> None:
        for text in (
            "因为天气不好我们取消了会议",
            "但是我还是想去",
            "所以我们现在开始",
            "然后我们去吃饭",
            "另外还有两个问题",
            "此外我们还要注意成本",
            "如果明天下雨我们就不去了",
            "虽然很累我们还是坚持",
        ):
            with self.subTest(text=text):
                out = restore_punctuation(text, "zh")
                self.assertFalse(out.startswith("，"))
                self.assertEqual(out, text + "。")

    def test_16_short_left_clause_is_not_separated(self) -> None:
        self.assertEqual(restore_punctuation("他去但是我不去", "zh"), "他去但是我不去。")
        self.assertEqual(restore_punctuation("好但是不行", "zh"), "好但是不行。")
        self.assertEqual(restore_punctuation("我想去但是他不去", "zh"), "我想去，但是他不去。")

    def test_17_compound_words_are_not_split(self) -> None:
        self.assertEqual(
            restore_punctuation("他不但聪明而且很努力", "zh"),
            "他不但聪明，而且很努力。",
        )
        self.assertEqual(restore_punctuation("但愿明天是个好天气", "zh"), "但愿明天是个好天气。")
        self.assertEqual(restore_punctuation("我但愿如此", "zh"), "我但愿如此。")
        self.assertEqual(restore_punctuation("这不过是个开始", "zh"), "这不过是个开始。")
        self.assertEqual(
            restore_punctuation("与此同时我们还要关注成本", "zh"),
            "与此同时我们还要关注成本。",
        )
        self.assertEqual(
            restore_punctuation("这里还有另外一个人", "zh"),
            "这里还有另外一个人。",
        )
        self.assertEqual(restore_punctuation("他不因为失败而放弃", "zh"), "他不因为失败而放弃。")
        self.assertEqual(
            restore_punctuation("这就是我之所以来的原因", "zh"),
            "这就是我之所以来的原因。",
        )

    def test_18_adjacent_connectives_only_one_comma(self) -> None:
        out = restore_punctuation("今天天气不错但是如果下雨我们就取消", "zh")
        self.assertEqual(out, "今天天气不错，但是如果下雨我们就取消。")
        self.assertEqual(out.count("，"), 1)

    def test_19_existing_comma_not_duplicated(self) -> None:
        out = restore_punctuation("我觉得这个方案不错，但是成本太高", "zh")
        self.assertEqual(out, "我觉得这个方案不错，但是成本太高。")
        self.assertNotIn("，，", out)

    def test_20_terminal_existing_still_gets_missing_internal_comma(self) -> None:
        out = restore_punctuation("虽然很累但是很开心。", "zh")
        self.assertEqual(out, "虽然很累，但是很开心。")
        self.assertEqual(out.count("。"), 1)

    def test_21_if_and_despite(self) -> None:
        self.assertEqual(
            restore_punctuation("我们明天如果下雨就不去了", "zh"),
            "我们明天，如果下雨就不去了。",
        )
        self.assertEqual(
            restore_punctuation("这个方案不错尽管成本比较高", "zh"),
            "这个方案不错，尽管成本比较高。",
        )
        # “尽管”作副词（尽管吃/尽管放心）或左侧太短时不加逗号。
        self.assertEqual(restore_punctuation("他尽管很累还是坚持工作", "zh"), "他尽管很累还是坚持工作。")
        self.assertEqual(restore_punctuation("你们大家尽管吃", "zh"), "你们大家尽管吃。")

    def test_22_connective_at_tail_gets_no_comma(self) -> None:
        self.assertEqual(restore_punctuation("我想去但是", "zh"), "我想去但是。")
        self.assertEqual(restore_punctuation("因为", "zh"), "因为。")
        self.assertEqual(restore_punctuation("但是", "zh"), "但是。")

    def test_23_long_paragraph_stays_readable(self) -> None:
        paragraph = (
            "今天我们开会讨论了很多事情大家提出了很多建议但是需要进一步确认"
            "另外一个人提出了不同的看法这不过是个开始但愿下次能统一意见"
            "与此同时我们还要关注成本问题无论如何都要保证质量"
            "所以请大家继续准备材料"
        )
        out = restore_punctuation(paragraph, "zh")
        self.assertEqual(out.count("，"), 2)
        self.assertLessEqual(out.count("，"), 3)
        self.assertLess(out.count("，"), len(paragraph) // 20)
        self.assertTrue(out.endswith("。"))
        self.assertIn("建议，但是需要进一步确认", out)
        self.assertIn("保证质量，所以请大家继续准备材料", out)
        for guarded in ("，另外一", "，但愿", "，不过", "，与此同时", "？"):
            self.assertNotIn(guarded, out)

    def test_24_pathological_repetition_is_bounded(self) -> None:
        for word in ("但是", "然后", "所以", "因为"):
            with self.subTest(word=word):
                text = word * 40
                out = restore_punctuation(text, "zh")
                self.assertLessEqual(out.count("，"), 6)
                self.assertLess(out.count("，"), len(out) // 10)
                self.assertTrue(out.endswith("。"))
                self.assertFalse(out.startswith("，"))

    def test_25_no_connective_no_comma(self) -> None:
        text = "我们今天开会讨论了很多事情大家提出了很多建议最后决定下周继续讨论"
        out = restore_punctuation(text, "zh")
        self.assertEqual(out, text + "。")
        self.assertEqual(out.count("，"), 0)


class EnglishTest(unittest.TestCase):
    def test_26_capitalize_and_period(self) -> None:
        for lang in ("auto", "en", "en-US", "EN"):
            with self.subTest(lang=lang):
                self.assertEqual(restore_punctuation("hello world", lang), "Hello world.")

    def test_27_existing_terminal_kept(self) -> None:
        for text in (
            "Hello world.",
            "Hello world!",
            "Hello world?",
            "Hello world...",
            "HELLO WORLD.",
        ):
            with self.subTest(text=text):
                self.assertEqual(restore_punctuation(text, "en"), text)
        self.assertEqual(restore_punctuation("hello.", "en"), "Hello.")

    def test_28_question_words_at_start(self) -> None:
        samples = {
            "what": "what time is it",
            "why": "why are you late",
            "how": "how does this work",
            "when": "when does it start",
            "where": "where is the exit",
            "who": "who is speaking",
            "which": "which one is better",
            "is": "is this the right room",
            "are": "are you ready",
            "do": "do you need help",
            "does": "does this work",
            "did": "did you see that",
            "can": "can you hear me",
            "could": "could you say that again",
            "would": "would you like some coffee",
            "should": "should we wait",
            "will": "will it rain tomorrow",
        }
        for word in EN_QUESTION_WORDS:
            with self.subTest(word=word):
                self.assertIn(word, samples)
                text = samples[word]
                expected = text[0].upper() + text[1:] + "?"
                self.assertEqual(restore_punctuation(text, "en"), expected)

    def test_29_statements_are_not_questions(self) -> None:
        cases = {
            "please help me": "Please help me.",
            "today is monday": "Today is monday.",
            "he is a teacher": "He is a teacher.",
            "the meeting starts at three": "The meeting starts at three.",
            "whatever happens": "Whatever happens.",
            "island life is slow": "Island life is slow.",
            "doing this is easy": "Doing this is easy.",
            "willow trees are green": "Willow trees are green.",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(restore_punctuation(text, "en"), expected)

    def test_30_what_a_exclamation_is_not_a_question(self) -> None:
        self.assertEqual(restore_punctuation("what a nice day", "en"), "What a nice day.")
        self.assertEqual(
            restore_punctuation("what an amazing view", "en"),
            "What an amazing view.",
        )

    def test_31_only_first_letter_is_uppercased(self) -> None:
        self.assertEqual(
            restore_punctuation("hello WORLD from iPhone", "en"),
            "Hello WORLD from iPhone.",
        )
        self.assertEqual(restore_punctuation("WHAT IS THIS", "en"), "WHAT IS THIS?")

    def test_32_leading_quotes_and_digits(self) -> None:
        self.assertEqual(restore_punctuation('"hello there"', "en"), '"Hello there."')
        self.assertEqual(restore_punctuation("“hello world”", "en"), "“Hello world.”")
        self.assertEqual(restore_punctuation("3 ways to do it", "en"), "3 ways to do it.")
        self.assertEqual(restore_punctuation("Why", "en"), "Why?")

    def test_33_weak_trailing_punctuation_is_trimmed(self) -> None:
        for text in ("hello,", "hello;", "hello:", "hello,"):
            with self.subTest(text=text):
                self.assertEqual(restore_punctuation(text, "en"), "Hello.")
        self.assertEqual(restore_punctuation("Hello, world", "en"), "Hello, world.")
        self.assertEqual(restore_punctuation("hello.,", "en"), "Hello.")
        self.assertEqual(restore_punctuation("你好，", "zh"), "你好。")
        self.assertEqual(restore_punctuation("你好；", "zh"), "你好。")
        self.assertEqual(restore_punctuation("你好、", "zh"), "你好。")
        self.assertEqual(restore_punctuation("  你好。 ,", "zh"), "你好。")


class LanguageAndSafetyTest(unittest.TestCase):
    def test_34_unsupported_languages_unchanged(self) -> None:
        for lang in ("ja", "ko", "fr", "de", "es", "ru"):
            with self.subTest(lang=lang):
                self.assertEqual(restore_punctuation("hello world", lang), "hello world")
                self.assertEqual(restore_punctuation("今天天气很好", lang), "今天天气很好")
        # auto 下假名/谚文/纯数字/纯符号都不猜，原样返回。
        for text in ("これはテストです", "안녕하세요", "12345", "...", "!!!", "—"):
            with self.subTest(text=text):
                self.assertEqual(restore_punctuation(text), text)

    def test_35_mixed_text(self) -> None:
        self.assertEqual(restore_punctuation("我们使用Python做实时翻译"), "我们使用Python做实时翻译。")
        self.assertEqual(restore_punctuation("你知道怎么用Python吗", "zh"), "你知道怎么用Python吗？")
        self.assertEqual(restore_punctuation("OK我们开始吧", "auto"), "OK我们开始吧。")
        self.assertEqual(restore_punctuation("hello你好", "auto"), "hello你好。")
        self.assertEqual(
            restore_punctuation("我们用了Python但是速度很慢", "zh"),
            "我们用了Python，但是速度很慢。",
        )

    def test_36_empty_and_whitespace_unchanged(self) -> None:
        for text in ("", " ", "   ", "\t\n", "\u3000\u3000", "\r\n\t "):
            for lang in ("auto", "zh", "en", "ja"):
                with self.subTest(text=repr(text), lang=lang):
                    self.assertEqual(restore_punctuation(text, lang), text)

    def test_37_supported_text_is_stripped_but_unsupported_is_not(self) -> None:
        self.assertEqual(restore_punctuation("  今天天气很好  ", "zh"), "今天天气很好。")
        self.assertEqual(restore_punctuation("  hello  ", "en"), "Hello.")
        self.assertEqual(restore_punctuation("  hello  ", "ja"), "  hello  ")

    def test_38_idempotent_on_all_samples(self) -> None:
        for text, lang in SAMPLES:
            with self.subTest(text=text, lang=lang):
                once = restore_punctuation(text, lang)
                twice = restore_punctuation(once, lang)
                self.assertEqual(twice, once)
                self.assertIsInstance(once, str)
        # 专门覆盖“补完逗号后再次调用”的路径。
        for text in (
            "我觉得这个方案不错但是成本太高",
            "因为下雨所以我们取消了会议",
            "他不但聪明而且很努力",
            "今天我们开会讨论了很多事情但是需要进一步确认所以请大家继续准备材料",
        ):
            with self.subTest(text=text):
                once = restore_punctuation(text, "zh")
                self.assertIn("，", once)
                self.assertEqual(restore_punctuation(once, "zh"), once)

    def test_39_never_raises(self) -> None:
        self.assertEqual(restore_punctuation(None), "")  # type: ignore[arg-type]
        self.assertEqual(restore_punctuation(123), "123")  # type: ignore[arg-type]
        self.assertEqual(restore_punctuation("hello", object()), "hello")  # type: ignore[arg-type]
        for text in ("“", "”", "。", "，", "...", '"', "(", "他", "吗", "么", "，，，", "a,,,", "  。  "):
            for lang in ("auto", "zh", "en"):
                with self.subTest(text=text, lang=lang):
                    self.assertIsInstance(restore_punctuation(text, lang), str)

    def test_40_pattern_constants_are_exposed(self) -> None:
        for word in (
            "但是", "但", "不过", "而且", "并且", "因为", "所以", "然后", "另外",
            "此外", "同时", "如果", "虽然", "尽管", "因此", "于是", "或者",
            "否则", "比如",
        ):
            self.assertIn(word, ZH_CONNECTIVES)
        for particle in ("吗", "呢", "么", "嘛"):
            self.assertIn(particle, ZH_QUESTION_PARTICLES)
        for word in (
            "为什么", "怎么", "怎样", "如何", "哪里", "哪儿", "谁", "什么时候",
            "几点", "是否", "能不能", "可不可以", "有没有", "多少",
        ):
            self.assertIn(word, ZH_QUESTION_WORDS)
        for word in (
            "what", "why", "how", "when", "where", "who", "which", "is", "are",
            "do", "does", "did", "can", "could", "would", "should", "will",
        ):
            self.assertIn(word, EN_QUESTION_WORDS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
