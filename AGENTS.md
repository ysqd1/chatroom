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
python start.py                 # 一键启动：一台服务器 + 三个客户端，界面在系统默认浏览器里各开一个标签页（双击 start.bat 同效）
python -m server                 # 服务器：读工作目录 config.json、.env 和进程环境（后者覆盖前者），默认监听 127.0.0.1:9000
python -m server --config 路径    # 指定配置文件
python -m client                 # 客户端：本地网桥 + Edge 应用模式开窗
python -m client --no-browser    # 不打开窗口（测试/排障用）
```

配置示例见 `config.example.json`（监听和时限）和 `.env.example`（Agent 的模型接入信息：BASE_URL、API_KEY、MODEL；所有人共用这一个 Agent，界面上没有设置入口）。含 key 的 `config.json` 和 `.env` 不进版本库。变量名是配置项名的大写，优先级是进程环境 > `.env` > config.json > 内置默认值；`.env` 先找工作目录下的，没有再用 `--config` 指定的配置文件旁边的那一份。服务器数据库固定在运行目录的 `data/chatroom.db`（不在配置里），测试自己传临时路径。

## 代码导览

- `start.py` / `start.bat`：一键启动脚本，不是产品代码。读每个客户端打印的「界面地址」，用 `webbrowser.open` 交给系统默认浏览器；等服务器自己的「已启动」输出，不去连接它（免得它的日志里多一行断线）。
- `protocol.py`：协议编解码，服务端和客户端共用。帧 = 4 字节大端长度前缀 + UTF-8 JSON，上限 1 MiB；`FrameDecoder.feed()` 处理粘连与拆分。
- `server/`：服务器。
  - `config.py`：配置项与缺省值（监听地址、端口、心跳间隔、断线判定、撤回时限、模型接入四项：base_url、api_key、model、单次请求超时 model_timeout）。工单 13 加了 `.env` 支持：`read_env_file` 解析一个 .env 文件，`find_env_file` 找它（工作目录优先，其次 `--config` 指定的配置文件旁边），`apply_env` 用变量覆盖配置（变量名是配置项名的大写），`load_settings` 是启动入口用的组合（`.env` 之后再合并进程环境）。只传路径的 `load_config` 不读环境变量，所以现有测试不受本机 `.env` 影响；`tests/test_config.py` 覆盖解析、查找位置和覆盖顺序。
  - `store.py`：SQLite 数据模块，全在一把锁后面；密码 PBKDF2-HMAC-SHA256 加盐哈希；users/groups/members/messages 四张表。建群（`create_group`）、找/建两人私聊（`open_private`，查找和创建在同一把锁里，私聊固定两名成员并标 is_private）、拉人（`add_members`：发起人必须是成员，私聊抛 `PrivateGroupError`，用户不存在全都不加，已在群内的跳过，全都在群里抛 `MembersAllInsideError`；新成员行记下加入时群里已有的最大消息编号 `join_after_msg_id`）、进群（`join_group`：自己进非私聊群并返回群名，群不存在或已无成员抛 `GroupNotFoundError`，私聊抛 `PrivateGroupError`，已是成员抛 `AlreadyMemberError`，`join_after_msg_id` 的记法和拉人一致）、退群（`leave_group`：删成员行，私聊不能退）、发消息（`post_message`：Agent 的最终回复带 reply_to 和 tool_trace——工具调用记录以 JSON 存在这条消息上，读出来时还原成 `reply_to`/`trace` 字段）、拉记录（`history`，带 after/before/limit，只返回该成员可见记录——`msg_id` 大于自己成员行 `join_after_msg_id` 的消息）、撤回（`recall_message`：时限内只有发送者本人能撤回，成功即清空原文并标记已撤回）、聊天内搜索（`search_messages`：只在可见记录里找，子串匹配、英文字母不区分大小写，已撤回的消息和系统提示、加入前的消息不出现在结果里，按时间倒序带 limit）、全局搜索（`search_global`：消息段按成员行的 `join_after_msg_id` 在全部参加的聊天里找并带所在聊天的显示名称，群聊段是名称匹配、还有成员的非私聊群带人数和 is_member，用户段是名称匹配的注册用户不含自己和 Agent，三段各有条数上限；在线状态不在这层，handlers 按 `online_names` 补）、群成员和用户查询也都在这里；涉及某个聊天的请求先过 `assert_group_member`（群不存在抛 `GroupNotFoundError`，非成员抛 `NotMemberError`），拉记录、聊天列表预览、聊天内搜索和全局搜索的消息段走锁内版本 `_member_filter_locked`；撤回的越权/超时/重复各抛 `NotSenderError`/`RecallExpiredError`/`AlreadyRecalledError`。旧库缺列时 `_migrate` 补 `join_after_msg_id`。工单 06 加了已读位置和未读数的读写（`mark_read`：只前进不后退，位置真的变化才返回真；`unread_count`：只数可见记录里已读位置之后的消息，即既大于已读位置也大于 `join_after_msg_id`），规则见 spec 的「离线消息与未读数」。
  - `app.py`：主模块。`ChatServer` 负责监听、accept、在线连接表和 USERS 推送；`chat_list_for` 组装一个用户的聊天列表（预览规则在 `preview_text`，私聊对每个人显示的都是对方的名字，最后一条消息取 `last_visible_message`——只看该成员能看到的，排序也按它），`push_chats` 向在线成员推 GROUPS；`self.agent` 是 Agent 任务队列（`AgentRunner`，关闭服务器时先停任务再关数据库）；连接断开时在控制台写一行日志（正常退出、异常断线带原因、被挤下线）。工单 06 之后，聊天列表的每一项带未读数和已读位置，新消息和已读位置变化都会推 GROUPS。
  - `connection.py`：每个连接一个读线程 + 发送队列 + 发送线程；读线程的 socket 超时就是断线判定时间，断开原因记在 `close_reason` 上；服务器正在关闭时迟到的帧按 sqlite3.Error 记日志并断开，读线程不带着异常死掉。
  - `handlers.py`：分发模块，按 type 调用处理逻辑；新消息类型在这里加一个函数并登记进 `_HANDLERS`；需要登录的请求先过 `_require_login`。现在有 CREATE_GROUP（建群 + 系统提示）、OPEN_PRIVATE（找/建私聊，创建不产生消息也不推送，不能和自己或 Agent 私聊）、JOIN_GROUP（进群：成功发系统提示“某某 加入了群聊”，MSG 和 GROUPS 发给包括新成员在内的全部在线成员，ACK 带群聊编号和群名；拒绝时什么都不变）、ADD_MEMBERS（拉人：成功发系统提示“某某 邀请 甲、乙 加入了群聊”，MSG 和 GROUPS 发给包括新成员在内的全部在线成员；拒绝时什么都不变）、LEAVE_GROUP（退群：系统提示只发给留下的成员，退群的人另推一份 GROUPS 让列表去掉这个群）、SEND（先入库再投递 MSG；文本以 @Agent 开头时交给 `server.agent` 的 `submit_if_trigger` 发起 Agent 任务）、RECALL（撤回：成功后向这个聊天的在线成员先推 RECALLED 再推 GROUPS，预览随之变成撤回说明）、SEARCH（scope 必须是 chat 或 global，关键词 1 到 50 个字符，成功应答 SEARCH_RESULT；scope=chat 只返回该聊天的消息，groups/users 恒为空；scope=global 返回 messages/groups/users 三段，用户段每人带 online 标记）、GET_HISTORY（每批最多 100 条、512 KiB，只返回请求者的可见记录）。工单 06 加了 MARK_READ（客户端确认已读：只把已读位置推进到上报的编号）。
  - `agent.py`：Agent 模块（工单 10、11）。触发规则 `is_agent_trigger`：去开头空白后以 @Agent 开头（英文不分大小写）、后面紧跟空白或到结尾；`AgentRunner` 在线程池里跑任务，同一个聊天里不同发起人并发、同一个发起人排队，服务器关闭时 `shutdown` 停收新任务。任务循环 `run_agent_task` 按 scope → tool×N → generate → done 推 AGENT_STATUS（每帧带 group_id、task_id、initiator，tool 帧另带 tool_call），最终回复 `post_agent_message`（kind=agent，带 reply_to 和 trace），模型没文字发“Agent 没有返回内容”、模型不可用发“Agent 暂时不可用（聊天功能照常）”的系统提示。工具 `read_history`（limit 默认 50 上限 200，可选 before）和 `search_history`（keyword、limit 默认 20）在服务器上真实执行，范围绑死当前聊天里发起人的可见记录，撤回的消息不返回；每次调用留一条记录（tool、args、summary、in_scope、latency_ms），进 AGENT_STATUS、控制台日志和消息的 trace。一个任务最多 6 轮工具调用。
  - `model.py`：模型模块。`call_model` 按 OpenAI 兼容的 chat completions 接口请求配置里的 base_url（失败重试一次，仍失败抛 `ModelError`），请求带工具定义、关闭思考模式（thinking.type=disabled）、超时用 `model_timeout`；`parse_reply` 从应答里取出文字和工具调用（参数是 JSON 字符串，解析失败按没有参数处理）。
  - `log.py`：服务器控制台日志，带时间戳的单行打印。
- `client/`：客户端。
  - `core.py`：客户端核心。持 socket、心跳（10 秒 PING，连续 3 次没回包就断线）、每 2 秒重连并自动重新登录（点“恢复连接”立即重试一次）、退出登录先发 LOGOUT、`request()` 按 ref 对应请求和应答（成功应答是 ACK 或 SEARCH_RESULT，失败是 ERROR；除 LOGIN 外的请求都要等核心连上后才能发）。
  - `bridge.py`：本地网桥（只听 127.0.0.1，端口自动分配；网桥实例挂在 HTTP 服务器对象上，同一个进程里多个网桥互不串）。静态页面、`POST /api/request`、`GET /api/events`（SSE）、`POST /api/logout` 和 `POST /api/reconnect` 两控制接口；最近一次 GROUPS 推送会回放给新订阅的事件流，页面刷新后靠它恢复聊天列表。
  - `__main__.py`：入口。Edge 应用模式开窗，退回 Chrome 和系统默认浏览器。
- `web/`：网页界面（样式 `css/style.css`、脚本 `js/app.js`、页面 `index.html`）。脚本是普通脚本，不构建；所有来自服务器的内容插入页面前必须转义。布局、配色、文案以 `.scratch/ai-chatroom/ui-reference/` 的参考稿为准。工单 03 接上了：GROUPS 驱动聊天列表、新建群聊弹窗（LIST_USERS 的 `users` 字段给全量用户和在线状态）、聊天窗口的消息流（GET_HISTORY 最近一页 + 向上滚动用 before 翻页）、输入区（SEND、Enter 发送、自动增高、1600 字起显示字数）。工单 04 接上了：通讯录点人 `openPrivateChat`（OPEN_PRIVATE，第一条消息之前聊天列表里没有它，本地放一个占位条目让窗口立刻打开）、私聊窗口显示对方名字和“私聊”、空私聊的提示文案、聊天详情抽屉 `renderDrawer`（Agent + 成员列表）。工单 07 接上了：撤回——自己发的 text 消息悬停出现“撤回”（超过 `RECALL_WINDOW_MS` 显示“已超过 2 分钟”），点了发 RECALL、按应答弹轻提示；RECALLED 推送把已加载消息流里的那条原地替换成撤回说明，没打开过的聊天靠 GET_HISTORY 的 recalled 标记。工单 05 接上了：群聊抽屉的“+ 拉人”和“退群”——拉人弹窗 `openAddMembersModal` 只列不在群里的用户（没有候选时显示“所有用户均已在群内”），`confirmAddMembers` 发 ADD_MEMBERS、成功后轻提示；退群先弹确认（文案在 `renderDrawer` 里填），`confirmLeaveGroup` 发 LEAVE_GROUP，成功后清掉本地消息缓存、从聊天列表移除并切到下一个聊天；系统提示和新成员的聊天列表都靠服务器的 MSG / GROUPS 推送。工单 08 接上了：聊天内搜索——顶部按钮展开搜索条（输入框、“第几条 / 共几条”、上一条、下一条、关闭），输入停顿 300ms 或按 Enter 发 SEARCH（scope=chat），命中列表按时间倒序来自服务器；命中的消息正文里关键词包 `<mark>` 高亮，当前那条 `scrollIntoView` 并加 `highlight-flash` 闪一下，上一条/下一条循环切换，还没加载的命中用 before 翻页加载出来再定位（`locateMatch`）；没有结果显示“0 条结果”，关闭或切换聊天时清掉关键词和高亮。工单 09 接上了：全局搜索——侧栏顶部的搜索框（`globalSearchInput`，有内容显示清除按钮、没内容显示“Ctrl K”提示，Ctrl K 切到聊天页并聚焦）输入停顿 300ms 或按 Enter 发 SEARCH（scope=global），应答按关键词校验防串台；有结果时侧栏换成三段（群聊 `renderGlobalSearchResults`：群名和人数、“加入”/“进入”按钮，点加入发 JOIN_GROUP、轻提示“已加入「群名」”、放本地占位条目并打开聊天；用户段：头像带在线状态标识、“在线”/“离线”、“私聊”按钮；消息记录段：所在聊天名称、时间、“发送者：内容”片段，命中处高亮，点击 `selectChat(group_id, msg_id)` 定位高亮，没加载的消息靠 `locateMatch` 翻页）；三段全空显示“未找到与「关键词」相关的内容”，点任何一条结果都先 `clearGlobalSearch` 回到聊天列表再打开目标。工单 10 接上了：Agent——AGENT_STATUS 推送驱动消息流末尾的处理中行（`handleAgentStatus` 维护 `processingByChat`，脉冲圆点、“Agent 正在处理 @某某的请求”、阶段文字、已发生的工具调用，done 后消失）；Agent 回复（kind=agent）由 `renderAgentMarkdown` 先转义再排版（加粗、列表、行内代码、带复制按钮的代码块），上方“回复 @发起人”，下方工具调用过程 `buildTraceCard` 默认收起（“已检索 N 条历史消息 · X ms”），点开按 `openTraces` 展开每一步的序号、工具名、“可读范围内”标记、耗时、参数和结果摘要。工单 06 接上：聊天列表的未读圆标和导航栏的未读总数（`displayUnread`）、「未读」筛选；打开聊天时 `catchUpUnread` 把已读位置之后的消息分批全部取回，全部显示后由 `markDisplayedRead` 发 MARK_READ；停留在聊天里时新消息显示出来就立即标记已读。
- `tests/`：服务器的 TCP 协议层测试（唯一的产品测试缝隙）。`harness.py` 提供两个复用的夹具：
  - `ServerFixture`：每个测试一台临时服务器（随机端口、临时数据库，结束自动关闭清理）；在测试里 `self.make_server(**配置覆盖)` 可以再起一台（比如把 `heartbeat_timeout` 或撤回时限 `recall_window` 调小）。
  - `FrameClient`：按帧格式收发的测试客户端。`send_frame`/`send_raw`/`recv_frame`/`recv_until`/`drain_frames`/`expect_no_frame`/`expect_close`。注意登录成功后服务器会紧跟推送 USERS 和 GROUPS 帧，测试里用 `tests.test_auth` 的 `register_and_login`/`login`（已把两种推送都消费掉）和 `tests.test_group_chat` 的 `make_group`/`quiet`/`next_chats` 这类助手保持断言前的干净状态；私聊的夹具在 `tests.test_private_chat`（`open_private`、`send_private_message`，及自带 make_pair 的三个测试类）；`tests.test_recall` 的 `send_message`/`recall`/`get_history` 会按 ref/msg_id 匹配应答，中途插进来的推送留在积压队列里；`tests.test_member_mgmt` 的 `add_members`/`leave_group`/`invite_notice`/`leave_notice`/`fetch_history` 覆盖拉人退群和可见记录（注意 MSG 推送和随后的 GROUPS 是两帧，先断言哪一个就把另一个留给积压队列，别在 `next_chats` 前先 `quiet`）；`tests.test_search` 的 `search` 发 scope=chat 的 SEARCH 并按 ref 匹配 SEARCH_RESULT 或 ERROR；`tests.test_global_search` 的 `search_global` 是 scope=global 的同款（应答带 messages/groups/users 三段，消息条目带 group_id 和 chat_name），`tests.test_join_group` 的 `join_group`/`join_notice` 覆盖进群；`tests.test_unread` 覆盖未读数和已读位置（`mark_read`/`get_history_after`/`read_everything`/`next_chats_read_to` 按应答收帧，覆盖聊天列表未读、MARK_READ、离线重登、多于一页拉全清零、实时已读、被拉进群的人未读只算加入后的可见记录）。工单 10 加了三样：`tests.fake_model.py` 的 `FakeModel` 是按脚本应答的假模型服务（OpenAI 兼容接口，记录收到的每个请求，可设 delay、fail_status/fail_times），`tests.test_agent` 的 `attach_script_model` 起一台并把它接进服务器的配置（改运行中的 `server.config`），`collect_flow` 把一个任务的 AGENT_STATUS 序列和最终消息收齐到 done；`tests/test_agent.py` 覆盖触发规则、阶段顺序、两个工具真实执行（看假模型收到的 tool 结果：read_history 可读范围和默认 50 条，search_history 只搜当前聊天、默认最多 20 条、已撤回消息和系统提示不进结果）、Agent 回复可被聊天内搜索和全局搜索找到、可读范围、降级提示和并发排队；`tests/test_smoke_real.py` 是可选的真实模型冒烟测试，根目录的 config.json 或 .env 里有真实的 key 才运行，否则自动跳过。注意 Agent 的帧在触发消息之后立刻开始到达，`send_text` 一类的助手都按 ref 等应答，把插进来的推送留给积压队列。工单 12 加了 `tests/test_acceptance_flows.py`：任务书要求的四条验收流程各一个测试（三个客户端同时在线、私聊与群聊、异常断线加心跳超时、群里 @Agent 完成一次完整任务并展示真实工具调用），从头到尾按协议帧走一遍；每个步骤用 `step()` 往控制台打一行中文说明，`python -m unittest discover` 的整段输出可以直接当报告里“测试过程”的素材；三个人在线的组装在 `three_clients_online`（甲乙丙登录并把 USERS 推送收干净），建群在 `make_flow_group`，心跳超时那段在同一个测试里另起一台 `heartbeat_timeout=1` 的服务器、乙丙靠 PING 保持在线。

## 术语与文档

- 命名、测试名、界面文案用 `GLOSSARY.md` 里的叫法，避开它标了 Avoid 的词。
- Issue tracker：`.scratch/<feature-slug>/`，见 `docs/agents/issue-tracker.md`。
- Triage labels：`needs-triage`、`needs-info`、`ready-for-agent`、`ready-for-human`、`wontfix`，见 `docs/agents/triage-labels.md`。
- Domain docs：`GLOSSARY.md` 与 `docs/adr/`，见 `docs/agents/domain.md`。
