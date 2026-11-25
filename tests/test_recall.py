"""撤回：RECALL 请求、RECALLED 推送、时限、越权、记录与聊天列表预览。

验收项（07 号工单）只测服务器的 TCP 协议层：测试就是真实的客户端，
连上服务器按帧收发，断言收到的帧。登录成功后服务器会紧跟 USERS 和
GROUPS 推送，断言前先消费掉（make_group 里已经收干净）。
"""

import time

from tests.harness import FrameClient, ServerFixture
from tests.test_auth import register_and_login
from tests.test_group_chat import make_group, next_chats, quiet


def send_message(client: FrameClient, group_id: int, text: str, ref: int) -> dict:
    """发一条消息并收好 ACK 和自己那份 MSG，返回 ACK 帧（带 msg_id）。

    中途插进来的 GROUPS 等推送留在积压队列里，不影响后面的断言。
    """
    client.send_frame({"type": "SEND", "group_id": group_id, "text": text, "ref": ref})
    ack = client.recv_until(
        lambda frame: frame["type"] == "ACK" and frame.get("ref") == ref
    )
    assert ack["type"] == "ACK", f"发消息应成功，实际收到 {ack}"
    client.recv_until(
        lambda frame: frame["type"] == "MSG" and frame.get("msg_id") == ack["msg_id"]
    )
    return ack


def recall(client: FrameClient, group_id: int, msg_id: int, ref: int) -> dict:
    """发一条 RECALL 请求，返回它对应的 ACK 或 ERROR 帧。"""
    client.send_frame(
        {"type": "RECALL", "group_id": group_id, "msg_id": msg_id, "ref": ref}
    )
    return client.recv_until(
        lambda frame: frame["type"] in ("ACK", "ERROR") and frame.get("ref") == ref
    )


def recalled_notice(client: FrameClient) -> dict:
    """收下一条 RECALLED 推送。"""
    return client.recv_until(lambda frame: frame["type"] == "RECALLED")


def get_history(client: FrameClient, group_id: int, ref: int = 40) -> dict:
    """拉最近一页聊天记录，返回 ACK 帧。"""
    client.send_frame({"type": "GET_HISTORY", "group_id": group_id, "ref": ref})
    ack = client.recv_until(
        lambda frame: frame["type"] == "ACK" and frame.get("ref") == ref
    )
    assert ack["type"] == "ACK", f"拉记录应成功，实际收到 {ack}"
    return ack


class RecallSuccessTests(ServerFixture):
    def test_sender_recall_returns_ack_and_pushes_recalled_to_members(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        ack = send_message(alice, group_id, "发错了", 20)
        for client in (bob, carol):
            client.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob, carol)

        result = recall(alice, group_id, ack["msg_id"], 21)
        self.assertEqual(result["type"], "ACK")
        self.assertEqual(result["ref"], 21)
        self.assertEqual(result["msg_id"], ack["msg_id"])

        # 这个聊天的所有在线成员都收到撤回通知
        expected = {"type": "RECALLED", "group_id": group_id, "msg_id": ack["msg_id"]}
        for client, sender in ((alice, "甲"), (bob, "乙"), (carol, "丙")):
            notice = recalled_notice(client)
            self.assertEqual(notice, {**expected, "by": "甲"}, sender)


