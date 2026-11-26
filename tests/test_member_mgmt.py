"""群成员管理：ADD_MEMBERS 拉人、LEAVE_GROUP 退群、系统提示、可见记录。

验收项（05 号工单）只测服务器的 TCP 协议层：测试就是真实的客户端，
连上服务器按帧收发，断言收到的帧。登录成功后服务器会紧跟 USERS 和
GROUPS 推送，断言前先消费掉。
"""

from tests.harness import FrameClient, ServerFixture
from tests.test_auth import login, register_and_login
from tests.test_group_chat import make_group, next_chats, quiet
from tests.test_private_chat import open_private


def add_members(
    client: FrameClient, group_id: int, members: list[str], ref: int = 30
) -> dict:
    """发一条 ADD_MEMBERS 请求，返回它对应的 ACK 或 ERROR 帧。"""
    client.send_frame(
        {"type": "ADD_MEMBERS", "group_id": group_id, "members": members, "ref": ref}
    )
    return client.recv_until(
        lambda frame: frame["type"] in ("ACK", "ERROR") and frame.get("ref") == ref
    )


def leave_group(client: FrameClient, group_id: int, ref: int = 30) -> dict:
    """发一条 LEAVE_GROUP 请求，返回它对应的 ACK 或 ERROR 帧。"""
    client.send_frame({"type": "LEAVE_GROUP", "group_id": group_id, "ref": ref})
    return client.recv_until(
        lambda frame: frame["type"] in ("ACK", "ERROR") and frame.get("ref") == ref
    )


def invite_notice(client: FrameClient) -> dict:
    """收下一条拉人的系统提示。"""
    return client.recv_until(
        lambda frame: frame["type"] == "MSG" and frame.get("kind") == "notice"
    )


