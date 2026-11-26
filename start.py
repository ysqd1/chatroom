"""一键启动：起一台服务器和三个客户端，每个客户端的界面在系统默认浏览器里开一个标签页。

用法：python start.py [客户端个数]（默认 3 个），在哪个目录下运行都可以。
界面打开后停在登录页，等你输入账号和密码（第一次用要先注册）。
回到这个窗口按回车，服务器和全部客户端一起结束。

它只负责把进程起起来：服务器和客户端本身不变，仍然可以照 README 的
写法用 python -m server、python -m client 单独启动。
"""

import argparse
import os
import queue
import re
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
URL_PATTERN = re.compile(r"(http://127\.0\.0\.1:\d+/)")
START_TIMEOUT_SECONDS = 20.0


def port_in_use(port: int) -> bool:
    """试着占用这个端口：占不上说明已经有程序在用它（不去连接它，免得打扰它）。"""
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def start_server() -> subprocess.Popen[str] | None:
    """起服务器，把它的输出转着打到这个窗口，等它报出「已启动」；起不来返回 None。"""
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "server"],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
    )
    ready = threading.Event()

    def forward() -> None:
        stream = proc.stdout
        if stream is None:
            return
        for line in stream:
            print(line.rstrip(), flush=True)
            if "已启动" in line:
                ready.set()

    threading.Thread(target=forward, daemon=True).start()
    if not ready.wait(START_TIMEOUT_SECONDS):
        print(
            f"服务器 {int(START_TIMEOUT_SECONDS)} 秒内没有报出启动成功，上面是它的输出。"
        )
        stop_procs([proc])
        return None
    return proc


def forward_output(proc: subprocess.Popen[str], lines: queue.Queue[str]) -> None:
    """把子进程的输出一行行转进队列；子进程结束时放进一个空串作为结束标记。"""
    stream = proc.stdout
    if stream is None:
        lines.put("")
        return
    for line in stream:
        lines.put(line)
    lines.put("")


def start_client(index: int) -> tuple[subprocess.Popen[str], str] | None:
    """起一个客户端（它不自己开窗），等它报出界面地址；起不来时打印原因并返回 None。"""
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "client", "--no-browser"],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
    )
    lines: queue.Queue[str] = queue.Queue()
    threading.Thread(target=forward_output, args=(proc, lines), daemon=True).start()
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print(
                f"客户端 {index} 等了 {int(START_TIMEOUT_SECONDS)} 秒还没报出界面地址。"
            )
            stop_procs([proc])
            return None
        try:
            line = lines.get(timeout=remaining)
        except queue.Empty:
            continue
        if line == "":
            print(f"客户端 {index} 启动后就退出了，上面或下面有它的报错。")
            return None
        match = URL_PATTERN.search(line)
        if match:
            return proc, match.group(1)


def stop_procs(procs: list[subprocess.Popen[str]]) -> None:
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
    for proc in procs:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="start", description="一键启动聊天室：一台服务器和若干客户端"
    )
    parser.add_argument(
        "count", nargs="?", type=int, default=3, help="客户端个数（1 到 10，默认 3）"
    )
    parser.add_argument(
        "--no-browser", action="store_true", help="只打印界面地址，不打开浏览器"
    )
    args = parser.parse_args()
    if not 1 <= args.count <= 10:
        parser.error("客户端个数要在 1 到 10 之间")

    # 配置文件、.env 和数据库都认项目根目录，所以不管从哪里运行都先切过去
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    from server.config import load_settings

    config = load_settings()
    started: list[subprocess.Popen[str]] = []
    try:
        if port_in_use(config.port):
            print(
                f"端口 {config.port} 上已经有一台聊天室服务器在运行："
                "这次只启动客户端，它不会被这个窗口结束。"
            )
        else:
            server = start_server()
            if server is None:
                return 1
            started.append(server)
            print(f"服务器就绪：{config.host}:{config.port}（数据库 {config.db_path}）")

        urls: list[str] = []
        for index in range(1, args.count + 1):
            client = start_client(index)
            if client is None:
                return 1
            started.append(client[0])
            urls.append(client[1])
            print(
                f"客户端 {index}/{args.count} 的界面：{client[1]}"
                f"（进程号 {client[0].pid}）"
            )

        if args.no_browser:
            print("没有打开浏览器（--no-browser），界面地址见上面。")
        else:
            for url in urls:
                webbrowser.open(url)
            print(
                f"已经在系统默认浏览器里打开 {len(urls)} 个标签页，"
                "每个标签页是一个用户，停在登录页。"
            )
        print("第一次用：在每个标签页里各注册一个账号。")
        print(
            "要演示某个用户异常断线：另开一个窗口，执行 taskkill /PID 它的进程号 /F。"
        )
        input("按回车结束服务器和全部客户端…")
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        # 客户端先结束，服务器最后
        stop_procs(list(reversed(started)))
        print("服务器和客户端都已结束。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
