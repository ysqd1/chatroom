# 基于 TCP Socket 与 AI Agent 的智能聊天室

计算机网络课程设计作品。一个用 Python 标准库写的多人聊天室：服务器用 TCP Socket
通信，客户端是一个本地网页界面；聊天室里有一个 AI Agent，在消息开头 `@Agent`
它就会读当前聊天的记录、调用工具、把结果发回聊天室。

功能一览：注册登录、在线状态、私聊、群聊、离线消息与未读数、消息撤回、聊天内搜索、
全局搜索与进群、AI Agent（消息总结、待办提取、问答，带真实的工具调用记录）。

## 运行环境

- Windows 10 或 11（在 Windows 11、Python 3.12 上开发和验证）。
- Python 3.12 或更新。**只用标准库，不需要 `pip install` 任何东西。**
- 任意现代浏览器。
- 要用 Agent，需要一个智谱模型的 API key。不配也能聊天，只是 `@Agent` 会提示
  「Agent 暂时不可用（聊天功能照常）」。

## 第一次运行

1. **配置 Agent（可选）。** 把 `.env.example` 复制一份，改名为 `.env`，在里面填上
   API key。模型地址和模型名已经填好，一般不用改。
2. **启动。** 双击 `start.bat`（或在项目目录里运行 `python start.py`）。
3. 浏览器里会打开三个标签页，每个标签页是一个用户，停在登录页。**在每个标签页里
   各注册一个账号**（用户名 1 到 20 个字符，不能叫 Agent），然后开始用。
4. **结束。** 回到那个黑色窗口按回车，服务器和三个客户端一起结束。直接关掉窗口也行。

## 启动方式

### 一键启动

```
python start.py            # 一台服务器 + 三个客户端
python start.py 5          # 五个客户端
python start.py --no-browser   # 只打印每个客户端的界面地址，不开浏览器
```

- 服务器默认监听 `127.0.0.1:9000`。如果这个端口上已经有一台聊天室服务器在运行，
  脚本只启动客户端，那台服务器不会被这个窗口结束。
- 数据库是项目目录下的 `data/chatroom.db`，第一次运行时自动创建。想清空所有用户、
  群和消息：先停掉服务器，再删掉这个文件。
- 界面在**系统默认浏览器**里打开。想让每个客户端像桌面软件一样各占一个没有地址栏
  的窗口，用下面的单独启动。

### 单独启动

开两个终端，都在项目目录下：

```
python -m server            # 服务器，默认读工作目录下的 config.json 和 .env
python -m client            # 客户端：自动打开界面窗口
python -m client --no-browser   # 只打印界面地址，不开窗口
```

`python -m client` 用 Edge 的应用模式打开一个独立窗口（没有地址栏和标签页）；找不到
Edge 时改用 Chrome，再不行用系统默认浏览器。一台电脑上开几个客户端，就是几个用户。

## 配置

配置有两个来源，都不进 git：

| 文件 | 放什么 |
| --- | --- |
| `config.json` | 监听地址、端口、各种时限。从 `config.example.json` 复制 |
| `.env` | Agent 的模型接入信息：`BASE_URL`、`API_KEY`、`MODEL`。从 `.env.example` 复制 |

两项都没有时全部用默认值，照样能启动（只是 Agent 不可用）。

| 配置项 | 默认值 | 含义 |
| --- | --- | --- |
| `HOST` | `127.0.0.1` | 服务器监听地址 |
| `PORT` | `9000` | 服务器端口；客户端也用它找到服务器 |
| `HEARTBEAT_INTERVAL` | `10` | 客户端每隔多少秒发一次心跳 |
| `HEARTBEAT_TIMEOUT` | `30` | 服务器多少秒没收到任何数据就判定断线 |
| `RECALL_WINDOW` | `120` | 消息发出后多少秒内可以撤回 |
| `MODEL_TIMEOUT` | `60` | 调用模型一次最多等多少秒 |
| `BASE_URL` | 无 | 模型接口地址（OpenAI 兼容的 chat completions 接口） |
| `API_KEY` | 无 | 模型的 API key |
| `MODEL` | 无 | 模型名 |

**同一个配置项写在好几处时**，按这个顺序取先遇到的：进程的环境变量 > `.env` >
`config.json` > 内置默认值。变量名就是上面的大写名；`config.json` 里用小写
（`host`、`port`、`recall_window`……）。`.env` 先找当前工作目录下的，没有再用
`--config` 指定的配置文件旁边的那一份。所有登录的用户共用这一个 Agent；API key
只在服务器上用，不会下发给客户端。

## 使用说明

