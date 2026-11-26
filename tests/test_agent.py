"""Agent：@Agent 触发、AGENT_STATUS 阶段、工具调用、最终回复、可读范围。

验收项（10 号工单）只测服务器的 TCP 协议层：测试是真实的客户端，连上
服务器按帧收发；模型换成测试里的假模型服务（OpenAI 兼容接口，按脚本
应答），服务器的 base_url 指向它。工具是否真的执行，看假模型收到的
后续请求里有没有带聊天记录的 tool 结果。
"""

import json
from typing import Any

from tests.fake_model import FakeModel, text_response, tool_call_response
from tests.harness import FrameClient, ServerFixture
from tests.test_auth import login, register_and_login
from tests.test_global_search import search_global
from tests.test_group_chat import create_group, make_group, quiet, settle
from tests.test_member_mgmt import add_members, invite_notice
from tests.test_private_chat import open_private, send_private_message

DEFAULT_PASSWORD = "pw-123456"
TEST_MODEL = "fake-model"
TEST_KEY = "test-key"


def attach_model(fixture: ServerFixture, model: FakeModel, **overrides: Any) -> None:
    """把一台已启动的假模型接进服务器的配置。"""
    fixture.server.config.base_url = model.base_url
    fixture.server.config.api_key = TEST_KEY
    fixture.server.config.model = TEST_MODEL
    for key, value in overrides.items():
        setattr(fixture.server.config, key, value)


def attach_script_model(
    fixture: ServerFixture,
    *script_items: dict[str, Any],
    script: list[dict[str, Any]] | None = None,
    delay: float = 0.0,
    fail_status: int = 0,
    fail_times: int = 0,
) -> FakeModel:
    """起一台按脚本应答的假模型并接进服务器，返回它。

    脚本既可以逐个按位置参数给，也可以用 script= 整个给。
    """
    responses = list(script_items) if script_items else list(script or [])
    model = FakeModel(
        responses, delay=delay, fail_status=fail_status, fail_times=fail_times
    )
    model.start()
    fixture.addCleanup(model.stop)
    attach_model(fixture, model)
    return model


def send_text(client: FrameClient, group_id: int, text: str, ref: int = 90) -> None:
    """发一条消息并按 ref 等到应答；中途插进来的推送留在积压队列里。"""
    client.send_frame({"type": "SEND", "group_id": group_id, "text": text, "ref": ref})
    ack = client.recv_until(
        lambda frame: frame["type"] in ("ACK", "ERROR") and frame.get("ref") == ref
    )
    assert ack["type"] == "ACK", f"发消息应成功，实际收到 {ack}"


def collect_flow(client: FrameClient, group_id: int, timeout: float = 4.0):
    """收一个 Agent 任务的帧：AGENT_STATUS 序列 + 最终消息（kind=agent 或
    降级的 notice）。done 一到就返回。期间经过的其他帧留在积压队列里。"""
    statuses: list[dict[str, Any]] = []
    final: dict[str, Any] | None = None
    while True:
        frame = client.recv_frame(timeout)
        if frame.get("type") == "AGENT_STATUS" and frame.get("group_id") == group_id:
            statuses.append(frame)
            if frame.get("stage") == "done":
                return statuses, final
        elif (
            frame.get("type") == "MSG"
            and frame.get("group_id") == group_id
            and (frame.get("kind") == "agent" or frame.get("kind") == "notice")
        ):
            final = frame


def recall_message(
    client: FrameClient, group_id: int, msg_id: int, ref: int = 80
) -> None:
    """撤回一条自己的消息，收掉应答和 RECALLED 推送。"""
    client.send_frame(
        {"type": "RECALL", "group_id": group_id, "msg_id": msg_id, "ref": ref}
    )
    ack = client.recv_until(
        lambda frame: frame["type"] in ("ACK", "ERROR") and frame.get("ref") == ref
    )
    assert ack["type"] == "ACK", f"撤回应成功，实际收到 {ack}"
    client.recv_until(lambda frame: frame["type"] == "RECALLED")


def next_text_msg_id(client: FrameClient) -> int:
    """收下一条文本消息的推送，返回它的 msg_id。"""
    frame = client.recv_until(lambda f: f["type"] == "MSG" and f.get("kind") == "text")
    return int(frame["msg_id"])


