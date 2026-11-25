"""客户端核心：持有 TCP socket，负责连接、重连、心跳和请求与应答的对应。

- 请求用 request() 发出，带自增 ref，阻塞等待对应的 ACK、SEARCH_RESULT 或 ERROR。
- 心跳每 heartbeat_interval 秒发一次 PING，连续三次没收到任何帧就断开重连。
- 连接断开且保存了登录凭据时，每 RECONNECT_INTERVAL 秒重试一次，
  连上后自动重新登录；用户点“恢复连接”时立即重试一次，不打乱节奏。
  退出登录或被挤下线后不再自动重连，退出登录会先发一条 LOGOUT。
"""

import socket
import threading
import time
from collections.abc import Callable
from typing import Any

from protocol import FrameDecoder, FrameError, encode_frame

RECONNECT_INTERVAL = 2.0
REQUEST_TIMEOUT = 10.0
MAX_PING_MISSES = 3


class _Pending:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: dict[str, Any] = {}


class ChatClient:
    def __init__(
        self,
        host: str,
        port: int,
        heartbeat_interval: float = 10.0,
        on_push: Callable[[dict[str, Any]], None] | None = None,
        on_state: Callable[[bool], None] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.heartbeat_interval = heartbeat_interval
        self.on_push = on_push
        self.on_state = on_state
        self.username: str | None = None
        self.password: str | None = None
        self._stop = threading.Event()
        self._want_connection = False
        self._auto_reconnect = False
        self._connected = False
        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._ref_lock = threading.Lock()
        self._next_ref = 0
        self._pending: dict[int, _Pending] = {}
        self._retry = threading.Event()
        self._ping_misses = 0
        self._frames_since_ping = 0
        self._lost = threading.Event()
        self._manager = threading.Thread(
            target=self._run_manager, name="client-manager", daemon=True
        )

    # --- 生命周期 ---

    def start(self) -> None:
        self._want_connection = True
        self._manager.start()
        threading.Thread(
            target=self._run_heartbeat, name="client-heartbeat", daemon=True
        ).start()

    def stop(self) -> None:
        self._stop.set()
        self._auto_reconnect = False
        self._want_connection = False
        self._close_socket()

    @property
    def connected(self) -> bool:
        return self._connected

    def note_login_success(self, username: str, password: str) -> None:
        """登录成功后保存凭据，断线重连时用它自动重新登录。"""
        self.username = username
        self.password = password
        self._auto_reconnect = True

    def logout(self) -> None:
        """退出登录：先发 LOGOUT（正常退出），再清掉凭据，不再自动重连。"""
        self._auto_reconnect = False
        self._want_connection = False
        self._send_logout()
        self.username = None
        self.password = None
        self._close_socket()

    def request_reconnect(self) -> None:
        """断线期间用户点“恢复连接”：唤醒重连循环，立即重试一次。"""
        self._retry.set()

    def _send_logout(self) -> None:
        """给服务器发一条 LOGOUT 帧，让这次断开按正常退出处理。

        发完就返回，不等 ACK：服务器收到后回 ACK 并关闭连接，这里随后
        自己关掉 socket。没有连接或发送失败时只当作断线退出。
        """
        if self._sock is None:
            return
        with self._ref_lock:
            self._next_ref += 1
            payload: dict[str, Any] = {"type": "LOGOUT", "ref": self._next_ref}
        try:
            self._send(payload)
        except OSError:
            pass

    # --- 请求 ---

    def request(
        self,
        msg_type: str,
        fields: dict[str, Any] | None = None,
        timeout: float = REQUEST_TIMEOUT,
    ) -> dict[str, Any]:
        """发一个请求并等对应的 ACK、SEARCH_RESULT 或 ERROR。

        返回 {"ok": True, "data": ...} 或 {"ok": False, "code": ..., "msg": ...}。
        """
        if not self._wait_ready(msg_type, timeout):
            return {"ok": False, "code": "DISCONNECTED", "msg": "连接已断开，正在重连…"}
        payload: dict[str, Any] = {"type": msg_type}
        if fields:
            payload.update(fields)
        return self._send_and_wait(
            payload,
            timeout,
            disconnected_msg="连接已断开，正在重连…",
            timeout_msg="请求超时，请稍后重试。",
        )

    def _send_and_wait(
        self,
        payload: dict[str, Any],
        timeout: float,
        disconnected_msg: str,
        timeout_msg: str,
    ) -> dict[str, Any]:
        """分配 ref、发帧、带超时等对应应答；发送失败或超时就回收 ref。"""
        with self._ref_lock:
            self._next_ref += 1
            ref = self._next_ref
            pending = _Pending()
            self._pending[ref] = pending
        payload = {**payload, "ref": ref}
        try:
            self._send(payload)
        except OSError:
            self._forget(ref)
            return {"ok": False, "code": "DISCONNECTED", "msg": disconnected_msg}
        if not pending.event.wait(timeout):
            self._forget(ref)
            return {"ok": False, "code": "TIMEOUT", "msg": timeout_msg}
        return pending.result

    def _forget(self, ref: int) -> None:
        with self._ref_lock:
            self._pending.pop(ref, None)

    def _wait_ready(self, msg_type: str, timeout: float) -> bool:
        if self._connected:
            return True
        if msg_type != "LOGIN" or self._stop.is_set():
            return False
        # 登录前的连接：唤醒重连循环并等它连上
        self._want_connection = True
        deadline = time.monotonic() + min(timeout, 5.0)
        while (
            not self._connected
            and time.monotonic() < deadline
            and not self._stop.is_set()
        ):
            time.sleep(0.05)
        return self._connected

    def _send(self, payload: dict[str, Any]) -> None:
        sock = self._sock
        if sock is None:
            raise OSError("没有可用的连接")
        data = encode_frame(payload)
        with self._send_lock:
            sock.sendall(data)

    # --- 连接管理线程 ---

    def _run_manager(self) -> None:
        while not self._stop.is_set():
            if not self._want_connection or self._connected:
                if self._stop.wait(0.2):
                    return
                continue
            try:
                self._open_connection()
            except OSError:
                if self._reconnect_wait():
                    return
                continue
            # 连接已建立（需要时自动重新登录也已完成），等它断开
            while not self._lost.wait(0.2):
                if self._stop.is_set():
                    return
            if self._stop.is_set():
                return
            self._handle_lost()
            if not self._want_connection:
                # 登出或被挤下线导致的断开：不再自动重连，也不必等待
                continue
            if self._reconnect_wait():
                return

    def _reconnect_wait(self) -> bool:
        """重连间隔里等待 RECONNECT_INTERVAL 秒，到点就该重试了。

        用户点“恢复连接”会提前唤醒，立即重试一次，不打乱每 2 秒一次的节奏。
        返回 True 表示收到了停止信号，调用方应退出循环。
        """
        self._retry.clear()
        deadline = time.monotonic() + RECONNECT_INTERVAL
        while not self._stop.is_set():
            if self._retry.is_set():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if self._stop.wait(min(remaining, 0.2)):
                return True
        return True

    def _open_connection(self) -> None:
        sock = socket.create_connection((self.host, self.port), timeout=5.0)
        sock.settimeout(None)
        self._sock = sock
        self._ping_misses = 0
        self._frames_since_ping = 0
        self._lost.clear()
        # 读线程必须先跑起来，登录握手期间才有人从 socket 收帧
        threading.Thread(
            target=self._reader_loop, name="client-reader", daemon=True
        ).start()
        if self.username is not None and self.password is not None:
            # 自动重连：先重新登录，成功才算在线
            result = self._login_now()
            if not result["ok"]:
                # 凭据失效：不再重连，交给界面回到登录页
                self.username = None
                self.password = None
                self._auto_reconnect = False
                self._want_connection = False
                self._close_socket()
                self._handle_lost()
                return
        self._connected = True
        self._notify_state()

    def _login_now(self) -> dict[str, Any]:
        assert self.username is not None and self.password is not None
        return self._send_and_wait(
            {
                "type": "LOGIN",
                "username": self.username,
                "password": self.password,
            },
            REQUEST_TIMEOUT,
            disconnected_msg="连接已断开",
            timeout_msg="重新登录超时",
        )

    def _reader_loop(self) -> None:
        sock = self._sock
        assert sock is not None
        decoder = FrameDecoder()
        try:
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                for frame in decoder.feed(data):
                    self._handle_frame(frame)
        except (OSError, FrameError):
            pass
        finally:
            self._lost.set()

    def _handle_frame(self, frame: dict[str, Any]) -> None:
        self._frames_since_ping += 1
        frame_type = frame.get("type")
        # SEARCH 的成功应答是 SEARCH_RESULT，失败时才是 ERROR
        if "ref" in frame and frame_type in ("ACK", "ERROR", "PONG", "SEARCH_RESULT"):
            self._resolve(frame)
            return
        if frame_type == "PONG":
            return
        if frame_type == "KICKED":
            # 被挤下线：清掉凭据，不再自动重连
            self.username = None
            self.password = None
            self._auto_reconnect = False
            self._want_connection = False
            self._close_socket()
        if self.on_push is not None:
            self.on_push(frame)

    def _resolve(self, frame: dict[str, Any]) -> None:
        ref = frame["ref"]
        with self._ref_lock:
            pending = self._pending.pop(ref, None)
        if pending is None:
            return
        if frame.get("type") == "ERROR":
            pending.result = {
                "ok": False,
                "code": frame.get("code", "ERROR"),
                "msg": frame.get("msg", "请求失败。"),
            }
        else:
            pending.result = {
                "ok": True,
                "data": {k: v for k, v in frame.items() if k not in ("type", "ref")},
            }
        pending.event.set()

    def _handle_lost(self) -> None:
        self._connected = False
        self._fail_all_pending("DISCONNECTED", "连接已断开，正在重连…")
        self._notify_state()

    def _fail_all_pending(self, code: str, msg: str) -> None:
        with self._ref_lock:
            pendings = list(self._pending.values())
            self._pending.clear()
        for pending in pendings:
            pending.result = {"ok": False, "code": code, "msg": msg}
            pending.event.set()

    def _close_socket(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _notify_state(self) -> None:
        if self.on_state is not None:
            self.on_state(self._connected)

    # --- 心跳线程 ---

    def _run_heartbeat(self) -> None:
        while not self._stop.wait(self.heartbeat_interval):
            if not self._connected:
                self._ping_misses = 0
                continue
            if self._frames_since_ping == 0:
                self._ping_misses += 1
            else:
                self._ping_misses = 0
            self._frames_since_ping = 0
            if self._ping_misses >= MAX_PING_MISSES:
                # 连续三次 PING 没有收到任何帧，当作断线处理
                self._close_socket()
                continue
            try:
                self._send({"type": "PING", "t": int(time.time() * 1000)})
            except OSError:
                continue
