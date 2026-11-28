"""分发模块：按消息类型调用处理逻辑。

每个处理函数收到 (server, conn, msg)，成功发 ACK，失败发 ERROR（带
code 和给用户看的中文 msg）。请求里的 ref 原样带回。
"""

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from server.store import StoreError

if TYPE_CHECKING:
    from server.app import ChatServer
    from server.connection import Connection

MAX_USERNAME_LEN = 20
MAX_GROUP_NAME_LEN = 30
MAX_MESSAGE_LEN = 2000
MAX_KEYWORD_LEN = 50
DEFAULT_HISTORY_LIMIT = 50
MAX_HISTORY_LIMIT = 100
MAX_HISTORY_BATCH_BYTES = 512 * 1024
DEFAULT_SEARCH_LIMIT = 50
MAX_SEARCH_LIMIT = 100

KICK_REASON = "账号在别处登录，当前连接已断开。请重新登录。"
AGENT_NAME = "Agent"

# SQLite 整数的取值范围。请求里的编号字段超出这个范围时，绑定参数会抛
# OverflowError（不属于 sqlite3.Error），读线程会带着未处理异常死掉，
# 所以在入口处先把超范围的值拒成 INVALID_INPUT。
SQLITE_INT_MIN = -(2**63)
SQLITE_INT_MAX = 2**63 - 1


def message_frame(group_id: int, msg: dict[str, Any]) -> dict[str, Any]:
    """把一条数据库消息包成 MSG 帧，投递和拉记录共用同样的字段。"""
    frame: dict[str, Any] = {"type": "MSG", "group_id": group_id}
    frame.update(msg)
    return frame


def deliver_message(server: "ChatServer", group_id: int, saved: dict[str, Any]) -> None:
    """把刚存库的一条消息投递给全部在线成员，聊天列表随之更新。

    建群、进群、拉人、发消息、Agent 回复都用这一个入口；投递名单不是
    全体成员的变体（例如退群只发给留下的人）单独写，不在这里。
    带引用的回复按被引用消息此刻的状态补全引用字段，且只对看得到被
    引用消息的成员带（编号不大于他的加入位置就收不到，对他来说这是
    一条普通消息）。
    """
    members = server.store.member_names(group_id)
    quote_id = saved.get("quote_msg_id")
    if quote_id is None:
        server.deliver_to_users(members, message_frame(group_id, saved))
    else:
        # 带引用的回复逐个成员发：引用字段按被引用消息此刻的状态取，
        # 只给看得到那条消息的成员；看不到的成员收到不带引用的普通消息
        payload = server.store.quote_payload(group_id, quote_id)
        plain = {key: value for key, value in saved.items() if key != "quote_msg_id"}
        join_afters = server.store.member_join_afters(group_id)
        for member in members:
            frame = message_frame(group_id, plain)
            if payload is not None and quote_id > join_afters.get(member, 0):
                frame.update(payload)
            server.deliver_to_users([member], frame)
    server.push_chats(members)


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
            "chats": server.chat_list_for(username),
        }
    )
    server.broadcast_users()
    # 登录时的聊天列表也以 GROUPS 推送一份，断线重连后的页面靠它恢复
    server.push_chats([username])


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
    online = server.online_names()
    users = [
        {"username": name, "online": name in online}
        for name in server.store.all_usernames()
    ]
    conn.send_frame({"type": "ACK", "ref": ref, "online": online, "users": users})


