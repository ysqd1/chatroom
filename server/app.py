"""服务器主模块：启动、监听、连接登记、在线用户表和聊天列表推送。"""

import socket
import threading
from typing import Any

from server.agent import AgentRunner
from server.config import Config
from server.connection import Connection
from server.handlers import dispatch_message as _dispatch
from server.log import log
from server.store import Store

AGENT_NAME = "Agent"


def preview_text(viewer: str, msg: dict[str, Any]) -> str:
    """聊天列表里最后一条消息的预览，规则按 spec。

    自己发的带“我: ”前缀，别人发的带“用户名: ”，Agent 发的带
    “Agent: ”，系统提示显示原文，已撤回的按界面参考稿显示“（你或
    发送人）撤回了一条消息”。
    """
    if msg["recalled"]:
        who = "你" if msg["sender"] == viewer else msg["sender"]
        return f"{who}撤回了一条消息"
    if msg["kind"] == "notice":
        return msg["text"]
    if msg["kind"] == "agent" or msg["sender"] == AGENT_NAME:
        return "Agent: " + " ".join(msg["text"].split())
    prefix = "我: " if msg["sender"] == viewer else f"{msg['sender']}: "
    return prefix + " ".join(msg["text"].split())


class ChatServer:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.store = Store(config.db_path)
        self.agent = AgentRunner(self)
        self._online: dict[str, Connection] = {}
        self._connections: set[Connection] = set()
        self._table_lock = threading.Lock()
        self._listen_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._running = False

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.config.host, self.config.port))
        sock.listen(16)
        self._listen_sock = sock
        self._running = True
        self._accept_thread = threading.Thread(
            target=self._accept_loop, name="accept", daemon=True
        )
        self._accept_thread.start()

    def stop(self) -> None:
        self._running = False
        if self._listen_sock is not None:
            try:
                self._listen_sock.close()
            except OSError:
                pass
        with self._table_lock:
            conns = list(self._connections)
        for conn in conns:
            conn.close(notify_server=False)
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2)
        self.agent.shutdown()
        self.store.close()

    @property
    def host(self) -> str:
        return self.config.host

    @property
    def port(self) -> int:
        if self._listen_sock is None:
            raise RuntimeError("服务器还没有启动")
        return int(self._listen_sock.getsockname()[1])

    def dispatch_message(self, msg: dict, conn: Connection) -> None:
        _dispatch(self, conn, msg)

    # --- 在线连接表 ---

    def register_online(self, username: str, conn: Connection) -> Connection | None:
        """登记在线连接，返回被同一账号挤下线的旧连接。"""
        with self._table_lock:
            self._connections.add(conn)
            old = self._online.get(username)
            self._online[username] = conn
        return old

    def handle_disconnect(self, conn: Connection) -> None:
        """连接关闭时回收：只有它还代表这个用户在线时才把它摘掉。"""
        removed = False
        with self._table_lock:
            self._connections.discard(conn)
            if conn.username is not None and self._online.get(conn.username) is conn:
                del self._online[conn.username]
                removed = True
        self._log_disconnect(conn)
        if removed:
            self.broadcast_users()

    def _log_disconnect(self, conn: Connection) -> None:
        """断线写进控制台日志：正常退出、异常断线和被挤下线各有一行。"""
        if conn.kicked:
            log(f"用户 {conn.username} 在别处登录，旧连接已关闭")
        elif conn.username is None:
            log(
                f"连接 {conn.addr[0]}:{conn.addr[1]} 已断开（未登录）：{conn.close_reason}"
            )
        elif conn.logout_requested:
            log(f"用户 {conn.username} 已退出登录，连接关闭")
        else:
            log(f"用户 {conn.username} 异常断线：{conn.close_reason}")

    def online_names(self) -> list[str]:
        with self._table_lock:
            return list(self._online.keys())

    def deliver_to_users(self, usernames: list[str], frame: dict) -> None:
        """把一帧发给名单里当前在线的用户，不在线的跳过。"""
        with self._table_lock:
            conns = [self._online[name] for name in usernames if name in self._online]
        for conn in conns:
            conn.send_frame(frame)

    def chat_list_for(self, username: str) -> list[dict]:
        """组装一个用户的聊天列表，按最近一条消息从新到旧排序。

        列表只包含至少有一条消息的聊天；每个聊天带除自己以外的成员、
        未读数（已读位置之后的消息数量）、已读位置和最后一条消息的预览。
        """
        entries: list[tuple[int, dict]] = []
        for group_id in self.store.user_group_ids(username):
            # 预览和排序都只看这个成员能看到的最后一条消息（可见记录）
            last = self.store.last_visible_message(group_id, username)
            if last is None:
                continue
            info = self.store.group_info(group_id)
            if info is None:
                continue
            members = self.store.member_names(group_id)
            others = [name for name in members if name != username]
            # 私聊对每个人显示的都是对方的名字；群聊用存的群名
            name = others[0] if info["is_private"] and others else info["name"]
            entries.append(
                (
                    last["msg_id"],
                    {
                        "group_id": group_id,
                        "name": name,
                        "is_private": info["is_private"],
                        "members": others,
                        "unread": self.store.unread_count(group_id, username),
                        "last_read_msg_id": self.store.last_read_msg_id(
                            group_id, username
                        ),
                        "last_preview": preview_text(username, last),
                        "last_ts": last["ts"],
                    },
                )
            )
        entries.sort(key=lambda entry: entry[0], reverse=True)
        return [chat for _, chat in entries]

    def push_chats(self, usernames: list[str]) -> None:
        """向名单里的在线成员推送各自的聊天列表（GROUPS）。"""
        for name in dict.fromkeys(usernames):
            self.deliver_to_users(
                [name], {"type": "GROUPS", "chats": self.chat_list_for(name)}
            )

    def broadcast_users(self) -> None:
        """向所有在线连接推送最新的在线用户列表。"""
        with self._table_lock:
            frame = {"type": "USERS", "online": list(self._online.keys())}
            conns = list(self._online.values())
        for conn in conns:
            conn.send_frame(frame)

    # --- 内部 ---

    def _accept_loop(self) -> None:
        while self._running:
            listen_sock = self._listen_sock
            if listen_sock is None:
                return
            try:
                sock, addr = listen_sock.accept()
            except OSError:
                return
            Connection(self, sock, addr).start()
