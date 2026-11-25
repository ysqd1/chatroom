"""私聊：OPEN_PRIVATE、两个人之间只有一个私聊、消息只投给对方、聊天列表延迟出现。

验收项（04 号工单）只测服务器的 TCP 协议层：测试就是真实的客户端，
连上服务器按帧收发，断言收到的帧。登录成功后服务器会紧跟 USERS 和
GROUPS 推送，断言前先消费掉。
"""

from tests.harness import FrameClient, ServerFixture
from tests.test_auth import login, register, register_and_login
from tests.test_group_chat import next_chats, quiet, settle


def open_private(client: FrameClient, username: str, ref: int = 10) -> dict:
    """打开（或找到）和某个用户的私聊，返回 ACK 帧。"""
    client.send_frame({"type": "OPEN_PRIVATE", "username": username, "ref": ref})
    ack = client.recv_frame()
    assert ack["type"] == "ACK", f"打开私聊应成功，实际收到 {ack}"
    assert ack["ref"] == ref
    return ack


def send_private_message(
    client: FrameClient, group_id: int, text: str, ref: int = 20
) -> dict:
    """在一个聊天里发一条消息，返回发送者的 MSG 帧。"""
    client.send_frame({"type": "SEND", "group_id": group_id, "text": text, "ref": ref})
    ack = client.recv_frame()
    assert ack["type"] == "ACK", f"发送应成功，实际收到 {ack}"
    return client.recv_until(lambda frame: frame["type"] == "MSG")


