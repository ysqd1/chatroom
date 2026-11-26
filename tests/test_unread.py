"""未读数与已读位置：MARK_READ、聊天列表的未读数、离线补看、实时已读。

验收项（06 号工单）只测服务器的 TCP 协议层：测试就是真实的客户端，
连上服务器按帧收发，断言收到的帧。登录成功后服务器会紧跟 USERS 和
GROUPS 推送，断言前先消费掉（make_group 里已经收干净）。

未读数的口径按 spec：成员的已读位置之后、可见记录范围内的消息数量。
服务器从不替用户标已读——只有 MARK_READ 能推进已读位置，所以建群提示
和发送者自己发的消息在被确认之前也一样计在未读里。
"""

from tests.harness import FrameClient, ServerFixture
from tests.test_auth import login, register, register_and_login
from tests.test_group_chat import make_group, next_chats, quiet
from tests.test_member_mgmt import add_members
from tests.test_private_chat import open_private
from tests.test_recall import send_message


def mark_read(client: FrameClient, group_id: int, up_to: int, ref: int) -> dict:
    """上报已读位置，返回这条请求对应的 ACK 或 ERROR 帧。"""
    client.send_frame(
        {"type": "MARK_READ", "group_id": group_id, "up_to": up_to, "ref": ref}
    )
    return ack_with_ref(client, ref)


def ack_with_ref(client: FrameClient, ref: int) -> dict:
    """收下一条 ref 匹配的 ACK 或 ERROR 应答，其余推送留在积压队列。"""
    return client.recv_until(
        lambda frame: frame["type"] in ("ACK", "ERROR") and frame.get("ref") == ref
    )


def next_message_with_id(client: FrameClient, msg_id: int) -> dict:
    """收下一条指定编号的 MSG 帧。"""
    return client.recv_until(
        lambda frame: frame["type"] == "MSG" and frame.get("msg_id") == msg_id
    )


def next_chats_read_to(client: FrameClient, msg_id: int) -> list[dict]:
    """收下一条已读位置推进到 msg_id 的 GROUPS，返回聊天列表。

    新消息触发的 GROUPS（未读还没确认）可能先到，这里跳过它们。
    """
    frame = client.recv_until(
        lambda f: f["type"] == "GROUPS" and f["chats"][0]["last_read_msg_id"] == msg_id
    )
    return frame["chats"]


def get_history_after(
    client: FrameClient, group_id: int, after: int, ref: int, limit: int = 100
) -> list[dict]:
    """拉已读位置之后的一批消息（时间正序），返回消息列表。"""
    client.send_frame(
        {
            "type": "GET_HISTORY",
            "group_id": group_id,
            "after": after,
            "limit": limit,
            "ref": ref,
        }
    )
    ack = client.recv_until(
        lambda frame: frame["type"] == "ACK" and frame.get("ref") == ref
    )
    assert ack["type"] == "ACK", f"拉记录应成功，实际收到 {ack}"
    return ack["messages"]


def read_everything(client: FrameClient, group_id: int, ref: int = 60) -> int:
    """模拟把聊天全部看过：拉最近一页并确认到最新一条，返回已读位置。"""
    messages = get_history_after(client, group_id, 0, ref)
    assert messages, "聊天里应至少有一条消息"
    up_to = messages[-1]["msg_id"]
    result = mark_read(client, group_id, up_to, ref + 1)
    assert result["type"] == "ACK", f"标记已读应成功，实际收到 {result}"
    quiet(client)
    return up_to


