"""自动更新自测：版本比较、GitHub Release 解析、下载/解压、替换脚本。

全部走本地 HTTP 服务，不访问 GitHub。
"""
from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.update import (  # noqa: E402
    ReleaseInfo,
    _pick_asset,
    _release_from_dict,
    check_for_update,
    download_asset,
    extract_zip,
    install_update,
    is_newer,
    parse_sha256_text,
    parse_version,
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
