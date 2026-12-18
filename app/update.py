"""客户端自动更新：检查 GitHub Releases、下载、校验并生成替换脚本。

设计目标
--------
- **只更新打包后的 EXE**（PyInstaller onedir）。源码运行时只提示新版本，不尝试
  替换文件，避免破坏开发环境。
- 检查走 GitHub Releases 的列表接口（``/releases?per_page=20``），只认资产名以
  ``-win64.zip`` 结尾的发布包。默认 ``stable`` 通道忽略预发布与草稿；``beta``
  通道也接受 prerelease，并在所有非草稿发布中按版本号选最高者。
- 下载只接受 GitHub 官方域名的 HTTPS 地址，解压时拒绝 ``..`` / 绝对路径，
  防止 zip slip。
- 发布方可选地附带 ``<zip 文件名>.sha256`` 校验资产：存在时下载 zip 后自动比对
  SHA-256，不一致则删除已下载的文件并报错；没有该资产时保持旧行为（不校验）。
- 可选地复用已经完整下载且 SHA-256 校验一致的安装包（``download_asset`` 的
  ``reuse_verified`` / ``install_update`` 的 ``download_cache_dir``），重试时
  不必重新下载整包。这只是“整包复用”，不是二进制差分更新。
- 替换由临时 ``.bat`` 完成：它等待 ``SimulTranslate.exe`` 退出后 robocopy 覆盖，
  再重新启动程序；路径经环境变量传入（脚本本身保持纯 ASCII），模型目录
  （%LOCALAPPDATA%）不受影响。
- 检查结果缓存 6 小时（可在界面手动强制刷新），避免触发 GitHub 未认证 API 限流；
  缓存记录带通道名，``stable`` / ``beta`` 互不串用。

对外接口::

    info = check_for_update()
    if info:
        prepare_and_launch_update(info, progress=print)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from app.config import CONFIG_DIR, VERSION

GITHUB_REPO = "Linxi2134/simultranslate"
GITHUB_API_BASE = f"https://api.github.com/repos/{GITHUB_REPO}"
#: Release 列表接口：stable / beta 都从这里取候选，再按通道与版本号筛选
API_RELEASES = os.environ.get(
    "SIMULTRANS_UPDATE_API",
    f"{GITHUB_API_BASE}/releases?per_page=20",
)
#: 旧名保留（旧版本指向 ``/releases/latest``）；现在与 :data:`API_RELEASES` 相同
API_LATEST = API_RELEASES
CACHE_PATH = CONFIG_DIR / "update.json"
CACHE_TTL_S = 6 * 3600
USER_AGENT = f"SimulTranslate/{VERSION} (+https://github.com/{GITHUB_REPO})"
#: 更新通道：stable = 仅正式版；beta = 也接受预发布版
CHANNELS = ("stable", "beta")
DEFAULT_CHANNEL = "stable"

__all__ = [
    "ReleaseInfo",
    "check_for_update",
    "download_asset",
    "extract_zip",
    "install_update",
    "is_frozen",
    "is_newer",
    "normalize_channel",
    "parse_version",
    "version_key",
    "write_updater_batch",
]


@dataclass(frozen=True)
class ReleaseInfo:
    version: str        # 去掉 v 的版本号，如 1.3.0
    tag: str            # 原始 tag，如 v1.3.0
    name: str
    notes: str
    asset_name: str
    asset_url: str
    asset_size: int
    published_at: str = ""
    #: 同一 Release 里 ``<asset_name>.sha256`` 伴随资产的下载地址；没有则为空串
    sha256_url: str = ""
    #: 可选的期望 SHA-256（64 位十六进制）；为空表示由 ``sha256_url`` 或旧行为决定
    sha256: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------
# 版本 / 平台
# --------------------------------------------------------------------------
def parse_version(text: str) -> tuple[int, int, int]:
    """把 ``v1.3.0`` / ``1.3.0`` / ``1.3`` 解析成可比较的数值元组。

    只取前三段数字主版本（``1.9.0-beta.1`` → ``(1, 9, 0)``）；包含预发布
    后缀的完整排序请用 :func:`version_key`。
    """
    m = re.search(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?", text or "")
    if not m:
        return (0, 0, 0)
    return tuple(int(x or 0) for x in m.groups())  # type: ignore[return-value]


#: 版本号（含可选 ``-prerelease`` 后缀）；``+build`` 元数据不参与排序
_VERSION_KEY_RE = re.compile(
    r"[vV]?\s*(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z]+(?:[.\-][0-9A-Za-z]+)*))?"
)


def version_key(text: str) -> tuple[int, int, int, int, tuple[tuple[int, int, str], ...]]:
    """把版本号转成按语义化版本规则可排序的键（``1.9.0-beta.1 < 1.9.0``）。

    - 前三段数字为主版本；
    - 第四项：正式版为 1，带 ``-`` 预发布后缀的为 0（同主版本时正式版更高）；
    - 第五项：预发布标识符逐段比较，纯数字段按数值比较（``beta.2 < beta.10``），
      数字段低于字母段；
    - 无法解析的字符串当作 ``0.0.0`` 正式版，不抛异常。
    """
    m = _VERSION_KEY_RE.search(str(text or ""))
    if not m:
        return (0, 0, 0, 1, ())
    major, minor, patch = (int(x or 0) for x in m.group(1, 2, 3))
    pre = m.group(4) or ""
    if not pre:
        return (major, minor, patch, 1, ())
    parts: list[tuple[int, int, str]] = []
    for part in pre.split("."):
        if part.isdigit():
            parts.append((0, int(part), ""))
        else:
            parts.append((1, 0, part))
    return (major, minor, patch, 0, tuple(parts))


def is_newer(remote: str, current: str = VERSION) -> bool:
    """``remote`` 是否比 ``current`` 新（按 :func:`version_key`，含预发布规则）。"""
    return version_key(remote) > version_key(current)


def normalize_channel(channel: str | None) -> str:
    """规范化更新通道：只认 ``beta``（忽略大小写与首尾空白），其余一律 ``stable``。"""
    return "beta" if str(channel or "").strip().lower() == "beta" else DEFAULT_CHANNEL


def is_frozen() -> bool:
    """是否是 PyInstaller 打包后的程序。"""
    return bool(getattr(sys, "frozen", False))


# --------------------------------------------------------------------------
# 检查更新
# --------------------------------------------------------------------------
def _get_json(url: str, timeout: float) -> object:
    """GET 一个 JSON 接口；``/releases`` 返回数组，旧的单 Release 接口返回对象。"""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _pick_asset(release: dict) -> tuple[str, str, int] | None:
    """从发布资产里挑 Windows 完整包，返回 (name, url, size)。"""
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        low = name.lower()
        if not low.endswith("-win64.zip"):
            continue
        if not low.startswith("simultranslate-"):
            continue
        if not url.startswith(("https://", "http://")):
            continue
        return name, url, int(asset.get("size") or 0)
    return None


def _find_sha256_asset(release: dict, asset_name: str) -> str:
    """在同一个 Release 里找 ``<asset_name>.sha256`` 伴随资产，返回其下载地址。

    名称比较不区分大小写；没有、地址不是 http(s) 时返回空串（视为未提供校验）。
    这里只记录地址，不下载校验文件。
    """
    target = f"{asset_name}.sha256".lower()
    for asset in release.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if name.lower() == target and url.startswith(("https://", "http://")):
            return url
    return ""


def _release_from_dict(data: dict) -> ReleaseInfo | None:
    if not data:
        return None
    try:
        return ReleaseInfo(
            version=str(data["version"]),
            tag=str(data["tag"]),
            name=str(data.get("name") or data.get("tag") or ""),
            notes=str(data.get("notes") or ""),
            asset_name=str(data["asset_name"]),
            asset_url=str(data["asset_url"]),
            asset_size=int(data.get("asset_size") or 0),
            published_at=str(data.get("published_at") or ""),
            sha256_url=str(data.get("sha256_url") or ""),
            sha256=str(data.get("sha256") or ""),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _read_cache(cache_path: Path) -> tuple[float, ReleaseInfo | None, str] | None:
    """读取缓存，返回 ``(checked_at, release, channel)``；损坏或旧格式按未缓存 / stable 处理。"""
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        # 旧版本写的缓存没有 channel 字段：视为 stable，beta 查询会当作未命中重新请求
        channel = normalize_channel(data.get("channel") or DEFAULT_CHANNEL)
        return (
            float(data.get("checked_at", 0)),
            _release_from_dict(data.get("release") or {}),
            channel,
        )
    except Exception:  # noqa: BLE001 - 缓存损坏按未缓存处理
        return None


def _write_cache(cache_path: Path, info: ReleaseInfo | None, channel: str) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "checked_at": time.time(),
            "channel": normalize_channel(channel),
            "release": info.to_dict() if info else None,
        }
        cache_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001 - 缓存写失败不影响更新流程
        pass


def _release_candidates(payload: object) -> list[dict]:
    """把接口返回值统一成候选 Release 列表。

    默认的 ``/releases`` 接口返回数组；为兼容旧配置（``SIMULTRANS_UPDATE_API``
    指向 ``/releases/latest``）或测试夹具，单个 Release 对象也接受。其它形状
    （例如 GitHub 的错误对象）返回空列表。
    """
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict) and ("tag_name" in payload or "assets" in payload):
        return [payload]
    return []


def _select_release(
    payload: object, current_version: str, channel: str
) -> tuple[dict, tuple[str, str, int]] | None:
    """按通道从接口返回值里挑出比当前版本新的最高版本 Release 和它的 Windows 安装包。

    - 所有通道都跳过 ``draft``；
    - ``stable`` 跳过 ``prerelease``；``beta`` 也接受 prerelease；
    - 必须有可用的 ``-win64.zip`` 资产；按 :func:`version_key` 取最高版本，
      不依赖接口返回顺序；与当前版本相同或更旧的忽略。
    """
    allow_prerelease = normalize_channel(channel) == "beta"
    best: tuple[tuple, dict, tuple[str, str, int]] | None = None
    for release in _release_candidates(payload):
        if release.get("draft"):
            continue
        if not allow_prerelease and release.get("prerelease"):
            continue
        tag = str(release.get("tag_name") or "")
        remote = tag.lstrip("vV")
        if not remote or not is_newer(remote, current_version):
            continue
        asset = _pick_asset(release)
        if asset is None:
            continue
        key = version_key(remote)
        if best is None or key > best[0]:
            best = (key, release, asset)
    if best is None:
        return None
    return best[1], best[2]


def check_for_update(
    *,
    api_url: str = API_RELEASES,
    timeout: float = 12.0,
    use_cache: bool = True,
    cache_path: Path | None = None,
    current_version: str = VERSION,
    channel: str = DEFAULT_CHANNEL,
) -> ReleaseInfo | None:
    """返回比当前版本新的发布信息；已是最新或没有可用发布时返回 None（请求失败会抛出）。

    ``channel``：``stable``（默认）只接受 ``prerelease=False`` 的正式版，保持旧
    行为；``beta`` 也接受预发布版，并在所有非草稿发布中按版本号取最高者
    （没有预发布版时结果与 stable 相同）。未知通道值按 ``stable`` 处理。

    ``api_url`` 默认指向 ``/releases?per_page=20`` 列表接口；也兼容直接传入旧的
    ``/releases/latest`` 单对象地址。``use_cache=True`` 时 6 小时内复用同一通道
    的上次结果；缓存记录带 ``channel``，stable 与 beta 互不串用。手动检查请传
    ``False``。
    """
    channel = normalize_channel(channel)
    cache_path = cache_path or CACHE_PATH
    if use_cache:
        cached = _read_cache(cache_path)
        if (
            cached is not None
            and cached[2] == channel
            and time.time() - cached[0] < CACHE_TTL_S
        ):
            info = cached[1]
            if info is None or is_newer(info.version, current_version):
                return info
            return None

    payload = _get_json(api_url, timeout)
    picked = _select_release(payload, current_version, channel)
    if picked is None:
        _write_cache(cache_path, None, channel)
        return None
    release, asset = picked
    tag = str(release.get("tag_name") or "")
    remote = tag.lstrip("vV")
    info = ReleaseInfo(
        version=remote,
        tag=tag,
        name=str(release.get("name") or tag),
        notes=str(release.get("body") or ""),
        asset_name=asset[0],
        asset_url=asset[1],
        asset_size=asset[2],
        published_at=str(release.get("published_at") or ""),
        sha256_url=_find_sha256_asset(release, asset[0]),
    )
    _write_cache(cache_path, info, channel)
    return info


# --------------------------------------------------------------------------
# 下载 / 解压
# --------------------------------------------------------------------------
#: 允许下载更新包的 HTTPS 主机（GitHub 官方域名）
_TRUSTED_ASSET_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "codeload.github.com",
    }
)
#: 允许明文 HTTP 的回环地址（仅供本地自测服务使用）
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _check_asset_url(url: str) -> None:
    """校验更新包地址：只放行 GitHub 官方 HTTPS 主机与回环地址的明文 HTTP。"""
    parts = urllib.parse.urlsplit(url or "")
    host = (parts.hostname or "").lower()
    if parts.scheme == "https" and host in _TRUSTED_ASSET_HOSTS:
        return
    if parts.scheme == "http" and host in _LOOPBACK_HOSTS:
        return
    raise RuntimeError(f"更新包地址不受信任：{url}")


#: 64 位十六进制 SHA-256；前后不能紧贴其它十六进制字符（避免从长串里截一段）
_SHA256_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")
#: 校验文件应当只有几十字节，限制读取上限防止被塞入超大文件
_SHA256_TEXT_LIMIT = 64 * 1024


def parse_sha256_text(text: str) -> str:
    """从校验文件文本里取出第一个 64 位十六进制哈希（返回小写）。

    兼容 ``<hex>  <filename>``（sha256sum）、``<hex> *<filename>``（二进制模式）
    以及裸哈希，大小写均可；找不到合法哈希时抛 ``RuntimeError``。
    """
    m = _SHA256_RE.search(text or "")
    if not m:
        raise RuntimeError("更新包校验文件格式无效：找不到 64 位 SHA-256 哈希")
    return m.group(0).lower()


def _fetch_sha256_text(url: str, timeout: float) -> str:
    """下载校验文件的文本内容；地址校验与大小限制同更新包下载一致。"""
    _check_asset_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(_SHA256_TEXT_LIMIT + 1)
    except Exception as exc:  # noqa: BLE001 - 统一转成带中文说明的 RuntimeError
        raise RuntimeError(f"无法读取更新包校验文件：{exc}") from exc
    if len(raw) > _SHA256_TEXT_LIMIT:
        raise RuntimeError("更新包校验文件过大，已拒绝使用")
    return raw.decode("utf-8", errors="replace")


def _file_sha256(path: Path) -> str:
    """流式计算本地文件的 SHA-256（十六进制小写）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _expected_sha256(info: ReleaseInfo, timeout: float) -> list[tuple[str, str]]:
    """收集本次要比对的 (来源, 期望哈希) 列表；为空表示无需校验。"""
    expected: list[tuple[str, str]] = []
    if info.sha256:
        expected.append(("发布信息", info.sha256.strip().lower()))
    if info.sha256_url:
        text = _fetch_sha256_text(info.sha256_url, timeout)
        expected.append(("校验文件", parse_sha256_text(text)))
    return expected


