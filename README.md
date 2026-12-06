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