def _handle_create_group(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    creator = conn.username
    assert creator is not None
    name = msg.get("name")
    members = msg.get("members")
    if not isinstance(name, str) or not 1 <= len(name) <= MAX_GROUP_NAME_LEN:
        conn.send_error("INVALID_INPUT", "群聊名称长度需在 1 到 30 个字符之间。", ref)
        return
    if (
        not isinstance(members, list)
        or not all(isinstance(member, str) for member in members)
        or len(members) < 2
    ):
        conn.send_error("INVALID_INPUT", "建群至少需要选择 2 名其他用户。", ref)
        return
    # 成员按勾选名单取，去掉重复和自己之后仍要至少两个人
    others = [
        member
        for member in dict.fromkeys(members)
        if isinstance(member, str) and member != creator
    ]
    if len(others) < 2:
        conn.send_error("INVALID_INPUT", "建群至少需要选择 2 名其他用户。", ref)
        return
    try:
        group_id = server.store.create_group(name, [creator, *others])
        notice = server.store.post_message(
            group_id, "", "notice", f"{creator} 创建了群聊「{name}」"
        )
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    conn.send_frame({"type": "ACK", "ref": ref, "group_id": group_id, "name": name})
    # 群一建出来消息就投给全部成员，聊天列表里也随之出现
    deliver_message(server, group_id, notice)


def _handle_open_private(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    """打开（没有就创建）和某人的私聊。

    创建私聊不产生任何消息，也什么都不推送：聊天列表只包含至少有一条
    消息的聊天，第一条消息发出后它才随 SEND 后的 GROUPS 出现在双方列表里。
    """
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    requester = conn.username
    assert requester is not None
    username = msg.get("username")
    if not isinstance(username, str) or not 1 <= len(username) <= MAX_USERNAME_LEN:
        conn.send_error("INVALID_INPUT", "用户名长度需在 1 到 20 个字符之间。", ref)
        return
    if username == requester:
        conn.send_error("INVALID_INPUT", "不能和自己私聊。", ref)
        return
    if username.lower() == AGENT_NAME.lower():
        conn.send_error("INVALID_INPUT", "不能和 Agent 私聊。", ref)
        return
    try:
        group_id, _created = server.store.open_private(requester, username)
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    conn.send_frame(
        {
            "type": "ACK",
            "ref": ref,
            "group_id": group_id,
            "name": username,
            "is_private": True,
        }
    )


def _handle_add_members(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    """拉人：把勾选的用户加进群，发系统提示并推 GROUPS。

    拒绝时（非成员、群或用户不存在、私聊、所选用户都已在群里）什么
    都不变。成功后系统提示“某某 邀请 甲、乙 加入了群聊”发给包括新
    成员在内的全部在线成员，被拉进来的人随 GROUPS 立刻看到这个群。
    """
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    requester = conn.username
    assert requester is not None
    group_id = _int_or_none(msg.get("group_id"))
    members = msg.get("members")
    if group_id is None:
        conn.send_error("INVALID_INPUT", "群聊编号不正确。", ref)
        return
    if (
        not isinstance(members, list)
        or not members
        or not all(isinstance(member, str) for member in members)
    ):
        conn.send_error("INVALID_INPUT", "请至少选择一名用户。", ref)
        return
    try:
        added = server.store.add_members(group_id, requester, members)
        notice = server.store.post_message(
            group_id, "", "notice", f"{requester} 邀请 {'、'.join(added)} 加入了群聊"
        )
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    conn.send_frame({"type": "ACK", "ref": ref, "group_id": group_id})
    deliver_message(server, group_id, notice)


def _handle_join_group(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    """进群：请求者把自己加进一个非私聊群，发系统提示并推 GROUPS。

    系统提示“某某 加入了群聊”发给包括新成员在内的全部在线成员；
    新成员从进群那一刻起才能看到消息，进群前的记录对他不可见。
    拒绝时（群不存在或已无成员、私聊、已是成员）什么都没变。
    """
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    username = conn.username
    assert username is not None
    group_id = _int_or_none(msg.get("group_id"))
    if group_id is None:
        conn.send_error("INVALID_INPUT", "群聊编号不正确。", ref)
        return
    try:
        name = server.store.join_group(group_id, username)
        notice = server.store.post_message(
            group_id, "", "notice", f"{username} 加入了群聊"
        )
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    conn.send_frame({"type": "ACK", "ref": ref, "group_id": group_id, "name": name})
    deliver_message(server, group_id, notice)


def _handle_leave_group(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    """退群：删掉发起人的成员行，发系统提示给留下的人。

    退群的人不再收到这个群的消息，系统提示也只发给留下的在线成员；
    他的聊天列表靠紧随其后的 GROUPS 推送把群去掉。
    """
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    username = conn.username
    assert username is not None
    group_id = _int_or_none(msg.get("group_id"))
    if group_id is None:
        conn.send_error("INVALID_INPUT", "群聊编号不正确。", ref)
        return
    try:
        server.store.leave_group(group_id, username)
        name = server.store.group_info(group_id)
        assert name is not None  # 群行不会被删除，退群后仍在
        notice = server.store.post_message(
            group_id, "", "notice", f"{username} 退出了群聊"
        )
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    conn.send_frame(
        {"type": "ACK", "ref": ref, "group_id": group_id, "name": name["name"]}
    )
    remaining = server.store.member_names(group_id)
    server.deliver_to_users(remaining, message_frame(group_id, notice))
    server.push_chats([*remaining, username])


def _handle_send(server: "ChatServer", conn: "Connection", msg: dict[str, Any]) -> None:
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    sender = conn.username
    assert sender is not None
    group_id = msg.get("group_id")
    text = msg.get("text")
    if (
        not isinstance(group_id, int)
        or isinstance(group_id, bool)
        or not SQLITE_INT_MIN <= group_id <= SQLITE_INT_MAX
    ):
        conn.send_error("INVALID_INPUT", "群聊编号不正确。", ref)
        return
    if not isinstance(text, str) or not 1 <= len(text) <= MAX_MESSAGE_LEN:
        conn.send_error("INVALID_INPUT", "消息长度需在 1 到 2000 个字符之间。", ref)
        return
    # 引用回复的被回复消息编号可以不带；带了就必须是范围内的整数
    quote_msg_id = msg.get("quote_msg_id")
    if quote_msg_id is not None and not (
        isinstance(quote_msg_id, int)
        and not isinstance(quote_msg_id, bool)
        and SQLITE_INT_MIN <= quote_msg_id <= SQLITE_INT_MAX
    ):
        conn.send_error("INVALID_INPUT", "回复的消息编号不正确。", ref)
        return
    try:
        server.store.assert_group_member(group_id, sender)
        saved = server.store.post_message(
            group_id, sender, "text", text, quote_msg_id=quote_msg_id
        )
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    conn.send_frame(
        {"type": "ACK", "ref": ref, "msg_id": saved["msg_id"], "ts": saved["ts"]}
    )
    deliver_message(server, group_id, saved)
    # @Agent 开头的消息照常投递和保存，另外发起一个 Agent 任务
    server.agent.submit_if_trigger(group_id, sender, text)


def _handle_recall(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    username = conn.username
    assert username is not None
    group_id = _int_or_none(msg.get("group_id"))
    msg_id = _int_or_none(msg.get("msg_id"))
    if group_id is None or msg_id is None:
        conn.send_error("INVALID_INPUT", "群聊编号或消息编号不正确。", ref)
        return
    try:
        recalled = server.store.recall_message(
            group_id, msg_id, username, server.config.recall_window
        )
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    conn.send_frame({"type": "ACK", "ref": ref, "msg_id": msg_id})
    members = server.store.member_names(group_id)
    # 撤回通知先走，聊天列表（预览变了）紧随其后
    server.deliver_to_users(
        members,
        {
            "type": "RECALLED",
            "group_id": group_id,
            "msg_id": recalled["msg_id"],
            "by": username,
        },
    )
    server.push_chats(members)


def _int_or_none(value: Any) -> int | None:
    """把请求里的编号字段转成 int；缺失、布尔、类型不对或超出 SQLite
    整数范围时返回 None（超范围的值直通绑定参数会抛 OverflowError）。"""
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and SQLITE_INT_MIN <= value <= SQLITE_INT_MAX
    ):
        return value
    return None


def _handle_mark_read(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    """客户端确认已读：把已读位置推进到它已经显示出来的最新一条消息。

    服务器只记录客户端上报的编号，从不替用户把没显示过的消息标成
    已读；位置只前进不后退。位置真的变化时，向这个成员自己推送
    GROUPS（只有他的未读数和已读位置变了）。
    """
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    username = conn.username
    assert username is not None
    group_id = _int_or_none(msg.get("group_id"))
    up_to = _int_or_none(msg.get("up_to"))
    if group_id is None or up_to is None or up_to < 0:
        conn.send_error("INVALID_INPUT", "群聊编号或已读位置不正确。", ref)
        return
    try:
        changed = server.store.mark_read(group_id, username, up_to)
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    conn.send_frame(
        {
            "type": "ACK",
            "ref": ref,
            "group_id": group_id,
            "last_read_msg_id": server.store.last_read_msg_id(group_id, username),
        }
    )
    if changed:
        server.push_chats([username])


def _handle_get_history(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    username = conn.username
    assert username is not None
    group_id = _int_or_none(msg.get("group_id"))
    if group_id is None:
        conn.send_error("INVALID_INPUT", "群聊编号不正确。", ref)
        return
    limit = _int_or_none(msg.get("limit"))
    if limit is None or limit <= 0:
        limit = DEFAULT_HISTORY_LIMIT
    limit = min(limit, MAX_HISTORY_LIMIT)
    try:
        rows = server.store.history(
            group_id,
            username,
            _int_or_none(msg.get("after")),
            _int_or_none(msg.get("before")),
            limit,
        )
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    # 一批正文不超过 512 KiB：装不下的留给下一次请求
    batch: list[dict[str, Any]] = []
    total = 2  # JSON 列表的括号
    for row in rows:
        size = len(json.dumps(row, ensure_ascii=False).encode("utf-8")) + 1
        if batch and total + size > MAX_HISTORY_BATCH_BYTES:
            break
        batch.append(row)
        total += size
    conn.send_frame({"type": "ACK", "ref": ref, "messages": batch})


def _handle_search(
    server: "ChatServer", conn: "Connection", msg: dict[str, Any]
) -> None:
    ref = msg.get("ref")
    if not _require_login(conn, ref):
        return
    username = conn.username
    assert username is not None
    scope = msg.get("scope")
    if scope not in ("chat", "global"):
        conn.send_error("INVALID_INPUT", "搜索范围不正确。", ref)
        return
    keyword = msg.get("keyword")
    if not isinstance(keyword, str) or not keyword:
        conn.send_error("INVALID_INPUT", "请输入搜索关键词。", ref)
        return
    if len(keyword) > MAX_KEYWORD_LEN:
        conn.send_error("INVALID_INPUT", "搜索关键词最长 50 个字符。", ref)
        return
    limit = _int_or_none(msg.get("limit"))
    if limit is None or limit <= 0:
        limit = DEFAULT_SEARCH_LIMIT
    limit = min(limit, MAX_SEARCH_LIMIT)
    try:
        if scope == "chat":
            group_id = _int_or_none(msg.get("group_id"))
            if group_id is None:
                conn.send_error("INVALID_INPUT", "群聊编号不正确。", ref)
                return
            messages = server.store.search_messages(group_id, username, keyword, limit)
            # groups/users 属于全局搜索的应答字段，聊天内搜索恒为空
            conn.send_frame(
                {
                    "type": "SEARCH_RESULT",
                    "ref": ref,
                    "messages": messages,
                    "groups": [],
                    "users": [],
                }
            )
            return
        result = server.store.search_global(username, keyword, limit)
    except StoreError as exc:
        conn.send_error(exc.code, exc.msg, ref)
        return
    # 在线状态服务器说了算：用户段每人带一个 online 标记
    online = set(server.online_names())
    result["users"] = [
        {"username": user["username"], "online": user["username"] in online}
        for user in result["users"]
    ]
    conn.send_frame({"type": "SEARCH_RESULT", "ref": ref, **result})


_HANDLERS: dict[str, Callable[["ChatServer", "Connection", dict[str, Any]], None]] = {
    "REGISTER": _handle_register,
    "LOGIN": _handle_login,
    "LOGOUT": _handle_logout,
    "PING": _handle_ping,
    "LIST_USERS": _handle_list_users,
    "CREATE_GROUP": _handle_create_group,
    "OPEN_PRIVATE": _handle_open_private,
    "MARK_READ": _handle_mark_read,
    "JOIN_GROUP": _handle_join_group,
    "ADD_MEMBERS": _handle_add_members,
    "LEAVE_GROUP": _handle_leave_group,
    "SEND": _handle_send,
    "RECALL": _handle_recall,
    "SEARCH": _handle_search,
    "GET_HISTORY": _handle_get_history,
}
