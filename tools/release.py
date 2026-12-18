#!/usr/bin/env python3
"""同传小译发布脚本：PyInstaller 构建 → 打包 zip → 生成 .sha256 → 上传 GitHub Release。

用法（项目根目录）::

    .venv\\Scripts\\python.exe -X utf8 tools\\release.py
    .venv\\Scripts\\python.exe -X utf8 tools\\release.py --skip-build --no-publish
    .venv\\Scripts\\python.exe -X utf8 tools\\release.py --dry-run

流程：
1. 读取 ``app/config.py`` 里的 ``VERSION``（可用 ``--version`` 覆盖）；
2. 运行 ``PyInstaller --noconfirm --clean SimulTranslate.spec``（``--skip-build`` 跳过）；
3. 把 ``dist/SimulTranslate`` 打成 ``dist/SimulTranslate-v{VERSION}-win64.zip``：
   zip 内路径一律用正斜杠、顶层目录固定为 ``SimulTranslate/``、按路径排序写入；
   再写同名 ``.sha256`` 文件（内容 ``<hex>  <zip 文件名>``，与 ``sha256sum`` 兼容，
   客户端 ``app/update.py`` 会自动下载并校验它）；
4. 除非 ``--no-publish``，否则用 ``gh`` CLI 发布到 GitHub Release。标签 ``v{VERSION}``
   必须已经存在并推送到 ``origin``——本脚本**不会**创建提交、标签或推送；
   Release 不存在时 ``gh release create --verify-tag``，已存在时 ``gh release edit``
   更新标题/说明并用 ``gh release upload --clobber`` 覆盖资产，可重复执行。

``--dry-run`` 只打印将要执行的命令与产物路径，不构建、不写文件、不调用 gh。
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST_DIR = ROOT / "dist"
BUILD_DIR = DIST_DIR / "SimulTranslate"
CHANGELOG_PATH = ROOT / "CHANGELOG.md"
SPEC_FILE = "SimulTranslate.spec"
GITHUB_REPO = "Linxi2134/simultranslate"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


class ReleaseError(RuntimeError):
    """发布流程中可预期的错误：由 main 打印中文提示并以退出码 1 结束。"""


def log(message: str = "") -> None:
    print(message, flush=True)


def read_version() -> str:
    """运行时从 app.config 读取 VERSION（不在脚本里硬编码版本号）。"""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.config import VERSION  # noqa: PLC0415 - 延迟导入，方便 --help 在任意环境使用

    return str(VERSION).strip()


def normalize_version(value: str) -> str:
    """校验 X.Y.Z 版本号（容忍前缀 v）；非法时抛 ReleaseError。"""
    version = (value or "").strip().lstrip("vV")
    if not VERSION_RE.match(version):
        raise ReleaseError(f"版本号格式应为 X.Y.Z（如 1.8.0），收到：{value!r}")
    return version


def asset_paths(version: str) -> tuple[Path, Path]:
    """返回 (zip 路径, .sha256 路径)。"""
    zip_path = DIST_DIR / f"SimulTranslate-v{version}-win64.zip"
    return zip_path, zip_path.with_name(zip_path.name + ".sha256")


def sha256_file(path: Path) -> str:
    """流式计算文件 SHA-256（十六进制小写）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def iter_zip_entries(build_dir: Path):
    """按条目名排序产出 (本地文件, zip 条目名)。

    条目名一律正斜杠，并带 ``SimulTranslate/`` 顶层目录——这样客户端解压后
    一定能找到 ``SimulTranslate/SimulTranslate.exe``（见 app/update.py 的 extract_zip）。
    """
    entries: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(build_dir):
        dirnames.sort()
        for filename in sorted(filenames):
            full = Path(dirpath) / filename
            rel = full.relative_to(build_dir).as_posix()
            entries.append((full, f"SimulTranslate/{rel}"))
    # 全局按条目名排序（不只是每个目录内），让 zip 内容顺序稳定、便于复现与比对
    entries.sort(key=lambda item: item[1])
    yield from entries


