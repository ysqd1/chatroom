"""测试脚手架：临时服务器夹具 + 按帧格式收发的测试客户端。

后面的票都复用这里的夹具。测试是真实的客户端：用 socket 连上服务器，
自己按帧格式（4 字节大端长度前缀 + UTF-8 JSON）编解码，不导入服务器的
内部模块，也不直接查数据库。
"""

import json
import socket
import struct
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

from server.app import ChatServer
from server.config import Config

HEADER_SIZE = 4
MAX_FRAME_SIZE = 1024 * 1024


def encode_frame(payload: dict[str, Any]) -> bytes:
    """按帧格式编码：4 字节大端长度前缀 + UTF-8 JSON 正文。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return struct.pack(">I", len(body)) + body


class FrameClient:
    """按帧格式收发的测试客户端。"""

    def __init__(self) -> None:
        self.sock: socket.socket | None = None
        self.buffer = b""
        self.pending: list[dict[str, Any]] = []
        self.eof = False

    def connect(self, host: str, port: int, timeout: float = 3.0) -> None:
        self.sock = socket.create_connection((host, port), timeout=timeout)

    def send_frame(self, payload: dict[str, Any]) -> None:
        assert self.sock is not None
        self.sock.sendall(encode_frame(payload))

    def send_raw(self, data: bytes) -> None:
        assert self.sock is not None
        self.sock.sendall(data)

    def _recv_raw(self, timeout: float) -> bytes | None:
        """读一段原始字节。超时返回 None，对端关闭返回 b""。"""
        assert self.sock is not None
        self.sock.settimeout(timeout)
        try:
            return self.sock.recv(65536)
        except TimeoutError:
            return None

    def _read_frame(self, timeout: float) -> dict[str, Any] | None:
        """从 socket 读出完整的一帧。超时返回 None，EOF 抛 ConnectionError。"""
        while True:
            if len(self.buffer) >= HEADER_SIZE:
                (length,) = struct.unpack(">I", self.buffer[:HEADER_SIZE])
                if len(self.buffer) >= HEADER_SIZE + length:
                    body = self.buffer[HEADER_SIZE : HEADER_SIZE + length]
                    self.buffer = self.buffer[HEADER_SIZE + length :]
                    return json.loads(body.decode("utf-8"))
            chunk = self._recv_raw(timeout)
            if chunk is None:
                return None
            if chunk == b"":
                self.eof = True
                raise ConnectionError("服务器关闭了连接")
            self.buffer += chunk

    def recv_frame(self, timeout: float = 2.0) -> dict[str, Any]:
        """收一帧；先取积压的帧。超时或 EOF 都算失败。"""
        if self.pending:
            return self.pending.pop(0)
        frame = self._read_frame(timeout)
        if frame is None:
            raise AssertionError(f"在 {timeout}s 内没有收到完整帧")
        return frame

    def recv_until(
        self, predicate: Callable[[dict[str, Any]], bool], timeout: float = 3.0
    ) -> dict[str, Any]:
        """持续收帧直到断言成立，返回那帧。期间收到的其他帧进入积压队列。"""
        deadline_frames: list[dict[str, Any]] = []
        while True:
            frame = self.recv_frame(timeout)
            if predicate(frame):
                self.pending = deadline_frames + self.pending
                return frame
            deadline_frames.append(frame)

    def drain_frames(self, within: float = 0.6) -> list[dict[str, Any]]:
        """收一段时间内的全部帧并返回，超时正常结束。"""
        frames = list(self.pending)
        self.pending = []
        while True:
            try:
                frame = self._read_frame(within)
            except ConnectionError:
                return frames
            if frame is None:
                return frames
            frames.append(frame)

    def expect_no_frame(
        self, forbidden_types: set[str], within: float = 0.6
    ) -> list[dict[str, Any]]:
        """断言一段时间内不会收到指定类型的帧，返回期间收到的其他帧。"""
        frames = self.drain_frames(within)
        kinds = [f.get("type") for f in frames]
        present = {k for k in kinds if isinstance(k, str)}
        bad = sorted(present & forbidden_types)
        if bad:
            raise AssertionError(f"不该收到 {bad} 类型的帧，实际收到: {kinds}")
        return frames

    def expect_close(self, timeout: float = 2.0) -> None:
        """断言服务器会关闭这条连接（读到 EOF）。"""
        assert self.sock is not None
        waited = 0.0
        while waited < timeout:
            chunk = self._recv_raw(0.2)
            waited += 0.2
            if chunk is None:
                continue
            if chunk == b"":
                self.eof = True
                return
            self.buffer += chunk
        raise AssertionError("服务器在预期时间内没有关闭连接")

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
            self.sock = None


class ServerFixture(unittest.TestCase):
    """每个测试一台临时服务器：随机端口、临时数据库，结束时关闭并清理。"""

    server: ChatServer

    def make_server(self, **overrides: Any) -> ChatServer:
        tmp = tempfile.TemporaryDirectory(prefix="chatroom-test-")
        self.addCleanup(tmp.cleanup)
        config = Config(
            host="127.0.0.1",
            port=0,
            db_path=str(Path(tmp.name) / "chatroom.db"),
            **overrides,
        )
        server = ChatServer(config)
        server.start()
        self.addCleanup(server.stop)
        self.addCleanup(self.close_clients)
        return server

    def setUp(self) -> None:
        self.server = self.make_server()
        self.clients: list[FrameClient] = []

    def make_client(self) -> FrameClient:
        client = FrameClient()
        client.connect(self.server.host, self.server.port)
        self.clients.append(client)
        self.addCleanup(client.close)
        return client

    def close_clients(self) -> None:
        for client in self.clients:
            client.close()
        self.clients = []
