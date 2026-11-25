"""连接模块：每个连接一个读线程、一个发送队列加发送线程。

心跳按"超过 heartbeat_timeout 秒没有收到任何帧就关闭连接"实现：
读线程的 socket 超时就是 heartbeat_timeout。向一个客户端写入都经过
发送队列，不会被慢连接卡住，也不会阻塞消息转发。
"""

import queue
import socket
import sqlite3
import threading
from typing import TYPE_CHECKING, Any

from protocol import (
    FrameDecodeError,
    FrameDecoder,
    FrameTooLargeError,
    encode_frame,
)
from server.log import log

if TYPE_CHECKING:
    from server.app import ChatServer

RECV_BUFFER_SIZE = 65536


class Connection:
    def __init__(
        self, server: "ChatServer", sock: socket.socket, addr: tuple[str, int]
    ) -> None:
        self.server = server
        self.sock = sock
        self.addr = addr
        self.username: str | None = None
        self.logout_requested = False
        self.kicked = False
        self.close_reason = ""
        self._decoder = FrameDecoder()
        self._send_queue: queue.Queue[bytes | None] = queue.Queue()
        self._close_lock = threading.Lock()
        self._closed = False

    def start(self) -> None:
        threading.Thread(
            target=self._run_reader, name=f"reader-{self.addr}", daemon=True
        ).start()
        threading.Thread(
            target=self._run_sender, name=f"sender-{self.addr}", daemon=True
        ).start()

    def send_frame(self, payload: dict[str, Any]) -> None:
        self._send_queue.put(encode_frame(payload))

    def send_error(self, code: str, msg: str, ref: Any = None) -> None:
        error: dict[str, Any] = {"type": "ERROR", "code": code, "msg": msg}
        if ref is not None:
            error["ref"] = ref
        self.send_frame(error)

    def close(self, notify_server: bool = True) -> None:
        """关闭连接。幂等；socket 由发送线程在队列取尽后关闭。"""
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
        self._send_queue.put(None)
        if notify_server:
            self.server.handle_disconnect(self)

    def _run_reader(self) -> None:
        self.sock.settimeout(self.server.config.heartbeat_timeout)
        try:
            while True:
                data = self.sock.recv(RECV_BUFFER_SIZE)
                if not data:
                    self.close_reason = "对端关闭了连接"
                    self.close()
                    return
                for frame in self._decoder.feed(data):
                    try:
                        self.server.dispatch_message(frame, self)
                    except sqlite3.Error as exc:
                        # 服务器正在关闭，数据层已经停了：记一行日志并断开
                        # 这条连接，读线程不带着异常死掉。
                        self.close_reason = "服务器正在关闭"
                        log(
                            f"连接 {self.addr[0]}:{self.addr[1]} 处理消息时数据层已关闭：{exc}"
                        )
                        self.close()
                        return
        except FrameTooLargeError:
            self.close_reason = "帧长度超过上限"
            self.send_error("FRAME_TOO_LARGE", "帧长度超过上限，连接已关闭。")
            self.close()
        except FrameDecodeError:
            self.close_reason = "帧不是合法的 JSON"
            self.send_error("BAD_JSON", "帧不是合法的 JSON，连接已关闭。")
            self.close()
        except TimeoutError:
            self.close_reason = (
                f"心跳超时：超过 {self.server.config.heartbeat_timeout} "
                "秒没有收到任何帧"
            )
            self.close()
        except OSError:
            self.close_reason = "连接错误"
            self.close()

    def _run_sender(self) -> None:
        while True:
            item = self._send_queue.get()
            if item is None:
                break
            try:
                self.sock.sendall(item)
            except OSError:
                break
        try:
            self.sock.close()
        except OSError:
            pass
