"""四条验收流程的自动化测试（工单 12）。

任务书要求的四条验收流程各写成一个测试，从头到尾跑通：测试程序就是真实
的客户端，注册、登录、建群、发消息、断开连接、@Agent 全部按协议帧走一遍。
每一步都往控制台打一行说明，`python -m unittest discover`（统一检查命令
的最后一项）的输出可以直接当作报告里“测试过程”的素材。
"""

import time
from typing import Any

from tests.fake_model import text_response, tool_call_response
from tests.harness import FrameClient, ServerFixture
from tests.test_agent import (
    attach_script_model,
    collect_flow,
    send_text,
    tool_result_of,
)
from tests.test_auth import login, register_and_login
from tests.test_group_chat import create_group, quiet
from tests.test_private_chat import open_private


def flow_title(title: str) -> None:
    """打一行流程标题，把这段输出和报告里的验收流程一一对上。"""
    print(f"\n==== 验收流程：{title} ====", flush=True)


def step(text: str) -> None:
    """打一行流程说明：做了什么、看到了什么。"""
    print(f"  - {text}", flush=True)


def online_push(client: FrameClient, contains: str) -> dict[str, Any]:
    """收下一条在线用户列表里出现 contains 的 USERS 推送。"""
    return client.recv_until(
        lambda frame: frame["type"] == "USERS" and contains in frame["online"]
    )


def three_clients_online(
    fixture: ServerFixture,
) -> tuple[FrameClient, FrameClient, FrameClient]:
    """甲、乙、丙 依次注册登录，把彼此上线的 USERS 推送都收干净。"""
    alice = fixture.make_client()
    ack = register_and_login(alice, "甲")
    step(f"甲 注册并登录，登录应答带的在线用户列表是 {ack['online']}")
    bob = fixture.make_client()
    ack = register_and_login(bob, "乙")
    online_push(alice, "乙")
    step(f"乙 注册并登录，登录应答带的在线用户列表是 {ack['online']}，甲 收到上线推送")
    carol = fixture.make_client()
    ack = register_and_login(carol, "丙")
    online_push(alice, "丙")
    online_push(bob, "丙")
    step(
        f"丙 注册并登录，登录应答带的在线用户列表是 {ack['online']}，甲、乙 收到上线推送"
    )
    return alice, bob, carol


def make_flow_group(
    alice: FrameClient,
    bob: FrameClient,
    carol: FrameClient,
    name: str = "验收群",
) -> int:
    """甲 建一个包含乙丙的群，三个人收下系统提示，返回群编号。"""
    ack = create_group(alice, name, ["乙", "丙"])
    for client in (alice, bob, carol):
        notice = client.recv_until(lambda frame: frame["type"] == "MSG")
        assert notice["kind"] == "notice", notice
    quiet(alice, bob, carol)
    step(f"甲 创建群聊「{name}」（成员：甲、乙、丙），三个人都收到建群系统提示")
    return ack["group_id"]


