"""配置：监听地址、端口、时限和模型接入参数。

先读配置文件（默认工作目录下的 config.json），缺什么用什么缺省值；启动
入口再用环境变量覆盖。环境变量来自两处：进程的环境，以及 .env 文件——
工作目录下有就用它，没有就用 --config 指定的配置文件旁边的那一份。变量名
是配置项名的大写，例如 API_KEY、MODEL、PORT。Agent 的模型接入信息
（BASE_URL、API_KEY、MODEL）约定写在 .env 里，所有人共用这一个 Agent。
配置文件的键和 config.example.json 保持一致；db_path 不来自配置文件，
由启动方式决定，测试直接传临时路径。
"""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

CONFIG_FILE = "config.json"
ENV_FILE = ".env"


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


def read_env_file(path: str | Path) -> dict[str, str]:
    """读一个 .env 文件，返回「变量名到值」。

    每行是「变量名=值」；空行、# 开头的注释行、没有等号的行都跳过，值两边
    成对的引号去掉。文件不存在时返回空字典。
    """
    file = Path(path)
    if not file.is_file():
        return {}
    values: dict[str, str] = {}
    # 记事本保存的文件开头可能带 BOM，用 utf-8-sig 读，免得它粘在第一个变量名上
    for raw in file.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name:
            values[name] = value
    return values


def find_env_file(config_path: str | Path | None = None) -> Path | None:
    """找 .env：工作目录下有就用它，没有就用配置文件旁边的那一份；都没有返回 None。"""
    local = Path(ENV_FILE)
    if local.is_file():
        return local
    if config_path is not None:
        beside = Path(config_path).parent / ENV_FILE
        if beside.is_file():
            return beside
    return None


def apply_env(config: Config, env: Mapping[str, str]) -> Config:
    """用环境变量覆盖配置项，返回同一个对象。

    变量名是配置项名的大写；和配置项对不上的变量忽略，值为空的不起作用，
    db_path 不能用变量改。整数配置项拿到不是整数的值时抛 ValueError。
    """
    for field in fields(Config):
        if field.name == "db_path":
            continue
        raw = env.get(field.name.upper())
        if not raw:
            continue
        value: Any = raw
        if isinstance(getattr(config, field.name), int):
            try:
                value = int(raw)
            except ValueError:
                raise ValueError(
                    f"环境变量 {field.name.upper()} 要是整数，现在是 {raw!r}"
                ) from None
        setattr(config, field.name, value)
    return config


def load_config(
    path: str | Path | None = None, environ: Mapping[str, str] | None = None
) -> Config:
    """读配置文件；给了 environ 时再用它覆盖。

    path 为 None 时找工作目录下的 config.json，没有就用默认值。不给
    environ 就只读配置文件：测试和库代码用这种用法，不受本机环境变量影响。
    """
    config = Config()
    candidate = Path(path) if path is not None else Path(CONFIG_FILE)
    if candidate.is_file():
        data: dict[str, Any] = json.loads(candidate.read_text(encoding="utf-8"))
        for key in _file_keys():
            if key in data and data[key] is not None:
                setattr(config, key, data[key])
    return config if environ is None else apply_env(config, environ)


def load_settings(config_path: str | Path | None = None) -> Config:
    """启动入口用的读法：配置文件，然后 .env，最后进程环境，后者覆盖前者。"""
    env_file = find_env_file(config_path)
    merged = read_env_file(env_file) if env_file else {}
    merged.update(dict(os.environ))
    return load_config(config_path, environ=merged)
