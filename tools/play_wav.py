"""把 wav 播放到默认扬声器（用于验证"系统声音"链路/演示）。

用法：.venv\\Scripts\\python.exe -X utf8 tools\\play_wav.py assets\\demo_en.wav
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf


def main() -> int:
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "assets/demo_en.wav")
    data, sr = sf.read(str(path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
    peak = float(np.max(np.abs(mono)) or 1.0)
    mono = (mono * min(1.0, 0.9 / peak)).astype(np.float32)
    import soundcard as sc

    spk = sc.default_speaker()
    print(f"播放 {path.name} ({len(mono) / sr:.1f}s) -> {spk.name}", flush=True)
    with spk.player(samplerate=sr, channels=1) as player:
        t0 = time.time()
        step = 4096
        for i in range(0, len(mono), step):
            player.play(mono[i : i + step])
            target = t0 + (i + step) / sr
            delay = target - time.time()
            if delay > 0:
                time.sleep(delay)
    print("播放结束", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