class RecallPermissionTests(ServerFixture):
    def test_cannot_recall_someone_elses_message(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        ack = send_message(alice, group_id, "甲说的话", 20)
        bob.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob)

        error = recall(bob, group_id, ack["msg_id"], 21)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["ref"], 21)
        self.assertEqual(error["code"], "NOT_MESSAGE_SENDER")
        self.assertEqual(error["msg"], "只能撤回自己发送的消息。")
        # 谁都没收到撤回通知，记录里原文还在
        quiet(alice, bob)
        for client in (alice, bob):
            client.expect_no_frame({"RECALLED"})
        history = get_history(bob, group_id)
        texts = [m["text"] for m in history["messages"]]
        self.assertIn("甲说的话", texts)

    def test_non_member_recall_is_rejected(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        ack = send_message(alice, group_id, "只有成员能看见", 20)
        quiet(alice)
        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(stranger, alice)

        error = recall(stranger, group_id, ack["msg_id"], 21)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_MEMBER")


class RecallHistoryTests(ServerFixture):
    def test_recalled_message_has_no_text_in_history(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        first = send_message(alice, group_id, "会被撤回的一条", 20)
        second = send_message(alice, group_id, "留下的一条", 21)
        quiet(alice, bob)

        recall(alice, group_id, first["msg_id"], 22)
        for client in (alice, bob):
            recalled_notice(client)
        quiet(alice, bob)

        # 重新拉记录：撤回的那条只剩标记，原文不再出现
        for client, viewer in ((alice, "甲"), (bob, "乙")):
            history = get_history(client, group_id)
            by_id = {m["msg_id"]: m for m in history["messages"]}
            self.assertIn(first["msg_id"], by_id, viewer)
            recalled = by_id[first["msg_id"]]
            self.assertTrue(recalled["recalled"], viewer)
            self.assertEqual(recalled["text"], "", viewer)
            self.assertEqual(recalled["sender"], "甲", viewer)
            # 没撤回的那条照旧
            kept = by_id[second["msg_id"]]
            self.assertFalse(kept["recalled"], viewer)
            self.assertEqual(kept["text"], "留下的一条", viewer)

    def test_recall_unknown_message_is_rejected(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        quiet(alice)
        error = recall(alice, group_id, 9999, 23)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "MSG_NOT_FOUND")

    def test_recall_twice_is_rejected(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        ack = send_message(alice, group_id, "只撤一次", 20)
        quiet(alice)
        recall(alice, group_id, ack["msg_id"], 21)
        alice.recv_until(lambda frame: frame["type"] == "RECALLED")
        quiet(alice)

        error = recall(alice, group_id, ack["msg_id"], 22)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "ALREADY_RECALLED")


class RecallPreviewTests(ServerFixture):
    def test_chat_list_preview_becomes_recall_note_after_recall(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        ack = send_message(alice, group_id, "最后一条是我发的", 20)
        for client in (bob, carol):
            client.recv_until(lambda frame: frame["type"] == "MSG")
        # 发消息触发的 GROUPS（旧预览）先收掉
        self.assertEqual(next_chats(alice)[0]["last_preview"], "我: 最后一条是我发的")
        self.assertEqual(next_chats(bob)[0]["last_preview"], "甲: 最后一条是我发的")
        self.assertEqual(next_chats(carol)[0]["last_preview"], "甲: 最后一条是我发的")

        recall(alice, group_id, ack["msg_id"], 21)
        for client in (alice, bob, carol):
            recalled_notice(client)

        # 预览跟着变：自己的显示“你”，别人的显示发送人名字
        self.assertEqual(next_chats(alice)[0]["last_preview"], "你撤回了一条消息")
        self.assertEqual(next_chats(bob)[0]["last_preview"], "甲撤回了一条消息")
        self.assertEqual(next_chats(carol)[0]["last_preview"], "甲撤回了一条消息")


class RecallWindowTests(ServerFixture):
    def test_recall_after_window_is_rejected_and_not_pushed(self) -> None:
        # 把撤回时限调短到 1 秒，测试不用真等 2 分钟
        self.server = self.make_server(recall_window=1)
        alice, bob, _carol, group_id = make_group(self)
        ack = send_message(alice, group_id, "来不及了", 20)
        bob.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob)

        time.sleep(2.2)

        error = recall(alice, group_id, ack["msg_id"], 21)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["ref"], 21)
        self.assertEqual(error["code"], "RECALL_EXPIRED")
        self.assertEqual(error["msg"], "消息已发出超过 2 分钟，无法撤回。")
        # 拒绝时没有任何撤回推送，消息原文也原样还在
        for client in (alice, bob):
            client.expect_no_frame({"RECALLED"})
        history = get_history(alice, group_id)
        texts = [m["text"] for m in history["messages"]]
        self.assertIn("来不及了", texts)
