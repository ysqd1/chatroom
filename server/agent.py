"""Agent 模块：触发规则、任务队列、任务循环和工具。

用户在聊天里发送以 @Agent 开头的消息就发起一个 Agent 任务。任务在服务器
的线程池里执行：同一个聊天里不同发起人的任务并发，同一个发起人在同一个
聊天里同时只跑一个任务，后来的排队。执行期间通过 AGENT_STATUS 向这个
聊天的在线成员实时推进度，工具在服务器上真实执行。
"""

import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from server.handlers import message_frame
from server.log import log
from server.model import ModelError, ToolCallRequest, call_model
from server.store import AGENT_NAME, StoreError, _ascii_lower

if TYPE_CHECKING:
    from server.app import ChatServer

TRIGGER_PREFIX = "@agent"

# 一个任务最多进行的工具调用轮数（spec：Agent 一节）
MAX_TOOL_ROUNDS = 6

# 任务线程池的大小。同一个发起人的任务互相排队，池的大小限制的是
# 不同发起人之间的并发数。
POOL_SIZE = 4

# read_history 的参数范围（spec：默认 50 条，上限 200 条）
READ_HISTORY_DEFAULT_LIMIT = 50
READ_HISTORY_MAX_LIMIT = 200
# search_history 的参数范围
SEARCH_HISTORY_DEFAULT_LIMIT = 20
SEARCH_HISTORY_MAX_LIMIT = 50

# 给模型的系统指令按 spec：只能依据工具返回的当前聊天记录回答
AGENT_SYSTEM_PROMPT = (
    "你是这个聊天里的虚拟成员 Agent。"
    "只能依据工具返回的当前聊天记录来回答，找不到依据就直说。"
    "总结类请求先用 read_history 读记录，再写消息总结；"
    "待办类请求先用 read_history 读记录，再逐条列出待办；"
    "要找特定内容时可以用 search_history 在当前聊天里搜索。"
)

# 工具定义：聊天和可读范围由服务器从任务上下文里绑定，两个工具都不
# 接受“读别的聊天”的参数，模型无法指定。
AGENT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_history",
            "description": "读取当前聊天里发起人能看到的最近聊天记录，按时间正序返回。",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": f"读取条数，默认 {READ_HISTORY_DEFAULT_LIMIT}，上限 {READ_HISTORY_MAX_LIMIT}。",
                    },
                    "before": {
                        "type": "integer",
                        "description": "只取编号小于这条消息编号的记录，用于向前翻更早的消息。",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_history",
            "description": "在当前聊天里按关键词搜索消息（子串匹配，英文不区分大小写），按时间倒序返回。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "搜索关键词。"},
                    "limit": {
                        "type": "integer",
                        "description": f"返回条数上限，默认 {SEARCH_HISTORY_DEFAULT_LIMIT}。",
                    },
                },
                "required": ["keyword"],
            },
        },
    },
]

# 模型请求失败（已重试一次）时的降级提示
MODEL_UNAVAILABLE_NOTICE = "Agent 暂时不可用（聊天功能照常）"
# 模型没给出任何文字时的系统提示
NO_CONTENT_NOTICE = "Agent 没有返回内容"


@dataclass
class AgentTask:
    """一个 Agent 任务：发起人、所在聊天和去掉 @Agent 之后的请求正文。"""

    group_id: int
    initiator: str
    prompt: str
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])


def is_agent_trigger(text: str) -> bool:
    """去掉开头空白后以 @Agent 开头、后面紧跟空白或直接到结尾才触发。

    英文字母不区分大小写；@AgentX 这类后面紧跟其他字母的不触发，
    中间提到 @Agent 的也不触发。
    """
    stripped = text.lstrip()
    head = stripped[: len(TRIGGER_PREFIX)]
    if _ascii_lower(head) != TRIGGER_PREFIX:
        return False
    rest = stripped[len(TRIGGER_PREFIX) :]
    return rest == "" or rest[0].isspace()


def task_prompt(text: str) -> str:
    """触发消息里去掉开头 @Agent 之后的请求正文。"""
    return text.lstrip()[len(TRIGGER_PREFIX) :].strip()


def push_status(
    server: "ChatServer",
    task: AgentTask,
    stage: str,
    tool_call: dict[str, Any] | None = None,
) -> None:
    """把一帧 AGENT_STATUS 推给这个聊天的全部在线成员。"""
    frame: dict[str, Any] = {
        "type": "AGENT_STATUS",
        "group_id": task.group_id,
        "task_id": task.task_id,
        "initiator": task.initiator,
        "stage": stage,
    }
    if tool_call is not None:
        frame["tool_call"] = tool_call
    server.deliver_to_users(server.store.member_names(task.group_id), frame)


