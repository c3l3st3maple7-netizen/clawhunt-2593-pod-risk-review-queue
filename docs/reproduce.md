# 复现步骤（Reproduction）

三层验证，均可从干净环境复现；不需要外网数据源，不需要任何真实个人信息。

## 第 1 层：离线确定性检查（不需要数据库）

```sh
python -m ruff check --force-exclude app tests
python -m mypy app tests
```

期望：`All checks passed!` / `Success: no issues found`。

## 第 2 层：本地真实 PostgreSQL 16.4（TCP + SCRAM）

```sh
# 方式 A：沙箱自带的本地集群
sh scripts/test.sh

# 方式 B：任意 Docker 环境
docker compose up -d db
DATABASE_URL='postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55432/qa_2593' SKIP_PG_START=1 sh scripts/test.sh
```

`scripts/test.sh` 会先重建 QA schema（仅测试库），再依次：

1. 方式 A 下 `scripts/pg_start.sh` 在本机 127.0.0.1:55640 启动 PostgreSQL 16.4 集群（`password_encryption=scram-sha-256`，`pg_hba.conf` 为 `host … scram-sha-256`，即真实密码认证而非 trust）；方式 B 则连接你提供的 `DATABASE_URL`。
2. `scripts/reset_db.py`：重建 `public` schema。
3. `python -m alembic upgrade head`：用 Alembic 迁移建表（验证迁移文件可独立建库）。
4. `python -m alembic check`：比对模型与迁移，期望 `No new upgrade operations detected.`。
5. `ruff check` / `mypy` / `pytest -v`。

测试通过 `DATABASE_URL`（默认 `postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55640/qa_2593`）连真实 PG，覆盖并发导入、软删除、租户隔离与 422/404 路径。

## 第 3 层：CI（GitHub Actions + postgres:16.4 service）

`.github/workflows/ci.yml` 在 `ubuntu-latest` 上以 `postgres:16.4` 服务容器执行与第 2 层相同的步骤（`alembic upgrade head` → `alembic check` → ruff → mypy → pytest），并输出真实日志。运行记录见仓库 Actions 页。

## 已执行的实测输出

见 `docs/test-results.txt`。
