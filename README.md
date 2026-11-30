# S5-GW-005 模型网关 · 按功能代码解析路由（首选模型 / 备用列表 / 参数上限）

仓库：<https://github.com/jack-chen-08/gw-route-resolver>（公开，克隆后按「怎么复跑」三节即可重跑全部用例）

RouteResolver + 路由管理接口 + Redis 缓存失效 + 审计记录。全部用例打**真实 PostgreSQL 16 与真实 Redis**，
不 mock 数据库、不 mock 缓存（避免"测试全绿但线上不工作"）。

## 交付物

| 文件 | 作用 |
|---|---|
| `app/resolver.py` | `RouteResolver.resolve()`：功能代码 → 有序模型链 + 参数上限 + `x_gw` |
| `app/cache.py` | `RedisRouteCache`（键 `gw:route:{feature_code}`，TTL 60s）+ 同语义内存实现 |
| `app/repository.py` | 路由读取、模型/厂商可用性查询、**带审计的写入** |
| `app/rbac.py` | 角色校验接口桩（S2-IAM 未到位时的替换点，只有一处） |
| `app/main.py` | `GET/PUT /api/gw/routes[/{feature_code}]`、`/audits`、`POST /api/gw/resolve`、`/healthz` |
| `alembic/versions/0001_*.py` | 四张表迁移，`downgrade` 可干净回退 |
| `tests/` | 27 个用例，AC1–AC4 逐条对应（见下表） |
| `scripts/run_evidence.py` | 一键重跑并生成 `EVIDENCE/` 全部原始输出 + sha256 清单 |
| `scripts/alembic_cycle.py` | 空库上 upgrade → check → downgrade → upgrade 全循环 |
| `scripts/demo_api.py` | HTTP 层全流程演示（403 / 缓存命中 / 失效 / 截断 / 审计） |

## 数据模型

`gw_providers`（厂商，`enabled=false` 即整厂下线）、`gw_models`（模型目录，编码 `provider:model`）、
`gw_feature_routes`（`feature_code` 为主键：首选模型、备用有序列表、`timeout_ms`、`max_retries`、
`max_tokens_cap`、`temperature_max`、`allow_streaming`、`schema_id`、`version`）、
`gw_route_audits`（只追加：`old_value` / `new_value` 整行快照 + 操作人 + 角色 + 时间）。

四张表均含 `id(UUID)`、`org_id`、`site_id`、`created_at`、`created_by`、`updated_at`、`deleted_at`。

## 解析语义

1. 取路由：先查 Redis（`gw:route:{feature_code}`，TTL 60s），未命中回源 PG 并回填。
2. 未注册 → `FEATURE_NOT_REGISTERED`（HTTP 404）；`enabled=false` → `FEATURE_DISABLED`（HTTP 403）。
3. 模型链 = 首选 + 备用（去重保序）；逐个检查：模型不在目录 / 模型禁用 / **所属厂商禁用** → 跳过并记入
   `x_gw.skipped_models[].reason`；全部不可用 → `NO_AVAILABLE_MODEL`（HTTP 503）。
4. 参数截断：`max_tokens > max_tokens_cap` → 截到上限；`temperature > temperature_max` → 截到上限。
   命中即在 `x_gw.clamped=true` 并列出 `x_gw.clamped_fields`，同时回响应头 `x-gw-clamped: true`。
   未传的参数保持 `null`（不替调用方填值），恰好等于上限不算截断。
5. 流式：`stream=true` 而路由 `allow_streaming=false` → `STREAMING_NOT_ALLOWED`。
6. 写路由：权限校验 → 事务内 `SELECT ... FOR UPDATE` 更新 + `version+1` + 写审计 → **提交后**删除缓存键。

## 验收标准对应（AC → 测试）

