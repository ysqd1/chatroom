# 13: Agent 的接入信息走 .env

**What to build:** Agent 的模型接入信息（base_url、api_key、model）改到服务端的 `.env` 文件里，所有人共用这一个 Agent，界面上不做设置入口。服务器和客户端启动时先读 config.json，再用环境变量覆盖：进程环境 > `.env` > config.json > 内置默认值。细节以 spec 为准。

**Blocked by:** 12 验收测试与联调

**Status:** ready-for-human

- [x] 服务器和客户端启动时读 `.env`：工作目录下有就用它，没有就用 `--config` 指定的配置文件旁边的那一份；都没有时行为和原来一样。
- [x] 变量名是配置项名的大写（BASE_URL、API_KEY、MODEL、PORT 等）；和配置项对不上的变量忽略，值为空的不起作用；db_path 不能用变量改。
- [x] 同一项几处都有时：进程环境最优先，其次是 `.env`，最后是 config.json，再次是内置默认值。
- [x] `.env` 的解析：跳过空行和 # 开头的注释，去掉值两边成对的引号；整数配置项拿到不是整数的值时，报错里说出是哪个变量。
- [x] `.env` 不纳入版本管理；仓库里有不含 key 的 `.env.example`；`config.example.json` 不再包含模型接入信息。
- [x] 只有启动入口读 `.env` 和环境变量；只传路径的 `load_config` 只读配置文件，现有的测试和库代码不受本机 `.env` 影响。
- [x] 单元测试覆盖 `.env` 的解析、查找位置和覆盖顺序。
- [x] 真实模型冒烟测试同时认 `.env`：根目录的 config.json 或 .env 里有真实的 base_url 和 key 就运行，否则跳过。
- [x] AGENTS.md 的启动说明同步更新。
- [x] 提交前，统一检查命令（Ruff、mypy、JS 语法检查、全部测试）全部通过。
- [x] 本票的改动已提交到本地 git 仓库的工作分支。

## Comments

- 用户在 2026-11-26 决定：不做界面上的 Agent 设置，接入信息写在服务端的 `.env` 里，所有人共用这一个 Agent。
- 实现完成，统一检查命令通过，提交 fbef149（176 个测试；真实模型冒烟测试在没有 key 的工作目录里跳过，在主检出目录里单独跑通过，16 秒）。各条验收项由单元测试和命令核对。主检出目录的 .env 已按 BASE_URL、API_KEY、MODEL 写好，不在版本管理里；原来的 config.json 没动，同一项以 .env 为准。