- **私聊**：点左侧导航栏的通讯录（只列在线的人），点一个人就打开和他的私聊。私聊在
  发出第一条消息之后才出现在聊天列表里。
- **群聊**：聊天页右上角的按钮新建群聊，除了自己至少再选两个人。群详情抽屉里可以
  拉人、退群。
- **聊天列表**：有未读数、最后一条消息的预览，可以按「未读 / 私聊 / 群聊」筛选。
- **全局搜索**：侧栏顶部的搜索框（快捷键 Ctrl K），一次搜群聊、用户和消息记录；
  搜到的群可以直接加入，搜到的用户可以打开私聊，搜到的消息点一下就跳过去。
- **聊天内搜索**：聊天窗口右上角的放大镜，在当前聊天里搜，结果逐条定位和高亮。
- **撤回**：鼠标移到自己 2 分钟内发的消息上，点「撤回」。
- **Agent**：消息以 `@Agent` 开头就会触发（点输入框旁的 `@Agent` 按钮可以直接插入）。
  聊天里会显示「Agent 正在处理 @某某的请求」，回复出现后可以展开看每一步工具调用。
- **断线**：顶部出现「连接已断开，正在重连…」横幅，恢复后自动消失；别人下线时，
  他头像旁的在线标识变灰。

## 测试

```
python check.py
```

依次运行 Ruff、Ruff Formatter、mypy、`node --check`（检查网页脚本）和全部单元测试，
任何一项失败就以非零码退出。前三项和 Node 是**开发工具**，运行聊天室不需要它们；
要跑检查得先装上（`pip install ruff mypy`，另装 Node.js）。

也可以单独跑某一部分：

```
python -m unittest discover                    # 只跑测试
python -m unittest tests.test_acceptance_flows # 四条验收流程，每一步都有中文说明
python -m unittest tests.test_agent            # Agent 的触发、工具调用、并发、降级
```

测试在服务器的 TCP 协议层上做：测试程序就是真实的客户端，用 socket 连上服务器、
按帧收发消息，模型用本地的假模型服务代替。根目录有含真实 key 的 `.env` 或
`config.json` 时，会多跑一个真实模型的冒烟测试（一次真实的 `@Agent 总结`），否则跳过。

## 常见问题

- **双击 `start.bat` 后窗口一闪就关。** 多半是没装 Python，或者 `python` 不在 PATH 里。
  装好 Python（安装时勾选 *Add python.exe to PATH*）再试，或者在项目目录里运行
  `py -3 start.py`。
- **提示端口 9000 上已经有服务器在运行。** 说明已经开着一台，这次只起了客户端。
  想换端口：在 `config.json` 里改 `port`（客户端读的是同一份配置）。
- **`@Agent` 回复「Agent 暂时不可用（聊天功能照常）」。** 模型没接通：检查 `.env`
  里的 `API_KEY`、`BASE_URL`、`MODEL`。改完要重启服务器才生效。聊天功能不受影响。
- **浏览器没有自动打开。** 黑色窗口里打印了每个客户端的界面地址，手动打开即可。
- **想让局域网里别的电脑也能连。** 服务器那边把 `config.json` 的 `host` 改成
  `0.0.0.0`，其他电脑的 `config.json` 里把 `host` 写成服务器的 IP。通信没有加密，
  只在可信的网络里这么做（这个场景没有测试过）。

## 目录结构

```
start.py / start.bat     一键启动
check.py                 统一检查命令
protocol.py              协议编解码（服务器和客户端共用）
server/                  服务器
  app.py                 监听、在线连接表、聊天列表与推送
  connection.py          每个连接的读线程、发送队列和发送线程
  handlers.py            按消息类型分发到各个处理函数
  store.py               SQLite 数据模块
  agent.py               Agent 任务循环和两个工具
  model.py               调用 OpenAI 兼容的模型接口
  config.py              配置
client/                  客户端
  core.py                客户端核心：TCP 连接、心跳、重连
  bridge.py              本地网桥：只听本机回环地址的小型网页服务
web/                     网页界面（index.html、css/style.css、js/app.js）
tests/                   服务器的 TCP 协议层测试和假模型服务
docs/设计说明.md          设计思路、协议、关键代码索引、测试和演示步骤
```

## 文档

- [docs/设计说明.md](docs/设计说明.md)：设计思路、通信协议、关键代码索引、测试过程、
  演示步骤。写说明文档和 PPT 可以直接从这里取材料。
- [.scratch/ai-chatroom/spec.md](.scratch/ai-chatroom/spec.md)：需求规格（用户故事和
  实现决策），`.scratch/ai-chatroom/issues/` 是对应的 13 张工单。
- [GLOSSARY.md](GLOSSARY.md)：术语表。
