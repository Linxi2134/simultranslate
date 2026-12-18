# -*- coding: utf-8 -*-
"""用 Inno Setup 把 dist/SimulTranslate 打成安装程序 dist/SimulTranslate-vX.Y.Z-setup.exe。

前置：先运行 ``tools/release.py --skip-build``（或完整构建），确认 dist/SimulTranslate 存在；
再安装 Inno Setup 6.3+ / 7.x（https://jrsoftware.org/isdl.php ，或 winget install JRSoftware.InnoSetup）。
找不到 ISCC.exe 时可用环境变量 ``INNO_SETUP_ISCC`` 指定，或 ``--iscc PATH``。

用法::

    .venv\\Scripts\\python.exe -X utf8 tools\\build_installer.py
    .venv\\Scripts\\python.exe -X utf8 tools\\build_installer.py --iscc "C:\\...\\ISCC.exe"
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ISS = ROOT / "installer" / "SimulTranslate.iss"
BUILD_DIR = ROOT / "dist" / "SimulTranslate"


def read_version() -> str:
    sys.path.insert(0, str(ROOT))
    from app.config import VERSION

    return str(VERSION)


def find_iscc(explicit: str = "") -> Path | None:
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    env = os.environ.get("INNO_SETUP_ISCC", "").strip()
    if env:
        candidates.append(env)
    which = shutil.which("ISCC.exe") or shutil.which("ISCC")
    if which:
        candidates.append(which)
    local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    candidates += [
        str(local / "Programs" / "Inno" / "ISCC.exe"),
        str(local / "Programs" / "Inno Setup 7" / "ISCC.exe"),
        str(local / "Programs" / "Inno Setup 6" / "ISCC.exe"),
        r"C:\Program Files (x86)\Inno Setup 7\ISCC.exe",
        r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        r"C:\Program Files\Inno Setup 7\ISCC.exe",
        r"C:\Program Files\Inno Setup 6\ISCC.exe",
    ]
    for cand in candidates:
        try:
            p = Path(cand)
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="用 Inno Setup 构建 同传小译 安装程序")
    ap.add_argument("--iscc", default="", help="ISCC.exe 路径（默认自动查找）")
    ap.add_argument("--version", default="", help="覆盖 app/config.py 的 VERSION")
    ap.add_argument("--skip-check", action="store_true", help="跳过 dist/SimulTranslate 存在性检查")
    args = ap.parse_args(argv)

    version = args.version.strip().lstrip("v") or read_version()
    if not args.skip_check and not (BUILD_DIR / "SimulTranslate.exe").is_file():
        print("[错误] 未找到 dist/SimulTranslate/SimulTranslate.exe；请先运行 tools/release.py --skip-build", file=sys.stderr)
        return 1
    if not ISS.is_file():
        print(f"[错误] 缺少安装脚本：{ISS}", file=sys.stderr)
        return 1
    iscc = find_iscc(args.iscc)
    if iscc is None:
        print(
            "[错误] 未找到 Inno Setup 的 ISCC.exe。请安装 Inno Setup（https://jrsoftware.org/isdl.php），"
            "或用 --iscc / 环境变量 INNO_SETUP_ISCC 指定路径。",
            file=sys.stderr,
        )
        return 1
    out = ROOT / "dist" / f"SimulTranslate-v{version}-setup.exe"
    cmd = [str(iscc), f"/DMyAppVersion={version}", str(ISS)]
    print("[inno] " + " ".join(cmd))
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        print(f"[错误] ISCC 失败（退出码 {result.returncode}）", file=sys.stderr)
        return result.returncode or 1
    if not out.is_file():
        print(f"[错误] 未生成预期的安装包：{out}", file=sys.stderr)
        return 1
    try:
        # 可选代码签名：配置了 SIMUL_SIGN_PFX 时才生效（与 release.py 同一套环境变量）
        sys.path.insert(0, str(ROOT / "tools"))
        from release import sign_if_configured  # noqa: PLC0415

        sign_if_configured(out)
    except Exception as exc:  # noqa: BLE001
        print(f"[错误] 安装包签名失败：{exc}", file=sys.stderr)
        return 1
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    (out.with_name(out.name + ".sha256")).write_text(
        f"{digest}  {out.name}\n", encoding="utf-8"
    )
    print(f"[inno] 已生成 {out}（{out.stat().st_size / 1024 / 1024:.1f} MB）")
    print(f"[inno] SHA256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
