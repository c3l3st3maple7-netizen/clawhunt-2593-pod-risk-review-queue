# S6-POD-009 · 内容风险标红复核队列（创始人播客栏目）

为「会员空间平台」创始人播客栏目实现的**风险标红复核队列**：个人 IP 内容助手产出的 AI 草稿标红，或员工手动添加的标红，统一进入 `content_risk_flags` 队列，由员工逐条处理，并为授权闸门提供 open 数量。

- 技术栈：Python 3.11+（CI 矩阵 3.11 / 3.12）/ FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16
- 全部样例转写稿与标红数据均为**虚构**内容（fictional），不含任何真实个人信息或企业信息
- AI 输出**只进复核队列**，本模块**不对外发送**、**不自动删改节目**、**不计算任何金额**

## 运行与测试

```sh
pip install -r requirements.txt

# A. 自带本地 PG16 集群（沙箱环境）
sh scripts/test.sh

# B. 任意 Docker 环境：起一个 postgres:16.4，再跑同一套检查
docker compose up -d db
DATABASE_URL='postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55432/qa_2593' \
  SKIP_PG_START=1 sh scripts/test.sh
```

`scripts/test.sh` 会重建目标 schema（QA 库专用）、执行 `alembic upgrade head` 与 `alembic check`，再跑 ruff / mypy / pytest。CI（GitHub Actions，`postgres:16.4` service，Python 3.11/3.12 矩阵）执行同样的步骤，见 `.github/workflows/ci.yml`。

手动应用迁移：

```sh
export DATABASE_URL='postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55640/qa_2593'
python -m alembic upgrade head
```

迁移文件：`migrations/versions/0001_initial.py`（`alembic check` 校验模型与迁移零漂移）。

## 数据模型

`content_risk_flags`（业务表统一含 `id UUID` / `org_id` / `site_id` / `created_at` / `created_by` / `updated_at` / `deleted_at` 软删除）：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `episode_id` | UUID (FK → podcast_episode.id) | 所属节目 |
| `source` | `ai` / `staff` | 标红来源 |
| `risk_type` | `third_party_info` / `undisclosed_business_data` / `unauthorized_brand` / `other` | 风险类型 |
| `start_sec` / `end_sec` | int | 转写稿时间区间，`end_sec >= start_sec` |
| `transcript_excerpt` | varchar(500) | 转写稿摘录 |
| `ai_confidence` | float, 可空 | 0–1 |
| `status` | `open` / `removed` / `authorized` / `false_positive` | 处理状态 |
| `resolution_note` | varchar(500), 可空 | 处理说明（`false_positive` 必填） |
| `authorization_id` | UUID, 可空 | 授权书模块提供的授权记录（`authorized` 必填） |
| `resolved_by` / `resolved_at` | | 处理人与处理时间 |

幂等键 `episode_id + source + start_sec + risk_type` 由**部分唯一索引** `uq_content_risk_flags_idempotency`（`WHERE deleted_at IS NULL`）在数据库层强制，导入使用 `INSERT ... ON CONFLICT DO NOTHING`，因此重复导入、并发重试都不会产生重复记录。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/admin/podcast/episodes/{id}/risk-flags` | 批量导入（1–200 条），返回 `{inserted, skipped, total}` |
| GET | `/api/admin/podcast/episodes/{id}/risk-flags?status=` | 列表，按 `start_sec` 升序 |
| PATCH | `/api/admin/podcast/risk-flags/{flag_id}` | 处理：`removed` / `authorized` / `false_positive` / `open`（重开） |
| GET | `/api/admin/podcast/episodes/{id}/authorization-gate` | `{passed, open_count, counts}`，存在 open 标红即 `passed: false` |
| POST | `/api/admin/podcast/episodes` | 样例/种子用节目桩（正式环境由节目模块写入） |
| GET | `/healthz` | 存活探针 |

### 请求示例

```sh
EP=$(curl -s -X POST 'http://127.0.0.1:8000/api/admin/podcast/episodes?slug=ep-fictional' | python -c 'import sys,json;print(json.load(sys.stdin)["id"])')

curl -s -X POST "http://127.0.0.1:8000/api/admin/podcast/episodes/$EP/risk-flags" \
  -H 'Content-Type: application/json' -d @samples/risk-flags-sample.json
# {"inserted":3,"skipped":0,"total":3}
# 再次导入同一批 → {"inserted":0,"skipped":3,"total":3}

curl -s "http://127.0.0.1:8000/api/admin/podcast/episodes/$EP/authorization-gate"
# {"episode_id":"…","passed":false,"open_count":3,"counts":{"open":3,"removed":0,"authorized":0,"false_positive":0}}
```

### 422 业务错误码

| code | 触发条件 |
| --- | --- |
| `SOURCE_INVALID` / `RISK_TYPE_INVALID` | 枚举外取值（附 `index`，整批不落库） |
| `SEC_RANGE_INVALID` | `end_sec < start_sec` |
| `AUTHORIZATION_REQUIRED` | `status=authorized` 但未关联授权书 |
| `NOTE_REQUIRED` | `status=false_positive` 但说明为空/空白 |
| `STATUS_INVALID` | 非法状态取值 |
| `EPISODE_NOT_FOUND` / `FLAG_NOT_FOUND` | 不存在、已软删除或不属于当前租户（统一 404） |

## 租户与身份

认证由网关注入，本模块从请求头读取租户上下文：`X-Org-Id`（默认样例组织）、`X-Site-Id`、`X-Staff-Id`（默认 `staff`，写入 `resolved_by`）。跨 `org_id` 访问一律 404，不泄露资源存在性。

## 对接点

- **AI 内容助手**：由上游调用导入接口写入 `content_risk_flags`，本单只接收与复核；AI 不直接对外发送、不自动删改节目。
- **授权书模块**：`authorization_id` 由授权模块提供，本单只校验其存在性，不校验授权书内容。
- **授权闸门**：节目发布/对外流程读取 `authorization-gate`，`passed: false` 时阻断。

## 数据与安全（Data handling and safety）

- 所有样例转写稿、标红 JSON 与测试数据均为**虚构**（fictional）；仓库中不含真实姓名、联系方式、企业信息。
- 本模块不引入任何向境外发送数据的第三方 SDK，运行时不发起任何出站请求（`tests/test_privacy.py` 扫描 import 与凭据形态字符串）。
- AI 输出的标红只进复核队列；导入不改变任何节目状态，也不发送通知。
- 不记录、不计算金额；无支付/结算字段。

## 测试结果

见 `docs/test-results.txt`（真实运行输出）与 `docs/reproduce.md`（离线 / 真实 PG16.4 / CI 三层复现步骤）。