def post_agent_message(
    server: "ChatServer", task: AgentTask, text: str, trace: list[dict[str, Any]]
) -> dict[str, Any]:
    """把 Agent 的最终回复存库并投递给在线成员，聊天列表随之更新。"""
    saved = server.store.post_message(
        task.group_id,
        AGENT_NAME,
        "agent",
        text,
        reply_to=task.initiator,
        tool_trace=trace,
    )
    deliver_message(server, task.group_id, saved)
    return saved


def post_agent_notice(
    server: "ChatServer", task: AgentTask, text: str
) -> dict[str, Any]:
    """Agent 任务的降级系统提示：存库、投递、聊天列表预览随之更新。"""
    saved = server.store.post_message(task.group_id, "", "notice", text)
    deliver_message(server, task.group_id, saved)
    return saved


def deliver_message(server: "ChatServer", group_id: int, saved: dict[str, Any]) -> None:
    members = server.store.member_names(group_id)
    server.deliver_to_users(members, message_frame(group_id, saved))
    server.push_chats(members)


def _int_arg(args: dict[str, Any], name: str, default: int, maximum: int) -> int:
    """取一个整数参数：模型省略或类型不对时按默认值，上限截断。"""
    value = args.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(1, min(value, maximum))


def _tool_message(message: dict[str, Any]) -> dict[str, Any]:
    """工具结果里的一条消息：只给模型有用的字段。"""
    return {
        "msg_id": message["msg_id"],
        "sender": message["sender"],
        "kind": message["kind"],
        "ts": message["ts"],
        "text": message["text"],
    }


def execute_tool(
    server: "ChatServer", task: AgentTask, call: ToolCallRequest
) -> tuple[dict[str, Any], dict[str, Any]]:
    """在服务器上真实执行一次工具调用，返回 (给模型的结果, 调用记录)。

    读取范围在服务器上绑定成当前聊天里发起人的可见记录，模型指定不了
    别的聊天；已撤回的消息不会出现在结果里。
    """
    started = time.perf_counter()
    result: dict[str, Any]
    trace_args: dict[str, Any]
    summary: str
    try:
        if call.name == "read_history":
            limit = _int_arg(
                call.args, "limit", READ_HISTORY_DEFAULT_LIMIT, READ_HISTORY_MAX_LIMIT
            )
            raw_before = call.args.get("before")
            before = (
                raw_before
                if isinstance(raw_before, int) and not isinstance(raw_before, bool)
                else None
            )
            found = [
                m
                for m in server.store.history(
                    task.group_id, task.initiator, None, before, limit
                )
                if not m["recalled"]
            ]
            trace_args = {"limit": limit}
            if before is not None:
                trace_args["before"] = before
            summary = f"读取 {len(found)} 条可见记录（已过滤撤回消息）"
            result = {"messages": [_tool_message(m) for m in found]}
        elif call.name == "search_history":
            raw_keyword = call.args.get("keyword")
            keyword = raw_keyword.strip() if isinstance(raw_keyword, str) else ""
            limit = _int_arg(
                call.args,
                "limit",
                SEARCH_HISTORY_DEFAULT_LIMIT,
                SEARCH_HISTORY_MAX_LIMIT,
            )
            trace_args = {"keyword": keyword, "limit": limit}
            if keyword:
                found = server.store.search_messages(
                    task.group_id, task.initiator, keyword, limit
                )
                summary = f"命中 {len(found)} 条相关记录"
            else:
                found = []
                summary = "没有提供关键词，返回 0 条"
            result = {"messages": [_tool_message(m) for m in found]}
        else:
            trace_args = {}
            summary = f"未知工具 {call.name}"
            result = {"error": summary}
    except StoreError as exc:
        # 发起人退群这类成员身份变化：如实把失败告诉模型，任务继续走完
        trace_args = {}
        summary = f"工具执行失败：{exc.msg}"
        result = {"error": exc.msg}
    latency_ms = int((time.perf_counter() - started) * 1000)
    record = {
        "tool": call.name,
        "args": trace_args,
        "summary": summary,
        "in_scope": True,
        "latency_ms": latency_ms,
    }
    return result, record


