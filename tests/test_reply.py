"""引用回复：SEND 带 quote_msg_id、投递与拉记录带引用字段、校验与拒绝。

验收项（15 号工单）只测服务器的 TCP 协议层：测试就是真实的客户端，
连上服务器按帧收发，断言收到的帧。登录成功后服务器会紧跟 USERS 和
GROUPS 推送，断言前先消费掉（make_group 里已经收干净）。
"""

from tests.fake_model import text_response
from tests.harness import FrameClient, ServerFixture
from tests.test_agent import attach_script_model, collect_flow, send_text
from tests.test_auth import register_and_login
from tests.test_group_chat import make_group, next_chats, quiet
from tests.test_join_group import join_group
from tests.test_private_chat import open_private
from tests.test_recall import get_history, recall, recalled_notice, send_message


def send_reply(
    client: FrameClient, group_id: int, text: str, quote_msg_id: object, ref: int
) -> dict:
    """发一条带 quote_msg_id 的消息，返回它对应的 ACK 或 ERROR 帧。"""
    client.send_frame(
        {
            "type": "SEND",
            "group_id": group_id,
            "text": text,
            "quote_msg_id": quote_msg_id,
            "ref": ref,
        }
    )
    return client.recv_until(
        lambda frame: frame["type"] in ("ACK", "ERROR") and frame.get("ref") == ref
    )


class ReplyDeliveryTests(ServerFixture):
    def test_group_reply_reaches_every_member_with_quote_fields(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        first = send_message(alice, group_id, "被回复的原文", 20)
        for client in (bob, carol):
            client.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob, carol)

        # 乙回复甲的那条：自己先收到 ACK
        ack = send_reply(bob, group_id, "这是回复", first["msg_id"], 21)
        self.assertEqual(ack["type"], "ACK")
        self.assertEqual(ack["ref"], 21)
        self.assertIsInstance(ack["msg_id"], int)
        reply_id = ack["msg_id"]

        # 甲乙丙都收到带三个引用字段的 MSG
        for client, name in ((alice, "甲"), (bob, "乙"), (carol, "丙")):
            msg = client.recv_until(
                lambda frame: frame["type"] == "MSG" and frame.get("msg_id") == reply_id
            )
            self.assertEqual(msg["group_id"], group_id, name)
            self.assertEqual(msg["sender"], "乙", name)
            self.assertEqual(msg["text"], "这是回复", name)
            self.assertEqual(msg["quote_msg_id"], first["msg_id"], name)
            self.assertEqual(msg["quote_sender"], "甲", name)
            self.assertEqual(msg["quote_text"], "被回复的原文", name)

        # 重新拉记录，这条回复也带这三个字段
        for client, viewer in ((alice, "甲"), (bob, "乙"), (carol, "丙")):
            history = get_history(client, group_id)
            by_id = {m["msg_id"]: m for m in history["messages"]}
            reply = by_id[reply_id]
            self.assertEqual(reply["quote_msg_id"], first["msg_id"], viewer)
            self.assertEqual(reply["quote_sender"], "甲", viewer)
            self.assertEqual(reply["quote_text"], "被回复的原文", viewer)

        # 聊天列表的预览还是普通的样子，不带引用
        chats = next_chats(alice)
        self.assertEqual(chats[0]["last_preview"], "乙: 这是回复")


