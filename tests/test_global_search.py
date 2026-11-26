"""全局搜索：SEARCH scope=global，消息、群聊、用户三段结果与可见性。

验收项（09 号工单）只测服务器的 TCP 协议层：测试就是真实的客户端，
连上服务器按帧收发，断言收到的帧。登录成功后服务器会紧跟 USERS 和
GROUPS 推送，断言前先消费掉。
"""

from tests.harness import FrameClient, ServerFixture
from tests.test_auth import register, register_and_login
from tests.test_group_chat import create_group, make_group, quiet
from tests.test_member_mgmt import add_members, invite_notice, leave_group
from tests.test_private_chat import open_private
from tests.test_recall import send_message


def search_global(
    client: FrameClient, keyword: str, ref: int = 50, **extra: object
) -> dict:
    """发一个 scope=global 的 SEARCH 请求，返回它对应的应答帧。

    额外的关键字参数（比如 limit）原样放进请求帧。
    """
    fields: dict = {
        "type": "SEARCH",
        "scope": "global",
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


class GlobalGroupUserSearchTests(ServerFixture):
    def test_group_hits_carry_member_count_and_membership(self) -> None:
        alice, bob, _carol, group_id = make_group(self, "周末联调群")
        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(alice, bob, dave)

        # 已在群里的甲：结果带人数和 is_member
        result = search_global(alice, "联调", 50)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        self.assertEqual(result["messages"], [])
        self.assertEqual(result["users"], [])
        self.assertEqual(
            result["groups"],
            [
                {
                    "group_id": group_id,
                    "name": "周末联调群",
                    "member_count": 3,
                    "is_member": True,
                }
            ],
        )
        # 不在群里的丁：同一个群，is_member 是 False
        result = search_global(dave, "联调", 51)
        self.assertEqual(result["groups"][0]["is_member"], False)
        # 子串匹配：名字中间的片段也算
        result = search_global(dave, "周末", 52)
        self.assertEqual(len(result["groups"]), 1)

    def test_user_hits_exclude_self_and_agent_and_show_online(self) -> None:
        alice, _bob, _carol, _group_id = make_group(self)
        dave = self.make_client()
        register_and_login(dave, "丁")
        # 戊只注册不登录：搜索要能找到离线的用户
        register(self.make_client(), "戊")
        quiet(alice, dave)

        # 在线的乙
        result = search_global(alice, "乙", 50)
        self.assertEqual(result["messages"], [])
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["users"], [{"username": "乙", "online": True}])
        # 离线的戊
        result = search_global(alice, "戊", 51)
        self.assertEqual(result["users"], [{"username": "戊", "online": False}])
        # 自己不出现
        result = search_global(alice, "甲", 52)
        self.assertEqual(result["users"], [])
        # Agent 不出现（英文字母不区分大小写）
        result = search_global(alice, "AGEN", 53)
        self.assertEqual(result["users"], [])

    def test_private_chat_never_appears_in_group_results(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        quiet(alice, bob)
        open_private(alice, "乙")
        quiet(alice, bob)
        # 私聊的群名就是对方的名字，但群聊段只返回非私聊群
        result = search_global(alice, "乙", 50)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["users"], [{"username": "乙", "online": True}])
        # 自己的群聊按名字搜得到，作为对照
        result = search_global(alice, "测试群", 51)
        self.assertEqual(len(result["groups"]), 1)
        self.assertEqual(result["groups"][0]["group_id"], group_id)

    def test_limit_caps_each_section(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        for index in range(3):
            send_message(alice, group_id, f"重复暗号{index}", 20 + index)
            quiet(alice)
        result = search_global(alice, "暗号", 50, limit=2)
        self.assertEqual(len(result["messages"]), 2)
        # 优先返回最新的
        self.assertIn("2", result["messages"][0]["text"])


class GlobalSearchVisibilityTests(ServerFixture):
    def test_non_member_finds_nothing_from_other_peers_chats(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        send_message(alice, group_id, "群里的暗号甲乙丙", 20)
        quiet(alice, bob)
        ack = open_private(alice, "乙", ref=21)
        send_message(alice, ack["group_id"], "私聊里的暗号二", 22)
        quiet(alice, bob)
        stranger = self.make_client()
        register_and_login(stranger, "丁")
        quiet(alice, bob, stranger)

        # 丁不在群里、也不在甲乙的私聊里：什么都搜不到
        result = search_global(stranger, "暗号", 50)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        self.assertEqual(result["messages"], [])
        # 群名和人名还是搜得到的：可见性只限制消息段
        result = search_global(stranger, "测试群", 51)
        self.assertEqual(len(result["groups"]), 1)
        self.assertEqual(result["groups"][0]["is_member"], False)
        result = search_global(stranger, "乙", 52)
        self.assertEqual(len(result["users"]), 1)

    def test_new_member_cannot_search_messages_before_joining(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        send_message(alice, group_id, "加入前只有老成员记得的咒语芝麻开门", 20)
        quiet(alice)
        dave = self.make_client()
        register_and_login(dave, "丁")
        quiet(alice, dave)
        add_members(alice, group_id, ["丁"], ref=30)
        invite_notice(alice)
        invite_notice(dave)
        quiet(alice, dave)
        send_message(alice, group_id, "入群后的咒语阿里巴巴", 31)
        quiet(alice, dave)

        result = search_global(dave, "咒语", 50)
        self.assertEqual(
            [m["text"] for m in result["messages"]], ["入群后的咒语阿里巴巴"]
        )
        # 同样的词老成员搜得到两条：过滤按各自加入时间算
        result = search_global(alice, "咒语", 51)
        self.assertEqual(len(result["messages"]), 2)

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

        result = search_global(alice, "abc", 50)
        self.assertEqual([m["msg_id"] for m in result["messages"]], [kept["msg_id"]])
        # 建群的系统提示和撤回说明都不出现在结果里
        result = search_global(alice, "创建了群聊", 51)
        self.assertEqual(result["messages"], [])
        result = search_global(alice, "撤回了一条消息", 52)
        self.assertEqual(result["messages"], [])


class EmptyGroupSearchTests(ServerFixture):
    def test_group_without_members_is_not_searchable(self) -> None:
        alice, bob, carol, group_id = make_group(self, "散伙群")
        send_message(alice, group_id, "散伙前的话", 20)
        quiet(alice, bob, carol)
        # 依次退群，最后一个人退群后谁都不在群里了
        for client, ref in ((carol, 30), (bob, 31), (alice, 32)):
            ack = leave_group(client, group_id, ref=ref)
            self.assertEqual(ack["type"], "ACK")
            quiet(alice, bob, carol)

        # 群名搜不到了，消息也搜不到（退群的人本来就不是成员了）
        result = search_global(alice, "散伙", 50)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["messages"], [])

    def test_shrunken_group_is_still_searchable(self) -> None:
        alice, bob, carol, group_id = make_group(self, "缩水群")
        # 丙退群后群还剩两个人：照样能按名字搜到
        ack = leave_group(carol, group_id, ref=30)
        self.assertEqual(ack["type"], "ACK")
        quiet(alice, bob, carol)
        result = search_global(alice, "缩水", 50)
        self.assertEqual(len(result["groups"]), 1)
        self.assertEqual(result["groups"][0]["member_count"], 2)
        self.assertEqual(result["groups"][0]["is_member"], True)


class GlobalSearchInputTests(ServerFixture):
    def test_keyword_length_limits(self) -> None:
        alice, _bob, _carol, _group_id = make_group(self)
        quiet(alice)
        result = search_global(alice, "好" * 51, 50)
        self.assertEqual(result["type"], "ERROR")
        self.assertEqual(result["code"], "INVALID_INPUT")
        self.assertEqual(result["msg"], "搜索关键词最长 50 个字符。")
        result = search_global(alice, "好" * 50, 51)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        result = search_global(alice, "", 52)
        self.assertEqual(result["type"], "ERROR")
        self.assertEqual(result["code"], "INVALID_INPUT")

    def test_unknown_scope_is_rejected(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        quiet(alice)
        alice.send_frame(
            {"type": "SEARCH", "scope": "everywhere", "keyword": "随便", "ref": 50}
        )
        error = alice.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "INVALID_INPUT")
        self.assertEqual(error["msg"], "搜索范围不正确。")

    def test_global_search_requires_login(self) -> None:
        client = self.make_client()
        client.send_frame(
            {"type": "SEARCH", "scope": "global", "keyword": "随便", "ref": 1}
        )
        error = client.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "NOT_LOGGED_IN")


class GlobalMessageSearchTests(ServerFixture):
    def test_messages_from_all_my_chats_newest_first(self) -> None:
        alice, bob, carol, first_id = make_group(self)
        second = create_group(alice, "项目群", ["乙", "丙"])
        for client in (alice, bob, carol):
            client.recv_until(lambda frame: frame["type"] == "MSG")
        quiet(alice, bob, carol)

        first = send_message(alice, first_id, "测试群里的暗号hello", 20)
        second_hit = send_message(bob, second["group_id"], "项目群里的暗号world", 21)
        quiet(alice, bob, carol)

        result = search_global(alice, "暗号")
        self.assertEqual(result["type"], "SEARCH_RESULT")
        self.assertEqual(result["ref"], 50)
        # 三个应答段都在：groups/users 这里恰好为空
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["users"], [])
        # 两个聊天里的消息都搜到，按时间倒序，带所在聊天编号
        messages = result["messages"]
        self.assertEqual(
            [m["msg_id"] for m in messages],
            [second_hit["msg_id"], first["msg_id"]],
        )
        self.assertEqual(messages[0]["group_id"], second["group_id"])
        self.assertEqual(messages[1]["group_id"], first_id)
        self.assertEqual(messages[1]["sender"], "甲")
        self.assertEqual(messages[1]["kind"], "text")
        self.assertEqual(messages[1]["text"], "测试群里的暗号hello")
        self.assertFalse(messages[1]["recalled"])
        self.assertTrue(messages[1]["ts"])
        # 每条结果还带所在聊天的显示名称（私聊显示对方的名字）
        self.assertEqual(messages[1]["chat_name"], "测试群")
        self.assertEqual(messages[0]["chat_name"], "项目群")

    def test_only_the_searching_user_sees_own_private_messages(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        send_message(alice, group_id, "群里的暗号一", 20)
        quiet(alice, bob)
        ack = open_private(alice, "乙", ref=21)
        send_message(alice, ack["group_id"], "私聊里的暗号二", 22)
        quiet(alice, bob)

        result = search_global(alice, "暗号")
        self.assertEqual(len(result["messages"]), 2)
        names = {m["chat_name"] for m in result["messages"]}
        # 私聊的聊天名称显示对方的名字
        self.assertEqual(names, {"测试群", "乙"})
        # 甲发的私聊消息乙也搜得到；外人搜不到（单独一个用例覆盖）
        result = search_global(bob, "暗号")
        self.assertEqual(len(result["messages"]), 2)