def tool_result_of(model: FakeModel) -> dict[str, Any]:
    """假模型收到的第二次请求里，role=tool 那条的 JSON 内容。"""
    tool_messages = [
        m for m in model.requests[1]["messages"] if m.get("role") == "tool"
    ]
    assert len(tool_messages) == 1, f"应有一次工具结果，实际 {len(tool_messages)} 条"
    return json.loads(tool_messages[0]["content"])


class TriggerRuleTests(ServerFixture):
    """去掉开头空白后以 @Agent 开头、后面紧跟空白或到结尾才触发；
    英文字母不区分大小写；@AgentX 和中间提到都不触发。"""

    def setUp(self) -> None:
        super().setUp()
        attach_script_model(self, text_response("好的。"))
        self.alice, self.bob, _carol, self.group_id = make_group(self)

    def test_plain_at_agent_triggers_a_task(self) -> None:
        send_text(self.alice, self.group_id, "@Agent 总结一下最近的聊天")

        statuses, _final = collect_flow(self.alice, self.group_id)
        self.assertTrue(statuses, "触发后应收到 AGENT_STATUS")
        first = statuses[0]
        self.assertEqual(first["type"], "AGENT_STATUS")
        self.assertEqual(first["group_id"], self.group_id)
        self.assertEqual(first["initiator"], "甲")
        self.assertTrue(first.get("task_id"))
        self.assertEqual(first["stage"], "scope")

    def test_trigger_message_is_delivered_and_saved_as_normal_text(self) -> None:
        send_text(self.alice, self.group_id, "@Agent 总结一下")
        # 触发的那条消息照常作为普通消息投递给其他成员
        delivered = self.bob.recv_until(
            lambda frame: frame["type"] == "MSG" and frame.get("kind") == "text"
        )
        self.assertEqual(delivered["sender"], "甲")
        self.assertEqual(delivered["text"], "@Agent 总结一下")
        # 等这个任务自己结束，重新登录后才不会被仍在收尾的任务推送插队
        collect_flow(self.alice, self.group_id)
        quiet(self.alice, self.bob)
        # 也照常入库：重新登录后拉记录能看到它
        again = self.make_client()
        login(again, "甲")
        again.send_frame({"type": "GET_HISTORY", "group_id": self.group_id, "ref": 95})
        ack = again.recv_frame()
        texts = [m["text"] for m in ack["messages"]]
        self.assertIn("@Agent 总结一下", texts)

    def test_trigger_is_case_insensitive_and_allows_leading_space(self) -> None:
        for text in ("@Agent", "@agent 你好", "@AGENT 总结", "   @Agent\t帮我"):
            send_text(self.alice, self.group_id, text)
            status = self.alice.recv_until(
                lambda frame: frame["type"] == "AGENT_STATUS", timeout=3.0
            )
            self.assertEqual(status["stage"], "scope", text)
            self.assertEqual(status["initiator"], "甲", text)
            quiet(self.alice, self.bob)

    def test_lookalike_and_mid_sentence_mentions_do_not_trigger(self) -> None:
        for text in (
            "@AgentX 你好",
            "@agentist 帮忙",
            "大家看看 @Agent 怎么说",
            "Agent 你好",
            "@@Agent 你好",
            "你好@Agent",
        ):
            send_text(self.alice, self.group_id, text)
            frames = self.alice.expect_no_frame({"AGENT_STATUS"}, within=0.8)
            self.assertFalse(
                any(f.get("kind") == "agent" for f in frames if f.get("type") == "MSG"),
                f"「{text}」不该让 Agent 回复",
            )

    def test_agent_is_absent_from_contacts_and_private_chat_is_refused(self) -> None:
        # Agent 是每个聊天的虚拟成员：不占 LIST_USERS（见聊天列表测试），
        # 也不能和它私聊。它出现在成员列表里由网页按固定行渲染。
        self.alice.send_frame({"type": "OPEN_PRIVATE", "username": "Agent", "ref": 96})
        error = self.alice.recv_frame()
        self.assertEqual(error["type"], "ERROR")
        self.assertEqual(error["code"], "INVALID_INPUT")


