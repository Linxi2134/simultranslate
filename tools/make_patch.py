"""生成同传小译的增量更新包（只含变更 / 新增文件）及 ``.sha256`` 校验文件。

用法示例::

    python tools/make_patch.py \
        --from-zip dist/SimulTranslate-v1.9.0-win64.zip \
        --build-dir dist/SimulTranslate \
        --from-version 1.9.0 \
        --to-version 1.10.0

默认输出 ``dist/SimulTranslate-v1.10.0-from-v1.9.0-patch.zip`` 及其
``.sha256``。``--to-version`` 未给时读取 ``app.config.VERSION``。

补丁 zip 的顶层是 ``SimulTranslate/``，只包含相对旧完整包新增或哈希变化的
文件（即使 exe 本身没变也强制包含 ``SimulTranslate.exe``），根目录另有
``patch-manifest.json``（列出 ``files`` 与应从旧安装删除的 ``deletions``）。
解压覆盖 / 删除由客户端替换脚本完成，本工具不修改现有构建。

本脚本不依赖 ``tools.release``，可单独运行。旧包不存在、损坏、缺少
``SimulTranslate/SimulTranslate.exe`` 或参数非法时会打印中文错误并退出 1。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import config as app_config  # noqa: E402
from app.update_patch import (  # noqa: E402
    PATCH_APP_DIRNAME,
    PATCH_EXE_REL,
    PATCH_MANIFEST_NAME,
    PATCH_MANIFEST_SCHEMA,
    PatchError,
    PatchManifest,
    normalize_version,
    validate_relative_path,
)

BUILD_DIR = ROOT / "dist" / "SimulTranslate"
DIST_DIR = ROOT / "dist"
_VERSION_RE = re.compile(r"^[0-9][0-9A-Za-z.+_-]*$")
_ZIP_COMPRESSLEVEL = 6

__all__ = ["PatchToolError", "PatchResult", "build_patch_plan", "make_patch", "main"]


class PatchToolError(ValueError):
    """生成补丁时的参数 / 输入包错误，CLI 会转成中文报错并返回 1。"""


@dataclass(frozen=True)
class PatchResult:
    """一次补丁规划 / 生成的结果。"""

    out: Path
    sha_path: Path
    manifest: PatchManifest
    changed: tuple[str, ...]
    deleted: tuple[str, ...]
    changed_bytes: int
    total_new_bytes: int
    zip_size: int
    old_zip_size: int | None
    dry_run: bool


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sha256_stream(stream) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _clean_version(raw: object, label: str) -> str:
    text = normalize_version(raw)
    if not text or not _VERSION_RE.fullmatch(text):
        raise PatchToolError(f"{label} 版本号无效：{raw!r}（示例：1.9.0 或 1.10.0-beta.1）")
    return text


def _scan_build_tree(root: Path, label: str) -> tuple[dict[str, tuple[str, int]], dict[str, int]]:
    """扫描构建根目录，返回 ``{相对路径: (sha256, 字节数)}`` 与 ``{相对路径: 字节数}``。"""
    root = Path(root)
    if not root.is_dir():
        raise PatchToolError(f"{label}不存在或不是目录：{root}")
    files: dict[str, tuple[str, int]] = {}
    sizes: dict[str, int] = {}
    seen_keys: set[str] = set()
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for filename in sorted(filenames):
                full = Path(dirpath) / filename
                rel = full.relative_to(root).as_posix()
                try:
                    validate_relative_path(rel)
                except PatchError as exc:
                    raise PatchToolError(f"{label}含不支持的路径 {rel!r}：{exc}") from exc
                key = rel.casefold()
                if key in seen_keys:
                    raise PatchToolError(f"{label}含仅大小写不同的重复路径：{rel}")
                seen_keys.add(key)
                digest = _sha256_file(full)
                files[rel] = (digest, full.stat().st_size)
                sizes[rel] = full.stat().st_size
    except PatchToolError:
        raise
    except OSError as exc:
        raise PatchToolError(f"无法读取{label}：{exc}") from exc
    if not files:
        raise PatchToolError(f"{label}是空的，无法生成补丁：{root}")
    if PATCH_EXE_REL.casefold() not in {key.casefold() for key in files}:
        raise PatchToolError(f"{label}缺少 {PATCH_EXE_REL}：{root}")
    return files, sizes


def _read_old_zip(zip_path: Path) -> tuple[dict[str, tuple[str, int]], dict[str, int], int]:
    """读取旧完整包，返回文件哈希 / 大小映射及旧 zip 本身的字节数。"""
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise PatchToolError(f"旧版本完整包不存在或不是文件：{zip_path}")
    files: dict[str, tuple[str, int]] = {}
    sizes: dict[str, int] = {}
    seen_keys: set[str] = set()
    prefix = PATCH_APP_DIRNAME + "/"
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                name = info.filename
                if info.is_dir() or name.endswith("/"):
                    continue
                if name == PATCH_MANIFEST_NAME:
                    # 旧包理论上不带根清单；即使带了也不是应用文件，不参与比较 / 删除
                    continue
                if not name.startswith(prefix):
                    raise PatchToolError(f"旧版本完整包含无效顶层条目（应以 {prefix} 开头）：{name}")
                rel = name[len(prefix):]
                try:
                    validate_relative_path(rel)
                except PatchError as exc:
                    raise PatchToolError(f"旧版本完整包含不安全路径 {name!r}：{exc}") from exc
                key = rel.casefold()
                if key in seen_keys:
                    raise PatchToolError(f"旧版本完整包含重复文件（不区分大小写）：{name}")
                seen_keys.add(key)
                with zf.open(info) as stream:
                    digest = _sha256_stream(stream)
                size = int(info.file_size)
                files[rel] = (digest, size)
                sizes[rel] = size
    except PatchToolError:
        raise
    except Exception as exc:  # noqa: BLE001 - zip 损坏 / 加密 / CRC 等统一转中文错误
        raise PatchToolError(f"旧版本完整包无效或已损坏：{zip_path}（{exc}）") from exc
    if not files:
        raise PatchToolError(f"旧版本完整包是空的：{zip_path}")
    if PATCH_EXE_REL.casefold() not in {key.casefold() for key in files}:
        raise PatchToolError(
            f"旧版本完整包中找不到 {prefix}{PATCH_EXE_REL}：{zip_path}"
        )
    return files, sizes, zip_path.stat().st_size


def _normalize_old_files(old_files: dict[str, str]) -> dict[str, tuple[str, str]]:
    if not isinstance(old_files, dict) or not old_files:
        raise PatchToolError("旧版本文件清单必须是非空字典（相对路径 -> sha256）")
    normalized: dict[str, tuple[str, str]] = {}
    for raw_path, digest in old_files.items():
        try:
            path = validate_relative_path(raw_path)
        except PatchError as exc:
            raise PatchToolError(str(exc)) from exc
        if not isinstance(digest, str) or not digest:
            raise PatchToolError(f"旧版本文件的 sha256 无效：{path}")
        key = path.casefold()
        if key in normalized:
            raise PatchToolError(f"旧版本文件清单含仅大小写不同的重复路径：{path}")
        normalized[key] = (path, digest.lower())
    if PATCH_EXE_REL.casefold() not in normalized:
        raise PatchToolError(f"旧版本文件清单缺少 {PATCH_EXE_REL}")
    return normalized


def _plan(
    old_files: dict[str, tuple[str, str]],
    new_files: dict[str, tuple[str, int]],
    *,
    allow_empty: bool,
) -> tuple[list[str], list[str], dict[str, int], int, int]:
    """计算 changed / deletions；返回同时带各文件大小，供统计与写出使用。"""
    new_by_key = {path.casefold(): (path, sha, size) for path, (sha, size) in new_files.items()}
    changed: list[str] = []
    for key, (path, sha, _size) in new_by_key.items():
        old = old_files.get(key)
        if old is None or old[1] != sha.lower():
            changed.append(path)
    deleted = sorted(old_path for key, (old_path, _old_sha) in old_files.items() if key not in new_by_key)
    changed.sort()
    if not changed and not deleted and not allow_empty:
        raise PatchToolError(
            "新旧构建没有差异；如确需生成仅含强制 SimulTranslate.exe 的补丁，请加 --allow-empty"
        )
    exe_path = new_by_key[PATCH_EXE_REL.casefold()][0]
    files = sorted(set(changed) | {exe_path})
    new_sizes = {path: size for path, (_sha, size) in new_files.items()}
    changed_bytes = sum(new_sizes[path] for path in files)
    total_new_bytes = sum(new_sizes.values())
    return files, deleted, new_sizes, changed_bytes, total_new_bytes


def build_patch_plan(old_files: dict[str, str], new_root: Path) -> tuple[list[str], list[str]]:
    """比较旧文件哈希映射与新构建目录，返回 ``(changed, deleted)``。

    ``old_files`` 的键是相对旧构建根（``SimulTranslate/`` 内）的正斜杠路径，
    值是 sha256。``changed`` 按哈希比较（缺失或不同），始终强制包含 exe；
    ``deleted`` 是旧有而新构建没有的路径（均不区分大小写比较，避免 Windows
    上仅大小写重命名被误删）。两者都排序，路径均使用新 / 旧实际大小写。
    """
    old = _normalize_old_files(old_files)
    new_files, _sizes = _scan_build_tree(Path(new_root), "新构建目录")
    changed, deleted, _sizes_map, _changed_bytes, _total = _plan(
        old, new_files, allow_empty=True
    )
    return changed, deleted


def _manifest_bytes(manifest: PatchManifest) -> bytes:
    return (json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _format_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.2f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


def _print_plan(
    *,
    changed: list[str],
    deleted: list[str],
    changed_bytes: int,
    total_new_bytes: int,
    zip_size: int | None,
    old_zip_size: int | None,
    out: Path,
    sha_path: Path,
    dry_run: bool,
) -> None:
    print(f"[plan] 变更/新增 {len(changed)} 个文件，删除 {len(deleted)} 个文件")
    if changed:
        print(f"[plan] 变更文件：{', '.join(changed[:8])}" + (" …" if len(changed) > 8 else ""))
    if deleted:
        print(f"[plan] 待删除文件：{', '.join(deleted[:8])}" + (" …" if len(deleted) > 8 else ""))
    print(
        f"[size] 变更内容（未压缩）{_format_size(changed_bytes)}；"
        f"新构建（未压缩）{_format_size(total_new_bytes)}"
    )
    if dry_run or zip_size is None:
        print(f"[dry-run] 未写入补丁包：{out}")
        print(f"[dry-run] 未写入校验文件：{sha_path}")
        return
    print(f"[zip] 已写入 {out}（{_format_size(zip_size)}）")
    print(f"[sha256] 已写入 {sha_path}（{out.name}）")
    if old_zip_size and old_zip_size > 0:
        ratio = (1 - zip_size / old_zip_size) * 100
        if ratio >= 0:
            print(
                f"[size] 补丁 zip {_format_size(zip_size)}，旧完整包 "
                f"{_format_size(old_zip_size)}，体积较旧完整包减少 {ratio:.1f}%"
            )
        else:
            print(
                f"[size] 补丁 zip {_format_size(zip_size)}，旧完整包 "
                f"{_format_size(old_zip_size)}，体积较旧完整包增加 {-ratio:.1f}%"
            )
    else:
        print(f"[size] 补丁 zip {_format_size(zip_size)}；未提供旧完整包 zip，无法比较压缩后大小")


def make_patch(
    *,
    from_zip: Path | str | None = None,
    from_dir: Path | str | None = None,
    build_dir: Path | str | None = None,
    from_version: str,
    to_version: str | None = None,
    out: Path | str | None = None,
    allow_empty: bool = False,
    dry_run: bool = False,
) -> PatchResult:
    """生成增量补丁并写出 ``.sha256``；``dry_run=True`` 时只规划和打印。"""
    if bool(from_zip) == bool(from_dir):
        raise PatchToolError("必须且只能指定 --from-zip 或 --from-dir 之一")
    from_v = _clean_version(from_version, "来源")
    to_v = _clean_version(
        app_config.VERSION if to_version is None else to_version,
        "目标",
    )
    build_dir = BUILD_DIR if build_dir is None else Path(build_dir)
    old_zip_size: int | None = None
    if from_zip:
        old_raw, _old_sizes, old_zip_size = _read_old_zip(Path(from_zip))
    else:
        from_path = Path(from_dir)  # type: ignore[arg-type]
        if not from_path.exists():
            raise PatchToolError(f"旧版本构建目录不存在：{from_path}")
        old_raw, _old_sizes = _scan_build_tree(from_path, "旧版本构建目录")
    # 统一成 {casefold(path): (旧实际路径, sha256)}；_plan 只比较哈希
    old_files = {path.casefold(): (path, sha) for path, (sha, _size) in old_raw.items()}
    new_files, _new_sizes = _scan_build_tree(build_dir, "新构建目录")
    files, deleted, sizes, changed_bytes, total_new_bytes = _plan(
        old_files, new_files, allow_empty=allow_empty
    )
    out_path = (
        Path(out)
        if out is not None
        else DIST_DIR / f"SimulTranslate-v{to_v}-from-v{from_v}-patch.zip"
    )
    sha_path = out_path.with_name(out_path.name + ".sha256")
    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    manifest = PatchManifest(
        schema=PATCH_MANIFEST_SCHEMA,
        from_version=from_v,
        to_version=to_v,
        files=tuple(files),
        deletions=tuple(deleted),
        created_at=created_at,
        stats={
            "changed_files": len(files),
            "deleted_files": len(deleted),
            "changed_bytes": changed_bytes,
            "total_new_bytes": total_new_bytes,
        },
    )
    if dry_run:
        _print_plan(
            changed=files,
            deleted=deleted,
            changed_bytes=changed_bytes,
            total_new_bytes=total_new_bytes,
            zip_size=None,
            old_zip_size=old_zip_size,
            out=out_path,
            sha_path=sha_path,
            dry_run=True,
        )
        return PatchResult(
            out=out_path,
            sha_path=sha_path,
            manifest=manifest,
            changed=tuple(files),
            deleted=tuple(deleted),
            changed_bytes=changed_bytes,
            total_new_bytes=total_new_bytes,
            zip_size=0,
            old_zip_size=old_zip_size,
            dry_run=True,
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = out_path.with_name(f"{out_path.name}.{os.getpid()}.tmp")
    entries: dict[str, tuple[str, object]] = {}
    for rel in files:
        entries[f"{PATCH_APP_DIRNAME}/{rel}"] = ("file", build_dir / rel)
    entries[PATCH_MANIFEST_NAME] = ("bytes", _manifest_bytes(manifest))
    try:
        with zipfile.ZipFile(
            temp_path, "w", zipfile.ZIP_DEFLATED, compresslevel=_ZIP_COMPRESSLEVEL
        ) as zf:
            # 全局按 zip 条目名排序：SimulTranslate/... 在前，根 patch-manifest.json 在后
            for arcname in sorted(entries):
                kind, payload = entries[arcname]
                if kind == "file":
                    zf.write(payload, arcname)  # type: ignore[arg-type]
                else:
                    zf.writestr(arcname, payload)  # type: ignore[arg-type]
        os.replace(temp_path, out_path)
        digest = _sha256_file(out_path)
        sha_path.write_bytes(f"{digest}  {out_path.name}\n".encode("ascii"))
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    zip_size = out_path.stat().st_size
    _print_plan(
        changed=files,
        deleted=deleted,
        changed_bytes=changed_bytes,
        total_new_bytes=total_new_bytes,
        zip_size=zip_size,
        old_zip_size=old_zip_size,
        out=out_path,
        sha_path=sha_path,
        dry_run=False,
    )
    return PatchResult(
        out=out_path,
        sha_path=sha_path,
        manifest=manifest,
        changed=tuple(files),
        deleted=tuple(deleted),
        changed_bytes=changed_bytes,
        total_new_bytes=total_new_bytes,
        zip_size=zip_size,
        old_zip_size=old_zip_size,
        dry_run=False,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="生成同传小译增量更新包：仅含变更 / 新增文件，并写 patch-manifest.json 与 .sha256"
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-zip", type=Path, help="旧版本完整发布 zip（含 SimulTranslate/ 顶层树）")
    source.add_argument("--from-dir", type=Path, help="旧版本构建根目录（直接包含 SimulTranslate.exe）")
    parser.add_argument(
        "--build-dir",
        type=Path,
        default=BUILD_DIR,
        help=f"新版本构建根目录（默认 {BUILD_DIR}）",
    )
    parser.add_argument("--from-version", required=True, help="旧版本号，如 1.9.0")
    parser.add_argument("--to-version", default=None, help="目标版本号（默认 app.config.VERSION）")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="补丁 zip 输出路径（默认 dist/SimulTranslate-v{TO}-from-v{FROM}-patch.zip）",
    )
    parser.add_argument(
        "--allow-empty",
        action="store_true",
        help="没有实际差异时也允许生成（仍只强制包含 SimulTranslate.exe）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只打印计划，不写任何文件")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        make_patch(
            from_zip=args.from_zip,
            from_dir=args.from_dir,
            build_dir=args.build_dir,
            from_version=args.from_version,
            to_version=args.to_version,
            out=args.out,
            allow_empty=args.allow_empty,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # noqa: BLE001 - CLI 统一打印中文错误并返回 1
        print(f"[错误] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