class ChatListUnreadTests(ServerFixture):
    def test_chat_list_push_carries_unread_and_read_position(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        send_message(alice, group_id, "一", 20)
        send_message(alice, group_id, "二", 21)
        # 前两条消息触发的推送收干净，第三条的留给断言
        quiet(alice, bob)
        send_message(alice, group_id, "三", 22)

        # 没有人标记过已读：未读 = 建群提示 + 三条消息，已读位置都还在 0。
        # 服务器不替用户标已读，发送者自己的消息也一样计未读。
        for client in (alice, bob):
            chats = next_chats(client)
            self.assertEqual(len(chats), 1)
            self.assertEqual(chats[0]["group_id"], group_id)
            self.assertEqual(chats[0]["unread"], 4)
            self.assertEqual(chats[0]["last_read_msg_id"], 0)


class VisibleRecordUnreadTests(ServerFixture):
    """未读数只在可见记录里数：被拉进已有消息的群，加入前的不算。"""

    def test_added_member_unread_counts_only_messages_after_joining(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        send_message(alice, group_id, "进群前一", 20)
        send_message(alice, group_id, "进群前二", 21)
        quiet(alice, bob)

        # 甲把一直在线的丁拉进群：成员行记下加入时已有的最大消息编号
        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(dave)
        ack = add_members(alice, group_id, ["丁"], ref=30)
        self.assertEqual(ack["type"], "ACK")
        # 拉人提示和各自的 GROUPS 收干净
        quiet(alice, bob, dave)

        # 丁重新登录：登录下发的聊天列表里，未读只算加入之后的消息
        # （拉人提示一条），加入前的建群提示和两条消息不算
        again = self.make_client()
        chats = login(again, "丁")["chats"]
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0]["group_id"], group_id)
        self.assertEqual(chats[0]["unread"], 1)
        self.assertEqual(chats[0]["last_read_msg_id"], 0)

        # 补看：从已读位置拉回来的也只有加入后的消息
        messages = get_history_after(again, group_id, 0, ref=40)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["kind"], "notice")

        # 全部显示之后标记已读，未读清零
        result = mark_read(again, group_id, messages[-1]["msg_id"], 41)
        self.assertEqual(result["type"], "ACK")
        chats = next_chats(again)
        self.assertEqual(chats[0]["unread"], 0)


