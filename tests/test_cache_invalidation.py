"""AC2：PUT 更新路由后立即再次解析即得到新值（缓存失效测试）。"""
from __future__ import annotations

import time

import pytest

from app.cache import cache_key
from app.resolver import RouteResolver


@pytest.fixture()
def resolver(repo, redis_cache, seeded):
    return RouteResolver(repo, redis_cache)


def test_ac2_put_invalidates_cache_immediately(repo, redis_cache, seeded, resolver) -> None:
    first = resolver.resolve("ops.event_plan")
    assert [m.model for m in first.models] == ["acme:chat-pro", "acme:chat-lite"]
    assert first.x_gw.cache_hit is False

    second = resolver.resolve("ops.event_plan")
    assert second.x_gw.cache_hit is True, "第二次必须命中缓存（否则缓存没生效）"

    # 模拟 PUT：改主模型 → 提交 → 主动失效
    repo.upsert_route(
        "ops.event_plan",
        {
            "enabled": True,
            "primary_model": "acme:chat-lite",
            "fallback_models": ["acme:chat-pro"],
            "timeout_ms": 20000,
            "max_retries": 2,
            "max_tokens_cap": 1024,
            "temperature_max": 0.8,
            "allow_streaming": True,
            "schema_id": "schema.event_plan.v1",
        },
        operator_id="tester",
        operator_role="gateway_admin",
    )
    repo._s.commit()
    resolver.invalidate("ops.event_plan")

    third = resolver.resolve("ops.event_plan")
    assert [m.model for m in third.models][0] == "acme:chat-lite", "失效后必须回源到新值"
    assert third.x_gw.cache_hit is False
    assert third.x_gw.route_version == 2


def test_ac2_without_invalidate_stale_value_returned(repo, redis_cache, seeded, resolver) -> None:
    """反证：只改库、不失效缓存，解析仍返回旧值 —— 证明「失效」这一步真的在起作用。"""
    resolver.resolve("ops.event_plan")
    repo.upsert_route(
        "ops.event_plan",
        {
            "enabled": True,
            "primary_model": "acme:chat-lite",
            "fallback_models": [],
            "max_tokens_cap": 1024,
        },
        operator_id="tester",
        operator_role="gateway_admin",
    )
    repo._s.commit()
    stale = resolver.resolve("ops.event_plan")
    assert [m.model for m in stale.models][0] == "acme:chat-pro"
    assert stale.x_gw.cache_hit is True


def test_cache_key_and_ttl(redis_cache, resolver) -> None:
    resolver.resolve("ops.event_plan")
    assert cache_key("ops.event_plan") == "gw:route:ops.event_plan"
    ttl_left = redis_cache.ttl("ops.event_plan")
    assert 0 < ttl_left <= 60, "TTL 必须是 60 秒（需求硬指标），实际 %s" % ttl_left


def test_corrupted_cache_entry_falls_back_to_db(redis_cache, resolver) -> None:
    client = redis_cache._client
    client.set("gw:route:ops.event_plan", "{not-json", ex=60)
    result = resolver.resolve("ops.event_plan")
    assert result.x_gw.cache_hit is False
    assert result.models, "坏缓存必须被丢弃并回源，而不是把异常抛给调用方"
