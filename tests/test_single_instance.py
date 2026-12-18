"""单实例保护自测（app.single_instance）。

覆盖：
- 模块常量与“无 PySide6 时降级放行”（CI 仅 numpy 环境，通过导入拦截模拟）；
- 同进程互斥：第一个实例拿到锁，第二个返回 False；
- 第二个实例 notify_existing() 成功，主实例回调被触发（show / 仅 show 前缀 / 分片 / 垃圾数据忽略）；
- 没有主实例监听时 notify_existing() 返回 False；
- release() 可重复调用，释放后可重新获取并再次被唤起；
- 跨进程：子进程主实例 + 子进程第二实例，真实走 QLocalServer / QLocalSocket。

PySide6 缺失或无法创建 QApplication 时，依赖 Qt 的用例自动 skip。
"""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.single_instance import SERVER_NAME, SHARED_KEY, SingleInstance  # noqa: E402


def _has_qt() -> bool:
    try:
        import PySide6  # noqa: F401
        from PySide6.QtNetwork import QLocalServer, QLocalSocket  # noqa: F401

        return True
    except Exception:  # noqa: BLE001 - CI 只有 numpy
        return False


_HAS_QT = _has_qt()

#: 跨进程自测用的子进程脚本（主实例）：打印 ACQUIRED -> 等 CALLBACK -> 退出
_CHILD_PRIMARY = r"""
import os, sys, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
key, server = sys.argv[1], sys.argv[2]
wait_s = float(sys.argv[3]) if len(sys.argv) > 3 else 12.0
from PySide6.QtWidgets import QApplication
from app.single_instance import SingleInstance
app = QApplication(["single-instance-primary-test"])
inst = SingleInstance("SimulTranslateTest", shared_key=key, server_name=server)
if not inst.try_acquire():
    print("BUSY", flush=True)
    sys.exit(3)
print("ACQUIRED", flush=True)
calls = []
def on_show():
    calls.append(1)
    print("CALLBACK", flush=True)
inst.listen(on_show)
deadline = time.monotonic() + wait_s
while not calls and time.monotonic() < deadline:
    app.processEvents()
    time.sleep(0.01)
inst.release()
sys.exit(0 if calls else 4)
"""

#: 跨进程自测用的子进程脚本（第二个实例）：拿不到锁 -> notify_existing() -> 退出
_CHILD_NOTIFY = r"""
import os, sys, time
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
key, server = sys.argv[1], sys.argv[2]
from PySide6.QtWidgets import QApplication
from app.single_instance import SingleInstance
app = QApplication(["single-instance-notify-test"])
inst = SingleInstance("SimulTranslateTest", shared_key=key, server_name=server)
if inst.try_acquire():
    print("UNEXPECTED_PRIMARY", flush=True)
    inst.release()
    sys.exit(3)
ok = inst.notify_existing(timeout_ms=1500)
print("NOTIFIED" if ok else "NOTIFY_FAILED", flush=True)
sys.exit(0 if ok else 4)
"""

#: 模拟“仅 numpy、没有 PySide6”的 CI：用 meta_path 拦截 PySide6 导入
_BLOCK_QT_PREAMBLE = (
    "import sys\n"
    "class _BlockQt:\n"
    "    def find_spec(self, fullname, path=None, target=None):\n"
    "        if fullname == 'PySide6' or fullname.startswith('PySide6.'):\n"
    "            raise ModuleNotFoundError('PySide6 blocked for no-qt test')\n"
    "        return None\n"
    "sys.meta_path.insert(0, _BlockQt())\n"
)


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _ensure_qapp():
    """创建（或复用）QApplication；优先 offscreen，不依赖可见桌面。"""
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is not None:
        return app
    prev = os.environ.get("QT_QPA_PLATFORM")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        app = QApplication(["simultranslate-unittest"])
    finally:
        # 平台插件只在创建时读取；创建后恢复环境变量，避免影响同进程的其它测试
        if prev is None:
            os.environ.pop("QT_QPA_PLATFORM", None)
        else:
            os.environ["QT_QPA_PLATFORM"] = prev
    return app