# --------------------------------------------------------------------------
# 构建 / 打包 / 校验文件
# --------------------------------------------------------------------------
def sign_if_configured(path: Path) -> bool:
    """可选的代码签名（Authenticode）。

    需要环境变量：``SIMUL_SIGN_PFX``（.pfx 证书路径）、``SIMUL_SIGN_PASSWORD``（证书密码，
    可为空）；可选 ``SIMUL_SIGNTOOL``（signtool.exe 路径，默认从 PATH 找）与
    ``SIMUL_SIGN_TS``（时间戳 URL，默认 DigiCert）。未配置 ``SIMUL_SIGN_PFX`` 时只打印
    提示并返回 False（官方构建目前没有代码签名证书，产物未签名）。
    """
    pfx = os.environ.get("SIMUL_SIGN_PFX", "").strip()
    if not pfx:
        log("[sign] 未配置代码签名证书（SIMUL_SIGN_PFX），跳过签名（产物未签名）")
        return False
    if not Path(pfx).is_file():
        raise ReleaseError(f"代码签名证书不存在：{pfx}")
    signtool = os.environ.get("SIMUL_SIGNTOOL", "").strip() or _find_signtool()
    if not signtool:
        raise ReleaseError("已配置 SIMUL_SIGN_PFX，但找不到 signtool.exe（请安装 Windows SDK 或设置 SIMUL_SIGNTOOL）")
    if not path.is_file():
        raise ReleaseError(f"要签名的文件不存在：{path}")
    cmd = [
        signtool, "sign", "/fd", "SHA256",
        "/tr", os.environ.get("SIMUL_SIGN_TS", "http://timestamp.digicert.com"),
        "/td", "SHA256", "/f", pfx,
    ]
    password = os.environ.get("SIMUL_SIGN_PASSWORD", "")
    if password:
        cmd += ["/p", password]
    cmd.append(str(path))
    log("[sign] " + " ".join(cmd[:1] + ["sign", "…", path.name]))
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        raise ReleaseError(f"signtool 签名失败（退出码 {result.returncode}）：{path.name}")
    log(f"[sign] 已签名 {path.name}")
    return True


def _find_signtool() -> str:
    """找 signtool.exe：PATH → Windows Kits（10/11 的 x64 目录，取最新版本）。"""
    found = shutil.which("signtool.exe") or shutil.which("signtool")
    if found:
        return found
    roots: list[Path] = []
    for env_name in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env_name, "")
        if base:
            roots.append(Path(base) / "Windows Kits" / "10" / "bin")
            roots.append(Path(base) / "Windows Kits" / "11" / "bin")
    for root in roots:
        try:
            if not root.is_dir():
                continue
            # 版本目录名称可排序（10.0.26100.0）；取字典序最大的几个
            for ver_dir in sorted(root.iterdir(), reverse=True):
                for arch in ("x64", "x86"):
                    cand = ver_dir / arch / "signtool.exe"
                    if cand.is_file():
                        return str(cand)
        except OSError:
            continue
    return ""


