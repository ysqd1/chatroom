"""模型模块：调用 OpenAI 兼容的 chat completions 接口。

base_url、api_key、model 都来自配置；请求里关闭思考模式；单次请求超时
用配置里的 model_timeout（默认 60 秒）。网络错误、超时、接口报错时重试
一次，仍然失败抛 ModelError，由 Agent 任务降级成系统提示。
"""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from server.config import Config

# 失败重试一次：第一次失败后再试，两次都失败才算失败
MAX_ATTEMPTS = 2


class ModelError(Exception):
    """模型请求最终失败（已重试过一次）。"""


@dataclass
class ToolCallRequest:
    """模型要求的一次工具调用。"""

    call_id: str
    name: str
    args: dict[str, Any]


@dataclass
class ModelReply:
    """模型的一次应答：可能带工具调用，也可能带最终文字。"""

    content: str | None = None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)


def completions_url(base_url: str) -> str:
    return base_url.rstrip("/") + "/chat/completions"


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """工具参数按 JSON 解析；缺失或解析失败按没有参数处理。"""
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def parse_reply(payload: dict[str, Any]) -> ModelReply:
    """从 OpenAI 兼容的应答里取出文字和工具调用。"""
    choice = payload["choices"][0]
    message = choice.get("message") or {}
    content = message.get("content")
    calls: list[ToolCallRequest] = []
    for item in message.get("tool_calls") or []:
        function = item.get("function") or {}
        calls.append(
            ToolCallRequest(
                call_id=str(item.get("id") or ""),
                name=str(function.get("name") or ""),
                args=_parse_arguments(function.get("arguments")),
            )
        )
    return ModelReply(
        content=content if isinstance(content, str) else None,
        tool_calls=calls,
    )


def call_model(
    config: "Config", messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> ModelReply:
    """请求一次模型。失败（网络错误、超时、接口报错）重试一次。"""
    if not config.base_url:
        raise ModelError("没有配置模型服务")
    body: dict[str, Any] = {
        "model": config.model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "stream": False,
        # 关闭思考模式：一次完整任务大约 5 秒，不关要 12 秒
        "thinking": {"type": "disabled"},
    }
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = "Bearer " + config.api_key
    last_error: Exception | None = None
    for _attempt in range(MAX_ATTEMPTS):
        request = urllib.request.Request(
            completions_url(config.base_url), data=data, headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=config.model_timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            return parse_reply(payload)
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            json.JSONDecodeError,
            KeyError,
            IndexError,
            TypeError,
        ) as exc:
            last_error = exc
    raise ModelError(f"模型请求失败：{last_error}") from last_error
