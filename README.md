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

## V5 模拟开发交付

设置 `HARNESS_DEVELOPMENT_DEMO=1`，然后启动服务，在 `/workbench` 选择「开发演练」。
默认使用本机 Codex CLI 的 ChatGPT 登录会话，先判断需求，再生成模拟项目的代码。
用 `codex login status` 确认登录。默认使用 `gpt-6.2-sol`，可通过
`HARNESS_DEVELOPMENT_CODEX_MODEL` 换成账号支持的模型。此模式无需 API Key 或公司数据库。

- 提交「把任务状态改得更合理」，预期是「需补充」，并且不会修改代码。在原任务里回复追问后可继续，历史保留追问和回复。
- 提交「给任务列表加状态筛选，支持待验收、已接受和已退回」，预期进入「待验收」。
  页面显示 Codex 执行者、产品判断、生成的差异、独立测试输出和验收入口。

Harness 校验生成的代码，写入临时项目，并从固定验收用例运行测试。
提交给模型的是演练需求和合成项目片段。真实项目、凭证和业务数据无需参与。
`HARNESS_DEVELOPMENT_EXECUTOR=fixture` 可运行早期的预设离线演练，
用来检查页面及任务状态。当前 Codex 演练只覆盖模拟任务列表的状态筛选。

### 从需求系统交接需求

在需求系统需求看板对一条已保存的需求选择「导出给参谋长」。回到任务台，
展开「导入需求系统需求」，选择该 JSON 并核对内容，再点击「导入并开始评估」。
导入由当前维护者发起，演练只修改模拟项目。同一需求 ID 和版本重复导入会打开原任务；
同版本内容发生冲突时会提示核对。任务详情可查看来源版本和收到的原文。
导入不会调用需求系统服务或更新需求系统状态。启用 Codex 时，仅用合成或已获准交给模型的需求演练。

### 从对话使用工具

打开 `/workbench`，直接在对话框说明想做什么。Codex 可答复讨论、提交单日查数任务，
或者读取及处理已登记的需求系统需求。任务结果和验收证据在「任务与验收」查看。
单日取数仍须开启 V4 的数据配置。开发动作仍限制在 V5 的模拟项目。

本机演练可把 `HARNESS_DEMAND_INTAKE_SNAPSHOTS` 指向存放已获准的需求系统导出件目录，
例如之前准备的模拟目录。启动后可以说「读取需求系统需求 TASK-DEMOFILTER」。
只读会展示指定需求；明确要求处理且指明需求时才提交任务。
本版本读取本地导出件，尚未接通线上需求系统 API。聊天上下文保留在当前页面，任务证据由服务端保存。

## V6 手机需求收件箱

个人试用仍使用维护者令牌。网页上方的「通知」列出新需求、追问和交付，
点击可定位原任务。在任务中回复「按这个做」即可交给后台；范围仍模糊时保留追问。
离开网页后任务继续，结果回到同一个任务。默认只支持登记一台推送设备。

### 需求系统转发

在 Harness 设置 `HARNESS_DEVELOPMENT_DEMO=1` 和一把独立的
`HARNESS_DEMAND_INGRESS_TOKEN`（`openssl rand -hex 32`）。
在配套的需求系统版本设置同一把入口令牌，以及
`HARNESS_DEMAND_URL`（例如本机联调的 `http://127.0.0.1:8086/inbox/demand`）。
Harness 仍需独立的 `HARNESS_TOKEN` 用于页面登录。需求系统启用后只转发新登记的正式需求。
同一版本重送只产生一条通知和一条任务。解除配置即停转发，表中已有回执保留。
本机验证可先使用 `HARNESS_DEVELOPMENT_EXECUTOR=fixture`，再切为
`codex` 实测模型判断、生成和测试。锁屏推送配置不影响网页收件箱。

### 手机锁屏推送

在能持续运行的主机中安装 `python3 -m pip install -r requirements-mobile.txt`。
用一个权限受限的私有目录保存推送密钥。在该目录执行 `vapid --gen` 生成密钥，
并用 `vapid --applicationServerKey` 取得公钥。已有密钥时沿用同一对，不重新生成。
服务端设置 `HARNESS_PUSH_PRIVATE_KEY`（私钥 PEM 的绝对路径）、
`HARNESS_PUSH_PUBLIC_KEY`（applicationServerKey 输出的值）和
`HARNESS_PUSH_SUBJECT`（例如 `mailto:admin@example.com`）。

在手机可访问的固定 HTTPS 地址打开 `/workbench`。iPhone 用户先把网页添加到主屏幕，
再从图标打开。登录后在「通知」点「开启手机推送」并授权。
锁屏消息只含通用提醒，点击后跳转对应的任务，内容在授权后读取。
同一服务当前只保管一台设备的订阅，重新订阅会替换旧设备。推送服务接受消息与手机实际
展示是两个状态，实际锁屏行为须用目标手机验证。

