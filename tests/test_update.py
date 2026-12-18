"""自动更新自测：版本比较、GitHub Release 解析、下载/解压、替换脚本。

全部走本地 HTTP 服务，不访问 GitHub。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config as app_config  # noqa: E402
from app import whats_new  # noqa: E402
from app.update import (  # noqa: E402
    API_RELEASES,
    CHANNELS,
    ReleaseInfo,
    _pick_asset,
    _release_from_dict,
    check_for_update,
    download_asset,
    extract_zip,
    install_update,
    is_newer,
    normalize_channel,
    parse_sha256_text,
    parse_version,
    version_key,
    write_updater_batch,
)


def _make_zip(path: Path, marker: str) -> bytes:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("SimulTranslate/SimulTranslate.exe", b"fake exe " + marker.encode())
        zf.writestr("SimulTranslate/_internal/data.txt", b"new data " + marker.encode())
    return path.read_bytes()


class _Handler(BaseHTTPRequestHandler):
    release: dict = {}
    asset: bytes = b""
    hash_body: bytes = b""
    hash_status: int = 200
    hits: list[str] = []

    def do_GET(self) -> None:  # noqa: N802
        type(self).hits.append(self.path)
        if self.path.startswith("/releases/latest"):
            data = json.dumps(self.release).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path == "/asset.zip":
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(self.asset)))
            self.end_headers()
            self.wfile.write(self.asset)
        elif self.path.startswith("/asset.zip.sha256"):
            body = self.hash_body
            self.send_response(self.hash_status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        pass


class UpdateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="simul-update-test-"))
        cls.zip_path = cls.tmp / "SimulTranslate-v1.3.0-win64.zip"
        cls.asset = _make_zip(cls.zip_path, "v1.3.0")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        _Handler.release = {
            "tag_name": "v1.3.0",
            "name": "v1.3.0",
            "body": "新版本说明",
            "draft": False,
            "prerelease": False,
            "published_at": "2026-11-28T00:00:00Z",
            "assets": [
                {
                    "name": "SimulTranslate-v1.3.0-win64.zip",
                    "browser_download_url": cls.base + "/asset.zip",
                    "size": len(cls.asset),
                }
            ],
        }
        _Handler.asset = cls.asset
        _Handler.hash_body = (
            f"{hashlib.sha256(cls.asset).hexdigest()}  SimulTranslate-v1.3.0-win64.zip\n"
        ).encode()
        _Handler.hash_status = 200
        _Handler.hits = []
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    # ------------------------------------------------------------------ 新功能辅助
    def _with_sidecar_release(self, *, hash_name: str | None = None) -> None:
        """把当前 Release 临时改成带 ``.sha256`` 伴随资产，测试结束后恢复。"""
        old = _Handler.release
        release = json.loads(json.dumps(old))
        release["assets"].append(
            {
                "name": hash_name
                or "SimulTranslate-v1.3.0-win64.zip.sha256",
                "browser_download_url": self.base + "/asset.zip.sha256",
                "size": 90,
            }
        )
        _Handler.release = release
        self.addCleanup(setattr, _Handler, "release", old)

    def _sidecar_info(self, cache: Path | None = None) -> ReleaseInfo:
        """走 check_for_update 拿到带 sha256_url 的 ReleaseInfo。"""
        self._with_sidecar_release()
        # 其它用例会改写 _Handler.hash_body；这里显式设回正确哈希并登记恢复，
        # 保证这个辅助方法拿到的发布信息始终能通过校验（不依赖测试执行顺序）。
        old_hash = _Handler.hash_body
        _Handler.hash_body = (
            f"{hashlib.sha256(self.asset).hexdigest()}  SimulTranslate-v1.3.0-win64.zip\n"
        ).encode()
        self.addCleanup(setattr, _Handler, "hash_body", old_hash)
        info = check_for_update(
            api_url=self.base + "/releases/latest",
            use_cache=False,
            cache_path=cache or (self.tmp / "sidecar-cache.json"),
            current_version="1.2.0",
        )
        self.assertIsNotNone(info)
        assert info is not None
        return info

    def test_01_version(self) -> None:
        self.assertEqual(parse_version("v1.3.0"), (1, 3, 0))
        self.assertEqual(parse_version("1.10.2"), (1, 10, 2))
        self.assertTrue(is_newer("1.3.0", "1.2.9"))
        self.assertFalse(is_newer("1.2.0", "1.2.0"))
        self.assertFalse(is_newer("1.2.0", "1.3.0"))

    def test_02_check_update(self) -> None:
        cache = self.tmp / "cache.json"
        info = check_for_update(
            api_url=self.base + "/releases/latest",
            use_cache=False,
            cache_path=cache,
            current_version="1.2.0",
        )
        self.assertIsNotNone(info)
        self.assertEqual(info.version, "1.3.0")
        self.assertEqual(info.asset_name, "SimulTranslate-v1.3.0-win64.zip")
        self.assertEqual(info.notes, "新版本说明")
        # 同版本不再提示
        self.assertIsNone(
            check_for_update(
                api_url=self.base + "/releases/latest",
                use_cache=False,
                cache_path=cache,
                current_version="1.3.0",
            )
        )

    def test_03_cache(self) -> None:
        cache = self.tmp / "cache2.json"
        info = check_for_update(
            api_url=self.base + "/releases/latest",
            use_cache=False,
            cache_path=cache,
            current_version="1.0.0",
        )
        self.assertIsNotNone(info)
        # 服务器不可达时仍能命中缓存
        cached = check_for_update(
            api_url="http://127.0.0.1:9/releases/latest",
            use_cache=True,
            cache_path=cache,
            current_version="1.0.0",
        )
        self.assertEqual(cached.version, "1.3.0")

    def test_04_download_extract(self) -> None:
        info = ReleaseInfo(
            version="1.3.0",
            tag="v1.3.0",
            name="v1.3.0",
            notes="",
            asset_name="SimulTranslate-v1.3.0-win64.zip",
            asset_url=self.base + "/asset.zip",
            asset_size=len(self.asset),
        )
        dest = self.tmp / "down.zip"
        pcts: list[int] = []
        download_asset(info, dest, progress=pcts.append)
        self.assertEqual(dest.read_bytes(), self.asset)
        self.assertEqual(pcts[-1], 100)
        root = extract_zip(dest, self.tmp / "extracted")
        self.assertEqual((root / "SimulTranslate.exe").read_bytes()[:8], b"fake exe")

    def test_05_zip_slip(self) -> None:
        bad = self.tmp / "bad.zip"
        with zipfile.ZipFile(bad, "w") as zf:
            zf.writestr("../evil.txt", b"x")
        with self.assertRaises(RuntimeError):
            extract_zip(bad, self.tmp / "bad-out")

    def test_06_apply_update(self) -> None:
        def _info() -> ReleaseInfo:
            return ReleaseInfo(
                version="1.3.0",
                tag="v1.3.0",
                name="v1.3.0",
                notes="",
                asset_name="SimulTranslate-v1.3.0-win64.zip",
                asset_url=self.base + "/asset.zip",
                asset_size=len(self.asset),
            )

        # 目录名同时含空格、中文和 &：命令行传参会在这里翻车（空格被拆、& 被当命令分隔符）
        for name in ("app dir 测试", "app & dir 测试"):
            app_dir = self.tmp / name
            app_dir.mkdir(parents=True, exist_ok=True)
            exe = app_dir / "SimulTranslate.exe"
            exe.write_bytes(b"old exe")
            (app_dir / "_internal").mkdir(exist_ok=True)
            batch = install_update(_info(), relaunch=False, app_dir=app_dir, exe_path=exe)
            self.assertEqual(batch.suffix, ".bat")
            deadline = time.time() + 30
            target = app_dir / "_internal" / "data.txt"
            while time.time() < deadline and not target.exists():
                time.sleep(0.2)
            self.assertTrue(target.exists(), f"替换脚本未把新文件复制到程序目录：{name}")
            self.assertIn(b"new data", target.read_bytes())
            self.assertEqual(exe.read_bytes()[:8], b"fake exe")
        # 脚本本身必须是纯 ASCII（路径经环境变量传入）
        bat = write_updater_batch()
        try:
            text = bat.read_bytes().decode("ascii")
            self.assertIn("ping 127.0.0.1 -n 2", text)
            self.assertNotIn("timeout", text)
            self.assertIn("robocopy exit=", text)
        finally:
            bat.unlink(missing_ok=True)

    def test_07_untrusted_asset_url(self) -> None:
        def _info(url: str) -> ReleaseInfo:
            base = ReleaseInfo(
                version="1.3.0",
                tag="v1.3.0",
                name="v1.3.0",
                notes="",
                asset_name="SimulTranslate-v1.3.0-win64.zip",
                asset_url=url,
                asset_size=len(self.asset),
            )
            return base

        dest = self.tmp / "untrusted.zip"
        for url in (
            "http://example.com/asset.zip",
            "https://example.com/asset.zip",
            "https://github.com.evil.example/asset.zip",
            "https://api.github.com/asset.zip",
            "ftp://github.com/asset.zip",
            "file:///C:/Windows/System32/calc.exe",
        ):
            with self.assertRaises(RuntimeError, msg=url):
                download_asset(_info(url), dest)
            self.assertFalse(dest.exists(), url)
        # 官方 HTTPS 主机只做地址校验，不发起请求
        from app.update import _check_asset_url  # noqa: PLC0415

        for url in (
            "https://github.com/Linxi2134/simultranslate/releases/download/v1.3.0/x-win64.zip",
            "https://objects.githubusercontent.com/github-production-release-asset/x",
            "https://release-assets.githubusercontent.com/x",
            "https://codeload.github.com/Linxi2134/simultranslate/zip/refs/tags/v1.3.0",
            self.base + "/asset.zip",
            "http://localhost:8000/asset.zip",
            "http://[::1]:8000/asset.zip",
        ):
            _check_asset_url(url)

    def test_08_temp_dir_removed_on_failure(self) -> None:
        def _roots() -> set[Path]:
            return {
                p for p in Path(tempfile.gettempdir()).glob("SimulTranslate-update-*") if p.is_dir()
            }

        before = _roots()
        info = ReleaseInfo(
            version="1.3.0",
            tag="v1.3.0",
            name="v1.3.0",
            notes="",
            asset_name="SimulTranslate-v1.3.0-win64.zip",
            asset_url="https://example.com/asset.zip",  # 会被地址校验拦下
            asset_size=len(self.asset),
        )
        app_dir = self.tmp / "app dir 失败"
        app_dir.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(RuntimeError):
            install_update(
                info, relaunch=False, app_dir=app_dir, exe_path=app_dir / "SimulTranslate.exe"
            )
        after = _roots()
        self.assertEqual(after - before, set(), "失败的更新不应留下临时目录")

    # ------------------------------------------------------------------ SHA-256 校验
    def test_09_release_sidecar_discovered_without_download(self) -> None:
        old = _Handler.release
        release = json.loads(json.dumps(old))
        _Handler.release = release
        self.addCleanup(setattr, _Handler, "release", old)
        # 伴随资产排在 zip 前面，且名称以 .sha256 结尾：既不能被当成 zip，也不能漏掉
        release["assets"].insert(
            0,
            {
                "name": "SimulTranslate-v1.3.0-win64.zip.sha256",
                "browser_download_url": self.base + "/asset.zip.sha256",
                "size": 90,
            },
        )
        _Handler.hits = []
        info = check_for_update(
            api_url=self.base + "/releases/latest",
            use_cache=False,
            cache_path=self.tmp / "sidecar-only-cache.json",
            current_version="1.2.0",
        )
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.asset_name, "SimulTranslate-v1.3.0-win64.zip")
        self.assertEqual(info.asset_url, self.base + "/asset.zip")
        self.assertEqual(info.sha256_url, self.base + "/asset.zip.sha256")
        self.assertEqual(info.sha256, "")
        # 检查更新阶段只请求 API，不下载校验文件
        self.assertIn("/releases/latest", _Handler.hits)
        self.assertNotIn("/asset.zip.sha256", _Handler.hits)

    def test_10_download_verifies_sidecar_formats(self) -> None:
        info = self._sidecar_info()
        self.assertEqual(info.sha256_url, self.base + "/asset.zip.sha256")
        digest = hashlib.sha256(self.asset).hexdigest()
        name = "SimulTranslate-v1.3.0-win64.zip"
        cases = {
            "sha256sum": f"{digest}  {name}\n",
            "binary": f"{digest} *{name}\n",
            "bare": digest,
            "bare-upper": digest.upper() + "\n",
            "uppercase-with-name": f"{digest.upper()}  {name}\n",
            "extra-lines": f"# sha256 for {name}\n{digest}  {name}\nother\n",
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                _Handler.hash_body = text.encode()
                dest = self.tmp / f"verified-{label}.zip"
                pcts: list[int] = []
                download_asset(info, dest, progress=pcts.append)
                self.assertEqual(dest.read_bytes(), self.asset)
                self.assertEqual(pcts[-1], 100)
        self.assertEqual(parse_sha256_text(f"{digest.upper()} *x.zip"), digest)

    def test_11_wrong_hash_raises_and_removes_download(self) -> None:
        info = self._sidecar_info()
        _Handler.hash_body = ("0" * 64 + "  SimulTranslate-v1.3.0-win64.zip\n").encode()
        dest = self.tmp / "wrong-hash.zip"
        with self.assertRaises(RuntimeError) as ctx:
            download_asset(info, dest)
        self.assertIn("SHA-256", str(ctx.exception))
        self.assertIn("校验失败", str(ctx.exception))
        self.assertFalse(dest.exists(), "校验失败的 zip 必须被删除，不能留下可被误用的文件")

    def test_12_bad_or_missing_hash_asset_raises_and_removes_download(self) -> None:
        info = self._sidecar_info()
        self.addCleanup(setattr, _Handler, "hash_status", 200)
        self.addCleanup(
            setattr,
            _Handler,
            "hash_body",
            f"{hashlib.sha256(self.asset).hexdigest()}  SimulTranslate-v1.3.0-win64.zip\n".encode(),
        )
        # 内容不是合法哈希：例如被网关替换成 HTML 错误页
        for label, body in {
            "html": b"<html><body>rate limited</body></html>",
            "empty": b"",
            "short-hex": b"deadbeef  file.zip\n",
        }.items():
            with self.subTest(label=label):
                _Handler.hash_status = 200
                _Handler.hash_body = body
                dest = self.tmp / f"unreadable-{label}.zip"
                with self.assertRaises(RuntimeError) as ctx:
                    download_asset(info, dest)
                self.assertIn("校验", str(ctx.exception))
                self.assertFalse(dest.exists(), label)
        # 校验文件 404：同样报错并清掉 zip
        _Handler.hash_status = 404
        _Handler.hash_body = b"not found"
        dest = self.tmp / "hash-404.zip"
        with self.assertRaises(RuntimeError) as ctx:
            download_asset(info, dest)
        self.assertIn("校验文件", str(ctx.exception))
        self.assertFalse(dest.exists())

    def test_13_release_without_sidecar_keeps_old_behavior(self) -> None:
        info = check_for_update(
            api_url=self.base + "/releases/latest",
            use_cache=False,
            cache_path=self.tmp / "nosidecar-cache.json",
            current_version="1.2.0",
        )
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.sha256_url, "")
        self.assertEqual(info.sha256, "")
        _Handler.hits = []
        dest = self.tmp / "no-sidecar.zip"
        pcts: list[int] = []
        download_asset(info, dest, progress=pcts.append)
        self.assertEqual(dest.read_bytes(), self.asset)
        self.assertEqual(pcts[-1], 100)
        self.assertNotIn("/asset.zip.sha256", _Handler.hits)

    def test_14_cache_roundtrip_preserves_new_fields(self) -> None:
        cache = self.tmp / "cache-sha.json"
        info = self._sidecar_info(cache=cache)
        self.assertIn("sha256_url", info.to_dict())
        self.assertEqual(info.to_dict()["sha256_url"], self.base + "/asset.zip.sha256")
        raw = json.loads(cache.read_text(encoding="utf-8"))
        self.assertEqual(raw["release"]["sha256_url"], self.base + "/asset.zip.sha256")
        self.assertEqual(raw["release"]["sha256"], "")
        # 命中缓存时不访问网络，新字段原样带回
        cached = check_for_update(
            api_url="http://127.0.0.1:9/releases/latest",
            use_cache=True,
            cache_path=cache,
            current_version="1.2.0",
        )
        self.assertIsNotNone(cached)
        assert cached is not None
        self.assertEqual(cached.sha256_url, self.base + "/asset.zip.sha256")
        self.assertEqual(cached.sha256, "")
        # 旧版本写下的缓存没有这两个字段：按空串处理，仍可正常读取
        legacy = {
            "checked_at": time.time(),
            "release": {
                k: v
                for k, v in raw["release"].items()
                if k not in ("sha256", "sha256_url")
            },
        }
        legacy_cache = self.tmp / "cache-legacy.json"
        legacy_cache.write_text(json.dumps(legacy), encoding="utf-8")
        old = check_for_update(
            api_url="http://127.0.0.1:9/releases/latest",
            use_cache=True,
            cache_path=legacy_cache,
            current_version="1.2.0",
        )
        self.assertIsNotNone(old)
        assert old is not None
        self.assertEqual(old.sha256_url, "")
        self.assertEqual(old.sha256, "")
        restored = _release_from_dict(legacy["release"])
        self.assertIsNotNone(restored)
        assert restored is not None
        self.assertEqual(restored.asset_name, "SimulTranslate-v1.3.0-win64.zip")
        self.assertEqual((restored.sha256_url, restored.sha256), ("", ""))
        # 显式写入的 sha256 经缓存往返后仍然保留
        preset = replace(info, sha256="A" * 64)
        self.assertEqual(_release_from_dict(preset.to_dict()), preset)

    def test_15_sidecar_asset_never_picked_as_zip(self) -> None:
        zip_asset = _Handler.release["assets"][0]
        sidecar = {
            "name": "SimulTranslate-v1.3.0-win64.zip.sha256",
            "browser_download_url": self.base + "/asset.zip.sha256",
            "size": 90,
        }
        picked = _pick_asset({"assets": [sidecar, zip_asset]})
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked[0], "SimulTranslate-v1.3.0-win64.zip")
        self.assertEqual(picked[1], self.base + "/asset.zip")
        self.assertIsNone(_pick_asset({"assets": [sidecar]}), "只有 .sha256 时不算有可用更新包")
        # 大写扩展名的伴随资产也不会被误认成 zip
        upper = dict(sidecar, name="SimulTranslate-v1.3.0-win64.ZIP.SHA256")
        self.assertIsNone(_pick_asset({"assets": [upper]}))

    def test_16_preset_sha256_is_also_verified(self) -> None:
        info = check_for_update(
            api_url=self.base + "/releases/latest",
            use_cache=False,
            cache_path=self.tmp / "preset-cache.json",
            current_version="1.2.0",
        )
        self.assertIsNotNone(info)
        assert info is not None
        digest = hashlib.sha256(self.asset).hexdigest()
        for label, preset in {"lower": digest, "upper": digest.upper(), "padded": f"  {digest}  "}.items():
            with self.subTest(label=label):
                good = replace(info, sha256=preset)
                dest = self.tmp / f"preset-{label}.zip"
                download_asset(good, dest)
                self.assertEqual(dest.read_bytes(), self.asset)
        for label, preset in {"mismatch": "1" * 64, "not-hex": "z" * 64, "short": "abc"}.items():
            with self.subTest(label=label):
                bad = replace(info, sha256=preset)
                dest = self.tmp / f"preset-bad-{label}.zip"
                with self.assertRaises(RuntimeError) as ctx:
                    download_asset(bad, dest)
                self.assertIn("SHA-256", str(ctx.exception))
                self.assertFalse(dest.exists(), label)

    def test_17_verify_can_be_disabled_and_untrusted_hash_url_rejected(self) -> None:
        info = self._sidecar_info()
        _Handler.hash_body = ("f" * 64 + "  x.zip\n").encode()
        _Handler.hits = []
        dest = self.tmp / "skipped-verify.zip"
        download_asset(info, dest, verify_sha256=False)
        self.assertEqual(dest.read_bytes(), self.asset)
        self.assertNotIn("/asset.zip.sha256", _Handler.hits)
        # 伴随资产地址不受信任：拒绝请求并删除已下载的 zip
        untrusted = replace(info, sha256_url="https://example.com/asset.zip.sha256")
        dest2 = self.tmp / "untrusted-hash.zip"
        with self.assertRaises(RuntimeError) as ctx:
            download_asset(untrusted, dest2)
        self.assertIn("不受信任", str(ctx.exception))
        self.assertFalse(dest2.exists())

    # ------------------------------------------------------------------ 已校验安装包复用
    def test_18_reuse_verified_skips_asset_download(self) -> None:
        info = self._sidecar_info()
        dest = self.tmp / "reused.zip"
        pcts: list[int] = []
        download_asset(info, dest, progress=pcts.append)
        self.assertEqual(pcts[-1], 100)
        # 第二次：本地整包 + sidecar 哈希一致 → 只取 .sha256 小文件，不再请求整包
        _Handler.hits = []
        pcts2: list[int] = []
        result = download_asset(info, dest, progress=pcts2.append, reuse_verified=True)
        self.assertEqual(result, dest)
        self.assertEqual(dest.read_bytes(), self.asset)
        self.assertEqual(pcts2, [100])
        self.assertNotIn("/asset.zip", _Handler.hits)
        self.assertIn("/asset.zip.sha256", _Handler.hits)
        # 预置 sha256（没有 sidecar 地址）时，复用连网络都不需要
        preset = replace(info, sha256_url="", sha256=hashlib.sha256(self.asset).hexdigest())
        preset_dest = self.tmp / "reuse-preset.zip"
        preset_dest.write_bytes(self.asset)
        _Handler.hits = []
        pcts3: list[int] = []
        download_asset(preset, preset_dest, progress=pcts3.append, reuse_verified=True)
        self.assertEqual(pcts3, [100])
        self.assertEqual(_Handler.hits, [])

    def test_19_reuse_verified_redownloads_unless_cache_is_proven_good(self) -> None:
        info = self._sidecar_info()
        # 缓存被篡改：哈希不一致 → 重新下载并覆盖
        dest = self.tmp / "reuse-tampered.zip"
        download_asset(info, dest)
        dest.write_bytes(dest.read_bytes() + b"tampered")
        _Handler.hits = []
        pcts: list[int] = []
        download_asset(info, dest, progress=pcts.append, reuse_verified=True)
        self.assertIn("/asset.zip", _Handler.hits)
        self.assertEqual(dest.read_bytes(), self.asset)
        self.assertEqual(pcts[-1], 100)
        # 发布没有 SHA-256 信息：无法证明本地包可信，照常下载
        plain = replace(info, sha256_url="", sha256="")
        plain_dest = self.tmp / "reuse-no-hash.zip"
        plain_dest.write_bytes(b"unverified local bytes")
        _Handler.hits = []
        download_asset(plain, plain_dest, reuse_verified=True)
        self.assertIn("/asset.zip", _Handler.hits)
        self.assertEqual(plain_dest.read_bytes(), self.asset)
        # 显式 verify_sha256=False：不复用本地包（无法校验）
        skip_dest = self.tmp / "reuse-no-verify.zip"
        skip_dest.write_bytes(self.asset)
        _Handler.hits = []
        download_asset(info, skip_dest, reuse_verified=True, verify_sha256=False)
        self.assertIn("/asset.zip", _Handler.hits)
        # 默认 reuse_verified=False：即使本地包已校验过也照旧重新下载（默认行为不变）
        _Handler.hits = []
        download_asset(info, skip_dest)
        self.assertIn("/asset.zip", _Handler.hits)

    def test_20_install_update_download_cache_reuses_verified_package(self) -> None:
        info = self._sidecar_info()
        cache_dir = self.tmp / "download-cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        stale = cache_dir / "SimulTranslate-v1.2.0-win64.zip"
        stale.write_bytes(b"old cached version")
        cache_zip = cache_dir / info.asset_name

        def _install(idx: int) -> Path:
            app_dir = self.tmp / f"cached-app-{idx}"
            app_dir.mkdir(parents=True, exist_ok=True)
            exe = app_dir / "SimulTranslate.exe"
            exe.write_bytes(b"old exe")
            batch = install_update(
                info,
                relaunch=False,
                app_dir=app_dir,
                exe_path=exe,
                download_cache_dir=cache_dir,
            )
            deadline = time.time() + 30
            target = app_dir / "_internal" / "data.txt"
            while time.time() < deadline and not target.exists():
                time.sleep(0.2)
            self.assertTrue(target.exists(), "替换脚本未把新文件复制到程序目录")
            self.assertIn(b"new data", target.read_bytes())
            return batch

        batch1 = _install(1)
        self.assertEqual(batch1.suffix, ".bat")
        self.assertTrue(cache_zip.is_file(), "安装包应落在下载缓存目录")
        self.assertEqual(cache_zip.read_bytes(), self.asset)
        self.assertFalse(stale.exists(), "缓存目录里其它版本的旧包应被清理")

        # 第二次安装同一版本：校验文件仍会重新取，但 195MB 级别的整包不再下载
        _Handler.hits = []
        batch2 = _install(2)
        self.assertEqual(batch2.suffix, ".bat")
        self.assertNotIn("/asset.zip", _Handler.hits, "哈希一致的缓存安装包不应重新下载")
        self.assertIn("/asset.zip.sha256", _Handler.hits)
        self.assertEqual(cache_zip.read_bytes(), self.asset)


class UpdateChannelTest(unittest.TestCase):
    """更新通道：stable（默认，仅正式版）/ beta（也接受预发布版），全部走本地服务。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="simul-update-channels-test-"))
        cls.asset = _make_zip(cls.tmp / "SimulTranslate-v1.9.0-win64.zip", "v1.9.0")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _ReleaseListHandler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        _ReleaseListHandler.asset = cls.asset
        _ReleaseListHandler.releases = []
        _ReleaseListHandler.hits = []
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self) -> None:
        _ReleaseListHandler.hits = []
        _ReleaseListHandler.releases = []

    # ------------------------------------------------------------------ 辅助
    def _release(
        self,
        tag: str,
        *,
        prerelease: bool = False,
        draft: bool = False,
        with_asset: bool = True,
        sidecar: bool = False,
        notes: str | None = None,
    ) -> dict:
        version = tag.lstrip("vV")
        assets: list[dict] = []
        if with_asset:
            assets.append(
                {
                    "name": f"SimulTranslate-{version}-win64.zip",
                    "browser_download_url": self.base + "/asset.zip",
                    "size": len(self.asset),
                }
            )
            if sidecar:
                assets.append(
                    {
                        "name": f"SimulTranslate-{version}-win64.zip.sha256",
                        "browser_download_url": self.base + "/asset.zip.sha256",
                        "size": 120,
                    }
                )
        return {
            "tag_name": tag,
            "name": tag,
            "body": notes if notes is not None else f"{tag} 的说明",
            "draft": draft,
            "prerelease": prerelease,
            "published_at": "2026-12-18T00:00:00Z",
            "assets": assets,
        }

    def _set_releases(self, *releases) -> None:
        _ReleaseListHandler.releases = list(releases)

    def _check(
        self,
        current_version: str = "1.8.0",
        *,
        channel: str | None = None,
        cache_path: Path | None = None,
        use_cache: bool = False,
        api_url: str | None = None,
    ):
        kwargs: dict = {
            "api_url": api_url or (self.base + "/releases?per_page=20"),
            "timeout": 5.0,
            "use_cache": use_cache,
            "cache_path": cache_path
            if cache_path is not None
            else (self.tmp / f"cache-{self._testMethodName}.json"),
            "current_version": current_version,
        }
        if channel is not None:
            kwargs["channel"] = channel
        return check_for_update(**kwargs)

    # ------------------------------------------------------------------ 版本语义
    def test_01_version_key_orders_prereleases(self) -> None:
        self.assertTrue(API_RELEASES.split("?")[0].endswith("/releases"))
        self.assertIn("per_page=20", API_RELEASES)
        self.assertEqual(CHANNELS, ("stable", "beta"))
        # parse_version 保持旧的数值元组行为；排序改用 version_key
        self.assertEqual(parse_version("1.9.0-beta.1"), (1, 9, 0))
        self.assertTrue(is_newer("1.9.0-beta.1", "1.8.0"))
        self.assertFalse(is_newer("1.9.0-beta.1", "1.9.0"))
        self.assertTrue(is_newer("1.9.0", "1.9.0-beta.1"))
        self.assertTrue(is_newer("1.9.0-beta.2", "1.9.0-beta.1"))
        self.assertTrue(is_newer("1.9.0-beta.10", "1.9.0-beta.2"))
        self.assertTrue(is_newer("1.9.0-rc.1", "1.9.0-beta.10"))
        self.assertFalse(is_newer("1.9.0-beta.1", "1.9.0-beta.1"))
        self.assertGreater(version_key("1.9.0"), version_key("1.9.0-rc.1"))
        self.assertEqual(version_key("v1.9.0"), version_key("1.9.0"))
        self.assertEqual(version_key("not-a-version"), version_key(""))

    def test_02_channel_normalisation(self) -> None:
        self.assertEqual(normalize_channel("beta"), "beta")
        self.assertEqual(normalize_channel("  BeTa "), "beta")
        self.assertEqual(normalize_channel("stable"), "stable")
        for unknown in ("", None, "nightly", "dev", "alpha", "betas", "beta2"):
            self.assertEqual(normalize_channel(unknown), "stable", repr(unknown))
        # 未知通道按 stable 语义：忽略更高的预发布版，只拿正式版 1.8.1
        self._set_releases(self._release("v1.9.0-beta.2", prerelease=True), self._release("v1.8.1"))
        info = self._check("1.8.0", channel="nightly")
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.version, "1.8.1")

    # ------------------------------------------------------------------ 通道筛选
    def test_03_default_channel_is_stable_and_ignores_prerelease(self) -> None:
        self._set_releases(self._release("v1.9.0-beta.2", prerelease=True), self._release("v1.8.1"))
        info = self._check("1.8.0")  # 不传 channel：默认 stable
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.version, "1.8.1")
        self.assertEqual(info.tag, "v1.8.1")
        self.assertEqual(info.notes, "v1.8.1 的说明")
        self.assertEqual(info.asset_name, "SimulTranslate-1.8.1-win64.zip")
        self.assertEqual(info.sha256_url, "")
        self.assertTrue(
            any(h.startswith("/releases?") and "per_page=20" in h for h in _ReleaseListHandler.hits),
            "默认应请求 /releases 列表接口",
        )
        # 显式 stable 同样忽略版本更高的预发布版
        again = self._check("1.8.0", channel="stable", cache_path=self.tmp / "stable-explicit.json")
        assert again is not None
        self.assertEqual(again.version, "1.8.1")

    def test_04_beta_picks_highest_prerelease_by_version(self) -> None:
        # 列表顺序不是版本顺序：最高版本（beta.10）在列表中后部
        self._set_releases(
            self._release("v1.8.1"),
            self._release("v1.9.0-beta.2", prerelease=True),
            self._release("v1.9.0-beta.10", prerelease=True),
            self._release("v1.9.0-alpha.1", prerelease=True),
        )
        info = self._check("1.8.0", channel="beta")
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.version, "1.9.0-beta.10")
        self.assertEqual(info.asset_name, "SimulTranslate-1.9.0-beta.10-win64.zip")
        self.assertEqual(info.sha256_url, "", "没有 .sha256 资产时仍应返回可下载的预发布版")
        # 最高版本在列表开头时也选它；rc.1 高于 beta.10
        self._set_releases(
            self._release("v1.9.0-rc.1", prerelease=True),
            self._release("v1.9.0-beta.10", prerelease=True),
            self._release("v1.8.1"),
        )
        info2 = self._check("1.8.0", channel="beta", cache_path=self.tmp / "beta-order.json")
        assert info2 is not None
        self.assertEqual(info2.version, "1.9.0-rc.1")

    def test_05_beta_skips_drafts_stable_skips_drafts_and_prereleases(self) -> None:
        self._set_releases(
            self._release("v1.9.0", draft=True),  # 更高的正式版但是草稿
            self._release("v1.9.0-beta.3", prerelease=True, draft=True),
            self._release("v1.9.0-beta.2", prerelease=True),
            self._release("v1.8.1"),
        )
        beta = self._check("1.8.0", channel="beta")
        self.assertIsNotNone(beta)
        assert beta is not None
        self.assertEqual(beta.version, "1.9.0-beta.2")
        stable = self._check("1.8.0", channel="stable", cache_path=self.tmp / "drafts-stable.json")
        self.assertIsNotNone(stable)
        assert stable is not None
        self.assertEqual(stable.version, "1.8.1")

    def test_06_beta_without_prerelease_behaves_like_stable(self) -> None:
        self._set_releases(self._release("v1.8.1"), self._release("v1.9.0"))
        beta = self._check("1.8.0", channel="beta", cache_path=self.tmp / "no-pre-beta.json")
        stable = self._check("1.8.0", channel="stable", cache_path=self.tmp / "no-pre-stable.json")
        self.assertIsNotNone(beta)
        self.assertIsNotNone(stable)
        assert beta is not None and stable is not None
        self.assertEqual(beta.version, "1.9.0")
        self.assertEqual(beta.to_dict(), stable.to_dict())

    def test_07_current_newer_or_equal_to_all_returns_none(self) -> None:
        self._set_releases(
            self._release("v1.9.0-beta.2", prerelease=True),
            self._release("v1.8.1"),
            self._release("v1.9.0", draft=True),
        )
        # 正式版 1.9.0 高于预发布 1.9.0-beta.2：beta 也不提示“更新”
        self.assertIsNone(self._check("1.9.0", channel="beta"))
        self.assertIsNone(self._check("1.9.0", channel="stable", cache_path=self.tmp / "eq-stable.json"))
        self.assertIsNone(self._check("2.0.0", channel="beta", cache_path=self.tmp / "newer-beta.json"))
        # stable 用户当前就是最高正式版 → None（同一列表里更高的预发布版不算）
        self.assertIsNone(self._check("1.8.1", channel="stable", cache_path=self.tmp / "top-stable.json"))

    def test_08_beta_upgrade_path_prerelease_to_stable(self) -> None:
        self._set_releases(self._release("v1.9.0-beta.2", prerelease=True))
        self.assertIsNone(self._check("1.9.0-beta.2", channel="beta"))
        self._set_releases(self._release("v1.9.0-beta.3", prerelease=True))
        nxt = self._check("1.9.0-beta.2", channel="beta", cache_path=self.tmp / "beta-next.json")
        assert nxt is not None
        self.assertEqual(nxt.version, "1.9.0-beta.3")
        # beta 用户也能收到更高的正式版
        self._set_releases(self._release("v1.9.0"))
        final = self._check("1.9.0-beta.3", channel="beta", cache_path=self.tmp / "beta-final.json")
        assert final is not None
        self.assertEqual(final.version, "1.9.0")
        # stable 用户不会被预发布版“升级”
        self._set_releases(self._release("v1.9.0-beta.3", prerelease=True))
        self.assertIsNone(self._check("1.8.0", channel="stable", cache_path=self.tmp / "stable-no-pre.json"))

    def test_09_bad_and_assetless_entries_are_skipped(self) -> None:
        self._set_releases(
            {},
            "not-a-dict",
            self._release("v1.9.0-beta.9", prerelease=True, with_asset=False),
            self._release("v1.9.0-beta.5", prerelease=True),
            self._release("v1.8.1"),
        )
        info = self._check("1.8.0", channel="beta")
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.version, "1.9.0-beta.5")

    # ------------------------------------------------------------------ 缓存
    def test_10_cache_is_scoped_by_channel(self) -> None:
        self._set_releases(self._release("v1.9.0-beta.2", prerelease=True), self._release("v1.8.1"))
        cache = self.tmp / "shared-channel-cache.json"
        beta = self._check("1.8.0", channel="beta", cache_path=cache)
        assert beta is not None
        self.assertEqual(beta.version, "1.9.0-beta.2")
        self.assertEqual(json.loads(cache.read_text(encoding="utf-8"))["channel"], "beta")
        # beta 自身在 TTL 内命中缓存（地址不可达也返回缓存，不访问网络）
        beta_cached = check_for_update(
            api_url="http://127.0.0.1:9/releases",
            use_cache=True,
            cache_path=cache,
            current_version="1.8.0",
            channel="beta",
            timeout=1.0,
        )
        assert beta_cached is not None
        self.assertEqual(beta_cached.version, "1.9.0-beta.2")
        # 同一缓存文件换 stable：beta 的缓存不能串用，必须重新请求并得到正式版
        _ReleaseListHandler.hits = []
        stable = self._check("1.8.0", channel="stable", cache_path=cache, use_cache=True)
        assert stable is not None
        self.assertEqual(stable.version, "1.8.1")
        self.assertEqual(len(_ReleaseListHandler.hits), 1)
        self.assertEqual(json.loads(cache.read_text(encoding="utf-8"))["channel"], "stable")
        # stable 命中自身缓存
        stable_again = check_for_update(
            api_url="http://127.0.0.1:9/releases",
            use_cache=True,
            cache_path=cache,
            current_version="1.8.0",
            channel="stable",
            timeout=1.0,
        )
        assert stable_again is not None
        self.assertEqual(stable_again.version, "1.8.1")
        # 换 beta 时 stable 缓存无效：会去请求（这里用不可达地址验证确实没有命中缓存）
        with self.assertRaises(OSError):
            check_for_update(
                api_url="http://127.0.0.1:9/releases",
                use_cache=True,
                cache_path=cache,
                current_version="1.8.0",
                channel="beta",
                timeout=1.0,
            )
        # 服务端内容变化后 beta 重新请求，得到新的预发布版
        self._set_releases(self._release("v1.9.0-beta.5", prerelease=True), self._release("v1.8.1"))
        _ReleaseListHandler.hits = []
        beta2 = self._check("1.8.0", channel="beta", cache_path=cache, use_cache=True)
        assert beta2 is not None
        self.assertEqual(beta2.version, "1.9.0-beta.5")
        self.assertEqual(len(_ReleaseListHandler.hits), 1)

    def test_11_legacy_cache_without_channel_counts_as_stable_only(self) -> None:
        self._set_releases(self._release("v1.8.1"))
        cache = self.tmp / "legacy-channel-cache.json"
        stable = self._check("1.8.0", cache_path=cache)
        assert stable is not None
        raw = json.loads(cache.read_text(encoding="utf-8"))
        raw.pop("channel", None)  # 模拟旧版本写下的缓存
        cache.write_text(json.dumps(raw), encoding="utf-8")
        stable_again = check_for_update(
            api_url="http://127.0.0.1:9/releases",
            use_cache=True,
            cache_path=cache,
            current_version="1.8.0",
            channel="stable",
            timeout=1.0,
        )
        assert stable_again is not None
        self.assertEqual(stable_again.version, "1.8.1")
        # beta 不能把没有 channel 的旧缓存当成自己的
        with self.assertRaises(OSError):
            check_for_update(
                api_url="http://127.0.0.1:9/releases",
                use_cache=True,
                cache_path=cache,
                current_version="1.8.0",
                channel="beta",
                timeout=1.0,
            )

    def test_12_legacy_single_release_endpoint_still_supported(self) -> None:
        # 旧配置可能把 SIMULTRANS_UPDATE_API 指向 /releases/latest，返回单个对象
        self._set_releases(self._release("v1.9.0-beta.2", prerelease=True))
        latest_url = self.base + "/releases/latest"
        self.assertIsNone(
            self._check(
                "1.8.0",
                channel="stable",
                api_url=latest_url,
                cache_path=self.tmp / "legacy-api-stable.json",
            )
        )
        beta = self._check(
            "1.8.0",
            channel="beta",
            api_url=latest_url,
            cache_path=self.tmp / "legacy-api-beta.json",
        )
        assert beta is not None
        self.assertEqual(beta.version, "1.9.0-beta.2")

    def test_13_beta_with_sha256_sidecar_still_downloads(self) -> None:
        self._set_releases(self._release("v1.9.0-beta.2", prerelease=True, sidecar=True))
        info = self._check("1.8.0", channel="beta")
        assert info is not None
        self.assertEqual(info.sha256_url, self.base + "/asset.zip.sha256")
        self.assertEqual(info.sha256, "")
        dest = self.tmp / "beta-sidecar-download.zip"
        pcts: list[int] = []
        download_asset(info, dest, progress=pcts.append)
        self.assertEqual(dest.read_bytes(), self.asset)
        self.assertEqual(pcts[-1], 100)
        # 同一通道下没有 sidecar 的预发布版也能正常下载（不强制要求校验资产）
        self._set_releases(self._release("v1.9.0-beta.2", prerelease=True))
        plain = self._check("1.8.0", channel="beta", cache_path=self.tmp / "beta-no-sidecar.json")
        assert plain is not None
        self.assertEqual(plain.sha256_url, "")
        dest2 = self.tmp / "beta-no-sidecar.zip"
        download_asset(plain, dest2)
        self.assertEqual(dest2.read_bytes(), self.asset)


