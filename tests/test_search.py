"""聊天内搜索：SEARCH 请求、SEARCH_RESULT 应答、权限与结果过滤。

验收项（08 号工单）只测服务器的 TCP 协议层：测试就是真实的客户端，
连上服务器按帧收发，断言收到的帧。登录成功后服务器会紧跟 USERS 和
GROUPS 推送，断言前先消费掉（make_group 里已经收干净）。
"""

from tests.harness import FrameClient, ServerFixture
from tests.test_auth import register_and_login
from tests.test_group_chat import create_group, make_group, quiet
from tests.test_member_mgmt import add_members, invite_notice
from tests.test_recall import send_message


def search(
    client: FrameClient, group_id: int, keyword: str, ref: int = 50, **extra: int
) -> dict:
    """发一个 scope=chat 的 SEARCH 请求，返回它对应的应答帧。

    额外的关键字参数（比如 limit）原样放进请求帧。
    """
    fields: dict = {
        "type": "SEARCH",
        "scope": "chat",
        "group_id": group_id,
        "keyword": keyword,
        "ref": ref,
    }
    fields.update(extra)
    client.send_frame(fields)
    return client.recv_until(
        lambda frame: (
            frame.get("ref") == ref and frame["type"] in ("SEARCH_RESULT", "ERROR")
        )
    )


