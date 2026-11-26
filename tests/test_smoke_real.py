"""可选的真实模型冒烟测试：配置了真实的 base_url 和 key 时才运行。

仓库根目录的 config.json 或 .env 里有真实的 base_url 和 key 时，它用真实的
智谱模型完成一次「@Agent 总结」，断言收到带工具调用记录的 Agent 回复；没有
key 时自动跳过（统一检查命令在既没有 config.json 也没有 .env 的工作目录里
跑它就是这个结果）。
"""

import unittest
from pathlib import Path
from typing import Any

from server.config import CONFIG_FILE, ENV_FILE, load_settings
from tests.harness import ServerFixture
from tests.test_agent import collect_flow, send_text
from tests.test_auth import register_and_login
from tests.test_group_chat import create_group, quiet, settle

PLACEHOLDER_KEY = "在这里填你的智谱 API key"


def _real_config() -> Any:
    """根目录的 config.json 或 .env 里有真实的 base_url 和 key 时返回它。"""
    if not any(Path(name).is_file() for name in (CONFIG_FILE, ENV_FILE)):
        return None
    try:
        config = load_settings()
    except (OSError, ValueError):
        return None
    if not config.base_url or not config.api_key or not config.model:
        return None
    if config.api_key == PLACEHOLDER_KEY:
        return None
    return config


class RealModelSmoke(ServerFixture):
    def setUp(self) -> None:
        config = _real_config()
        if config is None:
            self.skipTest("没有配置真实的模型 key，跳过冒烟测试")
        self.clients = []
        # 服务器用真实的模型接入配置，数据库和端口仍用测试自己的临时值
        self.server = self.make_server(
            base_url=config.base_url,
            api_key=config.api_key,
            model=config.model,
        )

    def test_at_agent_summary_with_real_model(self) -> None:
        alice = self.make_client()
        register_and_login(alice, "甲")
        bob = self.make_client()
        register_and_login(bob, "乙")
        carol = self.make_client()
        register_and_login(carol, "丙")
        settle(alice, bob, carol)
        # 建群至少要拉两名其他用户（spec：CREATE_GROUP 要求成员至少三人）
        ack = create_group(alice, "冒烟测试群", ["乙", "丙"])
        notice = alice.recv_until(lambda f: f["type"] == "MSG")
        assert notice["kind"] == "notice"
        bob.recv_until(lambda f: f["type"] == "MSG")
        carol.recv_until(lambda f: f["type"] == "MSG")
        send_text(alice, ack["group_id"], "我们把 TCP 聊天室的服务器搭好了", ref=91)
        send_text(bob, ack["group_id"], "网页也接上了，还差最后验收", ref=92)
        quiet(alice, bob, carol)

        send_text(alice, ack["group_id"], "@Agent 请总结一下最近的聊天", ref=93)
        # 真实模型一次完整任务大约 5 秒（关思考后），超时放宽到 90 秒
        statuses, final = collect_flow(alice, ack["group_id"], timeout=90.0)
        stages = [s["stage"] for s in statuses]
        self.assertEqual(stages[0], "scope", stages)
        self.assertEqual(stages[-1], "done", stages)
        self.assertIn("tool", stages, "真实模型应至少调用一次工具")
        self.assertTrue(all(s["initiator"] == "甲" for s in statuses))

        assert final is not None
        self.assertEqual(final["kind"], "agent")
        self.assertEqual(final["sender"], "Agent")
        self.assertEqual(final["reply_to"], "甲")
        trace = final["trace"]
        self.assertIsInstance(trace, list)
        self.assertTrue(trace, "工具调用记录应随回复一起保存")
        for entry in trace:
            self.assertIn(entry["tool"], ("read_history", "search_history"))
            self.assertIsInstance(entry["args"], dict)
            self.assertTrue(entry["summary"])
            self.assertTrue(entry["in_scope"])
            self.assertIsInstance(entry["latency_ms"], int)
        # 乙也收到了同一条回复
        theirs = bob.recv_until(
            lambda f: f["type"] == "MSG" and f.get("kind") == "agent"
        )
        self.assertEqual(theirs["text"], final["text"])


if __name__ == "__main__":
    unittest.main()