class _ReleaseListHandler(BaseHTTPRequestHandler):
    """本地假 GitHub：``/releases`` 返回列表，``/releases/latest`` 返回第一个对象，另提供安装包与校验文件。"""

    releases: list = []
    asset: bytes = b""
    hits: list[str] = []

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        type(self).hits.append(self.path)
        path = urlsplit(self.path).path
        if path == "/releases":
            self._send(200, "application/json", json.dumps(type(self).releases).encode("utf-8"))
        elif path == "/releases/latest":
            first = type(self).releases[0] if type(self).releases else {}
            self._send(200, "application/json", json.dumps(first).encode("utf-8"))
        elif path == "/asset.zip":
            self._send(200, "application/zip", type(self).asset)
        elif path == "/asset.zip.sha256":
            digest = hashlib.sha256(type(self).asset).hexdigest()
            body = f"{digest}  SimulTranslate-win64.zip\n".encode()
            self._send(200, "text/plain; charset=utf-8", body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        pass


_TEST_CHANGELOG = """# 更新日志

## [1.8.0] - 2026-12-18

功能版本：测试用说明。

### 新增功能
- **窗口捕捉**：第一项。
- 第二项。

### 修复
- 修了一个问题。

## [1.7.5] - 2026-12-13

旧的修复说明。

### 其它
- 旧版本独有内容。

## [1.9.0-beta.1] - 2026-12-20

测试版说明。
"""


class WhatsNewTest(unittest.TestCase):
    """更新后显示更新日志（app/whats_new.py）：状态、一次性消费、CHANGELOG 回退、容错。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="simul-whats-new-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state = self.tmp / "state" / "update_notes.json"
        self.changelog = self.tmp / "CHANGELOG.md"
        self.changelog.write_text(_TEST_CHANGELOG, encoding="utf-8")

    def _state_files(self) -> list[str]:
        parent = self.state.parent
        return sorted(p.name for p in parent.iterdir()) if parent.exists() else []

    # ------------------------------------------------------------------ 一次性消费
    def test_01_pending_release_consumed_once(self) -> None:
        whats_new.record_pending_release(
            "v1.8.0",
            "  ### 新增功能\n- 来自 Release 的说明  ",
            published_at="2026-12-18T00:00:00Z",
            source="release",
            state_path=self.state,
        )
        pending = whats_new.get_pending_release(state_path=self.state)
        assert pending is not None
        self.assertEqual(pending["version"], "1.8.0")
        self.assertEqual(pending["notes"], "### 新增功能\n- 来自 Release 的说明")
        self.assertEqual(pending["published_at"], "2026-12-18T00:00:00Z")
        self.assertEqual(pending["source"], "release")
        self.assertGreater(pending["recorded_at"], 0)
        # 只是记下待展示说明，不算“已运行过该版本”
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "")

        item = whats_new.consume_whats_new("1.8.0", state_path=self.state)
        self.assertIsNotNone(item)
        assert item is not None
        self.assertEqual(set(item), {"version", "notes", "title"})
        self.assertEqual(item["version"], "1.8.0")
        self.assertEqual(item["notes"], "### 新增功能\n- 来自 Release 的说明")
        self.assertEqual(item["title"], "已更新到 v1.8.0")
        self.assertIsNone(whats_new.get_pending_release(state_path=self.state))
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "1.8.0")
        raw = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(raw["schema"], whats_new.STATE_SCHEMA)
        self.assertEqual(raw["last_version"], "1.8.0")
        self.assertIsNone(raw["pending"])
        # 同一版本再次调用：不再展示
        self.assertIsNone(whats_new.consume_whats_new("1.8.0", state_path=self.state))
        self.assertIsNone(whats_new.consume_whats_new("1.8.0", first_run=True, state_path=self.state))
        self.assertEqual(self._state_files(), ["update_notes.json"])

    def test_02_pending_wins_over_bundled_changelog(self) -> None:
        whats_new.set_last_version("1.7.5", state_path=self.state)
        whats_new.record_pending_release("1.8.0", "Release 说明", state_path=self.state)
        item = whats_new.consume_whats_new(
            "1.8.0", state_path=self.state, changelog_path=self.changelog
        )
        assert item is not None
        self.assertEqual(item["notes"], "Release 说明")
        self.assertNotIn("窗口捕捉", item["notes"])

    # ------------------------------------------------------------------ CHANGELOG 回退
    def test_03_bundled_changelog_fallback_when_last_version_differs(self) -> None:
        whats_new.set_last_version("1.7.5", state_path=self.state)
        item = whats_new.consume_whats_new(
            "1.8.0", state_path=self.state, changelog_path=self.changelog
        )
        assert item is not None
        self.assertEqual(item["version"], "1.8.0")
        self.assertEqual(item["title"], "已更新到 v1.8.0")
        self.assertIn("### 新增功能", item["notes"])
        self.assertIn("第一项", item["notes"])
        self.assertNotIn("## [1.8.0]", item["notes"])
        self.assertNotIn("旧的修复说明", item["notes"])
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "1.8.0")
        self.assertIsNone(
            whats_new.consume_whats_new(
                "1.8.0", state_path=self.state, changelog_path=self.changelog
            )
        )

    def test_04_first_run_is_silent_and_records_version(self) -> None:
        item = whats_new.consume_whats_new(
            "1.8.0", first_run=True, state_path=self.state, changelog_path=self.changelog
        )
        self.assertIsNone(item, "全新安装不应弹出更新日志")
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "1.8.0")
        raw = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(raw["last_version"], "1.8.0")
        self.assertIsNone(raw["pending"])
        self.assertEqual(self._state_files(), ["update_notes.json"])
        self.assertIsNone(
            whats_new.consume_whats_new("1.8.0", state_path=self.state, changelog_path=self.changelog)
        )

    def test_05_missing_state_without_first_run_is_treated_as_upgrade(self) -> None:
        # 旧版本没有 update_notes.json：首次运行新版本（不是全新安装）应回退到 CHANGELOG
        item = whats_new.consume_whats_new(
            "1.8.0", state_path=self.state, changelog_path=self.changelog
        )
        assert item is not None
        self.assertIn("第一项", item["notes"])
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "1.8.0")
        self.assertIsNone(
            whats_new.consume_whats_new("1.8.0", state_path=self.state, changelog_path=self.changelog)
        )

    def test_06_same_version_returns_none(self) -> None:
        whats_new.set_last_version("1.8.0", state_path=self.state)
        self.assertIsNone(
            whats_new.consume_whats_new("1.8.0", state_path=self.state, changelog_path=self.changelog)
        )
        self.assertIsNone(
            whats_new.consume_whats_new("v1.8.0", state_path=self.state, changelog_path=self.changelog)
        )
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "1.8.0")

    def test_07_missing_changelog_section_gives_generic_note(self) -> None:
        whats_new.set_last_version("1.7.5", state_path=self.state)
        item = whats_new.consume_whats_new(
            "1.8.0",
            state_path=self.state,
            changelog_path=self.tmp / "no-such-CHANGELOG.md",
        )
        assert item is not None
        self.assertEqual(item["version"], "1.8.0")
        self.assertEqual(item["title"], "已更新到 v1.8.0")
        self.assertIn("已更新到 v1.8.0", item["notes"])
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "1.8.0")
        self.assertIsNone(whats_new.consume_whats_new("1.8.0", state_path=self.state))
        # CHANGELOG 存在但没有当前版本的小节：同样给通用提示
        other = self.tmp / "other-state.json"
        whats_new.set_last_version("1.7.5", state_path=other)
        item2 = whats_new.consume_whats_new(
            "9.9.9", state_path=other, changelog_path=self.changelog
        )
        assert item2 is not None
        self.assertIn("已更新到 v9.9.9", item2["notes"])
        self.assertNotIn("窗口捕捉", item2["notes"])

    def test_08_empty_pending_notes_fall_back(self) -> None:
        whats_new.record_pending_release("1.8.0", "   ", state_path=self.state)
        item = whats_new.consume_whats_new(
            "1.8.0", state_path=self.state, changelog_path=self.changelog
        )
        assert item is not None
        self.assertIn("第一项", item["notes"])
        # 连 CHANGELOG 也没有时给通用提示，绝不返回空说明
        whats_new.record_pending_release("2.0.0", "", state_path=self.state)
        item2 = whats_new.consume_whats_new(
            "2.0.0", state_path=self.state, changelog_path=self.tmp / "missing.md"
        )
        assert item2 is not None
        self.assertIn("已更新到 v2.0.0", item2["notes"])

    # ------------------------------------------------------------------ pending 与当前版本不一致
    def test_09_pending_newer_than_current_is_kept_until_that_version(self) -> None:
        whats_new.set_last_version("1.8.0", state_path=self.state)
        whats_new.record_pending_release("1.9.0", "1.9.0 的说明", state_path=self.state)
        # 仍以 1.8.0 运行：不展示 1.9.0 的说明，pending 保留
        self.assertIsNone(
            whats_new.consume_whats_new(
                "1.8.0", state_path=self.state, changelog_path=self.changelog
            )
        )
        pending = whats_new.get_pending_release(state_path=self.state)
        assert pending is not None
        self.assertEqual(pending["version"], "1.9.0")
        # 真正升到 1.9.0 后取出并清空
        item = whats_new.consume_whats_new(
            "1.9.0", state_path=self.state, changelog_path=self.changelog
        )
        assert item is not None
        self.assertEqual(item["notes"], "1.9.0 的说明")
        self.assertIsNone(whats_new.get_pending_release(state_path=self.state))

    def test_10_stale_pending_older_than_current_is_discarded(self) -> None:
        whats_new.set_last_version("1.7.5", state_path=self.state)
        whats_new.record_pending_release("1.7.6", "旧版说明", state_path=self.state)
        item = whats_new.consume_whats_new(
            "1.8.0", state_path=self.state, changelog_path=self.changelog
        )
        assert item is not None
        self.assertNotEqual(item["notes"], "旧版说明")
        self.assertIn("第一项", item["notes"])
        self.assertIsNone(whats_new.get_pending_release(state_path=self.state))
        # last_version 已是当前版本时，过期 pending 同样丢弃且不展示
        other = self.tmp / "stale-state.json"
        whats_new.set_last_version("1.8.0", state_path=other)
        whats_new.record_pending_release("1.7.6", "旧版说明", state_path=other)
        self.assertIsNone(
            whats_new.consume_whats_new("1.8.0", state_path=other, changelog_path=self.changelog)
        )
        self.assertIsNone(whats_new.get_pending_release(state_path=other))

    # ------------------------------------------------------------------ 容错
    def test_11_corrupt_state_is_reset_without_raising(self) -> None:
        garbage_cases = (
            "{not json",
            "[]",
            '"hello"',
            "null",
            "{}",
            '{"last_version": 123, "pending": {"version": ["x"], "notes": 5}}',
            '{"last_version": "1.8.0", "pending": "oops"}',
            '{"last_version": "1.8.0", "pending": {"version": "", "notes": "no version"}}',
        )
        for idx, garbage in enumerate(garbage_cases):
            with self.subTest(garbage=garbage):
                path = self.tmp / "corrupt" / f"state-{idx}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(garbage, encoding="utf-8")
                # 无效内容按空状态处理；first_run=True 静默并重写为合法状态
                item = whats_new.consume_whats_new(
                    "1.8.0", first_run=True, state_path=path, changelog_path=self.changelog
                )
                self.assertIsNone(item)
                self.assertEqual(whats_new.get_last_version(state_path=path), "1.8.0")
                raw = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(raw["schema"], whats_new.STATE_SCHEMA)
                self.assertEqual(raw["last_version"], "1.8.0")
                self.assertIsNone(raw["pending"])

    def test_12_corrupt_state_without_first_run_falls_back(self) -> None:
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text("{broken", encoding="utf-8")
        item = whats_new.consume_whats_new(
            "1.8.0", state_path=self.state, changelog_path=self.changelog
        )
        assert item is not None
        self.assertIn("第一项", item["notes"])
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "1.8.0")
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["pending"], None)

    # ------------------------------------------------------------------ 长度、版本、路径
    def test_13_notes_are_stripped_and_capped(self) -> None:
        limit = whats_new.MAX_NOTES_CHARS
        long_notes = "  " + "甲" * (limit + 500) + "  "
        whats_new.record_pending_release("1.8.0", long_notes, state_path=self.state)
        pending = whats_new.get_pending_release(state_path=self.state)
        assert pending is not None
        self.assertEqual(len(pending["notes"]), limit)
        self.assertTrue(pending["notes"].endswith("…"))
        item = whats_new.consume_whats_new("1.8.0", state_path=self.state)
        assert item is not None
        self.assertEqual(len(item["notes"]), limit)
        self.assertTrue(item["notes"].endswith("…"))
        # CHANGELOG 小节同样截断
        section = whats_new.changelog_section(
            "2.0.0", "## [2.0.0]\n\n" + "乙" * (limit + 100)
        )
        self.assertEqual(len(section), limit)
        self.assertTrue(section.endswith("…"))

    def test_14_version_normalization(self) -> None:
        self.assertEqual(whats_new.normalize_version(" v1.8.0 "), "1.8.0")
        self.assertEqual(whats_new.normalize_version("V1.8.0"), "1.8.0")
        self.assertEqual(whats_new.normalize_version("1.8.0"), "1.8.0")
        self.assertEqual(whats_new.normalize_version(None), "")
        self.assertEqual(whats_new.normalize_version(""), "")
        # 记录带 v、消费不带 v
        whats_new.record_pending_release("v1.8.0", "说明 A", state_path=self.state)
        item = whats_new.consume_whats_new("1.8.0", state_path=self.state)
        assert item is not None
        self.assertEqual(item["version"], "1.8.0")
        self.assertEqual(item["notes"], "说明 A")
        # 反过来：记录不带 v、消费带 v
        whats_new.record_pending_release("1.8.0", "说明 B", state_path=self.state)
        item2 = whats_new.consume_whats_new("v1.8.0", state_path=self.state)
        assert item2 is not None
        self.assertEqual(item2["version"], "1.8.0")
        self.assertEqual(item2["notes"], "说明 B")
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "1.8.0")

    def test_15_state_path_override_and_atomic_no_leftovers(self) -> None:
        custom = self.tmp / "nested" / "dir" / "notes.json"
        whats_new.record_pending_release("1.8.0", "说明", state_path=custom)
        self.assertTrue(custom.is_file())
        self.assertEqual(sorted(p.name for p in custom.parent.iterdir()), ["notes.json"])
        whats_new.record_pending_release("1.8.0", "更新后的说明", state_path=custom)
        self.assertEqual(sorted(p.name for p in custom.parent.iterdir()), ["notes.json"])
        whats_new.consume_whats_new("1.8.0", state_path=custom)
        self.assertEqual(sorted(p.name for p in custom.parent.iterdir()), ["notes.json"])
        whats_new.set_last_version("1.9.0", state_path=custom)
        self.assertEqual(sorted(p.name for p in custom.parent.iterdir()), ["notes.json"])
        self.assertEqual(whats_new.get_last_version(state_path=custom), "1.9.0")
        self.assertFalse(any(p.name.endswith(".tmp") for p in custom.parent.iterdir()))

    def test_16_default_state_path_reads_config_dir_at_call_time(self) -> None:
        cfg = self.tmp / "cfg"
        with mock.patch.object(app_config, "CONFIG_DIR", cfg):
            self.assertEqual(whats_new.default_state_path(), cfg / "update_notes.json")
            whats_new.record_pending_release("1.8.0", "默认路径说明")
            self.assertTrue((cfg / "update_notes.json").is_file())
            item = whats_new.consume_whats_new("1.8.0")
            assert item is not None
            self.assertEqual(item["notes"], "默认路径说明")
            self.assertEqual(whats_new.get_last_version(), "1.8.0")
        self.assertEqual(sorted(p.name for p in cfg.iterdir()), ["update_notes.json"])

    def test_17_set_last_version_preserves_pending_and_alias_works(self) -> None:
        whats_new.record_pending_release("1.8.0", "说明", state_path=self.state)
        whats_new.set_last_version("1.7.5", state_path=self.state)
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "1.7.5")
        pending = whats_new.get_pending_release(state_path=self.state)
        assert pending is not None
        self.assertEqual(pending["notes"], "说明")
        whats_new.record_installed_version("v1.8.0", state_path=self.state)
        self.assertEqual(whats_new.get_last_version(state_path=self.state), "1.8.0")
        self.assertIsNotNone(whats_new.get_pending_release(state_path=self.state))
        # 手写的精简状态（缺 schema / recorded_at 等）也能读取
        legacy = self.tmp / "handwritten.json"
        legacy.write_text(
            json.dumps(
                {
                    "last_version": "1.7.5",
                    "pending": {"version": "v1.8.0", "notes": "手写记录"},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        item = whats_new.consume_whats_new("1.8.0", state_path=legacy)
        assert item is not None
        self.assertEqual(item["notes"], "手写记录")

    # ------------------------------------------------------------------ CHANGELOG 解析
    def test_18_changelog_section_parsing(self) -> None:
        section = whats_new.changelog_section("1.8.0", _TEST_CHANGELOG)
        self.assertNotIn("## [1.8.0]", section)
        self.assertIn("### 新增功能", section, "### 小标题应原样保留")
        self.assertIn("第一项", section)
        self.assertIn("修了一个问题", section)
        self.assertNotIn("旧的修复说明", section)
        self.assertNotIn("测试版说明", section)
        # v 前缀 / 1.8 与 1.8.0 视作同一版本；CRLF 也可解析
        self.assertEqual(whats_new.changelog_section("v1.8.0", _TEST_CHANGELOG), section)
        self.assertEqual(
            whats_new.changelog_section("1.8", "## [1.8.0] - 日期\n\n内容三\n"), "内容三"
        )
        self.assertEqual(
            whats_new.changelog_section(
                "1.8.0", "## [1.8.0]\r\n\r\n行一\r\n行二\r\n\r\n## [1.7.5]\r\n旧\r\n"
            ),
            "行一\n行二",
        )
        # 不带方括号的标题也支持
        plain = "# 日志\n\n## 2.0.0 - 2027-01-01\n\n内容二\n\n## 1.9.0\n\n内容一\n"
        self.assertEqual(whats_new.changelog_section("2.0.0", plain), "内容二")
        # 预发布小节与正式版不是同一版本
        self.assertEqual(
            whats_new.changelog_section("1.9.0-beta.1", _TEST_CHANGELOG), "测试版说明。"
        )
        self.assertEqual(whats_new.changelog_section("1.9.0", _TEST_CHANGELOG), "")
        # 没有该版本 / 空文本 / 空版本号返回空串，不抛异常
        self.assertEqual(whats_new.changelog_section("0.0.1", _TEST_CHANGELOG), "")
        self.assertEqual(whats_new.changelog_section("1.8.0", ""), "")
        self.assertEqual(whats_new.changelog_section("", _TEST_CHANGELOG), "")
        # 从文件读取（changelog_path 注入）
        self.assertEqual(
            whats_new.changelog_section("1.7.5", changelog_path=self.changelog),
            "旧的修复说明。\n\n### 其它\n- 旧版本独有内容。",
        )
        self.assertEqual(
            whats_new.changelog_section("1.7.5", changelog_path=self.tmp / "missing.md"), ""
        )

    def test_19_real_bundled_changelog_is_readable(self) -> None:
        # 源码运行时应能找到项目根目录的 CHANGELOG.md
        self.assertTrue(whats_new.read_changelog_text().strip())
        notes = whats_new.changelog_section("1.8.0")
        self.assertTrue(notes, "随包 CHANGELOG.md 中应有 1.8.0 小节")
        self.assertNotIn("## [1.8.0]", notes)
        self.assertNotIn("## [1.7.5]", notes)
        self.assertEqual(whats_new.changelog_section("v1.8.0"), notes)


if __name__ == "__main__":
    unittest.main(verbosity=2)
