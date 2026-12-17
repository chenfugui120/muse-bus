# Muse Bus

Muse Bus is a small HTTP task queue backed by SQLite. It uses Python's standard library and needs no third-party Python packages. Tasks move through a simple review workflow, and a returned task can be requeued for another attempt.

## Features

- Authenticated JSON API with a public health endpoint
- Per-worker pending task lookup and explicit claim/delivery/review transitions
- Review return and requeue workflow
- SQLite persistence with WAL mode
- Shell clients for general API use and worker polling
- Optional systemd unit and installer for Linux hosts

## Requirements

- Python 3.9 or newer
- `curl` for the shell clients and installer
- Linux with systemd for the optional service deployment

## Quick start

Run a local instance with a temporary database and token:

```sh
export MUSE_BUS_TOKEN='replace-with-a-long-random-secret'
export MUSE_BUS_DB="$PWD/tasks.sqlite3"
python3 muse_bus.py
```

The service listens on `127.0.0.1:8765` by default. Check health and create a task in a second terminal:

```sh
curl http://127.0.0.1:8765/health
curl -sS -X POST http://127.0.0.1:8765/tasks \
  -H "Authorization: Bearer $MUSE_BUS_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"title":"Example","body":"Process this item","worker":"xiaoer","priority":0}'
```

Set `MUSE_BUS_HOST`, `MUSE_BUS_PORT`, and `MUSE_BUS_DB` to configure the listener and database. `MUSE_BUS_TOKEN` takes precedence over `/etc/muse-bus/token`.

### Shell clients

`bus-client.sh` accepts `MUSE_BUS_URL` and `MUSE_BUS_TOKEN`:

```sh
export MUSE_BUS_URL=http://127.0.0.1:8765
./bus-client.sh next xiaoer
./bus-client.sh claim 1
./bus-client.sh deliver 1 'Completed' /path/to/output.txt
./bus-client.sh status
```

It also supports `create TITLE BODY WORKER [PRIORITY]`. `bus-worker.sh` polls a single configured worker; set `MUSE_BUS_WORKER` (defaults to `xiaoer`) and provide `MUSE_BUS_TOKEN`, or `MUSE_BUS_TOKEN_FILE` (defaults to `/etc/muse-bus/token`).

## API overview

All endpoints except `GET /health` require `Authorization: Bearer <token>`. Requests and responses use JSON. Task body and result text are limited to 200 KiB each.

| Method and path | Purpose |
| --- | --- |
| `GET /health` | Unauthenticated health check |
| `GET /status` | Counts by task state |
| `POST /tasks` | Create a task with `title`, `body`, `worker`, and optional integer `priority` |
| `GET /tasks/next?worker=NAME` | Get the oldest pending task for a worker; returns 204 if none |
| `GET /tasks/{id}` | Read task details |
| `POST /tasks/{id}/claim` | Move `pending` to `claimed` |
| `POST /tasks/{id}/deliver` | Move `claimed` to `delivered`; body: `{"result":"...","files":[]}` |
| `POST /tasks/{id}/review` | Review delivery; body: `{"verdict":"pass|return","note":"..."}` |
| `POST /tasks/{id}/requeue` | Move `returned` back to `pending` and clear the previous delivery |

Successful task creation returns 201; invalid state transitions return 409. A successful review moves a task to `reviewed`; a returned task must be explicitly requeued before it can be claimed again.

## systemd deployment

On a Linux host with systemd, run the installer as root from this directory:

```sh
sudo ./install.sh
```

The installer creates a dedicated `musebus` system user, a random token at `/etc/muse-bus/token`, a service environment file at `/etc/muse-bus/env`, and a database directory at `/var/lib/muse-bus`. The unit runs with a restricted filesystem and no added Linux capabilities. Review the script and unit for your distribution before deployment. Manage the service with `systemctl status muse-bus` and `systemctl restart muse-bus`.

## Security

- Keep the bearer token secret; do not commit it or include it in logs or shell history.
- Use a long, randomly generated token. The installer generates one and restricts its permissions.
- The service defaults to loopback. Bind to a non-loopback interface only behind an appropriate firewall and TLS reverse proxy.
- `/health` is intentionally unauthenticated; all task and status endpoints require authentication.
- Treat task contents, results, and file references as potentially sensitive application data.

## Tests

Run the local HTTP smoke test and the standard-library workflow tests (no root, systemd, or third-party Python packages required):

```sh
./test.sh
python3 -m unittest discover -s tests -v
```

Both test suites use a temporary SQLite database and a local test token. The unittest suite also covers returned-task requeueing, invalid transitions, task ordering, authentication failures, and required task fields.

---

## 中文简介

### 项目介绍

Muse Bus 是一个使用 Python 标准库和 SQLite 实现的轻量 HTTP 任务总线，无需安装第三方 Python 依赖。

### 特性

支持 Bearer Token 鉴权、按 worker 查询任务、领取与交付、审核通过或退回，以及将退回任务重新排队；SQLite 使用 WAL 模式持久化数据，并提供 shell 客户端和可选 systemd 部署配置。

### 快速开始

```sh
export MUSE_BUS_TOKEN='请替换为随机生成的长密钥'
export MUSE_BUS_DB="$PWD/tasks.sqlite3"
python3 muse_bus.py
```

默认监听 `127.0.0.1:8765`。可通过 `MUSE_BUS_HOST`、`MUSE_BUS_PORT`、`MUSE_BUS_DB` 配置服务。

### API 一览

- `GET /health`：无需鉴权的健康检查。
- `GET /status`：查询各状态任务数量。
- `POST /tasks`：创建任务。
- `GET /tasks/next?worker=名称`、`GET /tasks/{id}`：查询待处理任务或任务详情。
- `POST /tasks/{id}/claim`、`/deliver`、`/review`、`/requeue`：领取、交付、审核及退回后重新排队。除健康检查外均需 Bearer Token。

### systemd 部署

Linux systemd 主机上在仓库目录执行 `sudo ./install.sh`。脚本创建专用用户、随机令牌、数据目录并启用服务；用 `systemctl status muse-bus` 查看状态。

### 安全说明

妥善保管令牌，不要提交密钥文件。服务默认只监听回环地址；若需对外监听，应配合防火墙和 TLS 反向代理。任务内容及文件引用可能包含敏感信息。

### 测试方法

执行 `./test.sh` 运行本地 HTTP 冒烟测试；临时数据库和测试令牌会在退出时清理。
