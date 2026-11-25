"""本地网桥：只监听本机回环地址的小型网页服务。

- 静态页面：把 web/ 目录下的文件发给浏览器。
- 请求接口 POST /api/request：把网页的请求按 ref 转成帧发给服务器，
  等对应的 ACK 或 ERROR 再返回。
- 事件流 GET /api/events（SSE）：把服务器推送的帧和连接状态变化实时推给网页。
"""

import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from client.core import ChatClient

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}

SSE_KEEPALIVE_SECONDS = 15.0


class _SseClient:
    def __init__(self) -> None:
        self.events: queue.Queue[dict[str, Any] | None] = queue.Queue()

    def publish(self, event: dict[str, Any]) -> None:
        self.events.put(event)

    def close(self) -> None:
        self.events.put(None)


class Bridge:
    def __init__(self, core: ChatClient, web_dir: Path = WEB_DIR) -> None:
        self.core = core
        self.web_dir = web_dir
        core.on_push = self._on_push
        core.on_state = self._on_state
        self._clients: set[_SseClient] = set()
        self._clients_lock = threading.Lock()
        self._last_state: dict[str, Any] = {
            "type": "CONN",
            "connected": False,
            "addr": "",
        }
        # 最近一次 GROUPS 推送：页面刷新后新的事件流订阅者靠它恢复聊天列表
        self._last_chats: dict[str, Any] | None = None
        self._server = _BridgeHTTPServer(("127.0.0.1", 0), _Handler)
        # 网桥实例挂在服务器对象上，而不是处理类上：同一个进程里起多个
        # 网桥时（例如测试），请求各自找到自己的网桥，不会串到别家。
        self._server.bridge = self
        self.port = int(self._server.server_address[1])

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def serve_forever(self) -> None:
        self._server.serve_forever()

    def shutdown(self) -> None:
        with self._clients_lock:
            clients = list(self._clients)
        for client in clients:
            client.close()
        self._server.shutdown()
        self._server.server_close()

    # --- 事件 ---

    def _on_push(self, frame: dict[str, Any]) -> None:
        self.publish(frame)

    def _on_state(self, connected: bool) -> None:
        addr = ""
        if connected:
            addr = f"{self.core.host}:{self.core.port}"
        self.publish({"type": "CONN", "connected": connected, "addr": addr})

    def publish(self, event: dict[str, Any]) -> None:
        if event.get("type") == "CONN":
            self._last_state = event
        elif event.get("type") == "GROUPS":
            self._last_chats = event
        with self._clients_lock:
            clients = list(self._clients)
        for client in clients:
            client.publish(event)

    def register(self, client: _SseClient) -> None:
        client.publish(dict(self._last_state))
        if self._last_chats is not None:
            client.publish(dict(self._last_chats))
        with self._clients_lock:
            self._clients.add(client)

    def unregister(self, client: _SseClient) -> None:
        with self._clients_lock:
            self._clients.discard(client)


class _BridgeHTTPServer(ThreadingHTTPServer):
    """带网桥引用的 HTTP 服务器，处理器经 self.server.bridge 找到自己的网桥。"""

    bridge: "Bridge"


class _Handler(BaseHTTPRequestHandler):
    server: _BridgeHTTPServer

    def log_message(self, format: str, *args: Any) -> None:
        pass

    # --- 路由 ---

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/events":
            self._serve_events()
            return
        if path == "/api/state":
            self._send_json(
                {
                    "connected": self.server.bridge.core.connected,
                    "username": self.server.bridge.core.username,
                    "addr": f"{self.server.bridge.core.host}:{self.server.bridge.core.port}",
                }
            )
            return
        self._serve_static(path)

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/request":
            self._serve_request()
            return
        if path == "/api/logout":
            self.server.bridge.core.logout()
            self._send_json({"ok": True})
            return
        if path == "/api/reconnect":
            # 断线横幅上的“恢复连接”：让客户端核心立即重试一次
            self.server.bridge.core.request_reconnect()
            self._send_json({"ok": True})
            return
        self._send_json(
            {"ok": False, "code": "NOT_FOUND", "msg": "未知接口。"}, status=404
        )

    # --- 静态文件 ---

    def _serve_static(self, path: str) -> None:
        if path in ("", "/"):
            path = "/index.html"
        candidate = (self.server.bridge.web_dir / path.lstrip("/")).resolve()
        web_root = self.server.bridge.web_dir.resolve()
        if not candidate.is_file() or web_root not in candidate.parents:
            self._send_json(
                {"ok": False, "code": "NOT_FOUND", "msg": "页面不存在。"}, status=404
            )
            return
        content_type = CONTENT_TYPES.get(candidate.suffix, "application/octet-stream")
        body = candidate.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # --- 请求接口 ---

    def _serve_request(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise TypeError("请求必须是 JSON 对象")
        except (ValueError, TypeError, UnicodeDecodeError):
            self._send_json(
                {"ok": False, "code": "BAD_REQUEST", "msg": "请求格式不正确。"}
            )
            return
        msg_type = payload.pop("type", None)
        if not isinstance(msg_type, str):
            self._send_json(
                {"ok": False, "code": "BAD_REQUEST", "msg": "缺少 type 字段。"}
            )
            return
        result = self.server.bridge.core.request(msg_type, payload)
        if msg_type == "LOGIN" and result.get("ok"):
            data = result.get("data", {})
            username = data.get("user", {}).get("username")
            password = payload.get("password")
            if isinstance(username, str) and isinstance(password, str):
                self.server.bridge.core.note_login_success(username, password)
        self._send_json(result)

    # --- 事件流 ---

    def _serve_events(self) -> None:
        client = _SseClient()
        self.server.bridge.register(client)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        try:
            while True:
                try:
                    event = client.events.get(timeout=SSE_KEEPALIVE_SECONDS)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                if event is None:
                    break
                data = json.dumps(event, ensure_ascii=False)
                self.wfile.write(f"data: {data}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.bridge.unregister(client)

    # --- 应答 ---

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
