"""切分器测试：标点 / 端点 / 稳定性 / 超长 / 去重，拼接可还原原文。

用法（项目根目录，必须用项目 venv）::

    $env:PYTHONIOENCODING="utf-8"
    .venv\\Scripts\\python.exe -X utf8 tests\\test_segmenter.py

重点：真实模型（zipformer bilingual）**不输出标点**，所以"稳定提交 + 端点 + 超长"
是主要切分路径，模拟用例里两者都覆盖。
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.engine.segmenter import PUNCT, LiveSegmenter  # noqa: E402

WS = re.compile(r"\s+")


def squash(text: str) -> str:
    return WS.sub("", text)


def is_ascii_word(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def assert_no_word_split(tc: unittest.TestCase, pieces: list[str], source: str) -> None:
    """校验每个提交片段在原文里的边界没有落在一个英文单词中间。

    片段是 strip 过的，接缝处的空格会消失，所以必须回到原文定位再判断。
    """
    pos = 0
    for p in pieces:
        if not p:
            continue
        idx = source.find(p, pos)
        tc.assertNotEqual(idx, -1, f"片段在原文中找不到（可能重复/丢字）: {p!r}")
        if idx > 0 and is_ascii_word(source[idx - 1]) and is_ascii_word(p[0]):
            tc.fail(f"英文单词被切碎（左）: ...{source[max(0, idx - 12):idx]!r}|{p[:12]!r}...")
        end = idx + len(p)
        if end < len(source) and is_ascii_word(source[end]) and is_ascii_word(p[-1]):
            tc.fail(f"英文单词被切碎（右）: ...{p[-12:]!r}|{source[end:end + 12]!r}...")
        pos = end


def assert_no_duplicate(tc: unittest.TestCase, pieces: list[str]) -> None:
    """相邻片段不能重复；长片段不能整段重复出现。"""
    prev = ""
    for p in pieces:
        if not p:
            continue
        if p == prev:
            tc.fail(f"相邻片段重复提交: {p!r}")
        if len(p) >= 4 and prev.endswith(p):
            tc.fail(f"片段重复提交: {prev!r} 已包含 {p!r}")
        prev = p


def feed_growing(
    seg: LiveSegmenter,
    text: str,
    step_chars: int = 3,
    tick: float = 0.1,
    hold: int = 8,
    endpoint: bool = True,
) -> tuple[list[str], float]:
    """模拟 ASR partial 逐步增长：每增长一次后保持不变若干个 tick（触发稳定提交）。"""
    pieces: list[str] = []
    t = 0.0
    for i in range(step_chars, len(text) + step_chars, step_chars):
        prefix = text[:i]
        for _ in range(hold):
            t += tick
            pieces += seg.update(prefix, t, False)
    if endpoint:
        t += tick
        pieces += seg.update(text, t, True)
    return pieces, t


class SegmenterTest(unittest.TestCase):
    # ------------------------------------------------------------------ 基本规则
    def test_01_punctuation_commit(self) -> None:
        """标点处切分：提交到最后一个标点（含标点）。"""
        seg = LiveSegmenter(min_commit_chars=4, max_chars=80, stability_ms=700)
        self.assertEqual(seg.update("今天我们来讨论流式识别", 0.1, False), [])
        out = seg.update("今天我们来讨论流式识别，然后再看延迟", 0.2, False)
        print(f"\n  标点切分: {out}")
        self.assertEqual(out, ["今天我们来讨论流式识别，"])
        self.assertEqual(seg.pending, "然后再看延迟")
        self.assertEqual(seg.committed, "今天我们来讨论流式识别，")

        # 英文句号/逗号同样生效
        seg.reset()
        seg.update("The quick brown fox", 1.0, False)
        out2 = seg.update("The quick brown fox jumps over the lazy dog. Then", 1.1, False)
        print(f"  英文标点: {out2}")
        self.assertEqual(out2, ["The quick brown fox jumps over the lazy dog."])

    def test_02_endpoint_commits_everything(self) -> None:
        """endpoint → 整段提交并复位，为下一句做准备。"""
        seg = LiveSegmenter()
        seg.update("今天有 12 个", 0.1, False)
        out = seg.update("今天有 12 个测试用例", 0.2, True)
        print(f"\n  端点提交: {out}, pending={seg.pending!r}, committed={seg.committed!r}")
        self.assertEqual(out, ["今天有 12 个测试用例"])
        self.assertEqual(seg.pending, "")
        self.assertEqual(seg.committed, "")
        # 下一句独立
        out2 = seg.update("第二句", 0.3, True)
        self.assertEqual(out2, ["第二句"])

    def test_03_stability_commit(self) -> None:
        """partial 稳定 ≥ stability_ms 提交稳定前缀（不重复）。"""
        seg = LiveSegmenter(min_commit_chars=4, max_chars=80, stability_ms=700)
        partial = "流式识别需要增量切分"
        self.assertEqual(seg.update(partial, 0.0, False), [])
        self.assertEqual(seg.update(partial, 0.3, False), [], "未到稳定时间不应提交")
        self.assertEqual(seg.update(partial, 0.69, False), [], "699ms 不应提交")
        out = seg.update(partial, 0.71, False)
        print(f"\n  稳定提交(700ms): {out}")
        self.assertEqual(out, [partial])
        self.assertEqual(seg.pending, "")
        # 重复喂同样的 partial 不能再提交
        self.assertEqual(seg.update(partial, 0.9, False), [])
        self.assertEqual(seg.update(partial, 2.0, False), [])
        # 再增长一个字符，不应重复已提交内容
        out2 = seg.update(partial + "。", 2.1, False)
        print(f"  增长后: {out2}, pending={seg.pending!r}")
        self.assertEqual(out2, [], "标点单独不足 min_commit_chars，不应提交")
        self.assertEqual(seg.pending, "。")
        self.assertEqual(seg.update(partial + "。", 2.2, True), ["。"], "端点应补提交残留")

    def test_04_english_word_boundary(self) -> None:
        """英文按空格切，不切碎单词。"""
        seg = LiveSegmenter(min_commit_chars=4, max_chars=80, stability_ms=700)
        text = "The quick brown fox jumps over the lazy dog"
        pieces = []
        t = 0.0
        for i in range(3, len(text) + 3, 3):
            for _ in range(8):
                t += 0.1
                pieces += seg.update(text[:i], t, False)
        print(f"\n  英文稳定提交: {pieces}")
        self.assertTrue(pieces, "英文长句应有稳定提交")
        assert_no_word_split(self, pieces, text)

    def test_05_max_chars_force(self) -> None:
        """超长（无标点无空格）强制切分，每片不超过 max_chars。"""
        seg = LiveSegmenter(min_commit_chars=4, max_chars=20, stability_ms=10_000)
        text = "".join(f"第{i}个" for i in range(40))  # 120 chars, 无标点
        pieces, _ = feed_growing(seg, text, step_chars=6, tick=0.05, hold=1)
        print(f"\n  超长强制切: {len(pieces)} 片, 长度={[len(p) for p in pieces]}")
        self.assertGreater(len(pieces), 3)
        for p in pieces:
            self.assertLessEqual(len(p), 20, f"片段超过 max_chars=20: {p!r}")
        self.assertEqual(squash("".join(pieces)), squash(text))
        assert_no_duplicate(self, pieces)

    def test_06_mixed_growth_reconstruct(self) -> None:
        """中英混合逐步增长 + 标点 + 端点：拼接还原原文，无重复、无碎词。"""
        seg = LiveSegmenter(min_commit_chars=4, max_chars=40, stability_ms=700)
        text = (
            "今天我们来讨论一下流式识别的实现方案，然后再看看延迟表现。"
            "The quick brown fox jumps over the lazy dog! "
            "最后我们再测试一下 TTS 的效果。"
        )
        pieces, t = feed_growing(seg, text, step_chars=2, tick=0.1, hold=8)
        print(f"\n  混合 {len(text)} 字 → {len(pieces)} 片:")
        for p in pieces:
            print(f"    {p!r}")
        self.assertGreater(len(pieces), 2)
        self.assertEqual(squash("".join(pieces)), squash(text), "拼接结果与原文不一致")
        assert_no_duplicate(self, pieces)
        assert_no_word_split(self, pieces, text)
        self.assertEqual(seg.pending, "")
        self.assertEqual(seg.committed, "")

    def test_07_no_punctuation_model(self) -> None:
        """真实模型不输出标点：只靠稳定提交/端点也要能切分且不丢字。"""
        seg = LiveSegmenter(min_commit_chars=4, max_chars=40, stability_ms=700)
        text = (
            "昨天是 MONDAY TODAY IS LIBR THE DAY AFTER TOMORROW是星期三"
            "这是第一种第二种叫呃与 ALWAYS ALWAYS什么"
            "这是不是平凡的啊不认识你记下来 FREQUENTLY频繁的"
        )
        pieces: list[str] = []
        t = 0.0
        # 模拟逐 token 增长：每 0.25s 增长 2~4 字符
        i = 0
        step = 3
        while i < len(text):
            i = min(len(text), i + step)
            t += 0.25
            for _ in range(4):  # 1s 不变化 → 触发稳定提交
                t += 0.25
                pieces += seg.update(text[:i], t, False)
        t += 0.25
        pieces += seg.update(text, t, True)
        print(f"\n  无标点 {len(text)} 字 → {len(pieces)} 片, 长度={[len(p) for p in pieces]}")
        for p in pieces:
            print(f"    {p!r}")
        self.assertGreater(len(pieces), 2, "无标点文本也应多次提交")
        self.assertEqual(squash("".join(pieces)), squash(text))
        assert_no_duplicate(self, pieces)
        assert_no_word_split(self, pieces, text)

    # ------------------------------------------------------------------ 边界
    def test_08_min_commit_chars(self) -> None:
        """低于 min_commit_chars 的片段不提交（除非 endpoint）。"""
        seg = LiveSegmenter(min_commit_chars=6, max_chars=80, stability_ms=700)
        self.assertEqual(seg.update("你好，", 0.1, False), [], "2 字+标点 不应提交")
        self.assertEqual(seg.update("你好，世界", 0.9, False), [])
        # 稳定 0.7s 后可提交（长度 5 < 6 仍不提交）
        self.assertEqual(seg.update("你好，世界", 2.0, False), [])
        self.assertEqual(seg.update("你好，世界！欢迎", 2.1, False), ["你好，世界！"])
        out = seg.update("你好，世界！欢迎", 2.2, True)
        print(f"\n  min_commit_chars: endpoint 补提交 {out}")
        self.assertEqual(out, ["欢迎"])

    def test_09_flush(self) -> None:
        """flush 提交残留并复位。"""
        seg = LiveSegmenter()
        seg.update("还没说完的内容", 0.1, False)
        self.assertEqual(seg.pending, "还没说完的内容")
        out = seg.flush(0.2)
        print(f"\n  flush: {out!r}")
        self.assertEqual(out, "还没说完的内容")
        self.assertEqual(seg.pending, "")
        self.assertEqual(seg.flush(0.3), "", "二次 flush 应为空")
        self.assertEqual(seg.update("新一句", 0.4, True), ["新一句"])

    def test_10_partial_revision_no_duplicate(self) -> None:
        """ASR 改写 partial（新 partial 不再以已提交内容开头）时不重复提交。"""
        seg = LiveSegmenter(min_commit_chars=4, max_chars=80, stability_ms=700)
        first = seg.update("这是第一种第二种叫呃与，", 0.1, False)
        self.assertEqual(first, ["这是第一种第二种叫呃与，"])
        seg.update("这是第一种第二种叫呃与，什么", 0.2, False)
        before = seg.committed
        # 改写：开头变了（ASR 纠正），已提交的 11 字不能被再次提交
        out = seg.update("这些是第一种第二种叫呃与，什么情况", 0.3, False)
        print(f"\n  改写后提交: {out} | revised={seg.revised} | committed={seg.committed!r}")
        self.assertTrue(seg.revised, "应记录发生过改写")
        for p in out:
            self.assertNotEqual(p, before, f"改写后重复提交了已提交内容: {p!r}")
            self.assertNotIn(before, p, f"改写后片段包含已提交内容: {p!r}")

    def test_11_return_shape(self) -> None:
        """update 每次最多返回 2 条，且都是已 strip 的非空片段。"""
        seg = LiveSegmenter(min_commit_chars=1, max_chars=8, stability_ms=0)
        text = "一二三四五六七八九十，甲乙丙丁戊己庚辛。"
        t = 0.0
        for i in range(1, len(text) + 1):
            t += 0.1
            out = seg.update(text[:i], t, False)
            self.assertLessEqual(len(out), 2)
            for p in out:
                self.assertTrue(p)
                self.assertEqual(p, p.strip())
        self.assertTrue(set(text) & PUNCT)

    # ------------------------------------------------------------------ 局部一致性
    def test_12_local_agreement_append_only(self) -> None:
        """连续说话（partial 只增不减、没有标点）也要在 6~10 字就提交第一段。

        这是"同声传译"体感的关键：不能等 endpoint（1s 静音）或 max_chars。
        两种增长节奏都测：2 字/100ms（激进）与 4 字/300ms（接近真实解码步长）。
        """
        text = "今天我们来讨论一下流式识别的实现方案然后看看延迟表现最后再测一下效果"
        cases = [(2, 0.1, 1), (4, 0.3, 1)]
        print("\n  局部一致性（无标点、append-only）:")
        for step, dt, _ in cases:
            seg = LiveSegmenter()
            commits: list[tuple[float, str]] = []
            t = 0.0
            for i in range(step, len(text) + 1, step):
                t += dt
                for piece in seg.update(text[:i], t, False):
                    commits.append((round(t, 2), piece))
            t += dt
            for piece in seg.update(text, t, True):
                commits.append((round(t, 2), piece))
            self.assertTrue(commits, f"step={step} 没有任何提交")
            first_t, first_piece = commits[0]
            gaps = [b[0] - a[0] for a, b in zip(commits, commits[1:])]
            print(
                f"    step={step}字/{dt * 1000:.0f}ms: 首段 {first_t}s ({len(first_piece)} 字) "
                f"{first_piece!r}, 共 {len(commits)} 段, 最大间隔 {max(gaps) if gaps else 0:.1f}s"
            )
            self.assertGreaterEqual(len(first_piece), 6, f"首段过短: {first_piece!r}")
            self.assertLessEqual(len(first_piece), 12, f"首段过长（憋太久）: {first_piece!r}")
            self.assertLessEqual(first_t, 1.5, f"首段提交太晚: {first_t}s")
            for g in gaps:
                self.assertLessEqual(g, 2.5, f"片段间隔过长（{g:.2f}s），连续说话应每 1~2 秒出字幕")
            self.assertEqual("".join(p for _, p in commits), text, "拼接应还原原文")
            assert_no_duplicate(self, [p for _, p in commits])

    def test_13_local_agreement_rewrite(self) -> None:
        """ASR 改写已提交过的内容：不重复提交旧内容，也不丢新增内容。"""
        seg = LiveSegmenter()
        base = "今天我们来讨论一下流式识别的实现方案"
        t = 0.0
        pieces: list[str] = []
        for i in range(2, len(base) + 1, 2):
            t += 0.1
            pieces += seg.update(base[:i], t, False)
        self.assertTrue(pieces, "改写前应有提交")
        committed_before = "".join(pieces)
        # 改写："流式识别" → "实时识别"（等长），然后继续往下说
        fixed = base.replace("流式识别", "实时识别") + "再看延迟表现"
        tail: list[str] = []
        for i in range(len(base) + 2, len(fixed) + 1, 2):
            t += 0.1
            tail += seg.update(fixed[:i], t, False)
        t += 0.1
        tail += seg.update(fixed, t, True)
        print(
            f"\n  改写场景: 改写前已提交 {committed_before!r}\n"
            f"    改写后提交 {tail} | revised={seg.revised}"
        )
        self.assertTrue(seg.revised, "应记录发生过改写")
        for p in tail:
            self.assertNotIn(p, committed_before, f"改写后重复提交了旧内容: {p!r}")
        self.assertIn("再看延迟表现", "".join(tail), "改写后的新增内容丢失了")

    def test_14_force_cut_ignores_short_punctuation(self) -> None:
        """超长兜底：min_commit_chars 之前的标点不算切点，待提交文本不能无限增长。

        回归：旧实现里 _force_cut 返回"最后一个标点"（可能只有 1~2 字），_choose_cut
        以 cut < min_commit_chars 拒收，于是没有其它切点时永远不提交。
        """
        from app.engine.segmenter import _force_cut

        # "好，" 的标点在 min_chars=4 之前 → 不能切在这里，改在上限处硬切
        text = "好，" + "一二三四五六七八九十"
        self.assertEqual(_force_cut(text, 8, 4), 8)
        # 标点够长时仍然优先切标点
        self.assertEqual(_force_cut("一二三四，五六七八九十", 8, 4), 5)
        # 标点太短时退到 >= min_chars 的空格
        self.assertEqual(_force_cut("好，ab cd ef gh", 10, 4), 7)
        # 硬切会切碎单词且前面只有 < min_chars 的空格：宁短勿切碎单词
        self.assertEqual(_force_cut("ab cdefghijklmnop", 10, 4), 2)

        seg = LiveSegmenter(min_commit_chars=4, max_chars=8, stability_ms=10_000)
        pieces: list[str] = []
        t = 0.0
        for i in range(1, len(text) + 1):
            t += 0.05
            pieces += seg.update(text[:i], t, False)
            self.assertLessEqual(len(seg.pending), seg.max_chars, "待提交文本超过了 max_chars")
        t += 0.05
        pieces += seg.update(text, t, True)
        print(f"\n  短标点超长兜底: {pieces}")
        self.assertGreaterEqual(len(pieces), 2, "超长文本应被强制切开")
        self.assertNotIn("好，", pieces, "min_commit_chars 之前的标点不应成为切点")
        for p in pieces:
            self.assertGreaterEqual(len(p), seg.min_commit_chars)
            self.assertLessEqual(len(p), seg.max_chars)
        self.assertEqual(squash("".join(pieces)), squash(text))
        assert_no_duplicate(self, pieces)


def main() -> int:
    result = unittest.TextTestRunner(verbosity=2).run(
        unittest.TestLoader().loadTestsFromTestCase(SegmenterTest)
    )
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