## V6 图片报表调查

配置后，需求系统的正式需求可带 PNG 或 JPEG 原图进入 Harness，触发只读调查。
结果在「任务与验收」中显示原图、命中依据、仓库提交、知识版本、字典查询结果和拟改清单。
含图片的需求使用 v2 格式，原有纯文字交接继续使用 v1。

### 在本机配置

1. 复制或维护 `examples/report-investigation/project.json` 作为项目清单。
   `projects` 中的每项登记仓库和知识路径绑定、报表检索线索及允许读取的字典。
   仓库应为有权限的本地 Git 检出，查询依据为其当前 HEAD，工作区未提交内容不参与调查。
2. 将业务资料和技能 Markdown 保存在登记的知识根目录。
   可以用 Obsidian 打开同一个目录。知识入口按项目登记，任务会记下加载文件的 SHA-256。
   技能的 `- 验收：` 行进入验收计划，项目文件的 `- 验证原则：` 和 `- 发布规则：` 行进入项目依据。
3. macOS 主机用 `swiftc team_harness/report_ocr.swift -o data/report-ocr` 编译本地 OCR。
   其他环境可绑定自有 OCR 可执行文件，契约是接收单个图片路径并以 UTF-8 向 stdout 输出识别文本。
   图像由本地适配器处理，当前调查流程无需模型账号。
4. 在已有 Harness 启动环境中设置以下变量。MySQL 连接 JSON 使用 `0600` 权限，
   沿用本项目的 `data/v3-live/setup_demo_catalog.py` 录入方式。启动解释器需能导入 `pymysql`。

```sh
export HARNESS_REPORT_PROJECTS="$PWD/examples/report-investigation/project.json"
export HARNESS_REPORT_KNOWLEDGE="$PWD/examples/report-investigation"
export HARNESS_REPORT_REPOSITORY="/path/to/authorized/example-report-repo"
export HARNESS_REPORT_OCR="$PWD/data/report-ocr"
export HARNESS_REPORT_DB_FILE="$PWD/data/v3-live/demo_catalog.connection.json"
```

5. 需求系统继续使用与 Harness 配对的入口令牌和 `HARNESS_DEMAND_URL`，另设置
   `HARNESS_DEMAND_IMAGES=1`。先给正式需求绑定截图再提交。之后补图会形成新的来源版本，
   同版本内容相同则复用任务。每个版本独立保留证据。
6. 从需求系统提交报表截图和一句增加平台的需求。在 Harness 打开来源原图和只读调查结果。
   项目、脚本或平台无法唯一判断时，可在调查任务中补充，随后复跑。

当前只读技能覆盖「按平台编码筛选、通过登记字典映射名称」的发送类 Python 报表，
并能识别固定分类排序。涉及其他取数结构、动态名单或未登记的发布路径时需要补充项目规则。
第 8–12 项的代码写入、真实数据预览和审批发布由后续工作接入。
已经部署的需求系统实例要启用此功能，需更新其服务端版本并设置图片转发开关。

### 开放式只读调查和手机验收

向现有 Harness 启动环境追加以下配置。使用获准处理该项目资料的 Codex 登录，
并在同一终端确认 `codex login status`。`HARNESS_REPORT_MODEL_SHARE=1` 表示允许把该任务原话、
OCR 文字及选中的项目知识、代码片段和查询结果交给配置的模型。
运行时只由 Harness 调用登记的搜索、代码片段读取和业务字典工具。图片、连接文件和凭据留在本机。
开放调查每轮最多九次模型决策。需要补充时保留已取得的证据，补充后重新只读调查。

```sh
export HARNESS_REPORT_MODEL=gpt-6.2-sol
export HARNESS_REPORT_MODEL_SHARE=1
```

1. 更新并重启 Harness 与需求系统。配置「在本机配置」所列项目路径，需求系统设置
   `HARNESS_DEMAND_IMAGES=1`，并把 `HARNESS_DEMAND_URL` 指向服务端可访问的
   Harness `/inbox/demand` HTTPS 地址，继续使用两端匹配的独立入口令牌。
2. 在手机打开 Harness 的固定 HTTPS `/workbench` 地址。iPhone 添加到主屏幕后，
   从图标打开、登录，在「通知」启用 Web Push 并授予系统权限。首次配置 VAPID 和服务端
   推送变量见上面的「手机锁屏推送」。若通知打开了一个新窗口，按页面提示登录。
3. 在手机的需求系统新建正式需求，先绑定日报截图，原话写「这个表，把示例平台，也加进去」。
   等待 Harness 提醒，打开原任务，确认状态为「等待你的指令」。
