"""单实例保护：QSharedMemory 互斥 + QLocalServer / QLocalSocket 唤起已有窗口。

设计
----
- **互斥**：主实例用 QSharedMemory 固定键 :data:`SHARED_KEY` 创建 1 字节的锁；
  后续实例探测到锁已存在即判定“已有实例在运行”。Windows 上共享内存按会话
  管理，最后一个进程退出时由系统自动回收。
- **唤起**：主实例在 :meth:`SingleInstance.listen` 中启动 QLocalServer（端点为
  :data:`SERVER_NAME`）。第二个实例 :meth:`SingleInstance.notify_existing` 连接该
  端点并发送 ``b"show"``，随后退出；主实例收到消息后执行注册的回调（显示窗口）。
- **延迟导入 Qt**：模块顶层不导入 PySide6，方便 CI（仅装 numpy）导入与设备端
  降级；没有 Qt 时 :meth:`try_acquire` 返回 True（允许启动），
  :meth:`notify_existing` 返回 False，:meth:`listen` 绑定回调但不启动服务。
- **永不阻塞启动**：除“确实已有实例”外，任何异常（Qt 缺失、锁创建失败、监听
  失败）都只记日志并降级放行。

典型用法::

    inst = SingleInstance(APP_NAME)
    if not inst.try_acquire():
        inst.notify_existing()      # 请已有实例把窗口显示出来
        return 0
    inst.listen(lambda: win.showNormal())
    app.aboutToQuit.connect(inst.release)
"""
from __future__ import annotations

import logging
import time
from typing import Callable

log = logging.getLogger(__name__)

#: QSharedMemory 的固定键（互斥锁）
SHARED_KEY = "SimulTranslate.Instance.v1"
#: QLocalServer / QLocalSocket 的端点名（Windows 上映射为命名管道）
SERVER_NAME = "SimulTranslate.Instance.v1.sock"
#: 唤起消息（第二个实例 -> 主实例）
_SHOW_MESSAGE = b"show"

__all__ = ["SHARED_KEY", "SERVER_NAME", "SingleInstance"]


