"""AC1 / AC4 + 厂商禁用跳过：解析器单元测试（真实 PG + 真实 Redis）。"""
from __future__ import annotations

import pytest

from app.resolver import GatewayError, RouteResolver


@pytest.fixture()
def resolver(repo, redis_cache, seeded):
    return RouteResolver(repo, redis_cache)


def test_ac1_unregistered_feature_code(resolver: RouteResolver) -> None:
    with pytest.raises(GatewayError) as exc:
        resolver.resolve("ops.not_exists")
    assert exc.value.code == "FEATURE_NOT_REGISTERED"
    assert exc.value.status_code == 404
    assert exc.value.detail["feature_code"] == "ops.not_exists"


def test_ac1_disabled_feature_code(resolver: RouteResolver) -> None:
    with pytest.raises(GatewayError) as exc:
        resolver.resolve("ops.channel_copy")
    assert exc.value.code == "FEATURE_DISABLED"
    assert exc.value.status_code == 403


def test_ac1_two_codes_are_distinguishable(resolver: RouteResolver) -> None:
    """两个错误码必须能被调用方区分开，不能都退化成同一个错。"""
    codes = set()
    for fc in ("ops.not_exists", "ops.channel_copy"):
        with pytest.raises(GatewayError) as exc:
            resolver.resolve(fc)
        codes.add(exc.value.code)
    assert codes == {"FEATURE_NOT_REGISTERED", "FEATURE_DISABLED"}


def test_ac4_max_tokens_clamped(resolver: RouteResolver) -> None:
    result = resolver.resolve("ops.event_plan", max_tokens=99999)
    assert result.max_tokens == 1024, "必须截到路由的上限 max_tokens_cap"
    assert result.x_gw.clamped is True
    assert "max_tokens" in result.x_gw.clamped_fields
    assert result.x_gw.requested["max_tokens"] == 99999
    assert result.x_gw.effective["max_tokens"] == 1024


def test_ac4_within_cap_not_clamped(resolver: RouteResolver) -> None:
    result = resolver.resolve("ops.event_plan", max_tokens=800)
    assert result.max_tokens == 800
    assert result.x_gw.clamped is False
    assert result.x_gw.clamped_fields == []


def test_ac4_exact_cap_not_clamped(resolver: RouteResolver) -> None:
    """等于上限属于合法请求，不能误判为截断。"""
    result = resolver.resolve("ops.event_plan", max_tokens=1024)
    assert result.max_tokens == 1024
    assert result.x_gw.clamped is False


def test_ac4_no_max_tokens_given_not_clamped(resolver: RouteResolver) -> None:
    """不传 max_tokens 时保持 None，不能替调用方擅自填一个数。"""
    result = resolver.resolve("ops.event_plan")
    assert result.max_tokens is None
    assert result.x_gw.clamped is False


def test_temperature_clamped(resolver: RouteResolver) -> None:
    result = resolver.resolve("ops.event_plan", temperature=1.8)
    assert result.temperature == pytest.approx(0.8)
    assert result.x_gw.clamped is True
    assert "temperature" in result.x_gw.clamped_fields


def test_provider_disabled_model_is_skipped(resolver: RouteResolver) -> None:
    """备用列表里的 beta:big-1 所属厂商被禁用 → 跳过，不能出现在候选链里。"""
    result = resolver.resolve("ops.event_plan")
    models = [m.model for m in result.models]
    assert "beta:big-1" not in models
    assert models == ["acme:chat-pro", "acme:chat-lite"]
    assert {"model": "beta:big-1", "reason": "provider_disabled"} in result.x_gw.skipped_models


def test_primary_disabled_falls_back_to_next(repo, redis_cache, db, seeded) -> None:
    """首选模型所属厂商被禁用 → 自动降级到备用模型。"""
    from sqlalchemy import text

    db.execute(text("UPDATE gw_providers SET enabled = false WHERE code = 'acme'"))
    db.execute(text("UPDATE gw_providers SET enabled = true WHERE code = 'beta'"))
    db.commit()

    resolver = RouteResolver(repo, redis_cache)
    result = resolver.resolve("ops.event_plan")
    assert [m.model for m in result.models] == ["beta:big-1"]
    reasons = {s["model"]: s["reason"] for s in result.x_gw.skipped_models}
    assert reasons["acme:chat-pro"] == "provider_disabled"


def test_all_models_unavailable(repo, redis_cache, db, seeded) -> None:
    from sqlalchemy import text

    db.execute(text("UPDATE gw_providers SET enabled = false"))
    db.commit()
    resolver = RouteResolver(repo, redis_cache)
    with pytest.raises(GatewayError) as exc:
        resolver.resolve("ops.event_plan")
    assert exc.value.code == "NO_AVAILABLE_MODEL"
    assert len(exc.value.detail["skipped"]) == 3


def test_streaming_not_allowed(repo, redis_cache, db, seeded) -> None:
    from sqlalchemy import text

    db.execute(text("UPDATE gw_feature_routes SET allow_streaming = false WHERE feature_code = 'ops.event_plan'"))
    db.commit()
    resolver = RouteResolver(repo, redis_cache)
    with pytest.raises(GatewayError) as exc:
        resolver.resolve("ops.event_plan", stream=True)
    assert exc.value.code == "STREAMING_NOT_ALLOWED"


def test_route_limits_carried_through(resolver: RouteResolver) -> None:
    result = resolver.resolve("ops.event_plan")
    assert result.timeout_ms == 20000
    assert result.max_retries == 2
    assert result.schema_id == "schema.event_plan.v1"
    assert result.allow_streaming is True
