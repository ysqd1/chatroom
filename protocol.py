"""协议编解码：字节流和帧之间的互相转换，服务端和客户端共用。

帧格式：4 字节的大端无符号整数表示正文长度，后面是 UTF-8 编码的 JSON
正文。帧长度上限是 1 MiB。长度越界或 JSON 无法解析时抛 FrameError，
由调用方决定发送 ERROR 并关闭连接。
"""

import json
import struct
from typing import Any

HEADER_SIZE = 4
MAX_FRAME_SIZE = 1024 * 1024


class FrameError(Exception):
    """帧层面的错误。"""


class FrameTooLargeError(FrameError):
    """帧长度超过上限。"""


class FrameDecodeError(FrameError):
    """帧正文不是合法的 UTF-8 JSON，或不是 JSON 对象。"""


def encode_frame(payload: dict[str, Any]) -> bytes:
    """把一帧编码成字节。"""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(body) > MAX_FRAME_SIZE:
        raise FrameTooLargeError(f"帧正文 {len(body)} 字节，超过上限 {MAX_FRAME_SIZE}")
    return struct.pack(">I", len(body)) + body


class FrameDecoder:
    """增量式解码器：feed 任意长度的字节流，返回其中完整解析出的帧。

    粘连（一次收到多帧）和拆分（一帧分多次到达）都在这里处理。
    """

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[dict[str, Any]]:
        self._buffer.extend(data)
        frames: list[dict[str, Any]] = []
        while True:
            if len(self._buffer) < HEADER_SIZE:
                return frames
            (length,) = struct.unpack_from(">I", self._buffer, 0)
            if length > MAX_FRAME_SIZE:
                raise FrameTooLargeError(f"帧长 {length} 超过上限 {MAX_FRAME_SIZE}")
            if len(self._buffer) < HEADER_SIZE + length:
                return frames
            body = bytes(self._buffer[HEADER_SIZE : HEADER_SIZE + length])
            del self._buffer[: HEADER_SIZE + length]
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise FrameDecodeError("帧正文不是合法的 UTF-8 JSON") from exc
            if not isinstance(payload, dict):
                raise FrameDecodeError("帧正文必须是 JSON 对象")
            frames.append(payload)