4. 点击「开始调查」，可离开页面。收到下一条通知后，打开原任务查看脚本、编码、变更计划
   和「调查步骤与证据」。这一步是只读计划验收。
5. 再发一条陌生类型的报表需求，比如给另一张报表增加退款金额。确认模型会按证据改变调查路线。
   源资料缺少退款口径时，应回传已定位的内容和具体问题，在原任务补充后继续调查。

手机端锁屏实收需要使用目标手机在实际 HTTPS 地址验收。手机收件、下令和回传的本机 HTTP
联调与实际推送送达分别验证。

## 原生 iPhone 收件箱

[打开原生 App 工程和装机说明](ios/README.md)。SwiftUI App 通过独立手机凭据访问
Harness，同一份任务记录支持通知、原图、调查指令、需求补充和验收。
配置 APNs 后可收到系统通知，并从通知直接打开原任务。

### 日报开发与预览

`HARNESS_REPORT_DELIVERY=fixture` 启用已登记 OTA 日报的隔离开发和合成预览。
该模式需要 `numpy`、`pandas`、`matplotlib`。在手机接受调查计划后，点「开始开发与测试」；
如果尚未接受，点「接受计划并开始开发」。重复点击会复用同一命令；进程中断后会重跑隔离预览。
回到同一任务查看差异、校验结果和图片。

`HARNESS_REPORT_DELIVERY=live` 改用真实日报数据。启动时另设
`HARNESS_REPORT_BID_FILE` 指向获准的 demo_metrics 只读 MySQL JSON 文件，
并设置 `HARNESS_REPORT_PREVIEW_DATE=YYYY-MM-DD`。选择示例平台有数据的业务日期，现场流程仍只读。
本阶段仅支持已核对的 OTA 日报脚本基线，隔离生成补丁及预览。发版和正式报表发送保留独立流程。

### 合成验收后申请真实数据复验

保持 `HARNESS_REPORT_DELIVERY=fixture`，同时为服务配置
`HARNESS_REPORT_BID_FILE`（可先指向尚未录入的文件）。使用现有 Python 环境录入：

```sh
./data/v3-demo/mysql-venv/bin/python -m team_harness.setup_demo_metrics
```

默认保存到 `data/v3-live/demo_metrics.connection.json`。如果当前终端有获准复用且指向
demo_metrics 的 `HARNESS_FLIGHTS_DB`，可加 `--from-existing-env`。凭据只用于本机后台服务。
原任务合成结果已接受后，刷新任务并点「用真实数据复验」。未指定日期时，
Harness 在最近 30 个完整业务日内找该平台最新有数据的一天。两个版本的验收记录分别留存。

### 正式发布适配器

发布入口由项目维护者根据已确认的运行部署链登记。项目配置可增加 `publication`，
包含 `target`（运行环境）、`procedure`（实际动作）、`evidence`（调度或发布依据）、
`adapter_env`（指向绝对路径可执行文件的环境变量名）。没有登记或未通过本地发版演练时，
工作台不会提供正式批准按钮。OTA 日报示例未预填正式入口。

适配器在 stdin 接收 JSON，分别接受 `publish` 与 `verify`。
`publish` 接收 `operation_id`、`target`、`baseline`、`result_sha256`、`path`、`patch`；
部署后返回同一操作 ID、`status: deployed`、运行脚本的 `result_sha256` 与 `receipt`。
适配器须以操作 ID 去重，并在写入前核对实际部署基线、目标和权限。
`verify` 只读，不带补丁。返回同一操作 ID 和 `pending`、`unknown` 或 `verified`；
`verified` 必须包含匹配的运行脚本摘要、可追溯的 `report_reference` 与 `platform_found: true`。
回执不明或进程中断时，通过同一操作 ID 只读对账，Harness 不自动重试发布。

## V7 需求系统分类与模型切换

设置 `HARNESS_V7_DEMAND_ROUTING=1` 后，需求系统的图文和纯文本来件统一先入箱，再排队分类。
历史任务保留原状态，打开任务可人工补分类。分类结束后，从网页或 iPhone 下达只读调查指令。
通用判断方法见 [任务分类与调查](docs/demand-routing.md)，每个项目的仓库、知识入口和工具权限
通过现有 `HARNESS_REPORT_PROJECTS` 配置绑定。

| 服务端配置 | 用途 |
|---|---|
| `HARNESS_V7_INTAKE_MODEL_SHARE=1` | 授权模型读取来件标题、原文、补充说明和附件 OCR 摘要 |
| `HARNESS_REPORT_MODEL_SHARE=1` | 授权调查模型读取已登记的项目资料 |
| `HARNESS_REPORT_MODEL` | 调查与来件分类默认使用的 Codex 模型 |
| `DEEPSEEK_API_KEY` 与 `HARNESS_WORKBENCH_MODEL` | 服务端 DeepSeek 凭据与模型 |
| `HARNESS_V7_DEEPSEEK_INTAKE=1` | 已授权 DeepSeek 处理来件分类资料时开启 |

