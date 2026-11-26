"""配置加载的测试：.env 的解析、查找位置和覆盖顺序。

启动入口用的读法（load_settings）会看工作目录和进程环境，所以这些测试在
临时的目录里跑，并用 mock.patch.dict 圈定进程环境，跑完都恢复原状。
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from server.config import (
    Config,
    apply_env,
    find_env_file,
    load_config,
    load_settings,
    read_env_file,
)


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir: Path = Path(tmp.name).resolve()

    def write(self, name: str, text: str) -> Path:
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def enter(self) -> None:
        """把工作目录换到临时目录，测试结束后改回去。"""
        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.dir)


class ReadEnvFileTests(TempDirCase):
    def test_missing_file_gives_empty(self) -> None:
        self.assertEqual(read_env_file(self.dir / "none.env"), {})

    def test_reads_pairs_and_skips_blank_lines_and_comments(self) -> None:
        path = self.write(
            "a.env",
            "# 注释\n\nMODEL=glm-5.3-flash\n  PORT = 9001 \nEMPTY=\n#API_KEY=注释\n",
        )
        self.assertEqual(
            read_env_file(path),
            {"MODEL": "glm-5.3-flash", "PORT": "9001", "EMPTY": ""},
        )

    def test_strips_matching_quotes_and_keeps_hash_inside_value(self) -> None:
        path = self.write("b.env", "API_KEY=\"abc#def\"\nBASE_URL='http://x/v1'\n")
        self.assertEqual(
            read_env_file(path),
            {"API_KEY": "abc#def", "BASE_URL": "http://x/v1"},
        )

    def test_keeps_unpaired_quote_and_value_containing_equals_sign(self) -> None:
        path = self.write("c.env", 'NOTE="unpaired\nMODEL=a=b\n')
        self.assertEqual(read_env_file(path), {"NOTE": '"unpaired', "MODEL": "a=b"})

    def test_ignores_lines_without_equals_sign(self) -> None:
        path = self.write("d.env", "BROKEN\nMODEL=x\n")
        self.assertEqual(read_env_file(path), {"MODEL": "x"})

    def test_byte_order_mark_does_not_stick_to_first_name(self) -> None:
        path = self.dir / "e.env"
        path.write_text("\ufeffMODEL=glm-5.3-flash\n", encoding="utf-8")
        self.assertEqual(read_env_file(path), {"MODEL": "glm-5.3-flash"})


class FindEnvFileTests(TempDirCase):
    def test_working_directory_first_then_beside_config_file_then_none(self) -> None:
        self.enter()
        config = self.dir / "conf" / "config.json"
        config.parent.mkdir()
        self.assertIsNone(find_env_file(config))
        self.assertIsNone(find_env_file())
        # 只有配置文件旁边有
        (config.parent / ".env").write_text("MODEL=beside\n", encoding="utf-8")
        self.assertEqual(find_env_file(config), config.parent / ".env")
        self.assertIsNone(find_env_file())
        # 工作目录下也有时，工作目录优先
        (self.dir / ".env").write_text("MODEL=local\n", encoding="utf-8")
        self.assertEqual(find_env_file(config), Path(".env"))


class ApplyEnvTests(unittest.TestCase):
    def test_overrides_matching_names_and_ignores_others_and_empty(self) -> None:
        config = Config(api_key="from-file", model="from-file", port=9000)
        apply_env(
            config,
            {"API_KEY": "from-env", "MODEL": "", "PORT": "9001", "UNRELATED": "x"},
        )
        self.assertEqual(
            (config.api_key, config.model, config.port, config.host),
            ("from-env", "from-file", 9001, "127.0.0.1"),
        )

    def test_non_integer_for_numeric_field_names_the_variable(self) -> None:
        with self.assertRaisesRegex(ValueError, "PORT"):
            apply_env(Config(), {"PORT": "abc"})

    def test_db_path_cannot_be_overridden(self) -> None:
        config = apply_env(Config(), {"DB_PATH": "elsewhere.db"})
        self.assertEqual(config.db_path, Config().db_path)

    def test_returns_the_same_object(self) -> None:
        config = Config()
        self.assertIs(apply_env(config, {}), config)


class LoadConfigTests(TempDirCase):
    def test_environment_beats_file_and_file_beats_defaults(self) -> None:
        path = self.write(
            "config.json", '{"port": 9001, "api_key": "from-file", "model": "m1"}'
        )
        config = load_config(path, environ={"API_KEY": "from-env"})
        self.assertEqual(
            (config.port, config.api_key, config.model, config.host),
            (9001, "from-env", "m1", "127.0.0.1"),
        )

    def test_without_environ_reads_only_the_file(self) -> None:
        """测试和库代码的用法：本机的环境变量和 .env 都不参与。"""
        path = self.write("config.json", '{"api_key": "from-file"}')
        self.enter()
        self.write(".env", "API_KEY=from-dotenv\n")
        with mock.patch.dict(os.environ, {"API_KEY": "from-process"}):
            self.assertEqual(load_config(path).api_key, "from-file")


class LoadSettingsTests(TempDirCase):
    def test_process_environment_beats_dotenv_which_beats_config_file(self) -> None:
        self.enter()
        self.write(
            "config.json", '{"port": 9001, "api_key": "from-file", "model": "m1"}'
        )
        self.write(".env", "API_KEY=from-dotenv\nMODEL=m2\n")
        with mock.patch.dict(os.environ, {"MODEL": "from-process"}):
            config = load_settings("config.json")
        self.assertEqual(
            (config.port, config.api_key, config.model),
            (9001, "from-dotenv", "from-process"),
        )

    def test_dotenv_beside_config_file_is_used(self) -> None:
        """从别的目录启动、用 --config 指定配置文件时，读配置文件旁边的 .env。"""
        self.enter()
        conf = self.dir / "conf"
        conf.mkdir()
        (conf / "config.json").write_text('{"port": 9003}', encoding="utf-8")
        (conf / ".env").write_text("API_KEY=beside\n", encoding="utf-8")
        config = load_settings(conf / "config.json")
        self.assertEqual((config.port, config.api_key), (9003, "beside"))

    def test_without_config_file_dotenv_alone_supplies_values(self) -> None:
        self.enter()
        self.write(".env", "PORT=9002\nAPI_KEY=from-dotenv\n")
        config = load_settings("missing.json")
        self.assertEqual((config.port, config.api_key), (9002, "from-dotenv"))

    def test_with_neither_config_file_nor_dotenv_defaults_apply(self) -> None:
        self.enter()
        with mock.patch.dict(os.environ, {"API_KEY": "", "PORT": ""}):
            config = load_settings("missing.json")
        defaults = Config()
        self.assertEqual(
            (config.port, config.host, config.model, config.api_key),
            (defaults.port, defaults.host, defaults.model, defaults.api_key),
        )
