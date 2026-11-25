"""在线用户列表：初始下发、上线和下线的推送、异常断线、LIST_USERS。

验收项（02 号工单）：
- 登录成功时服务器把在线用户列表下发给这个客户端，并推送给所有在线客户端；
  之后有人上线或下线都会再推送。
- 正常退出和异常断线后用户都从在线用户列表消失，且聊天里没有系统提示。
- LIST_USERS 能拉到当前在线用户列表。
"""

from tests.harness import ServerFixture
from tests.test_auth import login, register_and_login


def _consume_push(client, contains: str) -> dict:
    """收下一条包含指定用户的 USERS 推送。"""
    return client.recv_until(
        lambda frame: frame["type"] == "USERS" and contains in frame["online"]
    )


class InitialDeliveryTests(ServerFixture):
    def test_login_ack_carries_full_online_list_to_everyone(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")

        carol = self.make_client()
        carol.send_frame(
            {"type": "REGISTER", "username": "丙", "password": "pw-123456", "ref": 1}
        )
        self.assertEqual(carol.recv_frame(), {"type": "ACK", "ref": 1})
        carol.send_frame(
            {"type": "LOGIN", "username": "丙", "password": "pw-123456", "ref": 2}
        )
        ack = carol.recv_frame()
        self.assertEqual(ack["type"], "ACK")
        # 初始下发：ACK 里的在线列表包含全部在线用户
        self.assertCountEqual(ack["online"], ["甲", "乙", "丙"])

        # 随后推送给所有在线客户端（包括刚登录的自己）
        pushed = carol.recv_until(lambda frame: frame["type"] == "USERS")
        self.assertCountEqual(pushed["online"], ["甲", "乙", "丙"])
        for other in (alice, bob):
            users = _consume_push(other, "丙")
            self.assertCountEqual(users["online"], ["甲", "乙", "丙"])


class DisconnectTests(ServerFixture):
    def test_normal_logout_removes_user_without_system_notice(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        _consume_push(alice, "乙")

        alice.send_frame({"type": "LOGOUT", "ref": 3})
        self.assertEqual(alice.recv_frame()["ref"], 3)
        alice.expect_close()

        users = bob.recv_until(
            lambda frame: frame["type"] == "USERS" and "甲" not in frame["online"]
        )
        self.assertEqual(users["online"], ["乙"])
        # 除 USERS 推送外没有别的帧：聊天里不出现系统提示
        frames = bob.drain_frames()
        self.assertTrue(all(frame["type"] == "USERS" for frame in frames), frames)

    def test_abnormal_disconnect_removes_user_without_system_notice(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        _consume_push(alice, "乙")

        # 异常断线：不发送退出请求，直接关掉 socket
        alice.close()

        users = bob.recv_until(
            lambda frame: frame["type"] == "USERS" and "甲" not in frame["online"]
        )
        self.assertEqual(users["online"], ["乙"])
        # 同样没有系统提示
        frames = bob.drain_frames()
        self.assertTrue(all(frame["type"] == "USERS" for frame in frames), frames)

        # 异常断线的用户重新登录后回到在线列表
        again = self.make_client()
        ack = login(again, "甲")
        self.assertCountEqual(ack["online"], ["乙", "甲"])
        users = _consume_push(bob, "甲")
        self.assertCountEqual(users["online"], ["乙", "甲"])


class ListUsersTests(ServerFixture):
    def test_list_users_returns_current_online_list(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        register_and_login(self.make_client(), "乙")
        _consume_push(alice, "乙")

        alice.send_frame({"type": "LIST_USERS", "ref": 7})
        ack = alice.recv_frame()
        self.assertEqual(ack["type"], "ACK")
        self.assertEqual(ack["ref"], 7)
        self.assertCountEqual(ack["online"], ["甲", "乙"])

    def test_list_users_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame({"type": "LIST_USERS", "ref": 1})
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")
