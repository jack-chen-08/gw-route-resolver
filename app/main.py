"""HTTP 层：路由管理接口 + 解析演示接口。

* GET  /api/gw/routes                      列表（任何已认证角色可读）
* GET  /api/gw/routes/{feature_code}       单条
* PUT  /api/gw/routes/{feature_code}       写（仅 gateway_admin），写后立即失效缓存并落审计
* GET  /api/gw/routes/{feature_code}/audits 变更历史
* POST /api/gw/resolve                     按 feature_code 解析，返回模型链与 x_gw
"""
from __future__ import annotations

import os
from typing import Any

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.cache import InMemoryRouteCache, RedisRouteCache, build_redis_client
from app.config import REDIS_URL
from app.db import get_db
from app.rbac import Principal, get_principal
from app.repository import RouteRepository
from app.resolver import GatewayError, RouteResolver
from app.schemas import (
    AuditOut,
    ErrorBody,
    ResolveRequest,
    ResolveResult,
    RouteListOut,
    RouteOut,
    RouteUpsert,
)

app = FastAPI(title="Model Gateway Route Resolver", version="0.1.0")

# 无 Redis 时自动退化为进程内缓存，但会在 /healthz 里明确标出来，不假装是 Redis
_cache_backend: Any = None


def get_cache():
    global _cache_backend
    if _cache_backend is None:
        if REDIS_URL:
            client = build_redis_client(REDIS_URL)
            client.ping()
            _cache_backend = RedisRouteCache(client)
        else:
            _cache_backend = InMemoryRouteCache()
    return _cache_backend


def get_resolver(session: Session = Depends(get_db)) -> RouteResolver:
    return RouteResolver(RouteRepository(session), get_cache())


def get_repository(session: Session = Depends(get_db)) -> RouteRepository:
    return RouteRepository(session)


def require_gateway_admin(principal: Principal = Depends(get_principal)) -> Principal:
    if not principal.is_gateway_admin:
        raise GatewayError(
            "FORBIDDEN",
            "仅网关管理员可修改路由",
            {"required_role": "gateway_admin", "roles": list(principal.roles)},
        )
    return principal


@app.exception_handler(GatewayError)
async def gateway_error_handler(_: Request, exc: GatewayError) -> JSONResponse:
    status = exc.status_code if exc.code != "FORBIDDEN" else 403
    body = ErrorBody(code=exc.code, message=exc.message, detail=exc.detail)  # type: ignore[arg-type]
    return JSONResponse(status_code=status, content=body.model_dump())


@app.get("/healthz")
def healthz() -> dict[str, Any]:
    backend = get_cache()
    return {
        "status": "ok",
        "cache_backend": type(backend).__name__,
        "redis_url_configured": bool(REDIS_URL),
        "cache_ttl_seconds": 60,
    }


@app.get("/api/gw/routes", response_model=RouteListOut)
def list_routes(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    repo: RouteRepository = Depends(get_repository),
) -> RouteListOut:
    items, total = repo.list_routes(limit=limit, offset=offset)
    return RouteListOut(items=[RouteOut(**i) for i in items], total=total)


@app.get("/api/gw/routes/{feature_code}", response_model=RouteOut)
def get_route(feature_code: str, repo: RouteRepository = Depends(get_repository)) -> RouteOut:
    doc = repo.load_route_doc(feature_code)
    if doc is None:
        raise GatewayError("FEATURE_NOT_REGISTERED", "功能代码未注册：%s" % feature_code)
    return RouteOut(**doc)


@app.put("/api/gw/routes/{feature_code}", response_model=RouteOut)
def put_route(
    feature_code: str,
    payload: RouteUpsert,
    principal: Principal = Depends(require_gateway_admin),
    session: Session = Depends(get_db),
) -> RouteOut:
    repo = RouteRepository(session)
    new_doc, _audit = repo.upsert_route(
        feature_code, payload.model_dump(exclude_none=False), principal.user_id, "gateway_admin"
    )
    session.commit()
    # 先在事务提交后失效缓存：下一次解析必然回源到新值
    get_cache().invalidate(feature_code)
    return RouteOut(**new_doc)


@app.get("/api/gw/routes/{feature_code}/audits", response_model=list[AuditOut])
def list_audits(
    feature_code: str,
    limit: int = Query(default=50, ge=1, le=200),
    repo: RouteRepository = Depends(get_repository),
) -> list[AuditOut]:
    rows = repo.audits(feature_code, limit=limit)
    return [
        AuditOut(
            id=str(r.id),
            feature_code=r.feature_code,
            action=r.action,
            old_value=r.old_value,
            new_value=r.new_value,
            operator_id=r.operator_id,
            operator_role=r.operator_role,
            reason=r.reason,
            created_at=r.created_at,
        )
        for r in rows
    ]


@app.post("/api/gw/resolve", response_model=ResolveResult)
def resolve_route(
    body: ResolveRequest, response: Response, resolver: RouteResolver = Depends(get_resolver)
) -> ResolveResult:
    result = resolver.resolve(
        body.feature_code, max_tokens=body.max_tokens, temperature=body.temperature, stream=body.stream
    )
    # 双保险：响应体 x_gw.clamped + 响应头 x-gw-clamped，调用方任取其一
    response.headers["x-gw-clamped"] = "true" if result.x_gw.clamped else "false"
    response.headers["x-gw-cache"] = "hit" if result.x_gw.cache_hit else "miss"
    return result
