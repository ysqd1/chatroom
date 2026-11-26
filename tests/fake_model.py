"""测试用的假模型服务：OpenAI 兼容的 chat completions 接口，按脚本应答。

脚本是一串应答，服务器每请求一次就按顺序取一个；脚本用完后一律返回
一条普通文字。每个收到的请求都记录下来，测试据此断言服务器真的执行了
工具调用（回传的 tool 结果里能看到聊天记录）。base_url 指向它就等于
把模型接上了，没有给产品代码增加新的缝隙。
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

SCRIPT_EXHAUSTED_TEXT = "（假模型脚本已用完，这条是兜底回复）"


def tool_call_response(
    name: str, args: dict[str, Any], call_id: str = "call_1"
) -> dict[str, Any]:
    """构造一次工具调用应答：choices[0].message.tool_calls。"""
    return {
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }


def text_response(content: str) -> dict[str, Any]:
    """构造一次最终文字应答：不再调工具。"""
    return {
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": content,
                    "tool_calls": None,
                },
                "finish_reason": "stop",
            }
        ]
    }


class FakeModel:
    """本地起一个假模型服务。delay 模拟模型耗时；fail_status 非零时前
    fail_times 个请求按这个 HTTP 状态码报错（测重试和降级提示）。"""

    def __init__(
        self,
        script: list[dict[str, Any]] | None = None,
        delay: float = 0.0,
        fail_status: int = 0,
        fail_times: int = 0,
    ) -> None:
        self.script = list(script or [])
        self.delay = delay
        self.fail_status = fail_status
        self.fail_times = fail_times
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def start(self) -> None:
        model = self
        script_index = 0

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass  # 测试期间不打控制台日志

            def do_POST(self) -> None:
                nonlocal script_index
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                with model._lock:
                    model.requests.append(body)
                    index = script_index
                    script_index += 1
                if model.delay:
                    time.sleep(model.delay)
                if model.fail_status and index < model.fail_times:
                    self.send_response(model.fail_status)
                    self.end_headers()
                    return
                if index < len(model.script):
                    payload = model.script[index]
                else:
                    payload = text_response(SCRIPT_EXHAUSTED_TEXT)
                data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(
            target=self._server.serve_forever, name="fake-model", daemon=True
        ).start()

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def request_count(self) -> int:
        with self._lock:
            return len(self.requests)
