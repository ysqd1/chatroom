"""配置：监听地址、端口、时限和模型接入参数。

从配置文件（默认工作目录下的 config.json）读取，缺什么用什么缺省值。
配置文件的键和 config.example.json 保持一致；db_path 不来自配置文件，
由启动方式决定，测试直接传临时路径。
"""

import json
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

CONFIG_FILE = "config.json"


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 9000
    heartbeat_interval: int = 10
    heartbeat_timeout: int = 30
    recall_window: int = 120
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    model_timeout: int = 60
    db_path: str = str(Path("data") / "chatroom.db")


def _file_keys() -> set[str]:
    return {f.name for f in fields(Config)} - {"db_path"}


def load_config(path: str | Path | None = None) -> Config:
    """读配置文件。path 为 None 时找工作目录下的 config.json，没有就用默认值。"""
    config = Config()
    candidate = Path(path) if path is not None else Path(CONFIG_FILE)
    if not candidate.is_file():
        return config
    data: dict[str, Any] = json.loads(candidate.read_text(encoding="utf-8"))
    for key in _file_keys():
        if key in data and data[key] is not None:
            setattr(config, key, data[key])
    return config