class NoQtFallbackTest(unittest.TestCase):
    """不依赖真实 Qt：常量 + 模拟无 PySide6 的降级行为（任何环境都可运行）。"""

    def test_module_constants(self) -> None:
        self.assertEqual(SHARED_KEY, "SimulTranslate.Instance.v1")
        self.assertEqual(SERVER_NAME, "SimulTranslate.Instance.v1.sock")

    def test_degrades_gracefully_without_pyside6(self) -> None:
        script = (
            _BLOCK_QT_PREAMBLE
            + "import os\n"
            + "sys.path.insert(0, os.getcwd())\n"
            + "from app.single_instance import SingleInstance\n"
            + "assert 'PySide6' not in sys.modules, 'importing single_instance must not import Qt'\n"
            + "a = SingleInstance('SimulTranslateTest')\n"
            + "assert a.try_acquire() is True, 'no Qt: must allow startup'\n"
            + "assert a.is_degraded is True\n"
            + "assert a.notify_existing(timeout_ms=50) is False\n"
            + "called = []\n"
            + "a.listen(lambda: called.append(1))\n"  # 无 Qt：仅登记回调，不抛异常
            + "a.release()\n"
            + "a.release()\n"
            + "assert 'PySide6' not in sys.modules\n"
            + "print('OK')\n"
        )
        res = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", script],
            cwd=str(ROOT),
            env=_child_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(res.returncode, 0, f"stdout={res.stdout!r} stderr={res.stderr!r}")
        self.assertIn("OK", res.stdout)


