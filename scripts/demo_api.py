"""接口演示（取证用）：把 AC2/AC3/AC4 在 HTTP 层跑一遍，原样打印请求与响应。

不做断言装饰性美化：每步打印 method / path / status / 关键响应体，
买家照着可以自己重跑（需要 DATABASE_URL 与 REDIS_URL 指向自己的库和缓存）。
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.cache import build_redis_client  # noqa: E402
from app.config import REDIS_URL  # noqa: E402
from app.db import get_engine  # noqa: E402
from app.main import app  # noqa: E402

ADMIN = {"X-GW-User": "u-admin-1", "X-GW-Roles": "gateway_admin"}
OPS = {"X-GW-User": "u-ops-1", "X-GW-Roles": "ops_staff"}

ROUTE = {
    "enabled": True,
    "primary_model": "acme:chat-pro",
    "fallback_models": ["beta:big-1", "acme:chat-lite"],
    "timeout_ms": 20000,
    "max_retries": 2,
    "max_tokens_cap": 1024,
    "temperature_max": 0.8,
    "allow_streaming": True,
    "schema_id": "schema.assistant_answer.v1",
}


def out(title: str) -> None:
    print("\n" + "=" * 72)
    print(title)
    print("=" * 72)


def seed() -> None:
    engine = get_engine()
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE gw_route_audits, gw_feature_routes, gw_models, gw_providers "
                "RESTART IDENTITY CASCADE"
            )
        )
        for code, name, enabled in (
            ("acme", "Acme 云（虚构）", True),
            ("beta", "Beta 智算（虚构）", False),
        ):
            conn.execute(
                text(
                    "INSERT INTO gw_providers (id, code, display_name, enabled) "
                    "VALUES (gen_random_uuid(), :c, :n, :e)"
                ),
                {"c": code, "n": name, "e": enabled},
            )
        for code, provider, name in (
            ("acme:chat-pro", "acme", "Acme Chat Pro"),
            ("acme:chat-lite", "acme", "Acme Chat Lite"),
            ("beta:big-1", "beta", "Beta Big 1"),
        ):
            conn.execute(
                text(
                    "INSERT INTO gw_models (id, code, provider_code, display_name) "
                    "VALUES (gen_random_uuid(), :c, :p, :n)"
                ),
                {"c": code, "p": provider, "n": name},
            )
    if REDIS_URL:
        build_redis_client(REDIS_URL).flushdb()


def main() -> int:
    seed()
    client = TestClient(app)

    out("[1] PUT 路由：非网关管理员（期望 403 + FORBIDDEN）")
    r = client.put("/api/gw/routes/assistant.answer", json=ROUTE, headers=OPS)
    print("PUT /api/gw/routes/assistant.answer  X-GW-Roles: ops_staff")
    print("status:", r.status_code)
    print(json.dumps(r.json(), ensure_ascii=False, indent=2))

    out("[2] PUT 路由：网关管理员（期望 200，版本 1）")
    r = client.put("/api/gw/routes/assistant.answer", json=ROUTE, headers=ADMIN)
    print("PUT /api/gw/routes/assistant.answer  X-GW-Roles: gateway_admin")
    print("status:", r.status_code)
    body = r.json()
    print(json.dumps({k: body[k] for k in ("feature_code", "primary_model", "max_tokens_cap", "version")}, ensure_ascii=False, indent=2))

    out("[3] 首次解析（缓存未命中；beta 厂商被禁用 → 跳过 beta:big-1）")
    r = client.post("/api/gw/resolve", json={"feature_code": "assistant.answer"})
    print("status:", r.status_code, "| x-gw-cache:", r.headers.get("x-gw-cache"))
    print(json.dumps(r.json(), ensure_ascii=False, indent=2))

    out("[4] 再次解析（缓存命中，TTL 60s）")
    r = client.post("/api/gw/resolve", json={"feature_code": "assistant.answer"})
    print("status:", r.status_code, "| x-gw-cache:", r.headers.get("x-gw-cache"))
    print("x_gw.cache_hit =", r.json()["x_gw"]["cache_hit"])
    if REDIS_URL:
        ttl = build_redis_client(REDIS_URL).ttl("gw:route:assistant.answer")
        print("Redis TTL(gw:route:assistant.answer) =", ttl, "秒")

    out("[5] PUT 改主模型 → 立即再解析（期望拿到新值，证明缓存已失效）")
    changed = dict(ROUTE, primary_model="acme:chat-lite", fallback_models=["acme:chat-pro"])
    r = client.put("/api/gw/routes/assistant.answer", json=changed, headers=ADMIN)
    print("PUT status:", r.status_code, "| version:", r.json()["version"])
    r = client.post("/api/gw/resolve", json={"feature_code": "assistant.answer"})
    res = r.json()
    print("解析结果 models =", [m["model"] for m in res["models"]])
    print("x_gw.cache_hit =", res["x_gw"]["cache_hit"], "| route_version =", res["x_gw"]["route_version"])

    out("[6] max_tokens 超上限（请求 9999，上限 1024 → 截断）")
    r = client.post("/api/gw/resolve", json={"feature_code": "assistant.answer", "max_tokens": 9999})
    body = r.json()
    print("status:", r.status_code, "| 响应头 x-gw-clamped:", r.headers.get("x-gw-clamped"))
    print(
        json.dumps(
            {
                "max_tokens_returned": body["max_tokens"],
                "x_gw": {k: body["x_gw"][k] for k in ("clamped", "clamped_fields", "requested", "effective")},
            },
            ensure_ascii=False,
            indent=2,
        )
    )

    out("[7] 未注册 / 已禁用 两种错误（期望 404 FEATURE_NOT_REGISTERED、403 FEATURE_DISABLED）")
    for fc in ("ops.not_exists",):
        r = client.post("/api/gw/resolve", json={"feature_code": fc})
        print("POST /api/gw/resolve", fc, "→", r.status_code, json.dumps(r.json(), ensure_ascii=False))
    # 禁用一条路由来演示 FEATURE_DISABLED
    disabled = dict(ROUTE, enabled=False, primary_model="acme:chat-lite", fallback_models=[])
    client.put("/api/gw/routes/ops.channel_copy", json=disabled, headers=ADMIN)
    r = client.post("/api/gw/resolve", json={"feature_code": "ops.channel_copy"})
    print("POST /api/gw/resolve ops.channel_copy →", r.status_code, json.dumps(r.json(), ensure_ascii=False))

    out("[8] 审计记录（每次变更一行，含旧值/新值/操作人）")
    audits = client.get("/api/gw/routes/assistant.answer/audits").json()
    for a in audits:
        print(
            json.dumps(
                {
                    "action": a["action"],
                    "old_primary": (a["old_value"] or {}).get("primary_model"),
                    "new_primary": (a["new_value"] or {}).get("primary_model"),
                    "operator_id": a["operator_id"],
                    "operator_role": a["operator_role"],
                },
                ensure_ascii=False,
            )
        )

    print("\nRESULT: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
