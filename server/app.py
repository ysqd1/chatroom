"""服务器主模块：启动、监听、连接登记和在线用户表。"""

import socket
import threading

from server.config import Config
from server.connection import Connection
from server.handlers import dispatch_message as _dispatch
from server.log import log
from server.store import Store


class ChatServer:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.store = Store(config.db_path)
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