class AgentStatusTests(ServerFixture):
    """任务按 scope → tool → generate → done 推进，每步都带发起人。"""

    def test_stages_arrive_in_order_with_initiator_and_tool_call(self) -> None:
        attach_script_model(
            self,
            tool_call_response("read_history", {"limit": 5}, call_id="call-1"),
            text_response("这是回复。"),
        )
        alice, bob, _carol, group_id = make_group(self)

        send_text(alice, group_id, "@Agent 总结一下")
        statuses, final = collect_flow(alice, group_id)
        self.assertEqual(
            [s["stage"] for s in statuses], ["scope", "tool", "generate", "done"]
        )
        self.assertEqual(
            len({s["task_id"] for s in statuses}), 1, "同一任务共用一个 task_id"
        )
        self.assertTrue(all(s["initiator"] == "甲" for s in statuses))
        call = statuses[1]["tool_call"]
        self.assertEqual(call["tool"], "read_history")
        self.assertEqual(call["args"], {"limit": 5})
        self.assertTrue(call["in_scope"])
        self.assertIsInstance(call["latency_ms"], int)
        self.assertTrue(call["summary"])
        # 最终回复已经发出（字段细节在 FinalReplyTests 里看）
        self.assertIsNotNone(final)
        assert final is not None
        self.assertEqual(final["kind"], "agent")
        self.assertEqual(final["text"], "这是回复。")
        self.assertEqual(final["sender"], "Agent")

        # 这个聊天的其他在线成员按同样的顺序收到同一串状态
        b_statuses, b_final = collect_flow(bob, group_id)
        self.assertEqual(
            [s["stage"] for s in b_statuses], ["scope", "tool", "generate", "done"]
        )
        self.assertEqual(b_statuses[0]["task_id"], statuses[0]["task_id"])
        self.assertIsNotNone(b_final)
        assert b_final is not None
        self.assertEqual(b_final["text"], "这是回复。")