class SearchScopeTests(ServerFixture):
    def test_search_only_looks_at_the_requested_chat(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        quiet(alice, bob, carol)
        # 另建一个群，关键词只出现在那里
        other = create_group(alice, "另一个群", ["乙", "丙"])
        for client in (alice, bob, carol):
            client.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob, carol)
        send_message(alice, other["group_id"], "这里才有独一份的暗号xyz", 20)
        quiet(alice, bob, carol)

        # 在第一个群里搜：结果里没有别的聊天的消息
        result = search(alice, group_id, "暗号xyz", 50)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        self.assertEqual(result["messages"], [])
        # 在那个群里搜同样的词就能找到
        result = search(alice, other["group_id"], "暗号xyz", 51)
        self.assertEqual(len(result["messages"]), 1)
        self.assertEqual(result["messages"][0]["text"], "这里才有独一份的暗号xyz")

    def test_non_member_search_is_rejected(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        send_message(alice, group_id, "只有成员能搜到", 20)
        quiet(alice)
        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(stranger, alice)

        result = search(stranger, group_id, "只有成员能搜到", 50)
        self.assertEqual(result["type"], "ERROR")
        self.assertEqual(result["code"], "NOT_MEMBER")
        self.assertEqual(result["msg"], "你不是这个群聊的成员。")

    def test_new_member_cannot_search_messages_before_joining(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        # 丁被拉进来之前群里的话
        send_message(alice, group_id, "加入前只有老成员记得的咒语芝麻开门", 20)
        quiet(alice, bob)

        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(alice, bob, dave)
        add_members(alice, group_id, ["丁"], ref=31)
        invite_notice(alice)
        invite_notice(bob)
        invite_notice(dave)
        quiet(alice, bob, dave)

        # 入群之后的话丁能搜到，入群之前的搜不到
        send_message(alice, group_id, "入群后的咒语阿里巴巴", 32)
        quiet(alice, bob, dave)
        result = search(dave, group_id, "咒语", 50)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        self.assertEqual(len(result["messages"]), 1)
        self.assertEqual(result["messages"][0]["text"], "入群后的咒语阿里巴巴")
        result = search(dave, group_id, "芝麻开门", 51)
        self.assertEqual(result["messages"], [])

        # 同样的词老成员甲搜得到：过滤按成员自己的加入时间算
        result = search(alice, group_id, "芝麻开门", 52)
        self.assertEqual(len(result["messages"]), 1)
        self.assertEqual(
            result["messages"][0]["text"], "加入前只有老成员记得的咒语芝麻开门"
        )

    def test_search_unknown_group_is_rejected(self) -> None:
        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(stranger)
        result = search(stranger, 9999, "随便", 50)
        self.assertEqual(result["type"], "ERROR")
        self.assertEqual(result["code"], "GROUP_NOT_FOUND")

    def test_search_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame(
            {
                "type": "SEARCH",
                "scope": "chat",
                "group_id": 1,
                "keyword": "随便",
                "ref": 1,
            }
        )
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")


class SearchFilterTests(ServerFixture):
    def test_recalled_message_and_system_notice_are_excluded(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        doomed = send_message(alice, group_id, "会撤回的暗号abc", 20)
        bob.recv_until(lambda frame: frame["type"] == "MSG")
        kept = send_message(bob, group_id, "留下来的 abc", 30)
        alice.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob)

        alice.send_frame(
            {
                "type": "RECALL",
                "group_id": group_id,
                "msg_id": doomed["msg_id"],
                "ref": 40,
            }
        )
        alice.recv_until(lambda frame: frame["type"] == "RECALLED")
        bob.recv_until(lambda frame: frame["type"] == "RECALLED")
        quiet(alice, bob)

        # 只剩没撤回的那条；建群的系统提示（含“创建了群聊「测试群」”）
        # 和撤回说明都不出现在结果里
        result = search(alice, group_id, "abc", 50)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        self.assertEqual([m["msg_id"] for m in result["messages"]], [kept["msg_id"]])
        result = search(alice, group_id, "创建了群聊", 51)
        self.assertEqual(result["messages"], [])
        result = search(bob, group_id, "撤回了一条消息", 52)
        self.assertEqual(result["messages"], [])


class SearchLimitTests(ServerFixture):
    def test_keyword_longer_than_50_chars_is_rejected(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        quiet(alice)
        result = search(alice, group_id, "好" * 51, 50)
        self.assertEqual(result["type"], "ERROR")
        self.assertEqual(result["code"], "INVALID_INPUT")
        self.assertEqual(result["msg"], "搜索关键词最长 50 个字符。")
        # 50 个字符刚好在上限内，可以搜
        result = search(alice, group_id, "好" * 50, 51)
        self.assertEqual(result["type"], "SEARCH_RESULT")

    def test_empty_keyword_is_rejected(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        quiet(alice)
        result = search(alice, group_id, "", 50)
        self.assertEqual(result["type"], "ERROR")
        self.assertEqual(result["code"], "INVALID_INPUT")

    def test_limit_caps_result_count(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        for index in range(3):
            send_message(alice, group_id, f"重复词{index} 甲甲", 20 + index)
            quiet(alice)
        result = search(alice, group_id, "甲甲", 50, limit=1)
        self.assertEqual(len(result["messages"]), 1)
        # 有条数上限时优先返回最新的
        self.assertIn("2", result["messages"][0]["text"])
        result = search(alice, group_id, "甲甲", 51)
        self.assertEqual(len(result["messages"]), 3)


class InChatSearchTests(ServerFixture):
    def test_search_current_chat_returns_hits_newest_first(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        first = send_message(alice, group_id, "Hello 世界", 20)
        bob.recv_until(lambda frame: frame["type"] == "MSG")
        second = send_message(bob, group_id, "说 hello 的人真多", 30)
        alice.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob)

        # 英文字母不区分大小写，两条都能搜到，按时间倒序
        result = search(alice, group_id, "HELLO", 50)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        self.assertEqual(result["ref"], 50)
        messages = result["messages"]
        self.assertEqual(
            [m["msg_id"] for m in messages],
            [second["msg_id"], first["msg_id"]],
        )
        hit = messages[0]
        self.assertEqual(hit["sender"], "乙")
        self.assertEqual(hit["kind"], "text")
        self.assertEqual(hit["text"], "说 hello 的人真多")
        self.assertFalse(hit["recalled"])
        self.assertTrue(hit["ts"])

        # 子串匹配：只命中含“世界”的那条
        result = search(alice, group_id, "世界", 51)
        self.assertEqual([m["msg_id"] for m in result["messages"]], [first["msg_id"]])

    def test_search_without_hits_returns_empty_list(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        send_message(alice, group_id, "今天天气不错", 20)
        quiet(alice)

        result = search(alice, group_id, "不存在的词", 50)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        self.assertEqual(result["messages"], [])
