"""端到端自测：音频文件 → 流式识别 → 切分 → 翻译 → 字幕事件。

用法：
    .venv\\Scripts\\python.exe -X utf8 tests\\test_e2e.py [wav路径] [src] [tgt]
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.engine.live_pipeline import LivePipeline  # noqa: E402
from app.models import LiveConfig  # noqa: E402

DEFAULT_WAV = ROOT / "assets" / "demo_zh.wav"


class Collect:
    """符合 LivePipeline 事件协议（注意不要用方法名做属性名）。"""

    def __init__(self) -> None:
        self.partials: list[tuple[float, int, str]] = []
        self.committed_items: list[tuple[float, int, str]] = []
        self.lines: list[tuple[float, int, str, str, float]] = []
        self.refined_items: list[tuple[float, int, list, str, str, float]] = []
        self.statuses: list[str] = []
        self.errors: list[str] = []
        self.stats_data: list[dict] = []
        self.t0 = time.monotonic()

    def _t(self) -> float:
        return round(time.monotonic() - self.t0, 2)

    def partial(self, seg_id, text):
        self.partials.append((self._t(), seg_id, text))

    def committed(self, seg_id, text):
        self.committed_items.append((self._t(), seg_id, text))
        print(f"[{self._t():6.2f}s] 提交 #{seg_id}: {text}")

    def translated(self, seg_id, src, dst, latency):
        self.lines.append((self._t(), seg_id, src, dst, latency))
        print(f"[{self._t():6.2f}s] 译文 #{seg_id} ({latency * 1000:.0f}ms): {dst}")

    def refined(self, utt_id, seg_ids, src, dst, latency):
        self.refined_items.append((self._t(), utt_id, list(seg_ids), src, dst, latency))
        print(f"[{self._t():6.2f}s] 精修 #{utt_id} ({len(seg_ids)}段, {latency * 1000:.0f}ms): {dst}")

    def status(self, message):
        self.statuses.append(message)
        print(f"[{self._t():6.2f}s] 状态: {message}")

    def error(self, message):
        self.errors.append(message)
        print(f"[{self._t():6.2f}s] 错误: {message}")

    def stats(self, data):
        self.stats_data.append(data)


def run(path: Path, src: str, tgt: str, timeout: float = 240.0) -> Collect:
    ev = Collect()
    cfg = LiveConfig(source="file", file_path=str(path), src_lang=src, tgt_lang=tgt, tts=False)
    pipe = LivePipeline(cfg, ev)
    print(f"=== 同传端到端测试: {path.name} {src}->{tgt} ===")
    wall0 = time.monotonic()
    pipe.start()
    while pipe.running and time.monotonic() - wall0 < timeout:
        time.sleep(0.2)
    pipe.stop()
    wall = time.monotonic() - wall0
    print(f"=== 用时 {wall:.1f}s，提交 {len(ev.committed_items)} 段，字幕 {len(ev.lines)} 条，错误 {len(ev.errors)} ===")
    print("stats:", pipe.stats())
    return ev


def main() -> int:
    wav = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_WAV
    src = sys.argv[2] if len(sys.argv) > 2 else "zh"
    tgt = sys.argv[3] if len(sys.argv) > 3 else "en"
    if not wav.exists():
        print(f"找不到音频：{wav}（先运行 tools/make_demo_audio.py）")
        return 2
    ev = run(wav, src, tgt)
    ok = True
    if ev.errors:
        ok = False
        print("FAIL: 出现错误:", ev.errors)
    if not ev.lines:
        ok = False
        print("FAIL: 没有产生译文")
    else:
        empty = [x for x in ev.lines if not x[3].strip()]
        if empty:
            ok = False
            print(f"FAIL: {len(empty)} 条译文为空")
        avg = sum(x[4] for x in ev.lines) / len(ev.lines)
        print(f"平均翻译延迟 {avg * 1000:.0f}ms")
        if avg > 2.5:
            ok = False
            print("FAIL: 平均延迟过高")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
