"""路由缓存：Redis 实现 + 内存实现（测试/无 Redis 环境用同一套语义）。

键：``gw:route:{feature_code}``，TTL 固定 60 秒（需求硬指标）。
失效：PUT 更新路由后调 ``invalidate`` 主动删键，下一次解析必回源。
"""
from __future__ import annotations

import json
import threading
from typing import Any, Protocol

from app.config import ROUTE_CACHE_PREFIX, ROUTE_CACHE_TTL_SECONDS


def cache_key(feature_code: str) -> str:
    return "%s%s" % (ROUTE_CACHE_PREFIX, feature_code)


class RouteCache(Protocol):
    def get(self, feature_code: str) -> dict[str, Any] | None: ...
    def set(self, feature_code: str, payload: dict[str, Any], ttl: int | None = None) -> None: ...
    def invalidate(self, feature_code: str) -> bool: ...
    def clear(self) -> None: ...


class RedisRouteCache:
    def __init__(self, client, ttl: int = ROUTE_CACHE_TTL_SECONDS) -> None:
        self._client = client
        self._ttl = ttl

    def get(self, feature_code: str) -> dict[str, Any] | None:
        raw = self._client.get(cache_key(feature_code))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            # 缓存内容被外部写坏：当作未命中，不抛给调用方
            self.invalidate(feature_code)
            return None

    def set(self, feature_code: str, payload: dict[str, Any], ttl: int | None = None) -> None:
        self._client.setex(
            cache_key(feature_code), ttl if ttl is not None else self._ttl, json.dumps(payload)
        )

    def invalidate(self, feature_code: str) -> bool:
        return bool(self._client.delete(cache_key(feature_code)))

    def clear(self) -> None:
        keys = list(self._client.scan_iter(match=cache_key("*")))
        if keys:
            self._client.delete(*keys)

    def ttl(self, feature_code: str) -> int:
        return int(self._client.ttl(cache_key(feature_code)))


class InMemoryRouteCache:
    """与 Redis 同语义的进程内实现，供无 Redis 环境与单元测试使用。"""

    def __init__(self) -> None:
        self._data: dict[str, str] = {}
        self._lock = threading.Lock()

    def get(self, feature_code: str) -> dict[str, Any] | None:
        with self._lock:
            raw = self._data.get(cache_key(feature_code))
        return json.loads(raw) if raw is not None else None

    def set(self, feature_code: str, payload: dict[str, Any], ttl: int | None = None) -> None:
        with self._lock:
            self._data[cache_key(feature_code)] = json.dumps(payload)

    def invalidate(self, feature_code: str) -> bool:
        with self._lock:
            return self._data.pop(cache_key(feature_code), None) is not None

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


def build_redis_client(url: str):
    import redis  # 局部导入：无 Redis 依赖的环境仍可只用内存实现

    return redis.Redis.from_url(url, decode_responses=True)
