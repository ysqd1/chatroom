"""服务器控制台日志：带时间戳的一行打印。

打印到标准输出并立即刷新，用一把锁保证多线程下不串行。
"""

import sys
import threading
from datetime import datetime

_LOCK = threading.Lock()


def log(message: str) -> None:
    ts = datetime.now().astimezone().strftime("%H:%M:%S")
    with _LOCK:
        print(f"[{ts}] {message}", file=sys.stdout, flush=True)
