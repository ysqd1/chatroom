"""数据模块：SQLite 读写，全部访问都在一把锁后面。

密码用 PBKDF2-HMAC-SHA256 加每个用户各自的随机盐存储，库里没有明文密码。
Agent 也占一行，标记为不可登录，这样用户名 Agent 永远不会被占用。
"""

import hashlib
import hmac
import os
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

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


def _hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS
    )


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, db_path: str) -> None:
        parent = Path(db_path).parent
        if str(parent):
            parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.execute(
                "INSERT OR IGNORE INTO users(username, password_hash, salt, created_at, is_agent)"
                " VALUES(?, '', '', ?, 1)",
                (AGENT_NAME, _now()),
            )
            self._conn.commit()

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
