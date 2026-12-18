"""诊断信息自测（app.diagnostics + main 的 --diagnostics 接入）。

覆盖：
- 模块不导入 Qt（子进程拦截 PySide6 导入，模拟仅 numpy 的 CI）；
- collect_diagnostics 字段完整、可 JSON 序列化、各子项失败时不抛异常；
- _mask_user_path 遮蔽 Windows 用户名段；
- tail_log 读取中文 UTF-8 日志尾部 / 缺失文件 / 0 行 / 坏字节；
- format_diagnostics 含版本行；write_diagnostics_zip 的 zip 布局与默认路径；
- 日志尾部与 recent_errors 计数；收集/格式化/读日志失败时仍能写出 zip；
- CLI：``python -m app.main --diagnostics [PATH]`` 在无 Qt 平台下退出码 0 并输出 zip 路径。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config as app_config  # noqa: E402
import app.diagnostics as diag  # noqa: E402
from app.diagnostics import (  # noqa: E402
    _mask_user_path,
    collect_diagnostics,
    format_diagnostics,
    tail_log,
    write_diagnostics_zip,
)

_ZIP_NAMES = {"diagnostics.txt", "app.log.tail.txt", "diagnostics.json"}
_REQUIRED_KEYS = {
    "version",
    "app_name",
    "platform",
    "python",
    "frozen",
    "qt",
    "models",
    "models_dir",
    "config_dir",
    "gpu",
    "recent_errors",
}

#: 模拟“只有 numpy、没有 PySide6”的 CI
_BLOCK_QT_PREAMBLE = (
    "import sys\n"
    "class _BlockQt:\n"
    "    def find_spec(self, fullname, path=None, target=None):\n"
    "        if fullname == 'PySide6' or fullname.startswith('PySide6.'):\n"
    "            raise ModuleNotFoundError('PySide6 blocked for no-qt test')\n"
    "        return None\n"
    "sys.meta_path.insert(0, _BlockQt())\n"
)


def _subprocess_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    if extra:
        env.update(extra)
    return env


def _run_python(code: str, env: dict[str, str], timeout: float = 90.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


class MaskPathTest(unittest.TestCase):
    def test_mask_windows_user_segments(self) -> None:
        cases = [
            (
                r"C:\Users\alice\AppData\Roaming\SimulTranslate",
                r"C:\Users\***\AppData\Roaming\SimulTranslate",
            ),
            (
                r"C:\Users\alice\AppData\Local\SimulTranslate\models",
                r"C:\Users\***\AppData\Local\SimulTranslate\models",
            ),
            (r"C:\Users\alice", r"C:\Users\***"),
            (
                r"C:\Documents and Settings\bob\Application Data\SimulTranslate",
                r"C:\Documents and Settings\***\Application Data\SimulTranslate",
            ),
            (
                "C:/Users/Carol/AppData/Roaming/SimulTranslate",
                "C:/Users/***/AppData/Roaming/SimulTranslate",
            ),
            (r"\\server\share\Users\dave\file.txt", r"\\server\share\Users\***\file.txt"),
            (r"C:\Users\***\AppData", r"C:\Users\***\AppData"),  # 已遮蔽的保持不变
            (r"D:\翻译\models\opus", r"D:\翻译\models\opus"),  # 无用户目录段：原样
            ("", ""),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(_mask_user_path(raw), expected)

    def test_mask_handles_none_and_multiple_segments(self) -> None:
        self.assertEqual(_mask_user_path(None), "")
        masked = _mask_user_path(r"C:\Users\alice\copy\Users\bob\x")
        self.assertEqual(masked, r"C:\Users\***\copy\Users\***\x")
        self.assertNotIn("alice", masked)
        self.assertNotIn("bob", masked)

    def test_mask_is_case_insensitive(self) -> None:
        masked = _mask_user_path(r"C:\users\Alice\AppData")
        self.assertEqual(masked, r"C:\users\***\AppData")


class TailLogTest(unittest.TestCase):
    def test_missing_empty_and_zero_lines(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-tail-test-") as td:
            tmp = Path(td)
            self.assertEqual(tail_log(tmp / "not-exists.log"), "")
            self.assertEqual(tail_log(None, 0), "")
            empty = tmp / "empty.log"
            empty.write_text("", encoding="utf-8")
            self.assertEqual(tail_log(empty, 10), "")
            self.assertEqual(tail_log(tmp, 10), "")  # 目录而非文件

    def test_last_200_of_300_utf8_lines(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-tail-test-") as td:
            log = Path(td) / "app.log"
            lines = [f"2026-12-18 10:00:00,000 INFO app.test: 第{i:03d}行 中文日志 🚀" for i in range(300)]
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")

            tail = tail_log(log, 200)
            got = tail.splitlines()
            self.assertEqual(len(got), 200)
            self.assertEqual(got[0], lines[100])
            self.assertEqual(got[-1], lines[-1])
            self.assertTrue(tail.endswith("\n"))
            self.assertIn("中文日志", tail)
            self.assertNotIn("第099行", tail)

            self.assertEqual(tail_log(log, 5).splitlines(), lines[-5:])
            self.assertEqual(tail_log(log, 1000).splitlines(), lines)
            # 字符串路径也接受
            self.assertEqual(len(tail_log(str(log), 30).splitlines()), 30)

    def test_bad_utf8_bytes_are_replaced_not_raised(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-tail-test-") as td:
            log = Path(td) / "app.log"
            log.write_bytes(b"first ok\n" + b"bad \xff\xfe bytes\n" + "中文行\n".encode("utf-8"))
            tail = tail_log(log, 10)
            self.assertIsInstance(tail, str)
            self.assertIn("中文行", tail)
            self.assertIn("first ok", tail)


class CollectDiagnosticsTest(unittest.TestCase):
    def test_fields_and_json_serializable(self) -> None:
        data = collect_diagnostics()
        self.assertIsInstance(data, dict)
        missing = _REQUIRED_KEYS - set(data)
        self.assertFalse(missing, f"缺少字段：{missing}")
        self.assertEqual(data["version"], app_config.VERSION)
        self.assertEqual(data["app_name"], app_config.APP_NAME)
        self.assertIsInstance(data["platform"], str)
        self.assertTrue(data["platform"])
        self.assertIsInstance(data["python"], str)
        self.assertEqual(data["python"], sys.version.replace("\n", " "))
        self.assertIsInstance(data["frozen"], bool)
        self.assertIsInstance(data["qt"], str)
        self.assertIsInstance(data["gpu"], str)
        self.assertIsInstance(data["models"], dict)
        self.assertIsInstance(data["models_dir"], str)
        self.assertIsInstance(data["config_dir"], str)
        self.assertIsInstance(data["recent_errors"], int)
        self.assertGreaterEqual(data["recent_errors"], 0)

        # 纯数据：能 JSON 往返
        text = json.dumps(data, ensure_ascii=False)
        self.assertEqual(json.loads(text), data)

        # 隐私：不含完整配置字段 / 密钥
        payload = text.lower()
        for forbidden in ("glossary_path", "api_key", "apikey", "device_id", "sk-"):
            self.assertNotIn(forbidden, payload)

    def test_paths_are_masked(self) -> None:
        data = collect_diagnostics()
        # 构造带用户名的原始路径后应被遮蔽（无论当前机器用户名是什么）
        raw = r"C:\Users\someuser\AppData\Roaming\SimulTranslate"
        masked = _mask_user_path(raw)
        self.assertNotIn("someuser", masked)
        # 真实字段里的用户名段同样不能出现（字段值是字符串且不含 "\Users\<名字>\" 形式）
        for key in ("models_dir", "config_dir"):
            value = data.get(key) or ""
            self.assertIsInstance(value, str)
            self.assertIsNone(
                re.search(r"(?i)(Users|Documents and Settings)[\\/][^\\/*][^\\/]*", value),
                f"{key} 疑似未遮蔽用户名：{value!r}",
            )

    def test_section_failures_do_not_raise(self) -> None:
        with (
            mock.patch.object(diag, "_gpu_summary", side_effect=RuntimeError("gpu boom")),
            mock.patch.object(app_config, "model_status", side_effect=RuntimeError("models boom")),
            mock.patch.object(diag, "_disk_usage_for_models", side_effect=OSError("disk boom")),
            mock.patch.object(diag, "tail_log", side_effect=RuntimeError("log boom")),
        ):
            data = collect_diagnostics()
        self.assertIsInstance(data, dict)
        self.assertEqual(data["version"], app_config.VERSION)
        self.assertEqual(data["models"], {})
        self.assertEqual(data["gpu"], "")
        self.assertIsNone(data["models_disk_free_bytes"])
        self.assertIsNone(data["models_disk_free_gb"])
        self.assertEqual(data["recent_errors"], 0)
        self.assertEqual(json.loads(json.dumps(data, ensure_ascii=False)), data)

    def test_qt_version_field(self) -> None:
        try:
            import PySide6

            expected = str(getattr(PySide6, "__version__", ""))
        except Exception:  # noqa: BLE001 - 无 Qt 环境
            expected = ""
        data = collect_diagnostics()
        self.assertEqual(data["qt"], expected)


class FormatDiagnosticsTest(unittest.TestCase):
    def test_report_contains_version_and_sections(self) -> None:
        text = format_diagnostics(collect_diagnostics())
        self.assertIsInstance(text, str)
        self.assertIn("诊断报告", text)
        self.assertIn(f"应用版本: {app_config.VERSION}", text)
        for section in ("[基本信息]", "[模型与目录]", "[最近日志]"):
            self.assertIn(section, text)

    def test_accepts_none_and_partial_dicts(self) -> None:
        text_none = format_diagnostics(None)
        self.assertIn("诊断报告", text_none)
        self.assertIn(app_config.VERSION, text_none)

        text_empty = format_diagnostics({})
        self.assertIn("诊断报告", text_empty)
        self.assertIsInstance(text_empty, str)

        # 非预期类型也不应崩
        weird = {
            "version": "9.9.9",
            "models": {"asr": True, "mt": False, "extra": "未知状态"},
            "gpu": {"summary": "x"},
            "recent_errors": 3,
            "frozen": True,
        }
        text_weird = format_diagnostics(weird)
        self.assertIn("9.9.9", text_weird)
        self.assertIn("asr: 就绪", text_weird)
        self.assertIn("mt: 缺失", text_weird)
        self.assertIsInstance(format_diagnostics("not-a-dict"), str)  # type: ignore[arg-type]


class WriteDiagnosticsZipTest(unittest.TestCase):
    def test_custom_dest_contents_and_layout(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-diag-test-") as td:
            dest = Path(td) / "nested" / "deeper" / "my-diag.zip"
            returned = write_diagnostics_zip(dest, log_lines=30)
            self.assertIsInstance(returned, Path)
            self.assertEqual(returned, dest)
            self.assertTrue(dest.is_file())
            with zipfile.ZipFile(dest) as zf:
                self.assertIsNone(zf.testzip())
                self.assertEqual(set(zf.namelist()), _ZIP_NAMES)
                report = zf.read("diagnostics.txt").decode("utf-8")
                tail = zf.read("app.log.tail.txt").decode("utf-8")
                data = json.loads(zf.read("diagnostics.json").decode("utf-8"))
            self.assertIsInstance(data, dict)
            self.assertEqual(data.get("version"), app_config.VERSION)
            self.assertTrue(_REQUIRED_KEYS.issubset(set(data)))
            self.assertIn(f"应用版本: {app_config.VERSION}", report)
            self.assertIsInstance(tail, str)

    def test_tail_and_recent_errors_use_log_dir_and_log_lines(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-diag-log-") as td:
            tmp = Path(td)
            log_dir = tmp / "logs"
            log_dir.mkdir()
            # 300 行：前 5 行 ERROR（在最近 200 行之外）；100..106 共 7 行 ERROR（在尾部之内）
            rows = []
            for i in range(300):
                level = "ERROR" if (i < 5 or 100 <= i < 107) else "INFO"
                rows.append(f"2026-12-18 10:00:{i % 60:02d},000 {level} app.test: 第{i:03d}行 中文日志")
            (log_dir / "app.log").write_text("\n".join(rows) + "\n", encoding="utf-8")

            with mock.patch.object(app_config, "LOG_DIR", log_dir):
                data = collect_diagnostics()
                self.assertEqual(data["recent_errors"], 7, "只统计最近 200 行里的 ERROR")
                dest = tmp / "out.zip"
                write_diagnostics_zip(dest, log_lines=200)

            with zipfile.ZipFile(dest) as zf:
                tail = zf.read("app.log.tail.txt").decode("utf-8")
                zdata = json.loads(zf.read("diagnostics.json").decode("utf-8"))
            got = tail.splitlines()
            self.assertEqual(len(got), 200)
            self.assertEqual(got[0], rows[100])
            self.assertEqual(got[-1], rows[-1])
            self.assertIn("中文日志", tail)
            self.assertNotIn("第000行", tail)
            self.assertNotIn("第099行", tail)
            self.assertEqual(zdata.get("recent_errors"), 7)

    def test_log_lines_parameter_limits_tail(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-diag-log-") as td:
            tmp = Path(td)
            log_dir = tmp / "logs"
            log_dir.mkdir()
            (log_dir / "app.log").write_text(
                "\n".join(f"line-{i}" for i in range(50)) + "\n", encoding="utf-8"
            )
            dest = tmp / "small.zip"
            with mock.patch.object(app_config, "LOG_DIR", log_dir):
                write_diagnostics_zip(dest, log_lines=7)
            with zipfile.ZipFile(dest) as zf:
                tail = zf.read("app.log.tail.txt").decode("utf-8")
            self.assertEqual(tail.splitlines(), [f"line-{i}" for i in range(43, 50)])

    def test_section_failures_still_produce_zip(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-diag-fail-") as td:
            dest = Path(td) / "degraded.zip"
            with (
                mock.patch.object(diag, "collect_diagnostics", side_effect=RuntimeError("collect")),
                mock.patch.object(diag, "format_diagnostics", side_effect=RuntimeError("format")),
                mock.patch.object(diag, "tail_log", side_effect=RuntimeError("tail")),
            ):
                returned = write_diagnostics_zip(dest, log_lines=10)
            self.assertEqual(returned, dest)
            with zipfile.ZipFile(dest) as zf:
                self.assertEqual(set(zf.namelist()), _ZIP_NAMES)
                self.assertEqual(json.loads(zf.read("diagnostics.json").decode("utf-8")), {})
                self.assertEqual(zf.read("app.log.tail.txt").decode("utf-8"), "")
                self.assertIn("诊断报告", zf.read("diagnostics.txt").decode("utf-8"))

    def test_default_dest_is_temp_with_timestamp_name(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-diag-tmp-") as td:
            fake_tempfile = types.SimpleNamespace(gettempdir=lambda: td)
            with mock.patch.object(diag, "tempfile", fake_tempfile):
                z1 = write_diagnostics_zip(None, log_lines=5)
                z2 = write_diagnostics_zip("", log_lines=5)
            for z in (z1, z2):
                self.assertIsInstance(z, Path)
                self.assertEqual(z.parent, Path(td))
                self.assertRegex(z.name, r"^SimulTranslate-diagnostics-\d{8}-\d{6}\.zip$")
                self.assertTrue(z.is_file())
                with zipfile.ZipFile(z) as zf:
                    self.assertEqual(set(zf.namelist()), _ZIP_NAMES)

    def test_zip_write_failure_propagates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-diag-bad-") as td:
            blocker = Path(td) / "not-a-dir"
            blocker.write_text("x", encoding="utf-8")
            with self.assertRaises(OSError):
                write_diagnostics_zip(blocker / "diag.zip", log_lines=5)


class CliIntegrationTest(unittest.TestCase):
    def test_main_parse_args_diagnostics(self) -> None:
        from app.main import parse_args

        self.assertIsNone(parse_args([]).diagnostics)
        self.assertEqual(parse_args(["--diagnostics"]).diagnostics, "")
        self.assertEqual(parse_args(["--diagnostics", "C:/tmp/a.zip"]).diagnostics, "C:/tmp/a.zip")
        parsed = parse_args(["--diagnostics", "x.zip", "--offscreen"])
        self.assertEqual(parsed.diagnostics, "x.zip")
        self.assertTrue(parsed.offscreen)
        self.assertIsNone(parse_args(["--offscreen"]).diagnostics)
        # 原有开关保持不变
        self.assertTrue(parse_args(["--live"]).live)
        self.assertEqual(parse_args(["--src", "zh"]).src, "zh")

    def test_cli_diagnostics_with_explicit_path_exits_before_qt(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-diag-cli-") as td:
            tmp = Path(td)
            dest = tmp / "out" / "diag_cli.zip"
            env = _subprocess_env(
                {
                    "APPDATA": str(tmp / "appdata"),
                    "LOCALAPPDATA": str(tmp / "localappdata"),
                    "SIMULTRANS_MODELS": str(tmp / "models"),
                    # 故意给一个不存在的平台插件：若创建了 QApplication，进程会直接失败
                    "QT_QPA_PLATFORM": "simul-no-such-platform",
                }
            )
            res = subprocess.run(
                [sys.executable, "-X", "utf8", "-m", "app.main", "--diagnostics", str(dest)],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
            self.assertEqual(res.returncode, 0, f"stdout={res.stdout!r} stderr={res.stderr!r}")
            self.assertTrue(dest.is_file(), f"zip 未生成：stdout={res.stdout!r} stderr={res.stderr!r}")
            printed = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            self.assertTrue(printed, f"stdout 未打印 zip 路径：{res.stdout!r}")
            self.assertEqual(Path(printed[-1]), dest)
            with zipfile.ZipFile(dest) as zf:
                self.assertEqual(set(zf.namelist()), _ZIP_NAMES)
                data = json.loads(zf.read("diagnostics.json").decode("utf-8"))
            self.assertEqual(data.get("version"), app_config.VERSION)
            # 日志应已按轮转方式写入临时 APPDATA 下的 logs/app.log
            self.assertTrue((tmp / "appdata" / app_config.APP_NAME / "logs" / "app.log").is_file())

    def test_cli_diagnostics_without_path_uses_temp(self) -> None:
        with tempfile.TemporaryDirectory(prefix="simul-diag-cli2-") as td:
            tmp = Path(td)
            temp_root = tmp / "tempdir"
            temp_root.mkdir()
            env = _subprocess_env(
                {
                    "APPDATA": str(tmp / "appdata"),
                    "LOCALAPPDATA": str(tmp / "localappdata"),
                    "SIMULTRANS_MODELS": str(tmp / "models"),
                    "TEMP": str(temp_root),
                    "TMP": str(temp_root),
                    "TMPDIR": str(temp_root),
                    "QT_QPA_PLATFORM": "simul-no-such-platform",
                }
            )
            res = subprocess.run(
                [sys.executable, "-X", "utf8", "-m", "app.main", "--diagnostics"],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
            self.assertEqual(res.returncode, 0, f"stdout={res.stdout!r} stderr={res.stderr!r}")
            printed = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
            self.assertTrue(printed, f"stdout 未打印 zip 路径：{res.stdout!r}")
            zpath = Path(printed[-1])
            self.assertEqual(zpath.parent.resolve(), temp_root.resolve())
            self.assertRegex(zpath.name, r"^SimulTranslate-diagnostics-\d{8}-\d{6}\.zip$")
            self.assertTrue(zpath.is_file())
            with zipfile.ZipFile(zpath) as zf:
                self.assertEqual(set(zf.namelist()), _ZIP_NAMES)


class NoQtImportTest(unittest.TestCase):
    def test_diagnostics_import_and_export_without_pyside6(self) -> None:
        """子进程拦截 PySide6：导入/收集/格式化/导出全部可用，且没有加载 Qt。"""
        script = (
            _BLOCK_QT_PREAMBLE
            + "import json, os, tempfile, zipfile\n"
            + "sys.path.insert(0, os.getcwd())\n"
            + "from app.diagnostics import collect_diagnostics, format_diagnostics, tail_log, write_diagnostics_zip\n"
            + "assert 'PySide6' not in sys.modules, 'importing diagnostics must not import Qt'\n"
            + "data = collect_diagnostics()\n"
            + "assert isinstance(data, dict) and data.get('version'), data\n"
            + "assert data.get('qt') == '', data.get('qt')\n"
            + "json.dumps(data, ensure_ascii=False)\n"
            + "text = format_diagnostics(data)\n"
            + "assert '诊断报告' in text\n"
            + "assert isinstance(tail_log(None, 5), str)\n"
            + "out = os.path.join(tempfile.mkdtemp(prefix='simul-diag-noqt-'), 'diag.zip')\n"
            + "zp = write_diagnostics_zip(out, log_lines=20)\n"
            + "with zipfile.ZipFile(zp) as zf:\n"
            + "    assert set(zf.namelist()) == {'diagnostics.txt', 'app.log.tail.txt', 'diagnostics.json'}, zf.namelist()\n"
            + "    json.loads(zf.read('diagnostics.json').decode('utf-8'))\n"
            + "assert 'PySide6' not in sys.modules, 'diagnostics export must not import Qt'\n"
            + "print('OK')\n"
        )
        res = _run_python(script, _subprocess_env())
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout!r} stderr={res.stderr!r}")
        self.assertIn("OK", res.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
