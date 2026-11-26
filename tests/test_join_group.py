"""进群：JOIN_GROUP、系统提示、可见记录、错误路径。

验收项（09 号工单）只测服务器的 TCP 协议层：测试就是真实的客户端，
连上服务器按帧收发，断言收到的帧。登录成功后服务器会紧跟 USERS 和
GROUPS 推送，断言前先消费掉。
"""

from tests.harness import FrameClient, ServerFixture
from tests.test_auth import register_and_login
from tests.test_group_chat import make_group, next_chats, quiet
from tests.test_member_mgmt import fetch_history
from tests.test_private_chat import open_private
from tests.test_recall import send_message


def join_group(client: FrameClient, group_id: object, ref: int = 30) -> dict:
    """发一条 JOIN_GROUP 请求，返回它对应的 ACK 或 ERROR 帧。"""
    client.send_frame({"type": "JOIN_GROUP", "group_id": group_id, "ref": ref})
    return client.recv_until(
        lambda frame: frame["type"] in ("ACK", "ERROR") and frame.get("ref") == ref
    )


def join_notice(client: FrameClient) -> dict:
    """收下一条进群的系统提示。"""
    return client.recv_until(
        lambda frame: frame["type"] == "MSG" and frame.get("kind") == "notice"
    )


class JoinGroupTests(ServerFixture):
    def test_join_posts_notice_and_group_becomes_visible(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(alice, bob, carol, dave)
        # 丁进群前群里的话
        send_message(alice, group_id, "进群前的话", 20)
        quiet(alice, bob, carol)

        ack = join_group(dave, group_id)
        self.assertEqual(ack["type"], "ACK")
        self.assertEqual(ack["group_id"], group_id)
        self.assertEqual(ack["name"], "测试群")

        # 进群的系统提示发给包括丁在内的全部在线成员
        expected = "丁 加入了群聊"
        for client, name in ((alice, "甲"), (bob, "乙"), (carol, "丙"), (dave, "丁")):
            notice = join_notice(client)
            self.assertEqual(notice["group_id"], group_id, name)
            self.assertEqual(notice["text"], expected, name)

        # 丁的聊天列表立刻有这个群；成员不含自己，预览是进群提示
        chats = next_chats(dave)
        self.assertEqual(len(chats), 1)
        chat = chats[0]
        self.assertEqual(chat["group_id"], group_id)
        self.assertEqual(chat["name"], "测试群")
        self.assertFalse(chat["is_private"])
        self.assertEqual(chat["members"], ["甲", "乙", "丙"])
        self.assertEqual(chat["last_preview"], "丁 加入了群聊")

        # 只看到进群之后的记录：进群前的消息不在里面
        self.assertEqual(
            [m["text"] for m in fetch_history(dave, group_id)],
            ["丁 加入了群聊"],
        )

        # 进群之后的消息照常收到
        send_message(alice, group_id, "进群后的话", 21)
        self.assertEqual(
            dave.recv_until(lambda f: f["type"] == "MSG" and f.get("kind") == "text")[
                "text"
            ],
            "进群后的话",
        )


class JoinGroupErrorTests(ServerFixture):
    def test_member_cannot_join_again(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        quiet(alice, bob)
        error = join_group(alice, group_id)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "ALREADY_MEMBER")
        self.assertEqual(error["msg"], "你已经是这个群聊的成员。")
        # 被拒的请求什么都没发生：乙收不到系统提示
        bob.expect_no_frame({"MSG"})

    def test_private_chat_rejects_join(self) -> None:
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

        # 私聊不能被第三个人加进来，自己的成员也不能借进群再进一次
        for client, name in ((carol, "丙"), (alice, "甲")):
            error = join_group(client, private_id, ref=31)
            self.assertEqual(error["type"], "ERROR", name)
            self.assertEqual(error["code"], "PRIVATE_GROUP", name)
            self.assertEqual(error["msg"], "私聊固定为两名成员，不能进群。", name)
        carol.expect_no_frame({"MSG", "GROUPS"})

    def test_join_unknown_group_is_rejected(self) -> None:
        client = self.make_client()
        register_and_login(client, "丁")
        quiet(client)
        error = join_group(client, 9999)
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "GROUP_NOT_FOUND")
        self.assertEqual(error["msg"], "群聊不存在。")

    def test_join_group_with_bad_group_id_is_rejected(self) -> None:
        client = self.make_client()
        register_and_login(client, "丁")
        quiet(client)
        for bad in ("abc", None, 1.5):
            error = join_group(client, bad)
            self.assertEqual(error["type"], "ERROR", bad)
            self.assertEqual(error["code"], "INVALID_INPUT", bad)
            self.assertEqual(error["msg"], "群聊编号不正确。", bad)

    def test_join_group_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame({"type": "JOIN_GROUP", "group_id": 1, "ref": 1})
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")
