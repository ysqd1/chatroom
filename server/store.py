"""数据模块：SQLite 读写，全部访问都在一把锁后面。

密码用 PBKDF2-HMAC-SHA256 加每个用户各自的随机盐存储，库里没有明文密码。
Agent 也占一行，标记为不可登录，这样用户名 Agent 永远不会被占用。
"""

import hashlib
import hmac
import json
import os
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

AGENT_NAME = "Agent"
PBKDF2_ITERATIONS = 100_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL,
    is_agent INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS groups (
    group_id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    is_private INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS members (
    group_id INTEGER NOT NULL REFERENCES groups(group_id),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    joined_at TEXT NOT NULL,
    last_read_msg_id INTEGER NOT NULL DEFAULT 0,
    join_after_msg_id INTEGER NOT NULL DEFAULT 0,
    UNIQUE(group_id, user_id)
);
CREATE TABLE IF NOT EXISTS messages (
    msg_id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL REFERENCES groups(group_id),
    sender TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    ts TEXT NOT NULL,
    recalled INTEGER NOT NULL DEFAULT 0,
    reply_to TEXT,
    quote_msg_id INTEGER,
    tool_trace TEXT
);
"""


class StoreError(Exception):
    """数据层的业务错误，code 和 msg 会原样进入 ERROR 帧。"""

    code = "STORE_ERROR"
    msg = "存储错误。"


class UsernameTakenError(StoreError):
    code = "USERNAME_TAKEN"
    msg = "用户名已被占用，请换一个名字。"


class UsernameReservedError(StoreError):
    code = "USERNAME_RESERVED"
    msg = "用户名不能为 Agent，请更换用户名。"


class LoginFailedError(StoreError):
    code = "LOGIN_FAILED"
    msg = "用户名不存在或密码错误。"


class UserNotFoundError(StoreError):
    code = "USER_NOT_FOUND"

    def __init__(self, username: str) -> None:
        self.msg = f"用户「{username}」不存在。"
        super().__init__(self.msg)


class GroupNotFoundError(StoreError):
    code = "GROUP_NOT_FOUND"
    msg = "群聊不存在。"


class NotMemberError(StoreError):
    code = "NOT_MEMBER"
    msg = "你不是这个群聊的成员。"


class PrivateGroupError(StoreError):
    """私聊的人数固定：不能拉人，也不能退群。"""

    code = "PRIVATE_GROUP"

    def __init__(self, action: str) -> None:
        self.msg = f"私聊固定为两名成员，不能{action}。"
        super().__init__(self.msg)


class MembersAllInsideError(StoreError):
    code = "ALL_INSIDE_GROUP"
    msg = "所选用户均已在群内。"


class MessageNotFoundError(StoreError):
    code = "MSG_NOT_FOUND"
    msg = "消息不存在。"


class NotSenderError(StoreError):
    code = "NOT_MESSAGE_SENDER"
    msg = "只能撤回自己发送的消息。"


class AlreadyMemberError(StoreError):
    code = "ALREADY_MEMBER"
    msg = "你已经是这个群聊的成员。"


class AlreadyRecalledError(StoreError):
    code = "ALREADY_RECALLED"
    msg = "这条消息已经撤回过了。"


class QuoteNotFoundError(StoreError):
    """引用回复的被引用消息不满足校验，这条回复不保存也不投递。"""

    code = "MSG_NOT_FOUND"
    msg = "要回复的消息不存在或已被撤回。"


class RecallExpiredError(StoreError):
    code = "RECALL_EXPIRED"
    msg = "消息已发出超过 2 分钟，无法撤回。"


def _hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )


def _ascii_lower(text: str) -> str:
    """只折叠英文字母的大小写（spec 只要求英文不区分大小写），其余原样保留。"""
    return "".join(chr(ord(char) + 32) if "A" <= char <= "Z" else char for char in text)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


QUOTE_SUMMARY_LEN = 200


def _quote_summary(text: str) -> str:
    """引用里的内容摘要：前 200 个字符，超出截断加省略号；换行原样保留。"""
    if len(text) <= QUOTE_SUMMARY_LEN:
        return text
    return text[:QUOTE_SUMMARY_LEN] + "…"


class Store:
    def __init__(self, db_path: str) -> None:
        parent = Path(db_path).parent
        if str(parent):
            parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.execute(
                "INSERT OR IGNORE INTO users(username, password_hash, salt, created_at, is_agent)"
                " VALUES(?, '', '', ?, 1)",
                (AGENT_NAME, _now()),
            )
            self._conn.commit()

    def _migrate(self) -> None:
        """给旧库补上后来新增的列；新库建表时就带全了。"""
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(members)")}
        if "join_after_msg_id" not in columns:
            self._conn.execute(
                "ALTER TABLE members"
                " ADD COLUMN join_after_msg_id INTEGER NOT NULL DEFAULT 0"
            )
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(messages)")}
        if "quote_msg_id" not in columns:
            self._conn.execute("ALTER TABLE messages ADD COLUMN quote_msg_id INTEGER")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def register(self, username: str, password: str) -> None:
        """注册一个用户。重名或用了 Agent 这个名字都会抛 StoreError。"""
        if username.lower() == AGENT_NAME.lower():
            raise UsernameReservedError()
        salt = os.urandom(16)
        digest = _hash_password(password, salt)
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO users(username, password_hash, salt, created_at, is_agent)"
                    " VALUES(?, ?, ?, ?, 0)",
                    (username, digest.hex(), salt.hex(), _now()),
                )
                self._conn.commit()
            except sqlite3.IntegrityError as exc:
                raise UsernameTakenError() from exc

    def verify_login(self, username: str, password: str) -> None:
        """校验用户名和密码。不匹配时抛 LoginFailedError。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT password_hash, salt, is_agent FROM users WHERE username = ?",
                (username,),
            ).fetchone()
        if row is None or row[2]:
            raise LoginFailedError()
        digest = _hash_password(password, bytes.fromhex(row[1]))
        if not hmac.compare_digest(digest.hex(), row[0]):
            raise LoginFailedError()

    # --- 群聊与消息 ---

    def create_group(self, name: str, member_names: list[str]) -> int:
        """建一个群，把列出的用户都加为成员，返回群聊编号。

        用户名不存在的成员抛 UserNotFoundError，一个群都不会建；
        Agent 是每个聊天的虚拟成员，不占成员行，列表里出现时直接跳过。
        """
        with self._lock:
            user_ids: list[int] = []
            for member in dict.fromkeys(member_names):
                row = self._conn.execute(
                    "SELECT user_id, is_agent FROM users WHERE username = ?",
                    (member,),
                ).fetchone()
                if row is None:
                    raise UserNotFoundError(member)
                if not row[1]:
                    user_ids.append(int(row[0]))
            now = _now()
            cursor = self._conn.execute(
                "INSERT INTO groups(name, is_private, created_at) VALUES(?, 0, ?)",
                (name, now),
            )
            lastrowid = cursor.lastrowid
            assert lastrowid is not None
            group_id = int(lastrowid)
            self._conn.executemany(
                "INSERT INTO members(group_id, user_id, joined_at, last_read_msg_id)"
                " VALUES(?, ?, ?, 0)",
                [(group_id, user_id, now) for user_id in user_ids],
            )
            self._conn.commit()
            return group_id

    def open_private(self, initiator: str, target: str) -> tuple[int, bool]:
        """找到（没有才创建）两个人的私聊，返回 (群聊编号, 是否新建)。

        私聊固定两名成员，建出来就是 is_private 标记，不产生任何消息。
        目标用户不存在（或名字是 Agent）抛 UserNotFoundError；查找和创建
        在同一把锁里完成，两个人之间永远只有一个私聊。人数缩到两人的普通
        群不是私聊，不会在这里被找到。
        """
        with self._lock:
            target_row = self._conn.execute(
                "SELECT user_id, is_agent FROM users WHERE username = ?", (target,)
            ).fetchone()
            if target_row is None or target_row[1]:
                raise UserNotFoundError(target)
            target_id = int(target_row[0])
            initiator_row = self._conn.execute(
                "SELECT user_id FROM users WHERE username = ?", (initiator,)
            ).fetchone()
            assert initiator_row is not None  # 发请求的人一定已登录
            initiator_id = int(initiator_row[0])
            row = self._conn.execute(
                "SELECT m1.group_id FROM members m1"
                " JOIN members m2 ON m2.group_id = m1.group_id"
                " JOIN groups g ON g.group_id = m1.group_id"
                " WHERE g.is_private = 1 AND m1.user_id = ? AND m2.user_id = ?"
                " ORDER BY m1.group_id LIMIT 1",
                (initiator_id, target_id),
            ).fetchone()
            if row is not None:
                return int(row[0]), False
            now = _now()
            cursor = self._conn.execute(
                "INSERT INTO groups(name, is_private, created_at) VALUES(?, 1, ?)",
                (target, now),
            )
            lastrowid = cursor.lastrowid
            assert lastrowid is not None
            group_id = int(lastrowid)
            self._conn.executemany(
                "INSERT INTO members(group_id, user_id, joined_at, last_read_msg_id)"
                " VALUES(?, ?, ?, 0)",
                [(group_id, initiator_id, now), (group_id, target_id, now)],
            )
            self._conn.commit()
            return group_id, True

    def _require_member_locked(self, group_id: int, username: str) -> bool:
        """锁内校验：群不存在抛 GroupNotFoundError，不是成员抛 NotMemberError。

        返回这个群是否为私聊。和公开的 assert_group_member 相比，它让
        add_members 这类“校验 + 读写”的操作能在同一把锁里完成。
        """
        row = self._conn.execute(
            "SELECT is_private FROM groups WHERE group_id = ?", (group_id,)
        ).fetchone()
        if row is None:
            raise GroupNotFoundError()
        member = self._conn.execute(
            "SELECT 1 FROM members WHERE group_id = ? AND user_id ="
            " (SELECT user_id FROM users WHERE username = ?)",
            (group_id, username),
        ).fetchone()
        if member is None:
            raise NotMemberError()
        return bool(row[0])

    def add_members(self, group_id: int, requester: str, names: list[str]) -> list[str]:
        """把列出的用户拉进群，返回实际新加入的用户名（按传入顺序）。

        群不存在抛 GroupNotFoundError，发起人不是成员抛 NotMemberError，
        私聊抛 PrivateGroupError。用户名不存在的抛 UserNotFoundError，
        一个都不会加；Agent 和已经在群里的跳过；全都已在群里时抛
        MembersAllInsideError。新成员从加入那一刻起才能看到之后的消息：
        成员行记下加入时群里已有的最大消息编号，拉记录按它过滤。
        """
        with self._lock:
            self._require_member_locked(group_id, requester)
            row = self._conn.execute(
                "SELECT is_private FROM groups WHERE group_id = ?", (group_id,)
            ).fetchone()
            assert row is not None
            if row[0]:
                raise PrivateGroupError("拉人")
            added: list[str] = []
            user_ids: list[int] = []
            for name in dict.fromkeys(names):
                user = self._conn.execute(
                    "SELECT user_id, is_agent FROM users WHERE username = ?",
                    (name,),
                ).fetchone()
                if user is None:
                    raise UserNotFoundError(name)
                if user[1]:
                    continue  # Agent 是每个聊天的虚拟成员，不占成员行
                inside = self._conn.execute(
                    "SELECT 1 FROM members WHERE group_id = ? AND user_id = ?",
                    (group_id, user[0]),
                ).fetchone()
                if inside is not None:
                    continue
                added.append(name)
                user_ids.append(int(user[0]))
            if not added:
                raise MembersAllInsideError()
            last = self._conn.execute(
                "SELECT MAX(msg_id) FROM messages WHERE group_id = ?", (group_id,)
            ).fetchone()
            join_after = int(last[0]) if last is not None and last[0] else 0
            now = _now()
            self._conn.executemany(
                "INSERT INTO members(group_id, user_id, joined_at,"
                " last_read_msg_id, join_after_msg_id) VALUES(?, ?, ?, 0, ?)",
                [(group_id, user_id, now, join_after) for user_id in user_ids],
            )
            self._conn.commit()
        return added

    def leave_group(self, group_id: int, username: str) -> None:
        """退群：删掉成员行，成员身份就此结束。

        群不存在抛 GroupNotFoundError，不是成员抛 NotMemberError，
        私聊抛 PrivateGroupError。退群后重新被拉进来，可见记录从
        重进那一刻重新算起。
        """
        with self._lock:
            self._require_member_locked(group_id, username)
            row = self._conn.execute(
                "SELECT is_private FROM groups WHERE group_id = ?", (group_id,)
            ).fetchone()
            assert row is not None
            if row[0]:
                raise PrivateGroupError("退群")
            self._conn.execute(
                "DELETE FROM members WHERE group_id = ? AND user_id ="
                " (SELECT user_id FROM users WHERE username = ?)",
                (group_id, username),
            )
            self._conn.commit()

    def post_message(
        self,
        group_id: int,
        sender: str,
        kind: str,
        text: str,
        reply_to: str | None = None,
        tool_trace: list[dict[str, Any]] | None = None,
        quote_msg_id: int | None = None,
    ) -> dict[str, Any]:
        """把一条消息存进数据库，返回带完整字段的消息。

        reply_to 和 tool_trace 只有 Agent 的最终回复才带：回复给发起人，
        工具调用记录以 JSON 存在这条消息上。quote_msg_id 是引用回复里
        被回复消息的编号，服务器只存编号，不复制它的内容；带编号时先
        校验被引用的消息，任何一条不满足都抛 QuoteNotFoundError，这条
        回复不保存也不投递。
        """
        ts = _now()
        trace_json = (
            json.dumps(tool_trace, ensure_ascii=False)
            if tool_trace is not None
            else None
        )
        with self._lock:
            if quote_msg_id is not None:
                self._check_quote_locked(group_id, sender, quote_msg_id)
            cursor = self._conn.execute(
                "INSERT INTO messages(group_id, sender, kind, text, ts, recalled,"
                " reply_to, quote_msg_id, tool_trace) VALUES(?, ?, ?, ?, ?, 0, ?, ?, ?)",
                (group_id, sender, kind, text, ts, reply_to, quote_msg_id, trace_json),
            )
            lastrowid = cursor.lastrowid
            assert lastrowid is not None
            msg_id = int(lastrowid)
            self._conn.commit()
        saved: dict[str, Any] = {
            "msg_id": msg_id,
            "sender": sender,
            "sender_name": sender,
            "kind": kind,
            "text": text,
            "ts": ts,
            "recalled": False,
        }
        if reply_to is not None:
            saved["reply_to"] = reply_to
        if tool_trace is not None:
            saved["trace"] = tool_trace
        if quote_msg_id is not None:
            saved["quote_msg_id"] = quote_msg_id
        return saved

    def assert_group_member(self, group_id: int, username: str) -> None:
        """群不存在抛 GroupNotFoundError，不是成员抛 NotMemberError。"""
        with self._lock:
            exists = self._conn.execute(
                "SELECT 1 FROM groups WHERE group_id = ?", (group_id,)
            ).fetchone()
            if exists is None:
                raise GroupNotFoundError()
            row = self._conn.execute(
                "SELECT 1 FROM members WHERE group_id = ? AND user_id ="
                " (SELECT user_id FROM users WHERE username = ?)",
                (group_id, username),
            ).fetchone()
        if row is None:
            raise NotMemberError()

    def _member_filter_locked(self, group_id: int, username: str) -> int:
        """锁内校验成员身份，返回可见记录的下界（编号大于它的才可见）。

        群不存在抛 GroupNotFoundError，不是成员抛 NotMemberError。
        成员的可见记录从最近一次加入之后算起，成员行上的
        join_after_msg_id 就是加入时群里已有的最大消息编号。
        """
        self._require_member_locked(group_id, username)
        row = self._conn.execute(
            "SELECT members.join_after_msg_id FROM members"
            " JOIN users ON users.user_id = members.user_id"
            " WHERE members.group_id = ? AND users.username = ?",
            (group_id, username),
        ).fetchone()
        assert row is not None
        return int(row[0])

    def history(
        self,
        group_id: int,
        username: str,
        after: int | None,
        before: int | None,
        limit: int,
    ) -> list[dict[str, Any]]:
        """拉一个群的一页聊天记录，按时间正序返回，只给成员看。

        只返回这个成员的可见记录：最近一次加入之后产生的消息。带 after
        取编号大于它的消息；带 before 取编号小于它的最后 limit 条（向上
        翻页）；都不带取最近的 limit 条。带引用的回复按请求者能否看到
        被引用的消息补全引用字段，看不到的连编号也不带。
        """
        with self._lock:
            join_after = self._member_filter_locked(group_id, username)
            if after is not None:
                rows = self._conn.execute(
                    "SELECT msg_id, sender, kind, text, ts, recalled, reply_to,"
                    " tool_trace, quote_msg_id FROM messages"
                    " WHERE group_id = ? AND msg_id > ?"
                    " ORDER BY msg_id ASC LIMIT ?",
                    (group_id, max(after, join_after), limit),
                ).fetchall()
            elif before is not None:
                rows = self._conn.execute(
                    "SELECT msg_id, sender, kind, text, ts, recalled, reply_to,"
                    " tool_trace, quote_msg_id FROM messages"
                    " WHERE group_id = ? AND msg_id < ? AND msg_id > ?"
                    " ORDER BY msg_id DESC LIMIT ?",
                    (group_id, before, join_after, limit),
                ).fetchall()
                rows.reverse()
            else:
                rows = self._conn.execute(
                    "SELECT msg_id, sender, kind, text, ts, recalled, reply_to,"
                    " tool_trace, quote_msg_id FROM messages"
                    " WHERE group_id = ? AND msg_id > ?"
                    " ORDER BY msg_id DESC LIMIT ?",
                    (group_id, join_after, limit),
                ).fetchall()
                rows.reverse()
            messages = [self._row_to_msg(row) for row in rows]
            # 引用补全：只有看得到被引用消息的成员（编号大于他的加入位置）
            # 才带引用字段，看不到的连编号也不带，就是一条普通消息
            for message in messages:
                quote_id = message.get("quote_msg_id")
                if quote_id is None:
                    continue
                if int(quote_id) <= join_after:
                    del message["quote_msg_id"]
                    continue
                payload = self._quote_payload_locked(group_id, int(quote_id))
                if payload is not None:
                    message.update(payload)
        return messages

    def _check_quote_locked(
        self, group_id: int, sender: str, quote_msg_id: int
    ) -> None:
        """锁内校验被引用的消息，任何一条不满足都抛 QuoteNotFoundError。

        它必须存在、和这条回复在同一个聊天里、发送者看得到（编号大于
        他的加入位置）、没有被撤回，而且是用户发的消息（kind 为 text）。
        校验在入库之前做。
        """
        row = self._conn.execute(
            "SELECT messages.kind, messages.recalled FROM messages"
            " JOIN members ON members.group_id = messages.group_id"
            " JOIN users ON users.user_id = members.user_id"
            " WHERE messages.msg_id = ? AND messages.group_id = ?"
            "   AND users.username = ?"
            "   AND messages.msg_id > members.join_after_msg_id",
            (quote_msg_id, group_id, sender),
        ).fetchone()
        if row is None or row[0] != "text" or row[1]:
            raise QuoteNotFoundError()

    def _quote_payload_locked(
        self, group_id: int, quote_msg_id: int
    ) -> dict[str, Any] | None:
        """锁内取被引用消息当前的引用字段：编号、发送人、内容摘要。

        摘要按那条消息此刻的内容取，所以它撤回后引用里自然没有原文；
        消息不存在时返回 None（调用方把这条回复当成普通消息下发）。
        """
        row = self._conn.execute(
            "SELECT sender, text FROM messages WHERE msg_id = ? AND group_id = ?",
            (quote_msg_id, group_id),
        ).fetchone()
        if row is None:
            return None
        return {
            "quote_msg_id": quote_msg_id,
            "quote_sender": str(row[0]),
            "quote_text": _quote_summary(str(row[1])),
        }

    def quote_payload(self, group_id: int, quote_msg_id: int) -> dict[str, Any] | None:
        """被引用消息当前的引用字段，投递时按此刻状态取。"""
        with self._lock:
            return self._quote_payload_locked(group_id, quote_msg_id)

    def member_join_afters(self, group_id: int) -> dict[str, int]:
        """群里每个成员的可见记录下界：编号大于它才可见，按用户名。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT users.username, members.join_after_msg_id FROM members"
                " JOIN users ON users.user_id = members.user_id"
                " WHERE members.group_id = ?",
                (group_id,),
            ).fetchall()
        return {str(row[0]): int(row[1]) for row in rows}

    @staticmethod
    def _row_to_msg(row: tuple[Any, ...]) -> dict[str, Any]:
        message: dict[str, Any] = {
            "msg_id": int(row[0]),
            "sender": str(row[1]),
            "sender_name": str(row[1]),
            "kind": str(row[2]),
            "text": str(row[3]),
            "ts": str(row[4]),
            "recalled": bool(row[5]),
        }
        # Agent 回复才带这两个字段：回复给谁、工具调用记录
        if row[6] is not None:
            message["reply_to"] = str(row[6])
        if row[7] is not None:
            message["trace"] = json.loads(str(row[7]))
        # 引用回复只带编号（第 9 列，只有拉记录的查询取它）：
        # 发送人和摘要由调用方按被引用消息当前的状态补全
        if len(row) > 8 and row[8] is not None:
            message["quote_msg_id"] = int(row[8])
        return message

    def recall_message(
        self, group_id: int, msg_id: int, username: str, window_seconds: int
    ) -> dict[str, Any]:
        """撤回一条消息：只有发送者本人在时限内可以撤回。

        成功时把内容清空并标记为已撤回（原文不再保留），返回撤回后的
        消息字段。群不存在抛 GroupNotFoundError，非成员抛 NotMemberError，
        消息不存在抛 MessageNotFoundError，不是自己发的抛 NotSenderError，
        已经撤回过抛 AlreadyRecalledError，超过时限抛 RecallExpiredError。
        """
        self.assert_group_member(group_id, username)
        with self._lock:
            row = self._conn.execute(
                "SELECT msg_id, sender, kind, text, ts, recalled, reply_to, tool_trace FROM messages"
                " WHERE msg_id = ? AND group_id = ?",
                (msg_id, group_id),
            ).fetchone()
            if row is None:
                raise MessageNotFoundError()
            msg = self._row_to_msg(row)
            if msg["sender"] != username:
                raise NotSenderError()
            if msg["recalled"]:
                raise AlreadyRecalledError()
            sent_at = datetime.fromisoformat(msg["ts"])
            if datetime.now(UTC) - sent_at > timedelta(seconds=window_seconds):
                raise RecallExpiredError()
            self._conn.execute(
                "UPDATE messages SET text = '', recalled = 1 WHERE msg_id = ?",
                (msg_id,),
            )
            self._conn.commit()
        msg["text"] = ""
        msg["recalled"] = True
        return msg

    def search_messages(
        self, group_id: int, username: str, keyword: str, limit: int
    ) -> list[dict[str, Any]]:
        """聊天内搜索：在一个聊天的可见记录里按关键词找消息，按时间倒序。

        子串匹配，英文字母不区分大小写；已撤回的消息和系统提示不出现在
        结果里，加入这个聊天之前的消息也不在结果里。群不存在抛
        GroupNotFoundError，非成员抛 NotMemberError。
        """
        with self._lock:
            # 可见记录的下界：最近一次加入时群里已有的最大消息编号
            join_after = self._member_filter_locked(group_id, username)
            # SQLite 的 LOWER 只折叠 ASCII 字母，和 _ascii_lower 一致
            rows = self._conn.execute(
                "SELECT msg_id, sender, kind, text, ts, recalled, reply_to, tool_trace FROM messages"
                " WHERE group_id = ? AND msg_id > ? AND recalled = 0"
                "   AND kind != 'notice'"
                "   AND INSTR(LOWER(text), ?) > 0"
                " ORDER BY msg_id DESC LIMIT ?",
                (group_id, join_after, _ascii_lower(keyword), limit),
            ).fetchall()
        return [self._row_to_msg(row) for row in rows]

    def join_group(self, group_id: int, username: str) -> str:
        """自己进群：加成员行，返回群名（给 ACK 和界面提示用）。

        群不存在、或者群里已经一个成员都不剩（最后一人退群后的群对外
        就等于没了）抛 GroupNotFoundError，私聊抛 PrivateGroupError，
        已是成员抛 AlreadyMemberError。自己进群和被拉进来一样，从加入
        之后才能看到消息：成员行记下加入时群里已有的最大消息编号。
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT name, is_private FROM groups WHERE group_id = ?", (group_id,)
            ).fetchone()
            if row is None:
                raise GroupNotFoundError()
            count = self._conn.execute(
                "SELECT COUNT(*) FROM members WHERE group_id = ?", (group_id,)
            ).fetchone()
            if count is None or not count[0]:
                raise GroupNotFoundError()
            if row[1]:
                raise PrivateGroupError("进群")
            user = self._conn.execute(
                "SELECT user_id FROM users WHERE username = ?", (username,)
            ).fetchone()
            assert user is not None  # 发请求的人一定已登录
            user_id = int(user[0])
            inside = self._conn.execute(
                "SELECT 1 FROM members WHERE group_id = ? AND user_id = ?",
                (group_id, user_id),
            ).fetchone()
            if inside is not None:
                raise AlreadyMemberError()
            last = self._conn.execute(
                "SELECT MAX(msg_id) FROM messages WHERE group_id = ?", (group_id,)
            ).fetchone()
            join_after = int(last[0]) if last is not None and last[0] else 0
            self._conn.execute(
                "INSERT INTO members(group_id, user_id, joined_at, last_read_msg_id,"
                " join_after_msg_id) VALUES(?, ?, ?, 0, ?)",
                (group_id, user_id, _now(), join_after),
            )
            self._conn.commit()
        return str(row[0])

    def search_global(self, username: str, keyword: str, limit: int) -> dict[str, Any]:
        """全局搜索，返回 messages、groups、users 三段结果。

        消息在用户参加的全部聊天的可见记录里找（加入前的不算，已撤回
        的和系统提示不算），按时间倒序、带所在聊天的显示名称；群聊段是
        名称匹配的非私聊群，带人数和请求者是否已是成员，最后一个成员
        退群后的群不再出现；用户段是名称匹配的注册用户，不含请求者自己
        和 Agent。三段各有一个条数上限，英文字母不区分大小写。
        """
        lowered = _ascii_lower(keyword)
        with self._lock:
            user = self._conn.execute(
                "SELECT user_id FROM users WHERE username = ?", (username,)
            ).fetchone()
            assert user is not None  # 发请求的人一定已登录
            user_id = int(user[0])

            # 消息段：成员行的 join_after_msg_id 就是可见记录的下界
            rows = self._conn.execute(
                "SELECT m.group_id, m.msg_id, m.sender, m.kind, m.text, m.ts,"
                " m.recalled, m.reply_to, m.tool_trace FROM messages m"
                " JOIN members me ON me.group_id = m.group_id AND me.user_id = ?"
                " WHERE m.msg_id > me.join_after_msg_id AND m.recalled = 0"
                "   AND m.kind != 'notice'"
                "   AND INSTR(LOWER(m.text), ?) > 0"
                " ORDER BY m.msg_id DESC LIMIT ?",
                (user_id, lowered, limit),
            ).fetchall()
            # 所在聊天的显示名称：私聊对每个人显示的都是对方的名字
            chat_names: dict[int, str] = {}
            messages: list[dict[str, Any]] = []
            for row in rows:
                group_id = int(row[0])
                if group_id not in chat_names:
                    chat_names[group_id] = self._chat_display_name_locked(
                        group_id, user_id
                    )
                message = self._row_to_msg(row[1:])
                message["group_id"] = group_id
                message["chat_name"] = chat_names[group_id]
                messages.append(message)

            # 群聊段：名称匹配、还有成员的非私聊群
            group_rows = self._conn.execute(
                "SELECT g.group_id, g.name,"
                " (SELECT COUNT(*) FROM members WHERE group_id = g.group_id),"
                " EXISTS(SELECT 1 FROM members WHERE group_id = g.group_id"
                "   AND user_id = ?)"
                " FROM groups g"
                " WHERE g.is_private = 0"
                "   AND (SELECT COUNT(*) FROM members WHERE group_id = g.group_id) > 0"
                "   AND INSTR(LOWER(g.name), ?) > 0"
                " ORDER BY g.group_id LIMIT ?",
                (user_id, lowered, limit),
            ).fetchall()
            groups = [
                {
                    "group_id": int(row[0]),
                    "name": str(row[1]),
                    "member_count": int(row[2]),
                    "is_member": bool(row[3]),
                }
                for row in group_rows
            ]

            # 用户段：注册用户里按名称找，自己和 Agent 都不算
            user_rows = self._conn.execute(
                "SELECT username FROM users"
                " WHERE is_agent = 0 AND user_id != ?"
                "   AND INSTR(LOWER(username), ?) > 0"
                " ORDER BY user_id LIMIT ?",
                (user_id, lowered, limit),
            ).fetchall()
            users = [{"username": str(row[0])} for row in user_rows]
        return {"messages": messages, "groups": groups, "users": users}

    def _chat_display_name_locked(self, group_id: int, user_id: int) -> str:
        """锁内取一个聊天对 user_id 显示的名称；私聊用对方的名字。"""
        row = self._conn.execute(
            "SELECT name, is_private FROM groups WHERE group_id = ?", (group_id,)
        ).fetchone()
        assert row is not None  # 消息一定属于存在的群
        if not row[1]:
            return str(row[0])
        other = self._conn.execute(
            "SELECT users.username FROM members"
            " JOIN users ON users.user_id = members.user_id"
            " WHERE members.group_id = ? AND members.user_id != ?"
            " ORDER BY members.joined_at, users.user_id LIMIT 1",
            (group_id, user_id),
        ).fetchone()
        return str(other[0]) if other is not None else str(row[0])

    def member_names(self, group_id: int) -> list[str]:
        """一个群的全部成员用户名，按加入顺序。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT users.username FROM members"
                " JOIN users ON users.user_id = members.user_id"
                " WHERE members.group_id = ? ORDER BY members.joined_at, users.user_id",
                (group_id,),
            ).fetchall()
        return [str(row[0]) for row in rows]

    def group_info(self, group_id: int) -> dict[str, Any] | None:
        """群聊的编号、名称和是否私聊；群不存在时返回 None。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT group_id, name, is_private FROM groups WHERE group_id = ?",
                (group_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "group_id": int(row[0]),
            "name": str(row[1]),
            "is_private": bool(row[2]),
        }

    def user_group_ids(self, username: str) -> list[int]:
        """用户参加的全部群聊编号，按加入顺序。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT members.group_id FROM members"
                " JOIN users ON users.user_id = members.user_id"
                " WHERE users.username = ? ORDER BY members.joined_at, members.group_id",
                (username,),
            ).fetchall()
        return [int(row[0]) for row in rows]

    def last_message(self, group_id: int) -> dict[str, Any] | None:
        """群里最新的一条消息，群里还没有消息时返回 None。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT msg_id, sender, kind, text, ts, recalled, reply_to, tool_trace FROM messages"
                " WHERE group_id = ? ORDER BY msg_id DESC LIMIT 1",
                (group_id,),
            ).fetchone()
        return None if row is None else self._row_to_msg(row)

    def last_visible_message(
        self, group_id: int, username: str
    ) -> dict[str, Any] | None:
        """username 在这个群里能看到的最新一条消息；还没有可见消息时是 None。"""
        with self._lock:
            join_after = self._member_filter_locked(group_id, username)
            row = self._conn.execute(
                "SELECT msg_id, sender, kind, text, ts, recalled, reply_to, tool_trace FROM messages"
                " WHERE group_id = ? AND msg_id > ? ORDER BY msg_id DESC LIMIT 1",
                (group_id, join_after),
            ).fetchone()
        return None if row is None else self._row_to_msg(row)

    def last_read_msg_id(self, group_id: int, username: str) -> int:
        """用户在一个群里的已读位置；不是成员或还没有读过时是 0。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT members.last_read_msg_id FROM members"
                " JOIN users ON users.user_id = members.user_id"
                " WHERE members.group_id = ? AND users.username = ?",
                (group_id, username),
            ).fetchone()
        return 0 if row is None else int(row[0])

    def mark_read(self, group_id: int, username: str, up_to: int) -> bool:
        """把用户在一个群里的已读位置推进到 up_to，只前进不后退。

        已读只由客户端确认：服务器只记录客户端上报的编号，不替用户把
        没显示过的消息标成已读。群不存在抛 GroupNotFoundError，不是成员
        抛 NotMemberError。返回已读位置是否真的变化。
        """
        self.assert_group_member(group_id, username)
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE members SET last_read_msg_id = ? WHERE group_id = ?"
                " AND user_id = (SELECT user_id FROM users WHERE username = ?)"
                " AND last_read_msg_id < ?",
                (up_to, group_id, username, up_to),
            )
            changed = cursor.rowcount > 0
            self._conn.commit()
        return changed

    def unread_count(self, group_id: int, username: str) -> int:
        """未读数：可见记录里已读位置之后的消息数量。

        可见记录的下界是成员行的 join_after_msg_id（加入时群里已有的最大
        消息编号），所以计数是既大于已读位置、也大于加入位置的消息。
        不是成员时子查询为 NULL，msg_id > NULL 不成立，计数是 0；还没有
        消息时本来就数出 0。
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM messages WHERE group_id = ? AND msg_id >"
                " (SELECT MAX(members.last_read_msg_id,"
                "  members.join_after_msg_id) FROM members"
                "  JOIN users ON users.user_id = members.user_id"
                "  WHERE members.group_id = ? AND users.username = ?)",
                (group_id, group_id, username),
            ).fetchone()
        return int(row[0])

    def all_usernames(self) -> list[str]:
        """全部注册用户的用户名（不含 Agent），按注册顺序。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT username FROM users WHERE is_agent = 0 ORDER BY user_id"
            ).fetchall()
        return [str(row[0]) for row in rows]