class ReplyPrivateTests(ServerFixture):
    def test_reply_in_private_chat_reaches_the_other_side(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        quiet(alice, bob)
        ack = open_private(alice, "乙")
        private_id = ack["group_id"]
        first = send_message(alice, private_id, "私聊里的原文", 20)
        quiet(alice, bob)

        # 乙回复甲的那条，只有甲收到
        reply = send_reply(bob, private_id, "私聊里的回复", first["msg_id"], 21)
        self.assertEqual(reply["type"], "ACK")
        reply_id = reply["msg_id"]
        msg = alice.recv_until(
            lambda frame: frame["type"] == "MSG" and frame.get("msg_id") == reply_id
        )
        self.assertEqual(msg["quote_msg_id"], first["msg_id"])
        self.assertEqual(msg["quote_sender"], "甲")
        self.assertEqual(msg["quote_text"], "私聊里的原文")

        # 拉记录同样带这三个字段
        for client, viewer in ((alice, "甲"), (bob, "乙")):
            history = get_history(client, private_id)
            by_id = {m["msg_id"]: m for m in history["messages"]}
            self.assertEqual(by_id[reply_id]["quote_msg_id"], first["msg_id"], viewer)
            self.assertEqual(by_id[reply_id]["quote_sender"], "甲", viewer)
            self.assertEqual(by_id[reply_id]["quote_text"], "私聊里的原文", viewer)


class QuoteSummaryTests(ServerFixture):
    def test_quote_text_truncated_at_200_chars_with_ellipsis(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        first = send_message(alice, group_id, "长" * 250, 20)
        bob.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob)

        ack = send_reply(bob, group_id, "回复长文", first["msg_id"], 21)
        self.assertEqual(ack["type"], "ACK")
        msg = alice.recv_until(
            lambda frame: (
                frame["type"] == "MSG" and frame.get("msg_id") == ack["msg_id"]
            )
        )
        self.assertEqual(msg["quote_text"], "长" * 200 + "…")

        history = get_history(alice, group_id)
        by_id = {m["msg_id"]: m for m in history["messages"]}
        self.assertEqual(by_id[ack["msg_id"]]["quote_text"], "长" * 200 + "…")

    def test_quote_text_keeps_newlines_unchanged(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        first = send_message(alice, group_id, "第一行\n第二行", 20)
        bob.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob)

        ack = send_reply(bob, group_id, "回复多行", first["msg_id"], 21)
        self.assertEqual(ack["type"], "ACK")
        msg = alice.recv_until(
            lambda frame: (
                frame["type"] == "MSG" and frame.get("msg_id") == ack["msg_id"]
            )
        )
        self.assertEqual(msg["quote_text"], "第一行\n第二行")


def assert_not_delivered_or_saved(
    clients: list[FrameClient], viewer: FrameClient, group_id: int, text: str
) -> None:
    """被拒的回复不投递也不保存：谁都收不到新的 MSG，记录里也没有它。"""
    for client in clients:
        client.expect_no_frame({"MSG"})
    history = get_history(viewer, group_id)
    texts = [m["text"] for m in history["messages"]]
    assert text not in texts, f"被拒的回复不该出现在记录里，实际：{texts}"


class QuoteRejectionTests(ServerFixture):
    """被引用的消息不满足校验：回复被拒、不保存、不投递。"""

    def assert_rejected(self, error: dict, ref: int) -> None:
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["ref"], ref)
        self.assertEqual(error["code"], "MSG_NOT_FOUND")
        self.assertEqual(error["msg"], "要回复的消息不存在或已被撤回。")

    def test_reply_to_missing_message_is_rejected(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        quiet(alice, bob, carol)

        error = send_reply(bob, group_id, "这条回复", 9999, 21)
        self.assert_rejected(error, 21)
        assert_not_delivered_or_saved([alice, carol], alice, group_id, "这条回复")

    def test_reply_to_message_in_another_chat_is_rejected(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        quiet(alice, bob)
        ack = open_private(alice, "乙")
        private_id = ack["group_id"]
        first = send_message(alice, private_id, "私聊里的原文", 20)
        quiet(alice, bob)

        # 私聊里的消息不能被这个群里的回复引用
        error = send_reply(bob, group_id, "这条回复", first["msg_id"], 21)
        self.assert_rejected(error, 21)
        assert_not_delivered_or_saved([alice], alice, group_id, "这条回复")

    def test_reply_to_message_before_own_join_is_rejected(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        first = send_message(alice, group_id, "进群前的原文", 20)
        for client in (bob, carol):
            client.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob, carol)
        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(dave)
        ack = join_group(dave, group_id)
        self.assertEqual(ack["type"], "ACK")
        for client in (alice, bob, carol, dave):
            client.recv_until(
                lambda frame: frame["type"] == "MSG" and frame.get("kind") == "notice"
            )
        quiet(alice, bob, carol, dave)

        # 丁回复自己加入之前的那条
        error = send_reply(dave, group_id, "这条回复", first["msg_id"], 21)
        self.assert_rejected(error, 21)
        assert_not_delivered_or_saved(
            [alice, bob, carol, dave], alice, group_id, "这条回复"
        )

    def test_reply_to_recalled_message_is_rejected(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        first = send_message(alice, group_id, "会被撤回的原文", 20)
        for client in (bob, carol):
            client.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob, carol)
        ack = recall(alice, group_id, first["msg_id"], 21)
        self.assertEqual(ack["type"], "ACK")
        for client in (alice, bob, carol):
            recalled_notice(client)
        quiet(alice, bob, carol)

        error = send_reply(bob, group_id, "这条回复", first["msg_id"], 22)
        self.assert_rejected(error, 22)
        assert_not_delivered_or_saved([alice, carol], alice, group_id, "这条回复")

    def test_reply_to_system_notice_is_rejected(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        quiet(alice, bob)
        history = get_history(alice, group_id)
        notice_id = next(
            m["msg_id"] for m in history["messages"] if m["kind"] == "notice"
        )

        error = send_reply(bob, group_id, "这条回复", notice_id, 21)
        self.assert_rejected(error, 21)
        assert_not_delivered_or_saved([alice], alice, group_id, "这条回复")

    def test_reply_to_agent_message_is_rejected(self) -> None:
        attach_script_model(self, text_response("Agent 的回答"))
        alice, bob, carol, group_id = make_group(self)
        send_text(alice, group_id, "@Agent 总结一下")
        _statuses, final = collect_flow(alice, group_id)
        assert final is not None and final.get("kind") == "agent"
        quiet(alice, bob, carol)

        # Agent 的消息不能被回复
        error = send_reply(bob, group_id, "这条回复", final["msg_id"], 21)
        self.assert_rejected(error, 21)
        assert_not_delivered_or_saved([alice, carol], alice, group_id, "这条回复")


class ReplyInvalidInputTests(ServerFixture):
    def test_reply_with_non_integer_quote_msg_id_is_rejected(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        quiet(alice, bob, carol)

        # 字符串、布尔、浮点数、超出 SQLite 整数范围都算类型不对
        for bad in ("123", True, False, 1.5, 2**63):
            error = send_reply(alice, group_id, "这条回复", bad, 21)
            self.assertEqual(error["type"], "ERROR", bad)
            self.assertEqual(error["ref"], 21, bad)
            self.assertEqual(error["code"], "INVALID_INPUT", bad)
            self.assertEqual(error["msg"], "回复的消息编号不正确。", bad)
        assert_not_delivered_or_saved([alice, bob, carol], alice, group_id, "这条回复")


class ReplyVisibilityTests(ServerFixture):
    def test_late_joiner_gets_reply_without_quote_fields(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        first = send_message(alice, group_id, "进群前的原文", 20)
        for client in (bob, carol):
            client.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob, carol)

        # 丁在甲发言之后才进群，看不到被引用的那条消息
        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(dave)
        ack = join_group(dave, group_id)
        self.assertEqual(ack["type"], "ACK")
        for client in (alice, bob, carol, dave):
            client.recv_until(
                lambda frame: frame["type"] == "MSG" and frame.get("kind") == "notice"
            )
        quiet(alice, bob, carol, dave)

        # 乙回复甲的那条
        reply = send_reply(bob, group_id, "这条回复", first["msg_id"], 21)
        self.assertEqual(reply["type"], "ACK")
        reply_id = reply["msg_id"]

        # 甲乙丙收到的 MSG 带引用
        for client, name in ((alice, "甲"), (bob, "乙"), (carol, "丙")):
            msg = client.recv_until(
                lambda frame: frame["type"] == "MSG" and frame.get("msg_id") == reply_id
            )
            self.assertEqual(msg["quote_msg_id"], first["msg_id"], name)
            self.assertEqual(msg["quote_sender"], "甲", name)
            self.assertEqual(msg["quote_text"], "进群前的原文", name)

        # 丁收到的 MSG 不带任何一个引用字段，对他就是普通消息
        mine = dave.recv_until(
            lambda frame: frame["type"] == "MSG" and frame.get("msg_id") == reply_id
        )
        self.assertNotIn("quote_msg_id", mine)
        self.assertNotIn("quote_sender", mine)
        self.assertNotIn("quote_text", mine)

        # 丁拉到的记录同样不带引用字段，而且看不到被回复的那条
        history = get_history(dave, group_id)
        by_id = {m["msg_id"]: m for m in history["messages"]}
        self.assertNotIn("quote_msg_id", by_id[reply_id])
        self.assertNotIn("quote_sender", by_id[reply_id])
        self.assertNotIn("quote_text", by_id[reply_id])
        self.assertNotIn(first["msg_id"], by_id)

        # 甲拉到的记录仍然带引用
        history = get_history(alice, group_id)
        by_id = {m["msg_id"]: m for m in history["messages"]}
        self.assertEqual(by_id[reply_id]["quote_msg_id"], first["msg_id"])


class RecalledQuoteTests(ServerFixture):
    def test_quote_text_becomes_empty_after_quoted_message_recalled(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        first = send_message(alice, group_id, "将被撤回的原文", 20)
        for client in (bob, carol):
            client.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob, carol)

        reply = send_reply(bob, group_id, "这条回复", first["msg_id"], 21)
        self.assertEqual(reply["type"], "ACK")
        for client in (alice, bob, carol):
            client.recv_until(
                lambda frame: (
                    frame["type"] == "MSG" and frame.get("msg_id") == reply["msg_id"]
                )
            )
        quiet(alice, bob, carol)

        # 甲撤回被引用的那条消息
        ack = recall(alice, group_id, first["msg_id"], 22)
        self.assertEqual(ack["type"], "ACK")
        for client in (alice, bob, carol):
            recalled_notice(client)
        quiet(alice, bob, carol)

        # 重新拉记录：引用里没有原文，编号和发送人还在
        for client, viewer in ((alice, "甲"), (bob, "乙"), (carol, "丙")):
            history = get_history(client, group_id)
            by_id = {m["msg_id"]: m for m in history["messages"]}
            self.assertEqual(by_id[reply["msg_id"]]["quote_text"], "", viewer)
            self.assertEqual(
                by_id[reply["msg_id"]]["quote_msg_id"], first["msg_id"], viewer
            )
            self.assertEqual(by_id[reply["msg_id"]]["quote_sender"], "甲", viewer)


class ReplyRecallTests(ServerFixture):
    def test_reply_message_can_be_recalled_by_its_sender(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        first = send_message(alice, group_id, "被回复的原文", 20)
        for client in (bob, carol):
            client.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob, carol)

        reply = send_reply(bob, group_id, "发错了的回复", first["msg_id"], 21)
        self.assertEqual(reply["type"], "ACK")
        for client in (alice, bob, carol):
            client.recv_until(
                lambda frame: (
                    frame["type"] == "MSG" and frame.get("msg_id") == reply["msg_id"]
                )
            )
        quiet(alice, bob, carol)

        # 乙撤回自己发的这条回复
        ack = recall(bob, group_id, reply["msg_id"], 22)
        self.assertEqual(ack["type"], "ACK")
        self.assertEqual(ack["msg_id"], reply["msg_id"])
        expected = {"type": "RECALLED", "group_id": group_id, "msg_id": reply["msg_id"]}
        for client, name in ((alice, "甲"), (bob, "乙"), (carol, "丙")):
            notice = recalled_notice(client)
            self.assertEqual(notice, {**expected, "by": "乙"}, name)

        # 记录里这条回复只剩撤回标记，原文不再出现
        for client, viewer in ((alice, "甲"), (bob, "乙"), (carol, "丙")):
            history = get_history(client, group_id)
            by_id = {m["msg_id"]: m for m in history["messages"]}
            self.assertTrue(by_id[reply["msg_id"]]["recalled"], viewer)
            self.assertEqual(by_id[reply["msg_id"]]["text"], "", viewer)