class OpenPrivateTests(ServerFixture):
    def test_open_private_returns_new_private_group(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        quiet(alice, bob)

        ack = open_private(alice, "乙")
        self.assertIsInstance(ack["group_id"], int)
        self.assertEqual(ack["name"], "乙")
        self.assertTrue(ack["is_private"])

    def test_same_pair_always_gets_the_same_private_chat(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        quiet(alice, bob)

        first = open_private(alice, "乙", ref=10)
        again = open_private(alice, "乙", ref=11)
        self.assertEqual(again["group_id"], first["group_id"])
        # 反方向打开也是同一个私聊
        reverse = open_private(bob, "甲", ref=12)
        self.assertEqual(reverse["group_id"], first["group_id"])
        self.assertEqual(reverse["name"], "甲")
        self.assertTrue(reverse["is_private"])

    def test_open_private_with_self_is_rejected(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        quiet(alice)

        alice.send_frame({"type": "OPEN_PRIVATE", "username": "甲", "ref": 13})
        error = alice.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "INVALID_INPUT")
        self.assertEqual(error["msg"], "不能和自己私聊。")

    def test_open_private_with_agent_is_rejected(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        quiet(alice)

        alice.send_frame({"type": "OPEN_PRIVATE", "username": "Agent", "ref": 14})
        error = alice.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "INVALID_INPUT")
        self.assertEqual(error["msg"], "不能和 Agent 私聊。")

    def test_open_private_unknown_user_is_rejected(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        quiet(alice)

        alice.send_frame({"type": "OPEN_PRIVATE", "username": "不存在的人", "ref": 15})
        error = alice.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "USER_NOT_FOUND")
        self.assertEqual(error["msg"], "用户「不存在的人」不存在。")

    def test_open_private_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame({"type": "OPEN_PRIVATE", "username": "甲", "ref": 1})
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")


class PrivateDeliveryTests(ServerFixture):
    def make_pair(self) -> tuple[FrameClient, FrameClient, int]:
        """甲乙上线，甲打开和乙的私聊，收干净推送，返回两个客户端和私聊编号。"""
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        settle(alice, bob)
        ack = open_private(alice, "乙")
        # 打开私聊本身不产生任何推送：没有系统提示，聊天列表也不变
        quiet(alice, bob)
        return alice, bob, ack["group_id"]

    def test_open_private_produces_no_frames(self) -> None:
        alice, bob, _group_id = self.make_pair()

        alice.expect_no_frame({"MSG", "GROUPS"})
        bob.expect_no_frame({"MSG", "GROUPS"})

    def test_private_message_only_reaches_the_other_party(self) -> None:
        alice, bob, group_id = self.make_pair()
        carol = self.make_client()
        register_and_login(carol, "丙")
        quiet(alice, bob, carol)

        mine = send_private_message(alice, group_id, "只有你能看到")
        self.assertEqual(mine["group_id"], group_id)
        self.assertEqual(mine["sender"], "甲")
        self.assertEqual(mine["text"], "只有你能看到")

        theirs = bob.recv_until(lambda frame: frame["type"] == "MSG")
        self.assertEqual(theirs["group_id"], group_id)
        self.assertEqual(theirs["msg_id"], mine["msg_id"])
        self.assertEqual(theirs["text"], "只有你能看到")

        # 丙虽然是聊天室成员，但和这个私聊无关，什么都收不到
        carol.expect_no_frame({"MSG", "GROUPS"})

    def test_private_history_is_hidden_from_strangers(self) -> None:
        alice, _bob, group_id = self.make_pair()
        send_private_message(alice, group_id, "悄悄话")
        quiet(alice)

        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(stranger, alice)

        stranger.send_frame({"type": "GET_HISTORY", "group_id": group_id, "ref": 30})
        error = stranger.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_MEMBER")

    def test_both_can_read_the_shared_history(self) -> None:
        alice, bob, group_id = self.make_pair()
        first = send_private_message(alice, group_id, "第一条")
        # 乙收甲这条消息的推送和随之而来的 GROUPS，再轮到乙发
        bob.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob)
        second = send_private_message(bob, group_id, "第二条", ref=21)
        quiet(alice, bob)

        for client in (alice, bob):
            client.send_frame({"type": "GET_HISTORY", "group_id": group_id, "ref": 31})
            ack = client.recv_frame()
            self.assertEqual(ack["type"], "ACK")
            messages = ack["messages"]
            self.assertEqual([m["text"] for m in messages], ["第一条", "第二条"])
            self.assertEqual(messages[0]["msg_id"], first["msg_id"])
            self.assertEqual(messages[1]["msg_id"], second["msg_id"])
            self.assertEqual(messages[1]["sender"], "乙")


class PrivateChatListTests(ServerFixture):
    def make_pair(self) -> tuple[FrameClient, FrameClient, int]:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        settle(alice, bob)
        ack = open_private(alice, "乙")
        quiet(alice, bob)
        return alice, bob, ack["group_id"]

    def test_private_chat_absent_from_lists_before_first_message(self) -> None:
        alice, bob, group_id = self.make_pair()

        # 打开私聊不推送聊天列表；再等一段确认没有 GROUPS 到达
        alice.expect_no_frame({"GROUPS"})
        bob.expect_no_frame({"GROUPS"})

        # 重新登录后聊天列表里也没有这个空私聊
        again = self.make_client()
        login_ack = login(again, "甲")
        self.assertEqual(login_ack["chats"], [])
        again.send_frame({"type": "GET_HISTORY", "group_id": group_id, "ref": 40})
        ack = again.recv_frame()
        self.assertEqual(ack["type"], "ACK")
        self.assertEqual(ack["messages"], [])

    def test_private_chat_enters_both_lists_after_first_message(self) -> None:
        alice, bob, group_id = self.make_pair()
        sent = send_private_message(alice, group_id, "在吗")

        mine = next_chats(alice)
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["group_id"], group_id)
        self.assertTrue(mine[0]["is_private"])
        self.assertEqual(mine[0]["name"], "乙")
        self.assertEqual(mine[0]["members"], ["乙"])
        self.assertEqual(mine[0]["last_preview"], "我: 在吗")
        self.assertEqual(mine[0]["last_read_msg_id"], 0)
        # 已读只由客户端确认：甲发的这条在 MARK_READ 之前也计在她的未读里
        self.assertEqual(mine[0]["unread"], 1)
        self.assertEqual(mine[0]["last_ts"], sent["ts"])

        theirs = next_chats(bob)
        self.assertEqual(len(theirs), 1)
        self.assertEqual(theirs[0]["group_id"], group_id)
        self.assertTrue(theirs[0]["is_private"])
        self.assertEqual(theirs[0]["name"], "甲")
        self.assertEqual(theirs[0]["members"], ["甲"])
        self.assertEqual(theirs[0]["last_preview"], "甲: 在吗")

    def test_message_to_offline_user_is_waiting_on_login(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        quiet(alice)
        # 丁注册了但一直不在线
        offline = self.make_client()
        register(offline, "丁")
        offline.close()
        self.clients.remove(offline)

        ack = open_private(alice, "丁", ref=16)
        group_id = ack["group_id"]
        send_private_message(alice, group_id, "留言给你")
        quiet(alice)

        ding = self.make_client()
        login_ack = login(ding, "丁")
        chats = login_ack["chats"]
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0]["group_id"], group_id)
        self.assertTrue(chats[0]["is_private"])
        self.assertEqual(chats[0]["members"], ["甲"])
        self.assertEqual(chats[0]["last_preview"], "甲: 留言给你")

        ding.send_frame({"type": "GET_HISTORY", "group_id": group_id, "ref": 41})
        history = ding.recv_frame()
        self.assertEqual(history["type"], "ACK")
        self.assertEqual([m["text"] for m in history["messages"]], ["留言给你"])