class AddMembersTests(ServerFixture):
    def test_add_members_posts_invite_notice_to_every_member(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(alice, bob, carol, dave)

        ack = add_members(alice, group_id, ["丁"], ref=31)
        self.assertEqual(ack["type"], "ACK")
        self.assertEqual(ack["group_id"], group_id)

        expected = "甲 邀请 丁 加入了群聊"
        for client, name in ((alice, "甲"), (bob, "乙"), (carol, "丙"), (dave, "丁")):
            notice = invite_notice(client)
            self.assertEqual(notice["group_id"], group_id, name)
            self.assertEqual(notice["text"], expected, name)

    def test_added_online_member_sees_group_in_chat_list_at_once(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(alice, bob, carol, dave)

        add_members(alice, group_id, ["丁"], ref=31)
        invite_notice(dave)

        chats = next_chats(dave)
        self.assertEqual(len(chats), 1)
        chat = chats[0]
        self.assertEqual(chat["group_id"], group_id)
        self.assertEqual(chat["name"], "测试群")
        self.assertFalse(chat["is_private"])
        self.assertEqual(chat["members"], ["甲", "乙", "丙"])
        self.assertEqual(chat["last_preview"], "甲 邀请 丁 加入了群聊")

        # 老成员的聊天列表也刷新：成员里多了丁
        refreshed = next_chats(alice)
        self.assertEqual(len(refreshed), 1)
        self.assertEqual(refreshed[0]["members"], ["乙", "丙", "丁"])

    def test_invite_notice_lists_every_added_name_in_order(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        register_and_login(self.make_client(), "丁")
        register_and_login(self.make_client(), "戊")
        quiet(alice)

        add_members(alice, group_id, ["戊", "丁"], ref=32)
        notice = invite_notice(alice)
        self.assertEqual(notice["text"], "甲 邀请 戊、丁 加入了群聊")


class AddMembersErrorTests(ServerFixture):
    def test_non_member_cannot_add_members(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(alice, stranger)

        error = add_members(stranger, group_id, ["丁"], ref=33)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_MEMBER")
        self.assertEqual(error["msg"], "你不是这个群聊的成员。")
        # 被拒的请求什么都没发生：甲收不到系统提示
        alice.expect_no_frame({"MSG"})

    def test_add_members_to_unknown_group_is_rejected(self) -> None:
        client = self.make_client()
        register_and_login(client, "丁")
        quiet(client)

        error = add_members(client, 9999, ["丁"], ref=34)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "GROUP_NOT_FOUND")
        self.assertEqual(error["msg"], "群聊不存在。")

    def test_add_members_with_unknown_user_is_rejected_without_adding(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(alice, dave)

        error = add_members(alice, group_id, ["丁", "不存在的人"], ref=35)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "USER_NOT_FOUND")
        self.assertEqual(error["msg"], "用户「不存在的人」不存在。")
        # 一个都不会加：丁什么都没收到，也进不了群
        dave.expect_no_frame({"MSG", "GROUPS"})
        dave.send_frame({"type": "GET_HISTORY", "group_id": group_id, "ref": 36})
        reply = dave.recv_frame()
        self.assertEqual(reply["type"], "ERROR")
        self.assertEqual(reply["code"], "NOT_MEMBER")

    def test_add_members_with_everyone_already_inside_is_rejected(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        quiet(alice)

        error = add_members(alice, group_id, ["乙", "乙"], ref=37)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "ALL_INSIDE_GROUP")
        self.assertEqual(error["msg"], "所选用户均已在群内。")

    def test_add_members_with_empty_list_is_rejected(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        quiet(alice)

        for members in ([], "乙", [123]):
            alice.send_frame(
                {
                    "type": "ADD_MEMBERS",
                    "group_id": group_id,
                    "members": members,
                    "ref": 38,
                }
            )
            error = alice.recv_frame()
            self.assertEqual(error["type"], "ERROR", members)
            self.assertEqual(error["code"], "INVALID_INPUT", members)
            self.assertEqual(error["msg"], "请至少选择一名用户。", members)
        alice.expect_no_frame({"MSG"})

    def test_private_chat_rejects_add_members(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        quiet(alice, bob)
        ack = open_private(alice, "乙")
        private_id = ack["group_id"]
        carol = self.make_client()
        register_and_login(carol, "丙")
        quiet(alice, bob, carol)

        error = add_members(alice, private_id, ["丙"], ref=39)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "PRIVATE_GROUP")
        self.assertEqual(error["msg"], "私聊固定为两名成员，不能拉人。")
        # 丙没有被拉进来
        carol.expect_no_frame({"MSG", "GROUPS"})

    def test_add_members_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame(
            {"type": "ADD_MEMBERS", "group_id": 1, "members": ["乙"], "ref": 1}
        )
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")


def leave_notice(client: FrameClient) -> dict:
    """收下一条退群的系统提示。"""
    return client.recv_until(
        lambda frame: frame["type"] == "MSG" and frame.get("kind") == "notice"
    )


class LeaveGroupTests(ServerFixture):
    def test_leave_group_posts_notice_to_remaining_members(self) -> None:
        alice, bob, carol, group_id = make_group(self)

        ack = leave_group(carol, group_id, ref=40)
        self.assertEqual(ack["type"], "ACK")
        self.assertEqual(ack["group_id"], group_id)

        # 退群的系统提示发给留下的人；退群的人收不到这条 MSG
        for client, name in ((alice, "甲"), (bob, "乙")):
            notice = leave_notice(client)
            self.assertEqual(notice["group_id"], group_id, name)
            self.assertEqual(notice["text"], "丙 退出了群聊", name)
        chats = next_chats(carol)
        self.assertEqual(chats, [])

        # 留下的人的聊天列表刷新：成员里少了丙
        refreshed = next_chats(alice)
        self.assertEqual(len(refreshed), 1)
        self.assertEqual(refreshed[0]["members"], ["乙"])
        self.assertEqual(refreshed[0]["last_preview"], "丙 退出了群聊")

    def test_leaver_stops_receiving_group_messages(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        leave_group(carol, group_id, ref=41)
        leave_notice(alice)
        leave_notice(bob)
        next_chats(carol)
        next_chats(alice)
        quiet(alice, bob, carol)

        alice.send_frame(
            {"type": "SEND", "group_id": group_id, "text": "丙听不到", "ref": 42}
        )
        alice.recv_frame()
        self.assertEqual(
            alice.recv_until(lambda f: f["type"] == "MSG")["text"], "丙听不到"
        )
        self.assertEqual(
            bob.recv_until(lambda f: f["type"] == "MSG")["text"], "丙听不到"
        )
        carol.expect_no_frame({"MSG", "GROUPS"})


class LeaveGroupErrorTests(ServerFixture):
    def test_non_member_cannot_leave(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(alice, stranger)

        error = leave_group(stranger, group_id, ref=43)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_MEMBER")
        self.assertEqual(error["msg"], "你不是这个群聊的成员。")
        alice.expect_no_frame({"MSG"})

    def test_leave_unknown_group_is_rejected(self) -> None:
        client = self.make_client()
        register_and_login(client, "丁")
        quiet(client)

        error = leave_group(client, 9999, ref=44)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "GROUP_NOT_FOUND")

    def test_private_chat_rejects_leave(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        quiet(alice, bob)
        ack = open_private(alice, "乙")
        private_id = ack["group_id"]

        error = leave_group(alice, private_id, ref=45)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "PRIVATE_GROUP")
        self.assertEqual(error["msg"], "私聊固定为两名成员，不能退群。")
        # 拒绝后成员关系不变：乙还是能在这个私聊里发消息
        bob.send_frame(
            {"type": "SEND", "group_id": private_id, "text": "还在", "ref": 46}
        )
        result = bob.recv_frame()
        self.assertEqual(result["type"], "ACK")
        self.assertEqual(alice.recv_until(lambda f: f["type"] == "MSG")["text"], "还在")

    def test_leave_group_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame({"type": "LEAVE_GROUP", "group_id": 1, "ref": 1})
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")

    def test_last_member_leaving_removes_group_from_every_list(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        # 依次退群：丙、乙、甲，最后一个人退群后谁都不在群里了
        for client in (carol, bob, alice):
            ack = leave_group(client, group_id, ref=47)
            self.assertEqual(ack["type"], "ACK")
            quiet(alice, bob, carol)

        # 三个人的聊天列表里都不再有这个群
        for name in ("甲", "乙", "丙"):
            again = self.make_client()
            login_ack = login(again, name)
            self.assertEqual(login_ack["chats"], [], name)
            # 成员身份没了：拉记录被拒
            again.send_frame({"type": "GET_HISTORY", "group_id": group_id, "ref": 48})
            reply = again.recv_frame()
            self.assertEqual(reply["type"], "ERROR", name)
            self.assertEqual(reply["code"], "NOT_MEMBER", name)


def fetch_history(client: FrameClient, group_id: int, ref: int = 50) -> list[dict]:
    """拉最近一页聊天记录，返回消息列表。"""
    client.send_frame({"type": "GET_HISTORY", "group_id": group_id, "ref": ref})
    ack = client.recv_until(
        lambda frame: frame["type"] in ("ACK", "ERROR") and frame.get("ref") == ref
    )
    assert ack["type"] == "ACK", f"拉记录应成功，实际收到 {ack}"
    return ack["messages"]


class VisibilityTests(ServerFixture):
    def test_new_member_only_sees_messages_after_joining(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        # 入群之前的话
        alice.send_frame(
            {"type": "SEND", "group_id": group_id, "text": "入群前的话", "ref": 51}
        )
        alice.recv_frame()
        alice.recv_until(lambda f: f["type"] == "MSG")
        bob.recv_until(lambda f: f["type"] == "MSG")
        quiet(alice, bob)

        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(alice, bob, dave)
        add_members(alice, group_id, ["丁"], ref=52)
        invite_notice(alice)
        invite_notice(bob)
        invite_notice(dave)
        quiet(alice, bob, dave)

        # 丁只能看到入群之后的系统提示；甲还能看到全部
        self.assertEqual(
            [m["text"] for m in fetch_history(dave, group_id)],
            ["甲 邀请 丁 加入了群聊"],
        )
        self.assertEqual(
            [m["text"] for m in fetch_history(alice, group_id, ref=53)],
            ["甲 创建了群聊「测试群」", "入群前的话", "甲 邀请 丁 加入了群聊"],
        )

        # 入群之后的话照常可见
        alice.send_frame(
            {"type": "SEND", "group_id": group_id, "text": "入群后的话", "ref": 54}
        )
        alice.recv_frame()
        self.assertEqual(
            dave.recv_until(lambda f: f["type"] == "MSG" and f.get("kind") == "text")[
                "text"
            ],
            "入群后的话",
        )
        # 聊天列表的预览随这次 GROUPS 更新，也是丁能看到的最新一条
        chats = next_chats(dave)
        self.assertEqual(chats[0]["last_preview"], "甲: 入群后的话")
        quiet(alice, bob, dave)
        self.assertEqual(
            [m["text"] for m in fetch_history(dave, group_id, ref=55)],
            ["甲 邀请 丁 加入了群聊", "入群后的话"],
        )

    def test_rejoined_member_sees_only_messages_after_rejoining(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        bob = _bob
        leave_group(bob, group_id, ref=56)
        leave_notice(alice)
        next_chats(bob)
        quiet(alice, bob)
        # 乙退群后群里又聊了两句
        alice.send_frame(
            {"type": "SEND", "group_id": group_id, "text": "错过的话", "ref": 57}
        )
        alice.recv_frame()
        alice.recv_until(lambda f: f["type"] == "MSG")
        quiet(alice)

        add_members(alice, group_id, ["乙"], ref=58)
        invite_notice(alice)
        invite_notice(bob)
        # 乙的聊天列表预览是重进后能看到的最新一条：这次拉人的系统提示
        chats = next_chats(bob)
        self.assertEqual(chats[0]["members"], ["甲", "丙"])
        self.assertEqual(chats[0]["last_preview"], "甲 邀请 乙 加入了群聊")
        quiet(alice, bob)

        # 重新进群的乙只看到重进之后的提示；退出前的话和退群提示都看不到
        self.assertEqual(
            [m["text"] for m in fetch_history(bob, group_id)],
            ["甲 邀请 乙 加入了群聊"],
        )


class ShrunkenGroupTests(ServerFixture):
    def test_group_shrunk_to_two_still_accepts_new_members(self) -> None:
        alice, _bob, carol, group_id = make_group(self)
        # 丙退群后这个群只剩两个人，仍然是普通群
        leave_group(carol, group_id, ref=60)
        quiet(alice, _bob, carol)

        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(alice, dave)
        ack = add_members(alice, group_id, ["丁"], ref=61)
        self.assertEqual(ack["type"], "ACK")
        notice = invite_notice(dave)
        self.assertEqual(notice["text"], "甲 邀请 丁 加入了群聊")
        chats = next_chats(dave)
        self.assertEqual(chats[0]["group_id"], group_id)
        self.assertFalse(chats[0]["is_private"])

    def test_shrunken_group_is_not_mistaken_for_a_private_chat(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        leave_group(carol, group_id, ref=62)
        leave_notice(alice)
        leave_notice(bob)
        quiet(alice, bob, carol)

        # 两个人之间打开的私聊是另一个聊天，不是缩到两人的原群
        ack = open_private(alice, "乙", ref=63)
        self.assertNotEqual(ack["group_id"], group_id)

        # 重新登录看聊天列表：原群还在，仍然是普通群
        for name, others in (("甲", ["乙"]), ("乙", ["甲"])):
            again = self.make_client()
            login_ack = login(again, name)
            entries = {chat["group_id"]: chat for chat in login_ack["chats"]}
            self.assertIn(group_id, entries, name)
            self.assertFalse(entries[group_id]["is_private"], name)
            self.assertEqual(entries[group_id]["members"], others, name)