class MarkReadTests(ServerFixture):
    def test_mark_read_advances_position_and_pushes_chats_to_reporter(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        send_message(alice, group_id, "一", 20)
        second = send_message(alice, group_id, "二", 21)
        quiet(alice, bob)

        result = mark_read(bob, group_id, second["msg_id"], 30)
        self.assertEqual(result["type"], "ACK")
        self.assertEqual(result["ref"], 30)
        self.assertEqual(result["group_id"], group_id)
        self.assertEqual(result["last_read_msg_id"], second["msg_id"])

        # 已读位置变化推给上报的人自己：确认到最新一条后未读清零
        chats = next_chats(bob)
        self.assertEqual(chats[0]["unread"], 0)
        self.assertEqual(chats[0]["last_read_msg_id"], second["msg_id"])

        # 别人的聊天列表不受影响：甲的已读位置没变，不会有新 GROUPS
        quiet(alice)
        alice.expect_no_frame({"GROUPS"})

        # 甲也确认到第二条：未读数清到 0
        result = mark_read(alice, group_id, second["msg_id"], 31)
        self.assertEqual(result["type"], "ACK")
        chats = next_chats(alice)
        self.assertEqual(chats[0]["unread"], 0)
        self.assertEqual(chats[0]["last_read_msg_id"], second["msg_id"])
        quiet(bob)

    def test_mark_read_never_moves_backwards(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        first = send_message(alice, group_id, "一", 20)
        second = send_message(alice, group_id, "二", 21)
        quiet(alice, bob)
        mark_read(bob, group_id, second["msg_id"], 30)
        next_chats(bob)
        quiet(bob)

        # 用更早的位置上报也不后退：位置停在已读到的最新一条
        result = mark_read(bob, group_id, first["msg_id"], 32)
        self.assertEqual(result["type"], "ACK")
        self.assertEqual(result["last_read_msg_id"], second["msg_id"])
        # 位置没有变化，不推送聊天列表
        bob.expect_no_frame({"GROUPS"})

        # 重新登录后已读位置还是最新的
        again = self.make_client()
        login_ack = login(again, "乙")
        chats = login_ack["chats"]
        self.assertEqual(chats[0]["last_read_msg_id"], second["msg_id"])

    def test_mark_read_rejects_bad_input_and_non_members(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        quiet(alice)
        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(stranger, alice)

        # 缺 up_to、负数、布尔都不收
        for fields in ({}, {"up_to": -1}, {"up_to": True}):
            alice.send_frame(
                {"type": "MARK_READ", "group_id": group_id, **fields, "ref": 40}
            )
            error = alice.recv_frame()
            self.assertEqual(error["type"], "ERROR", fields)
            self.assertEqual(error["code"], "INVALID_INPUT", fields)
        # 非成员、群不存在
        error = mark_read(stranger, group_id, 1, 41)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_MEMBER")
        error = mark_read(alice, 9999, 1, 42)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "GROUP_NOT_FOUND")
        quiet(alice, stranger)

    def test_mark_read_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame({"type": "MARK_READ", "group_id": 1, "up_to": 1, "ref": 1})
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")


class OfflineUnreadTests(ServerFixture):
    def test_group_unread_accumulates_while_offline_and_clears_after_catch_up(
        self,
    ) -> None:
        alice, bob, carol, group_id = make_group(self)
        read_pos = read_everything(bob, group_id, ref=60)
        quiet(alice, bob, carol)

        # 乙正常退出下线；下线不改变成员身份，也不投递消息
        bob.send_frame({"type": "LOGOUT", "ref": 65})
        self.assertEqual(bob.recv_frame()["type"], "ACK")
        bob.expect_close()
        quiet(alice, carol)

        sent = [
            send_message(alice, group_id, "离线一", 66),
            send_message(alice, group_id, "离线二", 67),
            send_message(alice, group_id, "离线三", 68),
        ]
        quiet(alice, carol)

        # 重新登录：登录下发的聊天列表带着这 3 条的未读和之前的已读位置
        again = self.make_client()
        login_ack = login(again, "乙")
        chats = login_ack["chats"]
        self.assertEqual(len(chats), 1)
        self.assertEqual(chats[0]["group_id"], group_id)
        self.assertEqual(chats[0]["unread"], 3)
        self.assertEqual(chats[0]["last_read_msg_id"], read_pos)

        # 打开聊天把已读位置之后的全部消息一次拉回：正好是下线期间那 3 条
        messages = get_history_after(again, group_id, read_pos, ref=70)
        self.assertEqual([m["text"] for m in messages], ["离线一", "离线二", "离线三"])
        self.assertEqual([m["msg_id"] for m in messages], [m["msg_id"] for m in sent])

        # 全部显示之后才标记已读：未读清零，重新登录后也还是 0
        result = mark_read(again, group_id, messages[-1]["msg_id"], 71)
        self.assertEqual(result["type"], "ACK")
        self.assertEqual(result["last_read_msg_id"], messages[-1]["msg_id"])
        chats = next_chats(again)
        self.assertEqual(chats[0]["unread"], 0)
        quiet(again)

        final = self.make_client()
        login_ack = login(final, "乙")
        self.assertEqual(login_ack["chats"][0]["unread"], 0)

    def test_private_unread_waits_for_offline_partner(self) -> None:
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
        send_message(alice, group_id, "留言一", 17)
        send_message(alice, group_id, "留言二", 18)
        quiet(alice)

        # 丁上线：私聊的未读数和已读位置随登录下发
        ding = self.make_client()
        login_ack = login(ding, "丁")
        chats = login_ack["chats"]
        self.assertEqual(len(chats), 1)
        self.assertTrue(chats[0]["is_private"])
        self.assertEqual(chats[0]["members"], ["甲"])
        self.assertEqual(chats[0]["unread"], 2)
        self.assertEqual(chats[0]["last_read_msg_id"], 0)

        messages = get_history_after(ding, group_id, 0, ref=19)
        self.assertEqual([m["text"] for m in messages], ["留言一", "留言二"])
        result = mark_read(ding, group_id, messages[-1]["msg_id"], 20)
        self.assertEqual(result["type"], "ACK")
        chats = next_chats(ding)
        self.assertEqual(chats[0]["unread"], 0)


class UnreadMoreThanOnePageTests(ServerFixture):
    def send_many(
        self, sender: FrameClient, group_id: int, count: int, first_ref: int = 100
    ) -> list[int]:
        """连发 count 条消息，返回它们的编号；推送留在积压队列里。"""
        msg_ids: list[int] = []
        for index in range(count):
            ref = first_ref + index
            sender.send_frame(
                {
                    "type": "SEND",
                    "group_id": group_id,
                    "text": f"未读{index}",
                    "ref": ref,
                }
            )
            ack = ack_with_ref(sender, ref)
            assert ack["type"] == "ACK", f"发送应成功，实际收到 {ack}"
            msg_ids.append(ack["msg_id"])
        return msg_ids

    def test_full_unread_fetched_in_batches_then_cleared(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        read_pos = read_everything(bob, group_id, ref=60)
        quiet(alice, bob, carol)

        # 乙下线，甲发 120 条：一页（100 条）装不下
        bob.send_frame({"type": "LOGOUT", "ref": 65})
        self.assertEqual(bob.recv_frame()["type"], "ACK")
        bob.expect_close()
        quiet(alice, carol)
        expected_ids = self.send_many(alice, group_id, 120)
        quiet(alice, carol)

        # 重新登录：120 条都在未读里
        again = self.make_client()
        login_ack = login(again, "乙")
        self.assertEqual(login_ack["chats"][0]["unread"], 120)
        self.assertEqual(login_ack["chats"][0]["last_read_msg_id"], read_pos)

        # 客户端按 after + 每批 100 条翻页，直到取完
        fetched: list[dict] = []
        cursor = read_pos
        ref = 70
        while True:
            batch = get_history_after(again, group_id, cursor, ref=ref)
            ref += 1
            if not batch:
                break
            fetched.extend(batch)
            if len(batch) < 100:
                break
            cursor = batch[-1]["msg_id"]
        self.assertEqual(len(fetched), 120)
        self.assertEqual([m["msg_id"] for m in fetched], expected_ids)
        self.assertEqual([m["text"] for m in fetched], [f"未读{i}" for i in range(120)])

        # 全部显示之后才标记已读：一次推进到最后一条，未读数清零
        result = mark_read(again, group_id, fetched[-1]["msg_id"], ref)
        self.assertEqual(result["type"], "ACK")
        chats = next_chats(again)
        self.assertEqual(chats[0]["unread"], 0)
        quiet(again)
        final = self.make_client()
        self.assertEqual(login(final, "乙")["chats"][0]["unread"], 0)


class LiveReadTests(ServerFixture):
    def test_staying_in_chat_keeps_position_current_so_relogin_has_no_unread(
        self,
    ) -> None:
        alice, bob, carol, group_id = make_group(self)
        read_everything(bob, group_id, ref=60)
        quiet(alice, bob, carol)

        # 乙停留在聊天里：每来一条新消息，显示出来就立即上报已读
        for index in range(3):
            ref = 70 + index
            sent = send_message(alice, group_id, f"实时{index}", ref)
            mine = next_message_with_id(bob, sent["msg_id"])
            self.assertEqual(mine["text"], f"实时{index}")
            result = mark_read(bob, group_id, mine["msg_id"], 80 + index)
            self.assertEqual(result["type"], "ACK")
            self.assertEqual(result["last_read_msg_id"], mine["msg_id"])
            # 新消息触发的 GROUPS（未读还是 1）可能先到，MARK_READ 触发的
            # 推送紧随其后把已读位置推进到这条消息、未读回到 0。短暂的
            # 跳动由客户端消化：正打开的聊天不显示未读数。
            chats = next_chats_read_to(bob, mine["msg_id"])
            self.assertEqual(chats[0]["unread"], 0)
            self.assertEqual(chats[0]["last_read_msg_id"], mine["msg_id"])
        quiet(alice, carol)

        # 之后直接下线再登录：看过的不算未读，仍是 0
        bob.send_frame({"type": "LOGOUT", "ref": 90})
        logout_ack = bob.recv_until(
            lambda frame: frame["type"] == "ACK" and frame.get("ref") == 90
        )
        self.assertEqual(logout_ack["type"], "ACK")
        bob.expect_close()
        quiet(alice, carol)
        again = self.make_client()
        login_ack = login(again, "乙")
        self.assertEqual(login_ack["chats"][0]["unread"], 0)
        self.assertEqual(login_ack["chats"][0]["last_read_msg_id"], sent["msg_id"])