def pyinstaller_command() -> list[str]:
    return [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", SPEC_FILE]


def build_binary() -> None:
    """运行 PyInstaller（输出直接透传到终端）。失败抛 ReleaseError。"""
    cmd = pyinstaller_command()
    log("[build] " + " ".join(cmd))
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        raise ReleaseError(f"PyInstaller 构建失败（退出码 {result.returncode}）")


def build_zip(version: str) -> Path:
    """把 dist/SimulTranslate 打成发布 zip；返回 zip 路径。"""
    if not BUILD_DIR.is_dir():
        raise ReleaseError(
            "未找到打包目录 dist/SimulTranslate：请先完整构建一次（去掉 --skip-build），"
            "或确认 SimulTranslate.spec 的产物目录。"
        )
    zip_path, _ = asset_paths(version)
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    log(f"[zip] 打包 {BUILD_DIR} -> {zip_path}")
    count = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for full, arcname in iter_zip_entries(BUILD_DIR):
            zf.write(full, arcname)
            count += 1
    if count == 0:
        raise ReleaseError(f"打包目录 {BUILD_DIR} 是空的，无法生成发布包")
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    log(f"[zip] 已写入 {zip_path.name}（{count} 个文件，{size_mb:.1f} MB）")
    return zip_path


def write_checksum(zip_path: Path) -> Path:
    """写 ``<zip 文件名>.sha256``（``<hex>  <文件名>`` + 换行），返回校验文件路径。"""
    digest = sha256_file(zip_path)
    sha_path = zip_path.with_name(zip_path.name + ".sha256")
    sha_path.write_bytes(f"{digest}  {zip_path.name}\n".encode("ascii"))
    log(f"[sha256] {digest}  {zip_path.name}")
    log(f"[sha256] 已写入 {sha_path.name}")
    return sha_path


# --------------------------------------------------------------------------
# Release 说明
# --------------------------------------------------------------------------
def extract_changelog_notes(version: str, changelog_path: Path = CHANGELOG_PATH) -> str:
    """从 CHANGELOG.md 取出 ``## [x.y.z]`` 小节正文；找不到/为空时返回空串。"""
    if not changelog_path.is_file():
        return ""
    text = changelog_path.read_text(encoding="utf-8", errors="replace")
    pattern = re.compile(
        rf"^##\s+\[?v?{re.escape(version)}\]?[^\n]*\n(.*?)(?=^##\s|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    if not match:
        return ""
    body = re.sub(r"\n\s*-{3,}\s*$", "", match.group(1)).strip()
    return body


def default_notes(version: str) -> str:
    return f"同传小译 v{version}\n\n完整更新说明见仓库 CHANGELOG.md。"


def resolve_notes(args: argparse.Namespace, version: str) -> str:
    """--notes 文件 > CHANGELOG 对应小节 > 简短默认说明。"""
    if args.notes:
        notes_path = Path(args.notes)
        if not notes_path.is_file():
            raise ReleaseError(f"--notes 指定的文件不存在：{notes_path}")
        return notes_path.read_text(encoding="utf-8", errors="replace").strip()
    notes = extract_changelog_notes(version)
    if notes:
        return notes
    return default_notes(version)


# --------------------------------------------------------------------------
# 发布（gh CLI）
# --------------------------------------------------------------------------
def _gh(args: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    """执行 gh 命令；失败抛带 stderr 的 ReleaseError。"""
    cmd = ["gh", *args]
    log("[gh] " + " ".join(cmd))
    result = subprocess.run(
        cmd,
        cwd=str(ROOT),
        capture_output=capture,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        detail = ((result.stderr or "") + (result.stdout or "")).strip() if capture else ""
        raise ReleaseError(
            f"gh 命令失败（退出码 {result.returncode}）：gh {' '.join(args)}"
            + (f"\n{detail}" if detail else "")
        )
    return result


def ensure_gh_ready() -> None:
    """确认 gh 已安装且已登录（gh auth status）。"""
    if shutil.which("gh") is None:
        raise ReleaseError(
            "未找到 GitHub CLI（gh）。请先安装 https://cli.github.com/ ，"
            "再执行 gh auth login 登录。"
        )
    result = subprocess.run(
        ["gh", "auth", "status"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        detail = ((result.stderr or "") + (result.stdout or "")).strip()
        raise ReleaseError("gh 尚未登录或登录已失效，请先执行：gh auth login" + (f"\n{detail}" if detail else ""))


def _git(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def ensure_tag(version: str) -> str:
    """确认标签 v{VERSION} 已存在并已推送到 origin；否则给出命令并以 ReleaseError 结束。

    脚本只检查，不创建标签、不提交、不推送。
    """
    tag = f"v{version}"
    if _git(["rev-parse", "--verify", "--quiet", f"refs/tags/{tag}"]).returncode != 0:
        raise ReleaseError(
            f"本地不存在标签 {tag}。请先提交版本号、打标签并推送（本脚本不会创建/推送标签）：\n"
            f'  git add -A && git commit -m "release: {tag}"\n'
            f'  git tag -a {tag} -m "{tag}"\n'
            f"  git push origin HEAD {tag}"
        )
    if _git(["ls-remote", "--exit-code", "--tags", "origin", f"refs/tags/{tag}"]).returncode != 0:
        raise ReleaseError(
            f"远程 origin 上还没有标签 {tag}（或无法访问 origin）。请先推送标签：\n"
            f"  git push origin {tag}"
        )
    return tag


def release_exists(tag: str) -> bool:
    """GitHub 上是否已有该 tag 的 Release。"""
    result = subprocess.run(
        ["gh", "release", "view", tag, "--repo", GITHUB_REPO],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return result.returncode == 0


def release_url(tag: str) -> str:
    """查询 Release 的网页地址；查询失败时回退到可预期的 URL 模板。"""
    result = subprocess.run(
        ["gh", "release", "view", tag, "--repo", GITHUB_REPO, "--json", "url", "--jq", ".url"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    url = (result.stdout or "").strip()
    if result.returncode == 0 and url:
        return url
    return f"https://github.com/{GITHUB_REPO}/releases/tag/{tag}"


def publish(version: str, notes: str, *, dry_run: bool = False) -> str:
    """发布 zip 与 .sha256 到 GitHub Release，返回 Release 地址。

    - Release 不存在：``gh release create <tag> <zip> <sha> --title <tag> --notes-file ...
      --verify-tag``；
    - Release 已存在：``gh release edit`` 更新标题/说明，``gh release upload --clobber``
      覆盖资产（可重复执行）。
    """
    tag = f"v{version}"
    zip_path, sha_path = asset_paths(version)
    # 注意：_gh() 会自动在参数前加 "gh"，这里不要再带 "gh"
    create_cmd = [
        "release", "create", tag, str(zip_path), str(sha_path),
        "--repo", GITHUB_REPO, "--title", tag, "--notes-file", "<说明文件>", "--verify-tag",
    ]
    upload_cmd = [
        "release", "upload", tag, str(zip_path), str(sha_path),
        "--repo", GITHUB_REPO, "--clobber",
    ]
    edit_cmd = [
        "release", "edit", tag, "--repo", GITHUB_REPO, "--title", tag, "--notes-file", "<说明文件>",
    ]
    if dry_run:
        log("[dry-run] 将检查 gh CLI 与登录状态：gh auth status")
        log(f"[dry-run] 将确认标签 {tag} 已存在且已推送到 origin（git ls-remote --tags origin）")
        log("[dry-run] Release 不存在时将执行：gh " + " ".join(create_cmd))
        log(
            "[dry-run] Release 已存在时将执行：gh " + " ".join(edit_cmd)
            + " 然后 gh " + " ".join(upload_cmd)
        )
        log(f"[dry-run] 预计 Release 地址：https://github.com/{GITHUB_REPO}/releases/tag/{tag}")
        return f"https://github.com/{GITHUB_REPO}/releases/tag/{tag}"

    for path in (zip_path, sha_path):
        if not path.is_file():
            raise ReleaseError(f"发布资产不存在：{path}（请先不带 --skip-build 完成构建/打包）")
    ensure_gh_ready()
    ensure_tag(version)
    with tempfile.TemporaryDirectory(prefix="simul-release-") as tmp:
        notes_file = Path(tmp) / "notes.md"
        notes_file.write_text(notes.rstrip() + "\n", encoding="utf-8")
        edit_args = edit_cmd[:-1] + [str(notes_file)]
        create_args = create_cmd[:]
        create_args[create_args.index("<说明文件>")] = str(notes_file)
        if release_exists(tag):
            log(f"[publish] Release {tag} 已存在：更新标题/说明并覆盖上传资产")
            _gh(edit_args)
            _gh(upload_cmd)
        else:
            log(f"[publish] 创建 Release {tag} 并上传资产")
            _gh(create_args)
    url = release_url(tag)
    log(f"[publish] Release 地址：{url}")
    return url


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="release.py",
        description="同传小译发布脚本：构建、打包 zip、生成 .sha256 并可选用 gh 发布 GitHub Release。",
        epilog=(
            "示例：\n"
            "  python tools/release.py --dry-run              # 只打印计划，不动文件/不联网\n"
            "  python tools/release.py --skip-build --no-publish   # 复用现有 dist/SimulTranslate\n"
            "  python tools/release.py                        # 完整构建并发布\n"
            "发布前须先提交版本号、打标签并 push：脚本不会创建标签或推送提交。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--skip-build", action="store_true", help="跳过 PyInstaller，复用现有 dist/SimulTranslate"
    )
    parser.add_argument(
        "--no-publish", action="store_true", help="只打包并生成 .sha256，不调用 gh 发布"
    )
    parser.add_argument(
        "--notes", metavar="FILE", help="Release 说明文件（默认取 CHANGELOG.md 对应版本小节）"
    )
    parser.add_argument("--version", metavar="X.Y.Z", help="覆盖 app/config.py 的 VERSION")
    parser.add_argument(
        "--dry-run", action="store_true", help="只打印将执行的命令与产物路径，不构建/写文件/调用 gh"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        version = normalize_version(args.version or read_version())
        zip_path, sha_path = asset_paths(version)
        log(f"[release] 版本 v{version}（仓库 {ROOT}）")
        if args.skip_build:
            log("[build] 跳过 PyInstaller（--skip-build）")
        elif args.dry_run:
            log("[dry-run] 将运行：" + " ".join(pyinstaller_command()))
        else:
            build_binary()
        if args.dry_run:
            log(f"[dry-run] 将打包 {BUILD_DIR} -> {zip_path}（正斜杠条目，顶层目录 SimulTranslate/）")
            log(f"[dry-run] 将写入 {sha_path}（内容：<sha256>  {zip_path.name}）")
        else:
            if args.skip_build and not BUILD_DIR.is_dir():
                raise ReleaseError(
                    "未找到打包目录 dist/SimulTranslate：请先完整构建一次（去掉 --skip-build），"
                    "再使用 --skip-build 复用产物。"
                )
            sign_if_configured(BUILD_DIR / "SimulTranslate.exe")
            build_zip(version)
            write_checksum(zip_path)
        notes = resolve_notes(args, version)
        if args.no_publish:
            log("[publish] 已跳过（--no-publish）")
            log(f"[done] 本地产物：{zip_path}")
            log(f"[done] 校验文件：{sha_path}")
            return 0
        publish(version, notes, dry_run=args.dry_run)
        return 0
    except ReleaseError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
