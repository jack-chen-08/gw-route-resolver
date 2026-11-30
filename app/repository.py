"""数据访问层：路由读取、模型可用性查询、带审计的路由写入。"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import GwFeatureRoute, GwModel, GwProvider, GwRouteAudit

ROUTE_FIELDS = (
    "feature_code",
    "enabled",
    "primary_model",
    "fallback_models",
    "timeout_ms",
    "max_retries",
    "max_tokens_cap",
    "allow_streaming",
    "schema_id",
    "version",
)


def route_to_doc(route: GwFeatureRoute) -> dict[str, Any]:
    """把 ORM 行转成可 JSON 序列化、可进 Redis 的字典。"""
    doc = {name: getattr(route, name) for name in ROUTE_FIELDS}
    doc["temperature_max"] = float(route.temperature_max)
    doc["fallback_models"] = list(route.fallback_models or [])
    doc["updated_at"] = route.updated_at.isoformat() if route.updated_at else None
    return doc


class RouteRepository:
    def __init__(self, session: Session) -> None:
        self._s = session

    def load_route_doc(self, feature_code: str) -> dict[str, Any] | None:
        route = self._s.execute(
            select(GwFeatureRoute).where(
                GwFeatureRoute.feature_code == feature_code,
                GwFeatureRoute.deleted_at.is_(None),
            )
        ).scalar_one_or_none()
        return route_to_doc(route) if route is not None else None

    def model_states(self, model_codes: list[str]) -> dict[str, dict[str, Any]]:
        """返回 {model_code: {provider, model_enabled, provider_enabled, known}}。"""
        if not model_codes:
            return {}
        rows = self._s.execute(
            select(GwModel.code, GwModel.provider_code, GwModel.enabled, GwProvider.enabled)
            .outerjoin(GwProvider, GwProvider.code == GwModel.provider_code)
            .where(GwModel.code.in_(model_codes), GwModel.deleted_at.is_(None))
        ).all()
        states: dict[str, dict[str, Any]] = {}
        for code, provider, model_enabled, provider_enabled in rows:
            states[code] = {
                "provider": provider,
                "model_enabled": bool(model_enabled),
                "provider_enabled": bool(provider_enabled) if provider_enabled is not None else False,
                "known": True,
            }
        for code in model_codes:
            if code not in states:
                # 目录里没有的模型：按不可用处理，但仍允许显式配置（记录原因）
                states[code] = {
                    "provider": code.split(":", 1)[0] if ":" in code else None,
                    "model_enabled": False,
                    "provider_enabled": False,
                    "known": False,
                }
        return states

    def list_routes(self, limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        total = self._s.execute(
            select(func.count()).select_from(GwFeatureRoute).where(GwFeatureRoute.deleted_at.is_(None))
        ).scalar_one()
        rows = (
            self._s.execute(
                select(GwFeatureRoute)
                .where(GwFeatureRoute.deleted_at.is_(None))
                .order_by(GwFeatureRoute.feature_code)
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )
        return [route_to_doc(r) for r in rows], int(total)

    def upsert_route(
        self, feature_code: str, payload: dict[str, Any], operator_id: str, operator_role: str
    ) -> tuple[dict[str, Any], GwRouteAudit]:
        route = self._s.execute(
            select(GwFeatureRoute).where(GwFeatureRoute.feature_code == feature_code).with_for_update()
        ).scalar_one_or_none()

        old_doc = route_to_doc(route) if route is not None else None
        action = "create" if route is None else "update"

        if route is None:
            route = GwFeatureRoute(feature_code=feature_code, created_by=None)
            self._s.add(route)

        for field in (
            "enabled",
            "primary_model",
            "fallback_models",
            "timeout_ms",
            "max_retries",
            "max_tokens_cap",
            "temperature_max",
            "allow_streaming",
            "schema_id",
        ):
            if field in payload and payload[field] is not None:
                value = payload[field]
                # 首次创建时若 payload 未给，交给列默认值
                setattr(route, field, value)
            elif field in payload and field == "schema_id":
                setattr(route, field, None)

        route.version = (old_doc["version"] if old_doc else 0) + 1
        route.updated_by = uuid.UUID(operator_id) if _is_uuid(operator_id) else None
        self._s.flush()

        new_doc = route_to_doc(route)
        audit = GwRouteAudit(
            feature_code=feature_code,
            action=action,
            old_value=old_doc,
            new_value=new_doc,
            operator_id=operator_id,
            operator_role=operator_role,
            reason=payload.get("reason"),
        )
        self._s.add(audit)
        self._s.flush()
        return new_doc, audit

    def audits(self, feature_code: str, limit: int = 50) -> list[GwRouteAudit]:
        return (
            self._s.execute(
                select(GwRouteAudit)
                .where(GwRouteAudit.feature_code == feature_code)
                .order_by(GwRouteAudit.created_at.desc())
                .limit(limit)
            )
            .scalars()
            .all()
        )


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
        return True
    except (ValueError, AttributeError, TypeError):
        return False
