# Team Harness

可独立部署的任务执行骨架，运行时仅使用 Python 标准库。首版提供 HTTP API、SQLite 持久化、登记工具、执行回执和显式验收。默认仅监听本机，令牌供部署维护者使用。员工账号、项目隔离、模型和业务工具后续接入。

## 本机启动

需要 Python 3.12 或更新版本。

```sh
export HARNESS_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
python3 -m team_harness
```

另一个终端需要设置同一令牌。用 `GET /health` 验证启动，用带鉴权的 `GET /tools` 查看已登记工具。

```sh
curl -fsS http://127.0.0.1:8080/health
curl -fsS -H "Authorization: Bearer $HARNESS_TOKEN" http://127.0.0.1:8080/tools
```

## 服务器启动

先用已授权的 Git 凭据克隆仓库。Docker Compose 部署命令：

```sh
git clone https://github.com/ma-yuaner/team-harness.git
cd team-harness
umask 077
test -f .env || printf 'HARNESS_TOKEN=%s\n' "$(openssl rand -hex 32)" > .env
docker compose up -d --build
curl -fsS http://127.0.0.1:8080/health
```

端口绑定服务器的回环地址。可以通过 SSH 本地端口转发试用。SQLite 存在 Compose 的 `harness-data` 卷。升级时保留卷并先备份，应用进程采用单实例。

## 任务接口

除健康检查外请求均带 `Authorization: Bearer <token>`。

| 接口 | 请求 |
|---|---|
| `GET /health` | 进程健康 |
| `GET /tools` | 工具名称列表 |
| `POST /tasks` | `{"title":"检查部署连通性"}` |
| `GET /tasks` | 最近 100 个任务 |
| `GET /tasks/{id}` | 当前 revision、状态和事件 |
| `POST /tasks/{id}/commands` | 提交工具动作或验收 |

以新建任务返回的 ID 和 revision 执行一个技术检查动作：

```json
{"kind":"run_tool","key":"digest-1","revision":1,"tool":"text_digest","arguments":{"text":"team-harness"}}
```

结果进入 `awaiting_review`。使用返回的新 revision 验收：

```json
{"kind":"review","key":"review-1","revision":2,"decision":"accept"}
```

同一任务同键同请求返回原回执。参数变化或旧 revision 返回 409。工具输入只用于执行，任务事件只保存摘要结果。

## 一起维护

使用个人分支提交 PR，把工具范围、失败语义和验证证据写进 PR。运行 `python3 -m unittest discover -s tests -v` 后再合并。实现边界、表字段和工具接入次序见 [协作与架构](docs/architecture.md)。

## 用自然语言运行一次工具

保持本机服务运行。每次实测先通过 `POST /tasks` 新建一条 `ready` 任务。
在客户端终端设置本机服务令牌：

```sh
export HARNESS_TOKEN="$TOKEN"  # 如果当前终端把服务令牌保存在 TOKEN 中
```

### 使用 OpenAI API

```sh
python3 -m team_harness.ask --auth api <任务ID> '请计算文本 team-harness 的 SHA-256 指纹和字节数'
```

客户端终端还需要设置 `OPENAI_API_KEY`。默认模型是 `gpt-6.2-sol`，可通过
`HARNESS_MODEL` 指定有权调用的模型。服务端无需设置 API Key。

客户端先读取任务状态，然后把提示词和工具定义发给 OpenAI Responses API。
只在模型返回一条有效的 `text_digest` 调用时，才向本机任务提交工具指令。
预期返回 `awaiting_review`、版本 2 和 `bytes: 12`，随后可沿用任务接口验收。
模型调用只做一轮，工具执行继续使用原有服务端的注册表、参数检查和回执。

### 使用 ChatGPT 账号

用 `codex login status` 确认显示 `Logged in using ChatGPT`。如需登录，
运行 `codex login` 并在浏览器完成登录。为这条路径另建一条 `ready` 任务：

```sh
python3 -m team_harness.ask --auth codex <任务ID> '请计算文本 team-harness 的 SHA-256 指纹和字节数'
```

此模式使用 Codex CLI 的账号授权，由 Codex 返回结构化工具指令，
Harness 仍通过本地 HTTP 执行工具。账号模式默认沿用 Codex CLI 的模型配置，
也可通过 `HARNESS_MODEL` 指定账号可用的模型。GPT-6.2 需要 Codex CLI 0.166.0 或更新版本。

### 使用 DeepSeek API

在客户端终端设置 `DEEPSEEK_API_KEY`，另建或选用一条 `ready` 任务。

```sh
python3 -m team_harness.ask --auth deepseek <任务ID> '请计算文本 team-harness 的 SHA-256 指纹和字节数'
```

该模式通过 DeepSeek Chat Completions 的工具调用接口生成指令，默认模型是
`deepseek-flash`。可通过 `HARNESS_MODEL` 指定另一个可用的 DeepSeek 模型。
预期回执包含 `bytes: 12`、`awaiting_review` 和版本 2。

## V3 携程综合日报联调

`ctrip_daily_report` 只查携程单日综合报表。用明确日期，例如
「查 2026-12-05 的携程综合日报」。模型只接收问题和工具定义，报表请求由
Harness 服务发出。V3 沿用维护者共享令牌，供本机联调。部署给员工前需接入
员工身份并在服务器执行工具及数据范围授权。