class ToolExecutionTests(ServerFixture):
    """read_history 在服务器上真实执行：模型收到的 tool 结果里就是
    当前聊天里发起人的可见记录。"""

    def test_tool_result_contains_real_messages_of_current_chat(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        send_text(alice, group_id, "浏览器粘包问题修好了", ref=91)
        send_text(bob, group_id, "收到，我更新测试", ref=92)
        quiet(alice, bob)
        model = attach_script_model(
            self,
            tool_call_response("read_history", {"limit": 10}, call_id="call-1"),
            text_response("总结：两人确认了粘包修复。"),
        )

        send_text(alice, group_id, "@Agent 总结一下", ref=93)
        _statuses, _final = collect_flow(alice, group_id)

        self.assertEqual(model.request_count(), 2)
        first = model.requests[0]
        # 第一次请求就带上了两个工具的定义和系统指令
        names = {t["function"]["name"] for t in first["tools"]}
        self.assertEqual(names, {"read_history", "search_history"})
        self.assertEqual(first["messages"][0]["role"], "system")
        # 第二次请求回传了 tool 结果，内容是这个聊天里真实发出的消息
        content = tool_result_of(model)
        texts = [m["text"] for m in content["messages"]]
        self.assertIn("浏览器粘包问题修好了", texts)
        self.assertIn("收到，我更新测试", texts)
        self.assertIn("@Agent 总结一下", texts, "触发任务的那条消息也在可读范围里")

    def test_recalled_messages_are_not_returned(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        send_text(alice, group_id, "这条马上撤回", ref=91)
        recalled_id = next_text_msg_id(alice)
        recall_message(alice, group_id, recalled_id)
        send_text(alice, group_id, "这条留下", ref=92)
        quiet(alice)
        model = attach_script_model(
            self,
            tool_call_response("read_history", {}, call_id="call-1"),
            text_response("好的。"),
        )

        send_text(alice, group_id, "@Agent 总结", ref=93)
        statuses, _final = collect_flow(alice, group_id)

        content = tool_result_of(model)
        texts = [m["text"] for m in content["messages"]]
        self.assertNotIn("这条马上撤回", texts, "已撤回的消息不返回")
        self.assertIn("这条留下", texts)
        summary = statuses[1]["tool_call"]["summary"]
        # 可见记录：建群提示 + “这条留下” + 触发消息，撤回的那条不算
        self.assertIn("3 条", summary)

    def test_default_limit_is_50_without_explicit_argument(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        for index in range(52):
            send_text(alice, group_id, f"第 {index} 条", ref=100 + index)
        quiet(alice)
        model = attach_script_model(
            self,
            tool_call_response("read_history", {}, call_id="call-1"),
            text_response("好的。"),
        )

        send_text(alice, group_id, "@Agent 数一数", ref=93)
        statuses, _final = collect_flow(alice, group_id)

        content = tool_result_of(model)
        self.assertEqual(len(content["messages"]), 50, "不传 limit 按默认值读 50 条")
        self.assertEqual(statuses[1]["tool_call"]["args"], {"limit": 50})

    def test_before_argument_reads_older_page(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        send_text(alice, group_id, "更早的一条", ref=91)
        early_id = next_text_msg_id(alice)
        quiet(alice)
        model = attach_script_model(
            self,
            tool_call_response(
                "read_history", {"before": early_id + 1}, call_id="call-1"
            ),
            text_response("好的。"),
        )

        send_text(alice, group_id, "@Agent 前面聊了什么", ref=93)
        _statuses, _final = collect_flow(alice, group_id)

        content = tool_result_of(model)
        texts = [m["text"] for m in content["messages"]]
        self.assertIn("更早的一条", texts)
        self.assertNotIn("@Agent 前面聊了什么", texts, "before 之后的记录不返回")


class FinalReplyTests(ServerFixture):
    """最终回复由服务器发出：带 reply_to 和 trace，重新登录后拉记录仍在。"""

    def setUp(self) -> None:
        super().setUp()
        attach_script_model(
            self,
            tool_call_response("read_history", {"limit": 5}, call_id="call-1"),
            text_response("- **甲**：确认修复\n- 结论如上。"),
        )
        self.alice, self.bob, _carol, self.group_id = make_group(self)

    def test_reply_frame_carries_reply_to_and_trace(self) -> None:
        send_text(self.alice, self.group_id, "@Agent 总结", ref=93)
        _statuses, final = collect_flow(self.alice, self.group_id)
        assert final is not None
        self.assertEqual(final["kind"], "agent")
        self.assertEqual(final["sender"], "Agent")
        self.assertEqual(final["reply_to"], "甲")
        trace = final["trace"]
        self.assertEqual(len(trace), 1)
        entry = trace[0]
        self.assertEqual(entry["tool"], "read_history")
        self.assertEqual(entry["args"], {"limit": 5})
        self.assertEqual(entry["in_scope"], True)
        self.assertIsInstance(entry["latency_ms"], int)
        # 可见记录：建群提示 + 触发消息，共 2 条
        self.assertIn("2 条", entry["summary"])
        # 聊天列表的预览是 Agent: 开头。乙会收到两条 GROUPS：触发消息后一条
        # （预览还是甲的消息），Agent 回复后一条（预览变成 Agent: …）
        self.bob.recv_until(lambda f: f["type"] == "GROUPS")
        chats = self.bob.recv_until(lambda f: f["type"] == "GROUPS")["chats"]
        self.assertTrue(chats[0]["last_preview"].startswith("Agent: "), chats)

    def test_reply_survives_relogin_in_history(self) -> None:
        send_text(self.alice, self.group_id, "@Agent 总结", ref=93)
        _statuses, final = collect_flow(self.alice, self.group_id)
        assert final is not None
        quiet(self.alice, self.bob)

        again = self.make_client()
        login(again, "乙")
        again.send_frame({"type": "GET_HISTORY", "group_id": self.group_id, "ref": 96})
        ack = again.recv_frame()
        agent_messages = [m for m in ack["messages"] if m.get("kind") == "agent"]
        self.assertEqual(len(agent_messages), 1)
        saved = agent_messages[0]
        self.assertEqual(saved["text"], final["text"])
        self.assertEqual(saved["reply_to"], "甲")
        self.assertEqual(
            saved["trace"], final["trace"], "刷新或重新登录后仍能展开工具调用过程"
        )

    def test_reply_is_searchable_in_chat(self) -> None:
        send_text(self.alice, self.group_id, "@Agent 总结", ref=93)
        _statuses, final = collect_flow(self.alice, self.group_id)
        assert final is not None
        quiet(self.alice, self.bob)
        self.alice.send_frame(
            {
                "type": "SEARCH",
                "scope": "chat",
                "group_id": self.group_id,
                "keyword": "结论",
                "ref": 97,
            }
        )
        result = self.alice.recv_until(lambda f: f["type"] == "SEARCH_RESULT")
        senders = [m["sender"] for m in result["messages"]]
        self.assertIn("Agent", senders, "Agent 的回复能被聊天内搜索找到")

    def test_reply_is_searchable_globally(self) -> None:
        send_text(self.alice, self.group_id, "@Agent 总结", ref=93)
        _statuses, final = collect_flow(self.alice, self.group_id)
        assert final is not None
        quiet(self.alice, self.bob)

        result = search_global(self.alice, "结论", 97)
        self.assertEqual(result["type"], "SEARCH_RESULT")
        hits = [m for m in result["messages"] if m["sender"] == "Agent"]
        self.assertEqual(len(hits), 1, "Agent 的回复能被全局搜索找到")
        hit = hits[0]
        self.assertEqual(hit["text"], final["text"])
        self.assertEqual(hit["group_id"], self.group_id)
        self.assertEqual(hit["chat_name"], "测试群")


class SearchToolTests(ServerFixture):
    """search_history 也在服务器上真实执行：只搜当前聊天、默认最多 20
    条、已撤回的消息和系统提示不出现在结果里。"""

    def test_search_tool_hits_only_current_chat(self) -> None:
        alice, _bob, _carol, group_id = make_group(self, "项目群")
        # 另一个聊天里放一条同关键词的消息，Agent 任务不在它里面
        second = create_group(alice, "另一个群", ["乙", "丙"])
        other_notice = alice.recv_until(lambda f: f["type"] == "MSG")
        assert other_notice["kind"] == "notice"
        send_text(alice, second["group_id"], "另一个群里的联调记录", ref=91)
        send_text(alice, group_id, "这里的部署记录", ref=92)
        quiet(alice)
        model = attach_script_model(
            self,
            tool_call_response("search_history", {"keyword": "记录"}, call_id="call-1"),
            text_response("找到了。"),
        )

        send_text(alice, group_id, "@Agent 找部署相关", ref=93)
        statuses, _final = collect_flow(alice, group_id)

        content = tool_result_of(model)
        texts = [m["text"] for m in content["messages"]]
        self.assertIn("这里的部署记录", texts)
        self.assertNotIn("另一个群里的联调记录", texts, "模型读不到其他聊天")
        # 本群里带“记录”的可见消息只有部署记录一条（系统提示不进搜索）
        self.assertIn("1 条", statuses[1]["tool_call"]["summary"])

    def test_search_tool_default_limit_is_20(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        for index in range(25):
            send_text(alice, group_id, f"待办词条 {index}", ref=100 + index)
        quiet(alice)
        model = attach_script_model(
            self,
            tool_call_response("search_history", {"keyword": "词条"}, call_id="call-1"),
            text_response("找到了。"),
        )

        send_text(alice, group_id, "@Agent 找一下待办词条", ref=93)
        statuses, _final = collect_flow(alice, group_id)

        content = tool_result_of(model)
        self.assertEqual(
            len(content["messages"]), 20, "不传 limit 按默认值最多返回 20 条"
        )
        self.assertEqual(
            statuses[1]["tool_call"]["args"], {"keyword": "词条", "limit": 20}
        )
        # 超出上限时优先保留最新的：最老的那几条不在结果里
        texts = [m["text"] for m in content["messages"]]
        self.assertIn("待办词条 24", texts)
        self.assertNotIn("待办词条 0", texts)

    def test_search_tool_excludes_recalled_messages_and_notices(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        send_text(alice, group_id, "机密暗号要撤回", ref=91)
        doomed_id = next_text_msg_id(alice)
        recall_message(alice, group_id, doomed_id)
        send_text(alice, group_id, "留下的暗号XYZ", ref=92)
        quiet(alice)
        model = attach_script_model(
            self,
            tool_call_response("search_history", {"keyword": "暗号"}, call_id="call-1"),
            tool_call_response(
                "search_history", {"keyword": "创建了群聊"}, call_id="call-2"
            ),
            text_response("好的。"),
        )

        send_text(alice, group_id, "@Agent 找暗号", ref=93)
        statuses, _final = collect_flow(alice, group_id)

        # 第一次搜索：撤回的那条不出现，只剩留下的和触发消息（可见匹配两条）
        content = tool_result_of(model)
        texts = [m["text"] for m in content["messages"]]
        self.assertNotIn("机密暗号要撤回", texts, "已撤回的消息不返回")
        self.assertEqual(len(texts), 2)
        self.assertIn("留下的暗号XYZ", texts)
        self.assertIn("@Agent 找暗号", texts)
        # 第二次搜索：建群的系统提示不进搜索，命中 0 条
        second_results = [
            json.loads(m["content"])
            for m in model.requests[2]["messages"]
            if m.get("role") == "tool"
        ]
        self.assertEqual(second_results[-1]["messages"], [])
        self.assertIn("命中 0 条", statuses[2]["tool_call"]["summary"])


class ScopeTests(ServerFixture):
    """可读范围只限当前聊天里发起人的可见记录：加入前的消息读不到。"""

    def test_agent_cannot_read_messages_before_initiator_joined(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        send_text(alice, group_id, "丁加入之前的秘密", ref=91)
        quiet(alice)
        ding = self.make_client()
        register_and_login(ding, "丁")
        quiet(ding)
        ack = add_members(alice, group_id, ["丁"])
        assert ack["type"] == "ACK", ack
        invite_notice(ding)
        quiet(ding)
        model = attach_script_model(
            self,
            tool_call_response("read_history", {}, call_id="call-1"),
            text_response("好的。"),
        )

        send_text(ding, group_id, "@Agent 总结一下", ref=93)
        statuses, _final = collect_flow(ding, group_id)

        content = tool_result_of(model)
        texts = [m["text"] for m in content["messages"]]
        self.assertNotIn("丁加入之前的秘密", texts, "读不到发起人加入前的消息")
        # 可见记录：拉人提示 + 触发消息，共 2 条
        self.assertIn("2 条", statuses[1]["tool_call"]["summary"])


class PrivateChatAgentTests(ServerFixture):
    """私聊里也能 @Agent，回复发给私聊的两个人。"""

    def test_agent_task_runs_in_private_chat(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        settle(alice, bob)
        ack = open_private(alice, "乙")
        group_id = ack["group_id"]
        send_private_message(alice, group_id, "就我们两个人的记录")
        bob.recv_until(lambda f: f["type"] == "MSG")
        quiet(alice, bob)
        model = attach_script_model(
            self,
            tool_call_response("read_history", {}, call_id="call-1"),
            text_response("只有你们俩。"),
        )

        send_text(alice, group_id, "@Agent 总结", ref=93)
        statuses, final = collect_flow(alice, group_id)
        self.assertEqual(
            [s["stage"] for s in statuses], ["scope", "tool", "generate", "done"]
        )
        assert final is not None
        self.assertEqual(final["kind"], "agent")
        self.assertEqual(final["reply_to"], "甲")
        # 对方也收到同一条回复
        b_final = bob.recv_until(
            lambda f: f["type"] == "MSG" and f.get("kind") == "agent"
        )
        self.assertEqual(b_final["text"], "只有你们俩。")
        # 读到的是私聊里的记录
        content = tool_result_of(model)
        texts = [m["text"] for m in content["messages"]]
        self.assertIn("就我们两个人的记录", texts)
        self.assertIn("@Agent 总结", texts)


class DegradedTests(ServerFixture):
    """模型出错、没配置、没给出文字时都有降级提示，聊天功能照常。"""

    def test_model_error_degrades_to_notice_and_retries_once(self) -> None:
        alice, bob, _carol, group_id = make_group(self)
        model = attach_script_model(self, fail_status=500, fail_times=2)

        send_text(alice, group_id, "@Agent 总结", ref=93)
        statuses, final = collect_flow(alice, group_id)
        self.assertEqual([s["stage"] for s in statuses], ["scope", "done"])
        assert final is not None
        self.assertEqual(final["kind"], "notice")
        self.assertEqual(final["text"], "Agent 暂时不可用（聊天功能照常）")
        self.assertEqual(model.request_count(), 2, "失败后重试了一次")

        # 聊天功能照常：普通消息照常投递
        send_text(alice, group_id, "还在吗", ref=94)
        mine = bob.recv_until(
            lambda f: (
                f["type"] == "MSG"
                and f.get("kind") == "text"
                and f.get("text") == "还在吗"
            )
        )
        self.assertEqual(mine["sender"], "甲")

    def test_missing_model_config_degrades_too(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)

        send_text(alice, group_id, "@Agent 总结", ref=93)
        statuses, final = collect_flow(alice, group_id)
        self.assertEqual([s["stage"] for s in statuses], ["scope", "done"])
        assert final is not None
        self.assertEqual(final["kind"], "notice")
        self.assertEqual(final["text"], "Agent 暂时不可用（聊天功能照常）")

    def test_empty_reply_degrades_to_no_content_notice(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        attach_script_model(self, text_response("   "))

        send_text(alice, group_id, "@Agent 总结", ref=93)
        statuses, final = collect_flow(alice, group_id)
        self.assertEqual([s["stage"] for s in statuses], ["scope", "generate", "done"])
        assert final is not None
        self.assertEqual(final["kind"], "notice")
        self.assertEqual(final["text"], "Agent 没有返回内容")


class ToolRoundLimitTests(ServerFixture):
    """一个任务最多进行 6 轮工具调用。"""

    def test_task_stops_after_six_tool_rounds(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        script = [
            tool_call_response("read_history", {"limit": 1}, call_id=f"call-{index}")
            for index in range(7)
        ]
        model = attach_script_model(self, *script)

        send_text(alice, group_id, "@Agent 总结", ref=93)
        statuses, final = collect_flow(alice, group_id)

        tools = [s for s in statuses if s["stage"] == "tool"]
        self.assertEqual(len(tools), 6, "最多 6 轮工具调用")
        self.assertEqual(model.request_count(), 6)
        assert final is not None
        self.assertEqual(final["kind"], "notice")
        self.assertEqual(final["text"], "Agent 没有返回内容")


class ConcurrencyTests(ServerFixture):
    """同一个聊天里两个发起人的任务并发；同一个发起人的任务排队。"""

    def collect_until_dones(self, client: FrameClient, count: int, timeout: float):
        """收帧直到看到 count 个 done 状态，返回全部任务相关帧（按到达顺序）。"""
        frames: list[dict[str, Any]] = []
        dones = 0
        while dones < count:
            frame = client.recv_frame(timeout)
            if frame.get("type") == "AGENT_STATUS" or (
                frame.get("type") == "MSG" and frame.get("kind") in ("agent", "notice")
            ):
                frames.append(frame)
                if frame.get("stage") == "done":
                    dones += 1
        return frames

    def test_two_initiators_run_concurrently_in_same_chat(self) -> None:
        alice, bob, carol, group_id = make_group(self)
        attach_script_model(
            self,
            delay=0.8,
            script=[text_response("给甲的回复"), text_response("给乙的回复")],
        )

        send_text(alice, group_id, "@Agent 甲的问题", ref=93)
        send_text(bob, group_id, "@Agent 乙的问题", ref=94)
        frames = self.collect_until_dones(carol, 2, timeout=6.0)

        stages = [
            (f.get("stage"), f.get("initiator"))
            for f in frames
            if f.get("type") == "AGENT_STATUS"
        ]
        by_initiator = {
            name: [s for s in stages if s[1] == name] for name in ("甲", "乙")
        }
        self.assertEqual(
            [s[0] for s in by_initiator["甲"]], ["scope", "generate", "done"], stages
        )
        self.assertEqual(
            [s[0] for s in by_initiator["乙"]], ["scope", "generate", "done"], stages
        )
        # 并发：乙的 scope 在甲的 done 之前就到达了（串行执行做不到）
        self.assertLess(
            stages.index(("scope", "乙")),
            stages.index(("done", "甲")),
            f"两个任务应并发推进，实际顺序 {stages}",
        )
        replies = [
            f for f in frames if f.get("type") == "MSG" and f.get("kind") == "agent"
        ]
        self.assertEqual({f["text"] for f in replies}, {"给甲的回复", "给乙的回复"})
        self.assertEqual({f["reply_to"] for f in replies}, {"甲", "乙"})

    def test_same_initiator_tasks_run_one_at_a_time(self) -> None:
        alice, _bob, _carol, group_id = make_group(self)
        attach_script_model(
            self, delay=0.4, script=[text_response("第一次"), text_response("第二次")]
        )

        send_text(alice, group_id, "@Agent 第一问", ref=93)
        send_text(alice, group_id, "@Agent 第二问", ref=94)
        frames = self.collect_until_dones(alice, 2, timeout=6.0)

        statuses = [f for f in frames if f.get("type") == "AGENT_STATUS"]
        done_indexes = [i for i, f in enumerate(frames) if f.get("stage") == "done"]
        scope_after_first = [
            i
            for i, f in enumerate(frames)
            if f.get("stage") == "scope" and i > done_indexes[0]
        ]
        self.assertEqual(len(done_indexes), 2)
        self.assertTrue(scope_after_first, "第二个任务应在第一个结束之后才开始")
        self.assertEqual(
            len({f.get("task_id") for f in statuses}), 2, "两个任务各有 task_id"
        )
        replies = [
            f["text"]
            for f in frames
            if f.get("type") == "MSG" and f.get("kind") == "agent"
        ]
        self.assertEqual(replies, ["第一次", "第二次"], "排队任务按发起顺序完成")
