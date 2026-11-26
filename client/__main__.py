"""客户端入口：python -m client [--config 路径] [--no-browser]

启动客户端核心和本地网桥，然后用 Edge 的应用模式打开界面（没有地址栏
和标签页）。找不到 Edge 时依次尝试 Chrome 和系统默认浏览器。
--no-browser 不打开任何窗口，供测试和排障使用。
"""

import argparse
import os
import shutil
import subprocess
import webbrowser
from pathlib import Path

from client.bridge import Bridge
from client.core import ChatClient
from server.config import load_settings


def find_app_browser() -> list[str] | None:
    """找支持应用模式的浏览器，返回可执行文件路径，找不到返回 None。"""
    pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    local_appdata = Path(os.environ.get("LOCALAPPDATA", pf))
    candidates = [
        pf86 / r"Microsoft\Edge\Application\msedge.exe",
        pf / r"Microsoft\Edge\Application\msedge.exe",
        pf / r"Google\Chrome\Application\chrome.exe",
        pf86 / r"Google\Chrome\Application\chrome.exe",
        local_appdata / r"Google\Chrome\Application\chrome.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return [str(candidate)]
    for name in ("msedge", "chrome"):
        found = shutil.which(name)
        if found:
            return [found]
    return None


def open_window(url: str) -> None:
    browser = find_app_browser()
    if browser is not None:
        try:
            subprocess.Popen([*browser, f"--app={url}", "--new-window"])
            return
        except OSError:
            pass
    webbrowser.open(url)


def main() -> int:
    parser = argparse.ArgumentParser(prog="client", description="TCP 聊天室客户端")
    parser.add_argument(
        "--config", default=None, help="配置文件路径（默认是工作目录下的 config.json）"
    )
    parser.add_argument("--no-browser", action="store_true", help="不打开浏览器窗口")
    args = parser.parse_args()
    config = load_settings(args.config)
    core = ChatClient(
        config.host, config.port, heartbeat_interval=config.heartbeat_interval
    )
    bridge = Bridge(core)
    core.start()
    print(
        f"聊天室客户端已启动：界面地址 {bridge.url}（服务器 {config.host}:{config.port}）"
    )
    if not args.no_browser:
        open_window(bridge.url)
    try:
        bridge.serve_forever()
    except KeyboardInterrupt:
        print("收到 Ctrl+C，正在关闭客户端…")
    finally:
        bridge.shutdown()
        core.stop()
        print("客户端已关闭。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