在**服务进程**设置 `HARNESS_REPORT_URL` 为获准的 HTTPS 报表接口地址，路径后无需附加查询参数。
同时配置上游正式发放的凭证。如果 API 支持 Bearer token，使用
`HARNESS_REPORT_BEARER`。如果 API 只认浏览器会话 cookie，经公司批准可使用
`HARNESS_REPORT_COOKIE` 做短期联调。二选一，会话过期需更换。
请先确认上游支持 HTTPS 及相应认证，默认不会向 HTTP 或重定向目标发送凭证。

启动 V3 服务并使用带令牌的 `GET /tools` 查看工具名。新建任务后，可先用
现有 `/commands` 接口直测工具：

```json
{"kind":"run_tool","key":"report-1","revision":1,"tool":"ctrip_daily_report","arguments":{"date":"2026-12-05"}}
```

首次成功响应包含 `report` 正文和待验收的任务。SQLite 只保存工具名、
日期、渠道和任务回执。重试同一指令返回已保存的回执；若要重新取数，请创建新任务。
报表原始字段及业务错误响应需在现场联调后确认。

## 登记多个数据库

在服务端将 `HARNESS_DATA_CATALOG` 指向一个 JSON 文件。示例中库名、表名和字段名都需要
替换成已确认的业务口径。每日视图对每个日期最多返回一行，指标列须为数值。

```json
{
  "flights": {
    "description": "机票数仓，负责出票量",
    "driver": "postgresql",
    "connection_env": "HARNESS_FLIGHTS_DB",
    "metrics": {
      "tickets": {
        "description": "按业务日期汇总的出票量",
        "relation": "reporting.flight_daily",
        "date_column": "business_date",
        "value_column": "ticket_count"
      }
    }
  },
  "hotels": {
    "description": "酒店数仓，负责间夜量",
    "driver": "mysql",
    "connection_env": "HARNESS_HOTELS_DB",
    "metrics": {
      "room_nights": {
        "description": "按业务日期汇总的间夜量",
        "relation": "reporting.hotel_daily",
        "date_column": "business_date",
        "value_column": "room_nights"
      }
    }
  }
}
```

- PostgreSQL 安装 `python3 -m pip install 'psycopg[binary]'`，连接变量填 PostgreSQL DSN。
- MySQL 安装 `python3 -m pip install pymysql`，连接变量填 JSON，支持
  `host`、`port`、`user`、`password`、`database`、`ssl_ca`。
- SQLite 可用于本地联调，`driver` 写 `sqlite`，连接变量填数据库文件路径。

给每个真实数据库配置获准的只读账号，并把连接变量留在服务端。
模型读到目录中的来源名、指标名和业务描述，负责选择来源、指标和明确日期。
服务端只运行配置好的单日指标查询，凭证、连接参数和结果正文不发送给模型。
在 V3 服务上先创建新任务，再例如运行：

```sh
python3 -m team_harness.ask --auth codex <任务ID> '查询 2026-12-05 的出票量'
```

首次成功回执的 `data` 字段返回来源、指标、日期和值。正文值不写入任务记录。
`status: no_data` 表示该日期无记录。工具只覆盖登记的指标，需要更多指标时继续扩充目录。
此入口沿用维护者共享令牌，仅用于具备目录内全部指标权限的维护者联调。

日指标需要先筛选再汇总时，可在指标配置中设置 `"aggregate": "sum"` 和
`"filters": {"状态字段": "固定值"}`。筛选值和日期通过数据库参数绑定。
没有匹配记录的日期返回 `no_data`。MySQL 配置也支持 `ssl_disabled`，
仅在公司批准的非 TLS 入口上使用 `true`。

## V4 网页查询任务台

服务端配置 `HARNESS_TOKEN`、`HARNESS_DATA_CATALOG` 和目录引用的只读连接变量。
设置 `DEEPSEEK_API_KEY` 后，若已获准把每日指标摘要写入本地任务库，
设置 `HARNESS_WORKBENCH_SAVE_RESULTS=1` 启用后台执行。可用
`HARNESS_WORKBENCH_MODEL` 指定模型，默认 `deepseek-flash`。

用具备对应数据库驱动的 Python 启动服务。例如本机联调可沿用先前的 MySQL 虚拟环境：

```sh
data/v3-demo/mysql-venv/bin/python -m team_harness --port 8082 --database data/v4/tasks.sqlite3
```

打开 `http://127.0.0.1:8082/workbench`，输入维护者令牌，再提交一个含
`YYYY-MM-DD` 日期的单日指标问题。后台独立执行，同一个任务库可以重新读回结果、
来源和验收记录。数据库中的任务摘要包含问题、日期、指标、来源和结果值。
真实库和模型凭证留在服务进程；模型接收问题和目录说明，查询结果由服务端直接展示。
留存开关只影响网页后台任务，原任务 API 沿用原有策略。

后台执行使用单实例。服务重启会重新领取中断的任务，外部只读查询可能重跑。
退回会保存原因；补充问题或重试可在页面用原问题创建新任务。
页面面向维护者联调，访问范围沿用共享令牌。目标机器上线前需要验证模型及数据库
网络、数据目录和持久任务库，并为远程访问配置获准的私有入口。
