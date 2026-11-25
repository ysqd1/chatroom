# 智能聊天室（基于 TCP Socket 与 AI Agent）

## 统一检查命令

提交前必须全部通过：

```bash
python check.py
```

它依次执行：`python -m ruff check .`、`python -m ruff format --check .`、`python -m mypy .`、对 `web/js/` 下每个脚本跑 `node --check`、`python -m unittest discover`。任何一项失败即非零退出并打印那一项的完整输出。没装 Node 时 JS 检查跳过并提示。本机没有裸的 `ruff` 命令，调 Python 一律用 `sys.executable`（脚本里）或 `python -m ruff`（命令行）。Ruff、mypy、Node 只是开发时的检查工具，不是产品依赖。

mypy 配置在 `pyproject.toml`（打开了 `check_untyped_defs`）；Ruff 用默认规则集和默认格式风格。格式以 `python -m ruff format .` 的输出为准。

## 启动

```bash
python -m server                 # 服务器，默认读工作目录 config.json，默认监听 127.0.0.1:9000
python -m server --config 路径    # 指定配置文件
python -m client                 # 客户端：本地网桥 + Edge 应用模式开窗
python -m client --no-browser    # 不打开窗口（测试/排障用）
```

配置示例见 `config.example.json`；含 api_key 的 `config.json` 不进版本库。服务器数据库固定在运行目录的 `data/chatroom.db`（不在配置里），测试自己传临时路径。

## 代码导览

- `protocol.py`：协议编解码，服务端和客户端共用。帧 = 4 字节大端长度前缀 + UTF-8 JSON，上限 1 MiB；`FrameDecoder.feed()` 处理粘连与拆分。
- `server/`：服务器。
  - `config.py`：配置项与缺省值（监听地址、端口、心跳间隔、断线判定、撤回时限、模型三项）。
  - `store.py`：SQLite 数据模块，全在一把锁后面；密码 PBKDF2-HMAC-SHA256 加盐哈希；users/groups/members/messages 四张表。
  - `app.py`：主模块。`ChatServer` 负责监听、accept、在线连接表和 USERS 推送；连接断开时在控制台写一行日志（正常退出、异常断线带原因、被挤下线）。
  - `connection.py`：每个连接一个读线程 + 发送队列 + 发送线程；读线程的 socket 超时就是断线判定时间，断开原因记在 `close_reason` 上。
  - `handlers.py`：分发模块，按 type 调用处理逻辑；新消息类型在这里加一个函数并登记进 `_HANDLERS`；需要登录的请求先过 `_require_login`。
  - `log.py`：服务器控制台日志，带时间戳的单行打印。
- `client/`：客户端。
  - `core.py`：客户端核心。持 socket、心跳（10 秒 PING，连续 3 次没回包就断线）、每 2 秒重连并自动重新登录（点“恢复连接”立即重试一次）、退出登录先发 LOGOUT、`request()` 按 ref 对应请求和应答。
  - `bridge.py`：本地网桥（只听 127.0.0.1，端口自动分配）。静态页面、`POST /api/request`、`GET /api/events`（SSE）、`POST /api/logout` 和 `POST /api/reconnect` 两控制接口。
  - `__main__.py`：入口。Edge 应用模式开窗，退回 Chrome 和系统默认浏览器。
- `web/`：网页界面（样式 `css/style.css`、脚本 `js/app.js`、页面 `index.html`）。脚本是普通脚本，不构建；所有来自服务器的内容插入页面前必须转义。布局、配色、文案以 `.scratch/ai-chatroom/ui-reference/` 的参考稿为准。
- `tests/`：服务器的 TCP 协议层测试（唯一的产品测试缝隙）。`harness.py` 提供两个复用的夹具：
  - `ServerFixture`：每个测试一台临时服务器（随机端口、临时数据库，结束自动关闭清理）；在测试里 `self.make_server(**配置覆盖)` 可以再起一台（比如把 `heartbeat_timeout` 调小）。
  - `FrameClient`：按帧格式收发的测试客户端。`send_frame`/`send_raw`/`recv_frame`/`recv_until`/`drain_frames`/`expect_no_frame`/`expect_close`。注意登录成功后服务器会紧跟推送 USERS 帧，测试里用 `harness.register_and_login` 这类助手把它们消费掉。

## 术语与文档

- 命名、测试名、界面文案用 `GLOSSARY.md` 里的叫法，避开它标了 Avoid 的词。
- Issue tracker：`.scratch/<feature-slug>/`，见 `docs/agents/issue-tracker.md`。
- Triage labels：`needs-triage`、`needs-info`、`ready-for-agent`、`ready-for-human`、`wontfix`，见 `docs/agents/triage-labels.md`。
- Domain docs：`GLOSSARY.md` 与 `docs/adr/`，见 `docs/agents/domain.md`。