class AcceptanceFlowTests(ServerFixture):
    """任务书要求的四条验收流程，一条一个测试。"""

    def test_flow_1_three_clients_online_together(self) -> None:
        flow_title("一、三个客户端同时在线：彼此的在线用户列表里都有对方")
        alice, bob, carol = three_clients_online(self)

        for client, name in ((alice, "甲"), (bob, "乙"), (carol, "丙")):
            client.send_frame({"type": "LIST_USERS", "ref": 7})
            ack = client.recv_frame()
            self.assertEqual(ack["type"], "ACK")
            self.assertEqual(ack["ref"], 7)
            self.assertCountEqual(ack["online"], ["甲", "乙", "丙"])
            step(f"{name} 拉一次在线用户列表：{sorted(ack['online'])}")

    def test_flow_2_group_chat_and_private_chat(self) -> None:
        flow_title("二、私聊与群聊：群聊消息所有成员收到，私聊消息只有对方收到")
        alice, bob, carol = three_clients_online(self)
        group_id = make_flow_group(alice, bob, carol)

        send_text(alice, group_id, "今晚八点开始联调", ref=20)
        seen: list[int] = []
        for client, name in ((alice, "甲"), (bob, "乙"), (carol, "丙")):
            message = client.recv_until(
                lambda frame: frame["type"] == "MSG" and frame.get("kind") == "text"
            )
            self.assertEqual(message["group_id"], group_id, name)
            self.assertEqual(message["sender"], "甲", name)
            self.assertEqual(message["text"], "今晚八点开始联调", name)
            seen.append(message["msg_id"])
        quiet(alice, bob, carol)
        self.assertEqual(len(set(seen)), 1)
        step(
            f"甲 在群里发言「今晚八点开始联调」，"
            f"甲、乙、丙 都收到同一条消息（msg_id={seen[0]}）"
        )

        private = open_private(alice, "乙")
        private_id = private["group_id"]
        self.assertTrue(private["is_private"])
        self.assertEqual(private["name"], "乙")
        quiet(alice, bob, carol)
        step(f"甲 打开和乙的私聊（group_id={private_id}），创建不产生消息也不推送")

        send_text(alice, private_id, "这句话只有你能看到", ref=21)
        mine = alice.recv_until(
            lambda frame: frame["type"] == "MSG" and frame.get("kind") == "text"
        )
        self.assertEqual(mine["group_id"], private_id)
        theirs = bob.recv_until(
            lambda frame: frame["type"] == "MSG" and frame.get("kind") == "text"
        )
        self.assertEqual(theirs["msg_id"], mine["msg_id"])
        self.assertEqual(theirs["text"], "这句话只有你能看到")
        # 第一条消息发出后，私聊出现在双方的聊天列表里
        for client, viewer, other in ((alice, "甲", "乙"), (bob, "乙", "甲")):
            chats = client.recv_until(lambda frame: frame["type"] == "GROUPS")["chats"]
            entry = next((c for c in chats if c["group_id"] == private_id), None)
            self.assertIsNotNone(entry, viewer)
            assert entry is not None
            self.assertTrue(entry["is_private"], viewer)
            self.assertEqual(entry["name"], other, viewer)
        # 丙 不是私聊成员：什么都没收到
        frames = carol.drain_frames(0.6)
        self.assertEqual(frames, [], f"丙 不该收到任何帧，实际收到 {frames}")
        step("甲 在私聊里发言「这句话只有你能看到」：甲、乙 都收到，丙 什么都没收到")
        step(
            "第一条私聊消息发出后，私聊出现在甲和乙的聊天列表里（对各自显示对方的名字）"
        )

    def test_flow_3_abnormal_disconnect_and_heartbeat_timeout(self) -> None:
        flow_title(
            "三、异常断线处理：不告而别和心跳超时，其他人都收到不含这个用户的在线用户列表，聊天里没有系统提示"
        )
        alice, bob, carol = three_clients_online(self)
        group_id = make_flow_group(alice, bob, carol)
        send_text(alice, group_id, "联调前先对一下时间", ref=30)
        for client in (alice, bob, carol):
            client.recv_until(
                lambda frame: frame["type"] == "MSG" and frame.get("kind") == "text"
            )
        quiet(alice, bob, carol)
        step("三个人在「验收群」里正常聊天")

        # 异常断线：不发退出请求，直接断开（模拟进程被结束）
        alice.close()
        step("甲 没有发退出请求，连接直接断开（模拟进程被结束）")
        for client, name in ((bob, "乙"), (carol, "丙")):
            users = client.recv_until(
                lambda frame: frame["type"] == "USERS" and "甲" not in frame["online"]
            )
            self.assertCountEqual(users["online"], ["乙", "丙"], name)
            frames = client.drain_frames(0.6)
            kinds = [frame["type"] for frame in frames]
            self.assertNotIn(
                "MSG", kinds, f"{name} 在断线后不该收到任何消息帧，实际 {kinds}"
            )
        step(
            "乙、丙 收到不含甲的在线用户列表（只剩 乙、丙）；除 USERS 推送外没有别的帧——聊天里没有系统提示"
        )

        again = self.make_client()
        login(again, "甲")
        users = online_push(bob, "甲")
        self.assertCountEqual(users["online"], ["甲", "乙", "丙"])
        quiet(carol)
        step("甲 重新登录，乙 收到在线用户列表又变回 甲、乙、丙")

        # 心跳超时：表现和异常断线完全一样，区别只写在服务器日志里
        step("另起一台心跳判定只要 1 秒的服务器，覆盖心跳超时的情况")
        idle = self.make_server(heartbeat_timeout=1)
        alice2 = FrameClient()
        alice2.connect(idle.host, idle.port)
        self.clients.append(alice2)
        register_and_login(alice2, "甲")
        bob2 = FrameClient()
        bob2.connect(idle.host, idle.port)
        self.clients.append(bob2)
        register_and_login(bob2, "乙")
        online_push(alice2, "乙")
        carol2 = FrameClient()
        carol2.connect(idle.host, idle.port)
        self.clients.append(carol2)
        register_and_login(carol2, "丙")
        online_push(alice2, "丙")
        online_push(bob2, "丙")
        step(
            "甲、乙、丙 在新服务器上重新登录；甲 从此不再发任何帧，乙、丙 按心跳节奏发 PING 保持在线"
        )
        for round_index in range(10):
            time.sleep(0.25)
            for client in (bob2, carol2):
                client.send_frame({"type": "PING", "t": round_index})

        alice2.expect_close(timeout=3)
        step("服务器判定甲心跳超时，关闭了甲的连接")
        for client, name in ((bob2, "乙"), (carol2, "丙")):
            users = client.recv_until(
                lambda frame: frame["type"] == "USERS" and "甲" not in frame["online"]
            )
            self.assertCountEqual(users["online"], ["乙", "丙"], name)
            frames = client.drain_frames(0.6)
            kinds = [frame["type"] for frame in frames]
            self.assertNotIn(
                "MSG", kinds, f"{name} 在心跳超时后不该收到任何消息帧，实际 {kinds}"
            )
        step("乙、丙 收到不含甲的在线用户列表，聊天里同样没有系统提示")

    def test_flow_4_agent_full_task_with_real_tool_trace(self) -> None:
        flow_title(
            "四、群里 @Agent 完成一次完整任务：阶段进度、真实工具调用、带记录的回复"
        )
        model = attach_script_model(
            self,
            tool_call_response("read_history", {"limit": 10}, call_id="call-1"),
            text_response("**联调安排**：今晚八点开始，乙 准备环境。"),
        )
        step("服务器接上一台按脚本应答的假模型（base_url 指向它，接口和真实模型一致）")

        alice, bob, carol = three_clients_online(self)
        group_id = make_flow_group(alice, bob, carol)
        send_text(alice, group_id, "今晚八点开始联调", ref=40)
        send_text(bob, group_id, "收到，我准备环境", ref=41)
        quiet(alice, bob, carol)
        step("群里先聊了两句：甲「今晚八点开始联调」，乙「收到，我准备环境」")

        send_text(alice, group_id, "@Agent 总结一下联调安排", ref=42)
        step("甲 发送「@Agent 总结一下联调安排」，发起 Agent 任务")

        statuses, final = collect_flow(alice, group_id, timeout=6.0)
        self.assertEqual(
            [s["stage"] for s in statuses], ["scope", "tool", "generate", "done"]
        )
        self.assertTrue(all(s["initiator"] == "甲" for s in statuses))
        self.assertEqual(len({s["task_id"] for s in statuses}), 1)
        tool = statuses[1]["tool_call"]
        self.assertEqual(tool["tool"], "read_history")
        self.assertEqual(tool["args"], {"limit": 10})
        self.assertTrue(tool["in_scope"])
        self.assertIsInstance(tool["latency_ms"], int)
        # 可见记录：建群提示 + 两句聊天 + 触发消息，共 4 条
        self.assertIn("4 条", tool["summary"])
        step(
            f"依次收到阶段进度 scope、tool、generate、done，发起人都是甲；"
            f"tool 阶段带调用记录：{tool['summary']}，耗时 {tool['latency_ms']} ms"
        )

        # read_history 在服务器上真实执行：假模型收到的工具结果里是群里的原文
        self.assertEqual(model.request_count(), 2)
        content = tool_result_of(model)
        texts = [m["text"] for m in content["messages"]]
        self.assertIn("今晚八点开始联调", texts)
        self.assertIn("收到，我准备环境", texts)
        self.assertIn("@Agent 总结一下联调安排", texts)
        step(
            f"read_history 是真实执行的工具调用：模型收到的工具结果里是群里全部 "
            f"{len(texts)} 条可见记录的原文"
        )

        # 最终回复由服务器发出，带工具调用记录；群里其他人同样收到
        assert final is not None
        self.assertEqual(final["kind"], "agent")
        self.assertEqual(final["sender"], "Agent")
        self.assertEqual(final["reply_to"], "甲")
        self.assertEqual(final["text"], "**联调安排**：今晚八点开始，乙 准备环境。")
        trace = final["trace"]
        self.assertEqual(len(trace), 1)
        self.assertEqual(trace[0]["tool"], "read_history")
        self.assertEqual(trace[0]["args"], {"limit": 10})
        self.assertEqual(trace[0]["in_scope"], True)
        self.assertIn("4 条", trace[0]["summary"])
        step("Agent 的回复由服务器发进群里（回复 @甲），带 1 条工具调用记录")

        b_statuses, b_final = collect_flow(bob, group_id, timeout=6.0)
        self.assertEqual(
            [s["stage"] for s in b_statuses], ["scope", "tool", "generate", "done"]
        )
        assert b_final is not None
        self.assertEqual(b_final["text"], final["text"])
        step("乙 也按同样的顺序收到全部阶段进度和同一条回复")
