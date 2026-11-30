"""配置：连接串与 TTL 一律走环境变量，代码里不留默认生产值。"""
from __future__ import annotations

import os


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw not in (None, "") else default


DATABASE_URL = os.environ.get("DATABASE_URL", "")
REDIS_URL = os.environ.get("REDIS_URL", "")

# 需求硬指标：路由缓存 TTL 60 秒
ROUTE_CACHE_TTL_SECONDS = 60
ROUTE_CACHE_PREFIX = "gw:route:"

DEFAULT_TIMEOUT_MS = _int("GW_DEFAULT_TIMEOUT_MS", 30000)
DEFAULT_MAX_RETRIES = _int("GW_DEFAULT_MAX_RETRIES", 1)
DEFAULT_MAX_TOKENS_CAP = _int("GW_DEFAULT_MAX_TOKENS_CAP", 4096)
