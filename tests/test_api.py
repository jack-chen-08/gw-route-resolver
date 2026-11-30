"""AC3 + 管理接口：非网关管理员 PUT 返回 403；管理员写成功、缓存失效、审计落库。"""
from __future__ import annotations

ADMIN = {"X-GW-User": "u-admin-1", "X-GW-Roles": "gateway_admin"}
OPS = {"X-GW-User": "u-ops-1", "X-GW-Roles": "ops_staff"}

ROUTE = {
    "enabled": True,
    "primary_model": "acme:chat-pro",
    "fallback_models": ["acme:chat-lite"],
    "timeout_ms": 15000,
    "max_retries": 1,
    "max_tokens_cap": 2048,
    "temperature_max": 1.0,
    "allow_streaming": False,
    "schema_id": "schema.assistant_answer.v1",
}


def test_ac3_put_without_admin_role_returns_403(client, seeded) -> None:
    r = client.put("/api/gw/routes/assistant.answer", json=ROUTE, headers=OPS)
    assert r.status_code == 403
    body = r.json()
    assert body["code"] == "FORBIDDEN"
    assert body["detail"]["required_role"] == "gateway_admin"


def test_ac3_put_without_any_identity_returns_403(client, seeded) -> None:
    r = client.put("/api/gw/routes/assistant.answer", json=ROUTE)
    assert r.status_code == 403


def test_ac3_put_as_admin_creates_route_and_audit(client, seeded, db) -> None:
    r = client.put("/api/gw/routes/assistant.answer", json=ROUTE, headers=ADMIN)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["feature_code"] == "assistant.answer"
    assert body["primary_model"] == "acme:chat-pro"
    assert body["version"] == 1

    audits = client.get("/api/gw/routes/assistant.answer/audits").json()
    assert len(audits) == 1
    a = audits[0]
    assert a["action"] == "create"
    assert a["old_value"] is None
    assert a["new_value"]["primary_model"] == "acme:chat-pro"
    assert a["operator_id"] == "u-admin-1"
    assert a["operator_role"] == "gateway_admin"


def test_ac3_update_records_old_and_new_value(client, seeded) -> None:
    client.put("/api/gw/routes/assistant.answer", json=ROUTE, headers=ADMIN)

    changed = dict(ROUTE, primary_model="acme:chat-lite", max_tokens_cap=4096)
    r = client.put("/api/gw/routes/assistant.answer", json=changed, headers=ADMIN)
    assert r.status_code == 200
    assert r.json()["version"] == 2

    audits = client.get("/api/gw/routes/assistant.answer/audits").json()
    assert [a["action"] for a in audits][:2] == ["update", "create"]
    latest = audits[0]
    assert latest["old_value"]["primary_model"] == "acme:chat-pro"
    assert latest["new_value"]["primary_model"] == "acme:chat-lite"
    assert latest["old_value"]["max_tokens_cap"] == 2048
    assert latest["new_value"]["max_tokens_cap"] == 4096


def test_ac2_api_put_takes_effect_on_next_resolve(client, seeded) -> None:
    """接口级 AC2：PUT 之后立刻 resolve，必须拿到新主模型。"""
    client.put("/api/gw/routes/assistant.answer", json=ROUTE, headers=ADMIN)
    first = client.post("/api/gw/resolve", json={"feature_code": "assistant.answer"}).json()
    assert first["models"][0]["model"] == "acme:chat-pro"
    assert first["x_gw"]["cache_hit"] is False

    warm = client.post("/api/gw/resolve", json={"feature_code": "assistant.answer"}).json()
    assert warm["x_gw"]["cache_hit"] is True

    changed = dict(ROUTE, primary_model="acme:chat-lite", fallback_models=["acme:chat-pro"])
    client.put("/api/gw/routes/assistant.answer", json=changed, headers=ADMIN)
    after = client.post("/api/gw/resolve", json={"feature_code": "assistant.answer"}).json()
    assert after["models"][0]["model"] == "acme:chat-lite"
    assert after["x_gw"]["cache_hit"] is False


def test_ac4_api_reports_clamped_in_body_and_header(client, seeded) -> None:
    client.put("/api/gw/routes/assistant.answer", json=ROUTE, headers=ADMIN)
    r = client.post(
        "/api/gw/resolve", json={"feature_code": "assistant.answer", "max_tokens": 9999}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["max_tokens"] == 2048
    assert body["x_gw"]["clamped"] is True
    assert "max_tokens" in body["x_gw"]["clamped_fields"]
    assert r.headers["x-gw-clamped"] == "true"


def test_api_error_codes_are_structured(client, seeded) -> None:
    r = client.post("/api/gw/resolve", json={"feature_code": "ops.unknown"})
    assert r.status_code == 404
    assert r.json()["code"] == "FEATURE_NOT_REGISTERED"

    r2 = client.post("/api/gw/resolve", json={"feature_code": "ops.channel_copy"})
    assert r2.status_code == 403
    assert r2.json()["code"] == "FEATURE_DISABLED"


def test_list_and_get_routes(client, seeded) -> None:
    listing = client.get("/api/gw/routes").json()
    assert listing["total"] == 2
    codes = [i["feature_code"] for i in listing["items"]]
    assert codes == sorted(codes)

    one = client.get("/api/gw/routes/ops.event_plan").json()
    assert one["timeout_ms"] == 20000
    assert one["fallback_models"] == ["beta:big-1", "acme:chat-lite"]

    missing = client.get("/api/gw/routes/ops.nope")
    assert missing.status_code == 404
    assert missing.json()["code"] == "FEATURE_NOT_REGISTERED"


def test_put_rejects_invalid_payload(client, seeded) -> None:
    bad = dict(ROUTE, primary_model="no-provider-prefix")
    r = client.put("/api/gw/routes/x.y", json=bad, headers=ADMIN)
    assert r.status_code == 422

    over = dict(ROUTE, max_tokens_cap=999999)
    r2 = client.put("/api/gw/routes/x.y", json=over, headers=ADMIN)
    assert r2.status_code == 422


def test_healthz_reports_cache_backend(client) -> None:
    body = client.get("/healthz").json()
    assert body["status"] == "ok"
    assert body["cache_ttl_seconds"] == 60