| AC | 要求 | 对应用例 | 证据 |
|---|---|---|---|
| AC1 | 未注册 / 已禁用 分别返回 `FEATURE_NOT_REGISTERED` / `FEATURE_DISABLED` | `test_ac1_unregistered_feature_code`、`test_ac1_disabled_feature_code`、`test_ac1_two_codes_are_distinguishable` | `EVIDENCE/pytest_verbose.txt`、`EVIDENCE/api_demo.txt` 第 [7] 段 |
| AC2 | PUT 后立即解析得到新值 | `test_ac2_put_invalidates_cache_immediately`、`test_ac2_api_put_takes_effect_on_next_resolve`、`test_ac2_without_invalidate_stale_value_returned`（反证）、`test_cache_key_and_ttl` | `EVIDENCE/api_demo.txt` 第 [3]–[5] 段（含 Redis TTL=60 实测） |
| AC3 | 非网关管理员 PUT 返回 403 | `test_ac3_put_without_admin_role_returns_403`、`test_ac3_put_without_any_identity_returns_403`、`test_ac3_put_as_admin_creates_route_and_audit`、`test_ac3_update_records_old_and_new_value` | `EVIDENCE/api_demo.txt` 第 [1]–[2] 段 |
| AC4 | `max_tokens` 超上限被截断且 `x_gw.clamped=true` | `test_ac4_max_tokens_clamped`、`test_ac4_within_cap_not_clamped`、`test_ac4_exact_cap_not_clamped`、`test_ac4_no_max_tokens_given_not_clamped`、`test_ac4_api_reports_clamped_in_body_and_header` | `EVIDENCE/api_demo.txt` 第 [6] 段 |

额外覆盖（不在 AC 内但需求书要求）：厂商禁用跳过（`test_provider_disabled_model_is_skipped`、
`test_primary_disabled_falls_back_to_next`）、审计旧值/新值（`test_ac3_update_records_old_and_new_value`）、
迁移可逆与零漂移（`EVIDENCE/alembic_cycle.txt`）。

## 怎么复跑（三条命令）

```bash
cd 2099_gw_route_resolver
./.venv/bin/pip install -r requirements.txt        # 已有 venv 可跳过
export DATABASE_URL='postgresql+psycopg://<user>:<pwd>@<host>:5432/<db>'
export REDIS_URL='<redis scheme>://<host>:<port>/0'
./.venv/bin/alembic upgrade head                   # 建表
./.venv/bin/python scripts/run_evidence.py         # 重跑全部用例 + 重新生成 EVIDENCE/
```

期望：最后一行 `RESULT: PASS`，且看到 `27 passed`。测试自身会建临时库（`gw_test_*`）、跑完即删，
Redis 只清理 `gw:route:*` 前缀的键，**不动你现有的库和键**。
数据库账号需有 `CREATEDB` 权限；若没有，把 `GW_TEST_ADMIN_URL` 指向可建库的账号。

单跑接口演示：`./.venv/bin/python scripts/demo_api.py`（会 **TRUNCATE 四张业务表** 并灌虚构样本，请指向专用库）。

## 环境变量

| 变量 | 作用 |
|---|---|
| `DATABASE_URL` | 应用连接串（`postgresql+psycopg://...`），必填 |
| `REDIS_URL` | 路由缓存连接串（`<redis scheme>://<host>:<port>/<db>`）。**未设置时退化为进程内缓存**，并在 `/healthz` 的 `cache_backend` 明确标出，不假装是 Redis |
| `GW_TEST_ADMIN_URL` / `GW_TEST_REDIS_URL` | 测试用的建库账号与缓存地址，缺省用 `DATABASE_URL` / `REDIS_URL` |

## 不覆盖范围（明确写清，避免验收口径分歧）

* 真实模型调用（本单只解析路由，不发推理请求）。
* IAM 真实鉴权：`app/rbac.py` 是接口桩，用 `X-GW-User` / `X-GW-Roles` 请求头模拟；接 S2-IAM 时只需替换
  `get_principal()` 一个函数。
* 熔断、限流、按模型的成本核算、调用日志归集 —— 属其他工单。
* 多实例并发写同一路由：已用行锁 + `version` 递增保证顺序，但未实现乐观锁冲突重试策略。

## 环境

Python 3.12 / PostgreSQL 16.16 / Redis 7.x / SQLAlchemy 2.0.36 / Alembic 1.14.0 / psycopg 3.2.3 /
FastAPI 0.115.6 / Pydantic 2.10.4 / redis-py 5.2.1（版本戳见 `EVIDENCE/env.txt`）。