def run_agent_task(server: "ChatServer", task: AgentTask) -> None:
    """一个 Agent 任务的完整循环：校验可读范围、工具调用、生成回复、结束。"""
    push_status(server, task, "scope")
    conversation: list[dict[str, Any]] = [
        {"role": "system", "content": AGENT_SYSTEM_PROMPT},
        {"role": "user", "content": task.prompt or "（发起人没有写更多要求）"},
    ]
    trace: list[dict[str, Any]] = []
    reply_text: str | None = None
    try:
        for _round in range(MAX_TOOL_ROUNDS):
            reply = call_model(server.config, conversation, AGENT_TOOLS)
            if reply.tool_calls:
                conversation.append(
                    {
                        "role": "assistant",
                        "content": reply.content or "",
                        "tool_calls": [
                            {
                                "id": item.call_id,
                                "type": "function",
                                "function": {
                                    "name": item.name,
                                    "arguments": json.dumps(
                                        item.args, ensure_ascii=False
                                    ),
                                },
                            }
                            for item in reply.tool_calls
                        ],
                    }
                )
                for item in reply.tool_calls:
                    result, record = execute_tool(server, task, item)
                    trace.append(record)
                    push_status(server, task, "tool", tool_call=record)
                    log(
                        f"Agent 任务 {task.task_id} 工具调用：{record['tool']}"
                        f"({json.dumps(record['args'], ensure_ascii=False)})"
                        f" → {record['summary']}，{record['latency_ms']} ms"
                    )
                    conversation.append(
                        {
                            "role": "tool",
                            "tool_call_id": item.call_id,
                            "content": json.dumps(result, ensure_ascii=False),
                        }
                    )
                continue
            reply_text = (reply.content or "").strip() or None
            break
    except ModelError as exc:
        log(f"Agent 任务 {task.task_id} 模型不可用：{exc}")
        post_agent_notice(server, task, MODEL_UNAVAILABLE_NOTICE)
        push_status(server, task, "done")
        return
    push_status(server, task, "generate")
    if reply_text:
        post_agent_message(server, task, reply_text, trace)
    else:
        post_agent_notice(server, task, NO_CONTENT_NOTICE)
    push_status(server, task, "done")


class AgentRunner:
    """Agent 任务的线程池和按（聊天，发起人）排队的队列。"""

    def __init__(self, server: "ChatServer") -> None:
        self._server = server
        self._pool = ThreadPoolExecutor(
            max_workers=POOL_SIZE, thread_name_prefix="agent"
        )
        self._lock = threading.Lock()
        self._busy: set[tuple[int, str]] = set()
        self._pending: dict[tuple[int, str], list[AgentTask]] = {}
        self._stopped = False

    def submit_if_trigger(self, group_id: int, initiator: str, text: str) -> bool:
        """一条 SEND 文本若触发 Agent，就排入任务队列。返回是否触发。"""
        if not is_agent_trigger(text):
            return False
        task = AgentTask(
            group_id=group_id, initiator=initiator, prompt=task_prompt(text)
        )
        key = (group_id, initiator)
        with self._lock:
            if self._stopped:
                return True
            if key in self._busy:
                self._pending.setdefault(key, []).append(task)
                return True
            self._busy.add(key)
        log(f"Agent 任务 {task.task_id} 开始：群 {group_id}，发起人 {initiator}")
        self._dispatch(task)
        return True

    def shutdown(self) -> None:
        """服务器关闭时停止接收新任务；正在执行的任务可能以数据层已关闭
        告终，_run 会把它记成日志，不会让进程带着未处理异常退出。"""
        with self._lock:
            self._stopped = True
            self._pending.clear()
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _dispatch(self, task: AgentTask) -> None:
        try:
            self._pool.submit(self._run, task)
        except RuntimeError:
            pass  # 服务器正在关闭，任务作废

    def _run(self, task: AgentTask) -> None:
        try:
            self._execute(task)
        except Exception as exc:  # noqa: BLE001 线程边界：任何错误都不许带出线程
            log(f"Agent 任务 {task.task_id} 异常结束：{exc}")
        nxt = self._finish(task)
        if nxt is not None:
            log(f"Agent 任务 {nxt.task_id} 开始（排队接续）：发起人 {nxt.initiator}")
            self._dispatch(nxt)

    def _finish(self, task: AgentTask) -> AgentTask | None:
        """任务收尾：同一个发起人的下一个排队任务出队，没有就释放占位。"""
        key = (task.group_id, task.initiator)
        with self._lock:
            queue = self._pending.get(key)
            nxt = queue.pop(0) if queue else None
            if nxt is None:
                self._pending.pop(key, None)
                self._busy.discard(key)
        return nxt

    def _execute(self, task: AgentTask) -> None:
        run_agent_task(self._server, task)
