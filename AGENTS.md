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
  - `store.py`：SQLite 数据模块，全在一把锁后面；密码 PBKDF2-HMAC-SHA256 加盐哈希；users/groups/members/messages 四张表。建群（`create_group`）、找/建两人私聊（`open_private`，查找和创建在同一把锁里，私聊固定两名成员并标 is_private）、发消息（`post_message`）、拉记录（`history`，带 after/before/limit）、撤回（`recall_message`：时限内只有发送者本人能撤回，成功即清空原文并标记已撤回）、已读（`mark_read`：把成员的已读位置推进到客户端上报的编号，只前进不后退，返回位置是否变化；`unread_count` 算已读位置之后的消息数量）、群成员和用户查询也都在这里；涉及某个聊天的请求先过 `assert_group_member`（群不存在抛 `GroupNotFoundError`，非成员抛 `NotMemberError`），撤回的越权/超时/重复各抛 `NotSenderError`/`RecallExpiredError`/`AlreadyRecalledError`。
  - `app.py`：主模块。`ChatServer` 负责监听、accept、在线连接表和 USERS 推送；`chat_list_for` 组装一个用户的聊天列表（预览规则在 `preview_text`，每个聊天带真实未读数和已读位置），`push_chats` 向在线成员推 GROUPS（新消息和已读位置变化都会触发）；连接断开时在控制台写一行日志（正常退出、异常断线带原因、被挤下线）。
  - `connection.py`：每个连接一个读线程 + 发送队列 + 发送线程；读线程的 socket 超时就是断线判定时间，断开原因记在 `close_reason` 上；服务器正在关闭时迟到的帧按 sqlite3.Error 记日志并断开，读线程不带着异常死掉。
  - `handlers.py`：分发模块，按 type 调用处理逻辑；新消息类型在这里加一个函数并登记进 `_HANDLERS`；需要登录的请求先过 `_require_login`。现在有 CREATE_GROUP（建群 + 系统提示）、OPEN_PRIVATE（找/建私聊，创建不产生消息也不推送，不能和自己或 Agent 私聊）、SEND（先入库再投递 MSG，不在线的成员不投递）、MARK_READ（客户端确认已读：只把已读位置推进到上报的编号，位置变化时向这个人自己推 GROUPS）、RECALL（撤回：成功后向这个聊天的在线成员先推 RECALLED 再推 GROUPS，预览随之变成撤回说明）、GET_HISTORY（每批最多 100 条、512 KiB）。
  - `log.py`：服务器控制台日志，带时间戳的单行打印。
- `client/`：客户端。
  - `core.py`：客户端核心。持 socket、心跳（10 秒 PING，连续 3 次没回包就断线）、每 2 秒重连并自动重新登录（点“恢复连接”立即重试一次）、退出登录先发 LOGOUT、`request()` 按 ref 对应请求和应答。
  - `bridge.py`：本地网桥（只听 127.0.0.1，端口自动分配；网桥实例挂在 HTTP 服务器对象上，同一个进程里多个网桥互不串）。静态页面、`POST /api/request`、`GET /api/events`（SSE）、`POST /api/logout` 和 `POST /api/reconnect` 两控制接口；最近一次 GROUPS 推送会回放给新订阅的事件流，页面刷新后靠它恢复聊天列表。
  - `__main__.py`：入口。Edge 应用模式开窗，退回 Chrome 和系统默认浏览器。
- `web/`：网页界面（样式 `css/style.css`、脚本 `js/app.js`、页面 `index.html`）。脚本是普通脚本，不构建；所有来自服务器的内容插入页面前必须转义。布局、配色、文案以 `.scratch/ai-chatroom/ui-reference/` 的参考稿为准。工单 03 接上了：GROUPS 驱动聊天列表、新建群聊弹窗（LIST_USERS 的 `users` 字段给全量用户和在线状态）、聊天窗口的消息流（GET_HISTORY 最近一页 + 向上滚动用 before 翻页）、输入区（SEND、Enter 发送、自动增高、1600 字起显示字数）。工单 04 接上了：通讯录点人 `openPrivateChat`（OPEN_PRIVATE，第一条消息之前聊天列表里没有它，本地放一个占位条目让窗口立刻打开）、私聊窗口显示对方名字和“私聊”、空私聊的提示文案、聊天详情抽屉 `renderDrawer`（Agent + 成员列表；私聊没有拉人/退群按钮，群聊的拉人退群归工单 05）。工单 07 接上了：撤回——自己发的 text 消息悬停出现“撤回”（超过 `RECALL_WINDOW_MS` 显示“已超过 2 分钟”），点了发 RECALL、按应答弹轻提示；RECALLED 推送把已加载消息流里的那条原地替换成撤回说明，没打开过的聊天靠 GET_HISTORY 的 recalled 标记。工单 06 接上了：未读数与已读——聊天列表未读绿色圆标和导航栏未读总数都超过 99 显示“99+”（`displayUnread` 对正打开的聊天算 0，`formatUnreadCount` 管 99+），“未读”筛选只留有未读的聊天；打开聊天时 `catchUpUnread` 按已读位置用 GET_HISTORY(after, 每批 100) 把未读分批取回、全部显示后才由 `markDisplayedRead` 发 MARK_READ；停留在聊天里时 `handleIncomingMessage` 每收到一条新消息显示出来就立即 MARK_READ。
- `tests/`：服务器的 TCP 协议层测试（唯一的产品测试缝隙）。`harness.py` 提供两个复用的夹具：
  - `ServerFixture`：每个测试一台临时服务器（随机端口、临时数据库，结束自动关闭清理）；在测试里 `self.make_server(**配置覆盖)` 可以再起一台（比如把 `heartbeat_timeout` 或撤回时限 `recall_window` 调小）。
  - `FrameClient`：按帧格式收发的测试客户端。`send_frame`/`send_raw`/`recv_frame`/`recv_until`/`drain_frames`/`expect_no_frame`/`expect_close`。注意登录成功后服务器会紧跟推送 USERS 和 GROUPS 帧，测试里用 `tests.test_auth` 的 `register_and_login`/`login`（已把两种推送都消费掉）和 `tests.test_group_chat` 的 `make_group`/`quiet`/`next_chats` 这类助手保持断言前的干净状态；私聊的夹具在 `tests.test_private_chat`（`open_private`、`send_private_message`，及自带 make_pair 的三个测试类）；`tests.test_recall` 的 `send_message`/`recall`/`get_history` 会按 ref/msg_id 匹配应答，中途插进来的推送留在积压队列里；未读数与已读的夹具在 `tests.test_unread`（`mark_read`/`get_history_after`/`read_everything`），注意新消息触发的 GROUPS 可能带着还没确认的未读先到、MARK_READ 触发的推送随后才把已读位置推进，等已读位置的断言要用 `recv_until` 按内容匹配而不是收下一条 GROUPS。

## 术语与文档

- 命名、测试名、界面文案用 `GLOSSARY.md` 里的叫法，避开它标了 Avoid 的词。
- Issue tracker：`.scratch/<feature-slug>/`，见 `docs/agents/issue-tracker.md`。
- Triage labels：`needs-triage`、`needs-info`、`ready-for-agent`、`ready-for-human`、`wontfix`，见 `docs/agents/triage-labels.md`。
- Domain docs：`GLOSSARY.md` 与 `docs/adr/`，见 `docs/agents/domain.md`。