@unittest.skipUnless(_HAS_QT, "PySide6 未安装或缺少 QtNetwork，跳过依赖 Qt 的单实例用例")
class SingleInstanceQtTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            cls.app = _ensure_qapp()
        except Exception as exc:  # noqa: BLE001 - 无可用平台插件时跳过
            raise unittest.SkipTest(f"无法创建 QApplication：{exc}")

    def setUp(self) -> None:
        tag = uuid.uuid4().hex
        # 每组用例独立键名：即使本机正开着正式实例也不会冲突
        self.key = f"SimulTranslate.Test.{tag}"
        self.server = f"SimulTranslate.Test.{tag}.sock"
        self._guards: list[SingleInstance] = []

    def tearDown(self) -> None:
        for inst in reversed(self._guards):
            try:
                inst.release()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------ 辅助
    def _make(self) -> SingleInstance:
        inst = SingleInstance("SimulTranslateTest", shared_key=self.key, server_name=self.server)
        self._guards.append(inst)
        return inst

    def _pump_until(self, predicate, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        self.app.processEvents()
        return bool(predicate())

    def _raw_send(self, data: bytes) -> None:
        """绕过 SingleInstance，直接用 QLocalSocket 发送原始字节。"""
        from PySide6.QtNetwork import QLocalSocket

        sock = QLocalSocket()
        sock.connectToServer(self.server)
        self.assertTrue(sock.waitForConnected(1500), f"连接失败：{sock.errorString()}")
        sock.write(data)
        sock.flush()
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            self.app.processEvents()
            if sock.bytesToWrite() <= 0:
                break
            time.sleep(0.005)
        sock.disconnectFromServer()
        self._pump_until(lambda: False, timeout=0.08)

    # ------------------------------------------------------------ 用例
    def test_acquire_mutex_notify_and_callback(self) -> None:
        first = self._make()
        second = self._make()
        calls: list[str] = []

        self.assertTrue(first.try_acquire(), "第一个实例应拿到锁")
        self.assertTrue(first.is_primary)
        self.assertFalse(first.is_degraded)
        first.listen(lambda: calls.append("show"))
        self.assertTrue(first.is_listening, "主实例应成功启动本地监听")

        # 第二个实例：拿不到锁
        self.assertFalse(second.try_acquire(), "已有主实例时第二个实例必须失败")
        self.assertFalse(second.is_primary)
        # 主实例自己再次 try_acquire 保持 True（幂等）
        self.assertTrue(first.try_acquire())

        # 第二个实例通知主实例：发送成功，主实例回调在事件循环里触发
        self.assertTrue(second.notify_existing(timeout_ms=1500))
        self.assertTrue(self._pump_until(lambda: len(calls) == 1), f"回调未触发：{calls!r}")
        # 再通知一次仍能唤起（每次新连接都触发）
        self.assertTrue(second.notify_existing(timeout_ms=1500))
        self.assertTrue(self._pump_until(lambda: len(calls) == 2), f"第二次回调未触发：{calls!r}")

    def test_release_is_idempotent_and_allows_reacquire(self) -> None:
        first = self._make()
        second = self._make()
        calls: list[str] = []

        def on_show() -> None:
            calls.append("show")

        self.assertTrue(first.try_acquire())
        first.listen(on_show)
        first.listen(on_show)  # 同一回调重复 listen 只保留一次
        self.assertFalse(second.try_acquire())

        # 释放可重复调用
        first.release()
        first.release()
        self.assertFalse(first.is_primary)
        self.assertFalse(first.is_listening)

        # 释放后原对象可以重新获取；监听自动重新启动，回调不重复注册
        self.assertTrue(first.try_acquire(), "主实例释放后应能重新获取锁")
        self.assertTrue(first.is_listening, "重新获取后应自动恢复监听")
        first.listen(on_show)
        self.assertTrue(second.notify_existing(timeout_ms=1500))
        self.assertTrue(self._pump_until(lambda: len(calls) >= 1), "重新获取后回调未触发")
        self._pump_until(lambda: False, timeout=0.1)
        self.assertEqual(calls, ["show"], "同一回调重复 listen 不应重复触发")
        first.release()

        # 旧主实例释放后，另一个对象可以接过锁
        self.assertTrue(second.try_acquire(), "释放后第二个对象应能获取锁")
        self.assertTrue(second.is_primary)
        second.release()

    def test_notify_without_primary_returns_false(self) -> None:
        inst = self._make()
        t0 = time.monotonic()
        self.assertFalse(inst.notify_existing(timeout_ms=150))
        self.assertLess(time.monotonic() - t0, 2.0, "连接不存在的端点应快速失败")

    def test_only_messages_starting_with_show_trigger_callback(self) -> None:
        first = self._make()
        calls: list[str] = []
        self.assertTrue(first.try_acquire())
        first.listen(lambda: calls.append("show"))
        self.assertTrue(first.is_listening)

        # 非 show 开头：忽略，不触发
        self._raw_send(b"ping")
        self._pump_until(lambda: False, timeout=0.15)
        self.assertEqual(calls, [], "非 show 消息不应触发回调")

        # show 前缀 + 附加内容：触发一次
        self._raw_send(b"show\n")
        self.assertTrue(self._pump_until(lambda: len(calls) == 1), f"show 消息未触发：{calls!r}")

        # 分片到达：先 "sh" 再 "ow"，拼起来后触发一次
        from PySide6.QtNetwork import QLocalSocket

        sock = QLocalSocket()
        sock.connectToServer(self.server)
        self.assertTrue(sock.waitForConnected(1500))
        sock.write(b"sh")
        sock.flush()
        self._pump_until(lambda: False, timeout=0.15)
        self.assertEqual(calls, ["show"], "不完整的消息不应触发回调")
        sock.write(b"ow")
        sock.flush()
        deadline = time.monotonic() + 1.5
        while sock.bytesToWrite() > 0 and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        sock.disconnectFromServer()
        self.assertTrue(self._pump_until(lambda: len(calls) == 2), f"分片消息未触发：{calls!r}")
        self._pump_until(lambda: False, timeout=0.1)
        self.assertEqual(calls, ["show", "show"])

    def test_listen_before_acquire_registers_callback(self) -> None:
        first = self._make()
        second = self._make()
        calls: list[int] = []
        # 先 listen（尚未 acquire）：只登记回调，不启动监听
        first.listen(lambda: calls.append(1))
        self.assertFalse(first.is_listening)
        self.assertTrue(first.try_acquire())
        # 获取成功后自动开始监听
        self.assertTrue(first.is_listening, "先 listen 后 acquire 应自动开始监听")
        self.assertFalse(second.try_acquire())
        self.assertTrue(second.notify_existing(timeout_ms=1500))
        self.assertTrue(self._pump_until(lambda: len(calls) == 1), f"回调未触发：{calls!r}")

    def test_callback_exception_does_not_break_listener(self) -> None:
        first = self._make()
        second = self._make()
        calls: list[str] = []

        def boom() -> None:
            calls.append("boom")
            raise RuntimeError("模拟 UI 回调异常")

        self.assertTrue(first.try_acquire())
        first.listen(boom)
        first.listen(lambda: calls.append("ok"))
        self.assertFalse(second.try_acquire())
        # 回调异常只记日志（assertLogs 同时避免测试输出里出现预期内的 traceback）
        with self.assertLogs("app.single_instance", level="ERROR") as captured:
            self.assertTrue(second.notify_existing(timeout_ms=1500))
            self.assertTrue(
                self._pump_until(lambda: len(calls) >= 2), f"回调异常后应继续调用后续回调：{calls!r}"
            )
            # 监听仍可用
            self.assertTrue(second.notify_existing(timeout_ms=1500))
            self.assertTrue(
                self._pump_until(lambda: len(calls) >= 4), f"监听服务不应被回调异常破坏：{calls!r}"
            )
        self.assertTrue(
            any("单实例唤起回调执行失败" in line for line in captured.output), captured.output
        )

    def test_cross_process_notify(self) -> None:
        """真实跨进程：子进程主实例拿锁并监听；第二个子进程 notify 成功后退出。"""
        tag = uuid.uuid4().hex
        key = f"SimulTranslate.XProc.{tag}"
        server = f"SimulTranslate.XProc.{tag}.sock"
        env = _child_env()
        primary = None
        lines: queue.Queue[str] = queue.Queue()
        reader: threading.Thread | None = None

        def _read_stdout(pipe) -> None:
            try:
                for raw in iter(pipe.readline, ""):
                    lines.put(raw.rstrip("\r\n"))
            except Exception:  # noqa: BLE001 - 管道关闭
                pass
            finally:
                try:
                    pipe.close()
                except Exception:  # noqa: BLE001
                    pass

        def _wait_line(expected: str, timeout: float) -> tuple[bool, list[str]]:
            """后台线程读 stdout，这里带超时地等某一行（避免 readline 永久阻塞）。"""
            seen: list[str] = []
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False, seen
                try:
                    line = lines.get(timeout=min(0.2, remaining))
                except queue.Empty:
                    continue
                seen.append(line)
                if line.strip() == expected:
                    return True, seen

        def _primary_stderr() -> str:
            try:
                if primary is not None and primary.stderr is not None:
                    return primary.stderr.read()
            except Exception:  # noqa: BLE001
                pass
            return ""

        try:
            primary = subprocess.Popen(
                [sys.executable, "-X", "utf8", "-c", _CHILD_PRIMARY, key, server],
                cwd=str(ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            assert primary.stdout is not None
            reader = threading.Thread(target=_read_stdout, args=(primary.stdout,), daemon=True)
            reader.start()
            ok, seen = _wait_line("ACQUIRED", 20.0)
            if not ok:
                try:
                    primary.kill()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    primary.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    pass
                if reader is not None:
                    reader.join(timeout=2)
                self.fail(
                    f"主实例未就绪：rc={primary.poll()} seen={seen!r} err={_primary_stderr()!r}"
                )

            notifier = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", _CHILD_NOTIFY, key, server],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            self.assertEqual(
                notifier.returncode,
                0,
                f"第二个实例未能拿到“已有实例”并通知：stdout={notifier.stdout!r} stderr={notifier.stderr!r}",
            )
            self.assertIn("NOTIFIED", notifier.stdout)

            got_callback, seen_after = _wait_line("CALLBACK", 20.0)
            try:
                rc = primary.wait(timeout=10)
            except subprocess.TimeoutExpired:
                primary.kill()
                rc = primary.wait(timeout=5)
            if not got_callback or rc != 0:
                self.fail(
                    f"主实例未收到唤起回调：seen={seen_after!r} rc={rc} err={_primary_stderr()!r}"
                )

            # 主实例退出后锁自动释放：再起一个进程应能成为主实例
            # 第三个参数 0.4 秒：没有第二实例来唤起时很快按约定以 4 退出
            again = subprocess.run(
                [sys.executable, "-X", "utf8", "-c", _CHILD_PRIMARY, key, server, "0.4"],
                cwd=str(ROOT),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            self.assertIn("ACQUIRED", again.stdout, f"锁未释放：out={again.stdout!r} err={again.stderr!r}")
            self.assertEqual(again.returncode, 4, f"无唤起时应超时退出：err={again.stderr!r}")
        finally:
            if reader is not None:
                reader.join(timeout=2)
            if primary is not None and primary.poll() is None:
                try:
                    primary.kill()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    primary.wait(timeout=5)
                except Exception:  # noqa: BLE001
                    pass
            if primary is not None and primary.stderr is not None:
                try:
                    primary.stderr.close()
                except Exception:  # noqa: BLE001
                    pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
