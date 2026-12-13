"""自动更新自测：版本比较、GitHub Release 解析、下载/解压、替换脚本。

全部走本地 HTTP 服务，不访问 GitHub。
"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.update import (  # noqa: E402
    ReleaseInfo,
    check_for_update,
    download_asset,
    extract_zip,
    install_update,
    is_newer,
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

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/releases/latest"):
            data = json.dumps(self.release).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        elif self.path.startswith("/asset.zip"):
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(self.asset)))
            self.end_headers()
            self.wfile.write(self.asset)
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
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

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


if __name__ == "__main__":
    unittest.main(verbosity=2)
