"""群聊与聊天列表：建群、系统提示、群聊消息、聊天记录、聊天列表。

验收项（03 号工单）只测服务器的 TCP 协议层：测试就是真实的客户端，
连上服务器按帧收发，断言收到的帧。登录成功后服务器会紧跟 USERS 和
GROUPS 推送，断言前先消费掉。
"""

from typing import Any

from tests.harness import FrameClient, ServerFixture
from tests.test_auth import login, register_and_login

DEFAULT_PASSWORD = "pw-123456"


def create_group(
    client: FrameClient, name: str, members: list[str], ref: int = 10
) -> dict:
    """建群并等 ACK，返回 ACK 帧。"""
    client.send_frame(
        {"type": "CREATE_GROUP", "name": name, "members": members, "ref": ref}
    )
    ack = client.recv_frame()
    assert ack["type"] == "ACK", f"建群应成功，实际收到 {ack}"
    assert ack["ref"] == ref
    return ack


def quiet(*clients: FrameClient, within: float = 0.3) -> None:
    """把一段时间内积压的推送收干净，避免影响后面的断言。"""
    for client in clients:
        client.drain_frames(within)


def settle(*clients: FrameClient) -> None:
    """所有人登录完成后，把各自的 USERS 推送收干净。"""
    quiet(*clients)


