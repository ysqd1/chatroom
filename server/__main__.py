"""服务器入口：python -m server [--config 路径]

配置来自 config.json、.env 文件和进程环境，后面的覆盖前面的；Agent 的模型
接入信息约定写在 .env 里。
"""

import argparse
import time

from server.app import ChatServer
from server.config import load_settings


def main() -> int:
    parser = argparse.ArgumentParser(prog="server", description="TCP 聊天室服务器")
    parser.add_argument(
        "--config", default=None, help="配置文件路径（默认是工作目录下的 config.json）"
    )
    args = parser.parse_args()
    config = load_settings(args.config)
    server = ChatServer(config)
    server.start()
    print(
        f"聊天室服务器已启动：监听 {config.host}:{server.port}，数据库 {config.db_path}"
    )
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("收到 Ctrl+C，正在关闭服务器…")
    finally:
        server.stop()
        print("服务器已关闭。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
