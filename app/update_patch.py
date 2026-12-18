"""增量更新包的纯辅助函数：清单校验、解压树校验与删除列表写出。

本模块不发起网络请求、不启动替换脚本，便于单元测试，也避免与
``app.update`` 形成循环导入。清单格式（UTF-8 JSON）::

    {
      "schema": 1,
      "from_version": "1.9.0",
      "to_version": "1.10.0",
      "files": ["SimulTranslate.exe", "_internal/app/update.pyc"],
      "deletions": ["_internal/old_module.pyc"],
      "created_at": "2026-12-18T12:00:00+00:00",
      "stats": {"changed_files": 2, "deleted_files": 1}
    }

``files`` / ``deletions`` 中的路径都相对于解压后的 ``SimulTranslate/`` 根目录，
只允许正斜杠分隔的安全相对路径。增量包必须带 ``SimulTranslate/SimulTranslate.exe``。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

PATCH_MANIFEST_NAME = "patch-manifest.json"
PATCH_MANIFEST_SCHEMA = 1
PATCH_APP_DIRNAME = "SimulTranslate"
PATCH_EXE_REL = "SimulTranslate.exe"

__all__ = [
    "PATCH_APP_DIRNAME",
    "PATCH_EXE_REL",
    "PATCH_MANIFEST_NAME",
    "PATCH_MANIFEST_SCHEMA",
    "PatchError",
    "PatchManifest",
    "normalize_version",
    "read_patch_manifest",
    "validate_extracted_patch",
    "validate_patch_manifest",
    "validate_patch_tree",
    "validate_relative_path",
    "write_delete_list",
]


class PatchError(ValueError):
    """增量补丁或其清单无效；客户端捕获后会回退到完整安装包。"""


@dataclass(frozen=True)
class PatchManifest:
    """已校验的 ``patch-manifest.json``。"""

    schema: int
    from_version: str
    to_version: str
    files: tuple[str, ...]
    deletions: tuple[str, ...]
    created_at: str = ""
    stats: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        result: dict = {
            "schema": self.schema,
            "from_version": self.from_version,
            "to_version": self.to_version,
            "files": list(self.files),
            "deletions": list(self.deletions),
            "created_at": self.created_at,
        }
        if self.stats:
            result["stats"] = dict(self.stats)
        return result


def normalize_version(value: object) -> str:
    """去掉首尾空白与可选的单个前导 ``v`` / ``V``，不做数值等价转换。"""
    text = str(value or "").strip()
    return text[1:] if text[:1] in ("v", "V") else text


_INVALID_PATH_CHARS = frozenset('<>:"|?*\\')


def validate_relative_path(value: object) -> str:
    """校验清单 / 删除列表路径，返回原路径。

    只接受正斜杠分隔的相对路径：拒绝空路径、绝对路径、``.`` / ``..`` 段、
    反斜杠、盘符 / 冒号、Windows 保留字符及控制字符。Windows 会忽略段尾的
    空格或点，因此这类名字也拒绝，避免清单路径与实际落盘路径不一致。
    """
    if not isinstance(value, str) or not value:
        raise PatchError("补丁文件路径必须是非空字符串")
    if value != value.strip():
        raise PatchError(f"补丁文件路径不能有首尾空白：{value!r}")
    if any(ord(ch) < 32 or ch in _INVALID_PATH_CHARS for ch in value):
        raise PatchError(f"补丁文件路径含非法字符：{value!r}")
    if value.startswith("/"):
        raise PatchError(f"补丁文件路径必须是相对路径：{value!r}")
    for part in value.split("/"):
        if part in ("", ".", ".."):
            raise PatchError(f"补丁文件路径含非法片段：{value!r}")
        if part != part.rstrip(" ."):
            raise PatchError(f"补丁文件路径的片段不能以点或空格结尾：{value!r}")
    return value


def _validate_path_list(raw: object, field_name: str) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise PatchError(f"补丁清单字段 {field_name} 必须是列表")
    result: list[str] = []
    seen: set[str] = set()
    for item in raw:
        path = validate_relative_path(item)
        key = path.casefold()
        if key in seen:
            raise PatchError(f"补丁清单字段 {field_name} 含重复路径（不区分大小写）：{path}")
        seen.add(key)
        result.append(path)
    return tuple(result)


def validate_patch_manifest(data: object) -> PatchManifest:
    """校验清单的结构、schema=1、版本字段、安全路径及 exe 强制项。"""
    if not isinstance(data, dict):
        raise PatchError("补丁清单必须是 JSON 对象")
    schema = data.get("schema")
    if type(schema) is not int or schema != PATCH_MANIFEST_SCHEMA:
        raise PatchError(
            f"不支持的补丁清单 schema：{schema!r}（当前只支持 {PATCH_MANIFEST_SCHEMA}）"
        )
    raw_from = data.get("from_version")
    raw_to = data.get("to_version")
    if not isinstance(raw_from, str) or not normalize_version(raw_from):
        raise PatchError("补丁清单缺少有效的 from_version")
    if not isinstance(raw_to, str) or not normalize_version(raw_to):
        raise PatchError("补丁清单缺少有效的 to_version")
    created_at = data.get("created_at")
    if not isinstance(created_at, str) or not created_at.strip():
        raise PatchError("补丁清单缺少 created_at")
    files = _validate_path_list(data.get("files"), "files")
    deletions = _validate_path_list(data.get("deletions"), "deletions")
    file_keys = {path.casefold() for path in files}
    deletion_keys = {path.casefold() for path in deletions}
    if PATCH_EXE_REL.casefold() not in file_keys:
        raise PatchError("补丁清单的 files 必须包含强制更新的 SimulTranslate.exe")
    overlap = sorted(file_keys & deletion_keys)
    if overlap:
        raise PatchError(f"补丁清单的 files 与 deletions 冲突：{overlap[0]}")
    stats = data.get("stats", {})
    if not isinstance(stats, dict):
        raise PatchError("补丁清单字段 stats 必须是对象")
    return PatchManifest(
        schema=schema,
        from_version=normalize_version(raw_from),
        to_version=normalize_version(raw_to),
        files=files,
        deletions=deletions,
        created_at=created_at.strip(),
        stats=dict(stats),
    )


def read_patch_manifest(archive_root: Path) -> PatchManifest:
    """读取并校验 ``archive_root/patch-manifest.json``（archive_root 为解压根）。"""
    manifest_path = Path(archive_root) / PATCH_MANIFEST_NAME
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise PatchError(f"无法读取有效的 {PATCH_MANIFEST_NAME}：{exc}") from exc
    return validate_patch_manifest(raw)


def validate_patch_tree(archive_root: Path, manifest: PatchManifest) -> Path:
    """确认解压树只含清单声明的内容，返回 ``archive_root/SimulTranslate``。

    补丁包允许的顶层条目只有 ``SimulTranslate/`` 与 ``patch-manifest.json``。
    实际文件集合必须与 ``manifest.files`` 完全一致（路径比较不区分大小写），
    防止多带未声明文件或漏掉声明文件。
    """
    archive_root = Path(archive_root)
    if not archive_root.is_dir():
        raise PatchError(f"补丁解压目录不存在：{archive_root}")
    actual_root_entries = {entry.name.casefold() for entry in archive_root.iterdir()}
    allowed_root_entries = {
        PATCH_APP_DIRNAME.casefold(),
        PATCH_MANIFEST_NAME.casefold(),
    }
    if actual_root_entries != allowed_root_entries:
        extra = sorted(actual_root_entries - allowed_root_entries)
        missing = sorted(allowed_root_entries - actual_root_entries)
        raise PatchError(
            "补丁包顶层内容不符合格式要求"
            + (f"，多出：{extra}" if extra else "")
            + (f"，缺少：{missing}" if missing else "")
        )
    app_root = archive_root / PATCH_APP_DIRNAME
    if not app_root.is_dir():
        raise PatchError(f"补丁包缺少 {PATCH_APP_DIRNAME}/ 目录")
    if not (app_root / PATCH_EXE_REL).is_file():
        raise PatchError(f"补丁包缺少 {PATCH_APP_DIRNAME}/{PATCH_EXE_REL}")
    actual: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(app_root):
        dirnames.sort()
        for filename in sorted(filenames):
            full = Path(dirpath) / filename
            rel = full.relative_to(app_root).as_posix()
            key = rel.casefold()
            if key in actual:
                raise PatchError(f"补丁解压树含有仅大小写不同的重复路径：{rel}")
            actual[key] = rel
    declared = {path.casefold(): path for path in manifest.files}
    undeclared = sorted(actual[key] for key in actual.keys() - declared.keys())
    absent = sorted(declared[key] for key in declared.keys() - actual.keys())
    if undeclared or absent:
        raise PatchError(
            "补丁包内容与清单不一致"
            + (f"，未声明文件：{undeclared[:3]}" if undeclared else "")
            + (f"，缺少清单文件：{absent[:3]}" if absent else "")
        )
    return app_root


def validate_extracted_patch(
    archive_root: Path,
    *,
    current_version: str,
    target_version: str,
) -> tuple[Path, PatchManifest]:
    """校验解压后的补丁：版本匹配、清单合法、树内容与清单一致。

    返回 ``(待覆盖的 SimulTranslate 目录, 清单)``。任何不匹配抛 :class:`PatchError`。
    """
    manifest = read_patch_manifest(Path(archive_root))
    if normalize_version(manifest.from_version) != normalize_version(current_version):
        raise PatchError(
            f"补丁来源版本不匹配：补丁来自 {manifest.from_version}，当前为 {current_version}"
        )
    if normalize_version(manifest.to_version) != normalize_version(target_version):
        raise PatchError(
            f"补丁目标版本不匹配：补丁目标为 {manifest.to_version}，期望 {target_version}"
        )
    app_root = validate_patch_tree(Path(archive_root), manifest)
    return app_root, manifest


def write_delete_list(path: Path, deletions: Iterable[str]) -> Path:
    """写出供替换脚本 ``for /f`` + ``del`` 使用的删除列表，返回路径。

    清单中的路径仍是正斜杠；写列表时转为 Windows 反斜杠，因为 ``cmd`` 的
    ``del`` 会把路径里的 ``/`` 当作参数分隔（即使整条路径在双引号内），而
    ``if exist`` 却接受正斜杠，直接透传会出现“文件存在但删不掉”。文件为
    UTF-8、LF 换行，路径顺序与传入顺序一致。
    """
    validated: list[str] = []
    seen: set[str] = set()
    for item in deletions:
        rel = validate_relative_path(item)
        key = rel.casefold()
        if key in seen:
            raise PatchError(f"删除列表含重复路径（不区分大小写）：{rel}")
        seen.add(key)
        validated.append(rel.replace("/", "\\"))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(rel + "\n" for rel in validated)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return path