class SingleInstance:
    """单实例守卫（同一进程内也可创建多个对象，便于自测）。"""

    def __init__(
        self,
        app_name: str = "SimulTranslate",
        *,
        shared_key: str | None = None,
        server_name: str | None = None,
    ) -> None:
        self.app_name = app_name
        # 默认使用模块常量；自测时可传入独立键名，避免与本机正在运行的正式实例冲突
        self._shared_key = shared_key or SHARED_KEY
        self._server_name = server_name or SERVER_NAME
        self._shared = None          # QSharedMemory | None（主实例持有）
        self._server = None          # QLocalServer | None（主实例监听中）
        self._callbacks: list[Callable[[], None]] = []
        self._conn_buffers: dict[int, bytes] = {}  # id(socket) -> 已收到的字节
        self._primary = False        # 本对象是否已获得“主实例”身份
        self._degraded = False       # 是否因异常降级放行（未真正持有锁）
        self._qt_missing = False     # PySide6 不可用
        self._listening = False      # QLocalServer 是否已就绪

    # ------------------------------------------------------------------ 状态
    @property
    def is_primary(self) -> bool:
        """是否已取得主实例身份（含降级放行）。"""
        return self._primary

    @property
    def is_listening(self) -> bool:
        """主实例的唤起服务是否已启动。"""
        return self._listening

    @property
    def is_degraded(self) -> bool:
        """单实例保护是否处于降级状态（没有真正持有共享内存锁）。"""
        return self._degraded

    # ------------------------------------------------------------------ 获取
    def try_acquire(self) -> bool:
        """尝试成为主实例。

        - 返回 True：本进程是主实例（或单实例保护已降级，允许启动）；
        - 返回 False：已有实例在运行，调用方应 ``notify_existing()`` 后退出。
        """
        if self._primary:
            return True
        try:
            from PySide6.QtCore import QSharedMemory
        except Exception as exc:  # noqa: BLE001 - 无 Qt 时允许启动（CI / 降级）
            log.info("单实例保护已降级（Qt 不可用：%s），允许启动", exc)
            self._qt_missing = True
            self._degraded = True
            self._primary = True
            return True
        try:
            shm = QSharedMemory(self._shared_key)
            # 先探测：attach 成功说明锁已被其他实例持有。Unix 上的残留段也走这里，
            # 立刻 detach 释放本进程的引用。
            if shm.attach():
                shm.detach()
                return False
            if shm.create(1):
                self._shared = shm
                self._primary = True
                # 兼容“先 listen 登记回调、后 try_acquire”的调用顺序
                if self._callbacks:
                    self._start_server()
                return True
            err = shm.error()
            if self._is_already_exists(QSharedMemory, err):
                # 探测与创建之间被别的实例抢占：attach 后立即 detach 归还引用
                if shm.attach():
                    shm.detach()
                return False
            # 其他错误（权限、系统资源不足等）：不能因此打不开程序，降级放行
            log.warning("单实例锁创建失败（%s），降级为不做互斥", err)
            self._degraded = True
            self._primary = True
            if self._callbacks:
                self._start_server()
            return True
        except Exception as exc:  # noqa: BLE001 - 守卫异常绝不阻塞启动
            log.warning("单实例保护异常（%s），降级为允许启动", exc)
            self._degraded = True
            self._primary = True
            if self._callbacks:
                self._start_server()
            return True

    @staticmethod
    def _is_already_exists(qsharedmemory_cls, err) -> bool:
        """兼容不同 PySide6 版本对 AlreadyExists 枚举的暴露方式。"""
        try:
            enum_cls = getattr(qsharedmemory_cls, "SharedMemoryError", None)
            target = getattr(enum_cls, "AlreadyExists", None) if enum_cls is not None else None
            if target is None:
                target = getattr(qsharedmemory_cls, "AlreadyExists", None)
            if target is None:
                return False
            return err == target or int(err) == int(target)
        except Exception:  # noqa: BLE001
            return False

    # ------------------------------------------------------------------ 监听
    def listen(self, callback: Callable[[], None] | None) -> None:
        """主实例注册“被唤起”回调，并启动（或复用）本地监听服务。

        ``callback`` 无参数；可多次调用注册多个回调（同一可调用对象只注册一次）。
        若尚未 :meth:`try_acquire`，只登记回调，待成为主实例后自动开始监听。
        """
        if callback is not None:
            try:
                known = any(cb is callback or cb == callback for cb in self._callbacks)
            except Exception:  # noqa: BLE001 - 比较异常时按未注册处理
                known = any(cb is callback for cb in self._callbacks)
            if not known:
                self._callbacks.append(callback)
        if self._primary and not self._qt_missing:
            self._start_server()

    def _start_server(self) -> None:
        """启动 QLocalServer；仅主实例可调用。失败最多重试 3 次，不抛异常。"""
        if self._listening or self._server is not None or self._qt_missing:
            return
        try:
            from PySide6.QtNetwork import QLocalServer
        except Exception as exc:  # noqa: BLE001 - 缺 QtNetwork 只影响唤起，不影响启动
            log.info("单实例唤起不可用（QtNetwork 不可用：%s）", exc)
            return
        last_error = ""
        for _attempt in range(3):
            server = None
            try:
                # 只由主实例清理上次崩溃残留的端点（Windows 上为空操作）
                try:
                    QLocalServer.removeServer(self._server_name)
                except Exception:  # noqa: BLE001
                    pass
                server = QLocalServer()
                if server.listen(self._server_name):
                    server.newConnection.connect(self._on_new_connection)
                    self._server = server
                    self._listening = True
                    log.info("单实例监听已就绪：%s", self._server_name)
                    return
                last_error = server.errorString()
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
            # 监听失败：稍等后重试（端点可能正被上一个进程释放）
            time.sleep(0.05)
        log.warning(
            "单实例监听启动失败（%s）：%s；第二个实例将无法唤起本窗口",
            self._server_name,
            last_error,
        )

    def _on_new_connection(self) -> None:
        """QLocalServer.newConnection：接住所有待处理连接并监听数据。"""
        server = self._server
        if server is None:
            return
        try:
            while server.hasPendingConnections():
                sock = server.nextPendingConnection()
                if sock is None:
                    break
                sock.readyRead.connect(lambda s=sock: self._on_ready_read(s))
                sock.disconnected.connect(lambda s=sock: self._drop_socket(s))
                if sock.bytesAvailable() > 0:
                    self._on_ready_read(sock)
        except Exception as exc:  # noqa: BLE001 - 单个连接异常不影响后续消息
            log.debug("处理单实例连接失败：%s", exc)

    def _on_ready_read(self, sock) -> None:
        """读取对端数据；以 ``show`` 开头即触发全部回调（同一连接只触发一次）。"""
        key = id(sock)
        try:
            chunk = bytes(sock.readAll())
        except Exception:  # noqa: BLE001 - 套接字可能已被销毁
            chunk = b""
        buf = self._conn_buffers.get(key, b"") + chunk
        if not buf:
            return
        # 去掉前导空白后判断；消息可能被拆成多个 readyRead 分片到达
        if buf.lstrip().lower().startswith(_SHOW_MESSAGE):
            self._conn_buffers.pop(key, None)
            try:
                sock.disconnectFromServer()
            except Exception:  # noqa: BLE001
                pass
            self._fire()
        else:
            self._conn_buffers[key] = buf

    def _drop_socket(self, sock) -> None:
        self._conn_buffers.pop(id(sock), None)
        try:
            sock.deleteLater()
        except Exception:  # noqa: BLE001
            pass

    def _fire(self) -> None:
        for cb in list(self._callbacks):
            try:
                cb()
            except Exception:  # noqa: BLE001 - 回调（UI）异常不影响监听服务
                log.exception("单实例唤起回调执行失败")

    # ------------------------------------------------------------------ 通知
    def notify_existing(self, timeout_ms: int = 800) -> bool:
        """第二个实例调用：向主实例发送 ``show``，成功返回 True。"""
        try:
            from PySide6.QtCore import QCoreApplication
            from PySide6.QtNetwork import QLocalSocket
        except Exception as exc:  # noqa: BLE001
            log.info("单实例通知不可用（QtNetwork 不可用：%s）", exc)
            return False
        try:
            timeout = max(1, int(timeout_ms))
            sock = QLocalSocket()
            sock.connectToServer(self._server_name)
            if not sock.waitForConnected(timeout):
                log.info("连接主实例失败：%s", sock.errorString())
                return False
            written = sock.write(_SHOW_MESSAGE)
            try:
                sock.flush()
            except Exception:  # noqa: BLE001
                pass
            ok = int(written) == len(_SHOW_MESSAGE)
            if ok:
                ok = self._wait_written(sock, timeout, QCoreApplication)
            try:
                sock.disconnectFromServer()
            except Exception:  # noqa: BLE001
                pass
            return bool(ok)
        except Exception as exc:  # noqa: BLE001 - 通知失败不应让第二个实例崩溃
            log.info("通知主实例异常：%s", exc)
            return False

    @staticmethod
    def _wait_written(sock, timeout_ms: int, qcoreapplication_cls) -> bool:
        """等待写缓冲清空。

        不用 ``waitForBytesWritten``：本地套接字在没有事件循环驱动时可能一直
        等不到写入完成（同进程自测 / 启动早期都会遇到）。这里主动泵事件循环，
        直到字节全部交给管道或超时；没有 QCoreApplication 时才退回阻塞等待。
        """
        deadline = time.monotonic() + max(1, timeout_ms) / 1000.0
        try:
            app = qcoreapplication_cls.instance()
        except Exception:  # noqa: BLE001
            app = None
        while True:
            try:
                if int(sock.bytesToWrite()) <= 0:
                    return True
            except Exception:  # noqa: BLE001 - 套接字已失效
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if app is None:
                try:
                    return bool(sock.waitForBytesWritten(max(1, int(remaining * 1000))))
                except Exception:  # noqa: BLE001
                    return False
            try:
                app.processEvents()
            except Exception:  # noqa: BLE001
                return False
            time.sleep(min(0.005, max(0.0, remaining)))

    # ------------------------------------------------------------------ 释放
    def release(self) -> None:
        """关闭监听、释放共享内存锁；可重复调用。"""
        server, self._server = self._server, None
        if server is not None:
            try:
                server.close()
            except Exception as exc:  # noqa: BLE001
                log.debug("关闭单实例监听失败：%s", exc)
        self._listening = False
        self._conn_buffers.clear()
        shm, self._shared = self._shared, None
        if shm is not None:
            try:
                shm.detach()
            except Exception as exc:  # noqa: BLE001
                log.debug("释放单实例共享内存失败：%s", exc)
        self._primary = False
        self._degraded = False
        self._qt_missing = False