项目调查使用 DeepSeek 时，本次可访问的项目配置均需有 `"deepseek_share": true`。
为数据分析或异常排查开放已登记的指标时，在相应项目加入 `"metric_sources": ["数据目录中的来源 ID"]`。
指标工具使用 `YYYY-MM-DD` 业务日期。若数据库的日期列存为 `YYYYMMDD`，在该指标配置中设置
`"date_format": "compact"`。
网页与 iPhone 按任务共享主模型和兜底开关，任务详情显示实际调用记录。切换从下一次执行生效。

## 公开版示例

项目配置与脚本使用合成示例。可在具有 Git 历史的示例项目中使用
`examples/report-investigation/daily_report.py` 练习日报调查和隔离补丁。
数据库说明使用公开示例表。真实连接需由部署者提供适配后的项目配置和凭据。
需求导出使用 `system: demand_intake`，本地快照目录配置使用
`HARNESS_DEMAND_INTAKE_SNAPSHOTS`。iOS 签名需配置自己的 Team 和 Bundle ID。

## 经营会价值判断

在仓库根目录用已授权的会前摘要运行。先创建本地 data 目录。指定 --discover 时只提供 meeting、as_of、facts，模型自行发现事项。已有事项则增加 items 编号与文本映射，省略 --discover。仅会前材料和所选范围内有效的已批准规则进入 Codex。输出文件须使用新名称。

```sh
mkdir -p data
python3 -m team_harness.meeting_brief rank examples/meeting/signals.json data/brief.json --discover --scope demo --model gpt-6.2-astra
```

每项可选立即处理、计划处理、持续观察、不处理或待补证。核对回执中的事项编号后记录纠偏。以下以 I1 为例。

```sh
python3 -m team_harness.meeting_brief feedback data/brief.json I1 不处理 --reason '影响已经消除' --condition '已恢复且无后续责任'
```

命令输出本地案例路径。原因或条件缺失时只留单次记录。经有权人员确认后用 approve 案例路径 范围 开始日 结束日 登记，日期用 YYYY-MM-DD。后续 rank 指定相同 --scope 时按会前日期加载。使用 replay 新回执 案例路径 核对同一输入的处置选择，compare 回执 排序答案 核对完整顺序。每条命令均使用 python3 -m team_harness.meeting_brief 前缀。发现模式自行分配编号，跨次发现须先按内容核对事项。仅生成工作建议。

## 项目知识问答

服务端指定 HARNESS_CHAT_PROJECT 为已登记项目 ID，在 HARNESS_REPORT_PROJECTS 对应项目中设置 chat_knowledge 为 true，授权后设置 HARNESS_REPORT_MODEL_SHARE=1。沿用 knowledge_root_env、knowledge、skill 登记和 HARNESS_DEVELOPMENT_CODEX_MODEL。接入前确认该实例的访问者均可查看此项目摘录。

普通对话进入回复分支后查询授权文档。以「问公司：」开头可直接查询。按词和中文相邻双字匹配，最多取五段，模型返回编号后由服务端附原文及文件行号。引用编号仅校验范围。知识缺口按项目、原问题及原因在任务数据库旁的 .knowledge.sqlite3 文件中累计，受控本地保存。关闭项目 chat_knowledge 并重启可停用。

## 按公司独立运行

每家公司首次执行 init，后续每次显式指定公司编号。并行运行时选择不同端口。

```sh
python3 -m team_harness.company example init
python3 -m team_harness.company example status
python3 -m team_harness.company example search "收入定义"
python3 -m team_harness.company example serve --port 8081
```

默认目录为 `~/.team-harness/workspaces/example/`。将授权的 Markdown 放入 knowledge，在 permissions/profile.json 的 documents 登记相对路径（每份最多 32 KiB）。sources 使用 HARNESS_DATA_CATALOG 或 COMPANY_DB_ 开头的变量名，值为 data-sources 下的相对文件路径。模型共享 model_share 默认关闭，授权后才能启用。使用本空间 permissions/token 登录，runtime 保存任务库。不要提交私有目录。

通过 `python3 -m team_harness.company example meeting --help` 查看会议操作。输入和输出相对 cases，反馈和回放案例相对 memory，批准时 scope 必须等于公司编号，已确认规则放入 decisions。历史资料需单独导入，无自动同步。旧启动命令不切换空间。此机制按进程选择配置，同一系统用户仍可读取多个空间。
