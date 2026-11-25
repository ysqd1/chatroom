"""帧处理：两帧粘连、一帧拆分、超长帧、非法 JSON。"""

import struct

from tests.harness import MAX_FRAME_SIZE, ServerFixture, encode_frame


class FramingTests(ServerFixture):
    def test_ping_gets_pong_with_echoed_t(self) -> None:
        client = self.make_client()
        client.send_frame({"type": "PING", "t": 12345})
        pong = client.recv_frame()
        self.assertEqual(pong["type"], "PONG")
        self.assertEqual(pong["t"], 12345)

    def test_two_frames_in_one_send_are_both_handled_in_order(self) -> None:
        client = self.make_client()
        client.send_raw(
            encode_frame({"type": "PING", "t": 1})
            + encode_frame({"type": "PING", "t": 2})
        )
        first = client.recv_frame()
        second = client.recv_frame()
        self.assertEqual(first, {"type": "PONG", "t": 1})
        self.assertEqual(second, {"type": "PONG", "t": 2})

    def test_one_frame_split_across_three_sends_is_handled(self) -> None:
        client = self.make_client()
        data = encode_frame({"type": "PING", "t": 77})
        parts = data[:2], data[2:5], data[5:]
        self.assertEqual(b"".join(parts), data)
        for part in parts:
            client.send_raw(part)
        pong = client.recv_frame()
        self.assertEqual(pong, {"type": "PONG", "t": 77})

    def test_oversized_frame_is_rejected_and_connection_closed(self) -> None:
        client = self.make_client()
        client.send_raw(struct.pack(">I", MAX_FRAME_SIZE + 1) + b"{" + b"x" * 64)
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "FRAME_TOO_LARGE")
        client.expect_close()

    def test_invalid_json_is_rejected_and_connection_closed(self) -> None:
        client = self.make_client()
        body = b"this is not json"
        client.send_raw(struct.pack(">I", len(body)) + body)
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "BAD_JSON")
        client.expect_close()