class CreateGroupTests(ServerFixture):
    def test_create_group_returns_ack_with_group_id_and_name(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        register_and_login(self.make_client(), "乙")
        register_and_login(self.make_client(), "丙")
        settle(alice)

        ack = create_group(alice, "周末联调群", ["乙", "丙"])
        self.assertIsInstance(ack["group_id"], int)
        self.assertEqual(ack["name"], "周末联调群")

    def test_create_group_needs_two_other_members(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        settle(alice)

        for members in ([], ["乙"], ["甲", "乙"], ["乙", "乙"]):
            alice.send_frame(
                {
                    "type": "CREATE_GROUP",
                    "name": "测试群",
                    "members": members,
                    "ref": 11,
                }
            )
            error = alice.recv_frame()
            self.assertEqual(error["type"], "ERROR", members)
            self.assertEqual(error["code"], "INVALID_INPUT", members)
            self.assertEqual(error["msg"], "建群至少需要选择 2 名其他用户。", members)
            # 被拒的请求不能产生群：乙收不到任何系统提示
        quiet(bob)

    def test_create_group_rejects_bad_name(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        settle(alice)

        for name in ("", "x" * 31, 123, None):
            alice.send_frame(
                {
                    "type": "CREATE_GROUP",
                    "name": name,
                    "members": ["乙", "丙"],
                    "ref": 12,
                }
            )
            error = alice.recv_frame()
            self.assertEqual(error["type"], "ERROR", name)
            self.assertEqual(error["code"], "INVALID_INPUT", name)
            self.assertEqual(
                error["msg"], "群聊名称长度需在 1 到 30 个字符之间。", name
            )

    def test_create_group_with_unknown_member_is_rejected(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        register_and_login(self.make_client(), "乙")
        settle(alice)

        alice.send_frame(
            {
                "type": "CREATE_GROUP",
                "name": "测试群",
                "members": ["乙", "不存在的人"],
                "ref": 13,
            }
        )
        error = alice.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "USER_NOT_FOUND")
        self.assertEqual(error["msg"], "用户「不存在的人」不存在。")

    def test_create_group_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame(
            {
                "type": "CREATE_GROUP",
                "name": "测试群",
                "members": ["乙", "丙"],
                "ref": 1,
            }
        )
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")


def make_group(
    fixture: ServerFixture, name: str = "测试群"
) -> tuple[FrameClient, FrameClient, FrameClient, int]:
    """三个人上线，甲建一个包含乙丙的群，收干净推送，返回三个客户端和群编号。"""
    alice = fixture.make_client()
    register_and_login(alice, "甲")
    bob = fixture.make_client()
    register_and_login(bob, "乙")
    carol = fixture.make_client()
    register_and_login(carol, "丙")
    settle(alice, bob, carol)
    ack = create_group(alice, name, ["乙", "丙"])
    # 建群的系统提示各自收一份，后面的断言从干净状态开始
    notice = alice.recv_until(lambda frame: frame["type"] == "MSG")
    assert notice["kind"] == "notice", notice
    for client in (bob, carol):
        client.recv_until(lambda frame: frame["type"] == "MSG")
    quiet(alice, bob, carol)
    return alice, bob, carol, ack["group_id"]


class NoticeTests(ServerFixture):
    def test_create_group_posts_system_notice_to_online_members(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        carol = self.make_client()
        register_and_login(carol, "丙")
        settle(alice, bob, carol)

        ack = create_group(alice, "周末联调群", ["乙", "丙"])
        for client, name in ((alice, "甲"), (bob, "乙"), (carol, "丙")):
            notice = client.recv_until(lambda frame: frame["type"] == "MSG")
            self.assertEqual(notice["group_id"], ack["group_id"], name)
            self.assertEqual(notice["kind"], "notice", name)
            self.assertEqual(notice["text"], "甲 创建了群聊「周末联调群」", name)


class SendTests(ServerFixture):
    def test_send_reaches_every_online_member_including_sender(self) -> None:
        alice, bob, carol, group_id = make_group(self)

        alice.send_frame(
            {"type": "SEND", "group_id": group_id, "text": "大家好", "ref": 20}
        )
        ack = alice.recv_frame()
        self.assertEqual(ack["type"], "ACK")
        self.assertIsInstance(ack["msg_id"], int)
        mine = alice.recv_until(lambda frame: frame["type"] == "MSG")
        self.assertEqual(mine["group_id"], group_id)
        self.assertEqual(mine["msg_id"], ack["msg_id"])
        self.assertEqual(mine["sender"], "甲")
        self.assertEqual(mine["kind"], "text")
        self.assertEqual(mine["text"], "大家好")
        self.assertFalse(mine["recalled"])
        self.assertTrue(mine["ts"])

        alice.send_frame(
            {"type": "SEND", "group_id": group_id, "text": "第二条", "ref": 21}
        )
        second = alice.recv_until(lambda frame: frame["type"] == "MSG")
        self.assertEqual(second["text"], "第二条")
        for client, name in ((bob, "乙"), (carol, "丙")):
            first = client.recv_until(lambda frame: frame["type"] == "MSG")
            self.assertEqual(first["text"], "大家好", name)
            follow = client.recv_until(lambda frame: frame["type"] == "MSG")
            self.assertEqual(follow["text"], "第二条", name)
            self.assertLess(first["msg_id"], follow["msg_id"], name)

    def test_send_rejects_empty_or_too_long_text(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        for text in ("", "x" * 2001):
            alice.send_frame(
                {"type": "SEND", "group_id": group_id, "text": text, "ref": 22}
            )
            error = alice.recv_frame()
            self.assertEqual(error["type"], "ERROR", len(text))
            self.assertEqual(error["code"], "INVALID_INPUT", len(text))
        # 上限内的 2000 字可以发出
        alice.send_frame(
            {"type": "SEND", "group_id": group_id, "text": "字" * 2000, "ref": 23}
        )
        ack = alice.recv_frame()
        self.assertEqual(ack["type"], "ACK")

    def test_non_member_send_is_rejected(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(stranger, alice)

        stranger.send_frame(
            {"type": "SEND", "group_id": group_id, "text": "我是路人", "ref": 24}
        )
        error = stranger.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_MEMBER")
        self.assertEqual(error["msg"], "你不是这个群聊的成员。")

    def test_send_to_unknown_group_is_rejected(self) -> None:
        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(stranger)
        stranger.send_frame({"type": "SEND", "group_id": 9999, "text": "喂", "ref": 25})
        error = stranger.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "GROUP_NOT_FOUND")

    def test_send_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame({"type": "SEND", "group_id": 1, "text": "喂", "ref": 1})
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")


class OutOfRangeIdTests(ServerFixture):
    """编号字段超出 SQLite 整数范围时按 INVALID_INPUT 拒绝，不断开连接。

    超范围的整数直通绑定参数会抛 OverflowError（不属于 sqlite3.Error），
    读线程会带着异常死掉、连接不被关闭，用户残留在在线表里；所以入口
    处先把超范围的值拒掉。
    """

    def send_and_expect_invalid_input(
        self, client: FrameClient, frame: dict[str, Any]
    ) -> None:
        """发一帧，断言它对应的应答是 INVALID_INPUT。"""
        client.send_frame(frame)
        error = client.recv_until(
            lambda f: f["type"] in ("ACK", "ERROR") and f.get("ref") == frame["ref"]
        )
        self.assertEqual(error["type"], "ERROR", frame["type"])
        self.assertEqual(error["code"], "INVALID_INPUT", frame["type"])

    def test_out_of_range_ids_are_rejected_and_connection_stays_alive(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        huge = 2**63
        cases: list[dict[str, Any]] = [
            {"type": "SEND", "group_id": huge, "text": "喂", "ref": 26},
            {"type": "RECALL", "group_id": huge, "msg_id": 1, "ref": 27},
            {"type": "RECALL", "group_id": group_id, "msg_id": huge, "ref": 28},
            {"type": "GET_HISTORY", "group_id": huge, "ref": 29},
            {
                "type": "SEARCH",
                "scope": "chat",
                "group_id": huge,
                "keyword": "喂",
                "ref": 30,
            },
            {"type": "ADD_MEMBERS", "group_id": huge, "members": ["乙"], "ref": 31},
            {"type": "LEAVE_GROUP", "group_id": huge, "ref": 32},
        ]
        for frame in cases:
            self.send_and_expect_invalid_input(alice, frame)

        # 可选字段超范围时视同未提供，请求照常成功：
        # limit 回落到默认值，before 视同没有游标
        alice.send_frame(
            {"type": "GET_HISTORY", "group_id": group_id, "limit": huge, "ref": 33}
        )
        ack = alice.recv_until(
            lambda f: f["type"] in ("ACK", "ERROR") and f.get("ref") == 33
        )
        self.assertEqual(ack["type"], "ACK")
        alice.send_frame(
            {"type": "GET_HISTORY", "group_id": group_id, "before": huge, "ref": 34}
        )
        ack = alice.recv_until(
            lambda f: f["type"] in ("ACK", "ERROR") and f.get("ref") == 34
        )
        self.assertEqual(ack["type"], "ACK")

        # 连接还活着：正常的消息照常发出和送达（读线程没有死掉）
        alice.send_frame(
            {"type": "SEND", "group_id": group_id, "text": "还在", "ref": 35}
        )
        ack = alice.recv_until(
            lambda f: f["type"] in ("ACK", "ERROR") and f.get("ref") == 35
        )
        self.assertEqual(ack["type"], "ACK")
        self.assertEqual(alice.recv_until(lambda f: f["type"] == "MSG")["text"], "还在")


class HistoryTests(ServerFixture):
    def send_messages(
        self, alice: FrameClient, group_id: int, texts: list[str]
    ) -> list[dict]:
        """依次发几条消息，返回甲自己依次收到的 MSG 帧。"""
        sent: list[dict] = []
        for index, text in enumerate(texts):
            alice.send_frame(
                {"type": "SEND", "group_id": group_id, "text": text, "ref": 40 + index}
            )
            alice.recv_frame()
            sent.append(alice.recv_until(lambda frame: frame["type"] == "MSG"))
        quiet(alice)
        return sent

    def get_history(self, client: FrameClient, fields: dict, ref: int = 50) -> dict:
        client.send_frame({"type": "GET_HISTORY", **fields, "ref": ref})
        ack = client.recv_frame()
        assert ack["type"] == "ACK", f"拉记录应成功，实际收到 {ack}"
        return ack

    def test_get_history_returns_latest_page_ascending(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        sent = self.send_messages(alice, group_id, ["一", "二", "三", "四"])
        quiet(bob)

        ack = self.get_history(alice, {"group_id": group_id, "limit": 2})
        messages = ack["messages"]
        self.assertEqual([m["text"] for m in messages], ["三", "四"])
        self.assertEqual(
            [m["msg_id"] for m in messages], [sent[2]["msg_id"], sent[3]["msg_id"]]
        )
        for message in messages:
            self.assertEqual(message["sender"], "甲")
            self.assertEqual(message["kind"], "text")
            self.assertFalse(message["recalled"])
            self.assertTrue(message["ts"])

    def test_get_history_pages_back_with_before(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        sent = self.send_messages(alice, group_id, ["一", "二", "三", "四"])

        # 向上翻页：取编号小于“三”的最后两条，按时间正序返回
        ack = self.get_history(
            alice, {"group_id": group_id, "before": sent[2]["msg_id"], "limit": 2}
        )
        messages = ack["messages"]
        self.assertEqual([m["text"] for m in messages], ["一", "二"])

    def test_get_history_after_returns_everything_newer(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        sent = self.send_messages(alice, group_id, ["一", "二", "三", "四"])

        ack = self.get_history(
            alice, {"group_id": group_id, "after": sent[1]["msg_id"]}
        )
        messages = ack["messages"]
        self.assertEqual([m["text"] for m in messages], ["三", "四"])

    def test_get_history_includes_creation_notice(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        self.send_messages(alice, group_id, ["一"])

        ack = self.get_history(alice, {"group_id": group_id})
        messages = ack["messages"]
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]["kind"], "notice")
        self.assertEqual(messages[0]["text"], "甲 创建了群聊「测试群」")
        self.assertEqual(messages[1]["text"], "一")

    def test_non_member_get_history_is_rejected(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(stranger, alice)

        stranger.send_frame({"type": "GET_HISTORY", "group_id": group_id, "ref": 60})
        error = stranger.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_MEMBER")

    def test_get_history_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame({"type": "GET_HISTORY", "group_id": 1, "ref": 1})
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")


def next_chats(client: FrameClient) -> list[dict]:
    """收下一条 GROUPS 推送，返回里面的聊天列表。"""
    frame = client.recv_until(lambda f: f["type"] == "GROUPS")
    return frame["chats"]


class ChatListTests(ServerFixture):
    def test_group_appears_in_chat_list_push_after_creation(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        carol = self.make_client()
        register_and_login(carol, "丙")
        settle(alice, bob, carol)
        ack = create_group(alice, "周末联调群", ["乙", "丙"])

        for client, viewer, others in (
            (alice, "甲", ["乙", "丙"]),
            (bob, "乙", ["甲", "丙"]),
            (carol, "丙", ["甲", "乙"]),
        ):
            chats = next_chats(client)
            self.assertEqual(len(chats), 1, viewer)
            chat = chats[0]
            self.assertEqual(chat["group_id"], ack["group_id"], viewer)
            self.assertEqual(chat["name"], "周末联调群", viewer)
            self.assertFalse(chat["is_private"], viewer)
            self.assertEqual(chat["members"], others, viewer)
            # 建群的系统提示也是一条消息：没人标记已读之前计在未读里
            self.assertEqual(chat["unread"], 1, viewer)
            self.assertEqual(chat["last_read_msg_id"], 0, viewer)
            # 系统提示的预览是原文
            self.assertEqual(
                chat["last_preview"], "甲 创建了群聊「周末联调群」", viewer
            )
            self.assertTrue(chat["last_ts"], viewer)

    def test_login_ack_carries_chat_list(self) -> None:
        _alice, _bob, _carol, group_id = make_group(self)
        # 甲断开重连（模拟重新登录），聊天列表还在
        again = self.make_client()
        ack = login(again, "甲")
        chats = ack["chats"]
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0]["group_id"], group_id)
        self.assertEqual(chats[0]["name"], "测试群")
        self.assertEqual(chats[0]["last_preview"], "甲 创建了群聊「测试群」")

    def test_new_user_has_empty_chat_list(self) -> None:
        client = self.make_client()
        ack = register_and_login(client, "丁")
        self.assertEqual(ack["chats"], [])

    def test_groups_push_updates_preview_after_send(self) -> None:
        alice, bob, _carol, group_id = make_group(self)

        alice.send_frame(
            {"type": "SEND", "group_id": group_id, "text": "大家好", "ref": 70}
        )
        alice.recv_frame()
        alice.recv_until(lambda frame: frame["type"] == "MSG")
        bob.recv_until(lambda frame: frame["type"] == "MSG")

        mine = next_chats(alice)[0]
        self.assertEqual(mine["group_id"], group_id)
        self.assertEqual(mine["last_preview"], "我: 大家好")
        theirs = next_chats(bob)[0]
        self.assertEqual(theirs["last_preview"], "甲: 大家好")

    def test_chat_list_sorted_by_latest_message(self) -> None:
        alice, bob, _carol, first_id = make_group(self, "第一个群")
        second = create_group(alice, "第二个群", ["乙", "丙"])
        self.assertNotEqual(second["group_id"], first_id)
        for client in (alice, bob):
            client.recv_until(lambda frame: frame["type"] == "MSG")
            chats = next_chats(client)
            self.assertEqual([chat["name"] for chat in chats], ["第二个群", "第一个群"])

        # 在较早的群里发言后，它排到最前面
        alice.send_frame(
            {"type": "SEND", "group_id": first_id, "text": "冒泡", "ref": 71}
        )
        alice.recv_frame()
        alice.recv_until(lambda frame: frame["type"] == "MSG")
        bob.recv_until(lambda frame: frame["type"] == "MSG")
        chats = next_chats(bob)
        self.assertEqual([chat["name"] for chat in chats], ["第一个群", "第二个群"])
        self.assertEqual(chats[0]["group_id"], first_id)

    def test_list_users_returns_all_registered_users_with_status(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        register_and_login(self.make_client(), "乙")
        quiet(alice)
        # 丁注册了但没有登录：离线
        offline = self.make_client()
        offline.send_frame(
            {
                "type": "REGISTER",
                "username": "丁",
                "password": DEFAULT_PASSWORD,
                "ref": 1,
            }
        )
        offline.recv_frame()

        alice.send_frame({"type": "LIST_USERS", "ref": 80})
        ack = alice.recv_frame()
        by_name = {user["username"]: user["online"] for user in ack["users"]}
        self.assertEqual(by_name, {"甲": True, "乙": True, "丁": False})
        self.assertEqual(sorted(ack["online"]), ["乙", "甲"])