def download_asset(
    info: ReleaseInfo,
    dest: Path,
    progress: Callable[[int], None] | None = None,
    timeout: float = 120.0,
    verify_sha256: bool = True,
    reuse_verified: bool = False,
) -> Path:
    """下载发布包到 ``dest``，``progress`` 收到 0~100 的整数百分比。

    地址必须是 GitHub 官方域名的 HTTPS（回环地址的明文 HTTP 仅供本地自测），
    否则直接抛 ``RuntimeError``，不会发起请求。

    ``verify_sha256=True``（默认）且发布信息带 ``sha256_url`` / 预置 ``sha256`` 时，
    下载完成后会校验 zip 的 SHA-256：先取 ``info.sha256``（如有），再下载
    ``info.sha256_url`` 指向的 ``<zip>.sha256`` 小文件并取其中第一个 64 位十六进制
    哈希。哈希文件不可读、格式无效或哈希不一致都会抛 ``RuntimeError``，并**删除**
    已下载的 ``dest``，避免损坏的包被后续流程误用（临时目录整体也会被
    :func:`install_update` 清理）。发布没有 ``.sha256`` 资产时不做任何校验，
    行为与旧版本完全一致。传 ``verify_sha256=False`` 可显式跳过校验。

    ``reuse_verified=True`` 时先看 ``dest`` 是否已存在：若本次发布带 SHA-256
    信息（预置 ``sha256`` 或 ``sha256_url``），且本地文件与全部期望哈希一致，
    则**不再下载整包**，只重新拉取小体积的 ``.sha256`` 校验文件核对，进度直接
    报 100 并返回 ``dest``。哈希不一致、没有校验信息、``verify_sha256=False``
    或文件不存在时照常下载并覆盖。默认 ``False``，行为与旧版完全一致。
    """
    _check_asset_url(info.asset_url)
    dest.parent.mkdir(parents=True, exist_ok=True)
    expected: list[tuple[str, str]] | None = None
    if (
        reuse_verified
        and verify_sha256
        and (info.sha256 or info.sha256_url)
        and dest.is_file()
    ):
        # 只重新核对小体积的校验信息；通过则复用本地整包，不再请求 asset_url
        expected = _expected_sha256(info, timeout)
        try:
            cached_hash = _file_sha256(dest)
        except OSError:
            cached_hash = ""
        if expected and all(
            _SHA256_RE.fullmatch(want) and want == cached_hash for _, want in expected
        ):
            if progress is not None:
                progress(100)
            return dest
    req = urllib.request.Request(info.asset_url, headers={"User-Agent": USER_AGENT})
    total = int(info.asset_size or 0)
    done = 0
    last_pct = -1
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as fh:
        total = total or int(resp.headers.get("Content-Length") or 0)
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            fh.write(chunk)
            done += len(chunk)
            if progress is not None and total > 0:
                pct = min(99, int(done * 100 / total))
                if pct != last_pct:
                    last_pct = pct
                    progress(pct)
    if done <= 0:
        raise RuntimeError("更新包下载为空")
    if total and done < total:
        raise RuntimeError(f"更新包下载不完整（{done}/{total} 字节）")
    if verify_sha256 and (info.sha256 or info.sha256_url):
        try:
            actual = _file_sha256(dest)
            if expected is None:
                expected = _expected_sha256(info, timeout)
            for source, want in expected:
                if not _SHA256_RE.fullmatch(want):
                    raise RuntimeError(f"更新包 SHA-256 格式无效（{source}）：{want}")
                if want != actual:
                    raise RuntimeError(
                        f"更新包 SHA-256 校验失败（{source}）：期望 {want}，实际 {actual}；"
                        "已删除下载的文件，请重试或重新下载"
                    )
        except BaseException:
            # 校验失败（或校验文件取不到）时不留 zip，防止调用方绕过检查直接解压
            try:
                dest.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    if progress is not None:
        progress(100)
    return dest


