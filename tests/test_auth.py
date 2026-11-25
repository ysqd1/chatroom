"""账号：注册、重名、Agent 用户名、登录成功与失败、退出、心跳、在线列表。"""

import time

from tests.harness import FrameClient, ServerFixture


def register(client: FrameClient, username: str, password: str = "pw-123456") -> None:
    client.send_frame(
        {"type": "REGISTER", "username": username, "password": password, "ref": 1}
    )
    ack = client.recv_frame()
    assert ack == {"type": "ACK", "ref": 1}, f"注册应成功，实际收到 {ack}"


def login(client: FrameClient, username: str, password: str = "pw-123456") -> dict:
    """登录并消费登录成功后紧跟的 USERS 和 GROUPS 推送，返回登录 ACK。"""
    client.send_frame(
        {"type": "LOGIN", "username": username, "password": password, "ref": 2}
    )
    result = client.recv_frame()
    assert result["type"] == "ACK", f"登录应成功，实际收到 {result}"
    pushed = client.recv_until(lambda frame: frame["type"] == "USERS")
    assert username in pushed["online"], f"在线列表里应有自己，实际 {pushed}"
    client.recv_until(lambda frame: frame["type"] == "GROUPS")
    return result


def register_and_login(
    client: FrameClient, username: str, password: str = "pw-123456"
) -> dict:
    register(client, username, password)
    return login(client, username, password)


class RegisterTests(ServerFixture):
    def test_register_then_login_with_same_account(self) -> None:
        client = self.make_client()
        client.send_frame(
            {"type": "REGISTER", "username": "林晓", "password": "secret-1", "ref": 1}
        )
        ack = client.recv_frame()
        self.assertEqual(ack, {"type": "ACK", "ref": 1})

        client.send_frame(
            {"type": "LOGIN", "username": "林晓", "password": "secret-1", "ref": 2}
        )
        login = client.recv_frame()
        self.assertEqual(login["type"], "ACK")
        self.assertEqual(login["ref"], 2)
        self.assertEqual(login["user"], {"username": "林晓"})
        self.assertEqual(login["chats"], [])
        self.assertIn("林晓", login["online"])

    def test_duplicate_username_is_rejected(self) -> None:
        client = self.make_client()
        client.send_frame(
            {"type": "REGISTER", "username": "周扬", "password": "secret-1", "ref": 1}
        )
        client.recv_frame()
        client.send_frame(
            {"type": "REGISTER", "username": "周扬", "password": "other-2", "ref": 2}
        )
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "USERNAME_TAKEN")
        self.assertEqual(error["msg"], "用户名已被占用，请换一个名字。")

    def test_agent_username_is_reserved_case_insensitively(self) -> None:
        for name in ("Agent", "agent", "AGENT"):
            client = self.make_client()
            client.send_frame(
                {"type": "REGISTER", "username": name, "password": "secret-1", "ref": 1}
            )
            error = client.recv_frame()
            self.assertEqual(error["type"], "ERROR", name)
            self.assertEqual(error["code"], "USERNAME_RESERVED", name)
            self.assertEqual(error["msg"], "用户名不能为 Agent，请更换用户名。", name)

    def test_agent_account_cannot_login(self) -> None:
        client = self.make_client()
        client.send_frame(
            {"type": "LOGIN", "username": "Agent", "password": "whatever", "ref": 1}
        )
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "LOGIN_FAILED")


class LoginTests(ServerFixture):
    def test_wrong_password_is_rejected(self) -> None:
        client = self.make_client()
        client.send_frame(
            {
                "type": "REGISTER",
                "username": "苏晴",
                "password": "right-password",
                "ref": 1,
            }
        )
        client.recv_frame()
        client.send_frame(
            {
                "type": "LOGIN",
                "username": "苏晴",
                "password": "wrong-password",
                "ref": 3,
            }
        )
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "LOGIN_FAILED")
        self.assertEqual(error["msg"], "用户名不存在或密码错误。")

    def test_unknown_username_is_rejected(self) -> None:
        client = self.make_client()
        client.send_frame(
            {
                "type": "LOGIN",
                "username": "不存在的人",
                "password": "whatever",
                "ref": 1,
            }
        )
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "LOGIN_FAILED")

    def test_too_long_username_is_rejected(self) -> None:
        client = self.make_client()
        client.send_frame(
            {"type": "REGISTER", "username": "x" * 21, "password": "secret-1", "ref": 1}
        )
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "INVALID_INPUT")


class LogoutTests(ServerFixture):
    def test_logout_replies_ack_closes_and_removes_user_from_online(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        # 乙上线也推给甲一份，先消费掉
        alice.recv_until(
            lambda frame: frame["type"] == "USERS" and "乙" in frame["online"]
        )

        alice.send_frame({"type": "LOGOUT", "ref": 3})
        ack = alice.recv_frame()
        self.assertEqual(ack, {"type": "ACK", "ref": 3})
        alice.expect_close()

        # 乙收到的在线列表里不再有甲
        users = bob.recv_until(
            lambda frame: frame["type"] == "USERS" and "甲" not in frame["online"]
        )
        self.assertEqual(users["online"], ["乙"])

        # 甲重新登录仍能成功
        alice2 = self.make_client()
        login_ack = login(alice2, "甲")
        self.assertEqual(login_ack["user"], {"username": "甲"})

    def test_users_pushed_to_others_on_login(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        users = alice.recv_until(
            lambda frame: frame["type"] == "USERS" and "乙" in frame["online"]
        )
        self.assertEqual(sorted(users["online"]), ["乙", "甲"])


class HeartbeatTests(ServerFixture):
    def test_ping_answered_with_pong_echoing_t(self) -> None:
        client = self.make_client()
        register_and_login(client, "甲")
        client.send_frame({"type": "PING", "t": 999})
        pong = client.recv_frame()
        self.assertEqual(pong["type"], "PONG")
        self.assertEqual(pong["t"], 999)

    def test_idle_connection_closed_after_heartbeat_timeout(self) -> None:
        idle_server = self.make_server(heartbeat_timeout=1)
        alice = FrameClient()
        alice.connect(idle_server.host, idle_server.port)
        self.clients.append(alice)
        bob = FrameClient()
        bob.connect(idle_server.host, idle_server.port)
        self.clients.append(bob)
        register_and_login(alice, "甲")
        register_and_login(bob, "乙")

        time.sleep(2.2)  # heartbeat_timeout=1，超过判定时间没有收到任何帧

        alice.expect_close(timeout=3)
        users = bob.recv_until(
            lambda frame: frame["type"] == "USERS" and "甲" not in frame["online"]
        )
        self.assertEqual(users["online"], ["乙"])


class DuplicateLoginTests(ServerFixture):
    def test_second_login_kicks_old_connection(self) -> None:
        first = self.make_client()
        register_and_login(first, "甲")
        second = self.make_client()
        login(second, "甲")  # 账号已存在，直接登录，模拟同一账号在别处登录

        kicked = first.recv_frame()
        self.assertEqual(kicked["type"], "KICKED")
        self.assertEqual(
            kicked["reason"], "账号在别处登录，当前连接已断开。请重新登录。"
        )
        first.expect_close()

        # 在线列表里只有一份这个用户
        other = self.make_client()
        login_ack = register_and_login(other, "乙")
        self.assertEqual(sorted(login_ack["online"]), ["乙", "甲"])
