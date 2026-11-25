"""分发模块：按消息类型调用处理逻辑。

每个处理函数收到 (server, conn, msg)，成功发 ACK，失败发 ERROR（带
code 和给用户看的中文 msg）。请求里的 ref 原样带回。
"""

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from server.store import StoreError

if TYPE_CHECKING:
    from server.app import ChatServer
    from server.connection import Connection

MAX_USERNAME_LEN = 20

KICK_REASON = "账号在别处登录，当前连接已断开。请重新登录。"


def dispatch_message(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    msg_type = msg.get("type")
    handler = _HANDLERS.get(msg_type) if isinstance(msg_type, str) else None
    if handler is None:
        conn.send_error("UNKNOWN_TYPE", "不支持的消息类型。", msg.get("ref"))
        return
    handler(server, conn, msg)


def _check_account_fields(
    conn: "Connection", msg: dict[str, Any]
) -> tuple[str, str] | None:
    """校验 username 和 password 两个字段，不合法就发 ERROR 并返回 None。"""
    username = msg.get("username")
    password = msg.get("password")
    ref = msg.get("ref")
    if not isinstance(username, str) or not 1 <= len(username) <= MAX_USERNAME_LEN:
        conn.send_error("INVALID_INPUT", "用户名长度需在 1 到 20 个字符之间。", ref)
        return None
    if not isinstance(password, str) or not password:
        conn.send_error("INVALID_INPUT", "请输入密码。", ref)
        return None
    return username, password


def _handle_register(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    ref = msg.get("ref")
    fields = _check_account_fields(conn, msg)
    if fields is None:
        return
    username, password = fields
    try:
        server.store.register(username, password)
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    conn.send_frame({"type": "ACK", "ref": ref})


def _handle_login(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    ref = msg.get("ref")
    fields = _check_account_fields(conn, msg)
    if fields is None:
        return
    username, password = fields
    try:
        server.store.verify_login(username, password)
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    old = server.register_online(username, conn)
    conn.username = username
    if old is not None and old is not conn:
        old.kicked = True
        old.send_frame({"type": "KICKED", "reason": KICK_REASON})
        old.close()
    conn.send_frame(
        {
            "type": "ACK",
            "ref": ref,
            "user": {"username": username},
            "online": server.online_names(),
            "chats": [],
        }
    )
    server.broadcast_users()


def _handle_logout(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    conn.logout_requested = True
    conn.send_frame({"type": "ACK", "ref": msg.get("ref")})
    conn.close()


def _handle_ping(server: "ChatServer", conn: "Connection", msg: dict[str, Any]) -> None:
    reply: dict[str, Any] = {"type": "PONG", "t": msg.get("t")}
    if msg.get("ref") is not None:
        reply["ref"] = msg["ref"]
    conn.send_frame(reply)


def _require_login(conn: "Connection", ref: Any) -> bool:
    """需要登录的请求先过这里；未登录就发 ERROR 并返回 False。"""
    if conn.username is None:
        conn.send_error("NOT_LOGGED_IN", "请先登录。", ref)
        return False
    return True


def _handle_list_users(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    conn.send_frame({"type": "ACK", "ref": ref, "online": server.online_names()})


_HANDLERS: dict[str, Callable[["ChatServer", "Connection", dict[str, Any]], None]] = {
    "REGISTER": _handle_register,
    "LOGIN": _handle_login,
    "LOGOUT": _handle_logout,
    "PING": _handle_ping,
    "LIST_USERS": _handle_list_users,
}