def extract_zip(zip_path: Path, dest_dir: Path) -> Path:
    """安全解压并返回包含 ``SimulTranslate.exe`` 的目录。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        bad = zf.testzip()
        if bad:
            raise RuntimeError(f"更新包损坏：{bad}")
        for name in zf.namelist():
            p = Path(name)
            if p.is_absolute() or ".." in p.parts:
                raise RuntimeError(f"更新包包含非法路径：{name}")
        zf.extractall(dest_dir)
    roots = list(dest_dir.glob("SimulTranslate/SimulTranslate.exe"))
    if not roots:
        roots = list(dest_dir.rglob("SimulTranslate.exe"))
    if not roots:
        raise RuntimeError("更新包中找不到 SimulTranslate.exe")
    return roots[0].parent


# --------------------------------------------------------------------------
# 替换脚本
# --------------------------------------------------------------------------
_UPDATER_BAT = r"""@echo off
setlocal
set "LOG=%TEMP%\SimulTranslate-update.log"
echo [%date% %time%] updater start >>"%LOG%" 2>&1
:wait
tasklist /FI "IMAGENAME eq %SIMUL_UPD_EXENAME%" 2>nul | find /I "%SIMUL_UPD_EXENAME%" >nul
if not errorlevel 1 (
  ping 127.0.0.1 -n 2 >nul
  goto wait
)
echo [%date% %time%] copying "%SIMUL_UPD_SRC%" -^> "%SIMUL_UPD_DST%" >>"%LOG%" 2>&1
robocopy "%SIMUL_UPD_SRC%" "%SIMUL_UPD_DST%" /E /NFL /NDL /NJH /NJS /R:2 /W:2 >>"%LOG%" 2>&1
set "RC=%errorlevel%"
echo [%date% %time%] robocopy exit=%RC% >>"%LOG%" 2>&1
if "%SIMUL_UPD_RELAUNCH%"=="1" (
  cd /d "%SIMUL_UPD_DST%"
  start "" "%SIMUL_UPD_EXE%"
)
rem robocopy exit code 8 or higher means the copy failed: keep the temp dir for a manual retry
rem (RC must stay unquoted here: quoted, cmd compares "16" with 8 as strings and never matches)
if %RC% GEQ 8 goto keep
if not "%SIMUL_UPD_CLEAN%"=="" rmdir /s /q "%SIMUL_UPD_CLEAN%" 2>nul
goto end
:keep
echo [%date% %time%] copy failed, keep "%SIMUL_UPD_CLEAN%" for manual retry >>"%LOG%" 2>&1
:end
del "%~f0"
"""


def write_updater_batch() -> Path:
    """把替换脚本写到临时目录。

    脚本本身是纯 ASCII；五个路径/开关由 :func:`_launch_batch` 通过环境变量
    ``SIMUL_UPD_*`` 传入，脚本里一律放在双引号内使用。
    """
    fd, name = tempfile.mkstemp(prefix="SimulTranslate-update-", suffix=".bat")
    os.close(fd)
    path = Path(name)
    path.write_text(_UPDATER_BAT, encoding="ascii", errors="replace")
    return path


def _launch_batch(
    batch: Path,
    *,
    src: Path,
    app_dir: Path,
    exe: Path,
    relaunch: bool,
    temp_root: Path,
) -> None:
    """启动替换脚本。

    命令行里只有脚本文件名（工作目录设为脚本所在目录），路径全部走子进程环境
    变量：Windows 环境块是 Unicode，中文路径无需转码，空格 / ``&`` 也不会被
    cmd 拆开。
    """
    env = os.environ.copy()
    env.update(
        {
            "SIMUL_UPD_SRC": str(src),
            "SIMUL_UPD_DST": str(app_dir),
            "SIMUL_UPD_EXE": str(exe),
            "SIMUL_UPD_RELAUNCH": "1" if relaunch else "0",
            "SIMUL_UPD_CLEAN": str(temp_root),
            "SIMUL_UPD_EXENAME": exe.name,
        }
    )
    flags = 0
    if os.name == "nt":
        # 只隐藏窗口，不用 DETACHED_PROCESS：后者在无控制台的父进程里可能让
        # cmd 直接退出，导致替换脚本从不执行。
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    subprocess.Popen(
        ["cmd.exe", "/d", "/c", batch.name],
        cwd=str(batch.parent),
        env=env,
        close_fds=True,
        creationflags=flags,
    )


def _ensure_writable(app_dir: Path) -> None:
    """Windows 上 os.access(W_OK) 对目录不可靠，用真实写文件探测。"""
    probe = app_dir / ".simul-update-write-test"
    try:
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as exc:
        raise RuntimeError(
            f"程序目录不可写：{app_dir}（请放到用户目录，或以管理员运行）"
        ) from exc


def install_update(
    info: ReleaseInfo,
    *,
    progress: Callable[[int], None] | None = None,
    relaunch: bool = True,
    app_dir: Path | None = None,
    exe_path: Path | None = None,
    download_cache_dir: Path | None = None,
) -> Path:
    """下载 + 解压 + 启动替换脚本；调用方随后应立即退出程序。

    返回启动的 bat 路径（测试可传 ``relaunch=False`` 观察文件替换）。

    默认每次把安装包下载到本次的临时目录（旧行为）。传入 ``download_cache_dir``
    时改为下载到该目录、按文件名保留安装包，并以 ``reuse_verified=True`` 调用
    :func:`download_asset`：同一版本且 SHA-256 校验一致的已下载包在重试安装时
    直接复用，不再重新下载整包；下载中断留下的半截缓存（已知安装包大小时）
    会被清理，目录里其它版本的旧安装包也会被清理。这只是整包复用，不是二进制
    差分更新，也不支持断点续传。
    """
    if not is_frozen() and app_dir is None:
        raise RuntimeError("源码运行模式不支持自动替换，请使用发布版 EXE")
    exe = Path(exe_path) if exe_path is not None else Path(sys.executable)
    app_dir = Path(app_dir) if app_dir is not None else exe.parent
    _ensure_writable(app_dir)

    temp_root = Path(tempfile.mkdtemp(prefix="SimulTranslate-update-"))
    # 资产名只取文件名部分，避免异常名称把缓存 / 临时文件写到目标目录之外
    zip_name = Path(str(info.asset_name).replace("\\", "/")).name
    if zip_name in ("", ".", ".."):
        zip_name = "SimulTranslate-update-win64.zip"
    try:
        if download_cache_dir is not None:
            cache_dir = Path(download_cache_dir)
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise RuntimeError(f"无法创建更新包缓存目录：{cache_dir}（{exc}）") from exc
            zip_path = cache_dir / zip_name
            # 缓存目录只保留当前要安装的版本，避免历次更新的大包长期堆积
            for stale in cache_dir.glob("SimulTranslate-*-win64.zip"):
                if stale.name != zip_name:
                    try:
                        stale.unlink()
                    except OSError:
                        pass
            try:
                download_asset(info, zip_path, progress=progress, reuse_verified=True)
            except BaseException:
                # 下载中断留下的半截文件下次用不上（本功能不做断点续传），及时清掉；
                # 已经完整的缓存包（例如只是校验文件暂时取不到）保留，供下次重试复用
                try:
                    if zip_path.is_file() and 0 < zip_path.stat().st_size < int(info.asset_size or 0):
                        zip_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        else:
            zip_path = temp_root / zip_name
            download_asset(info, zip_path, progress=progress)
        src = extract_zip(zip_path, temp_root / "extracted")
        batch = write_updater_batch()
        _launch_batch(
            batch,
            src=src,
            app_dir=app_dir,
            exe=exe,
            relaunch=relaunch,
            temp_root=temp_root,
        )
    except BaseException:
        # 替换脚本没启动起来，临时目录不会由它清理，自己收掉
        shutil.rmtree(temp_root, ignore_errors=True)
        raise
    return batch
